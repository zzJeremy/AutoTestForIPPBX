"""0A.4 回归：验证结果缺 passed 字段时不得判 PASSED。"""

import logging
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.engine.executor import TestExecutor
from app.models.test_result import ResultStatus

pytestmark = pytest.mark.unit


def _case(verify_method="SIP信令"):
    return SimpleNamespace(
        id=1,
        case_id="TC-VERDICT-1",
        case_name="verdict",
        verify_method=verify_method,
    )


def _context():
    ctx = SimpleNamespace()
    ctx.add_result = AsyncMock(side_effect=lambda **kw: SimpleNamespace(**kw))
    return ctx


def _executor():
    registry = MagicMock()
    registry.get.return_value = None
    return TestExecutor(registry)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("verify_result", "expected", "message_part"),
    [
        ({"passed": True, "message": "ok"}, ResultStatus.PASSED, None),
        ({"passed": False, "message": "bad"}, ResultStatus.FAILED, "bad"),
        ({"passed": False, "status": "skipped", "message": "no evidence"}, ResultStatus.SKIPPED, "no evidence"),
        ({"passed": True, "status": "skipped", "neutral": True, "message": "not applicable"}, ResultStatus.SKIPPED, "not applicable"),
        ({"message": "missing verdict"}, ResultStatus.FAILED, "passed"),
        ({}, ResultStatus.FAILED, "passed"),
        ({"passed": None}, ResultStatus.FAILED, "passed"),
    ],
)
async def test_finish_with_verification_is_fail_closed(
    verify_result, expected, message_part
):
    executor = _executor()
    executor._verify = AsyncMock(return_value=verify_result)
    executor._broadcast_progress = AsyncMock()
    ctx = _context()

    await executor._finish_with_verification(_case(), ctx, [], time.time())  # type: ignore[arg-type]

    kwargs = ctx.add_result.await_args.kwargs
    assert kwargs["status"] == expected
    if message_part is None:
        assert kwargs["error_message"] is None
    else:
        assert message_part in kwargs["error_message"]


async def test_missing_passed_key_emits_fake_pass_warning(caplog):
    """0A.7：缺少 passed 键时必须发出结构化告警。"""
    executor = _executor()
    executor._verify = AsyncMock(return_value={"message": "missing verdict"})
    executor._broadcast_progress = AsyncMock()

    with caplog.at_level(logging.WARNING, logger="app.engine.executor"):
        await executor._finish_with_verification(_case(), _context(), [], time.time())  # type: ignore[arg-type]

    warnings = [r.getMessage() for r in caplog.records if "fake_pass_risk" in r.getMessage()]
    assert warnings, "expected a fake_pass_risk warning"
    msg = warnings[0]
    assert "event=verification_missing_passed" in msg
    assert "case_id=TC-VERDICT-1" in msg
    assert "step=test_complete" in msg
    assert "reason=" in msg


async def test_no_positive_evidence_emits_fake_pass_warning(caplog):
    """0A.7：通过但无 details 且无通过步骤时发出无正向证据告警。"""
    executor = _executor()
    executor._verify = AsyncMock(
        return_value={"passed": True, "message": "验证通过", "details": []}
    )
    executor._broadcast_progress = AsyncMock()

    with caplog.at_level(logging.WARNING, logger="app.engine.executor"):
        await executor._finish_with_verification(_case(), _context(), [], time.time())  # type: ignore[arg-type]

    warnings = [r.getMessage() for r in caplog.records if "fake_pass_risk" in r.getMessage()]
    assert any("event=verification_no_positive_evidence" in m for m in warnings)


async def test_normal_passed_case_emits_no_fake_pass_warning(caplog):
    """0A.7：正常通过的用例不应产生 fake_pass_risk 噪音日志。"""
    executor = _executor()
    executor._verify = AsyncMock(return_value={"passed": True, "message": "验证通过"})
    executor._broadcast_progress = AsyncMock()

    with caplog.at_level(logging.WARNING, logger="app.engine.executor"):
        await executor._finish_with_verification(_case(), _context(), [], time.time())  # type: ignore[arg-type]

    assert not [r for r in caplog.records if "fake_pass_risk" in r.getMessage()]


def _sipp_steps(success=True, params=None, data_extra=None):
    data = {
        "success": success,
        "scenario_id": "sip_register",
        "calls_completed": 1 if success else 0,
        "calls_failed": 0 if success else 1,
    }
    data.update(data_extra or {})
    return [
        {
            "action": "run_scenario",
            "status": "passed",
            "params": params or {},
            "data": data,
        }
    ]


async def test_sipp_success_still_runs_declared_device_config_verifier():
    executor = _executor()
    executor._verify = AsyncMock(
        return_value={"passed": True, "status": "passed", "message": "设备配置通过"}
    )
    executor._broadcast_progress = AsyncMock()
    context = _context()

    await executor._finish_with_verification(
        _case("SIP信令,设备配置"),
        context,
        _sipp_steps(True),
        time.time(),
        device_config={},
    )

    assert executor._verify.await_args.kwargs["verify_method"] == "设备配置"
    assert context.add_result.await_args.kwargs["status"] == ResultStatus.PASSED


async def test_sipp_success_does_not_override_extra_verifier_failure():
    executor = _executor()
    executor._verify = AsyncMock(
        return_value={"passed": False, "status": "failed", "message": "注册列表不可见"}
    )
    executor._broadcast_progress = AsyncMock()
    context = _context()

    await executor._finish_with_verification(
        _case("SIP信令,设备配置"),
        context,
        _sipp_steps(True),
        time.time(),
        device_config={},
    )

    assert context.add_result.await_args.kwargs["status"] == ResultStatus.FAILED


async def test_sipp_success_with_extra_inconclusive_is_inconclusive():
    executor = _executor()
    executor._verify = AsyncMock(
        return_value={"passed": False, "status": "inconclusive", "message": "无设备证据"}
    )
    executor._broadcast_progress = AsyncMock()
    context = _context()

    await executor._finish_with_verification(
        _case("SIP信令,设备配置"),
        context,
        _sipp_steps(True),
        time.time(),
        device_config={},
    )

    assert context.add_result.await_args.kwargs["status"] == ResultStatus.INCONCLUSIVE


async def test_sipp_only_sip_method_does_not_call_other_verifier():
    executor = _executor()
    executor._verify = AsyncMock()
    executor._broadcast_progress = AsyncMock()
    context = _context()

    await executor._finish_with_verification(
        _case("SIP信令"), context, _sipp_steps(True), time.time(), device_config={}
    )

    executor._verify.assert_not_awaited()
    assert context.add_result.await_args.kwargs["status"] == ResultStatus.PASSED


async def test_sipp_failure_cannot_be_rescued_by_extra_verifier_pass():
    executor = _executor()
    executor._verify = AsyncMock(
        return_value={"passed": True, "status": "passed", "message": "设备配置通过"}
    )
    executor._broadcast_progress = AsyncMock()
    context = _context()

    await executor._finish_with_verification(
        _case("SIP信令,设备配置"),
        context,
        _sipp_steps(False),
        time.time(),
        device_config={},
    )

    assert context.add_result.await_args.kwargs["status"] == ResultStatus.FAILED


def _sipp_register_case(expected_status):
    case = _case("SIP信令")
    case.steps = {"slots": {"expect_status": expected_status}}
    return case


def _sipp_spec_case(assertion, *, required=True):
    case = _case("SIP信令")
    case.steps = {
        "format": "case-spec-v2",
        "scenario_id": "sip.register",
        "slots": {"expect_status": "403"},
        "assertions": [{"id": "register_status", **assertion}],
        "evidence": {"required": ["register_status"] if required else [], "optional": []},
    }
    return case


def test_sipp_expected_failure_requires_expected_status_code():
    result = TestExecutor._collect_sipp_evidence(
        _sipp_register_case("403"),
        _sipp_steps(
            False,
            params={"expect_failure": True},
            data_extra={
                "calls_attempted": 1,
                "calls_timeout": 0,
                "response_codes": ["401", "403"],
            },
        ),
    )

    assert result["passed"] is True
    assert result["status"] == "passed"


def test_sipp_expected_failure_rejects_wrong_status_code():
    result = TestExecutor._collect_sipp_evidence(
        _sipp_register_case("403"),
        _sipp_steps(
            False,
            params={"expect_failure": True},
            data_extra={
                "calls_attempted": 1,
                "calls_timeout": 0,
                "response_codes": ["500"],
            },
        ),
    )

    assert result["passed"] is False
    assert result["status"] == "failed"


def test_sipp_expected_failure_rejects_timeout_even_if_expected_code_seen():
    result = TestExecutor._collect_sipp_evidence(
        _sipp_register_case("403"),
        _sipp_steps(
            False,
            params={"expect_failure": True},
            data_extra={
                "calls_attempted": 1,
                "calls_timeout": 1,
                "response_codes": ["401", "403"],
                "error_message": "Timeout",
            },
        ),
    )

    assert result["passed"] is False
    assert result["status"] == "failed"


def test_sipp_expected_failure_without_response_codes_is_inconclusive():
    result = TestExecutor._collect_sipp_evidence(
        _sipp_register_case("403"),
        _sipp_steps(
            False,
            params={"expect_failure": True},
            data_extra={"calls_attempted": 1, "calls_timeout": 0, "response_codes": []},
        ),
    )

    assert result["passed"] is False
    assert result["status"] == "inconclusive"


def test_sipp_success_checks_declared_expected_status():
    ok = TestExecutor._collect_sipp_evidence(
        _sipp_register_case("200"),
        _sipp_steps(True, data_extra={"response_codes": ["401", "200"]}),
    )
    wrong = TestExecutor._collect_sipp_evidence(
        _sipp_register_case("200"),
        _sipp_steps(True, data_extra={"response_codes": ["401"]}),
    )

    assert ok["passed"] is True
    assert wrong["passed"] is False
    assert wrong["status"] == "failed"


async def test_sipp_only_case_runs_required_assertion_engine():
    executor = _executor()
    executor._verify = AsyncMock()
    executor._broadcast_progress = AsyncMock()
    context = _context()
    case = _sipp_spec_case({
        "type": "sip_signal",
        "require_sequence": ["REGISTER", "401", "REGISTER", "403"],
        "require": {"final_status": "403"},
    })

    await executor._finish_with_verification(
        case,
        context,
        _sipp_steps(
            False,
            params={"expect_failure": True},
            data_extra={
                "calls_attempted": 1,
                "calls_timeout": 0,
                "response_codes": ["401", "403"],
                "sip_tokens": ["REGISTER", "401", "REGISTER", "403"],
                "final_status": "403",
            },
        ),
        time.time(),
        device_config={},
    )

    executor._verify.assert_not_awaited()
    assert context.add_result.await_args.kwargs["status"] == ResultStatus.PASSED


async def test_sipp_only_required_sequence_without_tokens_is_inconclusive():
    executor = _executor()
    executor._verify = AsyncMock()
    executor._broadcast_progress = AsyncMock()
    context = _context()
    case = _sipp_spec_case({
        "type": "sip_signal",
        "require_sequence": ["REGISTER", "403"],
    })

    await executor._finish_with_verification(
        case,
        context,
        _sipp_steps(
            False,
            params={"expect_failure": True},
            data_extra={
                "calls_attempted": 1,
                "calls_timeout": 0,
                "response_codes": ["401", "403"],
                "final_status": "403",
            },
        ),
        time.time(),
        device_config={},
    )

    assert context.add_result.await_args.kwargs["status"] == ResultStatus.INCONCLUSIVE
