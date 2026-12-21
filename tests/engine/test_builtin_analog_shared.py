"""executor 共享 rig 缓存 / 清理 / 端口分片 ContextVar 回归。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

import app.config as config_mod
from app.engine import builtin_actions
from app.engine.builtin_actions import (
    CURRENT_ANALOG_PORT,
    cleanup_shared_rigs,
)
from app.engine.executor import TestExecutor
from app.services.analog_loop.rig import RigResult

pytestmark = pytest.mark.unit


def _settings(**overrides):
    values = {
        "analog_shared_rig": True,
        "analog_port_sharding": True,
        "analog_shard_port_count": 8,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class FakeRig:
    def __init__(self, host="", credentials=None, stop_error: Exception | None = None):
        self.host = host
        self.credentials = credentials or {}
        self.runs: list[dict] = []
        self.stop_calls = 0
        self.stop_error = stop_error

    async def run_scenario(
        self, scenario, port, ports=None, talk_seconds=None, audio=None, **kwargs
    ):
        self.runs.append(
            {
                "scenario": scenario,
                "port": port,
                "ports": ports,
                "kwargs": kwargs,
            }
        )
        result = RigResult(scenario=scenario, port=port)
        result.add("fake_ok", True)
        result.evidence.update(
            {
                "fxs_line": 16,
                "fxo_line": 0,
                "transitions": {
                    "16": [[0.0, 0]],
                    "0": [[0.0, 0]],
                },
            }
        )
        result.ok = True
        return result

    async def stop(self):
        self.stop_calls += 1
        if self.stop_error is not None:
            raise self.stop_error


def _device(**overrides):
    values = {
        "id": 1,
        "name": "IPPBX-6U-198.51.100.6",
        "ssh_ip": None,
        "ip": None,
        "web_user": "admin",
        "ssh_user": "root",
        "ssh_port": 22,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class FakeDeviceRepo:
    def __init__(self, device=None):
        self.device = device or _device()

    async def get(self, device_id):
        return self.device

    async def list(self, **kwargs):
        return ([self.device], 1)

    def decrypt_credentials(self, device, **kwargs):
        return {
            "ssh_password": "x",
            "db_password": "x",
            "web_password": "x",
        }


def _context(device=None):
    return SimpleNamespace(
        repos=SimpleNamespace(device=FakeDeviceRepo(device)),
        device_config={"device_id": 1},
    )


def _install(monkeypatch, logs: list[str] | None = None):
    logs = logs if logs is not None else []

    async def push(self, context, text):
        logs.append(text)

    monkeypatch.setattr(TestExecutor, "_push_operation_log", push)
    executor = object.__new__(TestExecutor)
    return executor, logs


async def _run_case(executor, params, *, device=None):
    context = _context(device)
    test_case = SimpleNamespace(test_steps="", timeout_sec=60)
    await TestExecutor._builtin_analog_case(
        executor,
        "analog_case",
        params,
        test_case,
        context,
        context.device_config,
    )
    return context


@pytest.mark.asyncio
async def test_shared_rig_reused_across_cases_and_cleanup_stops_idempotently(monkeypatch):
    await cleanup_shared_rigs()
    built: list[dict] = []
    rigs: list[FakeRig] = []

    async def fake_build_rig(**kwargs):
        built.append(kwargs)
        rig = FakeRig(host=kwargs.get("host"), credentials=kwargs.get("credentials"))
        rigs.append(rig)
        return rig

    monkeypatch.setattr("app.capabilities.analog_rig.build_rig", fake_build_rig)
    executor, _logs = _install(monkeypatch)
    try:
        ctx1 = await _run_case(
            executor, {"scenario": "fxs_inbound_answer", "port": 0, "audio": False}
        )
        ctx2 = await _run_case(
            executor, {"scenario": "fxs_inbound_answer", "port": 1, "audio": False}
        )
        assert len(built) == 1
        assert built[0]["shared"] is True
        assert built[0]["credentials"]["ssh_user"] == "root"
        assert isinstance(ctx1.device_config["analog_line"], list)
        assert isinstance(ctx2.device_config["analog_line"], list)
        assert len(rigs) == 1 and len(rigs[0].runs) == 2
        assert rigs[0].stop_calls == 0

        await cleanup_shared_rigs()
        assert rigs[0].stop_calls == 1
        assert builtin_actions._SHARED_RIGS == {}
        # 幂等
        await cleanup_shared_rigs()
        assert rigs[0].stop_calls == 1
    finally:
        await cleanup_shared_rigs()


@pytest.mark.asyncio
async def test_shared_rig_concurrent_first_use_builds_once(monkeypatch):
    await cleanup_shared_rigs()
    built: list[dict] = []
    rigs: list[FakeRig] = []

    async def slow_build_rig(**kwargs):
        built.append(kwargs)
        # 放大并发首个用例同时进入建 rig 的窗口
        await asyncio.sleep(0.05)
        rig = FakeRig()
        rigs.append(rig)
        return rig

    monkeypatch.setattr("app.capabilities.analog_rig.build_rig", slow_build_rig)
    monkeypatch.setattr(config_mod, "get_settings", lambda: _settings())
    executor, _logs = _install(monkeypatch)
    try:
        await asyncio.gather(
            _run_case(executor, {"scenario": "fxs_inbound_answer", "port": 0, "audio": False}),
            _run_case(executor, {"scenario": "fxs_inbound_answer", "port": 1, "audio": False}),
        )
        assert len(built) == 1
        assert len(rigs) == 1 and len(rigs[0].runs) == 2
    finally:
        await cleanup_shared_rigs()


@pytest.mark.asyncio
async def test_shared_rig_cleanup_is_exception_safe(monkeypatch):
    await cleanup_shared_rigs()
    rigs: list[FakeRig] = []

    async def fake_build_rig(**kwargs):
        rig = FakeRig(
            host=kwargs.get("host"),
            credentials=kwargs.get("credentials"),
            stop_error=RuntimeError("stop boom") if not rigs else None,
        )
        rigs.append(rig)
        return rig

    monkeypatch.setattr("app.capabilities.analog_rig.build_rig", fake_build_rig)
    executor, _logs = _install(monkeypatch)
    try:
        await _run_case(
            executor,
            {"scenario": "fxs_inbound_answer", "port": 0, "audio": False},
            device=_device(ssh_user="root"),
        )
        await _run_case(
            executor,
            {"scenario": "fxs_inbound_answer", "port": 0, "audio": False},
            device=_device(ssh_user="admin"),
        )
        assert len(rigs) == 2
        await cleanup_shared_rigs()  # 不抛异常，继续清理第二条
        assert [rig.stop_calls for rig in rigs] == [1, 1]
        assert builtin_actions._SHARED_RIGS == {}
    finally:
        await cleanup_shared_rigs()


@pytest.mark.asyncio
async def test_shared_rig_switch_off_restores_per_case_build_and_stop(monkeypatch):
    await cleanup_shared_rigs()
    built: list[dict] = []
    rigs: list[FakeRig] = []

    async def fake_build_rig(**kwargs):
        built.append(kwargs)
        rig = FakeRig()
        rigs.append(rig)
        return rig

    monkeypatch.setattr("app.capabilities.analog_rig.build_rig", fake_build_rig)
    monkeypatch.setattr(
        config_mod, "get_settings", lambda: _settings(analog_shared_rig=False)
    )
    executor, _logs = _install(monkeypatch)
    try:
        await _run_case(executor, {"scenario": "fxs_inbound_answer", "port": 0, "audio": False})
        await _run_case(executor, {"scenario": "fxs_inbound_answer", "port": 0, "audio": False})
        assert len(built) == 2
        assert all("shared" not in kwargs for kwargs in built)
        assert [rig.stop_calls for rig in rigs] == [1, 1]
        assert builtin_actions._SHARED_RIGS == {}
    finally:
        await cleanup_shared_rigs()


@pytest.mark.asyncio
async def test_port_sharding_applies_context_port_to_single_port_case(monkeypatch):
    await cleanup_shared_rigs()
    rigs: list[FakeRig] = []

    async def fake_build_rig(**kwargs):
        rig = FakeRig()
        rigs.append(rig)
        return rig

    monkeypatch.setattr("app.capabilities.analog_rig.build_rig", fake_build_rig)
    monkeypatch.setattr(config_mod, "get_settings", lambda: _settings())
    executor, logs = _install(monkeypatch)
    try:
        token = CURRENT_ANALOG_PORT.set(5)
        try:
            ctx = await _run_case(
                executor,
                {"scenario": "fxs_inbound_answer", "port": 0, "audio": False},
            )
        finally:
            CURRENT_ANALOG_PORT.reset(token)
        run = rigs[0].runs[-1]
        assert run["port"] == 5
        assert ctx.device_config["analog_line"][0]["port"] == 5
        assert any("端口 5" in text for text in logs)

        # 未注入 ContextVar 时保持步骤参数端口
        token = CURRENT_ANALOG_PORT.set(None)
        try:
            await _run_case(
                executor,
                {"scenario": "fxs_inbound_answer", "port": 3, "audio": False},
            )
        finally:
            CURRENT_ANALOG_PORT.reset(token)
        assert rigs[0].runs[-1]["port"] == 3

        # 超出分片端口范围（8/9 为 254 局向）回退参数端口
        token = CURRENT_ANALOG_PORT.set(9)
        try:
            await _run_case(
                executor,
                {"scenario": "fxs_inbound_answer", "port": 2, "audio": False},
            )
        finally:
            CURRENT_ANALOG_PORT.reset(token)
        assert rigs[0].runs[-1]["port"] == 2
    finally:
        await cleanup_shared_rigs()


@pytest.mark.asyncio
async def test_port_sharding_excludes_multi_port_scenarios_and_explicit_ports(monkeypatch):
    await cleanup_shared_rigs()
    rigs: list[FakeRig] = []

    async def fake_build_rig(**kwargs):
        rig = FakeRig()
        rigs.append(rig)
        return rig

    monkeypatch.setattr("app.capabilities.analog_rig.build_rig", fake_build_rig)
    monkeypatch.setattr(config_mod, "get_settings", lambda: _settings())
    executor, _logs = _install(monkeypatch)
    cases = [
        (
            {"scenario": "concurrent_talk", "port": 0, "ports": [0, 1], "audio": False},
            0,
            [0, 1],
        ),
        ({"scenario": "precheck", "port": 0, "continuity": False}, 0, None),
        ({"scenario": "tandem", "port": 0, "matrix": "sip_pri"}, 0, None),
        ({"scenario": "call_forward", "port": 0, "mode": "unconditional"}, 0, None),
        (
            {"scenario": "fxs_inbound_answer", "port": 2, "ports": [2, 3], "audio": False},
            2,
            [2, 3],
        ),
    ]
    try:
        token = CURRENT_ANALOG_PORT.set(5)
        try:
            for params, _expected_port, _expected_ports in cases:
                await _run_case(executor, params)
        finally:
            CURRENT_ANALOG_PORT.reset(token)
        runs = rigs[0].runs
        assert len(runs) == len(cases)
        expected = [(case[1], case[2]) for case in cases]
        for run, (expected_port, expected_ports) in zip(runs, expected):
            assert run["port"] == expected_port
            assert run["ports"] == expected_ports
    finally:
        await cleanup_shared_rigs()


@pytest.mark.asyncio
async def test_port_sharding_disabled_or_shared_off_ignores_context_port(monkeypatch):
    await cleanup_shared_rigs()
    rigs: list[FakeRig] = []

    async def fake_build_rig(**kwargs):
        rig = FakeRig()
        rigs.append(rig)
        return rig

    monkeypatch.setattr("app.capabilities.analog_rig.build_rig", fake_build_rig)
    executor, _logs = _install(monkeypatch)
    try:
        # shared on + sharding off
        monkeypatch.setattr(
            config_mod,
            "get_settings",
            lambda: _settings(analog_port_sharding=False),
        )
        token = CURRENT_ANALOG_PORT.set(5)
        try:
            await _run_case(
                executor,
                {"scenario": "fxs_inbound_answer", "port": 1, "audio": False},
            )
        finally:
            CURRENT_ANALOG_PORT.reset(token)
        assert rigs[-1].runs[-1]["port"] == 1
        await cleanup_shared_rigs()

        # shared off + sharding on：每例建停、忽略注入端口
        monkeypatch.setattr(
            config_mod,
            "get_settings",
            lambda: _settings(analog_shared_rig=False, analog_port_sharding=True),
        )
        token = CURRENT_ANALOG_PORT.set(5)
        try:
            await _run_case(
                executor,
                {"scenario": "fxs_inbound_answer", "port": 4, "audio": False},
            )
        finally:
            CURRENT_ANALOG_PORT.reset(token)
        assert rigs[-1].runs[-1]["port"] == 4
        assert rigs[-1].stop_calls == 1
    finally:
        await cleanup_shared_rigs()
