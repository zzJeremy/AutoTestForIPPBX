"""
测试执行 Repository
"""

from datetime import datetime, timezone
from datetime import timedelta as _timedelta
from typing import Iterable, List, Mapping, Optional, Union

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.test_execution import ExecutionStatus, TestExecution
from app.repositories.base import BaseRepository


class TestExecutionRepository(BaseRepository[TestExecution]):

    def __init__(self, session: AsyncSession):
        super().__init__(TestExecution, session)

    async def get_by_batch_id(self, batch_id: str) -> Optional[TestExecution]:
        return await self.get_by(batch_id=batch_id)

    async def get_latest_result_with_case(self, execution_id: int):
        """只读查询：取本次执行最新一条 test_result 并预加载其 test_case。

        供状态接口推导 current_case（最新写入的结果对应用例即当前活动用例）。
        """
        from sqlalchemy.orm import selectinload

        from app.models.test_result import TestResult

        query = (
            select(TestResult)
            .options(selectinload(TestResult.test_case))
            .where(TestResult.execution_id == execution_id)
            .order_by(TestResult.id.desc())
            .limit(1)
        )
        result = await self.session.execute(query)
        return result.scalars().first()

    async def search(
        self,
        page: int = 1,
        page_size: int = 20,
        status: Optional[ExecutionStatus] = None,
        keyword: Optional[str] = None,
    ) -> tuple[List[TestExecution], int]:
        """分页 + 状态精确 + batch_id 模糊搜索"""
        query = select(self.model)
        count_query = select(func.count()).select_from(self.model)

        if status is not None:
            query = query.where(self.model.status == status)
            count_query = count_query.where(self.model.status == status)

        if keyword:
            pattern = f"%{keyword}%"
            query = query.where(self.model.batch_id.ilike(pattern))
            count_query = count_query.where(self.model.batch_id.ilike(pattern))

        query = query.order_by(self.model.id.desc())
        return await self._paginate(query, count_query, page, page_size)

    async def update_status(self, id: int, status: ExecutionStatus) -> Optional[TestExecution]:
        return await self.update(id, status=status)

    async def mark_running(self, id: int) -> Optional[TestExecution]:
        return await self.update(
            id,
            status=ExecutionStatus.RUNNING,
            start_time=datetime.now(timezone.utc),
        )

    async def mark_completed(
        self,
        id: int,
        status: ExecutionStatus,
        passed: int = 0,
        failed: int = 0,
        error_count: int = 0,
        skipped: int = 0,
        inconclusive: int = 0,
    ) -> Optional[TestExecution]:
        now = datetime.now(timezone.utc)
        execution = await self.get(id)
        if not execution:
            return None
        start = execution.start_time or now
        duration = int((now - start).total_seconds())
        total = passed + failed + error_count + skipped + inconclusive
        return await self.update(
            id,
            status=status,
            end_time=now,
            duration=duration,
            total_cases=total,
            passed_count=passed,
            failed_count=failed,
            error_count=error_count,
            skipped_count=skipped,
            inconclusive_count=inconclusive,
        )

    async def list_recent(self, limit: int = 20) -> List[TestExecution]:
        """获取最近的执行记录"""
        items, _ = await self.list(page=1, page_size=limit)
        return items

    async def update_checkpoint(self, id: int, last_step_index: int) -> Optional[TestExecution]:
        """更新执行断点（N007）

        每个 step 完成后由 worker 调用，记录最近完成的步骤序号与时间戳。
        worker 重启后可据此恢复未完成的执行。
        """
        return await self.update(
            id,
            last_step_index=last_step_index,
            checkpoint_at=datetime.now(timezone.utc),
        )

    async def list_stale_running(self, stale_seconds: int = 600) -> List[TestExecution]:
        """列出超时未推进的 RUNNING 执行（N007 断点续跑入口）

        Args:
            stale_seconds: checkpoint_at 距今超过该秒数视为 stale（默认 10 分钟）

        Returns:
            List[TestExecution]，按 checkpoint_at 升序
        """
        cutoff = datetime.now(timezone.utc) - _timedelta(seconds=stale_seconds)
        query = (
            select(self.model)
            .where(self.model.status == ExecutionStatus.RUNNING)
            .where(
                or_(
                    self.model.checkpoint_at == None,  # noqa: E711
                    self.model.checkpoint_at < cutoff,
                )
            )
            .order_by(self.model.checkpoint_at.asc())
        )
        result = await self.session.execute(query)
        return list(result.scalars().all())

    async def list_stale(
        self,
        statuses: Iterable[ExecutionStatus],
        stale_seconds: Union[int, Mapping[ExecutionStatus, int]],
        now: Optional[datetime] = None,
    ) -> List[TestExecution]:
        """列出超过阈值仍未进入终态的执行记录。

        判定基准（均基于 timezone-aware UTC）：
        - PENDING：created_at
        - RUNNING：COALESCE(checkpoint_at, start_time, created_at)
        - 其他状态：created_at（正常情况下不会被纳入）

        Args:
            statuses: 需要扫描的状态集合
            stale_seconds: 所有状态共用的阈值秒数，或按状态分别指定阈值的映射
            now: 可注入的当前时间（测试用），默认取当前 UTC 时间

        Returns:
            List[TestExecution]，按 created_at、id 升序
        """
        if now is None:
            now = datetime.now(timezone.utc)
        elif now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)

        normalized_statuses = []
        for status in statuses:
            if not isinstance(status, ExecutionStatus):
                try:
                    status = ExecutionStatus(status)
                except (TypeError, ValueError):
                    pass
            normalized_statuses.append(status)
        if not normalized_statuses:
            return []

        def _threshold_for(status) -> Optional[int]:
            if isinstance(stale_seconds, Mapping):
                candidates = (
                    status,
                    getattr(status, "value", status),
                    str(getattr(status, "value", status)),
                )
                for key in candidates:
                    if key in stale_seconds:
                        return max(0, int(stale_seconds[key]))
                return None
            return max(0, int(stale_seconds))

        conditions = []
        for status in normalized_statuses:
            seconds = _threshold_for(status)
            if seconds is None:
                continue
            cutoff = now - _timedelta(seconds=seconds)
            if status == ExecutionStatus.RUNNING:
                reference = func.coalesce(
                    self.model.checkpoint_at,
                    self.model.start_time,
                    self.model.created_at,
                )
            else:
                reference = self.model.created_at
            conditions.append(and_(self.model.status == status, reference < cutoff))

        if not conditions:
            return []

        query = (
            select(self.model)
            .where(or_(*conditions))
            .order_by(self.model.created_at.asc(), self.model.id.asc())
        )
        result = await self.session.execute(query)
        return list(result.scalars().all())

    async def list_by_date_range(
        self,
        date_from: Optional[datetime] = None,
        date_to: Optional[datetime] = None,
        page: int = 1,
        page_size: int = 20,
        **filters,
    ) -> tuple[List[TestExecution], int]:
        """按日期范围查询执行记录"""
        from sqlalchemy import func

        query = select(self.model)
        count_query = select(func.count()).select_from(self.model)

        # 应用日期过滤
        if date_from:
            query = query.where(self.model.start_time >= date_from)
            count_query = count_query.where(self.model.start_time >= date_from)
        if date_to:
            query = query.where(self.model.start_time <= date_to)
            count_query = count_query.where(self.model.start_time <= date_to)

        # 应用其他过滤
        query, count_query = self._apply_equality_filters(query, filters, count_query)

        # 排序
        query = query.order_by(self.model.id.desc())

        return await self._paginate(query, count_query, page, page_size)
