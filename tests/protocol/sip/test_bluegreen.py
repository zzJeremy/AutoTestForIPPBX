"""R-01-B 蓝绿 SipManager cell 离线单测（不创建真实 socket/不启动真实进程/不调用 systemctl）。"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import app.protocol.sip.bluegreen as bg
import app.protocol.sip.sip_client as sip_client_mod
from app.protocol.sip.bluegreen import (
    BlueGreenController,
    InvalidInputError,
    ProvisionError,
    SwitchError,
)

ROOT = Path(__file__).resolve().parents[3]
BG_ENV_VARS = (
    "IPPBX_SIP_SOCKET_DIR",
    "IPPBX_SIP_SOCKET_PATH",
    "IPPBX_SIP_BG_READY_TIMEOUT",
    "IPPBX_SIP_BG_POLL_INTERVAL",
    "IPPBX_SIP_BG_REQUIRE_HEALTH",
    "IPPBX_SIP_BG_PROBE_TIMEOUT",
    "IPPBX_SIP_BG_STOP_TIMEOUT",
    "IPPBX_SIP_BG_LAUNCHER_CMD",
)


class FakeHandle:
    """假进程句柄：只记录 stop 调用，不启动任何进程。"""

    def __init__(self, pid: int = 4242, exited: bool = False):
        self.pid = pid
        self._exited = exited
        self.terminated = 0
        self.killed = 0
        self.waited = 0

    def terminate(self) -> None:
        self.terminated += 1
        self._exited = True

    def kill(self) -> None:
        self.killed += 1
        self._exited = True

    def poll(self):
        return 0 if self._exited else None

    def wait(self, timeout=None):
        self.waited += 1
        if not self._exited:
            raise subprocess.TimeoutExpired(cmd="fake-cell", timeout=timeout or 0)
        return 0


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in BG_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    yield


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("", encoding="utf-8")
    return path


def _existing_probe(path: str) -> bool:
    return Path(path).exists()


def _make_launcher(*, create: bool = True, handle: FakeHandle | None = None):
    calls: list[tuple[int, str]] = []
    handles: list[FakeHandle] = []

    def launcher(generation: int, socket_path: str):
        calls.append((generation, socket_path))
        if create:
            _touch(Path(socket_path))
        proc = handle or FakeHandle(pid=5000 + generation)
        handles.append(proc)
        return proc

    return launcher, calls, handles


def _load_cli_module():
    script = ROOT / "scripts" / "sip_bluegreen.py"
    spec = importlib.util.spec_from_file_location("sip_bluegreen_cli_test", script)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# generation 分配与路径/参数校验
# ---------------------------------------------------------------------------


def test_generation_allocation_monotonic_and_locked_concurrently(tmp_path):
    controller = BlueGreenController(tmp_path)
    assert controller.peek_next_generation() == 1
    assert not (tmp_path / bg.STATE_FILENAME).exists()  # peek 不落盘

    assert controller.next_generation() == 1
    assert controller.next_generation() == 2
    _touch(tmp_path / "manager.5.sock")
    assert controller.next_generation() == 6
    # socket 文件被清理后仍不回退
    (tmp_path / "manager.5.sock").unlink()
    assert controller.next_generation() == 7
    assert controller.peek_next_generation() == 8

    conc_dir = tmp_path / "concurrent"
    conc_dir.mkdir()

    def allocate(_):
        return BlueGreenController(conc_dir).next_generation()

    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(allocate, range(16)))
    assert sorted(results) == list(range(1, 17))
    assert len(set(results)) == 16
    state = json.loads((conc_dir / bg.STATE_FILENAME).read_text(encoding="utf-8"))
    assert state["last_generation"] == 16


def test_generation_and_path_validation(tmp_path):
    controller = BlueGreenController(tmp_path)
    for bad in (0, -1, "2", 1.5, True, None):
        with pytest.raises(InvalidInputError):
            controller.socket_path_for(bad)  # type: ignore[arg-type]
        with pytest.raises(InvalidInputError):
            controller.switch_current(bad)  # type: ignore[arg-type]

    with pytest.raises(InvalidInputError):
        BlueGreenController(str(tmp_path / ".." / "escape"))
    with pytest.raises(InvalidInputError):
        BlueGreenController(tmp_path, str(tmp_path / ".." / "manager.sock"))
    with pytest.raises(InvalidInputError):
        BlueGreenController(tmp_path, tmp_path / "manager.3.sock")
    with pytest.raises(InvalidInputError):
        BlueGreenController("")
    with pytest.raises(InvalidInputError):
        BlueGreenController(tmp_path, run_dir=tmp_path / "other")


def test_socket_path_for_uses_manager_generation_name(tmp_path):
    controller = BlueGreenController(tmp_path)
    assert controller.socket_path_for(12) == tmp_path / "manager.12.sock"
    assert controller.current_path == tmp_path / "manager.sock"


def test_env_configuration_knobs(tmp_path, monkeypatch):
    monkeypatch.setenv("IPPBX_SIP_SOCKET_DIR", str(tmp_path / "run"))
    monkeypatch.setenv("IPPBX_SIP_SOCKET_PATH", str(tmp_path / "cur" / "manager.sock"))
    monkeypatch.setenv("IPPBX_SIP_BG_READY_TIMEOUT", "2.5")
    monkeypatch.setenv("IPPBX_SIP_BG_POLL_INTERVAL", "0.05")
    monkeypatch.setenv("IPPBX_SIP_BG_REQUIRE_HEALTH", "false")
    monkeypatch.setenv("IPPBX_SIP_BG_PROBE_TIMEOUT", "1.5")
    ctrl = BlueGreenController()
    assert ctrl.socket_dir == tmp_path / "run"
    assert ctrl.current_path == tmp_path / "cur" / "manager.sock"
    assert ctrl.ready_timeout == 2.5
    assert ctrl.poll_interval == 0.05
    assert ctrl.require_health is False
    assert ctrl.probe_timeout == 1.5

    monkeypatch.setenv("IPPBX_SIP_BG_READY_TIMEOUT", "not-a-number")
    monkeypatch.setenv("IPPBX_SIP_BG_REQUIRE_HEALTH", "maybe")
    ctrl2 = BlueGreenController()
    assert ctrl2.ready_timeout == bg.DEFAULT_READY_TIMEOUT
    assert ctrl2.require_health is True


# ---------------------------------------------------------------------------
# 原子切换（symlink / 指针回退）
# ---------------------------------------------------------------------------


def test_symlink_atomic_switch_and_current_pointer(tmp_path):
    cell1 = _touch(tmp_path / "manager.1.sock")
    cell2 = _touch(tmp_path / "manager.2.sock")
    current = tmp_path / "manager.sock"
    ctrl = BlueGreenController(tmp_path, current, probe=_existing_probe)

    assert ctrl.switch_current(1) is None
    assert current.is_symlink()
    assert os.readlink(current) == str(cell1)
    assert ctrl.current_generation() == 1

    assert ctrl.switch_current(2) == 1
    assert current.is_symlink()
    assert os.readlink(current) == str(cell2)
    assert ctrl.current_generation() == 2
    # 不残留临时链接文件
    assert not list(tmp_path.glob(".manager.sock.tmp.*"))


def test_pointer_file_fallback_when_symlink_unavailable(tmp_path, monkeypatch):
    cell1 = _touch(tmp_path / "manager.1.sock")
    cell2 = _touch(tmp_path / "manager.2.sock")
    current = tmp_path / "manager.sock"
    ctrl = BlueGreenController(tmp_path, current, probe=_existing_probe)

    def _broken_symlink(*args, **kwargs):
        raise OSError("symlink unsupported")

    monkeypatch.setattr(bg.os, "symlink", _broken_symlink)
    assert ctrl.switch_current(1) is None
    assert not current.is_symlink()
    assert current.is_file()
    assert current.read_text(encoding="utf-8").strip() == str(cell1)
    assert ctrl.current_generation() == 1

    assert ctrl.switch_current(2) == 1
    assert current.read_text(encoding="utf-8").strip() == str(cell2)
    assert ctrl.current_generation() == 2


# ---------------------------------------------------------------------------
# provision / 健康等待 / 失败清理 / 切换
# ---------------------------------------------------------------------------


def test_provision_waits_for_health_then_switches_and_drains_old(tmp_path):
    launcher, calls, handles = _make_launcher()
    probe_calls: list[str] = []

    def flaky_probe(path: str) -> bool:
        probe_calls.append(path)
        # 前两次失败，验证轮询等待而不是一次失败就退出
        return Path(path).exists() and len(probe_calls) >= 3

    drained: list[int] = []
    ctrl = BlueGreenController(
        tmp_path,
        tmp_path / "manager.sock",
        launcher=launcher,
        probe=flaky_probe,
        ready_timeout=1.0,
        poll_interval=0.005,
    )
    first = ctrl.provision_generation()
    assert first["generation"] == 1
    assert first["healthy"] is True
    assert first["switched"] is False
    assert len(probe_calls) == 3
    assert len(calls) == 1
    assert calls[0][0] == 1
    assert (tmp_path / "manager.1.sock").exists()
    assert not (tmp_path / "manager.sock").exists()  # 未健康前不切换

    # 手动切到已就绪的 gen1，再启动 gen2 健康后自动切换并排空旧 cell
    ctrl.probe = _existing_probe
    assert ctrl.switch_current(1) is None
    second = ctrl.provision_generation(switch=True, drain_old=drained.append)
    assert second["generation"] == 2
    assert second["switched"] is True
    assert second["previous_generation"] == 1
    assert drained == [1]
    assert ctrl.current_generation() == 2
    assert os.readlink(tmp_path / "manager.sock") == str(tmp_path / "manager.2.sock")
    assert handles[0].terminated == 0  # 旧 cell 不立即强杀
    assert ctrl.status()["cells"][0]["state"] == "draining"


def test_provision_timeout_cleans_new_cell_and_keeps_current(tmp_path):
    cell1 = _touch(tmp_path / "manager.1.sock")
    current = tmp_path / "manager.sock"
    ctrl = BlueGreenController(tmp_path, current, probe=_existing_probe)
    assert ctrl.switch_current(1) is None
    old_target = os.readlink(current)

    handle = FakeHandle(pid=6001)
    launcher, _, _ = _make_launcher(handle=handle)

    def unhealthy_new(path: str) -> bool:
        return not Path(path).name.startswith("manager.2.")

    ctrl.probe = unhealthy_new
    with pytest.raises(ProvisionError) as excinfo:
        ctrl.provision_generation(launcher, ready_timeout=0.05, poll_interval=0.005)
    assert excinfo.value.generation == 2
    assert handle.terminated == 1
    assert os.readlink(current) == old_target
    assert ctrl.current_generation() == 1
    assert cell1.exists()
    assert not (tmp_path / "manager.2.sock").exists()
    state = json.loads((tmp_path / bg.STATE_FILENAME).read_text(encoding="utf-8"))
    assert "2" not in state.get("cells", {})


def test_unhealthy_new_cell_with_switch_requested_never_switches(tmp_path):
    _touch(tmp_path / "manager.1.sock")
    current = tmp_path / "manager.sock"
    ctrl = BlueGreenController(tmp_path, current, probe=_existing_probe)
    ctrl.switch_current(1)
    old_target = os.readlink(current)

    handle = FakeHandle(pid=6002)
    launcher, _, _ = _make_launcher(handle=handle)
    ctrl.probe = lambda path: Path(path).name == "manager.1.sock"
    with pytest.raises(ProvisionError):
        ctrl.provision_generation(launcher, switch=True, ready_timeout=0.05, poll_interval=0.005)
    assert handle.terminated == 1
    assert os.readlink(current) == old_target
    assert ctrl.current_generation() == 1
    assert not (tmp_path / "manager.2.sock").exists()


def test_provision_timeout_without_socket_file_cleans_and_launcher_error(tmp_path):
    handle = FakeHandle(pid=6003)
    launcher, _, _ = _make_launcher(create=False, handle=handle)
    ctrl = BlueGreenController(tmp_path, probe=_existing_probe)
    with pytest.raises(ProvisionError):
        ctrl.provision_generation(launcher, ready_timeout=0.02, poll_interval=0.005)
    assert handle.terminated == 1
    assert ctrl.peek_next_generation() == 2  # 失败 generation 不复用

    def failing_launcher(generation: int, socket_path: str):
        raise RuntimeError("exec failed")

    with pytest.raises(ProvisionError):
        ctrl.provision_generation(failing_launcher, ready_timeout=0.02)
    assert not (tmp_path / "manager.sock").exists()


def test_provision_detects_early_process_exit(tmp_path):
    handle = FakeHandle(pid=6004, exited=True)
    launcher, _, _ = _make_launcher(handle=handle)
    ctrl = BlueGreenController(tmp_path, probe=_existing_probe)
    with pytest.raises(ProvisionError, match="process_exited"):
        ctrl.provision_generation(launcher, ready_timeout=0.5, poll_interval=0.005)


def test_provision_with_health_disabled_uses_socket_existence(tmp_path):
    launcher, _, handles = _make_launcher()
    ctrl = BlueGreenController(tmp_path, launcher=launcher, require_health=False)

    def must_not_probe(path: str) -> bool:
        raise AssertionError("probe should not be called when require_health=False")

    ctrl.probe = must_not_probe
    result = ctrl.provision_generation(ready_timeout=0.2, poll_interval=0.005)
    assert result["generation"] == 1
    assert handles[0].terminated == 0


# ---------------------------------------------------------------------------
# switch 失败 / rollback / drain / cleanup / status
# ---------------------------------------------------------------------------


def test_switch_missing_or_unhealthy_leaves_old_current(tmp_path):
    cell1 = _touch(tmp_path / "manager.1.sock")
    current = tmp_path / "manager.sock"
    ctrl = BlueGreenController(tmp_path, current, probe=_existing_probe)
    ctrl.switch_current(1)
    old_target = os.readlink(current)

    with pytest.raises(SwitchError):
        ctrl.switch_current(99)
    assert os.readlink(current) == old_target

    cell2 = _touch(tmp_path / "manager.2.sock")
    with pytest.raises(SwitchError):
        ctrl.switch_current(2, probe=lambda path: Path(path) == cell1)
    assert os.readlink(current) == old_target
    assert ctrl.current_generation() == 1

    with pytest.raises(SwitchError):
        ctrl.switch_current(2, probe=lambda path: (_ for _ in ()).throw(RuntimeError("boom")))
    assert os.readlink(current) == old_target

    # 指针更新本身失败时保持旧 current，且抛 SwitchError
    original_atomic = ctrl._atomic_update_current
    ctrl._atomic_update_current = lambda path: (_ for _ in ()).throw(OSError("disk full"))
    with pytest.raises(SwitchError):
        ctrl.switch_current(2, probe=lambda path: True)
    assert os.readlink(current) == old_target
    ctrl._atomic_update_current = original_atomic
    assert cell2.exists()


def test_switch_health_disabled_still_requires_socket(tmp_path):
    current = tmp_path / "manager.sock"
    ctrl = BlueGreenController(tmp_path, current, require_health=False)
    with pytest.raises(SwitchError):
        ctrl.switch_current(1)
    _touch(tmp_path / "manager.1.sock")
    assert ctrl.switch_current(1) is None
    assert ctrl.current_generation() == 1


def test_rollback_calls_drain_and_restores_previous_generation(tmp_path):
    launcher, _, _ = _make_launcher()
    drained: list[int] = []
    ctrl = BlueGreenController(
        tmp_path,
        tmp_path / "manager.sock",
        launcher=launcher,
        probe=_existing_probe,
        poll_interval=0.005,
    )
    ctrl.provision_generation(switch=True, drain_old=drained.append)
    ctrl.provision_generation(switch=True, drain_old=drained.append)
    assert ctrl.current_generation() == 2
    assert drained == [1]

    old = ctrl.rollback(1, probe=_existing_probe, drain_old=drained.append)
    assert old == 2
    assert ctrl.current_generation() == 1
    assert drained == [1, 2]
    assert ctrl.last_switch["action"] == "rollback"
    assert os.readlink(tmp_path / "manager.sock") == str(tmp_path / "manager.1.sock")

    with pytest.raises(SwitchError):
        ctrl.rollback(42, probe=_existing_probe)
    assert ctrl.current_generation() == 1


def test_drain_and_stop_and_cleanup_refuse_current(tmp_path):
    launcher, _, handles = _make_launcher()
    ctrl = BlueGreenController(
        tmp_path,
        tmp_path / "manager.sock",
        launcher=launcher,
        probe=_existing_probe,
        poll_interval=0.005,
    )
    ctrl.provision_generation(switch=True)
    ctrl.provision_generation(switch=True)
    assert ctrl.current_generation() == 2

    with pytest.raises(InvalidInputError):
        ctrl.drain_and_stop(2)
    with pytest.raises(InvalidInputError):
        ctrl.cleanup_generation(2)

    drained: list[int] = []
    result = ctrl.drain_and_stop(1, drain=drained.append, remove_socket=True)
    assert result["generation"] == 1
    assert result["drained"] is True
    assert result["stopped"] is True
    assert result["socket_removed"] is True
    assert drained == [1]
    assert handles[0].terminated == 1
    assert not (tmp_path / "manager.1.sock").exists()
    assert ctrl.current_generation() == 2

    cleanup = ctrl.cleanup_generation(3)
    assert cleanup["socket_removed"] is False
    assert cleanup["state_removed"] is False

    _touch(tmp_path / "manager.3.sock")
    ctrl._update_cell_state(3, state="stopped", socket_path=str(tmp_path / "manager.3.sock"))
    cleanup = ctrl.cleanup_generation(3)
    assert cleanup["socket_removed"] is True
    assert cleanup["state_removed"] is True
    assert not (tmp_path / "manager.3.sock").exists()
    assert ctrl.current_generation() == 2


def test_list_cells_and_status_reporting(tmp_path):
    _touch(tmp_path / "manager.1.sock")
    _touch(tmp_path / "manager.2.sock")
    current = tmp_path / "manager.sock"
    ctrl = BlueGreenController(tmp_path, current, probe=_existing_probe)

    status = ctrl.status()
    assert status["socket_dir_exists"] is True
    assert status["current_mode"] == "missing"
    assert status["current_generation"] is None
    assert [c["generation"] for c in status["cells"]] == [1, 2]

    ctrl.switch_current(1)
    ctrl.switch_current(2)
    cells = ctrl.list_cells(probe=lambda path: Path(path).name == "manager.2.sock")
    assert [c["generation"] for c in cells] == [1, 2]
    by_gen = {c["generation"]: c for c in cells}
    assert by_gen[1]["current"] is False
    assert by_gen[1]["alive"] is True
    assert by_gen[1]["state"] == "draining"
    assert by_gen[1]["healthy"] is False
    assert by_gen[2]["current"] is True
    assert by_gen[2]["state"] == "active"
    assert by_gen[2]["healthy"] is True
    assert by_gen[2]["is_socket"] is False  # 测试使用普通文件桩，不创建真实 socket

    status = ctrl.status(probe=_existing_probe)
    assert status["current_generation"] == 2
    assert status["current_mode"] == "symlink"
    assert status["current_target"] == str(tmp_path / "manager.2.sock")
    assert status["current_exists"] is True
    assert status["current_healthy"] is True
    assert status["last_generation"] == 2


def test_cleanup_never_touches_current_pointer(tmp_path):
    _touch(tmp_path / "manager.1.sock")
    _touch(tmp_path / "manager.2.sock")
    current = tmp_path / "manager.sock"
    ctrl = BlueGreenController(tmp_path, current, probe=_existing_probe)
    ctrl.switch_current(2)
    target = os.readlink(current)
    _touch(tmp_path / "manager.1.sock")
    ctrl.cleanup_generation(1)
    assert os.readlink(current) == target
    assert ctrl.current_generation() == 2
    assert not (tmp_path / "manager.1.sock").exists()


# ---------------------------------------------------------------------------
# 默认 probe（mock SipClient，无真实 socket）
# ---------------------------------------------------------------------------


def test_default_probe_uses_sip_client_connect_ping_disconnect(tmp_path, monkeypatch):
    events: list[str] = []
    response = {"status": "ok", "running": True, "exit_requested": False}

    class FakeSipClient:
        def __init__(self, socket_path: str):
            self.socket_path = socket_path
            self._connected = False
            events.append("init")

        async def connect(self):
            self._connected = True
            events.append("connect")

        async def ping(self):
            events.append("ping")
            return response

        async def disconnect(self):
            events.append("disconnect")

    monkeypatch.setattr(sip_client_mod, "SipClient", FakeSipClient)
    sock = tmp_path / "manager.1.sock"
    assert bg.default_probe(str(sock), timeout=0.5) is True
    assert events == ["init", "connect", "ping", "disconnect"]

    events.clear()
    response = {"status": "ok", "running": True, "exit_requested": True}
    assert bg.default_probe(str(sock), timeout=0.5) is False
    assert events == ["init", "connect", "ping", "disconnect"]

    events.clear()
    response = {"status": "ok", "running": False, "exit_requested": False}
    assert bg.default_probe(str(sock), timeout=0.5) is False

    monkeypatch.setattr(sip_client_mod, "SipClient", FakeSipClient)
    assert bg.default_probe(str(tmp_path / "missing.sock"), timeout=0.05) in (True, False)
    assert "disconnect" in events


def test_default_probe_missing_socket_returns_false_without_real_socket(tmp_path):
    # 未 mock 时默认 SipClient 连接不存在的路径应返回 False（不创建 socket）
    assert bg.default_probe(str(tmp_path / "does-not-exist.sock"), timeout=0.05) is False


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_cli_status_and_dry_run_and_exit_codes(tmp_path, capsys):
    cli = _load_cli_module()
    socket_dir = tmp_path / "run"
    socket_dir.mkdir()
    current = socket_dir / "manager.sock"
    _touch(socket_dir / "manager.1.sock")
    ctrl_seed = BlueGreenController(socket_dir, current, probe=_existing_probe)
    ctrl_seed.switch_current(1)

    code = cli.run_cli([
        "status", "--socket-dir", str(socket_dir), "--current-socket", str(current), "--json",
    ])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["action"] == "status"
    assert payload["current_generation"] == 1
    assert payload["cells"][0]["generation"] == 1

    # status 对不存在的目录：blocked=2，不创建目录
    missing_dir = tmp_path / "missing-run"
    code = cli.run_cli(["status", "--socket-dir", str(missing_dir), "--current-socket", str(missing_dir / "manager.sock")])
    assert code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert not missing_dir.exists()

    # provision dry-run：不启动 launcher、不写状态、不改 current
    calls: list[tuple[int, str]] = []

    def never_launch(generation: int, socket_path: str):
        calls.append((generation, socket_path))
        raise AssertionError("dry-run must not launch")

    def factory(args):
        return BlueGreenController(
            socket_dir,
            current,
            launcher=never_launch,
            probe=_existing_probe,
        )

    before_target = os.readlink(current)
    code = cli.run_cli(
        ["provision", "--socket-dir", str(socket_dir), "--current-socket", str(current), "--dry-run"],
        controller_factory=factory,
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["dry_run"] is True
    assert payload["applied"] is False
    assert payload["planned_generation"] == 2
    assert payload["planned_socket"] == str(socket_dir / "manager.2.sock")
    assert calls == []
    assert os.readlink(current) == before_target

    # 默认（未给 --apply/--execute）也是 dry-run
    code = cli.run_cli(
        ["switch", "--generation", "1", "--socket-dir", str(socket_dir), "--current-socket", str(current)],
        controller_factory=factory,
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["dry_run"] is True
    assert payload["action"] == "switch"
    assert payload["generation"] == 1

    # 参数非法：exit 3
    bad_cases = [
        ["switch", "--generation", "0", "--apply", "--socket-dir", str(socket_dir)],
        ["switch", "--generation", "abc", "--apply", "--socket-dir", str(socket_dir)],
        ["rollback", "--to", "-1", "--apply", "--socket-dir", str(socket_dir)],
        ["provision", "--socket-dir", str(tmp_path / ".." / "escape")],
        ["provision", "--apply", "--dry-run", "--socket-dir", str(socket_dir)],
        ["unknown-cmd"],
        [],
    ]
    for bad_args in bad_cases:
        code = cli.run_cli(bad_args)
        assert code == 3, bad_args
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is False

    # switch --apply 目标缺失：blocked 2
    code = cli.run_cli(
        ["switch", "--generation", "77", "--apply", "--socket-dir", str(socket_dir), "--current-socket", str(current)],
        controller_factory=factory,
    )
    assert code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False


def test_cli_apply_flow_with_fake_launcher_no_real_process(tmp_path, capsys, monkeypatch):
    cli = _load_cli_module()
    socket_dir = tmp_path / "run"
    socket_dir.mkdir()
    current = socket_dir / "manager.sock"
    launcher, calls, handles = _make_launcher()

    def forbidden_popen(*args, **kwargs):
        raise AssertionError("real Popen must not be called in tests")

    monkeypatch.setattr(bg.subprocess, "Popen", forbidden_popen)

    def factory(args):
        return BlueGreenController(
            socket_dir,
            current,
            launcher=launcher,
            probe=_existing_probe,
            poll_interval=0.005,
            ready_timeout=0.5,
        )

    # provision dry-run 不用 launcher；apply 用注入 launcher（touches fake socket file）
    code = cli.run_cli(
        ["provision", "--apply", "--socket-dir", str(socket_dir), "--current-socket", str(current)],
        controller_factory=factory,
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["applied"] is True
    assert payload["generation"] == 1
    assert payload["switched"] is False
    assert len(calls) == 1
    assert (socket_dir / "manager.1.sock").exists()
    assert not current.exists()

    code = cli.run_cli(
        ["switch", "--generation", "1", "--execute", "--socket-dir", str(socket_dir), "--current-socket", str(current)],
        controller_factory=factory,
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["applied"] is True
    assert payload["previous_generation"] is None
    assert os.readlink(current) == str(socket_dir / "manager.1.sock")

    code = cli.run_cli(
        ["provision", "--apply", "--switch", "--socket-dir", str(socket_dir), "--current-socket", str(current)],
        controller_factory=factory,
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["generation"] == 2
    assert payload["switched"] is True
    assert payload["previous_generation"] == 1
    assert os.readlink(current) == str(socket_dir / "manager.2.sock")

    code = cli.run_cli(
        ["rollback", "--to", "1", "--apply", "--socket-dir", str(socket_dir), "--current-socket", str(current)],
        controller_factory=factory,
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["action"] == "rollback"
    assert payload["to"] == 1
    assert payload["previous_generation"] == 2
    assert os.readlink(current) == str(socket_dir / "manager.1.sock")

    # cleanup 当前 generation：invalid 3
    code = cli.run_cli(
        ["cleanup", "--generation", "1", "--apply", "--socket-dir", str(socket_dir), "--current-socket", str(current)],
        controller_factory=factory,
    )
    assert code == 3
    capsys.readouterr()

    code = cli.run_cli(
        ["cleanup", "--generation", "2", "--apply", "--socket-dir", str(socket_dir), "--current-socket", str(current)],
        controller_factory=factory,
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["socket_removed"] is True
    assert not (socket_dir / "manager.2.sock").exists()
    assert os.readlink(current) == str(socket_dir / "manager.1.sock")

    # CLI blocked 场景：provision apply 但 probe 全部失败
    bad_launcher, _, bad_handles = _make_launcher()

    def bad_factory(args):
        return BlueGreenController(
            socket_dir,
            current,
            launcher=bad_launcher,
            probe=lambda path: False,
            poll_interval=0.005,
            ready_timeout=0.03,
        )

    code = cli.run_cli(
        ["provision", "--apply", "--socket-dir", str(socket_dir), "--current-socket", str(current)],
        controller_factory=bad_factory,
    )
    assert code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert bad_handles[0].terminated == 1
    assert os.readlink(current) == str(socket_dir / "manager.1.sock")


def test_cli_env_launcher_cmd_is_not_invoked_in_status_or_dry_run(tmp_path, capsys, monkeypatch):
    cli = _load_cli_module()
    socket_dir = tmp_path / "run"
    socket_dir.mkdir()
    monkeypatch.setenv("IPPBX_SIP_BG_LAUNCHER_CMD", "{python} -c 'raise SystemExit(99)'")
    code = cli.run_cli([
        "provision", "--dry-run", "--socket-dir", str(socket_dir), "--current-socket", str(socket_dir / "manager.sock"),
    ])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["planned_generation"] == 1
    assert not (socket_dir / bg.STATE_FILENAME).exists()
