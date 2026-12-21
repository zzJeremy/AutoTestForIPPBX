"""
报告 API
/api/report
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response, StreamingResponse

from app.api.deps import (
    execution_results_page,
    execution_results_summary,
    get_repos,
    page_data,
    parse_enum_or_400,
)
from app.api.schemas import (
    ApiResponse,
    CompareExecutionsData,
    DomainStats,
    DomainStatsPageData,
    ExecutionResultsSummaryData,
    ReportDetail,
    ReportHistoryPageData,
    ReportSummary,
    ResultEvidenceResponse,
    TestResultPageData,
    TestResultResponse,
    TrendData,
)
from app.models.test_execution import ExecutionStatus
from app.repositories import Repositories
from app.services.report_stats import aggregate_domain_stats, pass_rate

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/report", tags=["report"])


def _summary(execution, *, include_duration: bool = False) -> ReportSummary:
    """ReportSummary 统一构造（summary/detail/history 三处共用）。"""
    return ReportSummary(
        execution_id=execution.id,
        batch_id=execution.batch_id,
        status=execution.status.value if execution.status else "unknown",
        total_cases=execution.total_cases or 0,
        passed=execution.passed_count or 0,
        failed=execution.failed_count or 0,
        errors=execution.error_count or 0,
        skipped=execution.skipped_count or 0,
        pass_rate=pass_rate(execution.passed_count, execution.total_cases, execution.skipped_count),
        duration=execution.duration if include_duration else None,
        start_time=execution.start_time,
        end_time=execution.end_time,
    )


@router.get("/summary/{execution_id}", response_model=ApiResponse[ReportSummary])
async def get_report_summary(
    execution_id: int,
    repos: Repositories = Depends(get_repos),
):
    """获取报告摘要"""
    execution = await repos.test_execution.get(execution_id)
    if not execution:
        raise HTTPException(status_code=404, detail="Execution not found")

    return ApiResponse(success=True, data=_summary(execution))


def _domain_stats_from_summary(summary: dict) -> list[DomainStats]:
    """由聚合摘要构造 domain_stats（字段口径与 aggregate_domain_stats 一致）。"""
    stats = []
    for item in summary.get("module_counts", []):
        total = int(item.get("total", 0) or 0)
        passed = int(item.get("passed", 0) or 0)
        skipped = int(item.get("skipped", 0) or 0)
        stats.append(
            DomainStats(
                domain=item.get("module") or "未分类",
                total=total,
                passed=passed,
                failed=int(item.get("failed", 0) or 0) + int(item.get("timeout", 0) or 0),
                errors=int(item.get("error", 0) or 0),
                skipped=skipped,
                pass_rate=pass_rate(passed, total, skipped),
            )
        )
    return stats


@router.get("/detail/{execution_id}", response_model=ApiResponse[ReportDetail])
async def get_report_detail(
    execution_id: int,
    include_results: Annotated[
        bool,
        Query(
            description="是否返回全部结果明细（默认 true；false 时仅返回摘要与模块聚合，结果走 /report/results/{id} 分页接口）"
        ),
    ] = True,
    repos: Repositories = Depends(get_repos),
):
    """获取报告详情（include_results=false 时避免加载全量结果行）"""
    execution = await repos.test_execution.get(execution_id)
    if not execution:
        raise HTTPException(status_code=404, detail="Execution not found")

    if include_results:
        # 获取结果 — PERF-001 修复：使用 selectinload 一次性预加载 test_case，
        # 替代原先逐条 repos.test_case.get(r.test_case_id) 的 N+1 查询
        results = await repos.test_result.list_by_execution_with_case(execution_id)

        # 按模块统计（test_case 已随 results 预加载）
        domain_stats = [DomainStats(**s) for s in aggregate_domain_stats(results)]
        result_items = [TestResultResponse.from_result(r) for r in results]
    else:
        summary = await repos.test_result.summary_by_execution(execution_id)
        domain_stats = _domain_stats_from_summary(summary)
        result_items = []

    return ApiResponse(
        success=True,
        data=ReportDetail(
            summary=_summary(execution, include_duration=True),
            results=result_items,
            domain_stats=domain_stats,
            trend=[],  # 趋势数据由 /trend 接口提供
        )
    )


@router.get("/evidence/{execution_id}", response_model=ApiResponse[list[ResultEvidenceResponse]])
async def get_report_evidence(
    execution_id: int,
    result_id: Optional[int] = Query(None, description="可选：单条测试结果 ID"),
    test_case_id: Optional[int] = Query(None, description="可选：单个测试用例 ID"),
    repos: Repositories = Depends(get_repos),
):
    """获取执行批次的判据证据，供报告页追溯断言/verifier 明细。"""
    execution = await repos.test_execution.get(execution_id)
    if not execution:
        raise HTTPException(status_code=404, detail="Execution not found")

    items = await repos.result_evidence.list_by_execution(
        execution_id,
        result_id=result_id,
        test_case_id=test_case_id,
    )
    return ApiResponse(
        success=True,
        data=[
            ResultEvidenceResponse.model_validate(item, from_attributes=True)
            for item in items
        ],
    )


@router.get("/results/{execution_id}", response_model=ApiResponse[TestResultPageData])
async def get_report_results(
    execution_id: int,
    status: Optional[str] = Query(None, description="状态筛选"),
    domain: Optional[str] = Query(None, description="功能域筛选（兼容旧参数，等同 module）"),
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页数量"),
    case_id: Annotated[Optional[str], Query(description="用例编号精确筛选（支持 #<db_id>）")] = None,
    test_case_id: Annotated[Optional[int], Query(ge=1, description="用例数据库 ID 精确筛选")] = None,
    keyword: Annotated[Optional[str], Query(description="用例编号/名称模糊筛选（大小写不敏感）")] = None,
    module: Annotated[Optional[str], Query(description="用例模块筛选（模块中文名）")] = None,
    repos: Repositories = Depends(get_repos),
):
    """获取报告结果列表（PERF-002: 支持服务端分页与过滤）"""
    module_filter = module if module is not None else domain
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
            module=module_filter,
        ),
    )


@router.get("/results/{execution_id}/summary", response_model=ApiResponse[ExecutionResultsSummaryData])
async def get_report_results_summary(
    execution_id: int,
    repos: Repositories = Depends(get_repos),
):
    """获取报告结果聚合摘要（与 /api/test/results/{id}/summary 同结构）"""
    return ApiResponse(
        success=True,
        data=await execution_results_summary(repos, execution_id),
    )


@router.get("/trend", response_model=ApiResponse[list[TrendData]])
async def get_trend(
    days: int = Query(30, ge=1, le=365, description="天数"),
    domain: Optional[str] = Query(None, description="功能域筛选"),
    repos: Repositories = Depends(get_repos),
):
    """获取通过率趋势"""
    now = datetime.now(timezone.utc)
    start_date = now - timedelta(days=days)

    # 获取指定日期范围内的执行记录
    items, _ = await repos.test_execution.list(page=1, page_size=500)

    # 按天统计
    daily_stats = {}
    for i in range(days):
        date = (now - timedelta(days=days - 1 - i)).strftime("%Y-%m-%d")
        daily_stats[date] = {"total": 0, "passed": 0, "failed": 0, "skipped": 0}

    for item in items:
        if item.created_at and item.created_at >= start_date:
            date_key = item.created_at.strftime("%Y-%m-%d")
            if date_key in daily_stats:
                daily_stats[date_key]["total"] += item.total_cases or 0
                daily_stats[date_key]["passed"] += item.passed_count or 0
                daily_stats[date_key]["failed"] += item.failed_count or 0
                daily_stats[date_key]["skipped"] += item.skipped_count or 0

    trend = []
    for date, stats in daily_stats.items():
        trend.append(TrendData(
            date=date,
            total=stats["total"],
            passed=stats["passed"],
            failed=stats["failed"],
            skipped=stats["skipped"],
            pass_rate=pass_rate(stats["passed"], stats["total"], stats["skipped"]),
        ))

    return ApiResponse(
        success=True,
        data=trend,
    )


@router.get("/domain-stats", response_model=ApiResponse[DomainStatsPageData])
async def get_domain_stats(
    days: int = Query(30, ge=1, le=365, description="天数"),
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页数量"),
    repos: Repositories = Depends(get_repos),
):
    """获取功能域统计（PERF-002: 支持分页）"""
    now = datetime.now(timezone.utc)
    start_date = now - timedelta(days=days)

    items, _ = await repos.test_execution.list(page=1, page_size=500)

    # PERF-001 修复：先按日期筛选 execution_ids，再用一次 IN 查询批量加载
    # 所有相关 results + selectinload(test_case)，替代原先"每个 execution 一次
    # list_by_execution + 每条 result 一次 get(test_case_id)" 的 N+1 模式
    execution_ids = [
        item.id for item in items
        if item.created_at and item.created_at >= start_date
    ]
    all_results = await repos.test_result.list_by_executions_with_case(execution_ids)

    domain_stats = [DomainStats(**s) for s in aggregate_domain_stats(all_results)]

    # PERF-002: 对聚合后的 domain_stats 列表分页
    total = len(domain_stats)
    offset = (page - 1) * page_size
    paged_stats = domain_stats[offset:offset + page_size]

    return ApiResponse(success=True, data=page_data(paged_stats, total, page, page_size))


@router.get("/history", response_model=ApiResponse[ReportHistoryPageData])
async def get_history(
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页数量"),
    days: Optional[int] = Query(None, ge=1, le=365, description="天数筛选"),
    status: Optional[str] = Query(None, description="状态筛选"),
    repos: Repositories = Depends(get_repos),
):
    """获取历史报告列表"""
    filters = {}
    status_enum = parse_enum_or_400(status, ExecutionStatus)
    if status_enum is not None:
        filters["status"] = status_enum

    # 按天数筛选
    date_from = None
    if days:
        date_from = datetime.now(timezone.utc) - timedelta(days=days)

    # 使用日期范围查询
    if date_from:
        items, total = await repos.test_execution.list_by_date_range(
            date_from=date_from,
            page=page,
            page_size=page_size,
            **filters,
        )
    else:
        items, total = await repos.test_execution.list(
            page=page,
            page_size=page_size,
            **filters,
        )

    return ApiResponse(
        success=True,
        data=page_data([_summary(item) for item in items], total, page, page_size),
    )


@router.post("/export/{execution_id}")
async def export_report(
    execution_id: int,
    format: str = Query("pdf", description="导出格式: pdf, csv, html"),
    repos: Repositories = Depends(get_repos),
):
    """导出报告"""
    try:
        execution = await repos.test_execution.get(execution_id)
        if not execution:
            raise HTTPException(status_code=404, detail="Execution not found")

        # FA02 修复：使用 selectinload 预加载 test_case，避免后续 N+1 查询
        results = await repos.test_result.list_by_execution_with_case(execution_id)

        if format == "csv":
            # 生成 CSV
            lines = ["id,step_name,status,error_message,duration"]
            for r in results:
                error = (r.error_message or "").replace('"', '""')
                lines.append(f'{r.id},{r.step_name},{r.status.value if r.status else "unknown"},"{error}",{r.duration or ""}')
            content = "\n".join(lines).encode("utf-8")
            media_type = "text/csv"
            filename = f"report_{execution_id}.csv"
        elif format == "html":
            # FA02 修复：复用 pdf_exporter 的 HTML 模板，输出独立可读的 HTML 报告
            from app.services.pdf_exporter import _render_html_report
            # results 已预加载 test_case（list_by_execution_with_case），可直接读 r.test_case
            domain_stats = aggregate_domain_stats(results)
            content = _render_html_report(execution, results, domain_stats).encode("utf-8")
            media_type = "text/html"
            filename = f"report_{execution_id}.html"
        elif format == "pdf":
            # FA02 修复：用 weasyprint 真实渲染 PDF（之前为 stub）
            from app.services.pdf_exporter import render_pdf
            try:
                content = render_pdf(execution, results)
            except RuntimeError as e:
                # weasyprint 未安装时返回 503，便于前端提示
                logger.exception("PDF render failed")
                # 仅在异常消息不含潜在堆栈信息时透传；否则返回通用消息
                msg = str(e) if "未安装" in str(e) else "PDF render failed"
                raise HTTPException(status_code=503, detail=msg)
            media_type = "application/pdf"
            filename = f"report_{execution_id}.pdf"
        else:
            raise HTTPException(status_code=400, detail=f"Unsupported format: {format}")

        return StreamingResponse(
            iter([content]),
            media_type=media_type,
            headers={"Content-Disposition": f"attachment; filename={filename}"}
        )

    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to export report")
        raise HTTPException(status_code=500, detail="internal error")


@router.get("/compare", response_model=ApiResponse[CompareExecutionsData])
async def compare_executions(
    execution_ids: str = Query(..., description="执行 ID 列表，逗号分隔"),
    repos: Repositories = Depends(get_repos),
):
    """对比执行结果"""
    try:
        ids = [int(id.strip()) for id in execution_ids.split(",")]
        if len(ids) < 2:
            raise HTTPException(status_code=400, detail="At least 2 execution IDs required")

        executions = []
        for eid in ids:
            execution = await repos.test_execution.get(eid)
            if not execution:
                raise HTTPException(status_code=404, detail=f"Execution {eid} not found")
            results = await repos.test_result.list_by_execution(eid)
            executions.append({
                "id": eid,
                "batch_id": execution.batch_id,
                "status": execution.status.value if execution.status else "unknown",
                "passed": execution.passed_count or 0,
                "failed": execution.failed_count or 0,
                "results_count": len(results),
            })

        return ApiResponse(
            success=True,
            message="Comparison completed",
            data={"executions": executions, "count": len(executions)}
        )

    except HTTPException:
        raise
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid execution IDs")
    except Exception:
        logger.exception("Failed to compare executions")
        raise HTTPException(status_code=500, detail="internal error")


@router.get("/operation-logs/export")
async def export_operation_logs(
    start_time: datetime = Query(..., description="起始时间 (ISO 8601)"),
    end_time: datetime = Query(..., description="结束时间 (ISO 8601)"),
    operator: Optional[str] = Query(None, description="操作人过滤（模糊匹配）"),
):
    """F503: 导出操作日志为 xlsx 文件。

    从 IPPBX 设备 MySQL 的 operation_log 表读取指定时间范围内的日志，
    生成 xlsx 文件返回。
    """
    try:
        from app.services.xlsx_exporter import export_operation_logs as _export

        content = await _export(start_time, end_time, operator)
        filename = f"operation_logs_{start_time.strftime('%Y%m%d')}_{end_time.strftime('%Y%m%d')}.xlsx"
        return Response(
            content=content,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to export operation logs")
        raise HTTPException(status_code=500, detail="internal error")
