"""测试方案 Repository"""

from typing import List, Optional, Sequence, Tuple

from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.test_case import CaseStatus, TestCase
from app.models.test_plan import TestPlan, TestPlanCase
from app.repositories.base import BaseRepository


class TestPlanRepository(BaseRepository[TestPlan]):
    """测试方案仓储：CRUD + 静态用例包维护 + 动态筛选解析"""

    ALLOWED_FILTERS = {"plan_id", "name", "status", "device_id"}

    def __init__(self, session: AsyncSession):
        super().__init__(TestPlan, session)

    async def get_by_plan_id_str(self, plan_id: str) -> Optional[TestPlan]:
        """按业务 plan_id 获取（预加载用例包）"""
        result = await self.session.execute(
            select(TestPlan)
            .options(selectinload(TestPlan.cases).selectinload(TestPlanCase.test_case))
            .where(TestPlan.plan_id == plan_id)
        )
        return result.scalar_one_or_none()

    async def list_plans(
        self,
        page: int = 1,
        page_size: int = 20,
        status: Optional[str] = None,
        keyword: Optional[str] = None,
    ) -> Tuple[List[TestPlan], int]:
        """分页列方案（含静态用例计数）"""
        query = select(TestPlan).options(selectinload(TestPlan.cases))
        count_query = select(func.count(TestPlan.id))
        if status:
            query = query.where(TestPlan.status == status)
            count_query = count_query.where(TestPlan.status == status)
        if keyword:
            like = f"%{keyword}%"
            cond = or_(TestPlan.name.ilike(like), TestPlan.plan_id.ilike(like), TestPlan.objective.ilike(like))
            query = query.where(cond)
            count_query = count_query.where(cond)
        query = query.order_by(TestPlan.created_at.desc())
        return await self._paginate(query, count_query, page, page_size)

    async def delete_by_plan_id_str(self, plan_id: str) -> bool:
        """按业务 plan_id 删除（级联清关联）"""
        plan = await self.get_by_plan_id_str(plan_id)
        if not plan:
            return False
        await self.session.delete(plan)
        return True

    # ---- 静态用例包 ----

    async def replace_cases(self, plan_db_id: int, items: Sequence[dict]) -> List[TestPlanCase]:
        """全量替换静态用例列表（service 层已校验用例存在性与去重）"""
        await self.session.execute(
            delete(TestPlanCase).where(TestPlanCase.plan_id == plan_db_id)
        )
        rows = [
            TestPlanCase(
                plan_id=plan_db_id,
                test_case_id=item["test_case_id"],
                seq=item.get("seq", index + 1),
                note=item.get("note"),
            )
            for index, item in enumerate(items)
        ]
        self.session.add_all(rows)
        await self.session.flush()
        return rows

    # ---- 动态筛选解析 ----

    async def resolve_dynamic_cases(self, dynamic_filter: Optional[dict]) -> List[TestCase]:
        """按 dynamic_filter 解析用例（service 层已校验枚举白名单）。

        规则：statuses 默认 ["已激活"]；废弃一律排除；keyword 模糊匹配 case_id/case_name；
        按模块、用例 ID 稳定排序。白名单字段：modules/priorities/case_types/keyword/statuses。
        """
        dynamic_filter = dynamic_filter or {}
        # 防误纳全量：完全没有任何筛选条件（也无显式 statuses）时，动态轨道不贡献用例。
        # 动态筛选的意义是"按条件圈选"，空条件等价于未配置而不是"全部"。
        has_criteria = any(
            dynamic_filter.get(k) for k in ("modules", "priorities", "case_types", "keyword")
        )
        if not has_criteria and not dynamic_filter.get("statuses"):
            return []
        statuses = dynamic_filter.get("statuses") or [CaseStatus.ACTIVE.value]
        query = select(TestCase).where(
            TestCase.status.in_(statuses),
            TestCase.status != CaseStatus.DEPRECATED,
        )
        modules = dynamic_filter.get("modules") or []
        if modules:
            query = query.where(TestCase.module.in_(modules))
        priorities = dynamic_filter.get("priorities") or []
        if priorities:
            query = query.where(TestCase.priority.in_(priorities))
        case_types = dynamic_filter.get("case_types") or []
        if case_types:
            query = query.where(TestCase.case_type.in_(case_types))
        keyword = (dynamic_filter.get("keyword") or "").strip()
        if keyword:
            like = f"%{keyword}%"
            query = query.where(or_(TestCase.case_id.ilike(like), TestCase.case_name.ilike(like)))
        query = query.order_by(TestCase.module, TestCase.case_id)
        result = await self.session.execute(query)
        return list(result.scalars().all())
