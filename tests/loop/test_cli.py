"""CLI 测试：init/status/validate/tick/window/pause/retry/close/show/qa-token/install-timer。"""

from __future__ import annotations

import json
import stat

import pytest
from _loop_helpers import init_git_repo, loop_home, make_issue_record, write_json

from loopctl import cli, core
from loopctl.core import load_state, save_state


def _run(capsys, *argv: str, home) -> tuple[int, dict | None]:
    rc = cli.main(["--home", str(home), *argv, "--json"])
    out = capsys.readouterr().out
    data = None
    if out.strip():
        data = json.loads(out)
    return rc, data


def test_ttl_seconds():
    assert cli._ttl_seconds("90m", 30) == 5400
    assert cli._ttl_seconds("2h", 30) == 7200
    assert cli._ttl_seconds("3600s", 30) == 3600
    assert cli._ttl_seconds("45", 30) == 2700
    assert cli._ttl_seconds("", 30) == 1800
    with pytest.raises(core.LoopInputError):
        cli._ttl_seconds("abc", 30)


def test_init_status_validate(tmp_path, capsys, monkeypatch):
    home, _cfg, _state = loop_home(tmp_path)
    repo = tmp_path / "repo"
    head = init_git_repo(repo)
    fake_release = {
        "schema_version": "1.0", "release_git": head, "built_at": "2026-12-16T22:00:00+08:00",
        "dist_sha256": "d" * 64, "deployed_components": ["web"], "services_restarted": [],
        "health": "ok", "baseline": True, "loop_run": "",
    }
    monkeypatch.setattr(cli.deploy_mod, "init_release", lambda *a, **k: fake_release)
    monkeypatch.setattr(cli, "REPO_ROOT", repo)
    monkeypatch.setattr(cli, "git_head", lambda root=repo: head)
    monkeypatch.setattr(cli, "git_is_clean", lambda root=repo: True)
    monkeypatch.setattr(cli, "git_dirty_summary", lambda root=repo: "")
    monkeypatch.setattr(cli, "current_occupy_conflict", lambda root=repo: None)
    monkeypatch.setattr(cli, "r01_guard_active", lambda *a, **k: False)
    monkeypatch.setattr(cli, "active_leases", lambda: [])
    monkeypatch.setattr(cli, "write_window_status", lambda home_, cfg_, now_: (True, "manual window"))

    rc, out = _run(capsys, "init", home=home)
    assert rc == 0 and out["verdict"] == "pass"
    assert (home / "state" / "config.json").is_file()
    assert (home / "state" / "state.json").is_file()

    rc, out = _run(capsys, "status", home=home)
    assert rc == 0 and out["verdict"] == "pass"
    status = out["status"]
    assert status["window"] == {"open": True, "reason": "manual window"}
    assert status["git"] == {"head": head[:12], "clean": True, "dirty": ""}
    assert status["paused"] is None
    assert status["inbox_rounds"] == []
    assert status["r01_guard"] is False
    assert status["pending_retest"] == []
    assert status["models"] == {
        "fix": "opencode-go/deepseek-v4.1-flash",
        "chore": "omniroute/stealth/openrouter/free",
    }

    rc, out = _run(capsys, "validate", home=home)
    assert rc == 0 and out["verdict"] == "pass" and out["rounds"] == []


def test_status_lists_pending_retest_and_model_steps(tmp_path, capsys, monkeypatch):
    """拿到回执 fixed_pending_retest 后，status 必须显眼列出待复测单与当前模型（供 DSH 取轮/核 release）。"""
    home, _cfg, _state = loop_home(tmp_path)
    state = load_state(home)
    state["issues"]["LOOP-001"] = make_issue_record("LOOP-001", status="fixed_pending_retest")
    save_state(home, state)
    monkeypatch.setattr(cli, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(cli, "git_head", lambda root=tmp_path: "a" * 12)
    monkeypatch.setattr(cli, "git_is_clean", lambda root=tmp_path: True)
    monkeypatch.setattr(cli, "git_dirty_summary", lambda root=tmp_path: "")
    monkeypatch.setattr(cli, "active_leases", lambda: [])
    monkeypatch.setattr(cli, "r01_guard_active", lambda *a, **k: False)
    monkeypatch.setattr(cli, "write_window_status", lambda home_, cfg_, now_: (True, "auto"))

    rc, out = _run(capsys, "status", home=home)
    assert rc == 0 and out["status"]["pending_retest"] == ["LOOP-001"]
    assert any("待 DSH 复测：LOOP-001" in s for s in out["steps"])
    assert any("fix=opencode-go/deepseek-v4.1-flash" in s for s in out["steps"])
    assert any("chore=omniroute/stealth/openrouter/free" in s for s in out["steps"])


def test_window_pause_resume(tmp_path, capsys):
    home, _cfg, _state = loop_home(tmp_path)
    rc, out = _run(capsys, "window", "open", "--ttl", "45m", "--reason", "测试", home=home)
    assert rc == 0 and out["verdict"] == "pass"
    win = json.loads((home / "state" / "window.json").read_text(encoding="utf-8"))
    assert win["ttl_s"] == 2700 and win["reason"] == "测试"
    rc, out = _run(capsys, "window", "close", home=home)
    assert rc == 0 and out["verdict"] == "pass"
    assert not (home / "state" / "window.json").exists()
    rc, out = _run(capsys, "window", "close", home=home)
    assert rc == 0

    rc, out = _run(capsys, "pause", "--reason", "人工维护", home=home)
    assert rc == 0 and out["verdict"] == "pass"
    assert json.loads((home / "state" / "paused.json").read_text(encoding="utf-8"))["reason"] == "人工维护"
    rc, out = _run(capsys, "resume", home=home)
    assert rc == 0 and out["verdict"] == "pass"
    assert not (home / "state" / "paused.json").exists()


def test_tick_dry_run_with_valid_round(tmp_path, capsys, monkeypatch):
    home, _cfg, _state = loop_home(tmp_path)
    from _loop_helpers import add_issue, write_round

    rd = write_round(home / "inbox" / "L20261216-01", issues=["bad-filter"])
    add_issue(rd, "bad-filter")
    rc, out = _run(capsys, "tick", "--dry-run", home=home)
    assert rc == 0 and out["verdict"] == "pass" and out["dry_run"] is True
    assert "1 个待修复" in out["summary"]
    assert any("(new:bad-filter)" in s for s in out["steps"])
    assert (home / "inbox" / "L20261216-01").is_dir()
    assert (home / "outbox" / "pending.md").is_file()


def test_tick_blocked_by_pause(tmp_path, capsys, monkeypatch):
    home, _cfg, _state = loop_home(tmp_path)
    state = load_state(home)
    state["issues"]["LOOP-001"] = make_issue_record("LOOP-001", status="queued")
    save_state(home, state)
    write_json(home / "state" / "paused.json", {"reason": "维护"})
    monkeypatch.setattr(cli, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(cli, "git_is_clean", lambda root=tmp_path: True)
    monkeypatch.setattr(cli, "git_dirty_summary", lambda root=tmp_path: "")
    monkeypatch.setattr(cli, "current_occupy_conflict", lambda root=tmp_path: None)
    monkeypatch.setattr(cli, "write_window_status", lambda h, c, n: (True, "ok"))
    monkeypatch.setattr(cli, "git_commit_paths", lambda *a, **k: (True, ""))
    rc, out = _run(capsys, "tick", "--once", home=home)
    assert rc == 2 and out["verdict"] == "blocked"
    assert "暂停" in out["blocked_reason"]


def test_tick_blocked_by_window_and_call_runner(tmp_path, capsys, monkeypatch):
    home, _cfg, _state = loop_home(tmp_path)
    state = load_state(home)
    state["issues"]["LOOP-001"] = make_issue_record("LOOP-001", status="queued")
    save_state(home, state)
    monkeypatch.setattr(cli, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(cli, "git_is_clean", lambda root=tmp_path: True)
    monkeypatch.setattr(cli, "git_dirty_summary", lambda root=tmp_path: "")
    monkeypatch.setattr(cli, "current_occupy_conflict", lambda root=tmp_path: None)

    monkeypatch.setattr(cli, "write_window_status", lambda h, c, n: (False, "窗口外"))
    rc, out = _run(capsys, "tick", "--once", home=home)
    assert rc == 2 and "写窗口未开放" in out["blocked_reason"]

    # 窗口开 → 调 runner.run_fix（fake）
    calls = []

    def fake_run_fix(home_, state_, cfg_, issue_, root_, now=None):
        calls.append(issue_["loop_id"])
        issue_["status"] = "fixed_pending_retest"
        return {"ok": True, "status": "fixed_pending_retest", "run_id": "run-001-x", "loop_id": issue_["loop_id"]}

    monkeypatch.setattr(cli, "write_window_status", lambda h, c, n: (True, "manual window"))
    monkeypatch.setattr(cli.runner, "run_fix", fake_run_fix)
    rc, out = _run(capsys, "tick", "--once", home=home)
    assert rc == 0 and out["verdict"] == "pass" and out["fixed"] == ["LOOP-001"]
    assert calls == ["LOOP-001"]
    assert load_state(home)["issues"]["LOOP-001"]["status"] == "fixed_pending_retest"


def test_retry_close_show(tmp_path, capsys, monkeypatch):
    home, _cfg, _state = loop_home(tmp_path)
    repo = tmp_path / "repo"
    init_git_repo(repo)
    state = load_state(home)
    issue = make_issue_record("LOOP-001", status="blocked")
    issue["attempts"] = 2
    issue["blocked_reason"] = "attempt 2 失败"
    state["issues"]["LOOP-001"] = issue
    save_state(home, state)

    rc, out = _run(capsys, "show", "LOOP-001", home=home)
    assert rc == 0 and out["issue"]["status"] == "blocked"

    rc, out = _run(capsys, "retry", "LOOP-001", "--reason", "人工确认", home=home)
    assert rc == 0 and out["verdict"] == "pass"
    assert load_state(home)["issues"]["LOOP-001"]["status"] == "queued"
    assert load_state(home)["issues"]["LOOP-001"]["attempts"] == 0

    commits = []
    monkeypatch.setattr(cli, "REPO_ROOT", repo)
    monkeypatch.setattr(cli, "git_commit_paths", lambda root, msg, paths, timeout=300: (commits.append((root, msg, paths)) or (True, "")))
    rc, out = _run(capsys, "close", "LOOP-001", "--reason", "人工确认", home=home)
    assert rc == 0 and out["verdict"] == "pass"
    assert load_state(home)["issues"]["LOOP-001"]["status"] == "closed"
    assert "| LOOP-001 |" in (repo / "docs" / "bug_tracker.md").read_text(encoding="utf-8")
    assert "已关闭（人工" in (repo / "docs" / "bug_tracker.md").read_text(encoding="utf-8")
    assert commits and commits[0][1].startswith("docs(loop): 人工关闭 LOOP-001")

    rc, out = _run(capsys, "retry", "LOOP-999", home=home)
    assert rc == 3 and out["verdict"] == "invalid-input"


def test_qa_token_and_revoke(tmp_path, capsys, monkeypatch):
    home, _cfg, _state = loop_home(tmp_path)
    monkeypatch.setattr(cli.qa_mod, "login", lambda cfg: "tok-xyz")
    monkeypatch.setattr(cli.qa_mod, "read_credentials", lambda cfg: ("admin", "x"))
    rc, out = _run(capsys, "qa-token", home=home)
    assert rc == 0 and out["verdict"] == "pass"
    token_file = home / "state" / "qa_token"
    assert token_file.read_text(encoding="utf-8").strip() == "tok-xyz"
    assert stat.S_IMODE(token_file.stat().st_mode) == 0o600
    assert "tok-xyz" not in json.dumps(out)
    meta = json.loads((home / "state" / "qa_token.meta.json").read_text(encoding="utf-8"))
    assert meta["revoked"] is False and meta["user"] == "admin"

    monkeypatch.setattr(cli.qa_mod, "logout", lambda cfg, token: True)
    rc, out = _run(capsys, "qa-token", "--revoke", home=home)
    assert rc == 0 and out["verdict"] == "pass"
    assert not token_file.exists()
    assert json.loads((home / "state" / "qa_token.meta.json").read_text(encoding="utf-8"))["revoked"] is True


def test_install_timer_dry_run(tmp_path, capsys):
    home, _cfg, _state = loop_home(tmp_path)
    rc, out = _run(capsys, "install-timer", "--dry-run", home=home)
    assert rc == 0 and out["verdict"] == "pass"
    assert (home / "systemd" / "loop-tick.service").is_file()
    assert (home / "systemd" / "loop-tick.timer").is_file()
    service = (home / "systemd" / "loop-tick.service").read_text(encoding="utf-8")
    assert "scripts/loop tick --once --json" in service
    assert "SuccessExitStatus=0 2" in service
    timer = (home / "systemd" / "loop-tick.timer").read_text(encoding="utf-8")
    assert "OnCalendar=*:0/15" in timer
    assert (home / "systemd" / "loop-prune.service").is_file()
    assert (home / "systemd" / "loop-prune.timer").is_file()
    prune_service = (home / "systemd" / "loop-prune.service").read_text(encoding="utf-8")
    assert "scripts/loop prune --apply --json" in prune_service
    prune_timer = (home / "systemd" / "loop-prune.timer").read_text(encoding="utf-8")
    assert "OnCalendar=*-*-* 04:30:00 Asia/Shanghai" in prune_timer
    assert any("prune 每日 04:30" in step for step in out["steps"])
    assert out["steps"] == [f"units 已写入 {home / 'systemd'}（tick 每 15 分钟 + prune 每日 04:30）", "未 enable（默认只写 unit；加 --enable 安装并启动 timer）"]


def test_parser_error_exit_code(tmp_path, capsys):
    home, _cfg, _state = loop_home(tmp_path)
    rc = cli.main(["--home", str(home), "no-such-command"])
    assert rc == 3
    assert "invalid-input" in capsys.readouterr().out
