"""VerificationRunner 并发采集与逐 UA 信令回读回归（不连设备）。"""

import asyncio
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.engine.verification import VerificationRunner

pytestmark = pytest.mark.unit


class _Registry:
    def __init__(self, **plugins):
        self._plugins = plugins

    def get(self, name):
        return self._plugins.get(name)


def _case(verify_method="CDR话单", **overrides):
    values = {
        "id": 1,
        "case_id": "TC-PAR-1",
        "verify_method": verify_method,
        "verify_points": "",
        "caller_number": "633001",
        "callee_number": "633002",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _step(action="call", status="passed", data=None, params=None):
    return {
        "action": action,
        "status": status,
        "data": data if data is not None else {},
        "params": params or {},
    }


def _context():
    return SimpleNamespace(
        device_config={},
        repos=None,
        execution=SimpleNamespace(start_time=datetime.now(timezone.utc)),
        _start_time=0,
    )


def _patched_service():
    service = SimpleNamespace(verify=AsyncMock(return_value=[
        SimpleNamespace(passed=True, status="passed", verifier="V", message="ok", details={})
    ]))
    return patch("app.services.verify_service.VerifyService", return_value=service), service


async def test_verify_collects_four_evidence_sources_concurrently_after_phone_status():
    runner = VerificationRunner(_Registry())
    case = _case()
    steps = [_step("call")]
    ctx = _context()
    all_started = asyncio.Event()
    started = []
    events = []

    async def fake_phone(*args, **kwargs):
        events.append("phone")
        args[2]["phone_status_list"] = [
            {"ua_id": "633001", "call_state": "disconnected"}
        ]

    def make_fake(name, field, *, ctx_index, status_key=None):
        async def fake(*args, **kwargs):
            events.append(f"start:{name}")
            started.append(name)
            if status_key:
                captured[status_key] = args[ctx_index].get("call_completion_proven")
            if len(started) == 4:
                all_started.set()
            await asyncio.wait_for(all_started.wait(), timeout=1.0)
            args[ctx_index][field] = [name]
            events.append(f"end:{name}")
        return fake

    runner._collect_phone_status = AsyncMock(side_effect=fake_phone)
    runner._collect_cdr = make_fake("cdr", "cdr_list", ctx_index=1, status_key="cdr")
    runner._collect_alarms = make_fake("alarms", "alarms", ctx_index=1)
    runner._collect_step_signaling = make_fake(
        "signaling", "signaling_traces", ctx_index=2,
    )
    runner._collect_device_db = make_fake("device_db", "device_db", ctx_index=2)
    captured = {}

    patcher, service = _patched_service()
    with patcher, patch(
        "app.config.get_settings",
        return_value=SimpleNamespace(
            verify_policy="strict", device_timezone="UTC", pbx_log_enabled=False,
        ),
    ):
        result = await runner.verify(case, ctx, steps)

    assert result["passed"] is True
    assert service.verify.await_count == 1
    assert events[0] == "phone"
    # 四路都开始后才允许任何一路结束（串行实现会在此超时）。
    start_indexes = [i for i, e in enumerate(events) if e.startswith("start:")]
    end_indexes = [i for i, e in enumerate(events) if e.startswith("end:")]
    assert len(start_indexes) == 4
    assert max(start_indexes) < min(end_indexes)
    # phone status 刷新后的 call_completion_proven 对 CDR 采集可见。
    assert captured["cdr"] is True

    verify_context = service.verify.await_args.args[1]
    assert verify_context["cdr_list"] == ["cdr"]
    assert verify_context["alarms"] == ["alarms"]
    assert verify_context["signaling_traces"] == ["signaling"]
    assert verify_context["device_db"] == ["device_db"]
    assert verify_context["phone_status_list"][0]["call_state"] == "disconnected"


async def test_verify_reraises_first_exception_in_deterministic_order():
    runner = VerificationRunner(_Registry())
    case = _case()
    steps = [_step("call")]
    ctx = _context()

    runner._collect_phone_status = AsyncMock()
    runner._collect_cdr = AsyncMock(side_effect=RuntimeError("cdr boom"))
    runner._collect_alarms = AsyncMock(side_effect=RuntimeError("alarm boom"))
    runner._collect_step_signaling = AsyncMock(
        side_effect=RuntimeError("signaling boom")
    )
    runner._collect_device_db = AsyncMock()
    patcher, _service = _patched_service()
    with patcher, patch(
        "app.config.get_settings",
        return_value=SimpleNamespace(
            verify_policy="strict", device_timezone="UTC", pbx_log_enabled=False,
        ),
    ):
        result = await runner.verify(case, ctx, steps)

    assert result == {"passed": False, "message": "验证异常: cdr boom"}


async def test_verify_reraises_earliest_remaining_exception_when_cdr_ok():
    runner = VerificationRunner(_Registry())
    case = _case()
    steps = [_step("call")]
    ctx = _context()

    async def ok_cdr(_case, verify_context, **kwargs):
        verify_context["cdr_list"] = [{"ok": True}]

    runner._collect_phone_status = AsyncMock()
    runner._collect_cdr = ok_cdr
    runner._collect_alarms = AsyncMock(side_effect=RuntimeError("alarm boom"))
    runner._collect_step_signaling = AsyncMock(
        side_effect=RuntimeError("signaling boom")
    )
    runner._collect_device_db = AsyncMock()
    patcher, _service = _patched_service()
    with patcher, patch(
        "app.config.get_settings",
        return_value=SimpleNamespace(
            verify_policy="strict", device_timezone="UTC", pbx_log_enabled=False,
        ),
    ):
        result = await runner.verify(case, ctx, steps)

    assert result == {"passed": False, "message": "验证异常: alarm boom"}


async def test_collect_parallel_evidence_preserves_serial_merge_order_and_cleanup():
    runner = VerificationRunner(_Registry())
    ctx = _context()
    verify_context = {
        "step_results": [],
        "expected_end_reason": "",
        "cdr_collection_error": "stale",
    }

    async def fake_cdr(_case, vc, **kwargs):
        vc.pop("cdr_collection_error", None)
        vc["cdr_list"] = [{"caller": "633001"}]

    async def fake_alarms(_case, vc, **kwargs):
        vc["alarms"] = [{"type": "LOS"}]

    async def fake_signaling(_case, _ctx, vc, _steps, **kwargs):
        vc["signaling_traces"] = [{"method": "INVITE"}]

    async def fake_device_db(_case, _ctx, vc, _config, **kwargs):
        vc["device_db"] = {"host": "db"}

    runner._collect_cdr = fake_cdr
    runner._collect_alarms = fake_alarms
    runner._collect_step_signaling = fake_signaling
    runner._collect_device_db = fake_device_db

    await runner._collect_parallel_evidence(
        _case(), ctx, verify_context, [],
        device_config={}, verify_method="CDR话单",
    )

    assert verify_context["cdr_list"] == [{"caller": "633001"}]
    assert verify_context["alarms"] == [{"type": "LOS"}]
    assert verify_context["signaling_traces"] == [{"method": "INVITE"}]
    assert verify_context["device_db"] == {"host": "db"}
    assert "cdr_collection_error" not in verify_context


async def test_collect_signal_events_from_uas_concurrent_preserves_order():
    case = _case(caller_number="633001", callee_number="633002")
    steps = [_step("call", params={"caller": "633003"})]
    ua_ids = list(VerificationRunner._ua_ids_for_case(case, steps))
    assert len(ua_ids) == 3
    all_started = asyncio.Event()
    started = []

    async def fake_wait(_plugin, ua_id):
        started.append(ua_id)
        if len(started) == len(ua_ids):
            all_started.set()
        await asyncio.wait_for(all_started.wait(), timeout=1.0)

    async def execute(action, **kwargs):
        assert action == "get_signal_events"
        ua_id = kwargs["ua_id"]
        return {
            "signal_events": [
                {"ua_id": ua_id, "state": "disconnected", "sip_code": 200}
            ]
        }

    plugin = SimpleNamespace(execute=AsyncMock(side_effect=execute), _client=object())
    runner = VerificationRunner(_Registry(SipTerminal=plugin))
    runner.wait_ua_call_ended = fake_wait
    errors = []
    started_at = time.monotonic()

    collected = await runner.collect_signal_events_from_uas(
        case, SimpleNamespace(), steps, errors=errors,
    )

    assert time.monotonic() - started_at < 0.5
    assert errors == []
    assert [event["ua_id"] for event in collected] == ua_ids
    assert plugin.execute.await_count == len(ua_ids)


async def test_collect_signal_events_from_uas_keeps_errors_in_ua_order():
    case = _case(caller_number="633001", callee_number="633002")
    ua_ids = list(VerificationRunner._ua_ids_for_case(case, []))
    bad_ua = ua_ids[0]
    good_ua = ua_ids[1]

    async def fake_wait(_plugin, ua_id):
        return None

    async def execute(action, **kwargs):
        ua_id = kwargs["ua_id"]
        if ua_id == bad_ua:
            raise RuntimeError("rpc failed")
        return {
            "signal_events": [
                {"ua_id": ua_id, "state": "disconnected", "sip_code": 486}
            ]
        }

    plugin = SimpleNamespace(execute=AsyncMock(side_effect=execute), _client=object())
    runner = VerificationRunner(_Registry(SipTerminal=plugin))
    runner.wait_ua_call_ended = fake_wait
    errors = []

    collected = await runner.collect_signal_events_from_uas(
        case, SimpleNamespace(), [], errors=errors,
    )

    assert errors == [f"{bad_ua}: rpc failed"]
    assert [event["ua_id"] for event in collected] == [good_ua]
