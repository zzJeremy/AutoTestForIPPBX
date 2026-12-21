"""case-spec-v2 场景编排 API。

Plan/spec 的校验与编译统一由 ``case_plan_service`` 信任边界处理；本模块只负责
取用例、事务提交和 HTTP 语义。AI 产物与人工编辑走同一套确定性校验。
"""

from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from app.api.deps import get_repos, require_case
from app.api.schemas import (
    ApiResponse,
    CasePlanRequest,
    CaseSpecApproveRequest,
    CaseSpecPreviewRequest,
    ScenarioTemplateSummary,
    SpecApplyData,
    SpecApproveData,
    SpecDetailData,
    SpecResultData,
    SpecValidationData,
)
from app.models.test_case import CaseStatus
from app.repositories import Repositories
from app.scenario_templates import CATALOG
from app.security.deps import require_scope_when_enabled
from app.services.case_plan_service import (
    apply_plan_to_case,
    approve_case_spec,
    plan_preview,
    preview_case_spec,
    read_case_spec,
    realign_spec_coverage,
)
from app.services.case_spec_service import assertions_to_verify_method

router = APIRouter(tags=["case-spec"])


def _spec_data(spec: dict[str, Any]) -> dict[str, Any]:
    return {
        "spec": spec,
        "verify_method": assertions_to_verify_method(spec),
    }


@router.get("/plan/templates", response_model=ApiResponse[list[ScenarioTemplateSummary]])
async def list_scenario_templates():
    """场景模板清单（含槽位定义，供前端动态表单使用）。"""
    CATALOG.load()
    return ApiResponse(success=True, data=CATALOG.to_dict_list())


@router.post("/{case_id}/plan", response_model=ApiResponse[SpecResultData | SpecValidationData])
async def preview_case_plan(
    case_id: int,
    request: CasePlanRequest,
    repos: Repositories = Depends(get_repos),
):
    """校验并预览 Plan，不落库。"""
    case = await require_case(repos, case_id)
    spec, errors = plan_preview(case, request.plan)
    if errors or spec is None:
        return ApiResponse(
            success=False,
            message="Plan 校验失败",
            data={"valid": False, "errors": errors or ["compile_invalid"]},
        )
    return ApiResponse(
        success=True,
        data={"valid": True, "errors": [], **_spec_data(spec)},
    )


@router.post("/{case_id}/plan/apply", response_model=ApiResponse[SpecResultData | SpecValidationData])
async def apply_case_plan(
    case_id: int,
    request: CasePlanRequest,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("case:write")),
):
    """校验 + 编译 + 落库，进入 ai_draft/评审中。"""
    case = await require_case(repos, case_id)
    spec, errors = apply_plan_to_case(case, request.plan)
    if errors or spec is None:
        return ApiResponse(
            success=False,
            message="Plan 校验失败，未落库",
            data={"valid": False, "errors": errors or ["compile_invalid"]},
        )
    await repos.session.commit()
    return ApiResponse(
        success=True,
        message="场景 Plan 已应用，等待人工评审",
        data={"valid": True, "errors": [], **_spec_data(spec)},
    )


@router.post("/{case_id}/plan/approve", response_model=ApiResponse[SpecApproveData])
async def approve_case_plan(
    case_id: int,
    request: CaseSpecApproveRequest,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("case:write")),
):
    """人工评审通过并激活用例。"""
    case = await require_case(repos, case_id)
    try:
        approve_case_spec(case)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await repos.session.commit()
    spec = read_case_spec(case) or {}
    return ApiResponse(
        success=True,
        message="场景实例已审批并激活",
        data={
            "spec_review_status": case.spec_review_status,
            "status": case.status.value,
            "note": request.note,
            **_spec_data(spec),
        },
    )


@router.post("/{case_id}/spec/apply", response_model=ApiResponse[SpecApplyData])
async def apply_case_spec(
    case_id: int,
    request: CaseSpecPreviewRequest,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("case:write")),
):
    """槽位改动校验 + 编译 + 落库，进入评审中（审批后激活）。

    与 ``/plan/apply`` 的区别：无需重新提交 coverage（保留现有覆盖链并按句序对齐），
    适合"只调通话时长/号码等槽位"的快速改动。
    """
    case = await require_case(repos, case_id)
    spec, errors = preview_case_spec(
        case,
        request.slots,
        scenario_id=request.scenario_id,
        scenario_version=request.scenario_version,
        assertions=request.assertions,
    )
    if errors or spec is None:
        return ApiResponse(
            success=False,
            message="场景参数校验失败，未落库",
            data={"valid": False, "errors": errors or ["compile_invalid"]},
        )

    spec = realign_spec_coverage(spec, str(getattr(case, "test_steps", "") or ""))
    spec["review_status"] = "ai_draft"
    spec["needs_review"] = True
    case.steps = spec
    case.scenario_id = spec["scenario_id"]
    case.scenario_version = int(spec["scenario_version"])
    case.spec_review_status = "ai_draft"
    case.status = CaseStatus.REVIEW
    case.verify_method = assertions_to_verify_method(spec)
    case.update_date = date.today().isoformat()
    await repos.session.commit()

    stored = read_case_spec(case) or spec
    template = None
    try:
        template = CATALOG.get(stored["scenario_id"], stored.get("scenario_version"))
    except KeyError:
        pass
    return ApiResponse(
        success=True,
        message="场景参数已应用，用例进入评审中",
        data={
            "valid": True,
            "errors": [],
            **_spec_data(stored),
            "template": template,
            "scenario_id": case.scenario_id,
            "scenario_version": case.scenario_version,
            "spec_review_status": case.spec_review_status,
            "status": case.status.value,
        },
    )


@router.get("/{case_id}/spec", response_model=ApiResponse[SpecDetailData])
async def get_case_spec(
    case_id: int,
    repos: Repositories = Depends(get_repos),
):
    """读取 case-spec、当前模板与验证方式。"""
    case = await require_case(repos, case_id)
    spec = read_case_spec(case)
    if spec is None:
        raise HTTPException(status_code=404, detail="当前用例不是 case-spec-v2")

    template = None
    try:
        template = CATALOG.get(spec["scenario_id"], spec.get("scenario_version"))
    except KeyError:
        # 编译快照仍可执行/读取；模板缺失只影响重新编译，不阻断历史实例审计。
        pass
    return ApiResponse(
        success=True,
        data={
            **_spec_data(spec),
            "template": template,
            "scenario_id": case.scenario_id,
            "scenario_version": case.scenario_version,
            "spec_review_status": case.spec_review_status,
            "status": case.status.value,
        },
    )


@router.post("/{case_id}/spec/preview", response_model=ApiResponse[SpecResultData | SpecValidationData])
async def preview_case_spec_endpoint(
    case_id: int,
    request: CaseSpecPreviewRequest,
    repos: Repositories = Depends(get_repos),
):
    """槽位改动实时编译预览，不落库。"""
    case = await require_case(repos, case_id)
    spec, errors = preview_case_spec(
        case,
        request.slots,
        scenario_id=request.scenario_id,
        scenario_version=request.scenario_version,
        assertions=request.assertions,
    )
    if errors or spec is None:
        return ApiResponse(
            success=False,
            message="场景预览失败",
            data={"valid": False, "errors": errors or ["compile_invalid"]},
        )
    return ApiResponse(
        success=True,
        data={"valid": True, "errors": [], **_spec_data(spec)},
    )
