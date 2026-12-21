"""执行器拆分后的单元测试（M8）

拆分前后已用 4000 组随机场景对比（步骤组合、UA 解析回退、自动注册、插件成功/失败/
"UA not found"、内置动作、默认链、CDR/SIP 验证、抓包、重试）：除下面这处修复外，
返回值、结果记录、进度广播、操作日志、插件调用与日志全部一致（见测试说明 M8 节）。

修复：用例没有 module、只有旧 domain 字段（字符串）且没有步骤时，原实现调用
test_case.domain.value 抛 AttributeError，整个用例记为 test_error。
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.core.errors import DependencyUnavailableError
from app.engine.executor import (
    _ACTIVE_UA_ACTIONS,
    _UA_REQUIRED_ACTIONS,
    TestContext,
    TestExecutor,
    _StepRunState,
)
from app.models.test_case import Module
from app.models.test_result import ResultStatus

pytestmark = pytest.mark.unit


def _case(**kw):
    base = dict(
        id=1, case_id="TC-1", case_name="c", module=Module.BASIC_CALL, domain=None,
        caller_number="633001", callee_number="634998", parameters=None,
        verify_points="", timeout_sec=30, retry_count=1,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _state(**kw):
    return _StepRunState(ua_session=MagicMock(), **kw)


def _ctx(device_config=None):
    ctx = SimpleNamespace(device_config=device_config if device_config is not None else {})
    ctx.add_result = AsyncMock(side_effect=lambda **kw: SimpleNamespace(**kw))
    return ctx


def _executor():
    registry = MagicMock()
    registry.get.return_value = None
    return TestExecutor(registry)


# ---------------------------------------------------------------------------
# 跨用例信令隔离
# ---------------------------------------------------------------------------


async def test_clear_case_signal_events_covers_flow_uas():
    """SipManager 按 UA 累积事件；开跑前必须清掉本用例所有 UA 的残留。"""

    registry = MagicMock()
    plugin = MagicMock()
    plugin.execute = AsyncMock(return_value={"cleared": 1})
    registry.get.return_value = plugin
    ex = TestExecutor(registry)
    case = _case(caller_number="489999", callee_number="489995")
    steps = [
        {"action": "register", "params": {"extension": "489994"}},
        {"action": "call", "params": {"from_ua": "489995", "to_uri": "sip:489999@x"}},
        {"action": "answer", "params": {"ua_id": "489994"}},
    ]
    await ex._clear_case_signal_events(case, steps)
    cleared = sorted(call.kwargs["ua_id"] for call in plugin.execute.await_args_list)
    assert cleared == ["489994", "489995", "489999"]
    assert all(call.args[0] == "clear_signal_events" for call in plugin.execute.await_args_list)


async def test_clear_case_signal_events_ignores_plugin_errors():
    registry = MagicMock()
    plugin = MagicMock()
    plugin.execute = AsyncMock(side_effect=RuntimeError("UA not found"))
    registry.get.return_value = plugin
    ex = TestExecutor(registry)
    await ex._clear_case_signal_events(_case(), [{"action": "call", "params": {}}])
    assert plugin.execute.await_count >= 1


# ---------------------------------------------------------------------------
# 常量与状态
# ---------------------------------------------------------------------------

async def test_context_result_timestamps_remain_utc_for_api():
    repos = MagicMock()
    repos.test_result.create = AsyncMock(return_value=SimpleNamespace(id=1))
    context = TestContext(execution=SimpleNamespace(id=7), repos=repos)
    utc_now = datetime(2026, 11, 24, 16, 0, tzinfo=timezone.utc)

    with patch("app.engine.executor.datetime") as clock:
        clock.now.return_value = utc_now
        await context.add_result(1, ResultStatus.PASSED)

    kwargs = repos.test_result.create.await_args.kwargs
    assert kwargs["start_time"] == utc_now
    assert kwargs["end_time"] == utc_now
    assert kwargs["start_time"].tzinfo is timezone.utc
    assert kwargs["end_time"].tzinfo is timezone.utc


async def test_context_truncates_step_name_to_database_limit():
    """回归 EXEC-227：超长步骤描述不能撑爆 VARCHAR(100) 并污染整个批次事务。"""
    repos = MagicMock()
    repos.test_result.create = AsyncMock(return_value=SimpleNamespace(id=1))
    execution = SimpleNamespace(id=7)
    context = TestContext(execution=execution, repos=repos)
    long_name = "步" * 150

    await context.add_result(1, ResultStatus.PASSED, step_name=long_name)

    persisted_name = repos.test_result.create.await_args.kwargs["step_name"]
    assert persisted_name == long_name[:100]
    assert len(persisted_name) == 100


def test_action_sets():
    assert set(_UA_REQUIRED_ACTIONS) == {"call", "hangup", "answer", "dtmf", "hold", "unhold", "transfer"}
    assert set(_ACTIVE_UA_ACTIONS) == set(_UA_REQUIRED_ACTIONS) | {"send_feature_code", "feature_code"}


def test_state_defaults_are_independent():
    a, b = _state(), _state()
    a.step_results.append(1)
    a.launch_results.append(1)
    assert b.step_results == [] and b.launch_results == []
    assert a.last_call_callee is None and a.last_active_ua is None


async def test_execute_single_sets_case_started_at_after_evidence_reset():
    executor = _executor()
    executor._broadcast_progress = AsyncMock()
    executor._start_pbx_log = AsyncMock()
    executor._resolve_steps = MagicMock(side_effect=RuntimeError("stop after reset"))
    case = _case(need_capture=None, verify_method=None, steps=None)
    config = {}
    context = _ctx(config)

    await executor._execute_single(case, context, 0)

    assert isinstance(config.get("case_started_at"), datetime)


def test_reset_evidence_state_clears_previous_case_web_context():
    config = {
        "web_context": {"page_title": "旧页面"},
        "web_context_history": [{"page_title": "旧页面"}],
        "web_collection_error": "old error",
        "web_screenshot_path": "/tmp/old.png",
        "device_id": "device-1",
    }
    context = SimpleNamespace(device_config=config)

    TestExecutor._reset_evidence_state(_case(), context, config)

    assert config == {"device_id": "device-1"}


async def test_all_steps_skipped_does_not_execute_default_call_chain():
    """PBX 观察/问句全部 SKIPPED 时不能回退默认链，避免执行未声明动作。"""
    ex = _executor()
    skipped = {
        "index": 1,
        "description": "观察接口状态是否正确",
        "action": "skipped",
        "reason": "文本观察句，显式 SKIPPED",
    }
    ex._resolve_steps = MagicMock(return_value=(
        [],
        {"dropped": [skipped], "skipped": [skipped], "policy": "lenient"},
    ))
    ex._execute_default = AsyncMock()
    ex._broadcast_progress = AsyncMock()
    ctx = _ctx()

    result = await ex.execute_test_case(_case(need_capture=None), ctx)

    assert result.status == ResultStatus.SKIPPED
    assert result.step_name == "case_no_executable_steps"
    ex._execute_default.assert_not_awaited()
    assert ctx.add_result.await_count == 2
    assert ex._broadcast_progress.await_args.args[2] == "skipped"


# ---------------------------------------------------------------------------
# UA 解析（_resolve_step_ua_id）
# ---------------------------------------------------------------------------

R = TestExecutor._resolve_step_ua_id


def test_ua_from_case_parameters_has_top_priority():
    params = {"ua_id": "111"}
    ua = R("拨号", "call", params, _case(parameters={"ua_id": "630000"}), _ctx({"ua_id": "639999"}), _state())
    assert ua == "630000"
    assert params["from_ua"] == "630000"


def test_ua_from_device_config():
    params = {}
    ua = R("拨号", "call", params, _case(), _ctx({"ua_id": "639999"}), _state())
    assert ua == "639999" and params["from_ua"] == "639999"


def test_ua_prefers_case_device_config_over_execution_config():
    """用例级设备配置优先于执行级配置解析 ua_id"""
    state = _state(device_config={"ua_id": "631000"})
    ctx = _ctx({"ua_id": "639999"})
    params = {}
    ua = R("拨号", "call", params, _case(), ctx, state)
    assert ua == "631000" and params["from_ua"] == "631000"


def test_existing_from_ua_is_not_overwritten():
    params = {"from_ua": "633001"}
    ua = R("拨号", "call", params, _case(parameters={"ua_id": "630000"}), _ctx(), _state())
    assert ua == "630000"
    assert params["from_ua"] == "633001"


@pytest.mark.parametrize("params, expected", [({"from_ua": "633001"}, "633001"), ({"ua_id": "634998"}, "634998")])
def test_ua_from_step_params(params, expected):
    assert R("x", "dtmf", dict(params), _case(), _ctx(), _state()) == expected


@pytest.mark.parametrize("action", ["answer", "hangup"])
def test_answer_hangup_fall_back_to_last_callee_then_active(action):
    params = {}
    assert R("应答", action, params, _case(), _ctx(), _state(last_call_callee="634998", last_active_ua="633001")) == "634998"
    assert params["ua_id"] == "634998"
    assert R("应答", action, {}, _case(), _ctx(), _state(last_active_ua="633001")) == "633001"


def test_number_in_parens_from_description():
    params = {}
    assert R("外部经SIP中继入局呼叫(631000)", "call", params, _case(), _ctx(), _state()) == "631000"
    assert params["ua_id"] == "631000"


def test_any_number_from_description():
    assert R("拨号9633999转接汇接", "call", {}, _case(), _ctx(), _state()) == "9633999"


@pytest.mark.parametrize(
    "desc, module",
    [("入局呼叫", Module.BASIC_CALL), ("呼叫", Module.TRUNK)],
)
def test_trunk_scenario_uses_callee(desc, module):
    assert R(desc, "call", {}, _case(module=module), _ctx(), _state()) == "634998"


def test_missing_ua_raises_readable_error():
    with pytest.raises(RuntimeError, match="缺少 UA ID"):
        R("拨号", "call", {}, _case(), _ctx(), _state())


# ---------------------------------------------------------------------------
# 可跳过的 UA not found
# ---------------------------------------------------------------------------

S = TestExecutor._is_skippable_ua_not_found


@pytest.mark.parametrize(
    "err, desc, action, params, module, expected",
    [
        ("UA 631000 not found", "外部入局呼叫(631000)", "call", {"from_ua": "x"}, Module.BASIC_CALL, True),
        ("UA x not found", "拨号", "call", {}, Module.TRUNK, True),
        ("UA x not found", "拨号", "call", {"from_ua": "633001"}, Module.TRUNK, False),
        ("UA x not found", "挂机", "hangup", {}, Module.BASIC_CALL, True),
        ("UA x not found", "拨号", "call", {}, Module.BASIC_CALL, False),
        ("timeout", "挂机", "hangup", {}, Module.BASIC_CALL, False),
    ],
)
def test_skippable_ua_not_found(err, desc, action, params, module, expected):
    assert S(err, desc, action, params, _case(module=module)) is expected


# ---------------------------------------------------------------------------
# 成功后的状态跟踪
# ---------------------------------------------------------------------------

async def test_track_after_success_register_call_and_launch():
    ex = _executor()
    ex._push_operation_log = AsyncMock()
    state = _state()
    ctx = _ctx()

    await ex._track_after_success("SipTerminal", "register", {}, {"extension": "633001"}, ctx, state)
    state.ua_session.mark_registered.assert_called_once_with("633001")
    assert state.last_active_ua == "633001"

    await ex._track_after_success("SipTerminal", "call", {"from_ua": "633001", "to_uri": "sip:634998@reg"}, {"ok": 1}, ctx, state)
    assert state.last_call_callee == "634998"

    await ex._track_after_success("WebPage", "launch", {}, {"page_id": "p1"}, ctx, state)
    assert state.launch_results == [{"page_id": "p1"}]

    logs = [c.args[1] for c in ex._push_operation_log.await_args_list]
    assert logs == ["SIP REGISTER 成功: 分机 633001", "SIP INVITE 成功: 等待响应"]


async def test_track_after_success_ignores_empty_result():
    ex = _executor()
    ex._push_operation_log = AsyncMock()
    state = _state()
    await ex._track_after_success("SipTerminal", "call", {"to_uri": "sip:634998@r"}, None, _ctx(), state)
    assert state.last_call_callee is None
    ex._push_operation_log.assert_not_awaited()


# ---------------------------------------------------------------------------
# 默认链辅助
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "case, expected",
    [
        (_case(module=Module.BASIC_CALL), "basic_call"),
        (_case(module=None, domain="trunk"), "trunk"),                      # 修复：字符串 domain
        (_case(module=None, domain=SimpleNamespace(value="alarm")), "alarm"),  # 兼容枚举
        (_case(module=None, domain=None), ""),
    ],
)
def test_domain_of(case, expected):
    assert TestExecutor._domain_of(case) == expected


def test_wants_default_cdr():
    assert TestExecutor._wants_default_cdr("basic_call", _case()) is True
    assert TestExecutor._wants_default_cdr("trunk", _case()) is False
    assert TestExecutor._wants_default_cdr("basic_call", _case(callee_number="")) is False


async def test_collect_default_cdr_uses_case_window_and_caller_callee(monkeypatch):
    since = datetime(2026, 11, 24, 10, 0)
    until = datetime(2026, 11, 24, 10, 1)
    collector = SimpleNamespace(
        query_with_retry=AsyncMock(return_value=[{"id": 7}]),
        close=AsyncMock(),
    )
    monkeypatch.setattr(
        "app.services.cdr_collector.CdrDataCollector.from_settings",
        lambda settings: collector,
    )

    records = await TestExecutor._collect_default_cdr(
        "basic_call", _case(), since=since, until=until
    )

    assert records == [{"id": 7}]
    collector.query_with_retry.assert_awaited_once_with(
        caller="633001",
        callee="634998",
        expected_end_reason="",
        since=since,
        until=until,
        max_retries=6,
        retry_interval=2.0,
        raise_on_error=True,
        min_records=1,
    )
    collector.close.assert_awaited_once()


async def test_collect_default_cdr_error_propagates(monkeypatch):
    collector = SimpleNamespace(
        query_with_retry=AsyncMock(side_effect=RuntimeError("mysql down")),
        close=AsyncMock(),
    )
    monkeypatch.setattr(
        "app.services.cdr_collector.CdrDataCollector.from_settings",
        lambda settings: collector,
    )

    with pytest.raises(RuntimeError, match="mysql down"):
        await TestExecutor._collect_default_cdr(
            "basic_call",
            _case(),
            since=datetime(2026, 11, 24, 10, 0),
            until=datetime(2026, 11, 24, 10, 1),
        )


async def test_verify_default_cdr_valid_record_passes():
    passed, message = await TestExecutor._verify_default_cdr(
        "basic_call",
        _case(),
        [{"caller": "633001", "callee": "634998", "duration": 10, "end_reason": "NORMAL"}],
    )
    assert passed is True
    assert "CDR 验证通过" in message


@pytest.mark.parametrize("policy", ["strict", "lenient"])
async def test_verify_default_cdr_no_records_never_passes(policy):
    passed, message = await TestExecutor._verify_default_cdr(
        "basic_call", _case(), [], policy=policy
    )
    assert passed is False
    assert "CDR" in message


@pytest.mark.parametrize("policy", ["strict", "lenient"])
async def test_verify_default_cdr_exception_never_passes(monkeypatch, policy):
    from app.services.verifiers import cdr

    class Boom:
        async def verify(self, ctx, policy="strict"):
            raise RuntimeError("boom")

    monkeypatch.setattr(cdr, "CdrVerifier", Boom)
    passed, message = await TestExecutor._verify_default_cdr(
        "basic_call", _case(), [{"id": 1}], policy=policy
    )
    assert passed is False
    assert "boom" in message


@pytest.mark.parametrize("policy", ["strict", "lenient"])
async def test_verify_default_sip_without_signal_data_never_passes(policy):
    ex = _executor()
    passed, message = await ex._verify_default_sip(None, _case(), _ctx(), [], policy=policy)
    assert passed is False
    assert "SIP" in message
    passed, message = await ex._verify_default_sip(
        {"signal_events": []}, _case(), _ctx(), [], policy=policy
    )
    assert passed is False
    assert "SIP" in message


@pytest.mark.parametrize("policy", ["strict", "lenient"])
async def test_execute_default_missing_cdr_never_passes(monkeypatch, policy):
    registry = MagicMock()
    registry.get_for_domain.return_value = MagicMock()
    ex = TestExecutor(registry)
    ex._broadcast_progress = AsyncMock()
    ex._run_default_chain = AsyncMock(
        return_value={
            "signal_events": [
                {"state": "calling"},
                {"state": "confirmed"},
                {"state": "disconnected", "sip_code": 200},
            ]
        }
    )
    ex._collect_default_cdr = AsyncMock(return_value=[])
    monkeypatch.setattr(
        "app.engine.executor.build_default_chain", lambda **kwargs: [("hangup", "hangup", lambda case: {})]
    )
    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: SimpleNamespace(verify_policy=policy, sip_registrar=""),
    )

    result = await ex._execute_default(_case(), _ctx())

    assert result.status == (
        ResultStatus.FAILED if policy == "strict" else ResultStatus.SKIPPED
    )
    assert "CDR" in result.error_message


async def test_execute_default_valid_sip_and_cdr_passes(monkeypatch):
    registry = MagicMock()
    registry.get_for_domain.return_value = MagicMock()
    ex = TestExecutor(registry)
    ex._broadcast_progress = AsyncMock()
    ex._run_default_chain = AsyncMock(
        return_value={
            "signal_events": [
                {"state": "calling"},
                {"state": "confirmed"},
                {"state": "disconnected", "sip_code": 200},
            ]
        }
    )
    ex._collect_default_cdr = AsyncMock(
        return_value=[
            {"caller": "633001", "callee": "634998", "duration": 10, "end_reason": "NORMAL"}
        ]
    )
    monkeypatch.setattr(
        "app.engine.executor.build_default_chain", lambda **kwargs: [("hangup", "hangup", lambda case: {})]
    )
    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: SimpleNamespace(
            verify_policy="strict", sip_registrar="", device_timezone="Asia/Shanghai"
        ),
    )
    epoch_start = datetime(2026, 11, 24, 16, 0, tzinfo=timezone.utc).timestamp()
    device_now = datetime(2026, 11, 25, 0, 1, tzinfo=timezone(timedelta(hours=8)))

    with (
        patch("app.engine.executor.time.time", return_value=epoch_start),
        patch("app.engine.executor.device_now", return_value=device_now),
    ):
        result = await ex._execute_default(_case(), _ctx())

    assert result.status == ResultStatus.PASSED
    window = ex._collect_default_cdr.await_args.kwargs
    assert window["since"] == datetime(2026, 11, 25, 0, 0)
    assert window["until"] == datetime(2026, 11, 25, 0, 1)


async def test_execute_default_with_string_domain_no_longer_errors():
    """回归：module 为空、domain 为字符串时原先 AttributeError → test_error"""
    registry = MagicMock()
    registry.get_for_domain.return_value = None
    ex = TestExecutor(registry)
    ctx = _ctx()

    result = await ex._execute_default(_case(module=None, domain="trunk"), ctx)

    registry.get_for_domain.assert_called_once_with("trunk")
    assert result.status == ResultStatus.SKIPPED and result.step_name == "no_plugin"


# ---------------------------------------------------------------------------
# M4 接入：依赖不可用 → SKIPPED
# ---------------------------------------------------------------------------

async def test_dependency_unavailable_error_marks_skipped():
    ex = _executor()
    ex._broadcast_progress = AsyncMock()
    ex._execute_single = AsyncMock(side_effect=DependencyUnavailableError("redis down"))
    ctx = _ctx()

    result = await ex.execute_test_case(_case(retry_count=3), ctx)

    assert result.status == ResultStatus.SKIPPED
    assert result.step_name == "sip_manager_unavailable"
    assert ex._execute_single.await_count == 1  # 不重试


async def test_execute_test_case_timeout_recovers_poisoned_session():
    """超时取消若打断 DB flush，须 rollback/refresh 后写入 timeout FAILED，不得变成 PendingRollback ERROR。"""
    ex = _executor()
    ex._broadcast_progress = AsyncMock()
    ex._finalize_pbx_log = AsyncMock()
    ex._execute_single = AsyncMock(side_effect=__import__("asyncio").TimeoutError())
    session = SimpleNamespace(rollback=AsyncMock(), refresh=AsyncMock())
    ctx = SimpleNamespace(
        device_config={},
        repos=SimpleNamespace(session=session),
        execution=SimpleNamespace(id=1, batch_id="B-1", total_cases=1),
    )
    calls = []

    async def add_result(**kw):
        calls.append(kw)
        if len(calls) == 1:
            raise RuntimeError("This Session's transaction has been rolled back")
        return SimpleNamespace(status=kw["status"], step_name=kw["step_name"])

    ctx.add_result = add_result
    result = await ex.execute_test_case(_case(retry_count=1), ctx, device_config={})

    assert result.status == ResultStatus.FAILED
    assert result.step_name == "timeout_attempt_0"
    assert len(calls) == 2
    session.rollback.assert_awaited_once()
    assert session.refresh.await_count == 2
    assert calls[-1]["status"] == ResultStatus.FAILED
    assert calls[-1]["error_message"] == "执行超时 (30s)"


async def test_execute_test_case_threads_case_device_config():
    """多设备对呼：execute_test_case 把用例级设备配置传给 _execute_single"""
    ex = _executor()
    ex._broadcast_progress = AsyncMock()
    ex._execute_single = AsyncMock(
        return_value=SimpleNamespace(status=ResultStatus.PASSED)
    )
    ctx = _ctx({"ua_id": "639999"})
    case_config = {"sip_registrar": "192.0.2.20:5060", "ua_id": "631000"}

    await ex.execute_test_case(_case(retry_count=1), ctx, device_config=case_config)

    assert ex._execute_single.await_args.args[3] is case_config


async def test_execute_test_case_falls_back_to_context_config():
    """未传用例级配置：回退执行级 context.device_config（历史行为）"""
    ex = _executor()
    ex._broadcast_progress = AsyncMock()
    ex._execute_single = AsyncMock(
        return_value=SimpleNamespace(status=ResultStatus.PASSED)
    )
    ctx = _ctx({"ua_id": "639999"})

    await ex.execute_test_case(_case(retry_count=1), ctx)

    assert ex._execute_single.await_args.args[3] is ctx.device_config


async def test_sip_manager_message_still_marks_skipped():
    ex = _executor()
    ex._broadcast_progress = AsyncMock()
    ex._execute_single = AsyncMock(side_effect=RuntimeError("SipManager not available"))

    result = await ex.execute_test_case(_case(), _ctx())

    assert result.status == ResultStatus.SKIPPED


async def test_execute_single_propagates_dependency_error():
    ex = _executor()
    ex._broadcast_progress = AsyncMock()
    ex._resolve_steps = MagicMock(side_effect=DependencyUnavailableError("redis down"))
    case = _case()
    case.need_capture = None

    with pytest.raises(DependencyUnavailableError):
        await ex._execute_single(case, _ctx(), 0)


async def test_execute_test_case_marks_skipped_when_step_dependency_fails():
    ex = _executor()
    ex._broadcast_progress = AsyncMock()
    ex._resolve_steps = MagicMock(
        return_value=(
            [{"description": "call", "plugin": "SipTerminal", "action": "call", "params": {}}],
            {"dropped": [], "policy": "lenient"},
        )
    )
    ex._run_step = AsyncMock(side_effect=DependencyUnavailableError("redis down"))
    case = _case()
    case.need_capture = None

    result = await ex.execute_test_case(case, _ctx())

    assert result.status == ResultStatus.SKIPPED
    assert result.step_name == "sip_manager_unavailable"


async def test_plugin_type_error_is_recorded_as_case_error(monkeypatch):
    """单步骤插件 TypeError 记用例 ERROR，不向上逃逸中断批次。"""
    plugin = MagicMock()
    plugin.execute = AsyncMock(
        side_effect=TypeError(
            "PBXWebPlugin._pbx_call_page_method() missing 4 required positional arguments"
        )
    )
    registry = MagicMock()
    registry.get.return_value = plugin
    ex = TestExecutor(registry)
    ex._broadcast_progress = AsyncMock()
    ex._push_operation_log = AsyncMock()
    ex._resolve_steps = MagicMock(
        return_value=(
            [{
                "description": "替换提示音",
                "plugin": "PBXWeb",
                "action": "pbx_call_page_method",
                "params": {},
            }],
            {"dropped": [], "policy": "lenient"},
        )
    )
    monkeypatch.setattr(
        ex.step_resolver,
        "inject_missing_params",
        lambda plugin_name, action, params, context, launch_results: params,
    )
    case = _case(retry_count=1)
    case.need_capture = None
    ctx = _ctx()

    result = await ex.execute_test_case(case, ctx)

    assert result.status == ResultStatus.ERROR
    assert result.step_name == "test_error"
    assert "TypeError" in result.error_message
    assert "missing 4 required positional arguments" in result.error_message
    failed_steps = [
        call for call in ctx.add_result.await_args_list
        if call.kwargs.get("status") == ResultStatus.FAILED
    ]
    assert len(failed_steps) == 1


@pytest.mark.parametrize("concurrent", [False, True])
async def test_execute_batch_isolates_case_exception(concurrent):
    """顺序/并发批量入口都不能因单个用例异常丢失后续用例。"""
    from app.models.test_case import YesNo

    ex = _executor()
    flag = YesNo.YES if concurrent else YesNo.NO
    cases = [_case(id=1, is_concurrent=flag), _case(id=2, is_concurrent=flag)]
    ex.execute_test_case = AsyncMock(
        side_effect=[TypeError("plugin bug"), SimpleNamespace(status=ResultStatus.PASSED)]
    )
    ctx = _ctx()

    results = await ex.execute_batch(cases, ctx)

    assert [result.status for result in results] == [ResultStatus.ERROR, ResultStatus.PASSED]
    assert ex.execute_test_case.await_count == 2
    error_call = ctx.add_result.await_args
    assert error_call.kwargs["test_case_id"] == 1
    assert error_call.kwargs["status"] == ResultStatus.ERROR
    assert error_call.kwargs["step_name"] == (
        "concurrent_error" if concurrent else "case_error"
    )


# ---------------------------------------------------------------------------
# P1 解析显式化：unknown 步骤记 SKIPPED 结果（lenient）/ 用例失败（strict）
# ---------------------------------------------------------------------------

async def test_unknown_steps_recorded_as_skipped_results(monkeypatch):
    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: SimpleNamespace(
            step_unknown_action_policy="lenient", sip_registrar="",
            sip_password="", verify_policy="lenient",
        ),
    )
    ex = _executor()
    ex._run_step = AsyncMock()
    ex._broadcast_progress = AsyncMock()
    ex._push_operation_log = AsyncMock()
    case = _case(test_steps="1.等待10秒;\n2.通过会议功能召集A/B/C多方会议;")
    case.need_capture = None
    case.verify_method = None
    case.steps = None
    ctx = _ctx()

    result = await ex._execute_single(case, ctx, 0)

    skipped_calls = [
        c for c in ctx.add_result.await_args_list
        if c.kwargs.get("status") == ResultStatus.SKIPPED
    ]
    assert len(skipped_calls) == 1
    assert skipped_calls[0].kwargs["step_name"] == "step_2_unresolved"
    assert "通过会议功能召集" in skipped_calls[0].kwargs["error_message"]
    assert result.step_name == "test_complete"
    passed_calls = [
        c for c in ctx.add_result.await_args_list
        if c.kwargs.get("status") == ResultStatus.PASSED
    ]
    assert any(c.kwargs.get("step_name") == "test_complete" for c in passed_calls)


async def test_unknown_steps_strict_policy_fails_case(monkeypatch):
    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: SimpleNamespace(
            step_unknown_action_policy="strict", sip_registrar="",
            sip_password="", verify_policy="lenient",
        ),
    )
    ex = _executor()
    ex._broadcast_progress = AsyncMock()
    ex._push_operation_log = AsyncMock()
    case = _case(test_steps="1.等待10秒;\n2.通过会议功能召集A/B/C多方会议;")
    case.need_capture = None
    case.verify_method = None
    case.steps = None
    ctx = _ctx()

    result = await ex._execute_single(case, ctx, 0)

    assert result.status == ResultStatus.FAILED
    assert result.step_name == "step_resolution"
    assert "TC-1" in result.error_message
    assert "IPPBX_STEP_UNKNOWN_ACTION_POLICY" in result.error_message
    assert ctx.add_result.await_count == 1  # strict 下不产生步骤级结果


async def test_structured_capture_feeds_execution_time_substitution(monkeypatch):
    """structured-v1：步骤1 result.* 捕获 → 步骤2 ${var} 执行期替换（改进点2 集成）"""
    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: SimpleNamespace(
            step_unknown_action_policy="lenient", sip_registrar="",
            sip_password="", verify_policy="lenient",
        ),
    )
    plugin = MagicMock()
    plugin.execute = AsyncMock(return_value={"token": "T1"})
    registry = MagicMock()
    registry.get.return_value = plugin
    ex = TestExecutor(registry)
    ex._broadcast_progress = AsyncMock()
    ex._push_operation_log = AsyncMock()
    case = _case(parameters={"user": "admin"})
    case.need_capture = None
    case.verify_method = None
    case.test_steps = None
    case.steps = {
        "format": "structured-v1",
        "steps": [
            {
                "name": "login", "action": "web_sub",
                "params": {"sub_action": "登录", "user": "${user}"},
                "capture": {"tok": "result.token"},
            },
            {
                "name": "apply", "action": "web_sub",
                "params": {"sub_action": "应用", "token": "${tok}"},
            },
        ],
    }
    ctx = _ctx()

    result = await ex._execute_single(case, ctx, 0)

    calls = [
        call for call in plugin.execute.await_args_list
        if not (call.args and call.args[0] == "clear_signal_events")
    ]
    # 2 次 PBXWeb 动作 + 2 次 get_signal_events（FUNC-036 收尾采集主被叫事件）
    assert len(calls) == 4
    assert calls[0].kwargs["user"] == "admin"       # 展开期变量（test_case.parameters）
    assert calls[1].kwargs["token"] == "T1"          # 执行期变量（result.* 捕获）
    assert calls[2].args[0] == "get_signal_events"
    assert calls[3].args[0] == "get_signal_events"
    assert result.step_name == "test_complete"


async def test_ugweb_actions_and_case_end_persist_structured_web_evidence():
    """R4 回归：23 个 PBXWeb 动作成功后，test_complete 必须能消费页面上下文。"""
    first_context = {
        "page_title": "号码配置",
        "url": "http://192.0.2.10/pbx/views/number",
        "page_text": "号码 633001",
        "dom_elements": [{"selector": "input#number", "found": True}],
        "dom_summary": {"element_count": 1},
        "session_id": "pbx-session:device-1",
        "page_id": "pbx-page:1",
        "screenshot_path": "/tmp/pbx-step-1.png",
    }
    final_context = {
        **first_context,
        "page_title": "号码配置最终状态",
        "page_text": "号码 633001 已启用",
        "page_id": "pbx-page:2",
        "screenshot_path": "/tmp/pbx-case-end.png",
    }
    plugin = MagicMock()
    # clear_signal_events 也会走 execute；用固定返回，避免 side_effect 次数耦合
    plugin.execute = AsyncMock(return_value={"rows": [1]})
    plugin.capture_context = AsyncMock(side_effect=[
        first_context,
        final_context,
        {
            **final_context,
            "page_title": "号码配置收尾状态",
            "screenshot_path": "/tmp/pbx-case-end-2.png",
        },
    ])
    registry = MagicMock()
    registry.get.return_value = plugin
    ex = TestExecutor(registry)
    ex._broadcast_progress = AsyncMock()
    ex._push_operation_log = AsyncMock()
    ex.verification.verify = AsyncMock(return_value={
        "passed": True, "status": "passed", "message": "ok", "details": [],
    })
    steps = [
        {
            "description": "查询号码", "plugin": "PBXWeb",
            "action": "pbx_query_number", "params": {"device_id": "device-1"},
        },
        {
            "description": "读取状态", "plugin": "PBXWeb",
            "action": "pbx_get_device_status", "params": {"device_id": "device-1"},
        },
    ]
    ex._resolve_steps = MagicMock(return_value=(steps, {"dropped": [], "policy": "strict"}))
    ex.step_resolver.inject_missing_params = lambda plugin_name, action, params, context, launches: params
    case = _case(retry_count=1, need_capture=None, verify_method="Web网管")
    case.test_steps = None
    case.steps = {"format": "structured-v1", "steps": [
        {"name": "query", "action": "web_sub"},
        {"name": "status", "action": "web_sub"},
    ]}
    ctx = _ctx()

    result = await ex._execute_single(case, ctx, 0)

    assert result.step_name == "test_complete"
    assert result.status == ResultStatus.PASSED
    assert plugin.capture_context.await_count == 3
    assert plugin.capture_context.await_args_list[0].kwargs["action"] == "pbx_query_number"
    assert plugin.capture_context.await_args_list[1].kwargs["action"] == "pbx_get_device_status"
    assert plugin.capture_context.await_args_list[2].kwargs["action"] == "case_end"
    assert plugin.capture_context.await_args_list[2].kwargs["device_id"] == "device-1"

    captured_steps = ex.verification.verify.await_args.args[2]
    assert captured_steps[0]["data"]["web_context"] == first_context
    assert captured_steps[1]["data"]["web_context"] == final_context
    assert captured_steps[-1]["action"] == "pbx_capture_context"
    assert captured_steps[-1]["data"]["web_context"]["page_title"] == "号码配置收尾状态"

    config = ctx.device_config
    assert config["web_context"]["page_title"] == "号码配置收尾状态"
    assert config["web_context"]["page_text"] == "号码 633001 已启用"
    assert config["web_context"]["session_id"] == "pbx-session:device-1"
    assert config["web_context"]["page_id"] == "pbx-page:2"
    assert config["web_context"]["screenshot_path"] == "/tmp/pbx-case-end-2.png"
    assert config["web_screenshot_path"] == "/tmp/pbx-case-end-2.png"
    assert len(config["web_context_history"]) == 3

    persisted = ctx.add_result.await_args_list
    assert persisted[0].kwargs["screenshot_path"] == "/tmp/pbx-step-1.png"
    assert persisted[1].kwargs["screenshot_path"] == "/tmp/pbx-case-end.png"
    assert persisted[-1].kwargs["step_name"] == "test_complete"
    assert persisted[-1].kwargs["screenshot_path"] == "/tmp/pbx-case-end-2.png"


async def test_ugweb_non_dict_result_uses_explicit_context_fallback():
    plugin = MagicMock()
    plugin.execute = AsyncMock(return_value=["row-1"])
    snapshot = {
        "page_title": "查询结果",
        "url": "http://192.0.2.10/pbx/views/query",
        "page_text": "row-1",
        "dom_elements": [],
        "session_id": "pbx-session:device-1",
        "page_id": "pbx-page:9",
        "screenshot_path": "/tmp/pbx-fallback.png",
    }
    plugin.capture_context = AsyncMock(return_value=snapshot)
    registry = MagicMock()
    registry.get.return_value = plugin
    ex = TestExecutor(registry)
    ex._push_operation_log = AsyncMock()
    ex.step_resolver.inject_missing_params = lambda plugin_name, action, params, context, launches: params
    state = _state(device_config={})
    ctx = _ctx()

    await ex._run_plugin_step(
        "查询", "PBXWeb", "pbx_query_number", {"device_id": "device-1"},
        _case(), ctx, state,
    )

    assert state.step_results[-1]["data"] == ["row-1"]
    assert state.step_results[-1]["web_context"] == snapshot
    assert state.device_config["web_context"] == {**snapshot, "action": "pbx_query_number"}
    plugin.capture_context.assert_awaited_once_with(
        device_id="device-1", page_id=None, action="pbx_query_number",
    )


async def test_ugweb_context_capture_error_does_not_fail_successful_business_action():
    plugin = MagicMock()
    plugin.execute = AsyncMock(return_value={"rows": [1]})
    plugin.capture_context = AsyncMock(side_effect=RuntimeError("page closed"))
    registry = MagicMock()
    registry.get.return_value = plugin
    ex = TestExecutor(registry)
    ex._push_operation_log = AsyncMock()
    ex.step_resolver.inject_missing_params = lambda plugin_name, action, params, context, launches: params
    state = _state(device_config={})
    ctx = _ctx()

    await ex._run_plugin_step(
        "查询", "PBXWeb", "pbx_query_number", {"device_id": "device-1"},
        _case(), ctx, state,
    )

    assert state.step_results[-1]["status"] == "passed"
    assert state.step_results[-1]["data"]["rows"] == [1]
    assert state.step_results[-1]["web_context"]["collection_error"] == "page closed"
    assert state.device_config["web_collection_error"] == "page closed"


async def test_ugweb_failed_action_still_captures_failure_page_evidence():
    plugin = MagicMock()
    plugin.execute = AsyncMock(side_effect=RuntimeError("business action failed"))
    snapshot = {
        "page_title": "错误页面",
        "url": "http://192.0.2.10/pbx/views/error",
        "page_text": "保存失败",
        "dom_elements": [{"selector": "div#error", "found": True}],
        "session_id": "pbx-session:device-1",
        "page_id": "pbx-page:10",
        "screenshot_path": "/tmp/pbx-failed.png",
    }
    plugin.capture_context = AsyncMock(return_value=snapshot)
    registry = MagicMock()
    registry.get.return_value = plugin
    ex = TestExecutor(registry)
    ex._push_operation_log = AsyncMock()
    ex.step_resolver.inject_missing_params = lambda plugin_name, action, params, context, launches: params
    state = _state(device_config={})
    ctx = _ctx()

    with pytest.raises(RuntimeError, match="business action failed"):
        await ex._run_plugin_step(
            "保存", "PBXWeb", "pbx_apply", {"device_id": "device-1"},
            _case(), ctx, state,
        )

    assert state.step_results[-1]["status"] == "failed"
    assert state.step_results[-1]["web_context"] == snapshot
    assert ctx.add_result.await_args.kwargs["screenshot_path"] == "/tmp/pbx-failed.png"
