"""flow-v1 离线验收（对齐设计 §8.3 验收标准，去掉真机项）。

真机项（TC-SCN-001 真机一次、依赖设备）不在本文件：由 atip live/e2e 覆盖。
"""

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
from app.services.flow_graph import (
    compile_flow,
    flow_from_text,
    ir_digest,
    issues_payload,
    parse_text,
    render_text,
    sync_text,
    text_digest,
    validate_flow,
)

pytestmark = pytest.mark.unit

# 设计附录 D：TC-SCN-001 三视图示例（9 个动作 + 1 条判据）
TC_SCN_001 = """1.注册号码489999；
2.注册号码489995；
3.主叫489999摘机；
4.拨号489995；
5.等待1秒；
6.被叫489995应答；
7.双方通话30秒；
8.主叫489999挂机；
9.被叫489995挂机；
10.断言[cdr][required] 话单显示主被叫通话不少于25秒；"""


def _case() -> TestCase:
    return TestCase(
        id=1,
        case_id="TC-SCN-001",
        case_name="IP-IP 本局基本呼叫",
        module=Module.BASIC_CALL,
        case_type=CaseType.FUNCTION,
        caller_interface=InterfaceType.FXS,
        callee_interface=InterfaceType.FXS,
        protocol=ProtocolType.SIP,
        caller_number="489999",
        callee_number="489995",
        test_steps="",
        parameters={},
        status=CaseStatus.DRAFT,
    )


def test_acceptance_1_three_views_are_consistent():
    case = _case()
    flow = flow_service.save_flow(case, parse_text(TC_SCN_001, case=case))

    # NL 视图 == test_steps == 渲染文本
    assert case.test_steps == render_text(flow, case=case)
    # 列表/图共享同一 IR：节点数 = 10 动作 + start/end + 1 断言
    actions = [node for node in flow["nodes"] if node.get("type") == "action"]
    assertions = [node for node in flow["nodes"] if node.get("type") == "assertion"]
    assert len(actions) == 9 and len(assertions) == 1
    # 执行链 == 9 个编译步骤（断言走 assertions，不进 steps）
    assert len(flow["compiled"]["steps"]) == 9
    assert flow["compiled"]["evidence"]["required"]
    issues = issues_payload(validate_flow(flow, case=case, test_steps=case.test_steps))
    assert issues["blocking"] == 0


def test_acceptance_2_nl_edit_only_touches_one_node_and_is_reversible():
    case = _case()
    saved = flow_service.save_flow(case, parse_text(TC_SCN_001, case=case))
    before = {node["id"]: node.get("params") for node in saved["nodes"]}

    edited_text = TC_SCN_001.replace("双方通话30秒", "双方通话45秒")
    result = sync_text(saved, edited_text, case=case)
    assert len(result["items"]) == 1 and result["items"][0]["kind"] == "modified"
    assert result["items"][0]["confidence"] == 0.95
    touched = result["items"][0]["node_id"]
    changed = {node["id"]: node.get("params") for node in result["flow"]["nodes"]}
    changed_ids = {key for key in before if before[key] != changed.get(key)}
    assert changed_ids == {touched}

    # 撤销：回滚到上一个保存点
    flow_service.save_flow(case, result["flow"])
    restored = flow_service.revert_to(case, 0)
    assert "双方通话30秒" in render_text(restored, case=case)


def test_acceptance_3_text_import_unmapped_then_fixed_has_zero_unknown():
    case = _case()
    flow = flow_from_text(TC_SCN_001 + "\n11.顺便看一下机房；", case=case)
    unmapped = [node for node in flow["nodes"] if node.get("type") == "unmapped"]
    assert len(unmapped) == 1

    fixed_text = TC_SCN_001 + "\n11.验证；"
    fixed = sync_text(flow, fixed_text, case=case)
    assert fixed["errors"] == []
    assert not [node for node in fixed["flow"]["nodes"] if node.get("type") == "unmapped"]
    # 执行链中不存在 unknown 动作（全部映射到白名单动作）
    compiled = compile_flow(fixed["flow"])
    assert all(step["action"] for step in compiled["steps"])


def test_acceptance_4_no_required_evidence_blocks_activation():
    case = _case()
    flow = parse_text(TC_SCN_001.split("10.断言")[0], case=case)
    flow_service.save_flow(case, flow)
    with pytest.raises(flow_service.FlowStateError):
        flow_service.review_action(case, "approve")
    assert case.status != CaseStatus.ACTIVE


def test_acceptance_5_failure_can_be_located_on_node_after_expansion():
    case = _case()
    saved = flow_service.save_flow(case, parse_text(TC_SCN_001, case=case))
    wait_id = next(
        node["id"] for node in saved["nodes"]
        if node.get("action") == "wait" and node.get("params", {}).get("duration") == 30
    )
    results = [
        SimpleNamespace(step_name=f"{wait_id}", status=SimpleNamespace(value="failed"),
                        duration=30.0, error_message="RTP 无媒体", execution_id=3),
    ]
    payload = flow_service.flow_results(case, results)
    step = payload["steps"][0]
    assert step["node_id"] == wait_id
    assert step["description"]
    assert step["error_message"] == "RTP 无媒体"


def test_acceptance_6_text_projection_roundtrip_stable():
    case = _case()
    flow = flow_service.save_flow(case, parse_text(TC_SCN_001, case=case))
    text = render_text(flow, case=case)
    rebuilt = sync_text(flow, text, case=case)["flow"]
    assert text_digest(rebuilt) == text_digest(flow)
    assert render_text(rebuilt, case=case) == text
    # 结构摘要不因重新渲染而漂移（position/source 不参与）
    assert ir_digest(rebuilt) == ir_digest(flow)
