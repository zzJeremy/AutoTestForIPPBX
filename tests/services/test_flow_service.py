"""flow_service：保存/编译落库、乐观锁、评审门禁、回滚、干跑、结果映射。"""

from types import SimpleNamespace

import pytest

from app.models.test_case import (
    CaseStatus,
    CaseType,
    InterfaceType,
    Module,
    ProtocolType,
    TestCase,
)
from app.services import flow_service
from app.services.flow_graph import parse_text, render_text

pytestmark = pytest.mark.unit

TEXT = """1.注册号码489999；
2.注册号码489995；
3.主叫489999摘机；
4.拨号489995；
5.被叫489995应答；
6.双方通话30秒；
7.主叫489999挂机；
8.被叫489995挂机；
9.断言[cdr][required] 话单显示通话不少于25秒；"""


def _case(**overrides) -> TestCase:
    data = dict(
        id=1,
        case_id="TC-FLOW-001",
        case_name="基本呼叫流程",
        module=Module.BASIC_CALL,
        case_type=CaseType.FUNCTION,
        caller_interface=InterfaceType.FXS,
        callee_interface=InterfaceType.FXS,
        protocol=ProtocolType.SIP,
        caller_number="489999",
        callee_number="489995",
        test_steps="1.拨号489995；",
        parameters={},
        status=CaseStatus.DRAFT,
    )
    data.update(overrides)
    return TestCase(**data)


def test_ensure_flow_imports_text_case_without_persisting():
    case = _case()
    flow, created = flow_service.ensure_flow(case)
    assert created is True
    assert flow["format"] == "flow-v1"
    assert case.steps is None  # GET 只读，不落库
    assert any(node.get("action") == "call" for node in flow["nodes"])


def test_ensure_flow_returns_read_only_graph_for_case_spec():
    spec = {
        "format": "case-spec-v2",
        "scenario_id": "call.ip_to_ip",
        "assertions": [{"id": "a1", "type": "cdr", "required": True}],
        "evidence": {"required": ["a1"]},
        "compiled": {"steps": [{"name": "dial", "action": "call", "params": {"callee": "1"}}]},
    }
    case = _case(steps=spec)
    flow, created = flow_service.ensure_flow(case)
    assert created is True and flow["read_only"] is True
    assert [node["id"] for node in flow["nodes"]] == ["start", "dial", "a1", "end"]
    with pytest.raises(flow_service.FlowStateError):
        flow_service.save_flow(case, flow)


SPEC = {
    "format": "case-spec-v2",
    "scenario_id": "call.ip_to_ip",
    "scenario_version": 3,
    "category": "call",
    "slots": {},
    "assertions": [
        {"id": "register_ok", "type": "phone_status", "require": {"registered": True}},
        {"id": "cdr_exists", "type": "cdr", "require": {"min_records": 1}},
    ],
    "evidence": {"required": ["register_ok"], "optional": ["cdr_exists"]},
    "compiled": {
        "steps": [
            {
                "name": "dial",
                "action": "call",
                "params": {"callee": "489995"},
                "description": "拨号489995",
            }
        ],
        "template_digest": "sha256:template",
    },
}


def test_derive_flow_from_case_spec_materializes_legacy_slot_placeholders():
    """旧 spec 的断言可能遗留 ${slots.*}：派生时必须用 slots 物化，避免 C11 阻断。"""
    legacy = {
        **SPEC,
        "slots": {
            "a": {"number": "489999", "account": "489999"},
            "b": {"number": "489995", "account": "489995"},
            "c": {"number": "489994", "account": "489994"},
        },
        "assertions": [
            {
                "id": "cdr_exists",
                "type": "cdr",
                "require": {
                    "caller": "${slots.b.number}",
                    "callee": "${slots.c.number}",
                    "min_records": 1,
                },
            }
        ],
        "evidence": {"required": [], "optional": ["cdr_exists"]},
    }
    case = _case(steps=legacy, status=CaseStatus.REVIEW)
    flow = flow_service.derive_flow_from_spec(case)

    node = next(item for item in flow["nodes"] if item["id"] == "cdr_exists")
    assert node["assertion"]["require"] == {
        "caller": "489995",
        "callee": "489994",
        "min_records": 1,
    }
    issues = flow_service.validate_only(case, flow)["issues"]
    assert not [item for item in issues["block"] if item["rule"] == "C11"]


def test_derive_flow_from_case_spec_inherits_assertions_and_evidence():
    case = _case(
        steps=SPEC,
        scenario_id="call.ip_to_ip",
        scenario_version=3,
        spec_review_status="approved",
        status=CaseStatus.ACTIVE,
    )
    flow = flow_service.derive_flow_from_spec(case)

    assert flow["format"] == "flow-v1"
    assert "read_only" not in flow
    assert case.steps is flow
    assert flow["derived_from"]["scenario_id"] == "call.ip_to_ip"
    assert flow["derived_from"]["scenario_version"] == 3
    assert flow["derived_from"]["template_digest"] == "sha256:template"
    assert flow["snapshot"]["imported_from"] == "case-spec-v2"
    # scenario_id/version 列保留作溯源，但 steps 已切换为 flow-v1
    assert case.scenario_id == "call.ip_to_ip"
    assert case.scenario_version == 3

    assertions = {item["id"]: item for item in flow["compiled"]["assertions"]}
    assert assertions["register_ok"]["required"] is True
    assert assertions["cdr_exists"]["required"] is False
    assert flow["compiled"]["evidence"] == {
        "required": ["register_ok"],
        "optional": ["cdr_exists"],
    }

    assert case.spec_review_status == "ai_draft"
    assert case.status == CaseStatus.REVIEW
    assert case.verify_method == "话机状态,CDR话单"
    assert case.test_steps == render_text(flow, case=case)
    assert "断言[phone_status][required]" in case.test_steps
    assert "断言[cdr][optional]" in case.test_steps

    # 派生后可正常保存/校验，不再被 case-spec 只读门禁拦截
    assert flow_service.save_flow(case, flow)["format"] == "flow-v1"
    assert flow_service.validate_only(case, flow)["issues"]["blocking"] == 0
    reloaded, created = flow_service.ensure_flow(case)
    assert created is False and not reloaded.get("read_only")


def test_derive_flow_from_case_spec_requires_case_spec():
    case = _case()
    with pytest.raises(flow_service.FlowStateError, match="不是 case-spec-v2"):
        flow_service.derive_flow_from_spec(case)

    flow_service.save_flow(case, parse_text(TEXT, case=case))
    with pytest.raises(flow_service.FlowStateError, match="已经是 flow-v1"):
        flow_service.derive_flow_from_spec(case)


def test_derive_flow_from_case_spec_rejects_capacity_template():
    case = _case(steps={**SPEC, "category": "capacity"})
    with pytest.raises(flow_service.FlowStateError, match="capacity"):
        flow_service.derive_flow_from_spec(case)


def test_save_flow_compiles_and_writes_text_and_review_state():
    case = _case()
    flow = parse_text(TEXT, case=case)
    saved = flow_service.save_flow(case, flow)

    assert case.steps["format"] == "flow-v1"
    assert case.test_steps == render_text(saved, case=case)
    assert saved["compiled"]["steps"]
    assert saved["compiled"]["step_map"]
    assert saved["compiled"]["evidence"]["required"]
    assert case.spec_review_status == "ai_draft"
    assert case.status == CaseStatus.REVIEW
    assert case.verify_method == "CDR话单"


def test_save_flow_is_optimistic_locked():
    case = _case()
    saved = flow_service.save_flow(case, parse_text(TEXT, case=case))
    digest = saved["compiled"]["ir_digest"]
    flow_service.save_flow(case, parse_text(TEXT, case=case), base_digest=digest)
    with pytest.raises(flow_service.FlowConflictError):
        flow_service.save_flow(case, parse_text(TEXT, case=case), base_digest="sha256:stale")


def test_save_flow_history_and_revert():
    case = _case()
    first = flow_service.save_flow(case, parse_text(TEXT, case=case))
    edited = parse_text(TEXT.replace("双方通话30秒", "双方通话45秒"), case=case)
    flow_service.save_flow(case, edited)
    assert len(case.steps["history"]) == 1

    restored = flow_service.revert_to(case, 0)
    wait = next(node for node in restored["nodes"] if node.get("action") == "wait" and node.get("phase") == "talk")
    assert wait["params"]["duration"] == 30
    assert case.test_steps == render_text(restored, case=case)
    assert first["compiled"]["ir_digest"] != ""


def test_review_requires_clean_gate_then_activates():
    case = _case()
    no_assertion = parse_text(TEXT.split("9.断言")[0], case=case)
    flow_service.save_flow(case, no_assertion)
    flow_service.review_action(case, "submit")
    with pytest.raises(flow_service.FlowStateError) as excinfo:
        flow_service.review_action(case, "approve")
    assert "阻断" in str(excinfo.value)

    flow_service.save_flow(case, parse_text(TEXT, case=case))
    flow_service.review_action(case, "submit")
    result = flow_service.review_action(case, "approve", note="通过", by="tester")
    assert result["status"] == "已激活"
    assert case.spec_review_status == "approved"
    assert case.status == CaseStatus.ACTIVE
    assert case.steps["review_log"][-1]["action"] == "approve"


def test_review_reject_marks_invalid():
    case = _case()
    flow_service.save_flow(case, parse_text(TEXT, case=case))
    flow_service.review_action(case, "reject", note="句子不清晰")
    assert case.spec_review_status == "invalid"
    assert case.status == CaseStatus.REVIEW


def test_sync_and_apply_sync_updates_only_edited_node():
    case = _case()
    flow_service.save_flow(case, parse_text(TEXT, case=case))
    preview = flow_service.sync_text_only(case, TEXT.replace("双方通话30秒", "双方通话60秒"))
    assert preview["errors"] == []
    assert preview["summary"]["modified"] == 1
    assert preview["summary"]["added"] == 0
    assert case.test_steps != preview["text"]  # 预览不落库

    applied = flow_service.apply_sync(case, TEXT.replace("双方通话30秒", "双方通话60秒"))
    assert applied["errors"] == []
    assert "双方通话60秒" in case.test_steps
    assert "双方通话30秒" not in case.test_steps


def test_validate_only_and_preview_do_not_persist():
    case = _case()
    flow = parse_text(TEXT, case=case)
    before = case.test_steps
    result = flow_service.validate_only(case, flow)
    assert "issues" in result and case.test_steps == before

    preview = flow_service.preview_dry_run(case, flow)
    assert preview["text"] == render_text(result["flow"], case=case)
    assert case.test_steps == before
    assert preview["steps"]
    assert {"name", "description", "action", "params"} <= set(preview["steps"][0])


def test_flow_results_map_expanded_step_names_to_nodes():
    case = _case()
    saved = flow_service.save_flow(case, parse_text(TEXT, case=case))
    call_id = next(node["id"] for node in saved["nodes"] if node.get("action") == "call")
    results = [
        SimpleNamespace(step_name=f"{call_id}_2", status=SimpleNamespace(value="passed"),
                        duration=1.0, error_message=None, execution_id=9),
        SimpleNamespace(step_name="step_99_unresolved", status=SimpleNamespace(value="skipped"),
                        duration=0, error_message="未识别", execution_id=9),
    ]
    payload = flow_service.flow_results(case, results)
    assert payload["execution_id"] == 9
    assert payload["steps"][0]["node_id"] == call_id
    assert payload["steps"][0]["status"] == "passed"


def test_rule_suggestion_prepare_returns_compiled_flow():
    case = _case()
    flow = parse_text("1.呼叫489995；", case=case)
    prepared = flow_service.apply_rule_suggestion(
        case, flow, {"action": "hangup", "params": {"ua_id": "489999"}}
    )
    assert prepared["compiled"]["steps"]
    assert any(node.get("action") == "hangup" for node in prepared["nodes"])


def test_flow_results_map_by_description_with_repeats():
    """执行器写的是 description；重复描述按编译顺序消费，仍能定位到节点。"""
    case = _case()
    flow_service.save_flow(case, parse_text(TEXT, case=case))
    results = [
        SimpleNamespace(step_name="注册号码489999", status=SimpleNamespace(value="passed"),
                        duration=0.1, error_message=None, execution_id=11),
        SimpleNamespace(step_name="双方通话30秒（第1次/共2次）", status=SimpleNamespace(value="failed"),
                        duration=30.0, error_message="RTP 无媒体", execution_id=11),
        SimpleNamespace(step_name="双方通话30秒（第2次/共2次）", status=SimpleNamespace(value="passed"),
                        duration=30.0, error_message=None, execution_id=11),
        SimpleNamespace(step_name="test_complete", status=SimpleNamespace(value="passed"),
                        duration=1.0, error_message=None, execution_id=11),
    ]
    payload = flow_service.flow_results(case, results)
    assert payload["steps"][0]["node_id"] == "register_1"
    assert payload["steps"][1]["node_id"] == "wait_1"
    assert payload["steps"][1]["error_message"] == "RTP 无媒体"
    assert payload["steps"][2]["node_id"] == "wait_1"
    assert payload["steps"][3]["node_id"] is None


def _spec_case() -> TestCase:
    spec = {
        "format": "case-spec-v2",
        "scenario_id": "call.ip_to_ip",
        "scenario_version": 1,
        "category": "call",
        "slots": {},
        "assertions": [
            {"id": "register_ok", "type": "phone_status", "require": {"registered": True}},
            {"id": "cdr_exists", "type": "cdr", "require": {"min_records": 1}},
        ],
        "evidence": {"required": ["register_ok"], "optional": ["cdr_exists"]},
        "compiled": {
            "steps": [
                {"name": "dial", "action": "call", "params": {"callee": "489995"},
                 "description": "呼叫489995"},
                {"name": "talk", "action": "wait", "params": {"duration": 5},
                 "description": "双方通话5秒"},
            ]
        },
    }
    return _case(steps=spec, test_steps="1.拨号489995；2.双方通话5秒。")


def test_derive_flow_from_spec_keeps_evidence_levels_and_enters_review():
    case = _spec_case()
    flow = flow_service.derive_flow_from_spec(case)
    assert flow["format"] == "flow-v1"
    assert flow.get("read_only") is None
    assert case.spec_review_status == "ai_draft"
    assert case.status == CaseStatus.REVIEW
    assert flow["derived_from"]["scenario_id"] == "call.ip_to_ip"
    assert flow["compiled"]["evidence"] == {
        "required": ["register_ok"], "optional": ["cdr_exists"],
    }
    required = {a["id"]: a.get("required") for a in flow["compiled"]["assertions"]}
    assert required == {"register_ok": True, "cdr_exists": False}
    assert case.test_steps == render_text(flow, case=case)


def test_derive_flow_rejects_non_spec_and_capacity():
    with pytest.raises(flow_service.FlowStateError):
        flow_service.derive_flow_from_spec(_case(steps=None, test_steps="1.拨号1；"))

    capacity = _spec_case()
    capacity.steps["category"] = "capacity"
    with pytest.raises(flow_service.FlowStateError):
        flow_service.derive_flow_from_spec(capacity)

    already = _case()
    flow_service.save_flow(already, parse_text(TEXT, case=already))
    with pytest.raises(flow_service.FlowStateError):
        flow_service.derive_flow_from_spec(already)
