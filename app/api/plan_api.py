"""测试方案 API——用例包 / 回归方案层

设计文档: docs/design/test-plan-design.md
路由前缀 /api/plan；响应沿用 ApiResponse；校验失败 400，不存在 404。
"""

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.deps import get_repos, page_data
from app.api.schemas import (
    ApiResponse,
    PlanCasesUpdatedData,
    PlanDetail,
    PlanListData,
    PlanPreviewData,
    PlanRunData,
    PlanSummary,
    TestPlanCasesRequest,
    TestPlanCreate,
    TestPlanPreviewRequest,
    TestPlanRunRequest,
    TestPlanUpdate,
)
from app.core.errors import AppError, InvalidInputError
from app.models.test_case import CaseStatus
from app.models.test_plan import PlanStatus
from app.repositories import Repositories
from app.security.deps import require_scope_when_enabled
from app.services.test_plan_service import TestPlanService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/plan", tags=["plan"])


def _plan_service(repos: Repositories) -> TestPlanService:
    """组装方案服务（注入执行投递，保持 service 可测）"""
    from app.engine.scheduler import TestScheduler
    from app.services.execution_service import ExecutionService
    from app.workers.test_tasks import execute_test_suite

    execution_service = ExecutionService(
        repos,
        enqueue=execute_test_suite.delay,
        new_batch_id=TestScheduler().generate_batch_id,
    )
    return TestPlanService(repos, submit=execution_service.submit)


def _http_error(exc: AppError) -> HTTPException:
    """领域异常 → HTTPException（沿用 test_api 语义）"""
    return HTTPException(status_code=exc.http_status, detail=str(exc))


def _plan_to_dict(plan) -> dict:
    return {
        "id": plan.id,
        "plan_id": plan.plan_id,
        "name": plan.name,
        "objective": plan.objective,
        "dynamic_filter": plan.dynamic_filter,
        "device_id": plan.device_id,
        "execution_config": plan.execution_config,
        "status": plan.status.value if plan.status else None,
        "designer": plan.designer,
        "remark": plan.remark,
        "static_case_count": len(plan.cases or []),
        "created_at": str(plan.created_at) if plan.created_at else None,
        "updated_at": str(plan.updated_at) if plan.updated_at else None,
    }


def _case_view(link) -> dict:
    case = link.test_case
    return {
        "seq": link.seq,
        "note": link.note,
        "test_case_id": case.id if case else link.test_case_id,
        "case_id": case.case_id if case else None,
        "case_name": case.case_name if case else None,
        "module": case.module.value if case and case.module else None,
        "priority": case.priority.value if case and case.priority else None,
        "status": case.status.value if case and case.status else None,
        "caller_number": case.caller_number if case else None,
        "callee_number": case.callee_number if case else None,
    }


@router.post("/create", response_model=ApiResponse[PlanSummary])
async def create_plan(
    request: TestPlanCreate,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("plan:write")),
):
    """创建测试方案"""
    try:
        plan = await _plan_service(repos).create(request.model_dump())
    except AppError as e:
        raise _http_error(e)
    except Exception:
        logger.exception("Failed to create plan")
        raise HTTPException(status_code=500, detail="internal error")
    return ApiResponse(success=True, message=f"Test plan {plan.plan_id} created",
                       data=_plan_to_dict(plan))


@router.get("/list", response_model=ApiResponse[PlanListData])
async def list_plans(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    status: Optional[str] = Query(None, description="状态筛选"),
    keyword: Optional[str] = Query(None, description="名称/ID/目标 模糊"),
    repos: Repositories = Depends(get_repos),
):
    """方案列表"""
    if status and status not in {s.value for s in PlanStatus}:
        raise HTTPException(status_code=400, detail=f"Invalid status: {status}")
    try:
        items, total = await _plan_service(repos).list_plans(
            page=page, page_size=page_size, status=status, keyword=keyword
        )
    except Exception:
        logger.exception("Failed to list plans")
        raise HTTPException(status_code=500, detail="internal error")
    return ApiResponse(success=True, data=page_data(
        [_plan_to_dict(p) for p in items], total, page, page_size
    ))


@router.get("/detail/{plan_id}", response_model=ApiResponse[PlanDetail])
async def get_plan_detail(plan_id: str, repos: Repositories = Depends(get_repos)):
    """方案详情（元数据 + 静态用例明细 + 分布摘要）"""
    try:
        service = _plan_service(repos)
        plan = await service.get_by_plan_id(plan_id)
    except AppError as e:
        raise _http_error(e)
    cases = sorted(plan.cases or [], key=lambda c: (c.seq, c.id))
    by_module: dict[str, int] = {}
    by_priority: dict[str, int] = {}
    warnings: list[str] = []
    for link in cases:
        case = link.test_case
        if case is None:
            warnings.append(f"静态用例 DB id={link.test_case_id} 不存在")
            continue
        module_key = case.module.value if case.module else "未知"
        priority_key = case.priority.value if case.priority else "未知"
        by_module[module_key] = by_module.get(module_key, 0) + 1
        by_priority[priority_key] = by_priority.get(priority_key, 0) + 1
        if case.status == CaseStatus.DEPRECATED:
            warnings.append(f"用例 {case.case_id} 已废弃，执行时将被排除")
        elif case.status and case.status.value in {CaseStatus.DRAFT.value, CaseStatus.REVIEW.value}:
            warnings.append(f"用例 {case.case_id} 状态为 {case.status.value}（未激活），执行时将被记为 SKIPPED")
    return ApiResponse(success=True, data={
        "plan": _plan_to_dict(plan),
        "cases": [_case_view(link) for link in cases],
        "summary": {"static_count": len(cases), "by_module": by_module,
                    "by_priority": by_priority, "warnings": warnings},
    })


@router.put("/update/{plan_id}", response_model=ApiResponse[PlanSummary])
async def update_plan(
    plan_id: str,
    request: TestPlanUpdate,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("plan:write")),
):
    """更新方案元数据/筛选/状态"""
    payload = request.model_dump(exclude_unset=True)
    if not payload:
        raise InvalidInputError("没有需要更新的字段")
    try:
        plan = await _plan_service(repos).update(plan_id, payload)
    except AppError as e:
        raise _http_error(e)
    except Exception:
        logger.exception("Failed to update plan")
        raise HTTPException(status_code=500, detail="internal error")
    return ApiResponse(success=True, message=f"Test plan {plan_id} updated",
                       data=_plan_to_dict(plan))


@router.put("/cases/{plan_id}", response_model=ApiResponse[PlanCasesUpdatedData])
async def set_plan_cases(
    plan_id: str,
    request: TestPlanCasesRequest,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("plan:write")),
):
    """全量替换方案静态用例包"""
    try:
        count = await _plan_service(repos).set_cases(
            plan_id,
            [item.model_dump(exclude_none=True) for item in request.case_items],
        )
    except AppError as e:
        raise _http_error(e)
    except Exception:
        logger.exception("Failed to set plan cases")
        raise HTTPException(status_code=500, detail="internal error")
    return ApiResponse(success=True, message=f"方案 {plan_id} 静态用例包已更新（{count} 条）",
                       data={"plan_id": plan_id, "static_case_count": count})


@router.delete("/delete/{plan_id}", response_model=ApiResponse[None])
async def delete_plan(
    plan_id: str,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("plan:write")),
):
    """删除方案（级联清静态用例包；已执行的批次记录不受影响）"""
    try:
        await _plan_service(repos).delete(plan_id)
    except AppError as e:
        raise _http_error(e)
    except Exception:
        logger.exception("Failed to delete plan")
        raise HTTPException(status_code=500, detail="internal error")
    return ApiResponse(success=True, message=f"Test plan {plan_id} deleted")


@router.post("/preview", response_model=ApiResponse[PlanPreviewData])
async def preview_plan(request: TestPlanPreviewRequest,
                       repos: Repositories = Depends(get_repos)):
    """干跑解析：总数 / 静态动态拆分 / 分布 / 告警（不投递执行）"""
    try:
        service = _plan_service(repos)
        plan = await service.get_by_plan_id(request.plan_id)
        resolution = await service.resolve(plan)
    except AppError as e:
        raise _http_error(e)
    except Exception:
        logger.exception("Failed to preview plan")
        raise HTTPException(status_code=500, detail="internal error")
    return ApiResponse(success=True, data={
        "plan_id": plan.plan_id,
        "total": len(resolution.case_ids),
        "static_count": len(resolution.static_ids),
        "dynamic_count": len(resolution.dynamic_ids),
        "by_module": resolution.by_module,
        "by_priority": resolution.by_priority,
        "warnings": resolution.warnings,
        "case_ids": resolution.case_ids[:50],
    })


@router.post("/run", response_model=ApiResponse[PlanRunData])
async def run_plan(
    request: TestPlanRunRequest,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("plan:write")),
):
    """执行测试方案（复用执行管线；批次记录 plan_id）"""
    try:
        submitted = await _plan_service(repos).run(
            request.plan_id,
            device_id=request.device_id,
            notes=request.notes,
            triggered_by=request.triggered_by,
        )
    except AppError as e:
        raise _http_error(e)
    except Exception:
        logger.exception("Failed to run plan")
        raise HTTPException(status_code=500, detail="internal error")
    return ApiResponse(
        success=True,
        message=f"Plan {request.plan_id} execution {submitted.batch_id} submitted",
        data={
            "batch_id": submitted.batch_id,
            "execution_id": submitted.execution_id,
            "total_cases": submitted.total_cases,
            "plan_id": request.plan_id,
        },
    )
