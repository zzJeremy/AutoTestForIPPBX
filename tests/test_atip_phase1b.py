"""tests/test_atip_phase1b.py — lease/evidence/gate/report/hooks 与门控路径回归（L1，纯逻辑）。

规格：docs/design/workbench-design-autotest-for-ippbx.md §4.7/§4.8/§4.2/§3.5。
真机命令只测 blocked/门控路径（环境无关）；真机执行属 G-human，不在单元测试触发。
"""

import json
import subprocess
import time
from pathlib import Path

import pytest
import yaml

from atip import cli, evidence, lease, plan, report

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def lease_env(tmp_path, monkeypatch):
    monkeypatch.setenv("ATIP_LOCK_DIR", str(tmp_path / "locks"))
    monkeypatch.setenv("ATIP_LEASE_DOC", str(tmp_path / "device_lease.md"))
    monkeypatch.setenv("ATIP_AGENT", "tester")
    return tmp_path


def _real_head() -> str:
    return subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True
    ).stdout.strip()


class TestLease:
    def test_acquire_requires_restore_plan(self, lease_env):
        with pytest.raises(lease.LeaseError):
            lease.acquire("192.0.2.1", "tester", restore_plan="")

    def test_acquire_release_cycle(self, lease_env):
        lease.acquire("192.0.2.1", "tester", restore_plan="备份配置 X")
        assert (lease_env / "locks" / "atip-192.0.2.1.lock").is_dir()
        ledger = (lease_env / "device_lease.md").read_text(encoding="utf-8")
        assert "192.0.2.1" in ledger and "备份配置 X" in ledger
        lease.release("192.0.2.1", "tester")
        assert not (lease_env / "locks" / "atip-192.0.2.1.lock").exists()

    def test_conflict_second_agent_blocked(self, lease_env):
        lease.acquire("192.0.2.1", "agent-a", restore_plan="p")
        with pytest.raises(lease.LeaseError, match="agent-a"):
            lease.acquire("192.0.2.1", "agent-b", restore_plan="p")

    def test_stale_lease_reclaimed(self, lease_env):
        lease.acquire("192.0.2.1", "dead-agent", ttl_s=-10, restore_plan="p")
        info = lease.acquire("192.0.2.1", "new-agent", restore_plan="p")  # 过期回收
        assert info["agent"] == "new-agent"

    def test_require_paths(self, lease_env):
        with pytest.raises(lease.LeaseError, match="缺"):
            lease.require("192.0.2.1", "tester")
        lease.acquire("192.0.2.1", "other", restore_plan="p")
        with pytest.raises(lease.LeaseError, match="只读"):
            lease.require("192.0.2.1", "tester")
        lease.release("192.0.2.1", "other")
        lease.acquire("192.0.2.1", "tester", ttl_s=-10, restore_plan="p")
        with pytest.raises(lease.LeaseError, match="过期"):
            lease.require("192.0.2.1", "tester")

    def test_renew_extends(self, lease_env):
        lease.acquire("192.0.2.1", "tester", ttl_s=10, restore_plan="p")
        before = lease._read_info("192.0.2.1")["expires_at"]
        time.sleep(0.01)
        lease.renew("192.0.2.1", "tester", ttl_s=3600)
        assert lease._read_info("192.0.2.1")["expires_at"] > before

    def test_release_wrong_agent_needs_force(self, lease_env):
        lease.acquire("192.0.2.1", "holder", restore_plan="p")
        with pytest.raises(lease.LeaseError):
            lease.release("192.0.2.1", "intruder")
        lease.release("192.0.2.1", "intruder", force=True)


class TestLeaseCLI:
    def test_cli_acquire_conflict_release(self, lease_env, capsys, monkeypatch):
        assert cli.main(["lease", "192.0.2.1", "acquire", "--restore-plan", "备份", "--json"]) == 0
        monkeypatch.setenv("ATIP_AGENT", "other")
        assert cli.main(["lease", "192.0.2.1", "acquire", "--restore-plan", "p", "--json"]) == 2  # blocked
        monkeypatch.setenv("ATIP_AGENT", "tester")
        assert cli.main(["lease", "192.0.2.1", "release", "--json"]) == 0


class TestEvidence:
    def _doc(self, tmp_path, head=None, cleanup="- 无真机写操作", extra=""):
        head = head or _real_head()
        doc = tmp_path / "session.md"
        (tmp_path / "assets").mkdir(exist_ok=True)
        doc.write_text(
            f"# 测试会话：x\n\n"
            f"- Agent/模型：tester\n- 时间(Asia/Shanghai)：2026-11-26 12:00\n"
            f"- Git：master / HEAD {head} / dirty? no\n- 环境：181\n- 目标：x\n\n"
            f"## 执行\n\n| ID | 结果 |\n|---|---|\n| W1 | PASS |\n\n"
            f"## 发现的问题\n\n- 无\n\n## 清理\n\n{cleanup}\n\n"
            f"## 结论与未覆盖\n\n- 结论\n{extra}",
            encoding="utf-8",
        )
        return doc

    def test_valid_doc_pass(self, tmp_path):
        findings, _ = evidence.check_session_doc(self._doc(tmp_path))
        assert findings == []

    def test_empty_cleanup_flagged(self, tmp_path):
        findings, _ = evidence.check_session_doc(self._doc(tmp_path, cleanup="-"))
        assert any("清理段为空" in f for f in findings)

    def test_missing_evidence_path_flagged(self, tmp_path):
        doc = self._doc(tmp_path, extra="\n证据：assets/nonexistent.png\n")
        findings, _ = evidence.check_session_doc(doc)
        assert any("证据路径不存在" in f for f in findings)

    def test_verdict_head_mismatch_flagged(self, tmp_path):
        doc = self._doc(tmp_path, extra="\nverdict-json：assets/x.verdict.json\n")
        (tmp_path / "assets" / "x.verdict.json").write_text(
            json.dumps({"git": {"head": "deadbee"}, "verdict": "pass"}), encoding="utf-8"
        )
        findings, _ = evidence.check_session_doc(doc)
        assert any("三方对账失败" in f for f in findings)

    def test_unknown_head_flagged(self, tmp_path):
        findings, _ = evidence.check_session_doc(self._doc(tmp_path, head="0000000"))
        assert any("不存在" in f for f in findings)


def _card(**over):
    base = {
        "id": "TASK-TEST-001",
        "requirement": ["F104"],
        "layer": "L1",
        "scope": ["app/services/"],
        "verify": [{"cmd": "atip check", "expect": "pass"}],
        "evidence": {"session_doc": "docs/testing/sessions/x.md"},
    }
    base.update(over)
    return base


class TestGate:
    def test_valid_card_pass(self, tmp_path, lease_env):
        card = tmp_path / "card.yaml"
        card.write_text(yaml.safe_dump(_card(), allow_unicode=True), encoding="utf-8")
        assert cli.main(["gate", "plan", str(card), "--json"]) == 0

    def test_missing_fields_exit_3(self, tmp_path, lease_env):
        card = tmp_path / "card.yaml"
        bad = _card()
        del bad["requirement"]
        card.write_text(yaml.safe_dump(bad, allow_unicode=True), encoding="utf-8")
        assert cli.main(["gate", "plan", str(card), "--json"]) == 3  # invalid-input，非 fail/blocked

    def test_live_devices_without_lease_blocked(self, tmp_path, lease_env):
        card = tmp_path / "card.yaml"
        card.write_text(yaml.safe_dump(_card(live_devices=["192.0.2.9"]), allow_unicode=True), encoding="utf-8")
        assert cli.main(["gate", "plan", str(card), "--json"]) == 2

    def test_prompt_open_bug_dup_fail(self, tmp_path, lease_env):
        # 真实 bug_tracker 中仍为开放/部分修复的条目 → ID 级查重命中（R-01 已关闭）
        assert "F-01" in plan.open_bug_ids()
        card = tmp_path / "card.yaml"
        card.write_text(yaml.safe_dump(_card(refs={"bugs": ["F-01"]}), allow_unicode=True), encoding="utf-8")
        assert cli.main(["gate", "prompt", str(card), "--json"]) == 1

    def test_validate_card_errors(self):
        assert plan.validate_card(_card()) == []
        assert plan.validate_card(_card(layer="L9"))
        assert plan.validate_card(_card(verify=[{"cmd": "atip check", "expect": "maybe"}]))


class TestGateBacklog:
    def test_scan_report_mode_exit_zero(self, tmp_path):
        exp = tmp_path / "exp"
        exp.mkdir()
        (exp / "经验记录.md").write_text("### 2026-11-26 新条目\n- x\n", encoding="utf-8")
        code = cli.main(
            [
                "gate",
                "backlog",
                "--scan",
                "--state",
                str(tmp_path / "state.json"),
                "--experience-dir",
                str(exp),
                "--json",
            ]
        )
        assert code == 0  # 报告模式不阻断

    def test_update_state_writes_watermark(self, tmp_path):
        state = tmp_path / "state.json"
        exp = tmp_path / "exp"
        exp.mkdir()
        (exp / "经验记录.md").write_text("### 2026-11-26 新条目\n- x\n", encoding="utf-8")
        code = cli.main(
            [
                "gate",
                "backlog",
                "--scan",
                "--update-state",
                "--state",
                str(state),
                "--experience-dir",
                str(exp),
                "--json",
            ]
        )
        assert code == 0
        assert json.loads(state.read_text(encoding="utf-8"))["last_scan"]


class TestReport:
    def test_aggregate_and_since(self, tmp_path):
        for name, verdict, date in [
            ("a", "pass", "2026-11-25"),
            ("b", "fail", "2026-11-26"),
            ("c", "blocked", "2026-11-26"),
        ]:
            (tmp_path / f"{name}.verdict.json").write_text(
                json.dumps(
                    {
                        "verdict": verdict,
                        "gate": "L1",
                        "started_at": f"{date}T12:00:00+08:00",
                        "duration_s": 10,
                        "command": f"atip {name}",
                        "failures": [{"first_look": "x"}] if verdict != "pass" else [],
                    }
                ),
                encoding="utf-8",
            )
        agg = report.aggregate(report.collect(tmp_path))
        assert agg["total"] == 3 and agg["pass_rate"] == 0.5
        assert len(agg["blocked"]) == 1
        agg2 = report.aggregate(report.collect(tmp_path, since="2026-11-26"))
        assert agg2["total"] == 2

    def test_cli_report(self, tmp_path):
        assert cli.main(["report", "--dir", str(tmp_path), "--json"]) == 0


class TestBlockedPaths:
    """真机命令的门控/预约路径必须环境无关地落 blocked（退出 2），绝不静默降级。"""

    def test_integration_gate_unset(self, monkeypatch, lease_env):
        monkeypatch.delenv("IPPBX_RUN_LIVE_API_TESTS", raising=False)
        monkeypatch.delenv("IPPBX_RUN_LIVE_SIP_INTEGRATION", raising=False)
        assert cli.main(["integration", "--json"]) == 2

    def test_live_without_lease(self, monkeypatch, lease_env):
        monkeypatch.setenv("IPPBX_REGISTRAR", "192.0.2.9:5060")
        assert cli.main(["live", "--json"]) == 2

    def test_e2e_flow_without_lease(self, lease_env):
        assert cli.main(["e2e", "--flow", "--device", "192.0.2.9", "--json"]) == 2

    def test_soak_without_lease(self, lease_env):
        assert cli.main(["soak", "--target", "192.0.2.9:15082", "--json"]) == 2

    def test_soak_status_no_job(self, lease_env):
        assert cli.main(["soak", "--status", "--target", "192.0.2.9:15082", "--json"]) == 2


class TestHooks:
    def test_dry_run_does_not_change_config(self):
        before = subprocess.run(
            ["git", "config", "--get", "core.hooksPath"], cwd=ROOT, capture_output=True, text=True
        ).stdout.strip()
        assert cli.main(["hooks", "install", "--dry-run", "--json"]) == 0
        after = subprocess.run(
            ["git", "config", "--get", "core.hooksPath"], cwd=ROOT, capture_output=True, text=True
        ).stdout.strip()
        assert before == after

    def test_pre_commit_hook_exists_and_executable(self):
        hook = ROOT / "scripts" / "hooks" / "pre-commit"
        assert hook.exists() and hook.stat().st_mode & 0o111
