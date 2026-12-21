"""执行证据完整性：注册/状态失败不得被记成 PASSED 或降级为 SKIPPED（F-04/F-05）。

覆盖：
1. 默认链 register 返回 ``{"status": "failed", "registered": False}`` →
   记录 FAILED、终止链条（不再执行 call）、不 mark_registered。
2. ``_default_status_check`` 的返回契约判定：
   ``registered=False`` → FAILED；空 dict / None → INCONCLUSIVE；``status=registered`` → PASSED。
3. ``_auto_register`` 的 warning 结果 → FAILED（不是 SKIPPED），且不标记已注册。
4. 显式步骤 register 返回失败 → FAILED，不标记已注册。
"""

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.engine.executor import (
    TestExecutor,
    _plugin_result_failed,
    _StepRunState,
)
from app.engine.ua_lifecycle import RegistrationOutcome
from app.models.test_case import Module
from app.models.test_result import ResultStatus

pytestmark = pytest.mark.unit


def _case(**kw):
    base = dict(
        id=1,
        case_id="TC-EVID-1",
        case_name="evidence",
        module=Module.BASIC_CALL,
        domain=None,
        caller_number="633001",
        callee_number="634998",
        parameters=None,
        verify_points="",
        timeout_sec=30,
        retry_count=1,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _ctx():
    ctx = SimpleNamespace(device_config={})
    ctx.add_result = AsyncMock(side_effect=lambda **kw: SimpleNamespace(**kw))
    return ctx


def _executor(plugin=None):
    registry = MagicMock()
    registry.get.return_value = plugin
    return TestExecutor(registry)


class FakePlugin:
    """按 action 返回预设结果的插件；记录被调用的 action。"""

    def __init__(self, *, register_result=None, status_result=None):
        self.register_result = register_result
        self.status_result = status_result
        self.calls: list[str] = []

    async def execute(self, action, **kwargs):
        self.calls.append(action)
        if action == "register":
            return self.register_result
        if action == "status":
            return self.status_result
        return {"status": "ok"}


# ---------------------------------------------------------------------------
# 默认链：register 失败必须 FAILED + 停止链条
# ---------------------------------------------------------------------------


async def test_default_chain_register_failure_is_failed_and_stops_chain():
    plugin = FakePlugin(
        register_result={
            "ua_id": "633001",
            "extension": "633001",
            "status": "failed",
            "registered": False,
            "error": "UA 633001 registration not confirmed after extended retry",
        }
    )
    ex = _executor(plugin)
    case = _case()
    ctx = _ctx()
    ua_session = MagicMock()
    chain = [
        ("注册分机", "register", lambda c: {"extension": c.caller_number, "password": "1234"}),
        ("拨号", "call", lambda c: {"from_ua": c.caller_number, "to_uri": "sip:634998@reg"}),
    ]

    with pytest.raises(RuntimeError, match="register 返回失败"):
        await ex._run_default_chain(chain, plugin, case, ctx, ua_session)

    # 链条在 register 之后立即终止，call 步骤绝不能被执行
    assert plugin.calls == ["register"]
    # 注册失败不得标记已注册
    ua_session.mark_registered.assert_not_called()

    failed = [
        c for c in ctx.add_result.await_args_list
        if c.kwargs.get("status") == ResultStatus.FAILED
    ]
    assert len(failed) == 1
    assert failed[0].kwargs["step_name"] == "注册分机"
    assert "not confirmed after extended retry" in failed[0].kwargs["error_message"]
    assert not any(
        c.kwargs.get("status") == ResultStatus.PASSED
        for c in ctx.add_result.await_args_list
    )


async def test_default_chain_non_register_failure_is_failed():
    """非 register 动作返回失败 dict 同样记 FAILED（不假绿）。"""
    plugin = FakePlugin(register_result=None)
    plugin.execute = AsyncMock(return_value={"status": "error", "message": "line busy"})
    ex = _executor(plugin)
    ctx = _ctx()
    ua_session = MagicMock()
    ua_session.registered_uas = {"633001"}

    with pytest.raises(RuntimeError, match="line busy"):
        await ex._run_default_chain(
            [("拨号", "call", lambda c: {"from_ua": c.caller_number, "to_uri": "sip:634998@reg"})],
            plugin,
            _case(),
            ctx,
            ua_session,
        )

    failed = [
        c for c in ctx.add_result.await_args_list
        if c.kwargs.get("status") == ResultStatus.FAILED
    ]
    assert len(failed) == 1
    assert failed[0].kwargs["step_name"] == "拨号"


async def test_default_chain_register_success_still_marks_registered():
    """成功路径行为保持不变：PASSED + mark_registered。"""
    plugin = FakePlugin(register_result={"ua_id": "633001", "status": "registered"})
    ex = _executor(plugin)
    ctx = _ctx()
    ua_session = MagicMock()

    await ex._run_default_chain(
        [("注册分机", "register", lambda c: {"extension": c.caller_number})],
        plugin,
        _case(),
        ctx,
        ua_session,
    )

    ua_session.mark_registered.assert_called_once_with("633001")
    assert ctx.add_result.await_args.kwargs["status"] == ResultStatus.PASSED


# ---------------------------------------------------------------------------
# 插件返回契约 helper
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "action, result, expected",
    [
        ("register", {"status": "failed", "registered": False}, True),
        ("register", {"status": "FAILED"}, True),
        ("register", {"status": "error"}, True),
        ("register", {"status": "rejected"}, True),
        ("register", {"status": "registered", "registered": True}, False),
        ("register", {"registered": False}, True),
        ("query", {"registered": False}, False),          # 非 register 不看 registered
        ("query", {"success": False}, True),
        ("query", {"status": "ok", "success": True}, False),
        ("query", None, False),
        ("query", "failed", False),
    ],
)
def test_plugin_result_failed_contract(action, result, expected):
    assert _plugin_result_failed(action, result) is expected


# ---------------------------------------------------------------------------
# _default_status_check：必须检查返回值
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "status_result, expected",
    [
        ({"registered": False}, ResultStatus.FAILED),
        ({"registered": False, "error": "no contact"}, ResultStatus.FAILED),
        ({"status": "failed", "error": "boom"}, ResultStatus.FAILED),
        ({"status": "unregistered"}, ResultStatus.FAILED),
        ({}, ResultStatus.INCONCLUSIVE),
        (None, ResultStatus.INCONCLUSIVE),
        ({"status": "registered"}, ResultStatus.PASSED),
        ({"registered": True}, ResultStatus.PASSED),
    ],
)
async def test_default_status_check_inspects_return_value(status_result, expected):
    plugin = FakePlugin(status_result=status_result)
    ctx = _ctx()

    result = await TestExecutor._default_status_check(plugin, _case(), ctx, time.time())

    assert result.status == expected
    if expected == ResultStatus.FAILED:
        assert result.error_message
    if expected == ResultStatus.INCONCLUSIVE:
        assert "证据不足" in result.error_message


async def test_default_status_check_exception_keeps_mapped_status():
    plugin = FakePlugin()
    plugin.execute = AsyncMock(side_effect=RuntimeError("UA not found"))
    ctx = _ctx()

    result = await TestExecutor._default_status_check(plugin, _case(), ctx, time.time())

    assert result.status in {ResultStatus.ERROR, ResultStatus.FAILED}
    assert "UA not found" in result.error_message


# ---------------------------------------------------------------------------
# _auto_register：非 passed 映射 FAILED
# ---------------------------------------------------------------------------


async def test_auto_register_warning_maps_to_failed_not_skipped():
    warning = RegistrationOutcome(
        step_name="auto_register_633001",
        status="warning",
        ua_id="633001",
        role="caller",
        error="caller registration failed (transient, non-fatal)",
    )
    ex = _executor()
    ua_session = MagicMock()
    ua_session.ensure_before_action = AsyncMock(return_value=[warning])
    state = _StepRunState(ua_session=ua_session)
    ctx = _ctx()

    await ex._auto_register("633001", "call", {}, _case(), ctx, state)

    call = ctx.add_result.await_args
    assert call.kwargs["status"] == ResultStatus.FAILED
    assert call.kwargs["step_name"] == "auto_register_633001"
    assert "transient" in call.kwargs["error_message"]
    ua_session.mark_registered.assert_not_called()


async def test_auto_register_passed_still_marks_registered():
    passed = RegistrationOutcome(
        step_name="auto_register_633001",
        status="passed",
        ua_id="633001",
        role="caller",
    )
    ex = _executor()
    ua_session = MagicMock()
    ua_session.ensure_before_action = AsyncMock(return_value=[passed])
    state = _StepRunState(ua_session=ua_session)
    ctx = _ctx()

    await ex._auto_register("633001", "call", {}, _case(), ctx, state)

    assert ctx.add_result.await_args.kwargs["status"] == ResultStatus.PASSED
    ua_session.mark_registered.assert_called_once_with("633001")


# ---------------------------------------------------------------------------
# 显式步骤：register 失败同样 FAILED
# ---------------------------------------------------------------------------


async def test_explicit_register_step_failure_is_failed():
    plugin = FakePlugin(
        register_result={"status": "failed", "registered": False, "error": "timeout"}
    )
    ex = _executor(plugin)
    ex._push_operation_log = AsyncMock()
    ex.step_resolver.inject_missing_params = (
        lambda plugin_name, action, params, context, launches: params
    )
    ua_session = MagicMock()
    state = _StepRunState(ua_session=ua_session, device_config={})
    ctx = _ctx()

    with pytest.raises(RuntimeError, match="register 返回失败"):
        await ex._run_plugin_step(
            "注册分机", "SipTerminal", "register", {"extension": "633001"}, _case(), ctx, state,
        )

    assert ctx.add_result.await_args.kwargs["status"] == ResultStatus.FAILED
    assert state.step_results[-1]["status"] == "failed"
    ua_session.mark_registered.assert_not_called()
