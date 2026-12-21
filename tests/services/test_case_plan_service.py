"""AI 拆分产物校验测试。"""

import pytest

from app.services.case_plan_service import build_case_spec, validate_plan

CASE = {
    "case_id": "TC-PBXSUP-006",
    "case_name": "无条件前转登记与撤销",
    "module": "补充业务",
    "case_type": "功能测试",
    "caller_interface": "IP用户(SIP)",
    "callee_interface": "IP用户(SIP)",
    "protocol": "SIP",
    "caller_number": "486035",
    "callee_number": "486034",
    "test_steps": (
        "1. 关闭无条件前转，P1拨打*57*P3#，观察提示登记失败；\n"
        "2. 开启业务，P1拨打*57*P3#登记；\n"
        "3. P2拨打P1，应转P3；\n"
        "4. P1拨打#57#撤销。"
    ),
    "expected_result": "登记成功，呼叫前转至P3，撤销后不再前转。",
    "verify_points": "INVITE 改发 P3；CDR 主被叫正确。",
}

PLAN = {
    "case_id": "TC-PBXSUP-006",
    "case_kind": "functional",
    "scenario_id": "sup.call_forward",
    "scenario_version": 1,
    "slots": {
        "a": {"number": "486035", "account": "486035"},
        "b": {"number": "486034", "account": "486034"},
        "c": {"number": "486033", "account": "486033"},
        "forward_type": "unconditional",
        "register_code": "*57*486033#",
        "cancel_code": "#57#",
    },
    "coverage": [
        {"sentence": "1. 关闭无条件前转，P1拨打*57*P3#，观察提示登记失败", "covered_by": "manual:前置配置"},
        {"sentence": "2. 开启业务，P1拨打*57*P3#登记", "covered_by": "step:enable_forward"},
        {"sentence": "3. P2拨打P1，应转P3", "covered_by": "assertion:forwarded_to_c"},
        {"sentence": "4. P1拨打#57#撤销", "covered_by": "step:disable_forward"},
    ],
    "uncovered": [],
    "confidence": 0.92,
    "needs_review": False,
}


@pytest.mark.unit
class TestValidatePlan:
    def test_valid_plan_passes(self):
        assert validate_plan(PLAN, CASE) == []

    def test_unknown_scenario_rejected(self):
        plan = {**PLAN, "scenario_id": "call.not_exists"}
        errors = validate_plan(plan, CASE)
        assert any("scenario_unknown" in error for error in errors)

    def test_missing_slot_rejected(self):
        plan = {**PLAN, "slots": {**PLAN["slots"], "c": None}}
        errors = validate_plan(plan, CASE)
        assert any("slot_missing: c" in error for error in errors)

    def test_plan_assertion_type_rejected(self):
        assertions = [
            {"id": "forwarded_to_c", "type": "unknown_type"},
            {"id": "signaling_complete", "type": "sip_signal"},
        ]
        errors = validate_plan({**PLAN, "assertions": assertions}, CASE)
        assert any("assertions[0].type 非法" in error for error in errors)

    def test_plan_assertions_must_satisfy_template_evidence(self):
        assertions = [{"id": "forwarded_to_c", "type": "sip_signal"}]
        errors = validate_plan({**PLAN, "assertions": assertions}, CASE)
        assert any("signaling_complete" in error for error in errors)

    def test_valid_plan_assertions_pass(self):
        assertions = [
            {"id": "forwarded_to_c", "type": "sip_signal"},
            {"id": "signaling_complete", "type": "sip_signal"},
            {"id": "cdr_forwarded", "type": "cdr"},
        ]
        assert validate_plan({**PLAN, "assertions": assertions}, CASE) == []

    def test_coverage_gap_rejected(self):
        plan = {**PLAN, "coverage": PLAN["coverage"][:1]}
        errors = validate_plan(plan, CASE)
        assert any("coverage_incomplete" in error for error in errors)

    def test_manual_case_requires_coverage_only(self):
        plan = {
            "case_id": CASE["case_id"],
            "case_kind": "manual",
            "slots": {},
            "coverage": [
                {"sentence": sentence, "covered_by": "manual:人工执行"}
                for sentence in [
                    "1. 关闭无条件前转，P1拨打*57*P3#，观察提示登记失败",
                    "2. 开启业务，P1拨打*57*P3#登记",
                    "3. P2拨打P1，应转P3",
                    "4. P1拨打#57#撤销",
                ]
            ],
            "uncovered": [],
            "confidence": 0.2,
            "needs_review": True,
        }
        assert validate_plan(plan, CASE) == []

    def test_capacity_text_cannot_use_functional_template(self):
        case = {
            **CASE,
            "case_type": "性能测试",
            "test_steps": "1. 呼叫2W次，呼损应小于万分之四；",
        }
        plan = {
            "case_id": case["case_id"],
            "case_kind": "functional",
            "scenario_id": "call.ip_to_ip",
            "scenario_version": 1,
            "slots": {
                "caller": {"number": "633000", "account": "7633000"},
                "callee": {"number": "633001", "account": "7633001"},
            },
            "coverage": [
                {"sentence": "1. 呼叫2W次，呼损应小于万分之四", "covered_by": "step:dial"}
            ],
            "uncovered": [],
            "confidence": 0.9,
        }
        errors = validate_plan(plan, case)
        assert any("scenario_not_applicable" in error for error in errors)
        assert any("capacity_mismatch" in error for error in errors)

    def test_build_case_spec(self):
        spec = build_case_spec(PLAN, CASE)
        assert spec["format"] == "case-spec-v2"
        assert spec["review_status"] == "ai_draft"
        assert spec["scenario_id"] == "sup.call_forward"
        assert spec["compiled"]["steps"]
        # 撤销步骤默认执行（not exists skip_cancel）
        assert any(step["action"] == "dtmf" for step in spec["compiled"]["steps"])
