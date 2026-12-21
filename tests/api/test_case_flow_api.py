"""flow-v1 API：读取/保存/校验/同步/评审/回滚/渲染/结果映射。"""

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from app.api.routers import case_flow
from app.api.schemas import (
    FlowApplyRulesRequest,
    FlowRenderRequest,
    FlowRevertRequest,
    FlowReviewRequest,
    FlowSaveRequest,
    FlowTextSyncRequest,
    FlowValidateRequest,
)
from app.models.test_case import (
    CaseStatus,
    CaseType,
    InterfaceType,
    Module,
    ProtocolType,
    TestCase,
)
from app.services.flow_graph import parse_text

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


def _case() -> TestCase:
    return TestCase(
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


def _spec_case() -> TestCase:
    case = _case()
    case.steps = {
        "format": "case-spec-v2",
        "scenario_id": "call.ip_to_ip",
        "scenario_version": 2,
        "category": "call",
        "assertions": [{"id": "cdr_exists", "type": "cdr", "require": {"min_records": 1}}],
        "evidence": {"required": ["cdr_exists"], "optional": []},
        "compiled": {
            "steps": [
                {
                    "name": "dial",
                    "action": "call",
                    "params": {"callee": "489995"},
                    "description": "拨号489995",
                }
            ],
            "template_digest": "sha256:api-template",
        },
    }
    case.scenario_id = "call.ip_to_ip"
    case.scenario_version = 2
    return case


def _repos(case=None):
    repos = MagicMock()
    repos.test_case.get = AsyncMock(return_value=case or _case())
    repos.session.commit = AsyncMock()
    repos.test_result.latest_for_case = AsyncMock(return_value=[])
    return repos


async def test_get_flow_returns_imported_preview_without_commit():
    repos = _repos()
    resp = await case_flow.get_flow(1, repos)
    assert resp.success
    assert resp.data["flow"]["format"] == "flow-v1"
    assert resp.data["flow_created"] is True
    assert resp.data["stats"]["nodes"] >= 2
    assert "issues" in resp.data and "rules" in resp.data
    repos.session.commit.assert_not_awaited()


async def test_get_flow_404():
    repos = _repos(case=None)
    repos.test_case.get = AsyncMock(return_value=None)
    with pytest.raises(HTTPException) as excinfo:
        await case_flow.get_flow(999, repos)
    assert excinfo.value.status_code == 404


async def test_derive_flow_from_case_spec_persists_editable_flow():
    repos = _repos(_spec_case())
    resp = await case_flow.derive_flow_endpoint(1, repos)

    assert resp.success and resp.data["derived"] is True
    assert resp.data["flow"]["format"] == "flow-v1"
    assert resp.data["read_only"] is False
    assert resp.data["derived_from"]["scenario_id"] == "call.ip_to_ip"
    assert resp.data["issues"]["blocking"] == 0
    case = repos.test_case.get.return_value
    assert case.steps["format"] == "flow-v1"
    assert case.spec_review_status == "ai_draft"
    assert case.status == CaseStatus.REVIEW
    repos.session.commit.assert_awaited_once()


async def test_derive_flow_conflict_for_non_spec_case():
    repos = _repos()
    with pytest.raises(HTTPException) as excinfo:
        await case_flow.derive_flow_endpoint(1, repos)
    assert excinfo.value.status_code == 409
    repos.session.commit.assert_not_awaited()


async def test_put_flow_saves_draft_and_returns_issues():
    repos = _repos()
    case = repos.test_case.get.return_value
    flow = parse_text(TEXT, case=case)
    resp = await case_flow.put_flow(1, FlowSaveRequest(flow=flow), repos)
    assert resp.success and resp.data["saved"] is True
    assert resp.data["flow"]["compiled"]["steps"]
    assert resp.data["text"] == case.test_steps
    repos.session.commit.assert_awaited_once()


async def test_put_flow_conflict_maps_to_409():
    repos = _repos()
    case = repos.test_case.get.return_value
    flow = parse_text(TEXT, case=case)
    await case_flow.put_flow(1, FlowSaveRequest(flow=flow), repos)
    with pytest.raises(HTTPException) as excinfo:
        await case_flow.put_flow(
            1, FlowSaveRequest(flow=flow, base_digest="sha256:stale"), repos
        )
    assert excinfo.value.status_code == 409


async def test_validate_endpoint_does_not_commit():
    repos = _repos()
    case = repos.test_case.get.return_value
    flow = parse_text(TEXT, case=case)
    resp = await case_flow.validate_flow_endpoint(1, FlowValidateRequest(flow=flow), repos)
    assert resp.success
    assert resp.data["issues"]["blocking"] == 0
    repos.session.commit.assert_not_awaited()


async def test_preview_endpoint_lists_steps():
    repos = _repos()
    case = repos.test_case.get.return_value
    flow = parse_text(TEXT, case=case)
    resp = await case_flow.preview_flow_endpoint(1, FlowValidateRequest(flow=flow), repos)
    assert resp.success
    assert resp.data["steps"]
    assert resp.data["steps"][0]["name"]


async def test_sync_text_and_apply_sync():
    repos = _repos()
    case = repos.test_case.get.return_value
    flow = parse_text(TEXT, case=case)
    await case_flow.put_flow(1, FlowSaveRequest(flow=flow), repos)

    new_text = TEXT.replace("双方通话30秒", "双方通话45秒")
    preview = await case_flow.sync_text_endpoint(1, FlowTextSyncRequest(text=new_text), repos)
    assert preview.success
    assert preview.data["summary"]["modified"] == 1
    assert "双方通话30秒" in case.test_steps  # 预览未落库

    applied = await case_flow.apply_sync_endpoint(1, FlowTextSyncRequest(text=new_text), repos)
    assert applied.success
    assert "双方通话45秒" in case.test_steps


async def test_sync_text_rejected_for_branch_flow_returns_success_false():
    repos = _repos()
    case = repos.test_case.get.return_value
    flow = parse_text(TEXT, case=case)
    flow["nodes"].insert(1, {
        "id": "cond", "type": "condition", "expr": "a == 1", "scope": "static",
        "description": "如果 a == 1 则执行后续分支",
    })
    flow["edges"] = [
        {"id": "e0", "source": "start", "target": "cond"},
        {"id": "e1", "source": "cond", "target": "register_1", "sourceHandle": "true"},
        {"id": "e2", "source": "cond", "target": "hangup_2", "sourceHandle": "false"},
    ] + [
        {"id": f"x{i}", "source": a, "target": b}
        for i, (a, b) in enumerate([
            ("register_1", "register_2"), ("register_2", "off_hook_1"),
            ("off_hook_1", "call_1"), ("call_1", "wait_1"), ("wait_1", "answer_1"),
            ("answer_1", "wait_2"), ("wait_2", "hangup_1"), ("hangup_1", "hangup_2"),
            ("hangup_2", "assertion_1"), ("assertion_1", "end"),
        ])
    ]
    await case_flow.put_flow(1, FlowSaveRequest(flow=flow), repos)
    resp = await case_flow.sync_text_endpoint(1, FlowTextSyncRequest(text=TEXT + "\n10.验证；"), repos)
    assert resp.success is False
    assert resp.data["errors"]


async def test_review_approve_and_reject():
    repos = _repos()
    case = repos.test_case.get.return_value
    flow = parse_text(TEXT, case=case)
    await case_flow.put_flow(1, FlowSaveRequest(flow=flow), repos)

    submitted = await case_flow.review_endpoint(1, FlowReviewRequest(action="submit"), repos)
    assert submitted.data["spec_review_status"] == "confirmed"

    approved = await case_flow.review_endpoint(
        1, FlowReviewRequest(action="approve", note="OK", by="qa"), repos
    )
    assert approved.data["status"] == "已激活"
    assert case.spec_review_status == "approved"


async def test_review_approve_blocked_without_assertion():
    repos = _repos()
    case = repos.test_case.get.return_value
    flow = parse_text(TEXT.split("9.断言")[0], case=case)
    await case_flow.put_flow(1, FlowSaveRequest(flow=flow), repos)
    with pytest.raises(HTTPException) as excinfo:
        await case_flow.review_endpoint(1, FlowReviewRequest(action="approve"), repos)
    assert excinfo.value.status_code == 409


async def test_revert_returns_previous_version():
    repos = _repos()
    case = repos.test_case.get.return_value
    await case_flow.put_flow(1, FlowSaveRequest(flow=parse_text(TEXT, case=case)), repos)
    edited = parse_text(TEXT.replace("双方通话30秒", "双方通话60秒"), case=case)
    await case_flow.put_flow(1, FlowSaveRequest(flow=edited), repos)

    resp = await case_flow.revert_endpoint(1, FlowRevertRequest(index=0), repos)
    assert resp.success
    assert "双方通话30秒" in case.test_steps
    repos.session.commit.assert_awaited()


async def test_render_and_apply_rules():
    repos = _repos()
    case = repos.test_case.get.return_value
    flow = parse_text(TEXT, case=case)
    rendered = await case_flow.render_endpoint(1, FlowRenderRequest(flow=flow), repos)
    assert "注册号码489999" in rendered.data["text"]

    rules = await case_flow.apply_rules_endpoint(
        1,
        FlowApplyRulesRequest(
            flow=parse_text("1.注册；\n2.呼叫489995；", case=case),
            suggestion={"action": "hangup", "params": {"ua_id": "489999"}},
        ),
        repos,
    )
    assert rules.success
    assert any(node.get("action") == "hangup" for node in rules.data["flow"]["nodes"])


async def test_flow_results_endpoint_maps_steps():
    case = _case()
    repos = _repos(case)
    from types import SimpleNamespace

    repos.test_result.latest_for_case = AsyncMock(return_value=[
        SimpleNamespace(
            step_name="call_1", status=SimpleNamespace(value="passed"),
            duration=0.5, error_message=None, execution_id=7,
        )
    ])
    # 保存一个 flow，让 step_map 存在
    await case_flow.put_flow(1, FlowSaveRequest(flow=parse_text(TEXT, case=case)), repos)
    resp = await case_flow.flow_results_endpoint(1, repos)
    assert resp.data["execution_id"] == 7
    assert resp.data["steps"][0]["node_id"] == "call_1"
