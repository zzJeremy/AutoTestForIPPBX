"""
测试结果 Repository
"""

from datetime import datetime, timezone
from typing import List, Optional

from sqlalchemy import delete as sa_delete
from sqlalchemy import distinct, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.test_case import Module, TestCase
from app.models.test_result import ResultStatus, TestResult
from app.repositories.base import BaseRepository

UNCATEGORIZED = "未分类"


def _escape_like(value: str) -> str:
    """转义 LIKE/ILIKE 通配符，避免用户输入 % / _ 被当作模式。"""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _coerce_module(module: Module | str | None) -> Optional[Module]:
    if module is None or isinstance(module, Module):
        return module
    return Module(module)


class TestResultRepository(BaseRepository[TestResult]):

    def __init__(self, session: AsyncSession):
        super().__init__(TestResult, session)

    async def create(self, *, refresh: bool = False, **kwargs) -> TestResult:
        """创建结果记录：显式写入时间戳并默认跳过 refresh 的额外 SELECT。

        执行器为每个步骤落库一条 TestResult（热路径）；id 由 flush 填充，
        created_at/updated_at 在 Python 侧显式赋值，无需再往返数据库 SELECT。
        需要读取数据库生成值时仍可传 refresh=True。
        """
        now = datetime.now(timezone.utc)
        kwargs.setdefault("created_at", now)
        kwargs.setdefault("updated_at", now)
        return await super().create(refresh=refresh, **kwargs)

    async def list_by_execution(self, execution_id: int) -> List[TestResult]:
        items, _ = await self.list(page=1, page_size=1000, execution_id=execution_id)
        return items

    def _execution_filters(
        self,
        execution_id: int,
        status: Optional[ResultStatus] = None,
        test_case_id: Optional[int] = None,
        case_id: Optional[str] = None,
        keyword: Optional[str] = None,
        module: Optional[Module | str] = None,
    ) -> tuple[list, bool]:
        """构造结果过滤条件；返回 (clauses, needs_case_join)。

        列表查询与计数查询共用同一组条件，保证 total 与 items 口径一致。
        case_id 精确匹配业务编号（支持 `#<db_id>` 形式按 test_case_id 过滤）；
        keyword 对用例编号/名称做大小写不敏感模糊匹配；module 匹配用例模块。
        """
        clauses = [TestResult.execution_id == execution_id]
        needs_case = False

        if status is not None:
            clauses.append(TestResult.status == status)
        if test_case_id is not None:
            clauses.append(TestResult.test_case_id == test_case_id)
        if case_id is not None:
            cid = str(case_id).strip()
            if cid:
                if cid.startswith("#") and cid[1:].isdigit():
                    clauses.append(TestResult.test_case_id == int(cid[1:]))
                else:
                    needs_case = True
                    clauses.append(TestCase.case_id == cid)
        if keyword is not None:
            kw = str(keyword).strip()
            if kw:
                needs_case = True
                pattern = f"%{_escape_like(kw)}%"
                clauses.append(
                    or_(
                        TestCase.case_name.ilike(pattern, escape="\\"),
                        TestCase.case_id.ilike(pattern, escape="\\"),
                    )
                )
        module_enum = _coerce_module(module)
        if module_enum is not None:
            needs_case = True
            clauses.append(TestCase.module == module_enum)

        return clauses, needs_case

    def _execution_queries(
        self,
        execution_id: int,
        status: Optional[ResultStatus],
        *,
        with_case: bool = False,
        test_case_id: Optional[int] = None,
        case_id: Optional[str] = None,
        keyword: Optional[str] = None,
        module: Optional[Module | str] = None,
    ):
        """按执行批次构造列表/计数查询（可预加载 test_case，支持服务端过滤）。"""
        clauses, needs_case = self._execution_filters(
            execution_id,
            status,
            test_case_id=test_case_id,
            case_id=case_id,
            keyword=keyword,
            module=module,
        )
        query = select(TestResult)
        count_query = select(func.count(TestResult.id)).select_from(TestResult)
        if needs_case:
            query = query.join(TestCase, TestResult.test_case_id == TestCase.id)
            count_query = count_query.join(TestCase, TestResult.test_case_id == TestCase.id)
        if with_case:
            query = query.options(selectinload(TestResult.test_case))
        query = query.where(*clauses)
        count_query = count_query.where(*clauses)
        return query, count_query

    async def list_by_execution_paginated(
        self,
        execution_id: int,
        page: int = 1,
        page_size: int = 20,
        status: Optional[ResultStatus] = None,
        test_case_id: Optional[int] = None,
        case_id: Optional[str] = None,
        keyword: Optional[str] = None,
        module: Optional[Module | str] = None,
    ) -> tuple[List[TestResult], int]:
        """PERF-002: 按 execution_id 分页列出结果（支持状态/用例/关键词/模块过滤）。

        Returns:
            (items, total) 元组
        """
        query, count_query = self._execution_queries(
            execution_id,
            status,
            test_case_id=test_case_id,
            case_id=case_id,
            keyword=keyword,
            module=module,
        )
        return await self._paginate(
            query.order_by(TestResult.id.desc()), count_query, page, page_size
        )

    async def list_by_execution_paginated_with_case(
        self,
        execution_id: int,
        page: int = 1,
        page_size: int = 20,
        status: Optional[ResultStatus] = None,
        test_case_id: Optional[int] = None,
        case_id: Optional[str] = None,
        keyword: Optional[str] = None,
        module: Optional[Module | str] = None,
    ) -> tuple[List[TestResult], int]:
        """按 execution_id 分页列出结果并预加载 test_case（可组合过滤）。

        与 list_by_execution_paginated 一致，但 selectinload(test_case)，
        供前端表格展示用例编号/名称/模块时使用，避免 N+1 查询。

        Returns:
            (items, total) 元组，每个 TestResult.test_case 已被预加载
        """
        query, count_query = self._execution_queries(
            execution_id,
            status,
            with_case=True,
            test_case_id=test_case_id,
            case_id=case_id,
            keyword=keyword,
            module=module,
        )

        # 步骤明细按用例 + 步骤序号排序，便于横向对比同一批次内多个用例
        query = query.order_by(
            TestResult.test_case_id.asc(),
            TestResult.step_index.asc().nulls_last(),
            TestResult.id.asc(),
        )
        return await self._paginate(query, count_query, page, page_size)

    async def list_by_execution_with_case(self, execution_id: int) -> List[TestResult]:
        """按 execution_id 列出结果并预加载 test_case（PERF-001 修复：消除 N+1 查询）

        Returns:
            List[TestResult]，每个 TestResult.test_case 已被 selectinload 预加载
        """
        query = (
            select(TestResult)
            .options(selectinload(TestResult.test_case))
            .where(TestResult.execution_id == execution_id)
            .order_by(TestResult.id.desc())
        )
        result = await self.session.execute(query)
        return list(result.scalars().all())

    async def list_case_ids_by_execution(self, execution_id: int) -> List[int]:
        """反查某次执行涉及的所有 test_case_id（去重），用于重试场景"""
        query = select(distinct(TestResult.test_case_id)).where(
            TestResult.execution_id == execution_id
        )
        result = await self.session.execute(query)
        return [row[0] for row in result.all()]

    async def delete_by_execution(self, execution_id: int) -> int:
        """按 execution_id 删除全部结果，返回删除条数

        注意 (DEBT-002 修复)：仅 flush 不 commit，事务由 service 层控制。
        """
        result = await self.session.execute(
            sa_delete(TestResult).where(TestResult.execution_id == execution_id)
        )
        await self.session.flush()
        return result.rowcount or 0

    async def list_by_execution_and_status(
        self, execution_id: int, status: ResultStatus
    ) -> List[TestResult]:
        items, _ = await self.list(page=1, page_size=1000, execution_id=execution_id, status=status)
        return items

    async def list_by_executions_with_case(self, execution_ids: List[int]) -> List[TestResult]:
        """按多个 execution_id 批量列出结果并预加载 test_case（PERF-001 修复）

        用于 get_domain_stats 一次查询所有 execution 的结果 + test_case，
        替代原先"每个 execution 一次 list_by_execution + 每条 result 一次 get(test_case_id)"
        的 N+1 模式。

        Returns:
            List[TestResult]，每个 TestResult.test_case 已被 selectinload 预加载
        """
        if not execution_ids:
            return []
        query = (
            select(TestResult)
            .options(selectinload(TestResult.test_case))
            .where(TestResult.execution_id.in_(execution_ids))
            .order_by(TestResult.id.desc())
        )
        result = await self.session.execute(query)
        return list(result.scalars().all())

    async def count_by_execution(self, execution_id: int) -> dict:
        """统计执行结果"""
        query = select(
            TestResult.status,
            func.count(TestResult.id),
        ).where(
            TestResult.execution_id == execution_id
        ).group_by(TestResult.status)

        result = await self.session.execute(query)
        counts = {"passed": 0, "failed": 0, "error": 0, "skipped": 0, "timeout": 0}
        for status, count in result.all():
            counts[status.value] = count
        return counts

    async def summary_by_execution(self, execution_id: int) -> dict:
        """轻量聚合视图：不加载结果明细行，供监控/报告页顶部统计使用。

        返回 total、各状态计数（6 种状态恒存在）、去重用例数与按模块分组计数
        （含各状态计数），两条聚合 SQL 完成，无需拉取全量结果。
        """
        status_keys = [item.value for item in ResultStatus]
        status_counts = {key: 0 for key in status_keys}
        modules: dict[str, dict] = {}
        total = 0

        module_rows = await self.session.execute(
            select(TestCase.module, TestResult.status, func.count(TestResult.id))
            .select_from(TestResult)
            .outerjoin(TestCase, TestResult.test_case_id == TestCase.id)
            .where(TestResult.execution_id == execution_id)
            .group_by(TestCase.module, TestResult.status)
        )
        for module_enum, status, count in module_rows.all():
            count_value = int(count or 0)
            status_value = getattr(status, "value", status)
            total += count_value
            if status_value in status_counts:
                status_counts[status_value] += count_value
            module_name = getattr(module_enum, "value", None) or UNCATEGORIZED
            bucket = modules.get(module_name)
            if bucket is None:
                bucket = {"module": module_name, "total": 0, **{key: 0 for key in status_keys}}
                modules[module_name] = bucket
            bucket["total"] += count_value
            if status_value in status_keys:
                bucket[status_value] += count_value

        case_count_result = await self.session.execute(
            select(func.count(distinct(TestResult.test_case_id))).where(
                TestResult.execution_id == execution_id
            )
        )
        test_case_count = int(case_count_result.scalar() or 0)

        order = {item.value: index for index, item in enumerate(Module)}
        module_counts = sorted(
            modules.values(),
            key=lambda item: (order.get(item["module"], len(order)), item["module"]),
        )
        return {
            "total": total,
            "status_counts": status_counts,
            "test_case_count": test_case_count,
            "module_counts": module_counts,
        }

    async def list_case_finals(self, execution_id: int) -> List[tuple[int, ResultStatus]]:
        """读取执行批次的唯一终态标记（step_name='case_final'，step_index=-1）。

        每用例至多一行；返回 [(test_case_id, status), ...]，供流式调度器
        done-set 恢复与 counts 重建使用（不扫描全部步骤结果行）。
        """
        query = (
            select(TestResult.test_case_id, TestResult.status)
            .where(
                TestResult.execution_id == execution_id,
                TestResult.step_name == "case_final",
                TestResult.step_index == -1,
            )
            .order_by(TestResult.id.asc())
        )
        result = await self.session.execute(query)
        finals: dict[int, ResultStatus] = {}
        for case_id, status in result.all():
            finals[int(case_id)] = status
        return list(finals.items())

    async def latest_for_case(self, test_case_id: int, limit: int = 200) -> List[TestResult]:
        """最近一次执行中该用例的步骤结果（flow 图回放高亮用）。

        先取该用例最近一条结果所属的 execution_id，再返回该执行批次内该用例的
        全部结果（按写入顺序），供按 step_name 反查节点。
        """
        latest_query = (
            select(TestResult.execution_id)
            .where(TestResult.test_case_id == test_case_id)
            .order_by(TestResult.id.desc())
            .limit(1)
        )
        execution_id = (await self.session.execute(latest_query)).scalar_one_or_none()
        if execution_id is None:
            return []
        query = (
            select(TestResult)
            .where(
                TestResult.execution_id == execution_id,
                TestResult.test_case_id == test_case_id,
            )
            .order_by(TestResult.id.asc())
            .limit(limit)
        )
        result = await self.session.execute(query)
        return list(result.scalars().all())
