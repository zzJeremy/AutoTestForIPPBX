"""用例级 PBX 日志采集会话：spool 切片 → 证据归档 → PostgreSQL → 分析。

生命周期::

    executor 开始用例
        → start_session() 写 pbx_log_sessions(status=capturing)
        → 接收端持续写 spool（平台独立进程）
    executor 结束用例
        → finalize_session() 读 spool + ES，按时间窗/板位切片
        → gzip + sha256 固定证据，写 pbx_log_events / pbx_log_findings
        → 更新会话状态，返回 summary 给 VerificationRunner

服务层不直接 import repositories（架构规则），Repository 容器由调用方注入。
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Iterable, Sequence
from zoneinfo import ZoneInfo

import app.services.pbx_log.timeutil as timeutil
from app.models.pbx_log import UgLogEvent, UgLogFinding, UgLogSession
from app.services.pbx_log.analysis import analyze_es_sessions, combine_analysis
from app.services.pbx_log.boards import BoardInfo
from app.services.pbx_log.es import EsClient, record_from_es_hit
from app.services.pbx_log.flow import AnalysisResult, analyze_records
from app.services.pbx_log.parser import UgLogRecord, record_from_spool

if TYPE_CHECKING:
    from app.repositories import Repositories

logger = logging.getLogger(__name__)

__all__ = [
    "UgLogSessionManager",
    "read_spool_window",
    "write_archive",
]


def _receiver_snapshot(details: dict | None, *, max_age_sec: int = 120) -> dict:
    """读取接收端状态快照，用于解释"为什么没采到日志"。

    ``ok`` 仅表示接收端最近仍在收包（last_received_at 在 max_age_sec 内），
    不能只凭状态文件存在就判为正常。
    """
    snapshot: dict = {"state_file": (details or {}).get("receiver_state_file"), "ok": False}
    path = snapshot["state_file"]
    if not path:
        return snapshot
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        snapshot["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        return snapshot
    for key in ("pid", "packets", "lines", "bytes", "last_received_at", "started_at"):
        if key in payload:
            snapshot[key] = payload.get(key)
    last = (
        timeutil.parse_iso(payload.get("last_received_at"))
        if payload.get("last_received_at")
        else None
    )
    if last is not None:
        age = (timeutil.utcnow() - timeutil.aware(last)).total_seconds()
        snapshot["age_seconds"] = round(age, 1)
        snapshot["ok"] = age <= max_age_sec
    else:
        snapshot["age_seconds"] = None
    return snapshot


def _no_data_reason(
    spool_error: str | None,
    es_error: str | None,
    receiver: dict,
) -> str:
    """0 事件时的可读原因（落库到 session.error，前端/报告直接展示）。"""
    parts = ["未采集到日志（spool/ES/文件均为 0 条）"]
    if receiver.get("last_received_at") is None:
        parts.append(
            f"接收端自启动以来未收到任何设备日志（packets={receiver.get('packets', 0)}）"
        )
    elif not receiver.get("ok"):
        parts.append(f"接收端最近一次收包已超过 {receiver.get('age_seconds')} 秒")
    if spool_error:
        parts.append(f"spool 读取异常: {spool_error}")
    if es_error:
        parts.append(f"ES 查询异常: {es_error}")
    parts.append(
        "请确认设备已开启网络日志（[Logger] disp=2、addr 指向平台且端口匹配）"
        "或先用「PBX 设备日志 → 单板」下发启用后再执行用例"
    )
    return "；".join(parts)


def _board_name(record: UgLogRecord, board_map: dict) -> str | None:
    ip = record.board_ip or record.extra.get("src_board") or record.extra.get("src_ip")
    if ip and str(ip) in board_map:
        value = board_map[str(ip)]
        return value.get("name") if isinstance(value, dict) else str(value)
    return str(ip) if ip else None


def _record_matches_board(record: UgLogRecord, session: UgLogSession, board_map: dict) -> bool:
    boards = session.boards or []
    if not boards or not board_map:
        return True
    name = _board_name(record, board_map)
    # 无板标签/未建立 IP→板位映射的行保留（可能是呼叫续行/未打标直发）。
    if name is None:
        return True
    if name in boards:
        return True
    return name.count(".") == 3


def _record_matches_key(record: UgLogRecord, keys: Sequence[str]) -> bool:
    """记录是否匹配关联键；用于"无 ES 会话"时缩小 spool 切片。"""
    if not keys:
        return True
    haystack = " ".join(
        str(value or "")
        for value in (
            record.call_key,
            record.uuid,
            record.call_id,
            record.caller,
            record.callee,
            record.raw,
        )
    ).lower()
    return any(str(key).lower() in haystack for key in keys if key)


def _prioritize(records: list[UgLogRecord]) -> list[UgLogRecord]:
    """超限时优先保留信令/错误行，再按时间排序。"""
    def score(record: UgLogRecord) -> tuple[int, float]:
        signal = 0 if record.protocol and record.message else 1
        level = {"F": 0, "E": 1, "W": 2, "I": 3, "D": 4}.get(record.level or "D", 5)
        return signal + level, -(record.ts.timestamp() if record.ts else 0.0)

    return sorted(records, key=score)


def read_spool_window(
    *,
    spool_dir: Path,
    start: datetime,
    end: datetime,
    boards: Sequence[str] | None = None,
    board_map: dict | None = None,
    match_keys: Sequence[str] | None = None,
    max_events: int = 20000,
    tz: ZoneInfo = ZoneInfo("Asia/Shanghai"),
) -> tuple[list[UgLogRecord], bool]:
    """从每日 JSONL spool 读取时间窗内的记录。"""
    start = timeutil.aware(start)
    end = timeutil.aware(end)
    board_map = board_map or {}
    records: list[UgLogRecord] = []
    truncated = False
    # 设备时间与接收时间可能跨天（relay 回灌积压），文件按接收日轮转，
    # 因此前后各放宽一天再按设备时间过滤。
    first_day = start.date() - timedelta(days=1)
    last_day = end.date() + timedelta(days=1)
    day = first_day
    view = _SessionView(boards) if boards else None
    stop_reading = False
    while day <= last_day and not stop_reading:
        path = spool_dir / f"{day.isoformat()}.jsonl"
        day += timedelta(days=1)
        if not path.exists():
            continue
        try:
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    try:
                        payload = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    record = record_from_spool(payload, tz=tz)
                    if record is None or record.ts is None:
                        continue
                    ts = timeutil.aware(record.ts)
                    if not (start <= ts <= end):
                        continue
                    if boards and view is not None and not _record_matches_board(record, view, board_map):
                        continue
                    if match_keys and not _record_matches_key(record, match_keys):
                        continue
                    records.append(record)
                    if len(records) >= max_events * 3:
                        # 继续读会无界；先保留高优先级样本并标记截断。
                        truncated = True
                        stop_reading = True
                        break
        except OSError as exc:
            logger.warning("读取 PBX 日志 spool 失败 %s: %s", path, exc)

    if len(records) > max_events:
        records = _prioritize(records)[:max_events]
        truncated = True
    records.sort(key=lambda item: (item.ts or datetime.min.replace(tzinfo=timezone.utc)))
    return records, truncated


class _SessionView:
    """轻量 boards 视图，避免 read_spool_window 依赖 ORM 会话对象。"""

    def __init__(self, boards: Sequence[str]) -> None:
        self.boards = list(boards)


def write_archive(path: Path, records: Iterable[UgLogRecord]) -> tuple[str, int]:
    """写 gzip JSONL 证据，返回 (sha256, bytes)。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    size = 0
    with path.open("wb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz:
            for record in records:
                payload = {
                    "ts": timeutil.iso(record.ts) if record.ts else None,
                    "board_ip": record.board_ip,
                    "module": record.module,
                    "level": record.level,
                    "protocol": record.protocol,
                    "message": record.message,
                    "direction": record.direction,
                    "call_key": record.call_key,
                    "caller": record.caller,
                    "callee": record.callee,
                    "line": record.raw,
                    "parsed": record.parsed_fields(),
                }
                data = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
                gz.write(data)
                digest.update(data)
                size += len(data)
    return digest.hexdigest(), path.stat().st_size


class UgLogSessionManager:
    """采集会话编排（Repository 由 engine/api 注入）。"""

    def __init__(
        self,
        repos: "Repositories",
        *,
        pbx_log_dir: Path,
        spool_dir: Path,
        tz: ZoneInfo = ZoneInfo("Asia/Shanghai"),
        window_slack_sec: int = 5,
        max_events: int = 20000,
        es_client: EsClient | None = None,
    ) -> None:
        self.repos = repos
        self.pbx_log_dir = pbx_log_dir
        self.spool_dir = spool_dir
        self.tz = tz
        self.window_slack = timedelta(seconds=max(0, window_slack_sec))
        self.max_events = max(100, int(max_events))
        self.es_client = es_client

    async def persist_boards(self, device_id: int, boards: Iterable[BoardInfo]) -> list[BoardInfo]:
        """upsert 单板日志配置快照。"""
        saved: list[BoardInfo] = []
        for board in boards:
            row = board.to_row(device_id)
            existing = await self.repos.pbx_log_board.get_by(
                device_id=device_id, board_ip=row["board_ip"]
            )
            if existing is None:
                await self.repos.pbx_log_board.create(**row, last_seen_at=timeutil.utcnow())
            else:
                # 探测失败时不要用空配置覆盖上次成功快照。
                if row.get("logger_config") is None:
                    row["logger_config"] = existing.logger_config
                    row["source_mode"] = existing.source_mode
                await self.repos.pbx_log_board.update(
                    existing.id, **row, last_seen_at=timeutil.utcnow()
                )
            saved.append(board)
        return saved

    async def start_session(
        self,
        *,
        execution_id: int,
        test_case_id: int,
        device_id: int | None,
        case_code: str | None,
        boards: Sequence[str] | None,
        board_map: dict,
        match_keys: Sequence[str] | None,
        profile: str,
        source_mode: str = "mixed",
        started_at: datetime | None = None,
        details: dict | None = None,
    ) -> UgLogSession:
        session_key = uuid.uuid4().hex
        return await self.repos.pbx_log_session.create(
            session_key=session_key,
            execution_id=execution_id,
            test_case_id=test_case_id,
            device_id=device_id,
            case_code=case_code,
            status="capturing",
            source_mode=source_mode,
            boards=list(boards or []),
            board_map=board_map,
            match_keys=list(match_keys or []),
            profile={"level": profile},
            started_at=timeutil.aware(started_at or timeutil.utcnow()),
            details=details or {},
        )

    async def get(self, session_key: str) -> UgLogSession | None:
        return await self.repos.pbx_log_session.get_by(session_key=session_key)

    async def aclose(self) -> None:
        if self.es_client is not None:
            await self.es_client.aclose()

    async def _collect_spool(
        self, session: UgLogSession, *, start: datetime, end: datetime
    ) -> tuple[list[UgLogRecord], bool, str | None]:
        try:
            records, truncated = read_spool_window(
                spool_dir=self.spool_dir,
                start=start,
                end=end,
                boards=session.boards or [],
                board_map=session.board_map or {},
                match_keys=None,  # 时间+板位足够；按号码过滤会丢掉无号码的 setup 行
                max_events=self.max_events,
                tz=self.tz,
            )
            return records, truncated, None
        except Exception as exc:  # noqa: BLE001
            return [], False, f"{type(exc).__name__}: {str(exc)[:200]}"

    async def _collect_es(
        self,
        session: UgLogSession,
        *,
        start: datetime,
        end: datetime,
    ) -> tuple[list[UgLogRecord], AnalysisResult, dict, str | None]:
        if self.es_client is None:
            return [], AnalysisResult(), {"enabled": False}, None
        try:
            numbers = list(session.match_keys or [])
            session_result = await self.es_client.search_sessions(
                start=start,
                end=end,
                numbers=numbers or None,
                boards=session.boards or None,
                limit=200,
            )
            if not session_result.ok:
                return [], AnalysisResult(), {}, session_result.error
            records: list[UgLogRecord] = []

            def collect(hits: list) -> None:
                for seq, hit in enumerate(hits):
                    record = record_from_es_hit(hit, now=timeutil.utcnow(), tz=self.tz)
                    if record:
                        record.extra["_seq"] = seq
                        records.append(record)

            if session_result.items:
                uuids = [
                    str(item.get("call_uuid"))
                    for item in session_result.items
                    if item.get("call_uuid")
                ]
                event_result = await self.es_client.fetch_call_events(
                    uuids, max_events=self.max_events
                )
                if event_result.error:
                    return [], AnalysisResult(), {}, event_result.error
                collect(event_result.items)
            else:
                # 聚合会话索引延迟/缺失时，直接查信令事件兜底。
                event_result = await self.es_client.search_events(
                    start=start,
                    end=end,
                    numbers=numbers or None,
                    boards=session.boards or None,
                    max_events=self.max_events,
                )
                if event_result.error:
                    return [], AnalysisResult(), {}, event_result.error
                collect(event_result.items)

            if not records and numbers:
                # 老索引号码字段可能为空：退化为时间窗+板位取事件，再本地按号码过滤。
                fallback = await self.es_client.search_events(
                    start=start,
                    end=end,
                    numbers=None,
                    boards=session.boards or None,
                    max_events=self.max_events,
                )
                if fallback.ok:
                    for hit in fallback.items:
                        record = record_from_es_hit(hit, now=timeutil.utcnow(), tz=self.tz)
                        if record and _record_matches_key(record, numbers):
                            record.extra["_seq"] = len(records)
                            records.append(record)

            analysis = analyze_es_sessions(session_result.items)
            return (
                records,
                analysis,
                {
                    "session_count": len(session_result.items),
                    "session_total": session_result.total,
                    "session_truncated": session_result.truncated,
                    "event_count": len(records),
                },
                None,
            )
        except Exception as exc:  # noqa: BLE001
            return [], AnalysisResult(), {}, f"{type(exc).__name__}: {str(exc)[:200]}"

    async def finalize_session(
        self,
        session_key: str,
        *,
        ended_at: datetime | None = None,
        status: str | None = None,
        error: str | None = None,
        extra_records: Sequence[UgLogRecord] | None = None,
    ) -> dict:
        """停止采集、切片、归档、入库、分析。失败不抛给用例执行主流程。"""
        session = await self.get(session_key)
        if session is None:
            return {"ok": False, "error": f"日志会话不存在: {session_key}"}
        if session.status in {"finalized", "failed", "partial"}:
            return await self.summary(session_key)

        ended = timeutil.aware(ended_at or timeutil.utcnow())
        started = timeutil.aware(session.started_at)
        start = started - self.window_slack
        end = ended + self.window_slack

        spool_records, spool_truncated, spool_error = await self._collect_spool(
            session, start=start, end=end
        )
        es_records, es_analysis, es_meta, es_error = await self._collect_es(
            session, start=start, end=end
        )

        file_records = [
            record
            for record in (extra_records or [])
            if record.ts is not None and start <= timeutil.aware(record.ts) <= end
        ]
        records = spool_records + es_records + file_records
        truncated = spool_truncated or bool(es_meta.get("session_truncated")) or len(records) > self.max_events
        if len(records) > self.max_events:
            records = _prioritize(records)[:self.max_events]
        records.sort(key=lambda item: (item.ts or datetime.min.replace(tzinfo=timezone.utc)))

        event_analysis = analyze_records(records)
        analysis = combine_analysis(es_analysis, event_analysis)
        analysis.summary["file_events"] = len(file_records)
        if not records and not analysis.findings:
            analysis.findings = []
            analysis.summary = {
                **analysis.summary,
                "events": 0,
                "calls": 0,
                "findings": 0,
                "inconclusive": 1,
            }

        # 0 事件 ≠ 采集成功：标记 blocked 并落明确原因，避免"绿色 finalized + 空证据"误导。
        no_data = not records and not analysis.findings
        receiver = _receiver_snapshot(session.details)
        if no_data and not (spool_error or es_error) and not error:
            error = _no_data_reason(spool_error, es_error, receiver)

        archive_rel: str | None = None
        archive_hash: str | None = None
        archive_bytes = 0
        try:
            archive_rel = f"evidence/{session_key}.jsonl.gz"
            archive_hash, archive_bytes = write_archive(
                self.pbx_log_dir / archive_rel, records
            )
        except Exception as exc:  # noqa: BLE001
            archive_rel = None
            error = "; ".join(filter(None, [error, f"证据归档失败: {type(exc).__name__}"]))

        try:
            rows = [
                UgLogEvent(
                    session_id=session.id,
                    seq=index,
                    ts=timeutil.aware(record.ts) if record.ts else None,
                    board=_board_name(record, session.board_map or {}),
                    board_ip=record.board_ip,
                    board_type=_board_type_for_name(_board_name(record, session.board_map or {})),
                    module=record.module,
                    level=record.level,
                    protocol=record.protocol,
                    message=record.message,
                    direction=record.direction,
                    call_key=record.call_key,
                    uuid=record.uuid,
                    call_id=record.call_id,
                    cr=record.cr,
                    e1=record.e1,
                    channel=record.channel,
                    cic=record.cic,
                    line_no=record.line_no,
                    caller=record.caller,
                    callee=record.callee,
                    line=record.raw,
                    parsed=record.parsed_fields(),
                    packet_id=record.packet_id,
                    packet_line=record.packet_line,
                )
                for index, record in enumerate(records, start=1)
            ]
            if rows:
                self.repos.session.add_all(rows)
            finding_rows = [UgLogFinding(**finding.to_row(session.id)) for finding in analysis.findings]
            if finding_rows:
                self.repos.session.add_all(finding_rows)

            if status:
                final_status = status
            elif no_data:
                # 有采集异常或接收端仍在收包（只是窗口内无匹配事件）→ partial；
                # 接收端根本没数据 → blocked（设备未开日志/未下发）。
                if spool_error or es_error or receiver.get("ok"):
                    final_status = "partial"
                else:
                    final_status = "blocked"
            elif truncated or spool_error or es_error or error:
                final_status = "partial"
            else:
                final_status = "finalized"
            await self.repos.pbx_log_session.update(
                session.id,
                status=final_status,
                ended_at=ended,
                result_id=session.result_id,
                event_count=len(rows),
                finding_count=len(finding_rows),
                truncated=truncated,
                archive_path=archive_rel,
                archive_sha256=archive_hash,
                error="; ".join(filter(None, [error, spool_error, es_error])) or None,
                details={
                    **(session.details or {}),
                    "window": {"start": timeutil.iso(start), "end": timeutil.iso(end)},
                    "spool_events": len(spool_records),
                    "es_events": len(es_records),
                    "file_events": len(file_records),
                    "es": es_meta,
                    "receiver": receiver,
                    "archive_bytes": archive_bytes,
                    "analysis": analysis.summary,
                },
            )
            await self.repos.session.flush()
            await self.repos.session.refresh(session)
            return await self.summary(session_key)
        except Exception as exc:  # noqa: BLE001
            logger.exception("PBX 日志会话入库失败 session=%s", session_key)
            try:
                await self.repos.pbx_log_session.update(
                    session.id,
                    status="failed",
                    ended_at=ended,
                    error=f"{type(exc).__name__}: {str(exc)[:300]}",
                    archive_path=archive_rel,
                    archive_sha256=archive_hash,
                )
                await self.repos.session.commit()
            except Exception:  # noqa: BLE001
                await self.repos.session.rollback()
            return {"ok": False, "session_key": session_key, "error": f"日志入库失败: {type(exc).__name__}"}

    async def summary(self, session_key: str) -> dict:
        """返回给验证器/API 的会话摘要。"""
        session = await self.get(session_key)
        if session is None:
            return {"ok": False, "error": f"日志会话不存在: {session_key}"}
        findings, _ = await self.repos.pbx_log_finding.list(
            page=1,
            page_size=1000,
            session_id=session.id,
            order_by="id",
            descending=False,
        )
        analysis = (session.details or {}).get("analysis") or {}
        return {
            "ok": True,
            "session_key": session.session_key,
            "session_id": session.id,
            "status": session.status,
            "source_mode": session.source_mode,
            "started_at": session.started_at.isoformat() if session.started_at else None,
            "ended_at": session.ended_at.isoformat() if session.ended_at else None,
            "boards": session.boards or [],
            "board_map": session.board_map or {},
            "event_count": session.event_count,
            "finding_count": session.finding_count,
            "truncated": session.truncated,
            "archive_path": session.archive_path,
            "archive_sha256": session.archive_sha256,
            "error": session.error,
            "analysis": analysis,
            "findings": [
                {
                    "rule_id": finding.rule_id,
                    "severity": finding.severity,
                    "verdict": finding.verdict,
                    "message": finding.message,
                    "call_key": finding.call_key,
                    "board": finding.board,
                    "event_seq_start": finding.event_seq_start,
                    "event_seq_end": finding.event_seq_end,
                    "details": finding.details,
                }
                for finding in findings
            ],
        }


def _board_type_for_name(name: str | None) -> str | None:
    if not name:
        return None
    if name.startswith("csu"):
        return "csu"
    return name if name in {"teu", "siu", "miu"} else None
