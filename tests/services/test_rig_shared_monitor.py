"""共享 rig 窗口监控 / 逐口清理 / CDR 预过滤 / 音频并行 / precheck gather 回归。"""

from __future__ import annotations

import asyncio
import dataclasses
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from app.services.analog_loop import rig as rig_mod
from app.services.analog_loop.config import get_rig_config
from app.services.analog_loop.rig import AnalogRig, RigResult

pytestmark = pytest.mark.unit


class FakeEsl:
    def __init__(self, events=None, api_text: str = "+OK"):
        self.events = list(events or [])
        self.api_text = api_text
        self.calls: list[str] = []
        self.closed = False

    async def api(self, command: str, timeout: float = 8.0) -> str:
        self.calls.append(command)
        return self.api_text

    async def bgapi(self, command: str, timeout: float = 8.0) -> str:
        self.calls.append(command)
        return self.api_text

    async def drain(self, seconds: float = 0.2):
        return list(self.events)

    async def close(self):
        self.closed = True


class FakeSip:
    def __init__(self, status=None):
        self.hangups: list[str] = []
        self.status = status or {"registered": True}
        self.destroyed = False
        self.destroyed_batches: list[list[str]] = []

    async def hangup(self, ua: str):
        self.hangups.append(ua)
        return True

    async def get_status(self, ua: str):
        return dict(self.status)

    async def destroy_terminal_batch(self, uas):
        self.destroyed = True
        self.destroyed_batches.append(list(uas))
        return {}


class FakeDb:
    def __init__(self, records=None):
        self.records = list(records or [])
        self.cdr_calls: list[tuple] = []

    async def cdr_window(self, start, end, *, numbers, limit=100):
        self.cdr_calls.append((list(numbers), start, end))
        return list(self.records)

    async def _fetch(self, sql: str, params=()):
        return []


@asynccontextmanager
async def _rig(monkeypatch, *, shared: bool = True):
    monkeypatch.setattr(rig_mod, "POLL_INTERVAL", 0.02)
    rig = AnalogRig(
        get_rig_config(),
        {"ssh_password": "x", "web_user": "admin", "web_password": "pw"},
        shared=shared,
        create_uas=False,
    )
    rig._local_ip = "127.0.0.1"
    try:
        yield rig
    finally:
        await rig._stop_shared_monitor_task()


def _seq(transitions, line) -> list[int]:
    return [item[1] for item in transitions.get(str(line), [])]


async def _drive_states(state: dict[int, int], hold: float = 0.07):
    state.update({16: 2, 0: 2})
    await asyncio.sleep(hold)
    state.update({16: 3, 0: 3})
    await asyncio.sleep(hold)
    state.update({16: 0, 0: 0})
    await asyncio.sleep(hold)


@pytest.mark.asyncio
async def test_shared_window_matches_legacy_monitor_and_history_is_append_only(
    monkeypatch,
):
    # 共享窗口切片后的状态子序列与旧 start_monitor/stop_monitor 一致
    state = {16: 0, 0: 0, 17: 0, 1: 0}

    async with _rig(monkeypatch, shared=True) as rig:
        async def shared_states():
            return dict(state)

        rig.states = shared_states
        window = await rig.start_monitor_window(0)
        await _drive_states(state)
        transitions_new = await rig.stop_monitor_window(window)
        history_len = len(rig._transition_history["16"])
        snapshot = [[item[0], item[1]] for item in transitions_new["16"]]

        # 第二个窗口不重置历史，也不改写第一个窗口已返回的快照
        state.update({16: 2, 0: 2})
        await asyncio.sleep(0.06)
        window2 = await rig.start_monitor_window(0)
        state.update({16: 0, 0: 0})
        await asyncio.sleep(0.06)
        await rig.stop_monitor_window(window2)
        assert len(rig._transition_history["16"]) > history_len
        assert transitions_new["16"] == snapshot

    state_old = {16: 0, 0: 0, 17: 0, 1: 0}
    async with _rig(monkeypatch, shared=False) as old_rig:
        async def old_states():
            return dict(state_old)

        old_rig.states = old_states
        await old_rig.start_monitor()
        await _drive_states(state_old)
        transitions_old = await old_rig.stop_monitor()

    assert _seq(transitions_new, 16) == _seq(transitions_old, 16) == [0, 2, 3, 0]
    assert _seq(transitions_new, 0) == _seq(transitions_old, 0) == [0, 2, 3, 0]
    for item in transitions_new["16"]:
        assert isinstance(item[0], float) and isinstance(item[1], int)
    assert transitions_new["16"][0] == [0.0, 0]


@pytest.mark.asyncio
async def test_overlapping_windows_on_different_ports_do_not_contaminate(monkeypatch):
    async with _rig(monkeypatch) as rig:
        state = {16: 0, 0: 0, 17: 0, 1: 0}

        async def fake_states():
            return dict(state)

        rig.states = fake_states
        w0, w1 = await asyncio.gather(
            rig.start_monitor_window(0), rig.start_monitor_window(1)
        )
        task = rig._shared_monitor_task
        assert task is not None and not task.done()
        # 并发启动只创建一个常驻监控任务
        w2 = await rig.start_monitor_window(0)
        assert rig._shared_monitor_task is task

        state.update({16: 2, 0: 2})
        await asyncio.sleep(0.06)
        state.update({16: 3, 0: 3})
        await asyncio.sleep(0.06)
        # 端口 1 稍后进入通话，窗口 0 不应采到
        state.update({17: 2, 1: 2})
        await asyncio.sleep(0.06)
        state.update({17: 3, 1: 3})
        await asyncio.sleep(0.06)

        t0 = await rig.stop_monitor_window(w0)
        t1 = await rig.stop_monitor_window(w1)
        await rig.stop_monitor_window(w2)

        assert set(t0) == {"16", "0"}
        assert set(t1) == {"17", "1"}
        assert _seq(t0, 16) == [0, 2, 3]
        assert _seq(t0, 0) == [0, 2, 3]
        assert _seq(t1, 17) == [0, 2, 3]
        assert _seq(t1, 1) == [0, 2, 3]
        # 全局历史保留所有线路的转场
        assert len(rig._transition_history["16"]) >= 3
        assert len(rig._transition_history["17"]) >= 3


@pytest.mark.asyncio
async def test_cleanup_port_only_touches_its_port(monkeypatch):
    async with _rig(monkeypatch) as rig:
        state = {16: 0, 0: 0, 17: 2, 1: 0}
        checks = {"port1_calls": 0}

        async def fake_states():
            # 端口 1 首次仍非空闲，第二次变空闲
            if checks["port1_calls"] == 0:
                checks["port1_calls"] += 1
                return dict(state)
            return {**state, 17: 0, 1: 0}

        rig.states = fake_states
        rig._sip = FakeSip()
        rig._esl = FakeEsl()

        p0 = rig.cfg.port(0)
        p1 = rig.cfg.port(1)
        result0 = await rig.cleanup_port(0)
        assert result0["ok"] is True
        # 端口 1 仍非空闲也不影响端口 0 立即返回
        assert rig._sip.hangups == [p0.answer_number]
        assert rig._esl.calls == []  # 无全局 hupall
        assert "hupall" not in " ".join(rig._esl.calls)

        result1 = await rig.cleanup_port(1)
        assert result1["ok"] is True
        assert rig._sip.hangups == [p0.answer_number, p1.answer_number]
        assert rig._esl.calls == []


@pytest.mark.asyncio
async def test_cleanup_sets_clean_flag_and_stop_skips_second_cleanup(monkeypatch):
    async with _rig(monkeypatch, shared=False) as rig:
        state = {line: 0 for line in rig._lines()}

        async def fake_states():
            return dict(state)

        rig.states = fake_states
        rig._sip = FakeSip()
        rig._esl = FakeEsl()
        rig._ua_ids = ["ua-1"]
        result = await rig.cleanup()
        assert result["ok"] is True
        assert rig._clean is True

        called: list[int] = []

        async def fake_cleanup():
            called.append(1)
            return {"ok": True}

        rig.cleanup = fake_cleanup
        await rig.stop()
        assert called == []
        assert rig._sip.destroyed is True
        assert rig._esl.closed is True

        # 非干净态 stop 仍会执行一次 cleanup
        rig2 = AnalogRig(get_rig_config(), {"ssh_password": "x"}, create_uas=False)
        rig2._clean = False
        called2: list[int] = []

        async def fake_cleanup2():
            called2.append(1)
            rig2._clean = True
            return {"ok": True}

        rig2.cleanup = fake_cleanup2
        await rig2.stop()
        assert called2 == [1]


@pytest.mark.asyncio
async def test_sip_inbound_uac_shared_uses_window_api_and_double_stop(monkeypatch):
    import app.services.analog_loop.sip_uac as sip_mod

    class FakeUac:
        def __init__(self, local_ip):
            self.closed = False
            self.cancelled = False

        async def open(self):
            return None

        async def close(self):
            self.closed = True

        async def invite(self, *args, **kwargs):
            from app.services.analog_loop.sip_uac import SipCallResult

            res = SipCallResult()
            res.responses = [100, 183]
            res.raw_responses = [
                "SIP/2.0 100 Trying\r\n\r\n",
                "SIP/2.0 183 Session Progress\r\nX-FS-Local-Play: 503\r\n\r\n",
            ]
            return res

        async def cancel(self):
            self.cancelled = True
            return True

    async with _rig(monkeypatch) as rig:
        state = {line: 0 for line in rig._lines()}

        async def fake_states():
            return dict(state)

        rig.states = fake_states
        rig._sip = FakeSip()
        rig._esl = FakeEsl()
        rig._db = FakeDb()

        async def fake_cdr(*args, **kwargs):
            return []

        rig._cdr = fake_cdr

        async def forbidden(*args, **kwargs):
            raise AssertionError("shared path must use monitor window API")

        rig.start_monitor = forbidden
        rig.stop_monitor = forbidden
        rig.cleanup = forbidden

        calls: list[str] = []
        orig_start = rig.start_monitor_window
        orig_stop = rig.stop_monitor_window

        async def wrapped_start(*args, **kwargs):
            calls.append("start_window")
            return await orig_start(*args, **kwargs)

        async def wrapped_stop(*args, **kwargs):
            calls.append("stop_window")
            return await orig_stop(*args, **kwargs)

        rig.start_monitor_window = wrapped_start
        rig.stop_monitor_window = wrapped_stop

        orig_uac = sip_mod.SipUac
        sip_mod.SipUac = FakeUac
        try:
            cfg = rig.cfg
            trunk = dataclasses.replace(cfg.trunk("sip_in"), peer_control="uac")
            result = RigResult(scenario="trunk_inbound", port=0)
            out = await rig._trunk_inbound_sip(
                cfg.port(0),
                trunk,
                "486016",
                result,
                talk_seconds=0,
                caller="6801200",
                started=datetime.now(),
            )
        finally:
            sip_mod.SipUac = orig_uac

        assert out.blocked is True
        assert "X-FS-Local-Play=[503]" in out.blocked_reason
        assert "transitions" in out.evidence
        assert calls.count("start_window") == 1
        # _sip_inbound_via_uac cleanup 后 stop 一次，外层 finally 再 stop（双重 stop）
        assert calls.count("stop_window") == 2
        assert rig.cfg.port(0).answer_number in rig._sip.hangups
        assert rig._esl.calls == []


@pytest.mark.asyncio
async def test_call_forward_shared_uses_window_and_skips_forward_stop(monkeypatch):
    async with _rig(monkeypatch) as rig:
        state = {line: 0 for line in rig._lines()}

        async def fake_states():
            return dict(state)

        rig.states = fake_states
        rig._sip = FakeSip()
        rig._esl = FakeEsl()
        rig._db = FakeDb()
        rig._oam_reload = lambda *args, **kwargs: b""

        class FakeForwardApi:
            def __init__(self):
                self.closed = 0
                self.stopped = 0

            async def close(self, subject, mode):
                self.closed += 1
                return {"status": "revoked"}

            async def stop(self):
                self.stopped += 1

        fwd = FakeForwardApi()
        rig._forward_api = fwd

        async def fake_cdr(*args, **kwargs):
            return []

        rig._cdr = fake_cdr

        async def forbidden(*args, **kwargs):
            raise AssertionError("shared path must use monitor window API / port cleanup")

        rig.start_monitor = forbidden
        rig.stop_monitor = forbidden
        rig.cleanup = forbidden

        calls: list[str] = []
        orig_start = rig.start_monitor_window
        orig_stop = rig.stop_monitor_window
        orig_cleanup_ports = rig.cleanup_ports

        async def wrapped_start(*args, **kwargs):
            calls.append("start_window")
            return await orig_start(*args, **kwargs)

        async def wrapped_stop(*args, **kwargs):
            calls.append("stop_window")
            return await orig_stop(*args, **kwargs)

        async def wrapped_cleanup_ports(*args, **kwargs):
            calls.append("cleanup_ports")
            return await orig_cleanup_ports(*args, **kwargs)

        rig.start_monitor_window = wrapped_start
        rig.stop_monitor_window = wrapped_stop
        rig.cleanup_ports = wrapped_cleanup_ports

        # 提前在 busy+ip 主体路径返回 blocked，仍覆盖 try/finally 全流程
        original_sleep = asyncio.sleep

        async def fast_sleep(seconds, *args, **kwargs):
            if seconds == 2:
                return None
            return await original_sleep(0, *args, **kwargs)

        monkeypatch.setattr(rig_mod.asyncio, "sleep", fast_sleep)
        result = await rig.scenario_call_forward(
            rig.cfg.port(0), subject_kind="ip", mode="busy"
        )
        assert result.blocked is True
        assert "transitions" in result.evidence
        assert calls == ["start_window", "stop_window", "cleanup_ports"]
        assert fwd.closed == 1
        assert fwd.stopped == 0
        # T-000 FWD 段级计时证据（即使提前 blocked 也记录 cleanup/total）
        assert "phase_timings" in result.evidence
        assert "cleanup" in result.evidence["phase_timings"]
        assert "total" in result.evidence["phase_timings"]


@pytest.mark.asyncio
async def test_call_forward_phase_total_includes_cdr(monkeypatch):
    """FWD 成功路径：total 覆盖 cleanup 后的 CDR 轮询，避免分段之和大于 total。"""
    async with _rig(monkeypatch) as rig:
        state = {line: 0 for line in rig._lines()}

        async def fake_states():
            return dict(state)

        rig.states = fake_states
        rig._sip = FakeSip()

        async def fake_answer(ua):
            return True

        async def fake_make_call(from_ua, to_uri):
            return "call-1"

        rig._sip.answer = fake_answer
        rig._sip.make_call = fake_make_call
        rig._esl = FakeEsl()
        rig._db = FakeDb()

        async def fake_fetch(sql, params=()):
            # 默认 FWD 车道 0 的 IP 目标号（lanes.FORWARD_LANES[0].target_ip）
            return [{"enable": 1, "value": "489901"}]

        rig._db._fetch = fake_fetch
        rig._oam_reload = lambda *args, **kwargs: b""

        class FakeForwardApi:
            async def close(self, subject, mode):
                return {"status": "revoked"}

            async def open(self, subject, mode, target):
                return {"status": "applied"}

            async def stop(self):
                raise AssertionError("shared path must not stop forward api")

        rig._forward_api = FakeForwardApi()

        async def noop_async(*args, **kwargs):
            return True

        rig._ensure_sip_ua = noop_async
        rig._wait_ua_incoming = AsyncMock(return_value={"call_id": "in-1"})
        rig._wait_ua_state = AsyncMock(return_value=(True, 0.1))
        rig._expect = AsyncMock(return_value=True)
        rig.start_monitor_window = AsyncMock(return_value=None)
        rig.stop_monitor_window = AsyncMock(return_value={})
        rig.cleanup_ports = AsyncMock(return_value={"ok": True})

        async def slow_cdr(*args, **kwargs):
            await asyncio.sleep(0.08)
            return []

        rig._cdr = slow_cdr
        original_sleep = asyncio.sleep

        async def fast_sleep(seconds, *args, **kwargs):
            if seconds == 2:
                return None
            return await original_sleep(seconds, *args, **kwargs)

        monkeypatch.setattr(rig_mod.asyncio, "sleep", fast_sleep)
        result = await rig.scenario_call_forward(
            rig.cfg.port(0), subject_kind="fxs", mode="unconditional",
            target_kind="ip", talk_seconds=0,
        )
        assert result.ok, result.error or result.checks
        timings = result.evidence["phase_timings"]
        assert timings["cdr"] >= 0.07
        other_phases = sum(
            value for key, value in timings.items() if key != "total"
        )
        # 修复前 total 在 cdr 之前定格，会小于全部 phase 之和约 cdr 时长。
        assert timings["total"] >= other_phases - 0.02


@pytest.mark.asyncio
async def test_shared_run_scenario_cleans_dynamic_peer_uas_only(monkeypatch):
    """共享 rig 场景间必须销毁动态 UA（6801601 等），否则与 PEERGWCallee 外部注册冲突。"""
    async with _rig(monkeypatch) as rig:
        rig._started = True
        rig._ua_ids = ["489980", "489981"]
        rig._sip = FakeSip()

        async def fake_handler(port, **kwargs):
            rig._ua_ids.append("6801601")
            rig._ua_ids.append("6801200")
            result = RigResult(scenario="ip_to_fxs", port=port.index)
            result.ok = True
            return result

        rig.scenario_ip_to_fxs = fake_handler
        result = await rig.run_scenario("ip_to_fxs", 0)

        assert result.ok
        assert rig._ua_ids == ["489980", "489981"]
        assert rig._sip.destroyed_batches == [["6801601", "6801200"]]


@pytest.mark.asyncio
async def test_shared_run_scenario_preserves_base_uas_on_handler_error(monkeypatch):
    async with _rig(monkeypatch) as rig:
        rig._started = True
        rig._ua_ids = ["489980"]
        rig._sip = FakeSip()

        async def broken_handler(port, **kwargs):
            rig._ua_ids.append("6801601")
            raise RuntimeError("scenario failed")

        rig.scenario_ip_to_fxs = broken_handler
        with pytest.raises(RuntimeError):
            await rig.run_scenario("ip_to_fxs", 0)
        assert rig._ua_ids == ["489980"]
        assert rig._sip.destroyed_batches == [["6801601"]]


@pytest.mark.asyncio
async def test_cdr_prefilters_shared_caller_by_port_scope(monkeypatch):
    async with _rig(monkeypatch) as rig:
        cfg = rig.cfg
        p0, p1 = cfg.port(0), cfg.port(1)
        records = [
            {"id": 1, "Caller": cfg.caller_number, "Callee": p0.fxs_number},
            {"id": 2, "Caller": cfg.caller_number, "Callee": p1.fxs_number},
            {"id": 3, "Caller": p0.answer_number, "Callee": cfg.caller_number},
            {"id": 4, "Caller": p1.answer_number, "Callee": cfg.caller_number},
        ]
        db = FakeDb(records)
        rig._db = db
        started = datetime.now() - timedelta(seconds=15)
        got = await rig._cdr(
            started,
            [p0.fxs_number, p0.answer_number, cfg.caller_number],
            timeout=1.0,
            need=2,
            scope_numbers=[p0.fxs_number, p0.answer_number],
        )
        assert [row["id"] for row in got] == [1, 3]
        # 过滤在计数前生效：不会被其它端口的 4 条原始记录提前满足
        assert len(db.cdr_calls) == 1

        # 共享模式下未显式传 scope 时自动从查询号码推导端口专属号码
        rig._db = FakeDb(records)
        got_auto = await rig._cdr(
            started,
            [p0.fxs_number, p0.answer_number, cfg.caller_number],
            timeout=1.0,
            need=2,
        )
        assert [row["id"] for row in got_auto] == [1, 3]

        # IP 入局按被叫区分共享 caller 489999 的呼入/呼出腿
        mixed = [
            {"id": 10, "Caller": cfg.ip_caller, "Callee": p0.fxs_number},
            {"id": 11, "Caller": "6801200", "Callee": cfg.ip_caller},
        ]
        filtered = rig._filter_cdr_records(mixed, callee=cfg.ip_caller)
        assert [row["id"] for row in filtered] == [11]


@pytest.mark.asyncio
async def test_inbound_answer_evidence_excludes_other_port_cdr(monkeypatch):
    async with _rig(monkeypatch) as rig:
        cfg = rig.cfg
        p0, p1 = cfg.port(0), cfg.port(1)
        state = {line: 0 for line in rig._lines()}

        async def fake_states():
            return dict(state)

        rig.states = fake_states
        rig._esl = FakeEsl()
        rig._sip = FakeSip()
        rig._db = FakeDb(
            [
                {"id": 1, "Caller": cfg.caller_number, "Callee": p0.fxs_number, "CallType": 0},
                {"id": 2, "Caller": cfg.caller_number, "Callee": p1.fxs_number, "CallType": 0},
                {"id": 3, "Caller": cfg.caller_number, "Callee": p0.answer_number, "CallType": 1},
                {"id": 4, "Caller": cfg.caller_number, "Callee": p1.answer_number, "CallType": 1},
            ]
        )

        async def ring_fxs(port, **kwargs):
            return {"cmd": "originate"}

        async def expect(result, name, line, wanted, timeout, **kwargs):
            return True

        async def wait_inbound(port, timeout=8.0):
            return {"call_id": "call-1"}

        async def find_event(*args, **kwargs):
            return {"Caller-Caller-ID-Number": cfg.caller_number}

        async def answer(port):
            return True

        async def hangup_caller(*args, **kwargs):
            return True

        async def channel_uuid(*args, **kwargs):
            return "uuid-1"

        rig.ring_fxs = ring_fxs
        rig._expect = expect
        rig.wait_inbound = wait_inbound
        rig._find_channel_event = find_event
        rig.answer = answer
        rig.hangup_caller = hangup_caller
        rig._channel_uuid = channel_uuid

        result = await rig.scenario_inbound_answer(p0, talk_seconds=0, audio=False)
        assert [row["id"] for row in result.evidence["cdr"]] == ["1", "3"]
        assert result.ok is True


@pytest.mark.asyncio
async def test_duplex_tone_runs_both_directions_concurrently(monkeypatch):
    async with _rig(monkeypatch) as rig:
        started: list[str] = []
        both_started = asyncio.Event()
        active = 0
        max_active = 0

        async def fake_measure(*, play_uuid, record_uuid, seconds, tag):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            started.append(tag)
            if len(started) == 2:
                both_started.set()
            try:
                # 串行实现时第一条会在此等待超时
                await asyncio.wait_for(both_started.wait(), timeout=0.5)
                await asyncio.sleep(0.01)
            finally:
                active -= 1
            return {"ok": True, "tag": tag}

        rig.measure_tone = fake_measure
        result = RigResult(scenario="fxs_inbound_answer", port=0)
        await asyncio.wait_for(rig._duplex_tone(result, "A", "B", "in-0"), timeout=1.0)
        assert max_active == 2
        assert sorted(started) == ["in-0-down", "in-0-up"]
        assert result.evidence["audio_uplink"]["tag"] == "in-0-up"
        assert result.evidence["audio_downlink"]["tag"] == "in-0-down"
        assert [c.name for c in result.checks] == ["audio_fxs_to_fxo", "audio_fxo_to_fxs"]


@pytest.mark.asyncio
async def test_inbound_answer_audio_overlaps_talk_sleep(monkeypatch):
    async with _rig(monkeypatch) as rig:
        cfg = rig.cfg
        p0 = cfg.port(0)
        state = {line: 0 for line in rig._lines()}

        async def fake_states():
            return dict(state)

        rig.states = fake_states
        rig._esl = FakeEsl()
        rig._sip = FakeSip()
        rig._db = FakeDb(
            [
                {"id": 1, "Caller": cfg.caller_number, "Callee": p0.fxs_number, "CallType": 0},
                {"id": 3, "Caller": cfg.caller_number, "Callee": p0.answer_number, "CallType": 1},
            ]
        )

        async def ring_fxs(port, **kwargs):
            return {}

        async def expect(result, name, line, wanted, timeout, **kwargs):
            return True

        async def wait_inbound(port, timeout=8.0):
            return {"call_id": "c"}

        async def find_event(*args, **kwargs):
            return {"Caller-Caller-ID-Number": cfg.caller_number}

        async def answer(port):
            return True

        async def hangup_caller(*args, **kwargs):
            return True

        async def channel_uuid(*args, **kwargs):
            return "uuid"

        rig.ring_fxs = ring_fxs
        rig._expect = expect
        rig.wait_inbound = wait_inbound
        rig._find_channel_event = find_event
        rig.answer = answer
        rig.hangup_caller = hangup_caller
        rig._channel_uuid = channel_uuid

        audio_started = asyncio.Event()
        real_sleep = asyncio.sleep

        async def fake_sleep(seconds, *args, **kwargs):
            if seconds == 0.25:
                # 若实现为 sleep 后再采集音频，这里会等不到 audio_started
                await asyncio.wait_for(audio_started.wait(), timeout=0.5)
                return None
            return await real_sleep(0, *args, **kwargs)

        async def fake_duplex(result, a_uuid, b_uuid, prefix):
            audio_started.set()
            result.evidence["audio_uplink"] = {"ok": True}
            result.evidence["audio_downlink"] = {"ok": True}

        rig._duplex_tone = fake_duplex
        monkeypatch.setattr(rig_mod.asyncio, "sleep", fake_sleep)
        result = await rig.scenario_inbound_answer(p0, talk_seconds=0.25, audio=True)
        assert audio_started.is_set()
        assert result.evidence["audio_uplink"]["ok"] is True


@pytest.mark.asyncio
async def test_cdr_polling_grid_detects_earlier_without_extending_window(monkeypatch):
    async with _rig(monkeypatch) as rig:
        records = [{"id": 1, "Caller": "489992", "Callee": "486016"}]
        db = FakeDb([])
        rig._db = db
        started = datetime.now() - timedelta(seconds=15)

        calls = {"n": 0}

        async def delayed_window(start, end, *, numbers, limit=100):
            calls["n"] += 1
            db.cdr_calls.append((list(numbers), start, end))
            return list(records) if calls["n"] >= 4 else []

        db.cdr_window = delayed_window
        t0 = rig_mod.time.monotonic()
        got = await rig._cdr(
            started, ["489992", "486016"], timeout=0.8, need=1, scope_numbers=["486016"]
        )
        elapsed = rig_mod.time.monotonic() - t0
        assert [row["id"] for row in got] == [1]
        assert calls["n"] >= 4
        # 前 5s 细网格 0.25s：第 4 次轮询约 0.75s 即命中（旧 1s 网格在 0.8s 窗口内不会命中）
        assert elapsed < 1.0

        # 无记录时总等待窗不超过 timeout（不会被 1s 固定间隔拖长）
        db2 = FakeDb([])
        rig._db = db2
        t0 = rig_mod.time.monotonic()
        got2 = await rig._cdr(
            started, ["489992"], timeout=0.35, need=1, scope_numbers=["489992"]
        )
        elapsed2 = rig_mod.time.monotonic() - t0
        assert got2 == []
        assert 0.25 <= elapsed2 < 0.7
        assert len(db2.cdr_calls) >= 2


@pytest.mark.asyncio
async def test_cdr_grid_delay_schedule_keeps_15s_window_offline(monkeypatch):
    from types import SimpleNamespace

    async with _rig(monkeypatch) as rig:
        db = FakeDb([])
        rig._db = db
        delays: list[float] = []

        async def fake_sleep(delay):
            delays.append(delay)

        monkeypatch.setattr(rig_mod, "asyncio", SimpleNamespace(sleep=fake_sleep))
        got = await rig._cdr(
            datetime.now() - timedelta(seconds=15),
            ["489992", "486016"],
            timeout=15.0,
            need=1,
            scope_numbers=["486016"],
        )
        assert got == []
        assert delays == [0.25] * 20 + [1.0] * 10
        assert sum(delays) == pytest.approx(15.0)
        assert len(db.cdr_calls) == len(delays)


@pytest.mark.asyncio
async def test_precheck_readonly_checks_gather_per_port(monkeypatch):
    async with _rig(monkeypatch) as rig:
        cfg = rig.cfg
        ports = [cfg.port(0), cfg.port(1), cfg.port(2)]
        state = {line: 0 for line in rig._lines()}

        async def fake_states():
            return dict(state)

        rig.states = fake_states
        rig._esl = FakeEsl(api_text="0 total.")

        active = 0
        max_active = 0
        two_entered = asyncio.Event()

        class BarrierSip:
            async def get_status(self, ua):
                nonlocal active, max_active
                active += 1
                max_active = max(max_active, active)
                if active >= 2:
                    two_entered.set()
                try:
                    await asyncio.wait_for(two_entered.wait(), timeout=0.5)
                finally:
                    active -= 1
                return {"registered": True}

        rig._sip = BarrierSip()
        result = await rig.precheck(ports)
        assert result.ok is True
        assert result.error == ""
        assert max_active >= 2
        names = [check.name for check in result.checks]
        expected = ["no_active_channels"]
        for port in ports:
            expected.extend(
                [
                    f"port_{port.index}_idle",
                    f"port_{port.index}_answer_registered",
                    f"port_{port.index}_map",
                ]
            )
        assert names == expected


@pytest.mark.asyncio
async def test_precheck_continuity_gathers_ports_with_port_level_cleanup(monkeypatch):
    import app.services.analog_loop.line_test as line_test_mod

    async with _rig(monkeypatch) as rig:
        cfg = rig.cfg
        ports = [cfg.port(0), cfg.port(1)]
        state = {line: 0 for line in rig._lines()}

        async def fake_states():
            return dict(state)

        rig.states = fake_states
        rig._esl = FakeEsl(api_text="0 total.")
        rig._sip = FakeSip(status={"registered": True, "call_id": "c"})

        async def forbidden(*args, **kwargs):
            raise AssertionError("precheck must use cleanup_port not global cleanup")

        rig.cleanup = forbidden

        ring_active = 0
        max_ring = 0
        both_ringing = asyncio.Event()

        async def ring_fxs(port, **kwargs):
            nonlocal ring_active, max_ring
            ring_active += 1
            max_ring = max(max_ring, ring_active)
            if ring_active >= 2:
                both_ringing.set()
            try:
                await asyncio.wait_for(both_ringing.wait(), timeout=0.5)
            finally:
                ring_active -= 1
            return {}

        async def wait_state(line, wanted, timeout):
            return True, 0.0, 0

        async def wait_inbound(port, timeout=8.0):
            return {"call_id": "c"}

        async def answer(port):
            return True

        async def hangup_caller(*args, **kwargs):
            return True

        cleanup_calls: list[int] = []

        async def cleanup_port(port_index):
            cleanup_calls.append(int(port_index))
            return {"ok": True}

        rig.ring_fxs = ring_fxs
        rig.wait_state = wait_state
        rig.wait_inbound = wait_inbound
        rig.answer = answer
        rig.hangup_caller = hangup_caller
        rig.cleanup_port = cleanup_port

        class FakeLineTestClient:
            def __init__(self, host, user, password):
                self.host = host

            async def _ensure_login(self):
                return None

            async def run(self, board, line):
                return {"verdict": "busy", "raw": "线路繁忙"}

        monkeypatch.setattr(line_test_mod, "LineTestClient", FakeLineTestClient)

        async def fast_sleep(seconds, *args, **kwargs):
            return None

        monkeypatch.setattr(rig_mod.asyncio, "sleep", fast_sleep)
        result = await rig.precheck(ports, continuity=True)
        assert result.ok is True, result.message if hasattr(result, "message") else result.error
        assert result.error == ""
        assert max_ring == 2
        names = [check.name for check in result.checks]
        assert names[-2:] == ["port_0_line_busy", "port_1_line_busy"]
        assert sorted(cleanup_calls) == [0, 1]


@pytest.mark.asyncio
async def test_esl_event_buffer_filters_per_port_under_concurrency(monkeypatch):
    async with _rig(monkeypatch) as rig:
        cfg = rig.cfg
        p0, p1 = cfg.port(0), cfg.port(1)
        events = [
            {
                "Event-Name": "CHANNEL_CREATE",
                "Channel-Name": f"internal_csu/{p0.fxs_number}",
                "Caller-Destination-Number": p0.fxs_number,
                "Call-Direction": "inbound",
                "Unique-ID": "u0",
            },
            {
                "Event-Name": "CHANNEL_CREATE",
                "Channel-Name": f"internal_csu/{p1.fxs_number}",
                "Caller-Destination-Number": p1.fxs_number,
                "Call-Direction": "inbound",
                "Unique-ID": "u1",
            },
            {
                "Event-Name": "CHANNEL_CREATE",
                "Channel-Name": f"external_csu/{p0.answer_number}",
                "Caller-Destination-Number": p0.answer_number,
                "Call-Direction": "inbound",
                "Unique-ID": "e0",
            },
            {
                "Event-Name": "CHANNEL_CREATE",
                "Channel-Name": f"external_csu/{p1.answer_number}",
                "Caller-Destination-Number": p1.answer_number,
                "Call-Direction": "inbound",
                "Unique-ID": "e1",
            },
            {"Event-Name": "DTMF", "DTMF-Digit": "1", "Unique-ID": "u0"},
            {"Event-Name": "DTMF", "DTMF-Digit": "2", "Unique-ID": "u1"},
        ]
        rig._esl = FakeEsl(events=events)

        u0, u1 = await asyncio.gather(
            rig._channel_uuid(f"internal_csu/{p0.fxs_number}", p0.fxs_number),
            rig._channel_uuid(f"internal_csu/{p1.fxs_number}", p1.fxs_number),
        )
        assert (u0, u1) == ("u0", "u1")
        assert (
            await rig._channel_uuid("external_csu/", p0.answer_number)
        ) == "e0"
        assert (
            await rig._channel_uuid("external_csu/", p1.answer_number)
        ) == "e1"
        event0 = await rig._find_channel_event(
            direction="inbound", dest=p0.answer_number, timeout=0.1
        )
        assert event0 and event0["Unique-ID"] == "e0"
        assert [e["DTMF-Digit"] for e in rig._dtmf_events(0, {"u0"})] == ["1"]
        assert [e["DTMF-Digit"] for e in rig._dtmf_events(0, {"u1"})] == ["2"]


@pytest.mark.asyncio
async def test_window_event_start_excludes_stale_same_port_events(monkeypatch):
    async with _rig(monkeypatch) as rig:
        cfg = rig.cfg
        p0 = cfg.port(0)
        stale = {
            "Event-Name": "CHANNEL_CREATE",
            "Channel-Name": f"internal_csu/{p0.fxs_number}",
            "Caller-Destination-Number": p0.fxs_number,
            "Unique-ID": "stale",
        }
        fresh = {
            "Event-Name": "CHANNEL_CREATE",
            "Channel-Name": f"internal_csu/{p0.fxs_number}",
            "Caller-Destination-Number": p0.fxs_number,
            "Unique-ID": "fresh",
        }
        rig._esl = FakeEsl(events=[stale, fresh])
        window = rig_mod.MonitorWindow(
            port_index=0,
            lines=[p0.fxs_line, p0.fxo_line],
            start_t=0.0,
            event_start=1,
        )
        token = rig._enter_event_scope(window)
        try:
            event = await rig._find_channel_event(
                name_contains=f"internal_csu/{p0.fxs_number}",
                dest=p0.fxs_number,
                timeout=0.1,
            )
            assert event and event["Unique-ID"] == "fresh"
            uuid = await rig._channel_uuid(
                f"internal_csu/{p0.fxs_number}", p0.fxs_number
            )
            assert uuid == "fresh"
        finally:
            rig._leave_event_scope(token)


@pytest.mark.asyncio
async def test_shared_ring_fxs_ignores_stale_event_until_new_channel(monkeypatch):
    async with _rig(monkeypatch) as rig:
        cfg = rig.cfg
        p0 = cfg.port(0)
        stale = {
            "Event-Name": "CHANNEL_CREATE",
            "Channel-Name": f"internal_csu/{p0.fxs_number}",
            "Caller-Destination-Number": p0.fxs_number,
            "Unique-ID": "old",
        }

        class DelayedEsl(FakeEsl):
            async def bgapi(self, command: str, timeout: float = 8.0) -> str:
                self.calls.append(command)
                return "+OK"

            async def drain(self, seconds: float = 0.2):
                if not any(ev.get("Unique-ID") == "new" for ev in self.events):
                    self.events.append(
                        {
                            "Event-Name": "CHANNEL_CREATE",
                            "Channel-Name": f"internal_csu/{p0.fxs_number}",
                            "Caller-Destination-Number": p0.fxs_number,
                            "Unique-ID": "new",
                        }
                    )
                return list(self.events)

        rig._esl = DelayedEsl(events=[stale])
        # 共享模式：等待新事件（drain 时产生），不能立刻命中上一场景残留事件
        await asyncio.wait_for(rig.ring_fxs(p0), timeout=1.0)
        uuid = await rig._channel_uuid(f"internal_csu/{p0.fxs_number}", p0.fxs_number)
        assert uuid == "new"


@pytest.mark.asyncio
async def test_analog_db_pool_expanded_and_concurrent_connect_safe(monkeypatch):
    import app.services.analog_loop.db as db_mod

    captured: dict = {}
    created = {"n": 0}

    class FakePool:
        def close(self):
            return None

        async def wait_closed(self):
            return None

    async def fake_create_pool(**kwargs):
        created["n"] += 1
        captured.update(kwargs)
        return FakePool()

    monkeypatch.setattr(db_mod.aiomysql, "create_pool", fake_create_pool)
    db = db_mod.AnalogDb("127.0.0.1")
    await asyncio.gather(db.connect(), db.connect())
    assert created["n"] == 1
    assert captured["maxsize"] == 8
    await db.close()
