"""`atip flow`：迁移/核对门禁的薄封装（不连真实 DB，mock subprocess）。"""

from types import SimpleNamespace

from atip import cli


def _proc(returncode=0, stdout="ok", stderr=""):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


def _args(**overrides):
    base = dict(
        flow_action="plan", db_url=None, case_id=None, include_deprecated=False,
        backup_dir=None, limit=None, verify=False, timeout=60,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_plan_maps_to_script_and_passes_through_options(monkeypatch):
    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        return _proc(0, "格式分布")

    monkeypatch.setattr(cli, "_run", fake_run)
    verdict = cli.cmd_flow(_args(flow_action="apply", case_id="TC-PBXALM-001", limit=5, verify=True))
    assert verdict["verdict"] == "pass"
    cmd = captured["cmd"]
    assert cmd[-6:] == ["apply", "--case-id", "TC-PBXALM-001", "--limit", "5", "--verify"] or (
        "apply" in cmd and "--case-id" in cmd and "--verify" in cmd
    )


def test_verify_action_runs_plan_with_verify_flag(monkeypatch):
    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        return _proc(0)

    monkeypatch.setattr(cli, "_run", fake_run)
    cli.cmd_flow(_args(flow_action="verify"))
    assert "plan" in captured["cmd"] and "--verify" in captured["cmd"]


def test_db_blocked_maps_to_blocked(monkeypatch):
    monkeypatch.setattr(cli, "_run", lambda cmd, **kwargs: _proc(2, "", "数据库连接串不可用"))
    verdict = cli.cmd_flow(_args())
    assert verdict["verdict"] == "blocked"
    assert "flow-plan-rc2" in verdict["failures"][0]["id"]


def test_mismatch_is_fail(monkeypatch):
    monkeypatch.setattr(cli, "_run", lambda cmd, **kwargs: _proc(1, "digest 不一致"))
    verdict = cli.cmd_flow(_args(flow_action="verify"))
    assert verdict["verdict"] == "fail"
