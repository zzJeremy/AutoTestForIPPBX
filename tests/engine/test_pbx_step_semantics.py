"""PBX 终端代称绑定与自然语言问句语义回归。"""

from types import SimpleNamespace

import pytest

from app.engine.step_resolver import StepResolver
from app.services.step_parser import parse_test_steps

pytestmark = pytest.mark.unit


def _case(
    test_steps: str,
    *,
    caller_number: str = "489997",
    callee_number: str = "489998",
    precondition: str = "接续终端：主叫 P1、被叫 P2",
    caller_device_name: str = "P1",
    callee_device_name: str = "P2",
):
    return SimpleNamespace(
        case_id="TC-PBX-SEMANTIC-1",
        case_name="PBX 代称与问句",
        caller_number=caller_number,
        callee_number=callee_number,
        parameters={},
        test_steps=test_steps,
        steps=None,
        precondition=precondition,
        caller_device_name=caller_device_name,
        callee_device_name=callee_device_name,
    )


def _device_config():
    return {
        "sip_registrar": "192.0.2.10:5060",
        "sip_password": "caller-pass",
        "callee_device": {
            "sip_registrar": "192.0.2.20:5060",
            "sip_password": "callee-pass",
        },
    }


def test_structured_steps_inject_caller_and_callee_variables():
    case = _case("")
    case.steps = {
        "format": "structured-v1",
        "steps": [{
            "name": "call",
            "description": "${caller} 呼叫 ${callee}",
            "action": "call",
            "params": {"from_ua": "${caller}", "callee": "${callee}"},
        }],
    }

    steps, report = StepResolver().resolve_steps_reported(case, _device_config())

    assert report["dropped"] == []
    assert steps[0]["params"]["from_ua"] == "489997"
    assert steps[0]["params"]["to_uri"] == "sip:489998@192.0.2.10:5060"


def test_dial_tone_question_is_not_misclassified_as_call():
    step = parse_test_steps("话机A摘机，是否听到拨号音，拨号音是否正常？")[0]

    assert step.action == "off_hook"
    assert step.params == {}


@pytest.mark.parametrize("arrow", ["P1--->P2", "P1-->P2", "P1→P2"])
def test_single_terminal_arrow_is_an_executable_call(arrow):
    case = _case(arrow)

    steps, report = StepResolver().resolve_steps_reported(case, _device_config())

    assert report["dropped"] == []
    assert steps[0]["plugin"] == "SipTerminal"
    assert steps[0]["action"] == "call"
    assert steps[0]["params"]["from_ua"] == "489997"
    assert steps[0]["params"]["to_uri"] == "sip:489998@192.0.2.10:5060"


def test_p_aliases_bind_to_filled_numbers_for_call_and_terminal_actions():
    case = _case("P1注册;P1呼叫P2;P2应答;P2挂机")

    steps, report = StepResolver().resolve_steps_reported(case, _device_config())

    assert report["dropped"] == []
    assert [step["action"] for step in steps] == ["register", "call", "answer", "hangup"]
    assert steps[0]["params"]["extension"] == "489997"
    assert steps[0]["params"]["registrar"] == "192.0.2.10:5060"
    assert steps[1]["params"]["from_ua"] == "489997"
    assert steps[1]["params"]["to_uri"] == "sip:489998@192.0.2.10:5060"
    assert steps[2]["params"]["ua_id"] == "489998"
    assert steps[3]["params"]["ua_id"] == "489998"


def test_i_s_aliases_follow_case_roles_and_callee_device():
    case = _case(
        "I1注册;S2注册;I1呼叫S2;S2应答",
        precondition="接续终端：主叫 I1、被叫 S2",
        caller_device_name="I1",
        callee_device_name="S2",
    )

    steps, report = StepResolver().resolve_steps_reported(case, _device_config())

    assert report["dropped"] == []
    assert steps[0]["params"]["extension"] == "489997"
    assert steps[0]["params"]["registrar"] == "192.0.2.10:5060"
    assert steps[1]["params"]["extension"] == "489998"
    assert steps[1]["params"]["registrar"] == "192.0.2.20:5060"
    assert steps[1]["params"]["password"] == "callee-pass"
    assert steps[2]["params"]["from_ua"] == "489997"
    assert steps[2]["params"]["to_uri"] == "sip:489998@192.0.2.10:5060"
    assert steps[3]["params"]["ua_id"] == "489998"


def test_p3_binds_to_third_role_and_does_not_silently_become_b():
    case = _case(
        "C呼叫A",
        precondition="接续终端：主叫 P1、被叫 P3",
        callee_device_name="P3",
    )
    resolver = StepResolver()

    steps, report = resolver.resolve_steps_reported(case, _device_config())
    assert report["dropped"] == []
    assert steps[0]["params"]["from_ua"] == "489998"
    assert steps[0]["params"]["to_uri"] == "sip:489997@192.0.2.10:5060"

    # P3 用例没有 P2/B 的号码时，A 呼叫 B 必须显式报错，不能默认呼叫 P3。
    b_step = parse_test_steps("A呼叫B")[0]
    with pytest.raises(ValueError, match="无法解析被叫角色 B"):
        resolver.build_step_params(b_step, case, _device_config())


def test_explicit_number_wins_over_unbound_role_label():
    case = _case(
        "P1用户拨打P2用户（2002）",
        precondition="接续终端：主叫 P1、被叫 P3",
        callee_device_name="P3",
    )

    steps, report = StepResolver().resolve_steps_reported(case, _device_config())

    assert report["dropped"] == []
    assert steps[0]["params"]["from_ua"] == "489997"
    assert steps[0]["params"]["to_uri"].startswith("sip:2002@")


def test_multi_alias_enumeration_is_skipped_instead_of_first_or_self_call():
    case = _case("用户P2、P3、I1分别呼叫P1用户;P1呼叫P2")

    steps, report = StepResolver().resolve_steps_reported(case, _device_config())

    assert len(steps) == 1
    assert steps[0]["action"] == "call"
    assert report["skipped"][0]["action"] == "skipped"
    assert "多代称枚举" in report["skipped"][0]["reason"]


def test_unbound_terminal_alias_is_skipped_instead_of_raw_call_fallback():
    case = _case("P3呼叫P1;P1呼叫P2")

    steps, report = StepResolver().resolve_steps_reported(case, _device_config())

    assert len(steps) == 1
    assert steps[0]["action"] == "call"
    assert report["skipped"][0]["action"] == "skipped"
    assert "代称无法绑定" in report["skipped"][0]["reason"]


def test_ambiguous_other_user_call_is_skipped_instead_of_default_self_call():
    case = _case("其他用户呼叫P1用户，观察是否正常接续;P1呼叫P2")

    steps, report = StepResolver().resolve_steps_reported(case, _device_config())

    assert len(steps) == 1
    assert report["skipped"][0]["action"] == "skipped"
    assert "主叫不明确" in report["skipped"][0]["reason"]


def test_observation_question_is_reported_as_skipped_not_builtin_verify():
    case = _case("观察是否成功;P1呼叫P2")

    steps, report = StepResolver().resolve_steps_reported(case, _device_config())

    assert [step["action"] for step in steps] == ["call"]
    assert not any(step["plugin"] == "builtin" and step["action"] == "verify" for step in steps)
    skipped = report["skipped"][0]
    assert skipped["index"] == 1
    assert skipped["description"] == "观察是否成功"
    assert skipped["action"] == "skipped"
    assert "SKIPPED" in skipped["reason"]
    assert report["dropped"] == report["skipped"]


def test_off_hook_question_is_skipped_instead_of_passed_builtin_noop():
    case = _case("话机A摘机，是否听到拨号音，拨号音是否正常？")

    steps, report = StepResolver().resolve_steps_reported(case, _device_config())

    assert steps == []
    assert report["skipped"][0]["action"] == "skipped"
    assert "不会记录为 PASSED" in report["skipped"][0]["reason"]


def test_unknown_observation_question_is_also_explicitly_skipped():
    case = _case("B话机听筒是否没有电流声;P1呼叫P2")

    steps, report = StepResolver().resolve_steps_reported(case, _device_config())

    assert len(steps) == 1
    assert report["skipped"][0]["action"] == "skipped"
    assert report["skipped"][0]["index"] == 1


def test_question_before_action_is_skipped_but_real_targeted_call_stays_executable():
    resolver = StepResolver()
    question_only = _case("系统重启是否自动上行注册？")
    steps, report = resolver.resolve_steps_reported(question_only, _device_config())
    assert steps == []
    assert report["skipped"][0]["action"] == "skipped"

    targeted = _case("添加数图85XXX,呼叫8522，是否等5s拨出号码？")
    steps, report = resolver.resolve_steps_reported(targeted, _device_config())
    assert report["skipped"] == []
    assert steps[0]["action"] == "call"
    assert steps[0]["params"]["to_uri"].startswith("sip:8522@")


def test_explicit_expected_status_is_executable_not_observation_skip():
    case = _case("验证收到200;P1呼叫P2")

    steps, report = StepResolver().resolve_steps_reported(case, _device_config())

    assert report["skipped"] == []
    assert steps[0]["plugin"] == "builtin"
    assert steps[0]["action"] == "expect_status"
    assert steps[0]["params"]["expected_status"] == "200"


def test_explicit_structured_verify_remains_an_author_declared_action():
    case = _case("观察是否成功")
    case.steps = {
        "format": "structured-v1",
        "steps": [{"name": "verify", "action": "verify"}],
    }

    steps, report = StepResolver().resolve_steps_reported(case, _device_config())

    assert report["source"] == "structured-v1"
    assert report["skipped"] == []
    assert steps[0]["plugin"] == "builtin"
    assert steps[0]["action"] == "verify"


def test_strict_unknown_policy_does_not_reject_intentional_skips(monkeypatch):
    monkeypatch.setattr("app.engine.step_resolver._unknown_policy", lambda: "strict")
    case = _case("观察是否成功;P1呼叫P2")

    steps, report = StepResolver().resolve_steps_reported(case, _device_config())

    assert report["policy"] == "strict"
    assert report["skipped"][0]["action"] == "skipped"
    assert [step["action"] for step in steps] == ["call"]


def test_strict_unknown_policy_still_rejects_real_unknown(monkeypatch):
    monkeypatch.setattr("app.engine.step_resolver._unknown_policy", lambda: "strict")
    case = _case("通过会议功能召集A/B/C多方会议;P1呼叫P2")

    with pytest.raises(ValueError, match="无法识别为可执行动作"):
        StepResolver().resolve_steps_reported(case, _device_config())
