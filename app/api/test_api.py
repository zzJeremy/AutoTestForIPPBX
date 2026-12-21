"""
测试执行 API
/api/test
"""

import logging
from typing import Annotated, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict

from app.api.deps import (
    execution_results_page,
    execution_results_summary,
    get_repos,
    page_data,
    parse_enum_or_400,
)
from app.api.schemas import (
    ApiResponse,
    ExecutionControlData,
    ExecutionDeletedData,
    ExecutionDetailData,
    ExecutionPageData,
    ExecutionRequest,
    ExecutionResponse,
    ExecutionResultsSummaryData,
    ExecutionStatusResponse,
    SippRunData,
    SippStopData,
    TestResultPageData,
    TestResultResponse,
    TestRetryData,
    TestRunData,
)
from app.core.errors import AppError
from app.models.test_execution import ExecutionStatus
from app.repositories import Repositories
from app.security.deps import require_scope_when_enabled
from app.services.execution_service import ExecutionService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/test", tags=["test"])


class SippScenarioRequest(BaseModel):
    """SIPp 场景执行请求"""
    model_config = ConfigDict(extra="forbid")

    scenario_id: str
    scenario_file: str
    target_ip: str
    target_port: int = 5060
    local_ip: Optional[str] = None
    local_port: int = 0
    timeout: int = 60
    max_calls: int = 1
    call_rate: int = 1
    rate_period: int = 1000
    # extra_args 已移除 — 所有参数通过显式字段传递，避免命令注入风险
    name: Optional[str] = None
    description: Optional[str] = None
    parameters: Optional[dict] = None


def _execution_service(repos: Repositories) -> ExecutionService:
    """M10：组装执行服务（注入 Celery 投递与批次号生成）"""
    from app.engine.scheduler import TestScheduler
    from app.workers.test_tasks import execute_test_suite

    return ExecutionService(
        repos,
        enqueue=execute_test_suite.delay,
        new_batch_id=TestScheduler().generate_batch_id,
    )


def _execution_response(execution, *, include_notes: bool = True) -> ExecutionResponse:
    """ExecutionResponse 统一构造；列表接口带 notes，详情接口保持原行为（不带）。"""
    data = {
        "id": execution.id,
        "batch_id": execution.batch_id,
        "status": execution.status.value,
        "trigger_type": execution.trigger_type.value if execution.trigger_type else None,
        "triggered_by": execution.triggered_by,
        "start_time": execution.start_time,
        "end_time": execution.end_time,
        "duration": execution.duration,
        "total_cases": execution.total_cases,
        "passed_count": execution.passed_count,
        "failed_count": execution.failed_count,
        "error_count": execution.error_count,
        "skipped_count": execution.skipped_count,
        "created_at": execution.created_at,
        "plan_id": execution.plan_id,
    }
    if include_notes:
        data["notes"] = execution.notes
    return ExecutionResponse(**data)


def _http_error(exc: AppError) -> HTTPException:
    """领域异常 → HTTPException（保持改动前的状态码与 detail 文案）"""
    return HTTPException(status_code=exc.http_status, detail=str(exc))


async def _ready_sipp_plugin():
    """获取已初始化的 SIPp 插件；不可用时 400（M10 修复：原先被外层 except 吞成 500）"""
    from app.engine.plugin_registry import get_plugin_registry

    registry = get_plugin_registry()
    if not registry.has("SIPp"):
        raise HTTPException(status_code=400, detail="SIPp plugin not available")
    sipp_plugin = registry.get("SIPp")
    if not sipp_plugin._runner:
        await sipp_plugin.setup()
    return sipp_plugin


@router.post("/run", response_model=ApiResponse[TestRunData])
async def run_test(
    request: ExecutionRequest,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("execution:write")),
):
    """
    触发测试执行

    异步模式：立即返回执行 ID，后台执行
    """
    try:
        submitted = await _execution_service(repos).submit(
            request.test_case_ids,
            device_id=request.device_id,
            device_config=request.device_config,
            triggered_by=request.triggered_by,
            notes=request.notes,
        )
    except AppError as e:
        # M10 修复：投递失败返回 503（原先被外层 except Exception 吞成 500）
        raise _http_error(e)
    except Exception:
        logger.exception("Failed to run test")
        raise HTTPException(status_code=500, detail="internal error")

    return ApiResponse(
        success=True,
        message=f"Test execution {submitted.batch_id} submitted",
        data={
            "batch_id": submitted.batch_id,
            "execution_id": submitted.execution_id,
            "total_cases": submitted.total_cases,
            "status": "pending",
        }
    )


_ACTIVE_EXECUTION_STATUSES = frozenset({
    ExecutionStatus.PENDING.value,
    ExecutionStatus.RUNNING.value,
})


def _format_case_label(test_case) -> Optional[str]:
    """用例展示标签：'TC-xxx 用例名'；仅有时保留可用部分。"""
    if test_case is None:
        return None
    parts = []
    for attr in ("case_id", "case_name"):
        value = getattr(test_case, attr, None)
        if isinstance(value, str) and value.strip():
            parts.append(value.strip())
    return " ".join(parts) or None


async def _row_case_label(repos: Repositories, row) -> Optional[str]:
    if row is None:
        return None
    try:
        related_case = getattr(row, "test_case", None)
    except Exception:
        related_case = None
    label = _format_case_label(related_case)
    if label:
        return label
    # 未预加载关系时按 test_case_id 补查一次（失败则安全返回 None）。
    case_db_id = getattr(row, "test_case_id", None)
    if case_db_id is None:
        return None
    getter = getattr(getattr(repos, "test_case", None), "get", None)
    if getter is None:
        return None
    try:
        test_case = await getter(case_db_id)
    except Exception:
        return None
    return _format_case_label(test_case)


async def resolve_current_case(repos: Repositories, execution) -> Optional[str]:
    """仅在执行进行中/待执行时推导当前用例；查询/数据不可用时返回 None。"""
    status = getattr(execution, "status", None)
    status_value = status.value if hasattr(status, "value") else str(status)
    if status_value not in _ACTIVE_EXECUTION_STATUSES:
        return None

    execution_id = getattr(execution, "id", None)
    if execution_id is None:
        return None

    # 优先专用只读查询（一次查询 + selectinload，避免拉全量结果）。
    finder = getattr(getattr(repos, "test_execution", None), "get_latest_result_with_case", None)
    if finder is not None:
        try:
            row = await finder(execution_id)
        except Exception:
            row = None
        else:
            if row is None:
                return None
            label = await _row_case_label(repos, row)
            if label:
                return label

    # 兼容未提供专用查询的仓库桩：回退到已有的按执行查最新结果列表。
    lister = getattr(getattr(repos, "test_result", None), "list_by_execution_with_case", None)
    if lister is not None:
        try:
            rows = await lister(execution_id)
        except Exception:
            return None
        if rows:
            return await _row_case_label(repos, rows[0])
    return None


@router.get("/status/{batch_id}", response_model=ExecutionStatusResponse)
async def get_execution_status(
    batch_id: str,
    repos: Repositories = Depends(get_repos),
):
    """查询执行批次状态"""
    execution = await repos.test_execution.get_by_batch_id(batch_id)
    if not execution:
        raise HTTPException(status_code=404, detail=f"Execution {batch_id} not found")

    total = execution.total_cases or 0
    completed = (execution.passed_count or 0) + (execution.failed_count or 0) + (execution.error_count or 0) + (execution.skipped_count or 0)
    progress = (completed / total * 100.0) if total > 0 else 0.0
    current_case = await resolve_current_case(repos, execution)

    return ExecutionStatusResponse(
        batch_id=batch_id,
        status=execution.status.value,
        progress=progress,
        current_case=current_case,
        passed=execution.passed_count or 0,
        failed=execution.failed_count or 0,
        errors=execution.error_count or 0,
        skipped=execution.skipped_count or 0,
        total=total,
    )


@router.get("/list", response_model=ApiResponse[ExecutionPageData])
async def list_executions(
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页数量"),
    status: Optional[str] = Query(None, description="状态筛选"),
    keyword: Optional[str] = Query(None, description="批次号关键字（模糊匹配）"),
    repos: Repositories = Depends(get_repos),
):
    """获取执行记录列表"""
    try:
        status_enum = parse_enum_or_400(status, ExecutionStatus)
        items, total = await repos.test_execution.search(
            page=page,
            page_size=page_size,
            status=status_enum,
            keyword=keyword,
        )

        return ApiResponse(
            success=True,
            data=page_data([_execution_response(item) for item in items], total, page, page_size),
        )
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to list executions")
        raise HTTPException(status_code=500, detail="internal error")


@router.get("/detail/{execution_id}", response_model=ApiResponse[ExecutionDetailData])
async def get_execution_detail(
    execution_id: int,
    include_results: Annotated[
        bool,
        Query(
            description="是否返回全部结果明细（默认 true；false 时结果请走 /test/results/{id} 分页接口）"
        ),
    ] = True,
    repos: Repositories = Depends(get_repos),
):
    """获取执行详情（include_results=false 时避免加载全量结果行）"""
    execution = await repos.test_execution.get(execution_id)
    if not execution:
        raise HTTPException(status_code=404, detail="Execution not found")

    results = (
        await repos.test_result.list_by_execution_with_case(execution_id)
        if include_results
        else []
    )

    return ApiResponse(
        success=True,
        data={
            "execution": _execution_response(execution, include_notes=False),
            "results": [TestResultResponse.from_result(r) for r in results],
        }
    )


@router.get("/results/{execution_id}", response_model=ApiResponse[TestResultPageData])
async def get_execution_results(
    execution_id: int,
    status: Optional[str] = Query(None, description="状态筛选"),
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页数量"),
    case_id: Annotated[Optional[str], Query(description="用例编号精确筛选（支持 #<db_id>）")] = None,
    test_case_id: Annotated[Optional[int], Query(ge=1, description="用例数据库 ID 精确筛选")] = None,
    keyword: Annotated[Optional[str], Query(description="用例编号/名称模糊筛选（大小写不敏感）")] = None,
    module: Annotated[Optional[str], Query(description="用例模块筛选（模块中文名）")] = None,
    repos: Repositories = Depends(get_repos),
):
    """获取执行结果分页列表（含用例编号/名称/模块，支持服务端过滤）"""
    return ApiResponse(
        success=True,
        data=await execution_results_page(
            repos,
            execution_id,
            status,
            page,
            page_size,
            case_id=case_id,
            test_case_id=test_case_id,
            keyword=keyword,
            module=module,
        ),
    )


@router.get("/results/{execution_id}/summary", response_model=ApiResponse[ExecutionResultsSummaryData])
async def get_execution_results_summary(
    execution_id: int,
    repos: Repositories = Depends(get_repos),
):
    """获取执行结果聚合摘要（总数/各状态计数/用例数/按模块统计，不返回明细行）"""
    return ApiResponse(
        success=True,
        data=await execution_results_summary(repos, execution_id),
    )


@router.post("/stop/{batch_id}", response_model=ApiResponse[None])
async def stop_execution(
    batch_id: str,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("execution:write")),
):
    """停止执行"""
    try:
        execution = await repos.test_execution.get_by_batch_id(batch_id)
        if not execution:
            raise HTTPException(status_code=404, detail=f"Execution {batch_id} not found")

        await repos.test_execution.update_status(execution.id, ExecutionStatus.CANCELLED)
        # 立即提交，保证 worker 的下一次状态检查能看到取消标记。
        await repos.session.commit()

        return ApiResponse(
            success=True,
            message=f"Execution {batch_id} cancelled",
        )
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to stop execution")
        raise HTTPException(status_code=500, detail="internal error")


@router.post("/pause/{batch_id}", response_model=ApiResponse[ExecutionControlData])
async def pause_execution(
    batch_id: str,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("execution:write")),
):
    """F011：请求暂停；当前用例结束后由 worker 停在下一个用例边界。"""
    try:
        result = await _execution_service(repos).pause(batch_id)
    except AppError as e:
        raise _http_error(e)
    except Exception:
        logger.exception("Failed to pause execution")
        raise HTTPException(status_code=500, detail="internal error")

    return ApiResponse(
        success=True,
        message=f"Execution {batch_id} pause requested",
        data={
            "batch_id": result.batch_id,
            "execution_id": result.execution_id,
            "status": result.status,
            "last_step_index": result.last_step_index,
            "changed": result.changed,
        },
    )


@router.post("/resume/{batch_id}", response_model=ApiResponse[ExecutionControlData])
async def resume_execution(
    batch_id: str,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("execution:write")),
):
    """F011：从持久化 checkpoint 继续同一批次；重复继续不会重复投递。"""
    try:
        result = await _execution_service(repos).resume(batch_id)
    except AppError as e:
        raise _http_error(e)
    except Exception:
        logger.exception("Failed to resume execution")
        raise HTTPException(status_code=500, detail="internal error")

    return ApiResponse(
        success=True,
        message=f"Execution {batch_id} resume requested",
        data={
            "batch_id": result.batch_id,
            "execution_id": result.execution_id,
            "status": result.status,
            "last_step_index": result.last_step_index,
            "changed": result.changed,
        },
    )


@router.post("/retry/{batch_id}", response_model=ApiResponse[TestRetryData])
async def retry_execution(
    batch_id: str,
    test_case_id: Annotated[
        Optional[int],
        Query(ge=1, description="可选：仅重试原批次中该失败用例的数据库 ID；省略时整批重试"),
    ] = None,
    only_failed: Annotated[
        bool,
        Query(description="可选：仅重试原批次中最新结果为失败/错误/超时的用例；与 test_case_id 互斥"),
    ] = False,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("execution:write")),
):
    """重试指定批次；默认整批重试，传 only_failed 时只重试失败/错误/超时用例。"""
    try:
        submitted = await _execution_service(repos).retry(
            batch_id, test_case_id=test_case_id, only_failed=only_failed
        )
    except AppError as e:
        raise _http_error(e)
    except Exception:
        logger.exception("Failed to retry execution")
        raise HTTPException(status_code=500, detail="internal error")

    return ApiResponse(
        success=True,
        message=f"Execution {batch_id} retry submitted as {submitted.batch_id}",
        data={
            "batch_id": submitted.batch_id,
            "execution_id": submitted.execution_id,
            "total_cases": submitted.total_cases,
        }
    )


@router.delete("/delete/{batch_id}", response_model=ApiResponse[ExecutionDeletedData])
async def delete_execution(
    batch_id: str,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("execution:write")),
):
    """删除执行记录及其关联结果（运行中的批次禁止删除）"""
    try:
        execution = await repos.test_execution.get_by_batch_id(batch_id)
        if not execution:
            raise HTTPException(status_code=404, detail=f"Execution {batch_id} not found")

        if execution.status in (
            ExecutionStatus.PENDING,
            ExecutionStatus.RUNNING,
            ExecutionStatus.PAUSED,
        ):
            raise HTTPException(
                status_code=400,
                detail=f"运行中/排队中/暂停中的批次不能删除（当前状态: {execution.status.value}）",
            )

        # 先删除关联的 test_results，再删除 execution
        deleted_results = await repos.test_result.delete_by_execution(execution.id)
        deleted = await repos.test_execution.delete(execution.id)
        await repos.session.commit()

        return ApiResponse(
            success=True,
            message=f"Execution {batch_id} deleted (results={deleted_results}, execution={deleted})",
            data={
                "batch_id": batch_id,
                "deleted_results": deleted_results,
                "deleted_execution": deleted,
            }
        )

    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to delete execution")
        raise HTTPException(status_code=500, detail="internal error")


@router.post("/sipp/run", response_model=ApiResponse[SippRunData])
async def run_sipp_scenario(
    request: SippScenarioRequest,
    background_tasks: BackgroundTasks,
    _admin: dict = Depends(require_scope_when_enabled("execution:write")),
):
    """
    执行 SIPp 场景

    异步执行 SIPp 测试场景并返回结果
    """
    try:
        sipp_plugin = await _ready_sipp_plugin()

        from app.protocol.sipp_runner import validate_sipp_request

        try:
            validate_sipp_request(
                scenario_id=request.scenario_id,
                scenario_file=request.scenario_file,
                target_ip=request.target_ip,
                target_port=request.target_port,
                local_ip=request.local_ip,
                local_port=request.local_port,
                timeout=request.timeout,
                max_calls=request.max_calls,
                call_rate=request.call_rate,
                rate_period=request.rate_period,
                extra_args=getattr(request, "extra_args", None),
            )
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        # 异步执行场景
        async def execute_scenario():
            try:
                result = await sipp_plugin.execute(
                    "run_scenario",
                    scenario_id=request.scenario_id,
                    scenario_file=request.scenario_file,
                    target_ip=request.target_ip,
                    target_port=request.target_port,
                    local_ip=request.local_ip,
                    local_port=request.local_port,
                    timeout=request.timeout,
                    max_calls=request.max_calls,
                    call_rate=request.call_rate,
                    rate_period=request.rate_period,
                    name=request.name,
                    description=request.description,
                    parameters=request.parameters,
                )
                logger.info(f"SIPp scenario {request.scenario_id} completed: {result}")
                return result
            except Exception:
                logger.exception(f"SIPp scenario {request.scenario_id} failed")
                raise

        background_tasks.add_task(execute_scenario)

        return ApiResponse(
            success=True,
            message=f"SIPp scenario {request.scenario_id} execution started",
            data={
                "scenario_id": request.scenario_id,
                "target": f"{request.target_ip}:{request.target_port}",
                "status": "running",
            }
        )

    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to run SIPp scenario")
        raise HTTPException(status_code=500, detail="internal error")


@router.post("/sipp/stop/{scenario_id}", response_model=ApiResponse[SippStopData])
async def stop_sipp_scenario(
    scenario_id: str,
    _admin: dict = Depends(require_scope_when_enabled("execution:write")),
):
    """停止正在执行的 SIPp 场景"""
    try:
        sipp_plugin = await _ready_sipp_plugin()
        result = await sipp_plugin.execute("stop_scenario", scenario_id=scenario_id)
        return ApiResponse(
            success=True,
            message=f"SIPp scenario {scenario_id} stop requested",
            data=result,
        )
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to stop SIPp scenario")
        raise HTTPException(status_code=500, detail="internal error")


@router.get("/sipp/status/{scenario_id}")
async def get_sipp_scenario_status(scenario_id: str):
    """获取 SIPp 场景状态"""
    try:
        sipp_plugin = await _ready_sipp_plugin()
        return await sipp_plugin.execute("get_status", scenario_id=scenario_id)
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to get SIPp scenario status")
        raise HTTPException(status_code=500, detail="internal error")


@router.get("/sipp/list")
async def list_sipp_scenarios():
    """列出所有活跃的 SIPp 场景"""
    try:
        sipp_plugin = await _ready_sipp_plugin()
        return await sipp_plugin.execute("list_scenarios")
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to list SIPp scenarios")
        raise HTTPException(status_code=500, detail="internal error")
