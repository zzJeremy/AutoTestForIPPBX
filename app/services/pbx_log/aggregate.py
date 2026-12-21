"""PBX 日志跨板呼叫聚合。

同一通呼叫的控制面日志在 CSU（带 UUID/call_id），媒体/用户线日志在
TEU/SIU/MIU（常只有 Line[N]/DspTs/Channel）。本模块用强关联键和
`Line[N] + 时间窗` 把分散记录挂到同一 ``call_key``，便于：

- 按 UUID/call_id 一次拉取 CSU + 接口板日志；
- 在会话详情里看到跨板完整链路；
- 后续按场景正则检索时保留同一呼叫上下文。

规则（实测）：
- 强键：UUID > SIP Call-ID > PRI(E1,cr) > SS7 CIC；
- 桥接键：Line[N]/PcmTs[N]，默认时间窗 3 秒；
- 没有强键/Line 的记录保持独立，不强行猜测。
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Iterable

from app.services.pbx_log.parser import UgLogRecord

__all__ = ["AggregatedCall", "aggregate_records", "correlate_records"]


@dataclass(slots=True)
class AggregatedCall:
    call_key: str
    records: list[UgLogRecord] = field(default_factory=list)
    caller: str | None = None
    callee: str | None = None
    protocols: set[str] = field(default_factory=set)
    boards: set[str] = field(default_factory=set)
    lines: set[str] = field(default_factory=set)
    start: datetime | None = None
    end: datetime | None = None


def _strong_key(record: UgLogRecord) -> str | None:
    key = record.call_key or ""
    if key.startswith(("uuid:", "callid:")):
        return key
    if record.uuid:
        return f"uuid:{record.uuid}"
    if record.protocol == "sip" and record.call_id:
        return f"callid:{record.call_id}"
    if record.cr:
        return f"cr:{record.e1 or ''}:{record.cr}"
    if record.cic:
        return f"cic:{record.cic}"
    return None


def _board(record: UgLogRecord) -> str | None:
    return record.board_ip or record.extra.get("src_board") or record.extra.get("src_ip")


def correlate_records(
    records: Iterable[UgLogRecord],
    *,
    window_sec: float = 3.0,
) -> list[AggregatedCall]:
    """把 Line/PcmTs 记录挂到时间最近的强键呼叫，返回聚合结果。"""
    materialized = [record for record in records if record is not None]
    window = timedelta(seconds=max(0.1, float(window_sec)))

    strong: dict[str, list[UgLogRecord]] = defaultdict(list)
    weak: list[UgLogRecord] = []
    for record in materialized:
        key = _strong_key(record)
        if key:
            record.call_key = key
            strong[key].append(record)
        else:
            weak.append(record)

    spans: dict[str, tuple[datetime, datetime]] = {}
    line_index: dict[str, list[str]] = defaultdict(list)
    cic_index: dict[str, list[str]] = defaultdict(list)
    for key, group in strong.items():
        dates = [record.ts for record in group if record.ts is not None]
        if dates:
            spans[key] = (min(dates), max(dates))
        for record in group:
            if record.line_no:
                line_index[str(record.line_no)].append(key)
            if record.cic:
                cic_index[str(record.cic)].append(key)

    for record in weak:
        if record.ts is None:
            continue
        candidates: list[str] = []
        if record.line_no:
            candidates.extend(line_index.get(str(record.line_no), []))
        if record.cic:
            candidates.extend(cic_index.get(str(record.cic), []))
        best: str | None = None
        best_distance: float | None = None
        for key in set(candidates):
            span = spans.get(key)
            if span is None:
                continue
            start, end = span
            if start - window <= record.ts <= end + window:
                if record.ts < start:
                    distance = (start - record.ts).total_seconds()
                elif record.ts > end:
                    distance = (record.ts - end).total_seconds()
                else:
                    distance = 0.0
                if best_distance is None or distance < best_distance:
                    best, best_distance = key, distance
        if best is not None:
            record.call_key = best
            record.extra["aggregated_from"] = "line_time"
            record.extra["aggregation_window_sec"] = window_sec
            strong[best].append(record)
        else:
            # 无法关联的记录保留为独立组，不能丢失。
            key = record.call_key or f"raw:{id(record):x}"
            record.call_key = key
            strong.setdefault(key, []).append(record)

    aggregated: list[AggregatedCall] = []
    for key, group in strong.items():
        group.sort(key=lambda item: item.ts or datetime.min.replace(tzinfo=timezone.utc))
        dates = [record.ts for record in group if record.ts is not None]
        boards = {str(_board(record)) for record in group if _board(record)}
        protocols = {record.protocol for record in group if record.protocol}
        lines = {str(record.line_no) for record in group if record.line_no}
        caller = next((record.caller for record in group if record.caller), None)
        callee = next((record.callee for record in group if record.callee), None)
        aggregated.append(
            AggregatedCall(
                call_key=key,
                records=group,
                caller=caller,
                callee=callee,
                protocols=protocols,
                boards=boards,
                lines=lines,
                start=min(dates) if dates else None,
                end=max(dates) if dates else None,
            )
        )
    return aggregated


# 兼容命名：返回聚合结果。
aggregate_records = correlate_records
