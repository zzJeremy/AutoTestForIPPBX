"""T-000 度量脚本 scripts/ci/case_timing_report.py 单元测试（离线）。"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "ci" / "case_timing_report.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("case_timing_report", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


ctr = _load_module()


def _row(pk, case_id, status, *, step_name="case_final", step_index=-1,
         duration=10.0, end_time=None, created_at=None, error_message=None):
    return {
        "id": pk,
        "execution_id": 374,
        "test_case_id": case_id,
        "status": status,
        "step_name": step_name,
        "step_index": step_index,
        "duration": duration,
        "end_time": end_time,
        "created_at": created_at,
        "start_time": created_at,
        "error_message": error_message,
    }


def test_case_final_unique_terminal_is_preferred_over_legacy_rows():
    rows = [
        _row(1, 101, "passed", step_name="test_complete", step_index=2, duration=50,
             created_at="2026-12-17T01:00:00Z"),
        _row(2, 101, "passed", step_name="case_final", step_index=-1, duration=52,
             created_at="2026-12-17T01:00:01Z"),
        _row(3, 102, "failed", step_name="test_complete", step_index=2, duration=40,
             created_at="2026-12-17T01:01:00Z"),
    ]
    result = ctr.dedupe_final_rows(rows)
    assert result["has_case_final"] is True
    cases = {c["test_case_id"]: c for c in result["cases"]}
    # 有 case_final 的用例以 case_final 为准
    assert cases[101]["source"] == "case_final"
    assert cases[101]["status"] == "passed"
    assert cases[101]["duration"] == 52
    # 无 case_final 的用例回退 legacy 最新终态
    assert cases[102]["source"] == "legacy"
    assert cases[102]["status"] == "failed"


def test_legacy_retry_rows_dedupe_to_latest_terminal():
    rows = [
        # 首 attempt FAILED 写 test_complete，随后重试成功写第二条 test_complete
        _row(10, 201, "failed", step_name="test_complete", step_index=3, duration=30,
             created_at="2026-12-17T02:00:00Z"),
        _row(11, 201, "passed", step_name="test_complete", step_index=3, duration=25,
             created_at="2026-12-17T02:01:00Z"),
        # 异常 attempt + 最终 test_error
        _row(12, 202, "error", step_name="error_attempt_0", step_index=None, duration=5,
             created_at="2026-12-17T02:00:00Z"),
        _row(13, 202, "timeout", step_name="test_error", step_index=None, duration=60,
             created_at="2026-12-17T02:02:00Z"),
        # 步骤行不得被当作终态
        _row(14, 203, "passed", step_name="verify_cdr", step_index=1, duration=2,
             created_at="2026-12-17T02:03:00Z"),
        _row(15, 203, "passed", step_name="timeout_attempt_0", step_index=None, duration=12,
             created_at="2026-12-17T02:03:01Z"),
    ]
    result = ctr.dedupe_final_rows(rows)
    cases = {c["test_case_id"]: c for c in result["cases"]}
    assert result["has_case_final"] is False
    assert cases[201]["status"] == "passed"
    assert cases[201]["duration"] == 25
    assert cases[201]["retry_rows"] == 1
    assert cases[201]["raw_duration_sum"] == 55
    assert cases[202]["status"] == "timeout"
    assert cases[202]["duration"] == 60
    assert cases[203]["status"] == "passed"
    assert cases[203]["step_name"] == "timeout_attempt_0"
    assert 204 not in cases


def test_legacy_missing_case_has_no_terminal_warning():
    rows = [
        _row(1, 301, "passed", step_name="test_complete", step_index=1, duration=8,
             created_at="2026-12-17T03:00:00Z"),
        _row(2, 302, "passed", step_name="verify_web", step_index=1, duration=2,
             created_at="2026-12-17T03:00:00Z"),
    ]
    result = ctr.dedupe_final_rows(rows)
    assert [c["test_case_id"] for c in result["cases"]] == [301]
    assert result["cases_without_terminal"] == [302]
    assert any("no terminal row" in w for w in result["warnings"])


def test_dedupe_ignores_case_final_with_wrong_step_index():
    rows = [
        _row(1, 401, "passed", step_name="case_final", step_index=2, duration=9),
        _row(2, 401, "passed", step_name="test_complete", step_index=2, duration=10,
             created_at="2026-12-17T04:00:00Z"),
    ]
    result = ctr.dedupe_final_rows(rows)
    assert result["has_case_final"] is False
    assert result["cases"][0]["source"] == "legacy"


def test_build_report_summary_percentiles_and_step_breakdown():
    rows = [
        _row(1, 1, "passed", duration=10, created_at="2026-12-17T05:00:00Z"),
        _row(2, 2, "passed", duration=20, created_at="2026-12-17T05:00:01Z"),
        _row(3, 3, "failed", duration=30, created_at="2026-12-17T05:00:02Z"),
        _row(4, 4, "skipped", duration=0, created_at="2026-12-17T05:00:03Z"),
        _row(5, 5, "inconclusive", duration=40, created_at="2026-12-17T05:00:04Z"),
        # 步骤行参与 step_breakdown
        _row(6, 1, "passed", step_name="analog_case", step_index=0, duration=2),
        _row(7, 1, "passed", step_name="analog_case", step_index=1, duration=3),
    ]
    report = ctr.build_report(rows, execution={"execution_id": 374})
    summary = report["summary"]
    assert summary["total_cases"] == 5
    assert summary["status_counts"] == {
        "passed": 2, "failed": 1, "error": 0, "skipped": 1,
        "inconclusive": 1, "timeout": 0,
    }
    assert summary["duration_total"] == 100.0
    assert summary["duration_min"] == 0.0 and summary["duration_max"] == 40.0
    assert summary["duration_p50"] == 20.0
    assert summary["duration_p90"] == 36.0
    assert report["step_breakdown"]["analog_case"]["count"] == 2
    assert report["step_breakdown"]["analog_case"]["total_duration"] == 5.0
    # cases 按耗时降序
    assert [c["duration"] for c in report["cases"]] == [40.0, 30.0, 20.0, 10.0, 0.0]


def test_percentile_edge_cases():
    assert ctr.percentile([], 50) is None
    assert ctr.percentile([7], 90) == 7.0
    assert ctr.percentile([1, 2, 3, 4], 50) == 2.5


def test_parse_capacity_timeline_epoch_and_iso():
    log = "\n".join([
        "noise line",
        "[runner] phase=uas_ready ts=1797499960.5 uas up",
        "phase=sipp_run ts=1797500140.5 ncalls=100",
        "stage=media_gate ts=1797500324.5 ok",
        "stage=cleanup 2026-12-17T02:00:03Z done",
        "phase=no_ts skipped",
    ])
    result = ctr.parse_capacity_timeline(log)
    phases = [e["phase"] for e in result["events"]]
    assert phases == ["uas_ready", "sipp_run", "media_gate", "cleanup"]
    assert result["events"][1]["delta_from_prev"] == 180.0
    assert result["events"][2]["delta_from_prev"] == 184.0
    assert result["phases"]["uas_ready"]["total_seconds"] == 180.0
    assert result["phases"]["sipp_run"]["total_seconds"] == 184.0
    # ISO 时间戳行也被解析（最后一段按真实 epoch 计算）
    assert result["total_span_seconds"] is not None


def test_parse_capacity_timeline_iso_only():
    log = "\n".join([
        "phase=start 2026-12-17T02:00:00Z",
        "phase=run [done] 2026-12-17T02:03:00Z",
    ])
    result = ctr.parse_capacity_timeline(log)
    assert [e["phase"] for e in result["events"]] == ["start", "run"]
    assert result["phases"]["start"]["total_seconds"] == 180.0


def test_cli_offline_input_and_invalid_input(tmp_path):
    rows = [
        _row(1, 1, "passed", duration=12, created_at="2026-12-17T06:00:00Z"),
        _row(2, 1, "passed", step_name="test_complete", step_index=1, duration=11,
             created_at="2026-12-17T06:00:01Z"),
    ]
    payload = {"execution": {"execution_id": 375}, "rows": rows}
    input_path = tmp_path / "rows.json"
    input_path.write_text(json.dumps(payload), encoding="utf-8")
    out_path = tmp_path / "report.json"
    capacity_log = tmp_path / "capacity.log"
    capacity_log.write_text(
        "phase=uas_ready ts=1797499960\nphase=sipp ts=1797500140\n", encoding="utf-8"
    )

    code = ctr.main([
        "--input", str(input_path),
        "--out", str(out_path),
        "--capacity-log", str(capacity_log),
    ])
    assert code == 0
    report = json.loads(out_path.read_text(encoding="utf-8"))
    assert report["summary"]["has_case_final"] is True
    assert report["summary"]["total_cases"] == 1
    assert report["summary"]["status_counts"]["passed"] == 1
    assert report["capacity_timelines"][str(capacity_log)]["phases"]["uas_ready"]["total_seconds"] == 180.0

    # 无效执行 ID → exit 3；缺少输入 → exit 3
    assert ctr.main(["--execution-id", "abc"]) == 3
    assert ctr.main([]) == 3


def test_cli_json_prints_to_stdout(tmp_path, capsys):
    rows = [_row(1, 9, "passed", duration=7, created_at="2026-12-17T07:00:00Z")]
    input_path = tmp_path / "rows.json"
    input_path.write_text(json.dumps(rows), encoding="utf-8")
    assert ctr.main(["--input", str(input_path), "--json"]) == 0
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report["summary"]["duration_total"] == 7.0
