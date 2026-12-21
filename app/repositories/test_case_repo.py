"""
测试用例 Repository — 对齐 32 字段模板
"""

from typing import List, Optional

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.test_case import (
    CaseStatus,
    CaseType,
    DeviceModel,
    Module,
    TestCase,
)
from app.repositories.base import BaseRepository


class TestCaseRepository(BaseRepository[TestCase]):

    def __init__(self, session: AsyncSession):
        super().__init__(TestCase, session)

    async def list_used_numbers(self) -> set[str]:
        """收集全部用例已占用的主叫/被叫号码（自动填充时排他分配）。"""
        rows = await self.session.execute(
            select(TestCase.caller_number, TestCase.callee_number).where(
                or_(TestCase.caller_number.isnot(None), TestCase.callee_number.isnot(None))
            )
        )
        used: set[str] = set()
        for caller, callee in rows:
            for value in (caller, callee):
                if value:
                    used.add(str(value))
        return used

    async def get_by_case_id_str(self, case_id: str) -> Optional[TestCase]:
        """按字符串 case_id 查询"""
        return await self.get_by(case_id=case_id)

    async def list_by_module(
        self, module: Module, page: int = 1, page_size: int = 20
    ) -> tuple[List[TestCase], int]:
        return await self.list(page=page, page_size=page_size, module=module.value)

    async def list_by_status(
        self, status: CaseStatus, page: int = 1, page_size: int = 20
    ) -> tuple[List[TestCase], int]:
        return await self.list(page=page, page_size=page_size, status=status.value)

    async def list_by_case_type(
        self, case_type: CaseType, page: int = 1, page_size: int = 20
    ) -> tuple[List[TestCase], int]:
        return await self.list(page=page, page_size=page_size, case_type=case_type.value)

    async def list_by_device_model(
        self, device_model: DeviceModel, page: int = 1, page_size: int = 20
    ) -> tuple[List[TestCase], int]:
        return await self.list(page=page, page_size=page_size, device_model=device_model.value)

    async def list_with_filters(
        self,
        page: int = 1,
        page_size: int = 20,
        keyword: Optional[str] = None,
        module: Optional[str] = None,
        priority: Optional[str] = None,
        status: Optional[str] = None,
        case_type: Optional[str] = None,
        device_model: Optional[str] = None,
        protocol: Optional[str] = None,
        scenario_id: Optional[str] = None,
        spec_review_status: Optional[str] = None,
        include_deprecated: bool = False,
    ) -> tuple[List[TestCase], int]:
        """复合过滤列表查询。

        默认隐藏「已废弃」用例（2026-11-27 用例库重置：旧用例备份后仅隐藏不删除，
        保留 test_results / test_plan_cases 的历史引用）。需要审计时才显式 include_deprecated。
        """
        query = select(TestCase)
        count_query = select(func.count()).select_from(TestCase)
        if not include_deprecated:
            hidden = TestCase.status != CaseStatus.DEPRECATED
            query = query.where(hidden)
            count_query = count_query.where(hidden)

        # 应用过滤
        filters = {}
        if module:
            filters["module"] = module
        if priority:
            filters["priority"] = priority
        if status:
            filters["status"] = status
        if case_type:
            filters["case_type"] = case_type
        if device_model:
            filters["device_model"] = device_model
        if protocol:
            filters["protocol"] = protocol
        if scenario_id:
            filters["scenario_id"] = scenario_id
        if spec_review_status:
            filters["spec_review_status"] = spec_review_status

        query, count_query = self._apply_equality_filters(query, filters, count_query)

        # 关键词搜索（全字段模糊）
        if keyword:
            kw = f"%{keyword}%"
            search_conditions = or_(
                TestCase.case_id.ilike(kw),
                TestCase.case_name.ilike(kw),
                TestCase.sub_function.ilike(kw),
                TestCase.verify_points.ilike(kw),
                TestCase.designer.ilike(kw),
                TestCase.remark.ilike(kw),
            )
            query = query.where(search_conditions)
            count_query = count_query.where(search_conditions)

        # 排序
        query = query.order_by(TestCase.id.desc())

        return await self._paginate(query, count_query, page, page_size)

    async def list_by_ids(self, ids: List[int]) -> List[TestCase]:
        """按主键批量读取，用于批量状态变更前的业务门禁。"""
        if not ids:
            return []
        result = await self.session.execute(
            select(TestCase).where(TestCase.id.in_(ids))
        )
        return list(result.scalars().all())

    async def batch_update_status(self, ids: List[int], status: str) -> int:
        """批量更新用例状态

        注意 (DEBT-002 修复)：仅 flush 不 commit，事务由 service 层控制。
        """
        from sqlalchemy import update
        stmt = (
            update(TestCase)
            .where(TestCase.id.in_(ids))
            .values(status=status)
        )
        result = await self.session.execute(stmt)
        await self.session.flush()
        return result.rowcount

    async def search(self, keyword: str, page: int = 1, page_size: int = 20) -> tuple[List[TestCase], int]:
        """全字段模糊搜索"""
        return await self.list_with_filters(page=page, page_size=page_size, keyword=keyword)
