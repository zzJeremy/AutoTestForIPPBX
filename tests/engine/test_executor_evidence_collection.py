"""执行期证据采集回归：话机快照、自动抓包、RTP 挂机前采样。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.engine.executor import TestExecutor, _StepRunState
from app.engine.verification import VerificationRunner
from app.models.test_result import ResultStatus

pytestmark = pytest.mark.unit


class _Registry:
    def __init__(self, **plugins):
        self._plugins = plugins

    def get(self, name):
        return self._plugins.get(name)


def _case(**overrides):
    values = {
        "id": 1,
        "case_id": "TC-EVIDENCE-1",
        "case_name": "evidence",
        "caller_number": "633001",
        "callee_number": "633002",
        "verify_method": "话机状态",
        "need_capture": None,
        "parameters": None,
        "timeout_sec": 30,
        "retry_count": 1,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _context(device_config=None):
    config = device_config if device_config is not None else {}
    ctx = SimpleNamespace(device_config=config)
    ctx.add_result = AsyncMock(side_effect=lambda **kwargs: SimpleNamespace(**kwargs))
    return ctx


def _state(config=None):
    return _StepRunState(
        ua_session=MagicMock(),
        device_config=config if config is not None else {},
    )


async def test_call_action_automatically_samples_sip_manager_phone_status():
    plugin = MagicMock()

    async def execute(action, **kwargs):
        if action == "call":
            return {"ua_id": "633001", "from_ua": "633001", "status": "calling"}
        if action == "status":
            return {"ua_id": "633001", "registered": True, "call_id": "call-1"}
        if action == "get_signal_events":
            return {"signal_events": [{"state": "calling"}, {"state": "confirmed"}]}
        raise AssertionError(action)

    plugin.execute = AsyncMock(side_effect=execute)
    executor = TestExecutor(_Registry(SipTerminal=plugin))
    executor._broadcast_progress = AsyncMock()
    executor._push_operation_log = AsyncMock()
    executor.step_resolver.inject_missing_params = MagicMock(
        side_effect=lambda _plugin, _action, params, _context, _launch: params
    )
    case = _case()
    ctx = _context()
    state = _state(ctx.device_config)

    await executor._run_plugin_step(
        "呼叫", "SipTerminal", "call", {"from_ua": "633001", "to_uri": "sip:633002@pbx"},
        case, ctx, state,
    )

    snapshot = ctx.device_config["phone_status_list"][0]
    assert snapshot["registered"] is True
    assert snapshot["call_state"] == "confirmed"
    assert snapshot["call_state_history"] == ["calling", "confirmed"]
    assert ctx.device_config["ua_signal_events"]["633001"][-1]["state"] == "confirmed"


async def test_off_hook_action_automatically_samples_phone_status():
    plugin = MagicMock()
    plugin.execute = AsyncMock(side_effect=[
        {"ua_id": "633001", "registered": True, "call_id": None},
        {"signal_events": []},
    ])
    executor = TestExecutor(_Registry(SipTerminal=plugin))
    executor._push_operation_log = AsyncMock()
    case = _case()
    ctx = _context()
    state = _state(ctx.device_config)

    await executor._run_builtin_step("摘机", "off_hook", {}, case, ctx, state)

    assert plugin.execute.await_args_list[0].args == ("status",)
    assert plugin.execute.await_args_list[0].kwargs == {"ua_id": "633001"}
    assert ctx.device_config["phone_status_list"][0]["registered"] is True


async def test_rtp_is_sampled_before_hangup_releases_media():
    plugin = MagicMock()
    plugin.execute = AsyncMock(return_value={"ua_id": "633001", "status": "hung_up"})
    plugin.get_rtp_stats = AsyncMock(return_value={
        "packets_sent": 120,
        "packets_received": 118,
        "packets_lost": 0,
    })
    executor = TestExecutor(_Registry(SipTerminal=plugin))
    executor._broadcast_progress = AsyncMock()
    executor._push_operation_log = AsyncMock()
    executor.step_resolver.inject_missing_params = MagicMock(
        side_effect=lambda _plugin, _action, params, _context, _launch: params
    )
    case = _case(verify_method="RTP媒体")
    ctx = _context()
    state = _StateWithRegisteredUa(ctx.device_config)

    await executor._run_step(
        0,
        {"description": "挂机", "plugin": "SipTerminal", "action": "hangup", "params": {}},
        case,
        ctx,
        state,
    )

    plugin.get_rtp_stats.assert_awaited_once_with("633001")
    assert ctx.device_config["rtp_stats"]["packets_sent"] == 120


class _StateWithRegisteredUa(_StepRunState):
    def __init__(self, config):
        super().__init__(ua_session=MagicMock(), device_config=config)
        self.ua_session.ensure_before_action = AsyncMock(return_value=[])
        self.last_active_ua = "633001"


async def test_declared_sip_verification_auto_starts_and_parses_capture_before_verify():
    trace = MagicMock()

    async def execute(action, **kwargs):
        if action == "start_capture":
            return {"status": "started", "pcap_file": "/tmp/capture.pcap"}
        if action == "stop_capture":
            return {"status": "stopped"}
        if action == "parse_pcap":
            return [{"method": "INVITE"}, {"method": "BYE"}]
        raise AssertionError(action)

    trace.execute = AsyncMock(side_effect=execute)
    executor = TestExecutor(_Registry(SignalingTrace=trace))
    executor._broadcast_progress = AsyncMock()
    executor._resolve_steps = MagicMock(return_value=([
        {"description": "等待", "plugin": "builtin", "action": "wait", "params": {"duration": 0}},
    ], {"dropped": [], "policy": "lenient"}))
    seen = {}

    async def finish(*args, **kwargs):
        seen.update(ctx.device_config.get("capture_data", {}).get("TC-EVIDENCE-1", {}))
        return SimpleNamespace(status=ResultStatus.PASSED)

    executor._finish_with_verification = AsyncMock(side_effect=finish)
    case = _case(verify_method="SIP信令")
    ctx = _context()

    result = await executor._execute_single(case, ctx, 0)

    assert result.status == ResultStatus.PASSED
    assert seen["traces"] == [{"method": "INVITE"}, {"method": "BYE"}]
    assert [call.args[0] for call in trace.execute.await_args_list] == [
        "start_capture", "stop_capture", "parse_pcap",
    ]


async def test_missing_rtp_sampling_capability_is_explicit_not_zero_packet_failure():
    plugin = SimpleNamespace(execute=AsyncMock())
    executor = TestExecutor(_Registry(SipTerminal=plugin))
    case = _case(verify_method="RTP媒体")
    ctx = _context()
    state = _StateWithRegisteredUa(ctx.device_config)

    await executor._collect_rtp_stats(case, ctx, state)

    assert "不支持 RTP" in ctx.device_config["rtp_collection_error"]
    assert "rtp_stats" not in ctx.device_config


async def test_case_level_rtp_snapshot_does_not_leak_to_shared_context():
    plugin = SimpleNamespace(get_rtp_stats=AsyncMock(return_value={
        "packets_sent": 10, "packets_received": 10, "packets_lost": 0,
    }))
    executor = TestExecutor(_Registry(SipTerminal=plugin))
    case = _case(verify_method="RTP媒体")
    ctx = _context()
    case_config = {"ua_id": "633001"}
    state = _StateWithRegisteredUa(case_config)

    await executor._collect_rtp_stats(case, ctx, state, ua_id="633001")

    assert case_config["rtp_stats"]["packets_sent"] == 10
    assert "rtp_stats" not in ctx.device_config


async def test_default_chain_also_samples_rtp_during_wait_and_before_hangup():
    plugin = MagicMock()
    plugin.execute = AsyncMock(return_value={"ua_id": "633001", "status": "hung_up"})
    plugin.get_rtp_stats = AsyncMock(return_value={
        "packets_sent": 50, "packets_received": 49, "packets_lost": 0,
    })
    executor = TestExecutor(_Registry(SipTerminal=plugin))
    case = _case(verify_method="RTP媒体")
    ctx = _context()
    ua_session = MagicMock()
    ua_session.registered_uas = {"633001"}
    state = _StepRunState(
        ua_session=ua_session,
        device_config=ctx.device_config,
        last_active_ua="633001",
    )
    chain = [
        ("wait", "wait", lambda _case: {"duration": 0}),
        ("hangup", "hangup", lambda _case: {"ua_id": "633001"}),
    ]

    await executor._run_default_chain(chain, plugin, case, ctx, ua_session, state=state)

    assert plugin.get_rtp_stats.await_count == 2
    assert ctx.device_config["rtp_stats"]["packets_sent"] == 50


async def test_default_chain_declared_rtp_without_sample_is_skipped_not_passed():
    executor = TestExecutor(_Registry())
    case = _case(verify_method="RTP媒体")
    ctx = _context()
    state = _StepRunState(
        ua_session=MagicMock(),
        device_config=ctx.device_config,
        step_results=[{"action": "call", "status": "passed", "params": {}}],
    )

    results = await executor._verify_default_extra_methods(
        case, ctx, ctx.device_config, state, policy="strict",
    )

    assert len(results) == 1
    assert results[0].status == "skipped"
    assert results[0].details["reason"] == "evidence_unavailable"


async def test_default_chain_capture_failure_is_skipped_not_failed(monkeypatch):
    registry = MagicMock()
    registry.get_for_domain.return_value = MagicMock()
    executor = TestExecutor(registry)
    executor._broadcast_progress = AsyncMock()
    executor._run_default_chain = AsyncMock(return_value={"signal_events": []})
    executor._collect_default_cdr = AsyncMock(return_value=[{
        "caller": "633001",
        "callee": "633002",
        "duration": 5,
        "end_reason": "NORMAL_CLEARING",
    }])
    monkeypatch.setattr(
        "app.engine.executor.build_default_chain",
        lambda **_kwargs: [("hangup", "hangup", lambda _case: {})],
    )
    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: SimpleNamespace(
            verify_policy="strict", sip_registrar="", device_timezone="UTC",
        ),
    )
    case = _case(
        verify_method="SIP信令", module=None, domain="basic_call", verify_points="呼叫成功",
    )
    ctx = _context({"capture_errors": {case.case_id: "tcpdump unavailable"}})

    result = await executor._execute_default(case, ctx)

    assert result.status == ResultStatus.SKIPPED
    assert result.step_name == "default_verify_skipped"
    assert "tcpdump unavailable" in result.error_message


async def test_verification_runner_falls_back_to_sip_manager_phone_snapshot():
    plugin = MagicMock()
    plugin.execute = AsyncMock(side_effect=[
        {"ua_id": "633001", "registered": True, "call_id": "call-1"},
        {"signal_events": [{"state": "early"}, {"state": "confirmed"}]},
        {"ua_id": "633002", "registered": True, "call_id": "call-1"},
        {"signal_events": [{"state": "incoming"}, {"state": "confirmed"}]},
    ])
    runner = VerificationRunner(_Registry(SipTerminal=plugin))
    case = _case()
    ctx = _context()
    verify_context = {"step_results": [{"action": "call", "status": "passed", "params": {}}]}

    await runner._collect_phone_status(case, ctx, verify_context, verify_context["step_results"])

    assert {item["ua_id"] for item in verify_context["phone_status_list"]} == {
        "633001", "633002",
    }
    assert all(item["call_state"] == "confirmed" for item in verify_context["phone_status_list"])


async def test_capture_state_and_errors_are_isolated_by_case_id():
    trace = MagicMock()

    async def execute(action, **kwargs):
        if action == "start_capture":
            return {"status": "started", "pcap_file": f"/tmp/{kwargs['case_id']}.pcap"}
        if action == "stop_capture":
            return {"status": "stopped"}
        if action == "parse_pcap":
            return [{"method": "INVITE"}]
        raise AssertionError(action)

    trace.execute = AsyncMock(side_effect=execute)
    executor = TestExecutor(_Registry(SignalingTrace=trace))
    ctx = _context()
    case_one = _case(case_id="TC-EVIDENCE-1")
    case_two = _case(case_id="TC-EVIDENCE-2")

    assert await executor._start_capture(case_one, ctx)
    assert await executor._start_capture(case_two, ctx)
    await executor._stop_capture(case_one, ctx)

    states = ctx.device_config["capture_states"]
    assert states[case_one.case_id]["active"] is False
    assert states[case_two.case_id]["active"] is True

    executor._record_capture_error(case_one, ctx, "case one capture failed")
    context_two = {}
    VerificationRunner._collect_capture_traces(case_two, ctx, context_two)
    assert "signaling_collection_error" not in context_two


async def test_later_zero_rtp_sample_does_not_overwrite_positive_snapshot():
    plugin = SimpleNamespace(get_rtp_stats=AsyncMock(side_effect=[
        {"packets_sent": 120, "packets_received": 118, "packets_lost": 0},
        {"packets_sent": 0, "packets_received": 0, "packets_lost": 0},
    ]))
    executor = TestExecutor(_Registry(SipTerminal=plugin))
    ctx = _context()
    state = _StepRunState(
        ua_session=MagicMock(), device_config=ctx.device_config,
        call_uas={"633001"},
    )

    await executor._collect_rtp_stats(_case(verify_method="RTP媒体"), ctx, state)
    await executor._collect_rtp_stats(_case(verify_method="RTP媒体"), ctx, state)

    assert plugin.get_rtp_stats.await_count == 2
    assert ctx.device_config["rtp_stats"]["packets_sent"] == 120
    assert ctx.device_config["rtp_stats"]["packets_received"] == 118


async def test_rtp_sampling_prefers_real_call_participant_over_last_action_ua():
    plugin = SimpleNamespace(get_rtp_stats=AsyncMock(return_value={
        "packets_sent": 5, "packets_received": 5, "packets_lost": 0,
    }))
    executor = TestExecutor(_Registry(SipTerminal=plugin))
    ctx = _context()
    state = _StepRunState(
        ua_session=MagicMock(), device_config=ctx.device_config,
        call_uas={"633002"}, last_active_ua="633001",
    )

    await executor._collect_rtp_stats(_case(verify_method="RTP媒体"), ctx, state)

    plugin.get_rtp_stats.assert_awaited_once_with("633002")


async def test_phone_status_empty_shell_can_be_completed_by_signal_events():
    plugin = SimpleNamespace(execute=AsyncMock(side_effect=[
        {"ua_id": "633001", "call_id": None},
        {"events": [{"state": "calling"}, {"state": "confirmed"}]},
    ]))
    executor = TestExecutor(_Registry(SipTerminal=plugin))
    ctx = _context()
    state = _state(ctx.device_config)

    await executor._collect_phone_status(
        _case(), "call", {"from_ua": "633001"},
        {"ua_id": "633001"}, ctx, state,
    )

    snapshot = ctx.device_config["phone_status_list"][0]
    assert snapshot["call_state_history"] == ["calling", "confirmed"]
    assert snapshot["call_state"] == "confirmed"
    assert "phone_status_collection_error" not in ctx.device_config


async def test_phone_status_empty_shell_without_events_is_collection_failure():
    plugin = SimpleNamespace(execute=AsyncMock(side_effect=[
        {"ua_id": "633001", "call_id": None},
        {"events": []},
    ]))
    executor = TestExecutor(_Registry(SipTerminal=plugin))
    ctx = _context()
    state = _state(ctx.device_config)

    await executor._collect_phone_status(
        _case(), "call", {"from_ua": "633001"},
        {"ua_id": "633001"}, ctx, state,
    )

    assert "phone_status_list" not in ctx.device_config
    assert "空状态响应" in ctx.device_config["phone_status_collection_error"]


async def test_collect_all_signal_events_dedupes_dtmf_for_aliased_config():
    plugin = MagicMock()

    async def execute(action, **kwargs):
        ua_id = kwargs.get("ua_id")
        if ua_id == "487910":
            return {
                "signal_events": [{"state": "calling"}],
                "dtmf_digits": ["1", "2", "3", "4"],
            }
        return {"signal_events": [], "dtmf_digits": []}

    plugin.execute = AsyncMock(side_effect=execute)
    executor = TestExecutor(_Registry(SipTerminal=plugin))
    case = _case(
        caller_number="487911",
        callee_number="487910",
        steps={"format": "case-spec-v2", "slots": {
            "caller": {"number": "487911"}, "callee": {"number": "487910"},
        }},
    )
    ctx = _context()
    state = _state(ctx.device_config)
    await executor._collect_all_signal_events(case, state, ctx)
    # state/context 共享同一 dict 时不得重复拼接
    assert ctx.device_config["dtmf_digits"] == ["1", "2", "3", "4"]



def test_reset_evidence_state_clears_analog_line_between_attempts():
    from app.engine.runtime_evidence import RuntimeEvidenceMixin

    config = {"analog_line": [{"scenario": "fxs_outbound_dial", "ok": False}], "keep": 1}
    ctx = SimpleNamespace(device_config=config)
    RuntimeEvidenceMixin._reset_evidence_state(_case(), ctx, config)
    assert "analog_line" not in config
    assert config == {"keep": 1}
