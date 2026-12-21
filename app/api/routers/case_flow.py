"""flow-v1 流程图 API（三视图编辑/同步/评审/回滚/干跑）。

设计：``docs/design/flowchart-steps-design.md`` §7.3。

路径前缀 ``/case``（与 case_crud 一致），本模块只做取用例、事务与 HTTP 语义；
校验/编译/同步全部在 ``app.services.flow_service`` 与 ``app.services.flow_graph``。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from app.api.deps import get_repos, require_case
from app.api.schemas import (
    ApiResponse,
    FlowApplyRulesRequest,
    FlowApplySyncData,
    FlowDeriveAssertionsData,
    FlowDeriveAssertionsRequest,
    FlowDeriveData,
    FlowErrorData,
    FlowGetData,
    FlowPayload,
    FlowPreviewData,
    FlowPreviewFailureData,
    FlowRenderData,
    FlowRenderRequest,
    FlowResultsData,
    FlowRevertRequest,
    FlowReviewData,
    FlowReviewRequest,
    FlowSaveData,
    FlowSaveRequest,
    FlowSyncData,
    FlowTextSyncRequest,
    FlowValidateData,
    FlowValidateFailureData,
    FlowValidateRequest,
)
from app.repositories import Repositories
from app.security.deps import require_scope_when_enabled
from app.services import flow_service
from app.services.flow_service import FlowConflictError, FlowStateError

router = APIRouter(tags=["case-flow"])


def _state_error(exc: Exception) -> HTTPException:
    return HTTPException(status_code=409, detail=str(exc))


@router.get("/{case_id}/flow", response_model=ApiResponse[FlowGetData])
async def get_flow(case_id: int, repos: Repositories = Depends(get_repos)):
    """读取 flow + 编译快照 + 一致性问题 + 规则；没有则返回导入预览（不落库）。"""
    case = await require_case(repos, case_id)
    try:
        flow, created = flow_service.ensure_flow(case)
    except FlowStateError as exc:
        raise _state_error(exc) from exc
    data = flow_service.flow_payload(case, flow)
    data["flow_created"] = created
    return ApiResponse(success=True, data=data)


@router.put("/{case_id}/flow", response_model=ApiResponse[FlowSaveData])
async def put_flow(
    case_id: int,
    request: FlowSaveRequest,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("flow:write")),
):
    """校验 + 编译 + 落库（草稿）；支持 base_digest 乐观锁。"""
    case = await require_case(repos, case_id)
    try:
        flow = flow_service.save_flow(
            case, request.flow, base_digest=request.base_digest, apply_auto=request.apply_auto
        )
    except FlowConflictError as exc:
        raise _state_error(exc) from exc
    except FlowStateError as exc:
        raise _state_error(exc) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await repos.session.commit()
    data = flow_service.flow_payload(case, flow, text=case.test_steps)
    data["saved"] = True
    return ApiResponse(success=True, message="流程图已保存（草稿，待评审激活）", data=data)


@router.post("/{case_id}/flow/derive", response_model=ApiResponse[FlowDeriveData])
async def derive_flow_endpoint(
    case_id: int,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("flow:write")),
):
    """从 case-spec-v2 派生可编辑 flow-v1（继承断言/证据，进入评审中）。"""
    case = await require_case(repos, case_id)
    try:
        flow = flow_service.derive_flow_from_spec(case)
    except FlowStateError as exc:
        raise _state_error(exc) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await repos.session.commit()
    data = flow_service.flow_payload(case, flow, text=case.test_steps)
    data["derived"] = True
    data["derived_from"] = flow.get("derived_from")
    return ApiResponse(
        success=True,
        message="已从场景模板派生为 flow-v1 草稿（继承断言），评审通过后才能激活",
        data=data,
    )


@router.post("/{case_id}/flow/derive-assertions", response_model=ApiResponse[FlowDeriveAssertionsData])
async def derive_assertions_endpoint(
    case_id: int,
    request: FlowDeriveAssertionsRequest,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("flow:write")),
):
    """从 verify_method 自动补断言节点（默认落库为草稿，不自动批准）。"""
    case = await require_case(repos, case_id)
    try:
        result = flow_service.derive_assertions(case, apply=request.apply)
    except FlowStateError as exc:
        raise _state_error(exc) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if request.apply:
        await repos.session.commit()
    data = flow_service.flow_payload(case, result["flow"], text=result["text"])
    data.update({
        "added": result["added"],
        "added_count": result["added_count"],
        "skipped": result.get("skipped") or [],
        "applied": result["applied"],
        "issues": result["issues"],
    })
    return ApiResponse(
        success=True,
        message=(
            "已根据验证方式补入断言（草稿，待评审）"
            if request.apply
            else "断言补全预览已生成（未落库）"
        ),
        data=data,
    )


@router.post("/{case_id}/flow/validate", response_model=ApiResponse[FlowValidateData | FlowValidateFailureData])
async def validate_flow_endpoint(
    case_id: int,
    request: FlowValidateRequest,
    repos: Repositories = Depends(get_repos),
):
    """纯校验（结构/编译/一致性/规则），不落库。"""
    case = await require_case(repos, case_id)
    try:
        result = flow_service.validate_only(case, request.flow)
    except FlowStateError as exc:
        raise _state_error(exc) from exc
    except ValueError as exc:
        return ApiResponse(
            success=False,
            message="流程编译失败",
            data={"issues": {"block": [{"rule": "compile", "level": "block", "message": str(exc)}],
                             "warn": [], "suggest": [], "total": 1, "blocking": 1}},
        )
    return ApiResponse(success=True, data=result)


@router.post("/{case_id}/flow/preview", response_model=ApiResponse[FlowPreviewData | FlowPreviewFailureData])
async def preview_flow_endpoint(
    case_id: int,
    request: FlowValidateRequest,
    repos: Repositories = Depends(get_repos),
):
    """干跑：编译 + 逐步补参（build_step_params），不触碰设备。"""
    case = await require_case(repos, case_id)
    try:
        result = flow_service.preview_dry_run(case, request.flow)
    except FlowStateError as exc:
        raise _state_error(exc) from exc
    except ValueError as exc:
        return ApiResponse(success=False, message="干跑失败", data={"errors": [str(exc)], "steps": []})
    return ApiResponse(success=True, data=result)


@router.post("/{case_id}/flow/sync-text", response_model=ApiResponse[FlowSyncData])
async def sync_text_endpoint(
    case_id: int,
    request: FlowTextSyncRequest,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("flow:write")),
):
    """NL 编辑后的增量同步：返回变更摘要与新 IR（不落库）。"""
    case = await require_case(repos, case_id)
    try:
        result = flow_service.sync_text_only(case, request.text, base_digest=request.base_digest)
    except FlowConflictError as exc:
        raise _state_error(exc) from exc
    except FlowStateError as exc:
        raise _state_error(exc) from exc
    return ApiResponse(
        success=not result["errors"],
        message="同步预览已生成" if not result["errors"] else "同步被拒绝",
        data=result,
    )


@router.post("/{case_id}/flow/apply-sync", response_model=ApiResponse[FlowApplySyncData | FlowSyncData])
async def apply_sync_endpoint(
    case_id: int,
    request: FlowTextSyncRequest,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("flow:write")),
):
    """确认应用 NL 同步结果（落库）。"""
    case = await require_case(repos, case_id)
    try:
        result = flow_service.apply_sync(case, request.text, base_digest=request.base_digest)
    except FlowConflictError as exc:
        raise _state_error(exc) from exc
    except FlowStateError as exc:
        raise _state_error(exc) from exc
    if result["errors"]:
        return ApiResponse(success=False, message="同步被拒绝", data=result)
    await repos.session.commit()
    return ApiResponse(success=True, message="文本变更已同步到流程图", data=result)


@router.post("/{case_id}/flow/apply-rules", response_model=ApiResponse[FlowPayload | FlowErrorData])
async def apply_rules_endpoint(
    case_id: int,
    request: FlowApplyRulesRequest,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("flow:write")),
):
    """应用规则建议（自动级或指定的一条 suggest），返回重编译后的 IR（不落库）。"""
    case = await require_case(repos, case_id)
    try:
        if request.suggestion:
            flow = flow_service.apply_rule_suggestion(case, request.flow, request.suggestion)
        else:
            flow = flow_service.prepare_flow(case, request.flow)
        data = flow_service.flow_payload(case, flow)
    except FlowStateError as exc:
        raise _state_error(exc) from exc
    except ValueError as exc:
        return ApiResponse(success=False, message="应用规则失败", data={"errors": [str(exc)]})
    return ApiResponse(success=True, message="规则已应用（未落库）", data=data)


@router.post("/{case_id}/flow/revert", response_model=ApiResponse[FlowPayload])
async def revert_endpoint(
    case_id: int,
    request: FlowRevertRequest,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("flow:write")),
):
    """回滚到指定保存点（0 = 最近一次保存前）。"""
    case = await require_case(repos, case_id)
    try:
        flow = flow_service.revert_to(case, request.index)
    except FlowStateError as exc:
        raise _state_error(exc) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await repos.session.commit()
    return ApiResponse(success=True, message="已回滚到保存点", data=flow_service.flow_payload(case, flow))


@router.post("/{case_id}/flow/review", response_model=ApiResponse[FlowReviewData])
async def review_endpoint(
    case_id: int,
    request: FlowReviewRequest,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("flow:write")),
):
    """提交/通过/驳回；通过前强制机器门禁（C1~C12 阻断项清零）。"""
    case = await require_case(repos, case_id)
    try:
        result = flow_service.review_action(case, request.action, note=request.note, by=request.by)
    except FlowStateError as exc:
        raise _state_error(exc) from exc
    await repos.session.commit()
    return ApiResponse(
        success=True,
        message={"submit": "已提交评审", "approve": "已审批并激活", "reject": "已驳回"}.get(
            request.action, "评审状态已更新"
        ),
        data=result,
    )


@router.post("/{case_id}/flow/render", response_model=ApiResponse[FlowRenderData])
async def render_endpoint(
    case_id: int,
    request: FlowRenderRequest,
    repos: Repositories = Depends(get_repos),
):
    """IR → 文本（服务端为准；前端本地也有一份渲染器）。"""
    case = await require_case(repos, case_id)
    from app.services.flow_graph import render_text

    flow = request.flow if request.flow else (flow_service.read_flow(case) or {})
    if not flow:
        raise HTTPException(status_code=409, detail="当前用例没有 flow-v1 流程")
    return ApiResponse(success=True, data={"text": render_text(flow, case=case)})


@router.get("/{case_id}/flow/results", response_model=ApiResponse[FlowResultsData])
async def flow_results_endpoint(
    case_id: int,
    repos: Repositories = Depends(get_repos),
):
    """最近一次执行的步骤结果（按步骤 name 映射回节点，供回放高亮）。"""
    case = await require_case(repos, case_id)
    results = await repos.test_result.latest_for_case(int(getattr(case, "id", case_id)))
    data = flow_service.flow_results(case, results)
    return ApiResponse(success=True, data=data)
