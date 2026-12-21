"""场景矩阵坐标进入 AI Plan/CaseSpec 的集成测试。"""

import pytest

from app.services.case_plan_service import build_case_spec, validate_plan

CASE = {
    "case_id": "TC-MATRIX-PLAN",
    "case_name": "IP用户正常呼叫",
    "module": "基本呼叫",
    "case_type": "功能测试",
    "caller_interface": "IP用户(SIP)",
    "callee_interface": "IP用户(SIP)",
    "trunk_direction": "本局",
    "protocol": "SIP",
    "caller_number": "489999",
    "callee_number": "489995",
    "test_steps": "1. 主叫拨打被叫；2. 被叫正常接听；3. 分别主叫挂机、被叫挂机。",
    "expected_result": "正常通话并释放。",
    "verify_points": "振铃、显号、RTP、CDR。",
}

PLAN = {
    "case_id": CASE["case_id"],
    "case_kind": "functional",
    "scenario_id": "call.ip_to_ip",
    "scenario_version": 1,
    "matrix": {
        "path_id": "local.ip_ip",
        "flow_ids": ["normal.caller_hangup", "normal.callee_hangup"],
        "signaling_ids": [],
        "routing_ids": [],
    },
    "slots": {
        "caller": {"number": "489999", "account": "489999"},
        "callee": {"number": "489995", "account": "489995"},
        "talk_duration": 5,
    },
    "coverage": [
        {"sentence": "1. 主叫拨打被叫", "covered_by": "step:dial"},
        {"sentence": "2. 被叫正常接听", "covered_by": "step:answer"},
        {"sentence": "3. 分别主叫挂机、被叫挂机", "covered_by": "step:hangup_caller"},
    ],
    "uncovered": [],
    "confidence": 0.95,
    "needs_review": True,
}


@pytest.mark.unit
def test_valid_matrix_plan_passes():
    assert validate_plan(PLAN, CASE) == []


@pytest.mark.unit
def test_matrix_mismatch_is_rejected():
    plan = {
        **PLAN,
        "matrix": {
            "path_id": "trunk.fxs_digital.outbound",
            "flow_ids": ["abnormal.callee_busy"],
            "signaling_ids": ["sig.digital.outbound"],
            "routing_ids": [],
        },
    }
    errors = validate_plan(plan, CASE)
    assert any("matrix_mismatch" in error for error in errors)


@pytest.mark.unit
def test_built_spec_keeps_matrix_coordinates():
    spec = build_case_spec(PLAN, CASE)
    assert spec["matrix"] == PLAN["matrix"]
    assert spec["format"] == "case-spec-v2"
