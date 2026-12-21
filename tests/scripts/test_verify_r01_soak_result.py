"""verify_r01_soak_result 离线单元测试。"""

from __future__ import annotations

import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit


def _load_script():
    path = Path(__file__).resolve().parents[2] / "scripts" / "ci" / "verify_r01_soak_result.py"
    spec = importlib.util.spec_from_file_location("verify_r01_soak_result_under_test", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _write_fixture(tmp_path: Path, *, samples_count: int = 280, batches: int = 23):
    tmp_path.mkdir(parents=True, exist_ok=True)
    start = datetime(2026, 12, 16, 2, 20, tzinfo=timezone.utc)
    end = start + timedelta(seconds=86400)
    summary = {
        "schema_version": 1,
        "mode": "soak",
        "pid": 12345,
        "started_at": _iso(start),
        "ended_at": _iso(end),
        "samples_count": samples_count,
        "sample_errors": 0,
        "calls_attempted": 0,
        "calls_ok": 0,
        "calls_failed": 0,
        "process_alive": True,
        "rss_start_bytes": 65000000,
        "rss_peak_bytes": 70000000,
        "rss_end_bytes": 69000000,
        "rss_delta_bytes": 4000000,
        "keepalive_start": 0,
        "keepalive_end": 4000,
        "keepalive_delta": 4000,
        "generation_start": 1,
        "generation_end": 1,
        "generation_changes": 0,
        "recycle_requested_seen": False,
        "exit_requested_seen": False,
        "acceptance": {"passed": True, "failures": []},
    }
    summary_path = tmp_path / "summary.json"
    summary_path.write_text(json.dumps(summary), encoding="utf-8")
    samples_path = tmp_path / "samples.jsonl"
    rows = []
    for idx in range(samples_count):
        if idx == 0:
            ts = start
        elif idx == samples_count - 1:
            ts = end
        else:
            ts = start + timedelta(seconds=86400 * idx // (samples_count - 1))
        rows.append({
            "type": "sample",
            "timestamp": _iso(ts),
            "rss_bytes": 65000000 + idx * 1000,
            "keepalive_count": idx * 10,
            "generation": 1,
            "error": None,
        })
    samples_path.write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8"
    )
    workload_path = tmp_path / "workload.jsonl"
    workload = []
    for batch in range(batches):
        ts = start + timedelta(hours=batch)
        workload.append({
            "batch": batch,
            "calls_ok": 100,
            "calls_failed": 0,
            "timestamp": _iso(ts),
            "duration_s": 147.5,
        })
    workload_path.write_text(
        "\n".join(json.dumps(r) for r in workload) + "\n", encoding="utf-8"
    )
    release_path = tmp_path / "lease-release.json"
    release_path.write_text(
        json.dumps({"summary": {"device": "198.51.100.6", "released": True}}),
        encoding="utf-8",
    )
    lock_path = tmp_path / "lock-should-not-exist"
    return {
        "summary": summary_path,
        "samples": samples_path,
        "workload": workload_path,
        "release": release_path,
        "lock": lock_path,
    }


def _verify(mod, paths, **kwargs):
    defaults = dict(
        summary_path=paths["summary"],
        samples_path=paths["samples"],
        workload_path=paths["workload"],
        lease_release_path=paths["release"],
        lease_lock_path=paths["lock"],
        journal_text="clean journal line\n",
    )
    defaults.update(kwargs)
    return mod.verify(**defaults)


def test_verify_passes_for_complete_artifacts(tmp_path):
    mod = _load_script()
    paths = _write_fixture(tmp_path)
    result = _verify(mod, paths)
    assert result["status"] == "pass"
    assert result["failures"] == []
    assert result["summary"]["samples_count"] == 280
    assert result["summary"]["span_seconds"] == 86400.0
    assert result["workload"]["valid_batches"] == 23
    assert result["workload"]["calls_ok_total"] == 2300
    assert result["lease"]["released_field"] is True
    assert result["lease"]["lease_lock_present"] is False
    assert result["journal"]["checked"] is True
    assert result["journal"]["hits"] == 0


def test_verify_fails_missing_artifacts(tmp_path):
    mod = _load_script()
    paths = _write_fixture(tmp_path)
    paths["summary"].unlink()
    paths["workload"].unlink()
    paths["release"].unlink()
    result = _verify(mod, paths)
    assert result["status"] == "fail"
    assert "summary_missing" in result["failures"]
    assert "workload_missing" in result["failures"]
    assert "lease_release_missing" in result["failures"]


def test_verify_fails_bad_summary_and_samples(tmp_path):
    mod = _load_script()
    paths = _write_fixture(tmp_path)
    summary = json.loads(paths["summary"].read_text(encoding="utf-8"))
    summary["acceptance"] = {"passed": False, "failures": ["rss_delta_exceeded"]}
    summary["samples_count"] = 281
    paths["summary"].write_text(json.dumps(summary), encoding="utf-8")
    result = _verify(mod, paths)
    assert result["status"] == "fail"
    assert "acceptance_not_passed" in result["failures"]
    assert "samples_count_mismatch" in result["failures"]


def test_verify_fails_short_span_and_sample_row_error(tmp_path):
    mod = _load_script()
    paths = _write_fixture(tmp_path)
    summary = json.loads(paths["summary"].read_text(encoding="utf-8"))
    summary["ended_at"] = "2026-12-16T05:00:00+00:00"
    paths["summary"].write_text(json.dumps(summary), encoding="utf-8")
    samples = [json.loads(line) for line in paths["samples"].read_text(encoding="utf-8").splitlines()]
    samples[5]["error"] = "svc_down"
    paths["samples"].write_text(
        "\n".join(json.dumps(s) for s in samples) + "\n", encoding="utf-8"
    )
    result = _verify(mod, paths)
    assert "soak_span_out_of_range" in result["failures"]
    assert "sample_row_errors" in result["failures"]
    assert "summary_samples_timestamps_mismatch" in result["failures"]


def test_verify_fails_workload_failures_noncontiguous_and_error(tmp_path):
    mod = _load_script()
    paths = _write_fixture(tmp_path)
    rows = [json.loads(line) for line in paths["workload"].read_text(encoding="utf-8").splitlines()]
    rows[2]["calls_failed"] = 1
    rows[2]["calls_ok"] = 99
    rows[3]["batch"] = 9
    rows.append({"error": "RuntimeError: boom", "timestamp": "2026-12-17T03:00:00+00:00"})
    paths["workload"].write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8"
    )
    result = _verify(mod, paths)
    assert "workload_error_records" in result["failures"]
    assert "workload_batch_failures" in result["failures"]
    assert "workload_batches_not_contiguous" in result["failures"]
    result_short = _verify(mod, _write_fixture(tmp_path / "short", batches=22))
    assert result_short["status"] == "fail"
    assert "workload_batches_below_minimum" in result_short["failures"]


def test_verify_fails_lease_present_or_not_released(tmp_path):
    mod = _load_script()
    paths = _write_fixture(tmp_path)
    paths["lock"].mkdir()
    paths["release"].write_text(json.dumps({"summary": {"released": False}}), encoding="utf-8")
    result = _verify(mod, paths)
    assert result["status"] == "fail"
    assert result["lease"]["lease_lock_present"] is True
    assert "lease_lock_present" in result["failures"]
    assert result["lease"]["released_field"] is False
    assert "lease_release_not_true" in result["failures"]


def test_verify_journal_hits_and_skip_rule(tmp_path):
    mod = _load_script()
    paths = _write_fixture(tmp_path)
    bad = "normal line\npython: Assertion failed: pj_thread_this()\n"
    result = _verify(mod, paths, journal_text=bad)
    assert result["status"] == "fail"
    assert result["journal"]["hits"] == 1
    assert "journal_assertion_hits" in result["failures"]
    skipped = _verify(mod, paths, scan_journal=False)
    assert skipped["status"] == "pass"
    assert skipped["journal"]["status"] == "skipped"


def test_verify_journal_file_and_missing_journal_fails(tmp_path):
    mod = _load_script()
    paths = _write_fixture(tmp_path)
    journal = tmp_path / "journal.txt"
    journal.write_text("all good\n", encoding="utf-8")
    result = _verify(mod, paths, journal_text=None, journal_file=journal)
    assert result["status"] == "pass"
    result_missing = _verify(
        mod, paths, journal_text=None, journal_file=tmp_path / "nope.txt"
    )
    assert result_missing["status"] == "fail"
    assert "journal_scan_unavailable" in result_missing["failures"]


def test_cli_exit_codes_with_no_journal_scan(tmp_path):
    mod = _load_script()
    paths = _write_fixture(tmp_path)
    argv = [
        "--summary", str(paths["summary"]),
        "--samples", str(paths["samples"]),
        "--workload", str(paths["workload"]),
        "--lease-release", str(paths["release"]),
        "--lease-lock", str(paths["lock"]),
        "--no-journal-scan",
        "--json",
    ]
    assert mod.main(argv) == 0
    paths["lock"].mkdir()
    assert mod.main(argv) == 1
    assert mod.main(["--bogus-flag"]) == 3
