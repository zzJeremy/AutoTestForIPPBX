"""flow 断言自动派生：映射、去重、合并、编译证据与干跑不落库。"""

from __future__ import annotations

import copy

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
from app.services.flow_graph import ASSERTION_TYPES, parse_text
from app.services.flow_graph.assertions import (
    METHOD_TO_ASSERTION,
    build_assertion_nodes,
    merge_assertions_into_flow,
    skipped_methods,
)

pytestmark = pytest.mark.unit

TEXT_NO_ASSERT = """1.注册号码489999；
2.注册号码489995；
3.主叫489999摘机；
4.拨号489995；
5.被叫489995应答；
6.双方通话30秒；
7.主叫489999挂机；
8.被叫489995挂机；"""

TEXT_WITH_ASSERT = TEXT_NO_ASSERT + "\n9.断言[cdr][required] 话单显示通话不少于25秒；"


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


def _flow_case(verify_method: str, text: str = TEXT_NO_ASSERT, **overrides) -> TestCase:
    case = _case(**overrides)
    flow_service.save_flow(case, parse_text(text, case=case))
    # save_flow 会按 compiled 断言重算 verify_method；补断言测试需要先有存量验证方式。
    case.verify_method = verify_method
    return case


def test_method_mapping_covers_all_supported_assertion_types():
    # step_result 是手工/图编辑断言，没有 verify_method 映射，不参与自动派生。
    assert set(METHOD_TO_ASSERTION.values()) == set(ASSERTION_TYPES) - {"step_result"}
    assert len(METHOD_TO_ASSERTION) == 8


def test_build_assertion_nodes_maps_all_eight_methods():
    case = _case(verify_method="，".join(METHOD_TO_ASSERTION.keys()))
    nodes = build_assertion_nodes(case, existing_types=set())

    assert [node["assertion"]["type"] for node in nodes] == list(METHOD_TO_ASSERTION.values())
    ids = [node["id"] for node in nodes]
    assert len(ids) == len(set(ids))
    for node in nodes:
        assert node["assertion"]["required"] is True
        assert node["source"] == {"origin": "auto", "confidence": 0.5, "rule": "verify_method"}
        assert node["description"].endswith("（自动生成，待复核）")
        assert node["assertion"]["id"] == node["id"]


def test_build_assertion_nodes_dedupes_existing_types():
    case = _case(verify_method="SIP信令,CDR话单,RTP媒体")
    nodes = build_assertion_nodes(case, existing_types={"cdr", "sip_signal"})

    assert [node["assertion"]["type"] for node in nodes] == ["rtp"]


def test_build_assertion_nodes_avoids_existing_node_ids():
    case = _case(verify_method="CDR话单")
    nodes = build_assertion_nodes(case, existing_types=set(), existing_ids={"assert_cdr_1"})

    assert nodes[0]["id"] == "assert_cdr_2"


def test_merge_inserts_before_end_and_wires_single_chain():
    case = _case(verify_method="CDR话单")
    flow = parse_text(TEXT_NO_ASSERT, case=case)

    merged, added = merge_assertions_into_flow(copy.deepcopy(flow), case)

    assert len(added) == 1
    node = added[0]
    end = next(item for item in merged["nodes"] if item["type"] == "end")
    incoming = [edge for edge in merged["edges"] if edge["target"] == end["id"]]
    assert [edge["source"] for edge in incoming] == [node["id"]]
    assert any(edge["source"] == node["id"] and edge["target"] == end["id"] for edge in merged["edges"])
    # 节点声明顺序：新断言在 end 之前
    ids = [item["id"] for item in merged["nodes"]]
    assert ids.index(node["id"]) < ids.index(end["id"])


def test_merge_compiles_evidence_required():
    case = _case(verify_method="CDR话单")
    flow = parse_text(TEXT_NO_ASSERT, case=case)

    merged, added = merge_assertions_into_flow(copy.deepcopy(flow), case)
    prepared = flow_service.prepare_flow(case, merged, apply_auto=False)

    required = prepared["compiled"]["evidence"]["required"]
    assert [node["id"] for node in added] == required
    assert prepared["compiled"]["assertions"][0]["type"] == "cdr"


def test_merge_skips_multiple_end_nodes_safely():
    case = _case(verify_method="CDR话单")
    flow = {
        "format": "flow-v1",
        "version": 2,
        "nodes": [
            {"id": "start", "type": "start", "position": {}},
            {"id": "end", "type": "end", "position": {}},
            {"id": "end2", "type": "end", "position": {}},
        ],
        "edges": [{"id": "e1", "source": "start", "target": "end"}],
        "review_log": [],
    }

    merged, added = merge_assertions_into_flow(flow, case)

    assert added == []
    assert merged is flow
    assert not any(node.get("type") == "assertion" for node in merged["nodes"])


def test_merge_skips_end_without_incoming_edges():
    case = _case(verify_method="CDR话单")
    flow = {
        "format": "flow-v1",
        "version": 2,
        "nodes": [
            {"id": "start", "type": "start", "position": {}},
            {"id": "end", "type": "end", "position": {}},
        ],
        "edges": [],
        "review_log": [],
    }

    _, added = merge_assertions_into_flow(flow, case)
    assert added == []


def test_dry_run_does_not_mutate_case():
    case = _flow_case("CDR话单")
    steps_before = copy.deepcopy(case.steps)
    text_before = case.test_steps
    review_before = case.spec_review_status
    status_before = case.status

    result = flow_service.derive_assertions(case, apply=False)

    assert result["applied"] is False
    assert result["added_count"] == 1
    assert case.steps == steps_before
    assert case.test_steps == text_before
    assert case.spec_review_status == review_before
    assert case.status == status_before
    assert not any(node.get("type") == "assertion" for node in case.steps["nodes"])


def test_apply_commits_draft_and_verify_method():
    case = _flow_case("CDR话单")

    result = flow_service.derive_assertions(case, apply=True)

    assert result["applied"] is True
    assert any(node.get("type") == "assertion" for node in case.steps["nodes"])
    assert case.spec_review_status == "ai_draft"
    assert case.status == CaseStatus.REVIEW
    assert case.verify_method == "CDR话单"
    assert "断言[cdr][required]" in case.test_steps
    assert case.steps["compiled"]["evidence"]["required"]


def test_expected_486_uses_sip_response_code():
    case = _case(
        verify_method="SIP信令",
        expected_result="返回486 Busy Here，呼叫释放。",
        case_type=CaseType.EXCEPTION,
    )
    nodes = build_assertion_nodes(case, existing_types=set())

    assertion = nodes[0]["assertion"]
    assert assertion["require"] == {"response": ["486"]}
    assert "require_sequence" not in assertion
    assert "review_hint" not in nodes[0]


def test_negative_case_without_code_keeps_sequence_and_marks_review():
    case = _case(
        verify_method="SIP信令",
        expected_result="呼叫失败，被叫无应答。",
        case_type=CaseType.EXCEPTION,
    )
    nodes = build_assertion_nodes(case, existing_types=set())

    assertion = nodes[0]["assertion"]
    assert assertion["require_sequence"] == ["INVITE", "BYE"]
    assert nodes[0]["review_hint"]
    assert nodes[0]["review_required"] is True
    assert nodes[0]["source"]["confidence"] == 0.5


def test_unsupported_methods_are_skipped_with_reason():
    case = _case(verify_method="PBX日志,模拟线路,CDR话单")

    nodes = build_assertion_nodes(case, existing_types=set())
    skipped = skipped_methods(case)

    assert [node["assertion"]["type"] for node in nodes] == ["cdr"]
    assert {item["method"] for item in skipped} == {"PBX日志", "模拟线路"}
    assert all(item["reason"] for item in skipped)


def test_derive_requires_flow():
    case = _case(verify_method="CDR话单")
    with pytest.raises(flow_service.FlowStateError, match="没有 flow-v1"):
        flow_service.derive_assertions(case)


def test_derive_requires_verify_method():
    case = _flow_case("")
    with pytest.raises(flow_service.FlowStateError, match="验证方式"):
        flow_service.derive_assertions(case)


def test_derive_raises_when_nothing_to_add():
    case = _flow_case("CDR话单", text=TEXT_WITH_ASSERT)
    with pytest.raises(flow_service.FlowStateError, match="无需补充"):
        flow_service.derive_assertions(case)


def test_apply_preserves_unsupported_verify_methods():
    """PBX日志/模拟线路没有断言类型，补断言后不能被 _commit_flow 静默丢掉。"""
    case = _flow_case("Web网管,模拟线路")
    result = flow_service.derive_assertions(case, apply=True)

    assert result["added_count"] == 1
    methods = [item.strip() for item in str(case.verify_method).split(",") if item.strip()]
    assert "Web网管" in methods
    assert "模拟线路" in methods


def test_resaving_flow_without_assertions_keeps_verify_method():
    """没有断言节点的流程重新保存时，verify_method 不能被清空。"""
    case = _flow_case("模拟线路")
    flow_service.save_flow(case, copy.deepcopy(case.steps))
    assert case.verify_method == "模拟线路"


def test_resaving_flow_without_assertions_keeps_supported_verify_methods():
    """断言被手工删掉后也要保留 SIP信令/CDR话单，供「补断言」恢复；C8 仍阻断激活。"""
    case = _flow_case("SIP信令,CDR话单")
    flow_service.save_flow(case, copy.deepcopy(case.steps))
    assert case.verify_method == "SIP信令,CDR话单"
    result = flow_service.derive_assertions(case, apply=True)
    types = {
        node["assertion"]["type"]
        for node in case.steps["nodes"]
        if node.get("type") == "assertion"
    }
    assert result["added_count"] == 2
    assert types == {"sip_signal", "cdr"}
    assert "C8" not in {
        item["rule"] for item in flow_service.validate_only(case, case.steps)["issues"]["block"]
    }
