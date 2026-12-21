"""tests/test_atip_front.py — 前端等价门禁回归（L1，受控 subprocess）。"""

import subprocess
from types import SimpleNamespace

from atip import cli, front


def _proc(returncode=0, stdout="ok", stderr=""):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


class TestPreflight:
    def test_ok_when_web_complete(self, tmp_path, monkeypatch):
        (tmp_path / "package.json").write_text("{}", encoding="utf-8")
        (tmp_path / "node_modules").mkdir()
        monkeypatch.setattr(front.shutil, "which", lambda tool: f"/usr/bin/{tool}")
        assert front.preflight(tmp_path) == []

    def test_missing_node_modules(self, tmp_path, monkeypatch):
        (tmp_path / "package.json").write_text("{}", encoding="utf-8")
        monkeypatch.setattr(front.shutil, "which", lambda tool: f"/usr/bin/{tool}")
        problems = front.preflight(tmp_path)
        assert any("node_modules" in p for p in problems)

    def test_missing_web(self, tmp_path):
        assert front.preflight(tmp_path / "nope")

    def test_type_command_is_local_binary(self, tmp_path):
        cmd = front.command_for("type", tmp_path)
        assert cmd[0] == str(tmp_path / "node_modules" / ".bin" / "vue-tsc")
        assert cmd[1] == "--noEmit"


class TestRunAction:
    def test_pass(self, tmp_path, monkeypatch):
        monkeypatch.setattr(front.subprocess, "run", lambda *a, **k: _proc(0))
        result = front.run_action("unit", tmp_path)
        assert result["status"] == "pass" and result["exit_code"] == 0

    def test_fail(self, tmp_path, monkeypatch):
        monkeypatch.setattr(front.subprocess, "run", lambda *a, **k: _proc(1, "", "boom"))
        result = front.run_action("build", tmp_path)
        assert result["status"] == "fail" and "boom" in result["tail"]

    def test_timeout_is_error(self, tmp_path, monkeypatch):
        def boom(*a, **k):
            raise subprocess.TimeoutExpired(cmd="x", timeout=1)

        monkeypatch.setattr(front.subprocess, "run", boom)
        assert front.run_action("unit", tmp_path)["status"] == "error"

    def test_type_missing_binary_blocked(self, tmp_path):
        result = front.run_action("type", tmp_path)
        assert result["status"] == "blocked"


class TestFrontCLI:
    def test_all_pass(self, monkeypatch):
        monkeypatch.setattr(cli.front, "preflight", lambda: [])
        monkeypatch.setattr(cli.front, "run_action", lambda action: {"action": action, "status": "pass"})
        assert cli.main(["front", "all", "--json"]) == 0

    def test_fail(self, monkeypatch):
        monkeypatch.setattr(cli.front, "preflight", lambda: [])
        monkeypatch.setattr(cli.front, "run_action", lambda action: {"action": action, "status": "fail", "tail": "x"})
        assert cli.main(["front", "unit", "--json"]) == 1

    def test_env_blocked(self, monkeypatch):
        monkeypatch.setattr(cli.front, "preflight", lambda: ["web/node_modules 不存在"])
        assert cli.main(["front", "all", "--json"]) == 2

    def test_tool_error(self, monkeypatch):
        monkeypatch.setattr(cli.front, "preflight", lambda: [])
        monkeypatch.setattr(
            cli.front, "run_action", lambda action: {"action": action, "status": "error", "reason": "超时"}
        )
        assert cli.main(["front", "build", "--json"]) == 4
