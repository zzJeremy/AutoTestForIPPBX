"""fxs_outbound_dial 共享 rig 下低位占用端口释放回归测试。"""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services.analog_loop import rig as rig_mod

pytestmark = pytest.mark.unit


class _FakeResult:
    def __init__(self, scenario: str, port: int):
        self.scenario = scenario
        self.port = port
        self.evidence: dict = {}
        self.checks: list = []
        self.ok = True
        self.hard_ok = True
        self.blocked = False
        self.error = None

    def add(self, name, ok, detail="", soft=False):
        self.checks.append((name, ok, detail))
        return ok


def _make_rig(*, shared: bool, occupancy: list[dict]):
    rig = object.__new__(rig_mod.AnalogRig)
    rig._shared = shared
    rig.cfg = SimpleNamespace(caller_number="489992")

    @asynccontextmanager
    async def fake_run(_name, _port, **_kwargs):
        yield _FakeResult(_name, _port)

    rig._run_scenario = fake_run
    rig.occupy_below = AsyncMock(return_value=occupancy)
    rig.seize = AsyncMock(return_value={"call_id": "c1"})
    rig._expect = AsyncMock(return_value=True)
    rig.wait_inbound = AsyncMock(return_value={"call_id": "c1"})
    rig._find_channel_event = AsyncMock(return_value={})
    rig._add_caller_id_check = MagicMock()
    rig.answer = AsyncMock()
    rig.hangup_caller = AsyncMock(return_value=True)
    rig._channel_uuid = AsyncMock(return_value="uuid")
    rig._duplex_tone = AsyncMock()
    rig.cleanup_port = AsyncMock(return_value={"ok": True})
    rig._cdr = AsyncMock(return_value=[])
    rig._pub = MagicMock(side_effect=lambda records: records)
    rig._add_cdr = MagicMock()
    return rig


def _port(index: int):
    return SimpleNamespace(
        index=index,
        fxs_line=16 + index,
        fxo_line=index,
        fxs_number=str(486016 + index),
        answer_number=str(489980 + index),
    )


async def test_shared_outbound_dial_releases_occupied_lower_ports():
    occupancy = [
        {"port": 0, "occupied": True},
        {"port": 1, "occupied": True},
        {"port": 2, "occupied": False},  # 未成功占用不清理
        {"port": 3, "occupied": True},  # 目标端口由 _run_scenario 清理，此处跳过
    ]
    rig = _make_rig(shared=True, occupancy=occupancy)
    result = await rig.scenario_outbound_dial(_port(3), talk_seconds=0, audio=False)

    assert result.ok is True
    assert [c.args[0] for c in rig.cleanup_port.await_args_list] == [0, 1]
    assert rig.occupy_below.await_count == 1


async def test_non_shared_outbound_dial_keeps_global_cleanup_behavior():
    rig = _make_rig(shared=False, occupancy=[{"port": 0, "occupied": True}])
    await rig.scenario_outbound_dial(_port(2), talk_seconds=0, audio=False)
    rig.cleanup_port.assert_not_awaited()
