"""用例工作台 API：作者队列 / 批量补断言 / 机器检查 / 批量批准。

挂载在 ``/api/case`` 下（由 ``app.api.routers.__init__`` 聚合），本身只做参数
校验与事务提交，业务规则在 ``app.services.case_authoring_service``。

设计：``docs/design/case-authoring-v3.md``。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.deps import get_repos
from app.api.schemas import (
    ApiResponse,
    AuthoringApproveData,
    AuthoringCaseIdsRequest,
    AuthoringDeriveData,
    AuthoringDeriveRequest,
    AuthoringMachineCheckData,
    AuthoringSummaryData,
)
from app.repositories import Repositories
from app.security.deps import require_scope_when_enabled
from app.services import case_authoring_service

router = APIRouter(tags=["case-authoring"])


@router.get("/authoring/summary", response_model=ApiResponse[AuthoringSummaryData])
async def authoring_summary(
    repos: Repositories = Depends(get_repos),
    limit_per_bucket: int = Query(50, ge=1, le=200, description="每个桶返回的条目上限"),
    bucket: str | None = Query(None, description="仅对该桶应用关键词过滤与服务端分页"),
    keyword: str | None = Query(
        None,
        max_length=200,
        description="不区分大小写，匹配用例ID/名称/验证方式/格式/说明",
    ),
    page: int = Query(1, ge=1, description="指定 bucket 时的页码（从 1 开始）"),
    page_size: int | None = Query(
        None,
        ge=1,
        le=200,
        description="指定 bucket 时的每页条数（默认等于 limit_per_bucket）",
    ),
):
    """作者队列：全量分桶计数 + 每桶限量条目；指定 bucket 时支持筛选与分页。"""
    limit_value = limit_per_bucket if isinstance(limit_per_bucket, int) else 50
    bucket_value = bucket if isinstance(bucket, str) else None
    keyword_value = keyword if isinstance(keyword, str) else None
    page_value = page if isinstance(page, int) else 1
    page_size_value = page_size if isinstance(page_size, int) else None
    if bucket_value is not None and bucket_value not in case_authoring_service.QUEUE_BUCKETS:
        raise HTTPException(status_code=422, detail=f"无效的 bucket：{bucket_value}")
    try:
        data = await case_authoring_service.build_queue(
            repos,
            limit_per_bucket=limit_value,
            bucket=bucket_value,
            keyword=keyword_value,
            page=page_value,
            page_size=page_size_value,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ApiResponse(success=True, data=data)


@router.post("/authoring/derive-assertions", response_model=ApiResponse[AuthoringDeriveData])
async def authoring_derive_assertions(
    request: AuthoringDeriveRequest,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("case:write")),
):
    """批量从 verify_method 补断言；默认干跑（apply=false）。"""
    try:
        data = await case_authoring_service.bulk_derive_assertions(
            repos, request.case_ids, apply=request.apply
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    message = "断言已补入（草稿，待评审）" if request.apply else "断言补全预览已生成（未落库）"
    return ApiResponse(success=True, message=message, data=data)


@router.post("/authoring/machine-check", response_model=ApiResponse[AuthoringMachineCheckData])
async def authoring_machine_check(
    request: AuthoringCaseIdsRequest,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("case:write")),
):
    """批量机器检查：逐条返回 block/warn 与 approvable。"""
    try:
        data = await case_authoring_service.bulk_machine_check(repos, request.case_ids)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ApiResponse(success=True, data=data)


@router.post("/authoring/approve", response_model=ApiResponse[AuthoringApproveData])
async def authoring_approve(
    request: AuthoringCaseIdsRequest,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("case:write")),
):
    """批量批准：仅 0 阻断 + 至少 1 个断言的 flow 用例；其余逐条返回原因。"""
    try:
        data = await case_authoring_service.bulk_approve(repos, request.case_ids)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ApiResponse(success=True, message="批量批准完成", data=data)
