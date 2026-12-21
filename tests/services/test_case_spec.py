"""case-spec-v2 编译、校验与解析测试。"""

import pytest

from app.engine.step_resolver import StepResolver
from app.models.test_case import CaseType, Module, TestCase
from app.scenario_templates import CATALOG
from app.services.case_spec_service import (
    CASE_SPEC_FORMAT,
    SpecValidationError,
    compile_spec,
    spec_steps,
    validate_spec,
)

SLOTS = {
    "caller": {"number": "633000", "account": "7633000"},
    "callee": {"number": "633001", "account": "7633001"},
}


@pytest.mark.unit
class TestCompileSpec:
    def test_compile_ip_call_uses_account_and_number_correctly(self):
        spec = compile_spec("call.ip_to_ip", SLOTS)
        assert spec["format"] == CASE_SPEC_FORMAT
        assert spec["scenario_id"] == "call.ip_to_ip"
        assert spec["scenario_version"] == 1
        assert len(spec["compiled"]["steps"]) == 9

        steps = spec["compiled"]["steps"]
        # 注册用账号，呼叫用号码（项目强制规范）
        assert steps[0]["params"]["extension"] == "7633000"
        assert steps[3]["params"]["from_ua"] == "633000"
        assert steps[3]["params"]["callee"] == "633001"
        assert steps[6]["params"]["duration"] == "5"

    def test_default_slot_applied(self):
        spec = compile_spec("call.ip_to_ip", SLOTS)
        assert spec["slots"]["talk_duration"] == 5

    def test_compiled_snapshot_is_deterministic(self):
        first = compile_spec("call.ip_to_ip", SLOTS)
        second = compile_spec("call.ip_to_ip", SLOTS)
        assert first["compiled"]["template_digest"] == second["compiled"]["template_digest"]
        assert first["compiled"]["steps"] == second["compiled"]["steps"]

    def test_unknown_scenario_raises(self):
        with pytest.raises(KeyError):
            compile_spec("call.not_exists", SLOTS)

    def test_unresolved_variable_raises(self):
        with pytest.raises(SpecValidationError):
            compile_spec("call.ip_to_ip", {"caller": SLOTS["caller"]})

    def test_unresolved_assertion_variable_raises(self):
        with pytest.raises(SpecValidationError, match="断言存在未解析变量"):
            compile_spec(
                "call.ip_to_ip",
                SLOTS,
                assertions=[
                    {
                        "id": "cdr_exists",
                        "type": "cdr",
                        "require": {"caller": "${slots.missing.number}", "min_records": 1},
                    }
                ],
            )

    def test_spec_steps_rebuilds_when_snapshot_missing(self):
        spec = compile_spec("call.ip_to_ip", SLOTS)
        spec.pop("compiled")
        assert len(spec_steps(spec)) == 9


@pytest.mark.unit
class TestValidateSpec:
    def test_valid_ip_call(self):
        template = CATALOG.get("call.ip_to_ip")
        errors = validate_spec(
            template,
            SLOTS,
            module="基本呼叫",
            caller_interface="IP用户(SIP)",
            callee_interface="IP用户(SIP)",
        )
        assert errors == []

    def test_interface_mismatch_rejected(self):
        template = CATALOG.get("call.ip_to_ip")
        errors = validate_spec(
            template,
            SLOTS,
            module="基本呼叫",
            caller_interface="FXS模拟用户",
            callee_interface="IP用户(SIP)",
        )
        assert any("scenario_not_applicable" in error for error in errors)

    def test_case_type_excluded(self):
        template = CATALOG.get("call.ip_to_ip")
        errors = validate_spec(template, SLOTS, module="基本呼叫", case_type="性能测试")
        assert any("scenario_not_applicable" in error for error in errors)

    def test_missing_required_slot(self):
        template = CATALOG.get("call.ip_to_ip")
        errors = validate_spec(template, {"caller": SLOTS["caller"]}, module="基本呼叫")
        assert any("slot_missing: callee" in error for error in errors)

    def test_invalid_actor_number(self):
        template = CATALOG.get("call.ip_to_ip")
        slots = {**SLOTS, "caller": {"number": "abc", "account": "7633000"}}
        errors = validate_spec(template, slots, module="基本呼叫")
        assert any("slot_invalid: caller.number" in error for error in errors)

    def test_capacity_text_rejected_for_functional_template(self):
        template = CATALOG.get("call.ip_to_ip")
        errors = validate_spec(template, SLOTS, module="基本呼叫", text="呼叫2W次，呼损小于万分之四")
        assert any("capacity_mismatch" in error for error in errors)


@pytest.mark.unit
class TestResolveCaseSpec:
    def _case(self, spec) -> TestCase:
        return TestCase(
            id=1,
            case_id="TC-PBXCALL-011",
            case_name="IP-IP 基本呼叫",
            module=Module.BASIC_CALL,
            case_type=CaseType.FUNCTION,
            caller_number="633000",
            callee_number="633001",
            steps=spec,
        )

    def test_resolve_uses_compiled_snapshot(self):
        spec = compile_spec("call.ip_to_ip", SLOTS)
        case = self._case(spec)
        steps, report = StepResolver().resolve_steps_reported(
            case, {"registrar": "127.0.0.1:5060"}
        )
        assert report["source"] == CASE_SPEC_FORMAT
        assert [step["action"] for step in steps] == [
            "register",
            "register",
            "off_hook",
            "call",
            "wait",
            "answer",
            "wait",
            "hangup",
            "hangup",
        ]

    def test_resolve_rebuilds_when_snapshot_missing(self):
        spec = compile_spec("call.ip_to_ip", SLOTS)
        spec.pop("compiled")
        case = self._case(spec)
        steps, report = StepResolver().resolve_steps_reported(
            case, {"registrar": "127.0.0.1:5060"}
        )
        assert report["source"] == CASE_SPEC_FORMAT
        assert len(steps) == 9

    def test_capacity_case_spec_is_not_blocked_by_capacity_guard(self):
        # 容量场景（P1 才会有真实模板）不应被 is_capacity_case 整体阻断；
        # 这里用功能模板构造 spec 只为验证分支优先级。
        spec = compile_spec("call.ip_to_ip", SLOTS)
        case = self._case(spec)
        case.case_type = CaseType.PERFORMANCE
        case.test_steps = "1. 呼叫2W次，呼损小于万分之四；"
        steps, report = StepResolver().resolve_steps_reported(
            case, {"registrar": "127.0.0.1:5060"}
        )
        assert report["source"] == CASE_SPEC_FORMAT
        assert steps
