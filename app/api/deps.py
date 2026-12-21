"""
统一 API 依赖注入与共享辅助
移除各 router 中重复的 get_repos/_get_case/分页/枚举解析定义
"""

from enum import Enum
from typing import Any, AsyncGenerator, TypeVar

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.schemas import TestResultResponse
from app.db.session import get_async_session_factory
from app.models.test_case import Module
from app.models.test_result import ResultStatus
from app.repositories import Repositories

E = TypeVar("E", bound=Enum)


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """获取数据库 session（FastAPI 依赖注入）

    注意：不要写成 `async for s in get_db_session(): yield s` —— 异常不会抛入内层生成器，
    rollback 不会执行（参见 bug_tracker FUNC-028）。
    """
    factory = get_async_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def get_repos() -> AsyncGenerator[Repositories, None]:
    """获取 Repository 容器（FastAPI 依赖注入）"""
    factory = get_async_session_factory()
    async with factory() as session:
        try:
            yield Repositories(session)
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def require_case(repos: Repositories, case_id: int):
    """按 int id 取用例，不存在时统一返回 404。"""
    case = await repos.test_case.get(case_id)
    if case is None:
        raise HTTPException(status_code=404, detail="Test case not found")
    return case


def page_data(items: list[Any], total: int, page: int, page_size: int) -> dict[str, Any]:
    """统一分页响应 data 结构（items/total/page/page_size）。"""
    return {"items": items, "total": total, "page": page, "page_size": page_size}


def parse_enum_or_400(value: str | None, enum_cls: type[E], label: str = "status") -> E | None:
    """把查询参数解析为枚举；非法值返回 400（保持各接口原有提示文案）。"""
    if value is None:
        return None
    try:
        return enum_cls(value)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid {label}: {value}. Valid values: {[item.value for item in enum_cls]}",
        ) from exc


async def execution_results_page(
    repos: Repositories,
    execution_id: int,
    status: str | None,
    page: int,
    page_size: int,
    *,
    case_id: str | None = None,
    test_case_id: int | None = None,
    keyword: str | None = None,
    module: str | None = None,
) -> dict[str, Any]:
    """执行结果分页（/api/test/results 与 /api/report/results 共用）。

    服务端过滤：status / case_id（精确用例编号）/ test_case_id（用例 DB ID）/
    keyword（用例编号或名称，大小写不敏感模糊）/ module（用例模块）。
    无额外过滤时保持既有仓库调用参数（仅 execution_id/page/page_size/status）。
    """
    status_filter = parse_enum_or_400(status, ResultStatus)
    module_clean = (module or "").strip() or None
    module_filter = parse_enum_or_400(module_clean, Module, label="module")
    case_id_clean = (case_id or "").strip() or None
    keyword_clean = (keyword or "").strip() or None
    execution = await repos.test_execution.get(execution_id)
    if not execution:
        raise HTTPException(status_code=404, detail="Execution not found")
    kwargs: dict[str, Any] = {
        "execution_id": execution_id,
        "page": page,
        "page_size": page_size,
        "status": status_filter,
    }
    if case_id_clean is not None:
        kwargs["case_id"] = case_id_clean
    if test_case_id is not None:
        kwargs["test_case_id"] = test_case_id
    if keyword_clean is not None:
        kwargs["keyword"] = keyword_clean
    if module_filter is not None:
        kwargs["module"] = module_filter
    results, total = await repos.test_result.list_by_execution_paginated_with_case(**kwargs)
    return page_data([TestResultResponse.from_result(r) for r in results], total, page, page_size)


async def execution_results_summary(
    repos: Repositories,
    execution_id: int,
) -> dict[str, Any]:
    """执行结果聚合摘要（/api/test/results/{id}/summary 与 /api/report/results/{id}/summary 共用）。

    数据结构：execution_id / total / status_counts（6 种状态恒存在）/
    test_case_count（涉及用例数）/ module_counts（按模块分组，含各状态计数）。
    """
    execution = await repos.test_execution.get(execution_id)
    if not execution:
        raise HTTPException(status_code=404, detail="Execution not found")
    summary = await repos.test_result.summary_by_execution(execution_id)
    return {"execution_id": execution_id, **summary}
