"""R-01-A 检查脚本离线单测（不连接 SipManager/设备、不依赖真实租约）。"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
CHECK_SCRIPT = ROOT / "scripts" / "r01_keepalive_check.py"
SOAK_SCRIPT = ROOT / "scripts" / "r01_soak_window.py"


def _load_script(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def mod():
    return _load_script(CHECK_SCRIPT, "r01_keepalive_check_under_test")


@pytest.fixture
def soak_mod():
    return _load_script(SOAK_SCRIPT, "r01_soak_window_under_test")


class TestPlanAndDryRun:
    def test_dry_run_prints_plan_without_network(self, mod, capsys, monkeypatch):
        def fail_run(coro):
            coro.close()
            raise AssertionError("asyncio.run must not be called in dry-run")

        monkeypatch.setattr(mod.asyncio, "run", fail_run)
        rc = mod.main([
            "--mode", "hundred",
            "--calls", "5",
            "--device", "198.51.100.6",
            "--require-lease",
            "--dry-run",
        ])
        assert rc == 0
        plan = json.loads(capsys.readouterr().out)
        assert plan["dry_run"] is True
        assert plan["mode"] == "hundred"
        assert plan["calls"] == 5
        assert plan["duration_seconds"] == 0.0
        assert plan["interval_seconds"] == 0.0
        assert plan["device"] == "198.51.100.6"
        assert plan["require_lease"] is True
        assert plan["output_jsonl"].endswith(".jsonl")
        assert plan["output_summary"].endswith(".summary.json")

    def test_soak_plan_defaults(self, mod, capsys):
        rc = mod.main(["--mode", "soak", "--dry-run"])
        assert rc == 0
        plan = json.loads(capsys.readouterr().out)
        assert plan["mode"] == "soak"
        assert plan["duration_seconds"] == 86400.0
        assert plan["interval_seconds"] == 300.0

    def test_device_derived_from_target_or_registrar(self, mod, capsys):
        rc = mod.main(["--dry-run", "--target", "sip:6000@198.51.100.6:5060"])
        assert rc == 0
        assert json.loads(capsys.readouterr().out)["device"] == "198.51.100.6"
        rc = mod.main(["--dry-run", "--registrar", "198.51.100.59:5060"])
        assert rc == 0
        assert json.loads(capsys.readouterr().out)["device"] == "198.51.100.59"

    @pytest.mark.parametrize(
        "argv",
        [
            ["--mode", "hundred", "--calls", "0", "--dry-run"],
            ["--mode", "soak", "--duration", "-1", "--dry-run"],
            ["--interval", "-1", "--dry-run"],
            ["--pid", "0", "--dry-run"],
            ["--call-hold", "-1", "--dry-run"],
            ["--max-rss-delta-mb", "-1", "--dry-run"],
            ["--mode", "bogus", "--dry-run"],
        ],
    )
    def test_invalid_args_return_3(self, mod, argv):
        assert mod.main(argv) == 3


class TestLeaseGate:
    def _write_lease(self, lock_dir: Path, device: str, info: dict) -> None:
        lock = lock_dir / f"atip-{device}.lock"
        lock.mkdir(parents=True)
        (lock / "info.json").write_text(json.dumps(info), encoding="utf-8")

    def test_active_lease_from_lock_file(self, mod, tmp_path):
        lock_dir = tmp_path / "locks"
        lock_dir.mkdir()
        self._write_lease(lock_dir, "198.51.100.6", {
            "device": "198.51.100.6",
            "agent": "agent-a",
            "expires_at": 2000.0,
            "expires_iso": "2030-01-01 00:00:00",
        })
        result = mod.check_active_lease(
            "198.51.100.6", use_atip=False, lock_dir=str(lock_dir), now=1000.0, agent="agent-a"
        )
        assert result["ok"] is True
        assert result["source"] == "lock-file"
        assert result["reason"] == "active"

        expired = mod.check_active_lease(
            "198.51.100.6", use_atip=False, lock_dir=str(lock_dir), now=3000.0
        )
        assert expired["ok"] is False
        assert expired["reason"] == "no_active_lease"

        wrong_agent = mod.check_active_lease(
            "198.51.100.6", use_atip=False, lock_dir=str(lock_dir), now=1000.0, agent="other"
        )
        assert wrong_agent["ok"] is False
        assert wrong_agent["reason"] == "lease_held_by=agent-a"

        missing_device = mod.check_active_lease("", use_atip=False, lock_dir=str(lock_dir))
        assert missing_device["ok"] is False
        assert missing_device["reason"] == "device_not_specified"

    def test_parses_atip_status_json_first(self, mod):
        calls = []

        def fake_runner(cmd, **kwargs):
            calls.append((cmd, kwargs))
            payload = {
                "verdict": "pass",
                "summary": {
                    "leases": [{
                        "device": "198.51.100.6",
                        "agent": "agent-a",
                        "expires_at": 2000.0,
                        "expired": False,
                    }]
                },
            }
            return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")

        result = mod.check_active_lease(
            "198.51.100.6", now=1000.0, agent="agent-a", runner=fake_runner
        )
        assert result["ok"] is True
        assert result["source"] == "atip"
        cmd, kwargs = calls[0]
        assert cmd[1:] == ["-m", "atip", "--json", "lease", "198.51.100.6", "status"]
        assert kwargs["cwd"] == str(ROOT)

    def test_atip_failure_falls_back_to_lock_dir(self, mod, tmp_path):
        def failing_runner(cmd, **kwargs):
            return SimpleNamespace(returncode=2, stdout="", stderr="blocked")

        result = mod.check_active_lease(
            "198.51.100.6", now=1000.0, lock_dir=str(tmp_path), runner=failing_runner
        )
        assert result["ok"] is False
        assert result["source"] == "lock-file"
        assert result["reason"] == "no_active_lease"

    def test_cli_require_lease_blocks_before_execution(self, mod, capsys, monkeypatch):
        monkeypatch.setattr(mod, "check_active_lease", lambda *a, **k: {
            "ok": False,
            "device": "198.51.100.6",
            "source": "lock-file",
            "lease": None,
            "reason": "no_active_lease",
        })

        def fail_run(coro):
            coro.close()
            raise AssertionError("execution must not start without lease")

        monkeypatch.setattr(mod.asyncio, "run", fail_run)
        rc = mod.main([
            "--mode", "soak",
            "--duration", "1",
            "--device", "198.51.100.6",
            "--require-lease",
        ])
        assert rc == 2
        payload = json.loads(capsys.readouterr().out)
        assert payload["blocked"] is True
        assert payload["reason"] == "no_active_lease"

    def test_dry_run_bypasses_lease_check(self, mod, capsys, monkeypatch):
        def fail_lease(*args, **kwargs):
            raise AssertionError("lease check must not run in dry-run")

        monkeypatch.setattr(mod, "check_active_lease", fail_lease)
        rc = mod.main(["--require-lease", "--device", "198.51.100.6", "--dry-run"])
        assert rc == 0
        assert json.loads(capsys.readouterr().out)["dry_run"] is True


class TestSamplingAndSummary:
    def test_parse_vm_rss_and_proc_helpers(self, mod, tmp_path):
        assert mod.parse_vm_rss_bytes("Name:\tpython\nVmRSS:\t  2048 kB\n") == 2048 * 1024
        assert mod.parse_vm_rss_bytes("NoRss: 1") == 0
        assert mod.parse_vm_rss_bytes("VmRSS:\tbad kB") == 0

        proc_root = tmp_path / "proc"
        (proc_root / "123").mkdir(parents=True)
        (proc_root / "123" / "status").write_text("VmRSS:\t512 kB\n", encoding="utf-8")
        assert mod.read_pid_rss_bytes(123, str(proc_root)) == 512 * 1024
        assert mod.read_pid_rss_bytes(999, str(proc_root)) == 0
        assert mod.is_pid_alive(123, str(proc_root)) is True
        assert mod.is_pid_alive(999, str(proc_root)) is False

    def test_sample_snapshot_merges_stats_and_pid(self, mod, tmp_path):
        proc_root = tmp_path / "proc"
        (proc_root / "42").mkdir(parents=True)
        (proc_root / "42" / "status").write_text("VmRSS:\t1024 kB\n", encoding="utf-8")
        stats = {
            "count": 7,
            "by_type": {"_FakeCall": 7},
            "calls_registered": 5,
            "generation": 2,
            "rss_bytes": 123,
            "uptime_seconds": 9.5,
            "recycle_requested": True,
            "recycle_reason": "keepalive_count=7>=7",
            "manager": {"ua_count": 1, "busy": True, "exit_requested": False},
        }
        sample = mod.sample_snapshot(stats, pid=42, proc_root=str(proc_root), now=10.0, timestamp="t0")
        assert sample["type"] == "sample"
        assert sample["rss_bytes"] == 1024 * 1024  # pid 的 /proc 优先
        assert sample["keepalive_count"] == 7
        assert sample["keepalive_by_type"] == {"_FakeCall": 7}
        assert sample["calls_registered"] == 5
        assert sample["generation"] == 2
        assert sample["recycle_requested"] is True
        assert sample["recycle_reason"] == "keepalive_count=7>=7"
        assert sample["ua_count"] == 1
        assert sample["busy"] is True
        assert sample["timestamp"] == "t0"
        assert sample["source"] == "pid+stats"

        no_pid = mod.sample_snapshot({"count": 1, "rss_bytes": 2048}, pid=None)
        assert no_pid["rss_bytes"] == 2048
        assert no_pid["source"] == "stats"

    def test_summarize_samples_start_peak_end_and_recycle_events(self, mod):
        samples = [
            {"type": "sample", "timestamp": "t0", "rss_bytes": 100, "keepalive_count": 0,
             "generation": 1, "recycle_requested": False},
            {"type": "sample", "timestamp": "t1", "rss_bytes": 350, "keepalive_count": 2,
             "generation": 1, "recycle_requested": True, "recycle_reason": "rss"},
            {"type": "sample", "timestamp": "t2", "rss_bytes": 250, "keepalive_count": 3,
             "generation": 2, "recycle_requested": True, "recycle_reason": "rss"},
        ]
        calls = [{"ok": True}, {"ok": False}]
        summary = mod.summarize_samples(samples, calls, mode="hundred", device="dev")
        assert summary["samples_count"] == 3
        assert summary["rss_start_bytes"] == 100
        assert summary["rss_peak_bytes"] == 350
        assert summary["rss_end_bytes"] == 250
        assert summary["rss_delta_bytes"] == 150
        assert summary["rss_peak_delta_bytes"] == 250
        assert summary["keepalive_start"] == 0
        assert summary["keepalive_peak"] == 3
        assert summary["keepalive_end"] == 3
        assert summary["keepalive_delta"] == 3
        assert summary["generation_start"] == 1
        assert summary["generation_end"] == 2
        assert summary["generation_changes"] == 1
        assert summary["recycle_requested_seen"] is True
        assert len(summary["recycle_events"]) == 1
        assert summary["recycle_events"][0]["reason"] == "rss"
        assert summary["recycle_events"][0]["sample_index"] == 1
        assert summary["calls_attempted"] == 2
        assert summary["calls_ok"] == 1
        assert summary["calls_failed"] == 1
        assert summary["started_at"] == "t0"
        assert summary["ended_at"] == "t2"

    def test_summarize_empty_samples(self, mod):
        summary = mod.summarize_samples([], mode="soak")
        assert summary["samples_count"] == 0
        assert summary["rss_start_bytes"] == 0
        assert summary["rss_peak_bytes"] == 0
        assert summary["recycle_events"] == []
        assert summary["calls_attempted"] == 0

    def test_evaluate_acceptance(self, mod):
        good = {
            "process_alive": True,
            "sample_errors": 0,
            "calls_failed": 0,
            "calls_attempted": 2,
            "rss_delta_bytes": 100,
        }
        assert mod.evaluate_acceptance(good, expected_calls=2, max_rss_delta_bytes=100) == {
            "passed": True,
            "failures": [],
        }
        bad = mod.evaluate_acceptance(
            {
                "process_alive": False,
                "sample_errors": 1,
                "calls_failed": 1,
                "calls_attempted": 1,
                "rss_delta_bytes": 101,
            },
            expected_calls=2,
            max_rss_delta_bytes=100,
        )
        assert bad["passed"] is False
        assert set(bad["failures"]) == {
            "process_exited",
            "sample_errors",
            "calls_failed",
            "calls_attempted_mismatch",
            "rss_delta_exceeded",
        }


class TestExecutionEngines:
    async def test_run_hundred_samples_and_calls(self, mod):
        clock_value = [0.0]
        records = []
        stats_seq = iter([
            {"count": 0, "rss_bytes": 1000, "generation": 1},
            {"count": 1, "rss_bytes": 2000, "generation": 1},
            {"count": 2, "rss_bytes": 1500, "generation": 1},
            {"count": 3, "rss_bytes": 1200, "generation": 1},
            {"count": 3, "rss_bytes": 1300, "generation": 1},
        ])

        async def fetch_stats():
            clock_value[0] += 0.1
            return next(stats_seq)

        async def call_cycle(index):
            return {"ok": index != 1, "call_id": f"c{index}"}

        result = await mod.run_hundred(
            fetch_stats=fetch_stats,
            calls=3,
            sample_interval=0.0,
            call_cycle=call_cycle,
            on_record=records.append,
            clock=lambda: clock_value[0],
        )
        summary = result["summary"]
        assert summary["calls_attempted"] == 3
        assert summary["calls_ok"] == 2
        assert summary["calls_failed"] == 1
        assert summary["samples_count"] == 5  # baseline + each call + final
        assert summary["rss_start_bytes"] == 1000
        assert summary["rss_peak_bytes"] == 2000
        assert summary["rss_end_bytes"] == 1300
        assert summary["keepalive_start"] == 0
        assert summary["keepalive_end"] == 3
        assert {r["type"] for r in records} == {"sample", "call"}
        assert [r["index"] for r in records if r["type"] == "call"] == [0, 1, 2]

    async def test_default_call_cycle_create_call_hangup_destroy(self, mod):
        events = []

        class FakeClient:
            async def create_terminal(self, extension, password, registrar):
                events.append(("create", extension, registrar))

            async def make_call(self, extension, to_uri):
                events.append(("call", extension, to_uri))
                return "call-1"

            async def hangup(self, extension, call_id):
                events.append(("hangup", extension, call_id))

            async def destroy_terminal(self, extension):
                events.append(("destroy", extension))

        async def no_sleep(_):
            return None

        res = await mod.default_call_cycle(
            FakeClient(), 0,
            extension="633000", password="pw", registrar="198.51.100.6:5060",
            to_uri="sip:6000@198.51.100.6", call_hold=0.1, sleep=no_sleep,
        )
        assert res["ok"] is True
        assert res["call_id"] == "call-1"
        assert events == [
            ("create", "633000", "198.51.100.6:5060"),
            ("call", "633000", "sip:6000@198.51.100.6"),
            ("hangup", "633000", "call-1"),
            ("destroy", "633000"),
        ]

    async def test_default_call_cycle_failure_still_destroys(self, mod):
        events = []

        class FakeClient:
            async def create_terminal(self, extension, password, registrar):
                events.append("create")

            async def make_call(self, extension, to_uri):
                raise RuntimeError("call failed")

            async def destroy_terminal(self, extension):
                events.append("destroy")

        res = await mod.default_call_cycle(
            FakeClient(), 0,
            extension="633000", password="pw", registrar="r",
            to_uri="sip:x@r", call_hold=0.0,
        )
        assert res["ok"] is False
        assert "call failed" in res["error"]
        assert events == ["create", "destroy"]

    async def test_run_soak_samples_until_deadline(self, mod):
        clock_value = [0.0]

        async def fake_sleep(seconds):
            clock_value[0] += seconds

        async def fetch_stats():
            return {"count": int(clock_value[0] * 10), "rss_bytes": 1000}

        result = await mod.run_soak(
            fetch_stats=fetch_stats,
            duration_seconds=0.25,
            interval_seconds=0.1,
            clock=lambda: clock_value[0],
            sleep=fake_sleep,
        )
        summary = result["summary"]
        assert summary["mode"] == "soak"
        assert summary["samples_count"] == 4
        assert summary["rss_start_bytes"] == 1000
        assert summary["keepalive_start"] == 0
        assert summary["keepalive_end"] == 2

    async def test_run_soak_records_sample_errors(self, mod):
        clock_value = [0.0]

        async def fake_sleep(seconds):
            clock_value[0] += seconds

        async def fetch_stats():
            raise ConnectionError("manager restarting")

        result = await mod.run_soak(
            fetch_stats=fetch_stats,
            duration_seconds=0.05,
            interval_seconds=0.01,
            clock=lambda: clock_value[0],
            sleep=fake_sleep,
        )
        summary = result["summary"]
        assert summary["samples_count"] >= 1
        assert summary["sample_errors"] == summary["samples_count"]
        assert result["samples"][0]["error"].startswith("ConnectionError")


class TestSoakWindowWrapper:
    def test_defaults_to_dry_run_and_requires_lease(self, soak_mod):
        parser = soak_mod.build_parser()
        args = parser.parse_args([])
        assert args.mode == "soak"
        assert args.duration == 86400.0
        assert args.interval == 300.0
        assert args.dry_run is True
        assert args.require_lease is True

        assert parser.parse_args(["--dry-run"]).dry_run is True
        executed = parser.parse_args(["--execute"])
        assert executed.dry_run is False
        assert executed.require_lease is True
        assert parser.parse_args(["--execute", "--require-lease"]).require_lease is True
        no_lease = parser.parse_args(["--execute", "--no-require-lease"])
        assert no_lease.require_lease is False

    def test_main_default_is_dry_run_without_network(self, soak_mod, capsys, monkeypatch):
        check = soak_mod.keepalive_check

        def fail_lease(*args, **kwargs):
            raise AssertionError("default dry-run must not check lease")

        def fail_run(*args, **kwargs):
            raise AssertionError("default dry-run must not execute")

        monkeypatch.setattr(check, "check_active_lease", fail_lease)
        monkeypatch.setattr(check, "_execute_run", fail_run)
        rc = soak_mod.main([])
        assert rc == 0
        plan = json.loads(capsys.readouterr().out)
        assert plan["mode"] == "soak"
        assert plan["dry_run"] is True
        assert plan["duration_seconds"] == 86400.0
        assert plan["interval_seconds"] == 300.0
        assert plan["require_lease"] is True


def test_build_plan_includes_callee_for_registrar_to_uri(monkeypatch):
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "scripts" / "r01_keepalive_check.py"
    spec = importlib.util.spec_from_file_location("r01_keepalive_check_callee", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    parser = module.build_parser()
    args = parser.parse_args(
        ["--mode", "hundred", "--registrar", "198.51.100.6:5060", "--callee", "489995"]
    )
    plan = module.build_plan(args)
    assert plan["callee"] == "489995"
    assert plan["registrar"] == "198.51.100.6:5060"
