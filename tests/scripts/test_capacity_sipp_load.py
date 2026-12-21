# -*- coding: utf-8 -*-
"""capacity.sipp_load 运行器解析测试（不连设备）。"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "capacity_sipp_load.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("capacity_sipp_load", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_parse_summary_and_metrics_pass():
    module = _load_module()
    out = (
        "PBX|g711a|0|100|0|0|0|0|0|100|100/100|100/100|PASS\n"
        "PBX|g729|0|100|0|0|0|0|0|100|100/100|100/100|PASS_WITH_WARN\n"
    )
    runs = module.parse_summary(out)
    assert [run["effective"] for run in runs] == [100, 100]
    metrics = module.build_metrics(100, runs, duration=10.0)
    assert metrics["attempted"] == 200
    assert metrics["completed"] == 200
    assert metrics["verdict"] == "PASS_WITH_WARN"
    assert metrics["success_rate"] == 1.0


def test_parse_summary_failure_verdict_and_not_ready():
    module = _load_module()
    assert module.parse_summary("PBX|g711a|NOT_READY|-|-|-|-|FAIL\n") == []
    runs = module.parse_summary("PBX|g711a|0|1|1|0|0|0|0|1|1/2|1/2|FAIL\n")
    metrics = module.build_metrics(2, runs, duration=3.0)
    assert metrics["completed"] == 1
    assert metrics["failed"] == 1
    assert metrics["verdict"] == "FAIL"


def test_parse_remote_stage_markers_and_build_timeline():
    module = _load_module()
    remote = "\n".join([
        "plain log without timestamp",
        "2026-12-17T02:00:00Z UAS READY on 198.51.100.26",
        "ts=1797500140.5 [stage] sipp started",
        "ts=1797500324.5 media gate pass",
        "no timestamp cd r line",
    ])
    markers = module.parse_remote_stage_markers(remote)
    assert [m["phase"] for m in markers] == ["uas_ready", "sipp_run", "media_gate"]
    assert markers[1]["ts"] == 1797500140.5

    stages = [
        {"phase": "wrapper_start", "ts": 100.0},
        {"phase": "codec_preflight_start", "ts": 100.5},
        {"phase": "codec_preflight_end", "ts": 101.0},
        {"phase": "runner_start", "ts": 102.0},
        {"phase": "runner_end", "ts": 282.0},
    ]
    timeline = module.build_timeline(
        stages, remote, started_at=100.0, ended_at=282.5,
    )
    assert timeline["total_seconds"] == 182.5
    assert timeline["stage_durations"]["codec_preflight_start"] == 0.5
    assert timeline["stage_durations"]["runner_start"] == 180.0
    assert timeline["stage_durations"]["runner_end"] == 0.5
    assert len(timeline["remote_markers"]) == 3
    assert timeline["started_at"].startswith("1970-01-01T00:01:40")


def test_emit_stage_line_is_case_timing_compatible(capsys):
    module = _load_module()
    event = module._emit_stage("runner_start", 0.0, 0.0)
    err = capsys.readouterr().err
    assert f"phase=runner_start ts={event['ts']:.3f}" in err
    assert "elapsed=" in err


def test_pass_with_warn_uses_cdr_when_sipp_stats_mismatch():
    module = _load_module()
    runs = [{
        "codec": "g711a", "exit_code": 1, "succ": 194, "fail": 6,
        "unexpected": 6, "aborted": 0, "timeout": 0, "rejected": 0,
        "effective": 194, "pbx_cdr": (200, 200), "tgw_cdr": (200, 200),
        "verdict": "PASS_WITH_WARN",
    }]
    metrics = module.build_metrics(200, runs, duration=10.0)
    assert metrics["verdict"] == "PASS_WITH_WARN"
    assert metrics["completed"] == 200
    assert metrics["failed"] == 0
    assert metrics["sipp_completed"] == 194
    assert metrics["success_rate"] == 1.0
