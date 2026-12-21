#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T-000 Phase 0 度量脚本：按最终终态去重聚合逐条/逐步耗时（只读）。

背景（docs/design/refactor-case-execution-10x-20261218.md §4.1 / §6.2）：
- 活库 `test_results` 同时包含步骤行与重试行；不能按 `step_name='test_complete'`
  简单求和（retry_count=2 会写多行，且终态还可能是 test_error /
  timeout_attempt_N / error_attempt_N 等）。
- 新批次由 worker 写唯一终态 `case_final`（step_name='case_final',
  step_index=-1）；旧批次无 case_final 时回退「每用例按时间取最新终态行」。
- 支持离线 `--input rows.json`（不连库，单测/评审可复现）与活库查询
  `--database-url/--execution-id`（在 181 上使用）。

输出（--json）：逐条用例的最终状态/耗时/尝试次数、按状态计数、耗时 P50/P90、
逐步耗时聚合、重复终态（重试）用例列表、无 case_final 的旧批次标记；
可选 `--capacity-log` 解析容量远端 runner 分阶段时间戳（phase/stage）。

退出码：0 成功 / 3 参数或输入非法 / 4 运行错误。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[2]

CASE_FINAL_STEP_NAME = "case_final"
CASE_FINAL_STEP_INDEX = -1

# 旧批次的全部已知终态 step_name（Plan §3.1 / §11.2 第 1 条）
LEGACY_TERMINAL_STEP_NAMES = frozenset({
    "test_complete",
    "test_error",
    "sip_manager_unavailable",
    "preflight",
    "case_no_executable_steps",
    "step_resolution",
    "case_number_unhealable",
    "execution_cancelled",
    "case_not_active",
    "device_unresolved",
    "resource_busy",
    "case_error",
    "concurrent_error",
})
_ATTEMPT_STEP_RE = re.compile(r"^(?:timeout|error)_attempt_\d+$")
_CASE_FINAL_MARKERS = (CASE_FINAL_STEP_NAME,)
STATUS_KEYS = ("passed", "failed", "error", "skipped", "inconclusive", "timeout")


def _status_text(status: Any) -> str:
    value = getattr(status, "value", status)
    if value is None:
        return "unknown"
    text = str(value).strip().lower()
    return text or "unknown"


def _parse_ts(value: Any) -> Optional[float]:
    """把 datetime / ISO 字符串 / epoch 秒解析为 epoch 秒；无效返回 None。"""
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    text = str(value).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        pass
    normalized = text.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _is_legacy_terminal(row: dict) -> bool:
    step_name = str(row.get("step_name") or "")
    if step_name in LEGACY_TERMINAL_STEP_NAMES:
        return True
    return bool(_ATTEMPT_STEP_RE.match(step_name))


def _is_case_final(row: dict) -> bool:
    if str(row.get("step_name") or "") != CASE_FINAL_STEP_NAME:
        return False
    step_index = row.get("step_index")
    if step_index is None:
        return True
    try:
        return int(step_index) == CASE_FINAL_STEP_INDEX
    except (TypeError, ValueError):
        return False


def _row_sort_key(row: dict, index: int) -> tuple:
    """按时间先后（优先 end_time，其次 created_at/start_time）排序；缺失用输入序。"""
    ts = None
    for field in ("end_time", "created_at", "start_time"):
        candidate = _parse_ts(row.get(field))
        if candidate is not None:
            ts = candidate
            break
    row_id = row.get("id")
    try:
        id_sort = int(row_id) if row_id is not None else index
    except (TypeError, ValueError):
        id_sort = index
    return (ts if ts is not None else float("-inf"), id_sort, index)


def _duration(row: dict) -> float:
    try:
        value = row.get("duration")
        if value is None:
            return 0.0
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return 0.0


def percentile(values: Iterable[float], pct: float) -> Optional[float]:
    """线性插值分位数（pct∈[0,100]）；空列表返回 None。"""
    ordered = sorted(float(v) for v in values)
    if not ordered:
        return None
    if len(ordered) == 1:
        return round(ordered[0], 3)
    rank = (len(ordered) - 1) * (float(pct) / 100.0)
    lower = int(math.floor(rank))
    upper = int(math.ceil(rank))
    if lower == upper:
        return round(ordered[lower], 3)
    weight = rank - lower
    return round(ordered[lower] + (ordered[upper] - ordered[lower]) * weight, 3)


def dedupe_final_rows(rows: list[dict]) -> dict[str, Any]:
    """按每条用例的最终终态去重。

    Returns:
        {
          "cases": [ {test_case_id, status, duration, step_name, source,
                      attempts, raw_duration_sum, ...} ... ],
          "has_case_final": bool,
          "warnings": [...]
        }
    """
    ordered_rows: list[tuple[int, dict]] = [
        (idx, row) for idx, row in enumerate(rows or []) if isinstance(row, dict)
    ]
    by_case: dict[int, list[tuple[int, dict]]] = {}
    for idx, row in ordered_rows:
        case_id = row.get("test_case_id")
        try:
            case_key = int(case_id)
        except (TypeError, ValueError):
            continue
        by_case.setdefault(case_key, []).append((idx, row))

    finals_by_case: dict[int, tuple[int, dict]] = {}
    case_final_rows = [
        (idx, row) for idx, row in ordered_rows if _is_case_final(row)
    ]
    for idx, row in case_final_rows:
        try:
            case_key = int(row.get("test_case_id"))
        except (TypeError, ValueError):
            continue
        prev = finals_by_case.get(case_key)
        if prev is None or _row_sort_key(row, idx) >= _row_sort_key(prev[1], prev[0]):
            finals_by_case[case_key] = (idx, row)

    has_case_final = bool(finals_by_case)
    warnings: list[str] = []
    cases: list[dict[str, Any]] = []
    legacy_missing: list[int] = []

    for case_key in sorted(by_case):
        case_rows = by_case[case_key]
        final_pair = finals_by_case.get(case_key)
        source = "case_final"
        if final_pair is None:
            source = "legacy"
            terminal_rows = [
                (idx, row) for idx, row in case_rows if _is_legacy_terminal(row)
            ]
            if not terminal_rows:
                legacy_missing.append(case_key)
                continue
            terminal_rows.sort(key=lambda pair: _row_sort_key(pair[1], pair[0]))
            final_pair = terminal_rows[-1]

        final_idx, final_row = final_pair
        terminal_rows = [
            (idx, row) for idx, row in case_rows
            if _is_case_final(row) or _is_legacy_terminal(row)
        ]
        raw_duration_sum = round(sum(_duration(r) for _, r in terminal_rows), 3)
        entry: dict[str, Any] = {
            "test_case_id": case_key,
            "case_id": final_row.get("case_id"),
            "status": _status_text(final_row.get("status")),
            "duration": round(_duration(final_row), 3),
            "step_name": final_row.get("step_name"),
            "source": source,
            "terminal_rows": len(terminal_rows),
            "raw_duration_sum": raw_duration_sum,
            "retry_rows": max(0, len(terminal_rows) - 1),
        }
        if final_row.get("error_message"):
            entry["error_message"] = str(final_row.get("error_message"))[:300]
        cases.append(entry)

    if legacy_missing:
        warnings.append(
            f"{len(legacy_missing)} case(s) have no terminal row: {legacy_missing[:20]}"
        )
    if not has_case_final and cases:
        warnings.append("legacy batch without case_final: using latest terminal row per case")
    return {
        "cases": cases,
        "has_case_final": has_case_final,
        "warnings": warnings,
        "cases_without_terminal": legacy_missing,
    }


def _step_duration_breakdown(rows: Iterable[dict]) -> dict[str, dict[str, Any]]:
    """逐步耗时聚合（同一执行内所有行，用于定位固定开销热点）。"""
    buckets: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        step_name = str(row.get("step_name") or "(none)")
        duration = _duration(row)
        bucket = buckets.setdefault(
            step_name, {"count": 0, "total_duration": 0.0, "durations": []},
        )
        bucket["count"] += 1
        bucket["total_duration"] += duration
        bucket["durations"].append(duration)
    result: dict[str, dict[str, Any]] = {}
    for step_name, bucket in buckets.items():
        durations = bucket.pop("durations")
        result[step_name] = {
            "count": bucket["count"],
            "total_duration": round(bucket["total_duration"], 3),
            "max_duration": round(max(durations), 3) if durations else 0.0,
            "p50": percentile(durations, 50),
        }
    return dict(sorted(result.items(), key=lambda kv: kv[1]["total_duration"], reverse=True))


def build_report(
    rows: list[dict],
    *,
    execution: Optional[dict] = None,
) -> dict[str, Any]:
    """生成完整报告（纯函数，离线可测）。"""
    deduped = dedupe_final_rows(rows)
    cases = deduped["cases"]
    status_counts = {key: 0 for key in STATUS_KEYS}
    for case in cases:
        status = case["status"]
        key = status if status in status_counts else "other"
        status_counts[key] = status_counts.get(key, 0) + 1

    durations = [case["duration"] for case in cases]
    total_duration = round(sum(durations), 3)
    report: dict[str, Any] = {
        "execution": execution or {},
        "summary": {
            "total_cases": len(cases),
            "status_counts": status_counts,
            "duration_total": total_duration,
            "raw_duration_total": round(sum(c["raw_duration_sum"] for c in cases), 3),
            "duration_mean": round(total_duration / len(cases), 3) if cases else None,
            "duration_min": round(min(durations), 3) if durations else None,
            "duration_max": round(max(durations), 3) if durations else None,
            "duration_p50": percentile(durations, 50),
            "duration_p90": percentile(durations, 90),
            "has_case_final": deduped["has_case_final"],
            "cases_with_retries": [c["test_case_id"] for c in cases if c["retry_rows"] > 0],
            "cases_without_terminal": deduped["cases_without_terminal"],
            "warnings": deduped["warnings"],
        },
        "step_breakdown": _step_duration_breakdown(rows),
        "cases": sorted(cases, key=lambda c: c["duration"], reverse=True),
    }
    return report


# ---------------------------------------------------------------------------
# 容量远端 runner 分阶段时间戳拆解（容忍多种日志格式）
# ---------------------------------------------------------------------------

_PHASE_RE = re.compile(
    r"(?:phase|stage|step|阶段)\s*[=:]\s*([A-Za-z0-9_.\-]+)"
    r"|\[([A-Za-z0-9_.\-]+)\]\s*(?:start|begin|end|done|ready|ok|stage)",
    re.IGNORECASE,
)
_TS_EPOCH_RE = re.compile(r"\b(?:ts|t|time|epoch)\s*[=:]\s*(\d{9,}(?:\.\d+)?)")
_TS_ISO_RE = re.compile(
    r"\b(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?)"
)


def parse_capacity_timeline(text: str) -> dict[str, Any]:
    """从容量 runner 日志提取分阶段时间戳并计算各段耗时。

    识别两类时间戳：``ts=<epoch>`` 或 ISO 时间；阶段名来自
    ``phase=<name>`` / ``stage=<name>`` / ``阶段=<name>``，或
    ``[stage] ...`` 形式的行。没有时间戳/阶段名的行忽略。
    """
    events: list[dict[str, Any]] = []
    for line_no, line in enumerate((text or "").splitlines(), start=1):
        phase_match = _PHASE_RE.search(line)
        if not phase_match:
            continue
        phase = phase_match.group(1) or phase_match.group(2)
        ts: Optional[float] = None
        epoch_match = _TS_EPOCH_RE.search(line)
        if epoch_match:
            ts = float(epoch_match.group(1))
        else:
            iso_match = _TS_ISO_RE.search(line)
            if iso_match:
                ts = _parse_ts(iso_match.group(1))
        if ts is None:
            continue
        events.append({"line": line_no, "phase": phase, "ts": ts})

    timeline: list[dict[str, Any]] = []
    prev_ts: Optional[float] = None
    for event in events:
        delta = None if prev_ts is None else round(event["ts"] - prev_ts, 3)
        timeline.append({**event, "delta_from_prev": delta})
        prev_ts = event["ts"]

    phases: dict[str, dict[str, Any]] = {}
    for idx, item in enumerate(timeline):
        nxt = timeline[idx + 1] if idx + 1 < len(timeline) else None
        duration = None if nxt is None else round(nxt["ts"] - item["ts"], 3)
        phase_entry = phases.setdefault(
            item["phase"], {"occurrences": 0, "total_seconds": 0.0},
        )
        phase_entry["occurrences"] += 1
        if duration is not None and duration >= 0:
            phase_entry["total_seconds"] = round(
                phase_entry["total_seconds"] + duration, 3,
            )
    total_span = None
    if len(timeline) >= 2:
        total_span = round(timeline[-1]["ts"] - timeline[0]["ts"], 3)
    return {
        "events": timeline,
        "phases": phases,
        "total_span_seconds": total_span,
    }


# ---------------------------------------------------------------------------
# 数据库读取（181 上用；本地离线用 --input）
# ---------------------------------------------------------------------------

def _resolve_database_url(explicit: Optional[str]) -> Optional[str]:
    if explicit:
        return explicit
    import os

    env_url = os.getenv("IPPBX_DATABASE_URL")
    if env_url:
        return env_url
    try:
        if str(PROJECT_ROOT) not in sys.path:
            sys.path.insert(0, str(PROJECT_ROOT))
        from app.config import get_settings

        settings = get_settings()
        return getattr(settings, "database_url", None) or None
    except Exception:
        return None


async def _fetch_db_rows(
    database_url: str,
    execution_ids: list[int],
    *,
    export_cases: bool = False,
) -> tuple[list[dict], list[dict], dict]:
    """从 PostgreSQL 读取 test_results（及可选 test_cases 导出）。"""
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool

    engine = create_async_engine(database_url, poolclass=NullPool)
    rows: list[dict] = []
    case_rows: list[dict] = []
    executions: dict[str, Any] = {}
    try:
        async with engine.connect() as conn:
            for execution_id in execution_ids:
                result = await conn.execute(
                    text(
                        "SELECT id, execution_id, test_case_id, status, step_name, "
                        "step_index, duration, error_message, start_time, end_time, "
                        "created_at FROM test_results WHERE execution_id = :eid "
                        "ORDER BY id ASC"
                    ),
                    {"eid": execution_id},
                )
                for mapping in result.mappings():
                    rows.append(dict(mapping))
                exec_result = await conn.execute(
                    text(
                        "SELECT id, batch_id, status, start_time, end_time, duration, "
                        "passed_count, failed_count, error_count, skipped_count, "
                        "inconclusive_count, total_cases FROM test_executions "
                        "WHERE id = :eid"
                    ),
                    {"eid": execution_id},
                )
                exec_row = exec_result.mappings().first()
                if exec_row:
                    executions[str(execution_id)] = dict(exec_row)
                if export_cases:
                    case_result = await conn.execute(
                        text(
                            "SELECT test_case_id, COALESCE(MAX(case_id), '') AS case_id, "
                            "COALESCE(MAX(case_name), '') AS case_name, "
                            "COALESCE(MAX(verify_method), '') AS verify_method, "
                            "COALESCE(MAX(timeout_sec), 0) AS timeout_sec, "
                            "COALESCE(MAX(retry_count), 0) AS retry_count, "
                            "COALESCE(MAX(is_concurrent::text), '') AS is_concurrent, "
                            "COALESCE(MAX(caller_number), '') AS caller_number, "
                            "COALESCE(MAX(callee_number), '') AS callee_number, "
                            "MAX(steps::text) AS steps_json "
                            "FROM test_results r LEFT JOIN test_cases c "
                            "ON c.id = r.test_case_id "
                            "WHERE r.execution_id = :eid GROUP BY r.test_case_id "
                            "ORDER BY r.test_case_id"
                        ),
                        {"eid": execution_id},
                    )
                    for mapping in case_result.mappings():
                        item = dict(mapping)
                        if isinstance(item.get("steps_json"), str):
                            try:
                                item["steps"] = json.loads(item["steps_json"])
                            except ValueError:
                                item["steps"] = None
                        item.pop("steps_json", None)
                        case_rows.append(item)
    finally:
        await engine.dispose()
    return rows, case_rows, executions


def _json_default(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _load_input(path: Path) -> tuple[list[dict], Optional[dict]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, list):
        return payload, None
    if isinstance(payload, dict):
        rows = payload.get("rows")
        if rows is None:
            rows = payload.get("results")
        if not isinstance(rows, list):
            raise ValueError("input JSON must contain a 'rows' list")
        return rows, payload.get("execution")
    raise ValueError("input JSON must be a list or object with 'rows'")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="T-000: aggregate per-case timing by final terminal row (dedupe)",
    )
    parser.add_argument("--input", type=Path, help="offline rows JSON file (no DB)")
    parser.add_argument("--database-url", default=None, help="override IPPBX_DATABASE_URL")
    parser.add_argument(
        "--execution-id", action="append", default=[],
        help="execution id(s) to analyze; repeatable or comma-separated",
    )
    parser.add_argument("--out", type=Path, help="write JSON report to file")
    parser.add_argument("--json", action="store_true", help="print JSON report to stdout")
    parser.add_argument(
        "--export-cases", type=Path,
        help="export per-case params/steps from live DB for the given execution(s)",
    )
    parser.add_argument(
        "--capacity-log", action="append", type=Path, default=[],
        help="capacity runner raw log(s) to split phase timestamps",
    )
    return parser


def _parse_execution_ids(raw: list[str]) -> list[int]:
    ids: list[int] = []
    for item in raw:
        for part in str(item).split(","):
            part = part.strip()
            if not part:
                continue
            if not part.isdigit():
                raise ValueError(f"invalid execution id: {part!r}")
            ids.append(int(part))
    return ids


def main(argv: Optional[list[str]] = None) -> int:
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 3 if exc.code not in (0, None) else 0

    capacity_reports: dict[str, Any] = {}
    try:
        for log_path in args.capacity_log or []:
            if not log_path.exists():
                raise ValueError(f"capacity log not found: {log_path}")
            capacity_reports[str(log_path)] = parse_capacity_timeline(
                log_path.read_text(encoding="utf-8", errors="replace")
            )
        if args.input:
            if not args.input.exists():
                raise ValueError(f"input file not found: {args.input}")
            rows, execution = _load_input(args.input)
            case_rows: list[dict] = []
            executions: dict[str, Any] = {}
            report = build_report(rows, execution=execution)
        else:
            execution_ids = _parse_execution_ids(args.execution_id)
            if not execution_ids:
                raise ValueError("--execution-id or --input is required")
            database_url = _resolve_database_url(args.database_url)
            if not database_url:
                raise ValueError("database URL is not configured")
            rows, case_rows, executions = asyncio.run(
                _fetch_db_rows(
                    database_url, execution_ids, export_cases=bool(args.export_cases),
                )
            )
            report = build_report(
                rows, execution={"executions": executions} if len(executions) > 1 else (
                    next(iter(executions.values())) if executions else {}
                ),
            )
            report["execution_ids"] = execution_ids
            if args.export_cases:
                args.export_cases.parent.mkdir(parents=True, exist_ok=True)
                args.export_cases.write_text(
                    json.dumps(case_rows, ensure_ascii=False, indent=2, default=_json_default),
                    encoding="utf-8",
                )
                report["exported_cases"] = {
                    "path": str(args.export_cases), "count": len(case_rows),
                }
    except ValueError as exc:
        print(f"invalid input: {exc}", file=sys.stderr)
        return 3
    except Exception as exc:  # noqa: BLE001
        print(f"case_timing_report failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 4

    if capacity_reports:
        report["capacity_timelines"] = capacity_reports

    payload = json.dumps(report, ensure_ascii=False, indent=2, default=_json_default)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(payload, encoding="utf-8")
    if args.json or not args.out:
        print(payload)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
