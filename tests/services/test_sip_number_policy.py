"""FXS 用户不得作为 SIP 注册类用例的硬规则测试。"""

from types import SimpleNamespace

import pytest

from app.services.sip_number_policy import (
    CALLEE,
    CALLER,
    SIP_UA_NUMBER_RANGES,
    case_uses_sip_registration,
    fxs_sip_exception_reason,
    fxs_sip_exception_reason_from_params,
    infer_device_model,
    sip_registration_roles,
    sip_ua_number_prefix,
)

pytestmark = pytest.mark.unit


def _flow_case(*, nodes=None, parameters=None, scenario_id=None, test_steps=""):
    return SimpleNamespace(
        caller_number="485087",
        callee_number="485086",
        caller_interface="FXS模拟用户",
        callee_interface="FXS模拟用户",
        steps={
            "format": "flow-v1",
            "nodes": nodes
            if nodes is not None
            else [
                {"type": "action", "action": "register", "params": {"extension": "${caller}"}},
                {"type": "action", "action": "register", "params": {"extension": "${callee}"}},
                {
                    "type": "action",
                    "action": "call",
                    "params": {"from_ua": "${caller}", "callee": "${callee}"},
                },
            ],
        },
        parameters=parameters,
        scenario_id=scenario_id,
        test_steps=test_steps,
        module="基本呼叫",
    )


def test_flow_register_and_call_marks_both_roles_as_sip_ua():
    roles = sip_registration_roles(_flow_case())

    assert roles == {CALLER, CALLEE}
    assert case_uses_sip_registration(_flow_case()) is True


def test_call_target_callee_is_not_marked_without_ua_action():
    """SIP 主叫呼叫 FXS 被叫：被叫只是目标，不应强制改用 IP 池。"""
    case = _flow_case(nodes=[
        {"type": "action", "action": "register", "params": {"extension": "${caller}"}},
        {
            "type": "action",
            "action": "call",
            "params": {"from_ua": "${caller}", "callee": "${callee}"},
        },
    ])

    assert sip_registration_roles(case) == {CALLER}


def test_answer_or_hangup_on_callee_marks_callee_as_sip_ua():
    case = _flow_case(nodes=[
        {"type": "action", "action": "register", "params": {"extension": "${caller}"}},
        {"type": "action", "action": "answer", "params": {"ua_id": "${callee}"}},
    ])

    assert sip_registration_roles(case) == {CALLER, CALLEE}


def test_analog_case_without_sip_actions_is_not_sip_registration():
    case = SimpleNamespace(
        caller_number="486016",
        callee_number="486017",
        steps={"format": "flow-v1", "nodes": [
            {"type": "action", "action": "analog_case", "params": {"case": "ip_to_fxs"}},
        ]},
        parameters=None,
        scenario_id=None,
        test_steps="",
        module="基本呼叫",
    )

    assert sip_registration_roles(case) == set()
    assert case_uses_sip_registration(case) is False


def test_manual_blocked_text_case_is_not_classified_as_sip_registration():
    case = SimpleNamespace(
        caller_number="485001",
        callee_number="485000",
        steps=None,
        parameters={"case_kind": "manual", "blocked": True},
        scenario_id=None,
        test_steps="1. 主叫485001呼叫485000",
        module="基本呼叫",
    )

    assert sip_registration_roles(case) == set()
    assert case_uses_sip_registration(case) is False


def test_sip_scenario_template_marks_both_roles():
    case = SimpleNamespace(
        caller_number=None,
        callee_number=None,
        steps={"format": "case-spec-v2", "scenario_id": "sip.register", "compiled": {"steps": []}},
        scenario_id="sip.register",
        parameters=None,
    )

    assert sip_registration_roles(case) == {CALLER, CALLEE}
    assert case_uses_sip_registration(case) is True


@pytest.mark.parametrize(
    ("device", "model", "prefix"),
    [
        (SimpleNamespace(name="IPPBX-6U-198.51.100.6"), "6U", "487"),
        (SimpleNamespace(name="IPPBX-3U-198.51.100.1"), "3U", "387"),
        (SimpleNamespace(name="IPPBX-1U-198.51.100.21"), "1U", "287"),
        (SimpleNamespace(name="设备", description="6U 被测设备（单设备架构）"), "6U", "487"),
        (SimpleNamespace(name="IPPBX-6U", description="6u test"), "6U", "487"),
        (SimpleNamespace(name="IPPBX-3U", description="3U设备"), "3U", "387"),
        (SimpleNamespace(name="IPPBX-4U", description="4U设备"), None, None),
        (SimpleNamespace(name="custom"), None, None),
    ],
)
def test_device_model_and_sip_ua_prefix(device, model, prefix):
    assert infer_device_model(device) == model
    assert sip_ua_number_prefix(device) == prefix


def test_sip_ua_number_ranges_cover_required_segments():
    assert SIP_UA_NUMBER_RANGES["6U"] == (487000, 487999)
    assert SIP_UA_NUMBER_RANGES["3U"] == (387000, 387999)
    assert SIP_UA_NUMBER_RANGES["1U"] == (287000, 287999)


def test_exception_requires_non_empty_documented_reason():
    assert fxs_sip_exception_reason_from_params({"fxs_sip_exception": ""}) is None
    assert fxs_sip_exception_reason_from_params({"fxs_sip_exception": "   "}) is None
    assert fxs_sip_exception_reason_from_params({"allow_fxs_as_sip": True}) is None
    assert fxs_sip_exception_reason_from_params(
        {"fxs_sip_exception": "特殊异常：验证 FXS 账号直接注册被拒"}
    ) == "特殊异常：验证 FXS 账号直接注册被拒"
    assert fxs_sip_exception_reason_from_params(
        {"fxs_sip_exception_reason": "异常测试：FXS 非法 SIP 注册"}
    ) == "异常测试：FXS 非法 SIP 注册"
    assert fxs_sip_exception_reason(
        SimpleNamespace(parameters={"fxs_sip_exception": {"reason": "文档化例外"}})
    ) == "文档化例外"
