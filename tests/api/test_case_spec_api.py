"""case-spec-v2 API：预览、应用、审批、读取与激活门禁。"""

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from app.api.routers import case_crud, case_spec
from app.api.schemas import TestCaseUpdate
from app.models.test_case import (
    CaseStatus,
    CaseType,
    InterfaceType,
    Module,
    ProtocolType,
    TestCase,
)
from app.services.case_plan_service import case_spec_activation_blocked

pytestmark = pytest.mark.unit


def _case():
    return TestCase(
        id=1,
        case_id="TC-SPEC-001",
        case_name="IP-IP 基本呼叫",
        module=Module.BASIC_CALL,
        case_type=CaseType.FUNCTION,
        caller_interface=InterfaceType.IP_SIP,
        callee_interface=InterfaceType.IP_SIP,
        protocol=ProtocolType.SIP,
        caller_number="633001",
        callee_number="633002",
        test_steps="1. 主叫注册并呼叫被叫；2. 被叫应答后通话并挂机。",
        expected_result="呼叫接通，双方正常释放。",
        verify_points="SIP 序列完整，CDR 生成。",
        status=CaseStatus.DRAFT,
    )


def _plan():
    return {
        "case_id": "TC-SPEC-001",
        "case_kind": "functional",
        "scenario_id": "call.ip_to_ip",
        "scenario_version": 1,
        "slots": {
            "caller": {"number": "633001", "account": "633001"},
            "callee": {"number": "633002", "account": "633002"},
            "talk_duration": 3,
        },
        "coverage": [
            {"sentence": "1. 主叫注册并呼叫被叫", "covered_by": "step:dial"},
            {"sentence": "2. 被叫应答后通话并挂机", "covered_by": "step:answer"},
        ],
        "uncovered": [],
        "confidence": 0.9,
        "needs_review": False,
    }


def _repos(case=None):
    repos = MagicMock()
    repos.test_case.get = AsyncMock(return_value=case)
    repos.session.commit = AsyncMock()
    return repos


async def test_templates_include_slot_definitions():
    resp = await case_spec.list_scenario_templates()
    by_id = {item["id"]: item for item in resp.data}
    assert "call.ip_to_ip" in by_id
    assert by_id["call.ip_to_ip"]["slots"][0]["kind"] == "actor"


async def test_plan_preview_does_not_mutate_case():
    case = _case()
    resp = await case_spec.preview_case_plan(
        1, case_spec.CasePlanRequest(plan=_plan()), _repos(case)
    )
    assert resp.success is True
    assert resp.data["valid"] is True
    assert resp.data["spec"]["format"] == "case-spec-v2"
    assert case.steps is None
    assert case.status == CaseStatus.DRAFT


async def test_plan_apply_then_approve_activates_case():
    case = _case()
    repos = _repos(case)
    applied = await case_spec.apply_case_plan(
        1, case_spec.CasePlanRequest(plan=_plan()), repos
    )
    assert applied.success is True
    assert case.spec_review_status == "ai_draft"
    assert case.status == CaseStatus.REVIEW
    assert case.verify_method == "话机状态,SIP信令,CDR话单"
    repos.session.commit.assert_awaited_once()

    approved = await case_spec.approve_case_plan(
        1, case_spec.CaseSpecApproveRequest(note="人工复核通过"), repos
    )
    assert approved.success is True
    assert case.spec_review_status == "approved"
    assert case.status == CaseStatus.ACTIVE
    assert case.steps["review_status"] == "approved"


async def test_plan_apply_rejects_invalid_plan_without_commit():
    case = _case()
    repos = _repos(case)
    plan = _plan()
    plan["slots"]["caller"] = None
    resp = await case_spec.apply_case_plan(
        1, case_spec.CasePlanRequest(plan=plan), repos
    )
    assert resp.success is False
    assert any("slot_missing: caller" in error for error in resp.data["errors"])
    assert case.steps is None
    repos.session.commit.assert_not_awaited()


async def test_spec_read_and_preview():
    case = _case()
    await case_spec.apply_case_plan(1, case_spec.CasePlanRequest(plan=_plan()), _repos(case))

    read = await case_spec.get_case_spec(1, _repos(case))
    assert read.data["scenario_id"] == "call.ip_to_ip"
    assert read.data["template"]["id"] == "call.ip_to_ip"

    preview = await case_spec.preview_case_spec_endpoint(
        1,
        case_spec.CaseSpecPreviewRequest(
            slots={**case.steps["slots"], "talk_duration": 8}
        ),
        _repos(case),
    )
    assert preview.success is True
    talk = next(
        step for step in preview.data["spec"]["compiled"]["steps"]
        if step["name"] == "talk"
    )
    assert talk["params"]["duration"] == "8"
    assert case.steps["slots"]["talk_duration"] == 3


async def test_spec_read_rejects_non_spec_case():
    with pytest.raises(HTTPException) as exc:
        await case_spec.get_case_spec(1, _repos(_case()))
    assert exc.value.status_code == 404


async def test_approve_rejects_non_spec_case():
    with pytest.raises(HTTPException) as exc:
        await case_spec.approve_case_plan(
            1, case_spec.CaseSpecApproveRequest(), _repos(_case())
        )
    assert exc.value.status_code == 409


def test_case_spec_activation_requires_approval():
    case = _case()
    assert case_spec_activation_blocked(case, CaseStatus.ACTIVE) is False
    case.steps = {"format": "case-spec-v2"}
    case.spec_review_status = "ai_draft"
    assert case_spec_activation_blocked(case, CaseStatus.ACTIVE) is True
    case.spec_review_status = "approved"
    assert case_spec_activation_blocked(case, CaseStatus.ACTIVE) is False


async def test_update_case_rejects_activating_unapproved_spec():
    case = _case()
    case.steps = {"format": "case-spec-v2"}
    case.spec_review_status = "ai_draft"
    case.status = CaseStatus.REVIEW
    repos = _repos(case)
    repos.test_case.update = AsyncMock()

    with pytest.raises(HTTPException) as exc:
        await case_crud.update_case(
            1, TestCaseUpdate(status=CaseStatus.ACTIVE.value), repos
        )
    assert exc.value.status_code == 409
    repos.test_case.update.assert_not_awaited()


async def test_update_case_rejects_structured_steps_overwriting_spec():
    case = _case()
    case.steps = {"format": "case-spec-v2"}
    case.spec_review_status = "approved"
    repos = _repos(case)
    repos.test_case.update = AsyncMock()

    with pytest.raises(HTTPException) as exc:
        await case_crud.update_case(1, TestCaseUpdate(steps_structured=[]), repos)
    assert exc.value.status_code == 409
    repos.test_case.update.assert_not_awaited()


async def test_batch_activate_rejects_unapproved_specs():
    case = _case()
    case.steps = {"format": "case-spec-v2"}
    case.spec_review_status = "ai_draft"
    repos = _repos(case)
    repos.test_case.list_by_ids = AsyncMock(return_value=[case])
    repos.test_case.batch_update_status = AsyncMock()

    resp = await case_crud.batch_update_status(
        [1], CaseStatus.ACTIVE.value, repos
    )
    assert resp.success is False
    assert resp.data["blocked_case_ids"] == ["TC-SPEC-001"]
    repos.test_case.batch_update_status.assert_not_awaited()


async def test_spec_apply_updates_slot_and_recompiles_without_reauthoring_coverage():
    case = _case()
    repos = _repos(case)
    await case_spec.apply_case_plan(1, case_spec.CasePlanRequest(plan=_plan()), repos)
    old_coverage_sentences = [item["sentence"] for item in case.steps["coverage"]]

    # 用户只改了文本里的通话时长（句子数不变），再改槽位并应用
    case.test_steps = "1. 主叫注册并呼叫被叫；2. 被叫应答后通话 30 秒并挂机。"
    resp = await case_spec.apply_case_spec(
        1,
        case_spec.CaseSpecPreviewRequest(slots={**case.steps["slots"], "talk_duration": 30}),
        repos,
    )

    assert resp.success is True
    assert case.steps["slots"]["talk_duration"] == 30
    talk = next(
        step for step in case.steps["compiled"]["steps"] if step["name"] == "talk"
    )
    assert talk["params"]["duration"] == "30"
    assert talk["description"] == "双方通话 30 秒"
    assert case.spec_review_status == "ai_draft"
    assert case.status == CaseStatus.REVIEW
    assert case.steps["review_status"] == "ai_draft"
    assert case.steps["needs_review"] is True
    # coverage 句子按序对齐到新原文，covered_by 审计链保留
    assert [item["sentence"] for item in case.steps["coverage"]] == [
        "1. 主叫注册并呼叫被叫",
        "2. 被叫应答后通话 30 秒并挂机",
    ]
    assert [item["covered_by"] for item in case.steps["coverage"]] == [
        "step:dial", "step:answer",
    ]
    assert [item["sentence"] for item in case.steps["coverage"]] != old_coverage_sentences

    approved = await case_spec.approve_case_plan(
        1, case_spec.CaseSpecApproveRequest(note="改时长后复核"), repos
    )
    assert approved.success is True
    assert case.spec_review_status == "approved"
    assert case.status == CaseStatus.ACTIVE


async def test_spec_apply_rejects_invalid_slots_without_commit():
    case = _case()
    repos = _repos(case)
    await case_spec.apply_case_plan(1, case_spec.CasePlanRequest(plan=_plan()), repos)
    repos.session.commit.reset_mock()
    before = dict(case.steps)

    resp = await case_spec.apply_case_spec(
        1,
        case_spec.CaseSpecPreviewRequest(slots={**case.steps["slots"], "caller": None}),
        repos,
    )

    assert resp.success is False
    assert any("slot_missing: caller" in error for error in resp.data["errors"])
    assert case.steps == before
    repos.session.commit.assert_not_awaited()


def test_realign_spec_coverage_keeps_original_when_sentence_count_differs():
    from app.services.case_plan_service import realign_spec_coverage

    spec = {
        "coverage": [
            {"sentence": "1. 旧句子", "covered_by": "step:dial"},
            {"sentence": "2. 旧句子", "covered_by": "step:answer"},
        ]
    }
    same = realign_spec_coverage(spec, "1. 新句子；2. 新句子。")
    assert [item["sentence"] for item in same["coverage"]] == ["1. 新句子", "2. 新句子"]

    different = realign_spec_coverage(spec, "1. 只剩一句。")
    assert different is spec

async def test_update_case_allows_unchanged_test_steps_for_flow_case():
    """flow-v1 用例的通用编辑表单会回传 test_steps; 值未变化时不应 409."""
    case = _case()
    case.steps = {"format": "flow-v1", "version": 2, "nodes": [], "edges": []}
    case.spec_review_status = "approved"
    case.status = CaseStatus.REVIEW
    repos = _repos(case)
    repos.test_case.update = AsyncMock()

    resp = await case_crud.update_case(
        1,
        TestCaseUpdate(
            test_steps=case.test_steps,  # unchanged
            case_name="新名字",
        ),
        repos,
    )

    assert resp.success is True
    repos.test_case.update.assert_awaited_once()
    call = repos.test_case.update.await_args
    assert call.args[0] == 1
    update_data = call.kwargs
    # unchanged test_steps should be dropped, other fields kept
    assert "test_steps" not in update_data
    assert update_data["case_name"] == "新名字"


async def test_update_case_rejects_changed_test_steps_for_flow_case():
    case = _case()
    case.steps = {"format": "flow-v1", "version": 2, "nodes": [], "edges": []}
    case.spec_review_status = "approved"
    case.status = CaseStatus.REVIEW
    repos = _repos(case)
    repos.test_case.update = AsyncMock()

    with pytest.raises(HTTPException) as exc:
        await case_crud.update_case(
            1,
            TestCaseUpdate(test_steps="changed steps"),
            repos,
        )
    assert exc.value.status_code == 409
    assert "flow-v1" in exc.value.detail
    repos.test_case.update.assert_not_awaited()
