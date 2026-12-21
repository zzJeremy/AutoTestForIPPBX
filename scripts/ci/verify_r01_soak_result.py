#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""离线核验 R-01 24h soak 最终产物（summary/采样/周期负载/lease 释放/journal 断言）。

默认只读本地文件；仅在未传 `--journal-file` 时调用 `journalctl -u <unit>`
（可用 `--no-journal-scan` 显式跳过并记录 skipped）。脚本不修改任何产物、
不释放 lease、不触碰设备。

退出码：0 pass / 1 fail（产物缺失或不满足验收） / 3 invalid-input。
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SOAK_DIR = PROJECT_ROOT / "data" / "soak"
DEFAULT_SUMMARY = DEFAULT_SOAK_DIR / "r01-soak-24h-20261216.summary.json"
DEFAULT_SAMPLES = DEFAULT_SOAK_DIR / "r01-soak-24h-20261216.jsonl"
DEFAULT_WORKLOAD = DEFAULT_SOAK_DIR / "r01-workload-24h.jsonl"
DEFAULT_LEASE_RELEASE = DEFAULT_SOAK_DIR / "r01-lease-release.json"
DEFAULT_LEASE_LOCK = Path("/var/lock/atip-198.51.100.6.lock")
DEFAULT_JOURNAL_UNIT = "ippbx-test-sip"

JOURNAL_FORBIDDEN_RE = re.compile(
    r"pj_thread_this|pjsua_call|Assertion|SIGABRT|segfault|core dumped",
    re.IGNORECASE,
)
MIN_SAMPLES = 280
MIN_WORKLOAD_BATCHES = 23
MIN_SPAN_SECONDS = 86000.0
MAX_SPAN_SECONDS = 90000.0


def _load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            raw = line.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path.name}:{lineno}: invalid JSON: {exc.msg}") from exc
            if not isinstance(obj, dict):
                raise ValueError(f"{path.name}:{lineno}: expected JSON object")
            records.append(obj)
    return records


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _find_bool_key(obj: Any, key: str) -> bool:
    """递归查找指定 bool 字段（兼容 atip --json 的顶层或 summary 嵌套）。"""
    if isinstance(obj, dict):
        value = obj.get(key)
        if isinstance(value, bool):
            return value
        for child in obj.values():
            if _find_bool_key(child, key):
                return True
    elif isinstance(obj, list):
        for child in obj:
            if _find_bool_key(child, key):
                return True
    return False


def _verify_summary(summary_path: Path, samples_path: Path) -> tuple[dict[str, Any], list[str]]:
    failures: list[str] = []
    info: dict[str, Any] = {"summary_path": str(summary_path), "samples_path": str(samples_path)}
    if not summary_path.is_file():
        return info, ["summary_missing"]
    try:
        summary = _load_json(summary_path)
    except (OSError, ValueError) as exc:
        return info, [f"summary_invalid: {type(exc).__name__}"]
    if not isinstance(summary, dict):
        return info, ["summary_not_object"]

    info.update({
        "schema_version": summary.get("schema_version"),
        "mode": summary.get("mode"),
        "pid": summary.get("pid"),
        "samples_count": summary.get("samples_count"),
        "sample_errors": summary.get("sample_errors"),
        "calls_attempted": summary.get("calls_attempted"),
        "calls_ok": summary.get("calls_ok"),
        "calls_failed": summary.get("calls_failed"),
        "process_alive": summary.get("process_alive"),
        "rss_start_bytes": summary.get("rss_start_bytes"),
        "rss_peak_bytes": summary.get("rss_peak_bytes"),
        "rss_end_bytes": summary.get("rss_end_bytes"),
        "rss_delta_bytes": summary.get("rss_delta_bytes"),
        "keepalive_start": summary.get("keepalive_start"),
        "keepalive_end": summary.get("keepalive_end"),
        "keepalive_delta": summary.get("keepalive_delta"),
        "generation_start": summary.get("generation_start"),
        "generation_end": summary.get("generation_end"),
        "generation_changes": summary.get("generation_changes"),
        "recycle_requested_seen": summary.get("recycle_requested_seen"),
        "exit_requested_seen": summary.get("exit_requested_seen"),
        "acceptance": summary.get("acceptance"),
    })

    if summary.get("schema_version") != 1:
        failures.append("summary_schema_version")
    if summary.get("mode") != "soak":
        failures.append("summary_mode_not_soak")
    if summary.get("process_alive") is not True:
        failures.append("process_not_alive")
    if int(summary.get("sample_errors") or 0) != 0:
        failures.append("sample_errors")
    if int(summary.get("calls_failed") or 0) != 0:
        failures.append("calls_failed")
    if int(summary.get("calls_attempted") or 0) != 0:
        failures.append("unexpected_calls_in_soak_summary")
    acceptance = summary.get("acceptance")
    if not isinstance(acceptance, dict) or acceptance.get("passed") is not True:
        failures.append("acceptance_not_passed")
    elif acceptance.get("failures"):
        failures.append("acceptance_failures_present")

    samples_count = int(summary.get("samples_count") or 0)
    if samples_count < MIN_SAMPLES:
        failures.append("samples_count_below_minimum")

    started = _parse_iso(summary.get("started_at"))
    ended = _parse_iso(summary.get("ended_at"))
    span_s = None
    if started is None or ended is None:
        failures.append("summary_timestamps_invalid")
    else:
        span_s = (ended - started).total_seconds()
        if span_s < MIN_SPAN_SECONDS or span_s > MAX_SPAN_SECONDS:
            failures.append("soak_span_out_of_range")
    info["started_at"] = summary.get("started_at")
    info["ended_at"] = summary.get("ended_at")
    info["span_seconds"] = round(span_s, 3) if span_s is not None else None

    if not samples_path.is_file():
        failures.append("samples_missing")
        return info, failures
    try:
        samples = _load_jsonl(samples_path)
    except (OSError, ValueError) as exc:
        failures.append(f"samples_invalid: {type(exc).__name__}")
        return info, failures
    sample_rows = [r for r in samples if r.get("type") == "sample"]
    sample_errors = [r for r in sample_rows if r.get("error")]
    info["sample_lines"] = len(samples)
    info["sample_rows"] = len(sample_rows)
    info["sample_row_errors"] = len(sample_errors)
    if len(sample_rows) != samples_count:
        failures.append("samples_count_mismatch")
    if sample_errors:
        failures.append("sample_row_errors")
    if sample_rows:
        first_ts = _parse_iso(sample_rows[0].get("timestamp"))
        last_ts = _parse_iso(sample_rows[-1].get("timestamp"))
        if first_ts is None or last_ts is None:
            failures.append("sample_timestamps_invalid")
        elif first_ts != started or last_ts != ended:
            failures.append("summary_samples_timestamps_mismatch")
    return info, failures


def _verify_workload(path: Path) -> tuple[dict[str, Any], list[str]]:
    failures: list[str] = []
    info: dict[str, Any] = {"workload_path": str(path)}
    if not path.is_file():
        return info, ["workload_missing"]
    try:
        records = _load_jsonl(path)
    except (OSError, ValueError) as exc:
        return info, [f"workload_invalid: {type(exc).__name__}"]

    usable = [r for r in records if "error" not in r]
    errors = [r for r in records if r.get("error")]
    batches = [r.get("batch") for r in usable]
    bad_batches = [
        r for r in usable
        if r.get("calls_ok") != 100 or r.get("calls_failed") != 0
    ]
    timestamps = [_parse_iso(r.get("timestamp")) for r in usable]
    previous_dt: datetime | None = None
    non_monotonic = 0
    for dt in timestamps:
        if dt is None:
            non_monotonic += 1
            continue
        if previous_dt is not None and dt < previous_dt:
            non_monotonic += 1
        previous_dt = dt
    durations_ok = all(
        isinstance(r.get("duration_s"), (int, float))
        and not isinstance(r.get("duration_s"), bool)
        and 0 < float(r["duration_s"]) < 900
        for r in usable
    )
    info.update({
        "records": len(records),
        "valid_batches": len(usable),
        "error_records": len(errors),
        "calls_ok_total": sum(int(r.get("calls_ok") or 0) for r in usable),
        "bad_batches": len(bad_batches),
        "batches_contiguous": batches == list(range(len(usable))),
        "timestamps_monotonic": non_monotonic == 0,
        "durations_ok": durations_ok,
    })
    if errors:
        failures.append("workload_error_records")
    if len(usable) < MIN_WORKLOAD_BATCHES:
        failures.append("workload_batches_below_minimum")
    if bad_batches:
        failures.append("workload_batch_failures")
    if batches != list(range(len(usable))):
        failures.append("workload_batches_not_contiguous")
    if non_monotonic:
        failures.append("workload_timestamps_not_monotonic")
    if not durations_ok:
        failures.append("workload_durations_invalid")
    return info, failures


def _verify_lease(
    release_path: Path,
    lock_path: Path,
) -> tuple[dict[str, Any], list[str]]:
    failures: list[str] = []
    info: dict[str, Any] = {
        "lease_release_path": str(release_path),
        "lease_lock_path": str(lock_path),
    }
    if not release_path.is_file():
        failures.append("lease_release_missing")
    else:
        try:
            payload = _load_json(release_path)
            released = _find_bool_key(payload, "released")
            info["released_field"] = released
            if not released:
                failures.append("lease_release_not_true")
        except (OSError, ValueError) as exc:
            failures.append(f"lease_release_invalid: {type(exc).__name__}")
    lock_present = lock_path.exists()
    info["lease_lock_present"] = lock_present
    if lock_present:
        failures.append("lease_lock_present")
    return info, failures


def _scan_journal_text(text: str) -> tuple[int, list[str]]:
    hits: list[str] = []
    for line in text.splitlines():
        if JOURNAL_FORBIDDEN_RE.search(line):
            hits.append(line.strip()[:200])
    return len(hits), hits[:3]


def _run_journalctl(unit: str, since: str | None) -> tuple[str, str | None]:
    cmd = ["journalctl", "-u", unit, "--no-pager"]
    if since:
        cmd.extend(["--since", since])
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except FileNotFoundError:
        return "", "journalctl_missing"
    except subprocess.TimeoutExpired:
        return "", "journalctl_timeout"
    if proc.returncode != 0:
        return "", f"journalctl_exit_{proc.returncode}"
    return proc.stdout or "", None


def verify(
    *,
    summary_path: Path,
    samples_path: Path,
    workload_path: Path,
    lease_release_path: Path,
    lease_lock_path: Path,
    journal_unit: str = DEFAULT_JOURNAL_UNIT,
    journal_since: str | None = None,
    journal_text: str | None = None,
    journal_file: Path | None = None,
    scan_journal: bool = True,
) -> dict[str, Any]:
    failures: list[str] = []
    summary_info, summary_failures = _verify_summary(summary_path, samples_path)
    workload_info, workload_failures = _verify_workload(workload_path)
    lease_info, lease_failures = _verify_lease(lease_release_path, lease_lock_path)
    failures.extend(summary_failures)
    failures.extend(workload_failures)
    failures.extend(lease_failures)

    journal_info: dict[str, Any] = {
        "unit": journal_unit,
        "since": journal_since,
        "checked": False,
        "hits": None,
    }
    journal_error: str | None = None
    if not scan_journal:
        journal_info["status"] = "skipped"
    else:
        if journal_text is None and journal_file is not None:
            try:
                journal_text = journal_file.read_text(encoding="utf-8", errors="replace")
            except OSError:
                journal_error = "journal_file_unreadable"
        elif journal_text is None:
            if journal_since is None:
                journal_since = summary_info.get("started_at")
                journal_info["since"] = journal_since
            journal_text, journal_error = _run_journalctl(journal_unit, journal_since)
        if journal_error:
            journal_info["error"] = journal_error
            failures.append("journal_scan_unavailable")
        else:
            count, examples = _scan_journal_text(journal_text or "")
            journal_info.update({
                "checked": True,
                "status": "pass" if count == 0 else "fail",
                "hits": count,
                "examples": examples,
            })
            if count:
                failures.append("journal_assertion_hits")

    return {
        "status": "pass" if not failures else "fail",
        "failures": failures,
        "summary": summary_info,
        "workload": workload_info,
        "lease": lease_info,
        "journal": journal_info,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="核验 R-01 24h soak 最终产物（只读，不释放 lease/不触碰设备）"
    )
    parser.add_argument("--summary", default=str(DEFAULT_SUMMARY))
    parser.add_argument("--samples", default=str(DEFAULT_SAMPLES))
    parser.add_argument("--workload", default=str(DEFAULT_WORKLOAD))
    parser.add_argument("--lease-release", default=str(DEFAULT_LEASE_RELEASE))
    parser.add_argument("--lease-lock", default=str(DEFAULT_LEASE_LOCK))
    parser.add_argument("--journal-unit", default=DEFAULT_JOURNAL_UNIT)
    parser.add_argument(
        "--journal-since",
        default=None,
        help="journalctl --since（默认 summary.started_at）",
    )
    parser.add_argument("--journal-file", default=None, help="离线 journal 文本文件（替代 journalctl）")
    parser.add_argument("--no-journal-scan", action="store_true", help="跳过 journal 断言扫描")
    parser.add_argument("--json", action="store_true", help="输出 JSON（默认即 JSON）")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 3 if exc.code else 0
    result = verify(
        summary_path=Path(args.summary),
        samples_path=Path(args.samples),
        workload_path=Path(args.workload),
        lease_release_path=Path(args.lease_release),
        lease_lock_path=Path(args.lease_lock),
        journal_unit=args.journal_unit,
        journal_since=args.journal_since,
        journal_file=Path(args.journal_file) if args.journal_file else None,
        scan_journal=not args.no_journal_scan,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if result["status"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
