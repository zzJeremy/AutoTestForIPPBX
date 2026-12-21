#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R-01-A pjsua2 keepalive / RSS 检查与 24h soak 采样器（可离线导入）。

用法（真机运行必须先用 `scripts/atip lease <device> acquire --restore-plan ...`）：
    # 100 呼内存检查（真实 SipManager，非 mock）
    venv/bin/python scripts/r01_keepalive_check.py --mode hundred \
        --calls 100 --device 198.51.100.6 --require-lease \
        --socket-path /run/sipp/manager.sock \
        --registrar 198.51.100.6:5060 --to-uri sip:6000@198.51.100.6 \
        --output data/soak/r01-100.jsonl --summary data/soak/r01-100.summary.json

    # 只打印计划，不连接 SipManager/设备
    venv/bin/python scripts/r01_keepalive_check.py --mode hundred --dry-run

    # 24h 采样器（也可用 scripts/r01_soak_window.py，默认 dry-run）
    venv/bin/python scripts/r01_keepalive_check.py --mode soak \
        --duration 86400 --interval 300 --pid <sip_manager_pid> \
        --output data/soak/r01-soak.jsonl --summary data/soak/r01-soak.summary.json

退出码：0 pass / 1 fail（验收失败或调用失败） / 2 blocked（租约/环境/连接不满足） / 3 invalid-input。
本脚本只使用标准库；`app.protocol.sip.sip_client` 仅在真正执行时延迟导入。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

PROJECT_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_SOCKET = os.environ.get("IPPBX_SIP_SOCKET_PATH", "/run/sipp/manager.sock")
_EXIT_PASS = 0
_EXIT_FAIL = 1
_EXIT_BLOCKED = 2
_EXIT_INVALID = 3


# ---------------------------------------------------------------------------
# 采样 / 汇总（纯函数，离线可测）
# ---------------------------------------------------------------------------

def parse_vm_rss_bytes(status_text: str) -> int:
    """从 /proc/<pid>/status 文本解析 VmRSS（字节）；缺失/非法返回 0。"""
    for line in status_text.splitlines():
        if not line.startswith("VmRSS:"):
            continue
        parts = line.split()
        if len(parts) < 2:
            return 0
        try:
            return max(0, int(parts[1])) * 1024
        except ValueError:
            return 0
    return 0


def read_pid_rss_bytes(pid: int | str, proc_root: str = "/proc") -> int:
    path = Path(proc_root) / str(pid) / "status"
    try:
        return parse_vm_rss_bytes(path.read_text(encoding="utf-8"))
    except OSError:
        return 0


def is_pid_alive(pid: int | str, proc_root: str = "/proc") -> bool:
    return (Path(proc_root) / str(pid)).exists()


def sample_snapshot(
    stats: dict | None,
    *,
    pid: int | None = None,
    proc_root: str = "/proc",
    now: float | None = None,
    timestamp: str | None = None,
) -> dict:
    """把一次 get_keepalive_stats/文件快照归一为采样记录。"""
    stats = stats if isinstance(stats, dict) else {}
    manager = stats.get("manager") if isinstance(stats.get("manager"), dict) else {}
    pid_rss = read_pid_rss_bytes(pid, proc_root) if pid is not None else 0
    rss_bytes = pid_rss or int(stats.get("rss_bytes") or 0)
    by_type = stats.get("by_type")
    return {
        "type": "sample",
        "timestamp": timestamp or datetime.now(timezone.utc).isoformat(),
        "monotonic": now,
        "pid": pid,
        "rss_bytes": rss_bytes,
        "rss_mb": round(rss_bytes / (1024 * 1024), 3),
        "keepalive_count": int(stats.get("count") or 0),
        "keepalive_by_type": dict(by_type) if isinstance(by_type, dict) else {},
        "calls_registered": int(stats.get("calls_registered") or 0),
        "generation": stats.get("generation"),
        "uptime_seconds": stats.get("uptime_seconds"),
        "recycle_requested": bool(stats.get("recycle_requested", False)),
        "recycle_reason": stats.get("recycle_reason"),
        "ua_count": int(manager.get("ua_count", stats.get("ua_count", 0)) or 0),
        "in_call": int(stats.get("in_call", 0) or 0),
        "busy": bool(manager.get("busy", stats.get("busy", False))),
        "exit_requested": bool(manager.get("exit_requested", stats.get("exit_requested", False))),
        "error": stats.get("_error"),
        "source": "pid+stats" if pid is not None else "stats",
    }


def summarize_samples(
    samples: list[dict],
    call_records: list[dict] | None = None,
    *,
    mode: str = "hundred",
    target: str = "",
    device: str = "",
    started_at: str | None = None,
    ended_at: str | None = None,
    pid: int | None = None,
    process_alive: bool | None = None,
) -> dict:
    """汇总 start/peak/end、增量、回收事件与调用计数。"""
    rows = [s for s in samples if isinstance(s, dict) and s.get("type", "sample") == "sample"]
    calls = [c for c in (call_records or []) if isinstance(c, dict)]

    def _rss(row: dict) -> int:
        return int(row.get("rss_bytes") or 0)

    def _ka(row: dict) -> int:
        return int(row.get("keepalive_count") or 0)

    rss_start = _rss(rows[0]) if rows else 0
    rss_peak = max((_rss(r) for r in rows), default=0)
    rss_end = _rss(rows[-1]) if rows else 0
    ka_start = _ka(rows[0]) if rows else 0
    ka_peak = max((_ka(r) for r in rows), default=0)
    ka_end = _ka(rows[-1]) if rows else 0
    generations = [r.get("generation") for r in rows if r.get("generation") is not None]
    generation_changes = sum(
        1 for prev, cur in zip(generations, generations[1:]) if prev != cur
    )

    recycle_events: list[dict] = []
    prev_requested = False
    for idx, row in enumerate(rows):
        requested = bool(row.get("recycle_requested"))
        if requested and not prev_requested:
            recycle_events.append({
                "sample_index": idx,
                "timestamp": row.get("timestamp"),
                "reason": row.get("recycle_reason"),
                "keepalive_count": _ka(row),
                "rss_bytes": _rss(row),
                "generation": row.get("generation"),
            })
        prev_requested = requested

    calls_ok = sum(1 for c in calls if c.get("ok"))
    calls_failed = len(calls) - calls_ok
    sample_errors = sum(1 for r in rows if r.get("error"))
    out = {
        "schema_version": 1,
        "mode": mode,
        "target": target,
        "device": device,
        "pid": pid,
        "started_at": started_at or (rows[0].get("timestamp") if rows else None),
        "ended_at": ended_at or (rows[-1].get("timestamp") if rows else None),
        "samples_count": len(rows),
        "sample_errors": sample_errors,
        "rss_start_bytes": rss_start,
        "rss_peak_bytes": rss_peak,
        "rss_end_bytes": rss_end,
        "rss_delta_bytes": rss_end - rss_start,
        "rss_peak_delta_bytes": rss_peak - rss_start,
        "keepalive_start": ka_start,
        "keepalive_peak": ka_peak,
        "keepalive_end": ka_end,
        "keepalive_delta": ka_end - ka_start,
        "generation_start": generations[0] if generations else None,
        "generation_end": generations[-1] if generations else None,
        "generation_changes": generation_changes,
        "recycle_requested_seen": any(bool(r.get("recycle_requested")) for r in rows),
        "recycle_events": recycle_events,
        "exit_requested_seen": any(bool(r.get("exit_requested")) for r in rows),
        "calls_attempted": len(calls),
        "calls_ok": calls_ok,
        "calls_failed": calls_failed,
        "process_alive": process_alive,
    }
    return out


def evaluate_acceptance(
    summary: dict,
    *,
    max_rss_delta_bytes: int | None = None,
    expected_calls: int | None = None,
) -> dict:
    """纯函数验收：进程存活/调用失败/RSS 增量/采样错误。"""
    failures: list[str] = []
    if summary.get("process_alive") is False:
        failures.append("process_exited")
    if int(summary.get("sample_errors") or 0) > 0:
        failures.append("sample_errors")
    if int(summary.get("calls_failed") or 0) > 0:
        failures.append("calls_failed")
    if expected_calls is not None and int(summary.get("calls_attempted") or 0) != expected_calls:
        failures.append("calls_attempted_mismatch")
    if max_rss_delta_bytes is not None:
        if int(summary.get("rss_delta_bytes") or 0) > max_rss_delta_bytes:
            failures.append("rss_delta_exceeded")
    return {"passed": not failures, "failures": failures}


# ---------------------------------------------------------------------------
# 租约预检（fail-closed）
# ---------------------------------------------------------------------------

def _lease_status_from_entries(
    entries: list[dict] | None,
    device: str,
    *,
    now: float,
    agent: str = "",
    source: str,
) -> dict:
    for entry in entries or []:
        if not isinstance(entry, dict) or entry.get("device") != device:
            continue
        expired = entry.get("expired")
        if expired is None:
            try:
                expired = now > float(entry.get("expires_at", 0))
            except (TypeError, ValueError):
                expired = True
        if expired:
            continue
        if agent and entry.get("agent") != agent:
            return {
                "ok": False,
                "device": device,
                "source": source,
                "lease": entry,
                "reason": f"lease_held_by={entry.get('agent')}",
            }
        return {
            "ok": True,
            "device": device,
            "source": source,
            "lease": entry,
            "reason": "active",
        }
    return {
        "ok": False,
        "device": device,
        "source": source,
        "lease": None,
        "reason": "no_active_lease",
    }


def _read_lock_lease(device: str, lock_dir: str | None, *, now: float, agent: str) -> dict:
    base = Path(lock_dir or os.environ.get("ATIP_LOCK_DIR", "/var/lock"))
    info_path = base / f"atip-{device}.lock" / "info.json"
    try:
        info = json.loads(info_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        info = None
    if not isinstance(info, dict):
        info = None
    entries = [info] if info else []
    return _lease_status_from_entries(entries, device, now=now, agent=agent, source="lock-file")


def check_active_lease(
    device: str,
    *,
    agent: str = "",
    now: float | None = None,
    lock_dir: str | None = None,
    atip_root: str | None = None,
    use_atip: bool = True,
    runner: Callable[..., Any] | None = None,
    timeout: float = 10.0,
) -> dict:
    """检查设备活跃租约：优先解析 `atip --json lease <device> status`，失败回退锁文件。"""
    device = (device or "").strip()
    if not device:
        return {
            "ok": False,
            "device": device,
            "source": "none",
            "lease": None,
            "reason": "device_not_specified",
        }
    now = time.time() if now is None else now
    if use_atip:
        run = runner or subprocess.run
        root = Path(atip_root or PROJECT_ROOT)
        try:
            proc = run(
                [sys.executable, "-m", "atip", "--json", "lease", device, "status"],
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            if getattr(proc, "returncode", 1) == 0:
                payload = json.loads(getattr(proc, "stdout", "") or "{}")
                leases = (payload.get("summary") or {}).get("leases")
                if isinstance(leases, list):
                    result = _lease_status_from_entries(
                        leases, device, now=now, agent=agent, source="atip"
                    )
                    if result["ok"] or result["reason"].startswith("lease_held_by"):
                        return result
        except Exception:
            pass
    return _read_lock_lease(device, lock_dir, now=now, agent=agent)


# ---------------------------------------------------------------------------
# 计划 / 执行引擎
# ---------------------------------------------------------------------------

def _output_paths(mode: str, output: str, summary: str) -> tuple[str, str]:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    jsonl = Path(output or (PROJECT_ROOT / "data" / "soak" / f"r01_{mode}_{stamp}.jsonl"))
    summary_path = Path(summary) if summary else jsonl.with_suffix(".summary.json")
    return str(jsonl), str(summary_path)


def build_plan(args: argparse.Namespace, *, default_duration: float = 0.0) -> dict:
    mode = args.mode
    calls = int(args.calls) if args.calls is not None else (100 if mode == "hundred" else 0)
    if mode == "soak":
        duration = float(args.duration if args.duration is not None else default_duration or 86400.0)
    else:
        duration = float(args.duration or 0.0)
    if args.interval is not None:
        interval = float(args.interval)
    else:
        interval = 0.0 if mode == "hundred" else 300.0
    jsonl, summary_path = _output_paths(mode, args.output, args.summary)
    device = args.device or _host_of(args.target) or _host_of(args.registrar)
    return {
        "dry_run": bool(args.dry_run),
        "mode": mode,
        "calls": calls if mode == "hundred" else 0,
        "duration_seconds": duration if mode == "soak" else 0.0,
        "interval_seconds": interval,
        "socket_path": args.socket_path,
        "stats_file": args.stats_file,
        "pid": args.pid,
        "device": device,
        "target": args.target,
        "registrar": args.registrar,
        "to_uri": args.to_uri,
        "callee": args.callee,
        "extension": args.extension,
        "call_hold_seconds": args.call_hold,
        "require_lease": bool(args.require_lease),
        "output_jsonl": jsonl,
        "output_summary": summary_path,
        "max_rss_delta_bytes": (
            int(args.max_rss_delta_mb * 1024 * 1024)
            if args.max_rss_delta_mb is not None
            else None
        ),
    }


def _host_of(value: str) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    if "://" in text:
        text = text.split("://", 1)[1]
    if "@" in text:
        text = text.rsplit("@", 1)[1]
    if ":" in text:
        host, port = text.rsplit(":", 1)
        if port.isdigit():
            return host
    return text


def _stats_from_file(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


async def default_call_cycle(
    client,
    index: int,
    *,
    extension: str,
    password: str,
    registrar: str,
    to_uri: str,
    call_hold: float = 0.2,
    sleep=asyncio.sleep,
) -> dict:
    """一次完整真实调用周期：create UA -> make_call -> hold -> hangup -> destroy UA。"""
    created = False
    try:
        await client.create_terminal(extension, password, registrar)
        created = True
        call_id = await client.make_call(extension, to_uri)
        if call_hold > 0:
            await sleep(call_hold)
        await client.hangup(extension, call_id)
        return {"ok": True, "call_id": call_id, "iteration": index}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "iteration": index}
    finally:
        if created:
            try:
                await client.destroy_terminal(extension)
            except Exception:
                pass


async def run_hundred(
    client=None,
    *,
    fetch_stats: Callable[[], Awaitable[dict]] | None = None,
    calls: int = 100,
    sample_interval: float = 0.0,
    call_cycle: Callable[[int], Awaitable[dict]] | None = None,
    pid: int | None = None,
    proc_root: str = "/proc",
    on_record: Callable[[dict], None] | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep=asyncio.sleep,
) -> dict:
    """驱动 calls 次调用并在前/中/后采样；返回 samples/calls/summary。"""
    records: list[dict] = []
    samples: list[dict] = []
    call_records: list[dict] = []

    def emit(rec: dict) -> None:
        records.append(rec)
        if on_record is not None:
            on_record(rec)

    async def take_sample() -> dict:
        stats: dict = {}
        if fetch_stats is not None:
            try:
                stats = await fetch_stats() or {}
            except Exception as exc:
                stats = {"_error": f"{type(exc).__name__}: {exc}"}
        sample = sample_snapshot(stats, pid=pid, proc_root=proc_root, now=clock())
        samples.append(sample)
        emit(sample)
        return sample

    await take_sample()
    last_sample_at = clock()
    for index in range(calls):
        try:
            if call_cycle is not None:
                result = await call_cycle(index)
            else:
                result = {"ok": False, "error": "call_cycle_not_configured"}
        except Exception as exc:
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        if not isinstance(result, dict):
            result = {"ok": bool(result)}
        call_rec = {
            "type": "call",
            "index": index,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            **result,
        }
        call_rec["ok"] = bool(call_rec.get("ok", False))
        call_records.append(call_rec)
        emit(call_rec)
        now = clock()
        if now - last_sample_at >= sample_interval or index == calls - 1:
            await take_sample()
            last_sample_at = now
    await take_sample()
    summary = summarize_samples(
        samples,
        call_records,
        mode="hundred",
        pid=pid,
        process_alive=is_pid_alive(pid, proc_root) if pid is not None else None,
    )
    return {"samples": samples, "calls": call_records, "records": records, "summary": summary}


async def run_soak(
    *,
    fetch_stats: Callable[[], Awaitable[dict]] | None = None,
    duration_seconds: float = 86400.0,
    interval_seconds: float = 300.0,
    pid: int | None = None,
    proc_root: str = "/proc",
    on_record: Callable[[dict], None] | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep=asyncio.sleep,
) -> dict:
    """周期采样直到 duration 结束；返回 samples/records/summary。"""
    records: list[dict] = []
    samples: list[dict] = []

    def emit(rec: dict) -> None:
        records.append(rec)
        if on_record is not None:
            on_record(rec)

    deadline = clock() + max(0.0, float(duration_seconds))
    while True:
        stats: dict = {}
        if fetch_stats is not None:
            try:
                stats = await fetch_stats() or {}
            except Exception as exc:
                stats = {"_error": f"{type(exc).__name__}: {exc}"}
        sample = sample_snapshot(stats, pid=pid, proc_root=proc_root, now=clock())
        samples.append(sample)
        emit(sample)
        now = clock()
        if now >= deadline:
            break
        await sleep(min(max(0.01, float(interval_seconds)), max(0.0, deadline - now)))
    summary = summarize_samples(
        samples,
        mode="soak",
        pid=pid,
        process_alive=is_pid_alive(pid, proc_root) if pid is not None else None,
    )
    return {"samples": samples, "records": records, "summary": summary}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser(
    *,
    default_mode: str = "hundred",
    default_duration: float | None = None,
    default_interval: float | None = None,
    dry_run_default: bool = False,
    require_lease_default: bool = False,
) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="R-01-A keepalive/RSS 检查与 soak 采样器")
    parser.add_argument(
        "--mode", choices=("hundred", "soak"), default=default_mode,
        help="hundred=100 呼内存检查；soak=周期采样",
    )
    parser.add_argument("--calls", type=int, default=None, help="hundred 模式调用次数（默认 100）")
    parser.add_argument(
        "--duration", type=float, default=default_duration,
        help="soak 模式时长秒（默认 86400）",
    )
    parser.add_argument(
        "--interval", type=float, default=default_interval,
        help="采样间隔秒（hundred 默认 0=每次调用后采样；soak 默认 300）",
    )
    parser.add_argument("--socket-path", default=_DEFAULT_SOCKET, help="SipManager unix socket")
    parser.add_argument("--stats-file", default="", help="可选：从 JSON 文件读取 stats 快照（离线/外部探针）")
    parser.add_argument("--pid", type=int, default=None, help="可选：额外从 /proc/<pid>/status 采样 RSS")
    parser.add_argument("--device", default="", help="设备预约检查所用设备标识（默认从 target/registrar 取 host）")
    parser.add_argument("--target", default="", help="被压测设备/目标（用于记录与租约 host 推导）")
    parser.add_argument("--registrar", default="", help="hundred 模式注册服务器 host:port")
    parser.add_argument("--to-uri", default="", help="hundred 模式被叫 URI（默认 sip:<callee>@<registrar host>）")
    parser.add_argument("--callee", default="", help="hundred 模式被叫号码/分机")
    parser.add_argument("--extension", default="633000", help="hundred 模式主叫 UA/分机（默认 633000）")
    parser.add_argument("--password", default="", help="hundred 模式注册密码（通过环境/参数传入，勿写入证据）")
    parser.add_argument("--call-hold", type=float, default=0.2, help="hundred 模式每次呼叫保持秒")
    parser.add_argument("--max-rss-delta-mb", type=float, default=None, help="RSS 增量验收上限（MB，可选）")
    parser.add_argument("--output", default="", help="JSONL 输出路径")
    parser.add_argument("--summary", default="", help="summary JSON 输出路径")
    if not require_lease_default:
        parser.add_argument(
            "--require-lease", action="store_true", dest="require_lease",
            default=False,
            help="执行前强制检查活跃设备租约（fail-closed，退出 2）",
        )
    else:
        parser.add_argument(
            "--require-lease", action="store_true", dest="require_lease",
            default=True,
            help="执行前强制检查活跃设备租约（默认开启，fail-closed，退出 2）",
        )
        parser.add_argument(
            "--no-require-lease", action="store_false", dest="require_lease",
            help="显式关闭租约检查（仅离线/本地测试环境）",
        )
    parser.add_argument(
        "--dry-run", action="store_true", dest="dry_run", default=dry_run_default,
        help="只打印执行计划，不连接 SipManager/设备、不写文件",
    )
    if dry_run_default:
        parser.add_argument(
            "--execute", action="store_false", dest="dry_run",
            help="实际执行（默认 dry-run）",
        )
    return parser


def _validate_args(args: argparse.Namespace) -> str | None:
    if args.mode == "hundred":
        if args.calls is not None and args.calls < 1:
            return "--calls 必须为正整数"
    if args.mode == "soak":
        if args.duration is not None and args.duration <= 0:
            return "--duration 必须 > 0"
    if args.interval is not None and args.interval < 0:
        return "--interval 不能为负数"
    if args.pid is not None and args.pid < 1:
        return "--pid 必须为正整数"
    if args.call_hold < 0:
        return "--call-hold 不能为负数"
    if args.max_rss_delta_mb is not None and args.max_rss_delta_mb < 0:
        return "--max-rss-delta-mb 不能为负数"
    return None


async def _execute_run(args: argparse.Namespace, plan: dict) -> int:
    client = None
    stats_file = plan["stats_file"]
    need_client = bool(plan["mode"] == "hundred" or not stats_file)
    if need_client:
        if str(PROJECT_ROOT) not in sys.path:
            sys.path.insert(0, str(PROJECT_ROOT))
        from app.protocol.sip.sip_client import SipClient

        client = SipClient(socket_path=plan["socket_path"])
        await client.connect()
        if not getattr(client, "_connected", False):
            print(json.dumps({
                "blocked": True,
                "reason": "manager_unreachable",
                "socket_path": plan["socket_path"],
            }, ensure_ascii=False))
            return _EXIT_BLOCKED

    async def fetch_stats() -> dict:
        if stats_file:
            return _stats_from_file(stats_file)
        return await client.get_keepalive_stats()

    output = Path(plan["output_jsonl"])
    output.parent.mkdir(parents=True, exist_ok=True)
    summary_path = Path(plan["output_summary"])
    summary_path.parent.mkdir(parents=True, exist_ok=True)

    with output.open("w", encoding="utf-8") as fh:
        def on_record(rec: dict) -> None:
            fh.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")
            fh.flush()

        if plan["mode"] == "hundred":
            if not plan["to_uri"]:
                host = _host_of(plan["registrar"])
                if not plan["callee"] or not host:
                    print("invalid-input: hundred 模式需要 --to-uri 或 --registrar + --callee", file=sys.stderr)
                    return _EXIT_INVALID
                to_uri = f"sip:{plan['callee']}@{host}"
            else:
                to_uri = plan["to_uri"]

            async def cycle(index: int) -> dict:
                return await default_call_cycle(
                    client,
                    index,
                    extension=plan["extension"],
                    password=args.password,
                    registrar=plan["registrar"],
                    to_uri=to_uri,
                    call_hold=plan["call_hold_seconds"],
                )

            result = await run_hundred(
                client,
                fetch_stats=fetch_stats,
                calls=plan["calls"],
                sample_interval=plan["interval_seconds"],
                call_cycle=cycle,
                pid=plan["pid"],
                on_record=on_record,
            )
        else:
            result = await run_soak(
                fetch_stats=fetch_stats,
                duration_seconds=plan["duration_seconds"],
                interval_seconds=plan["interval_seconds"],
                pid=plan["pid"],
                on_record=on_record,
            )

    summary = result["summary"]
    summary["target"] = plan["target"]
    summary["device"] = plan["device"]
    summary["acceptance"] = evaluate_acceptance(
        summary,
        max_rss_delta_bytes=plan["max_rss_delta_bytes"],
        expected_calls=plan["calls"] if plan["mode"] == "hundred" else None,
    )
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True), flush=True)
    return _EXIT_PASS if summary["acceptance"]["passed"] else _EXIT_FAIL


def run_cli(
    argv: list[str] | None = None,
    *,
    parser_defaults: dict | None = None,
) -> int:
    parser = build_parser(**(parser_defaults or {}))
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return _EXIT_INVALID if exc.code else _EXIT_PASS
    invalid = _validate_args(args)
    if invalid:
        print(f"invalid-input: {invalid}", file=sys.stderr)
        return _EXIT_INVALID
    plan = build_plan(args)
    if args.dry_run:
        print(json.dumps(plan, ensure_ascii=False, indent=2, sort_keys=True))
        return _EXIT_PASS
    if args.mode == "hundred" and not args.to_uri and (not args.registrar or not args.callee):
        print("invalid-input: hundred 模式需要 --to-uri 或 --registrar + --callee", file=sys.stderr)
        return _EXIT_INVALID
    if args.require_lease:
        device = plan["device"]
        lease = check_active_lease(
            device,
            agent=os.environ.get("ATIP_AGENT", ""),
            now=time.time(),
        )
        if not lease["ok"]:
            print(json.dumps({
                "blocked": True,
                "reason": lease["reason"],
                "lease": lease,
            }, ensure_ascii=False))
            return _EXIT_BLOCKED
    try:
        return asyncio.run(_execute_run(args, plan))
    except KeyboardInterrupt:
        return _EXIT_FAIL
    except Exception as exc:
        print(json.dumps({
            "blocked": True,
            "reason": f"runtime_error: {type(exc).__name__}: {exc}",
        }, ensure_ascii=False))
        return _EXIT_BLOCKED


def main(argv: list[str] | None = None) -> int:
    return run_cli(argv)


if __name__ == "__main__":
    raise SystemExit(main())
