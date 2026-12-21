#!/usr/bin/env python3
"""SIPp capacity load runner for the ``capacity.sipp_load`` scenario.

Thin, deterministic wrapper around the authoritative sipp-repo S3 runner
(``bin/pbx_relay_test.sh``).  The S3 chain is the only verified path for
PBX registered-trunk load: UAC@82 --REGISTER--> PBX --98 prefix--> TGW --> UAS@81,
with PBX/TGW CDR cross-check and media gate built in.

This wrapper does not rewrite SIPp XML.  It executes the existing scenario,
parses the runner's stable ``PBX|codec|...|VERDICT`` summary and emits JSON so
the platform (``capacity_load`` action + ``capacity`` assertion) can judge the
run without scraping free-form shell output.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RUNNER = Path("/opt/sipp-repo/bin/pbx_relay_test.sh")
DEFAULT_KEY = REPO_ROOT / "data" / "keys" / "capacity_sipp"

# PBX|codec|EXIT|SUCC|FAIL|UNEXP|AB|TMO|REJ|EFF|PBXCDR|TGWCDR|VERDICT
_SUMMARY_RE = re.compile(
    r"^PBX\|(?P<codec>[^|]+)\|(?P<exit>\d*)\|(?P<succ>\d+)\|(?P<fail>\d+)\|"
    r"(?P<unexp>\d+)\|(?P<ab>\d+)\|(?P<tmo>\d+)\|(?P<rej>\d+)\|(?P<eff>\d+)\|"
    r"(?P<pbx>[^|]*)\|(?P<tgw>[^|]*)\|(?P<verdict>[A-Z_]+)\s*$",
    re.MULTILINE,
)
_PASS_VERDICTS = {"PASS", "PASS_WITH_WARN"}
_CODEC_DB_NAMES = {
    "g711a": "G.711A", "g711u": "G.711U", "g722": "G.722",
    "g729": "G.729", "g723": "G.723", "amr": "AMR",
    "amrwb": "AMR-WB", "gsm": "GSM",
}


def _int(value: str | None, default: int = 0) -> int:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return default


def _cdr_ok(value: str) -> tuple[int, int] | None:
    if not value or "/" not in value:
        return None
    ok, total = value.split("/", 1)
    return _int(ok), _int(total)


def parse_summary(text: str) -> list[dict]:
    runs: list[dict] = []
    for match in _SUMMARY_RE.finditer(text):
        data = match.groupdict()
        pbx = _cdr_ok(data.get("pbx") or "")
        tgw = _cdr_ok(data.get("tgw") or "")
        runs.append({
            "codec": data["codec"],
            "exit_code": _int(data.get("exit")),
            "succ": _int(data.get("succ")),
            "fail": _int(data.get("fail")),
            "unexpected": _int(data.get("unexp")),
            "aborted": _int(data.get("ab")),
            "timeout": _int(data.get("tmo")),
            "rejected": _int(data.get("rej")),
            "effective": _int(data.get("eff")),
            "pbx_cdr": pbx,
            "tgw_cdr": tgw,
            "verdict": data["verdict"],
        })
    return runs


def build_metrics(ncalls: int, runs: list[dict], duration: float) -> dict:
    attempted = ncalls * len(runs) if runs else ncalls
    sipp_completed = sum(run["effective"] for run in runs)
    cdr_completed = sum(
        (run.get("pbx_cdr") or [0, 0])[0] for run in runs
    )
    # PASS_WITH_WARN 的语义：sipp 统计有 OOC/窗口错位，但 PBX/TGW 双 CDR 全通。
    # 此时以 CDR 接通数为权威，不能因为 sipp EFF<NCALL 就否定 runner 的判定。
    pass_with_warn = bool(runs) and any(
        run["verdict"] == "PASS_WITH_WARN" for run in runs
    )
    cdr_all = bool(runs) and all(
        (run.get("pbx_cdr") or [0, 0])[0] >= ncalls for run in runs
    )
    if pass_with_warn and cdr_all:
        completed = cdr_completed
        verdict = "PASS_WITH_WARN"
    else:
        completed = sipp_completed
        verdict = "PASS"
        if not runs or any(run["verdict"] not in _PASS_VERDICTS for run in runs):
            verdict = "FAIL"
        if completed < attempted:
            verdict = "FAIL"
    failed = max(attempted - completed, 0)
    success_rate = (completed / attempted) if attempted else 0.0
    return {
        "attempted": attempted,
        "completed": completed,
        "failed": failed,
        "success_rate": round(success_rate, 6),
        "sipp_completed": sipp_completed,
        "cdr_completed": cdr_completed,
        "duration_sec": round(duration, 3),
        "cps": round((completed / duration), 3) if duration > 0 else 0.0,
        "verdict": verdict,
    }


# ---------------------------------------------------------------------------
# T-000：分阶段时间戳（wrapper 段 + 远端 runner 输出中的时间戳/阶段标记）
# ---------------------------------------------------------------------------

_REMOTE_PHASE_RE = re.compile(r"(?:phase|stage)\s*[=:]\s*([A-Za-z0-9_.\-]+)", re.IGNORECASE)
_REMOTE_TS_EPOCH_RE = re.compile(r"\b(?:ts|t|epoch)\s*[=:]\s*(\d{9,}(?:\.\d+)?)")
_REMOTE_TS_ISO_RE = re.compile(
    r"(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?)"
)
_REMOTE_KEYWORD_PHASES = (
    ("uas_ready", ("uas ready", "uas_ready", "uas is ready")),
    ("sipp_run", ("sipp",)),
    ("capture", ("tcpdump", "pcap", "capture")),
    ("media_gate", ("media_gate", "media gate", "mediagate")),
    ("cdr_check", ("cdr",)),
    ("cleanup", ("cleanup", "clean up", "teardown", "清理")),
)


def _parse_remote_ts(line: str) -> float | None:
    epoch = _REMOTE_TS_EPOCH_RE.search(line)
    if epoch:
        return float(epoch.group(1))
    iso = _REMOTE_TS_ISO_RE.search(line)
    if not iso:
        return None
    text = iso.group(1).replace(",", ".").replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def parse_remote_stage_markers(text: str) -> list[dict]:
    """从远端 runner stdout/stderr 提取带时间戳的阶段标记（若有）。

    支持 ``phase=<name>``/``stage=<name>`` 或行首/行内 ISO/epoch 时间戳，
    无显式阶段名时按关键字归类（uas_ready/sipp_run/capture/media_gate/
    cdr_check/cleanup）。远端脚本未输出时间戳时返回空列表（不伪造）。
    """
    markers: list[dict] = []
    for line_no, raw_line in enumerate((text or "").splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        ts = _parse_remote_ts(line)
        if ts is None:
            continue
        phase_match = _REMOTE_PHASE_RE.search(line)
        phase = phase_match.group(1) if phase_match else None
        lowered = line.lower()
        if phase is None:
            for candidate, keywords in _REMOTE_KEYWORD_PHASES:
                if any(keyword in lowered for keyword in keywords):
                    phase = candidate
                    break
        if phase is None:
            continue
        markers.append({"line": line_no, "phase": phase, "ts": round(ts, 3)})
    return markers


def build_timeline(
    stages: list[dict],
    remote_text: str = "",
    *,
    started_at: float | None = None,
    ended_at: float | None = None,
) -> dict:
    """组装容量执行分阶段时间线。

    ``stages`` 为 [{"phase": str, "ts": epoch_seconds}, ...]；相邻阶段差值
    记为前阶段耗时（最后阶段用 ended_at 补齐）。``remote_text`` 提供时追加
    远端 runner 标记 ``remote_markers``。
    """
    normalized = sorted(
        [
            {"phase": str(item.get("phase") or "unknown"), "ts": round(float(item["ts"]), 3)}
            for item in stages
            if isinstance(item, dict) and item.get("ts") is not None
        ],
        key=lambda item: item["ts"],
    )
    end_ts = ended_at if ended_at is not None else (
        normalized[-1]["ts"] if normalized else None
    )
    stage_durations: dict[str, float] = {}
    for idx, item in enumerate(normalized):
        next_ts = normalized[idx + 1]["ts"] if idx + 1 < len(normalized) else end_ts
        if next_ts is None or next_ts < item["ts"]:
            continue
        duration = round(next_ts - item["ts"], 3)
        stage_durations[item["phase"]] = round(
            stage_durations.get(item["phase"], 0.0) + duration, 3,
        )
    start_ts = started_at if started_at is not None else (
        normalized[0]["ts"] if normalized else None
    )
    total = None
    if start_ts is not None and end_ts is not None and end_ts >= start_ts:
        total = round(end_ts - start_ts, 3)
    return {
        "started_at": (
            datetime.fromtimestamp(start_ts, tz=timezone.utc).isoformat()
            if start_ts is not None else None
        ),
        "ended_at": (
            datetime.fromtimestamp(end_ts, tz=timezone.utc).isoformat()
            if end_ts is not None else None
        ),
        "total_seconds": total,
        "stages": normalized,
        "stage_durations": stage_durations,
        "remote_markers": parse_remote_stage_markers(remote_text),
    }


def _emit_stage(phase: str, started_wall: float, started_mono: float) -> dict:
    """输出机器可解析的阶段时间戳（stderr → raw log，供 case_timing_report 解析）。"""
    now_wall = time.time()
    event = {
        "phase": phase,
        "ts": round(now_wall, 3),
        "elapsed": round(time.monotonic() - started_mono, 3),
    }
    print(
        f"phase={phase} ts={now_wall:.3f} elapsed={event['elapsed']:.3f}",
        file=sys.stderr,
    )
    return event


def check_codec_preflight(codec: str, key: Path) -> dict:
    """检查 DUT 的 call_codec 表是否启用该编码（G729 被关闭过）。"""
    desc = _CODEC_DB_NAMES.get(codec.lower())
    if not desc:
        return {"status": "skipped", "reason": f"未映射编码 {codec}"}
    user = os.getenv("PBX_MYSQL_USER") or os.getenv("IPPBX_IPPBX_MYSQL_USER")
    password = os.getenv("PBX_MYSQL_PASS")
    if password is None:
        password = os.getenv("IPPBX_IPPBX_MYSQL_PASSWORD")
    if not user or password is None:
        return {"status": "skipped", "reason": "未配置 PBX MySQL 凭据"}
    pbx_host = os.getenv("PBX_MYSQL_HOST", "198.51.100.6")
    uac = os.getenv("H_UAC", "root@198.51.100.40")
    sql = f"SELECT enable FROM call_codec WHERE description='{desc}' LIMIT 1"
    cmd = [
        "ssh", "-i", str(key), "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
        "-o", "StrictHostKeyChecking=no", uac,
        f"mysql -h{pbx_host} -u{user} -p{password} -N -D ippbx -e \"{sql}\"",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"status": "error", "codec": desc, "reason": str(exc)}
    value = (proc.stdout or "").strip().splitlines()[-1:] or [""]
    value = value[0].strip()
    if value == "1":
        return {"status": "enabled", "codec": desc, "enabled": True}
    if value == "0":
        return {"status": "disabled", "codec": desc, "enabled": False}
    return {
        "status": "not_found", "codec": desc,
        "reason": (proc.stderr or proc.stdout or "").strip()[:200],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="capacity.sipp_load runner")
    parser.add_argument("--codec", default="g711a")
    parser.add_argument("--ncalls", type=int, default=100)
    parser.add_argument("--concurrency", type=int, default=50)
    parser.add_argument("--rate", type=int, default=50)
    parser.add_argument("--talk", type=int, default=10)
    parser.add_argument("--runner", default=str(DEFAULT_RUNNER))
    parser.add_argument("--key", default=os.getenv("IPPBX_CAPACITY_SIPP_KEY", str(DEFAULT_KEY)))
    parser.add_argument("--cdr-check", default="1")
    parser.add_argument("--media-gate", default="1")
    parser.add_argument("--timeout", type=int, default=0)
    parser.add_argument("--raw-out", default="")
    parser.add_argument("--json-out", default="")
    parser.add_argument("--no-codec-check", action="store_true")
    args = parser.parse_args()

    if args.ncalls < 1 or args.concurrency < 1 or args.rate < 1 or args.talk < 0:
        parser.error("ncalls/concurrency/rate 必须 >=1，talk 必须 >=0")

    timeline_started_at = time.time()
    timeline_started_mono = time.monotonic()
    stage_events: list[dict] = []

    def mark(phase: str) -> None:
        stage_events.append(_emit_stage(phase, timeline_started_at, timeline_started_mono))

    mark("wrapper_start")

    runner = Path(args.runner).expanduser().resolve()
    if not runner.is_file():
        print(json.dumps({"success": False, "verdict": "FAIL", "error": f"runner 不存在: {runner}"}))
        return 3
    key = Path(args.key).expanduser().resolve()
    if not key.is_file():
        print(json.dumps({"success": False, "verdict": "FAIL", "error": f"SSH key 不存在: {key}"}))
        return 3

    mark("codec_preflight_start")
    preflight = (
        {"status": "skipped", "reason": "--no-codec-check"}
        if args.no_codec_check else check_codec_preflight(args.codec, key)
    )
    mark("codec_preflight_end")
    if preflight.get("enabled") is False:
        mark("codec_disabled")
        payload = {
            "success": False, "verdict": "FAIL", "codec": args.codec,
            "error": f"DUT 编码未启用: {preflight.get('codec')}",
            "preflight": preflight,
            "timeline": build_timeline(
                stage_events, started_at=timeline_started_at, ended_at=time.time(),
            ),
        }
        print(json.dumps(payload, ensure_ascii=False))
        return 4

    timeout = args.timeout or max(1200, (args.ncalls // max(args.rate, 1)) + args.talk + 1200)
    env = os.environ.copy()
    env.update({
        "KEY": str(key),
        "CONC": str(args.concurrency),
        "RATE": str(args.rate),
        "TALK": str(args.talk),
        "CDR_CHECK": str(args.cdr_check),
        "MEDIA_GATE": str(args.media_gate),
        # 远端 runner 的可选分阶段时间戳（默认零输出；门 C 拆解 180s 固定段）。
        "PHASE_TRACE": "1",
    })

    started = time.monotonic()
    mark("runner_start")
    # NOTE: runner 会 ssh -f 启动常驻 UAS 并建立 ControlMaster mux；若用管道
    # (capture_output=True)，后台 ssh/mux 会继承 stdout/stderr 写端，导致 runner
    # 退出后 communicate() 仍等 EOF 而永久挂起（exec498 实测）。改为临时文件
    # 承接输出，只等待直接子进程退出即可。
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as out_f, \
            tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as err_f:
        proc = subprocess.Popen(
            ["bash", str(runner), args.codec, str(args.ncalls)],
            cwd=str(runner.parent.parent),
            env=env,
            stdout=out_f,
            stderr=err_f,
            text=True,
        )
        try:
            returncode = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            returncode = 124
        out_f.seek(0)
        err_f.seek(0)
        stdout, stderr = out_f.read(), err_f.read()
    mark("runner_end")

    duration = time.monotonic() - started
    runs = parse_summary(stdout)
    metrics = build_metrics(args.ncalls, runs, duration)
    mark("parse_done")
    success = metrics["verdict"] in _PASS_VERDICTS and bool(runs)
    timeline = build_timeline(
        stage_events,
        (stdout or "") + ("\n" + stderr if stderr else ""),
        started_at=timeline_started_at,
        ended_at=time.time(),
    )
    result = {
        "success": success,
        "verdict": metrics["verdict"],
        "codec": args.codec,
        "ncalls": args.ncalls,
        "concurrency": args.concurrency,
        "rate": args.rate,
        "talk_seconds": args.talk,
        "exit_code": returncode,
        "metrics": metrics,
        "runs": runs,
        "preflight": preflight,
        "timeline": timeline,
        "raw_tail": "\n".join((stdout + stderr).splitlines()[-40:]),
    }

    if args.raw_out:
        try:
            Path(args.raw_out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.raw_out).write_text(
                stdout + ("\n[stderr]\n" + stderr if stderr else ""), encoding="utf-8"
            )
        except OSError as exc:
            # 证据落盘失败不能影响负载结论（worker 可能无目录写权限）。
            result["raw_log_error"] = str(exc)
    payload = json.dumps(result, ensure_ascii=False)
    if args.json_out:
        try:
            Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.json_out).write_text(payload, encoding="utf-8")
        except OSError as exc:
            result["json_out_error"] = str(exc)
    print(payload)
    return 0 if success else 2


if __name__ == "__main__":
    sys.exit(main())
