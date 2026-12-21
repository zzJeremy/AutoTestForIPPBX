"""
数据库 Repository 基础类
提供通用的 CRUD 操作
"""

import logging
from typing import ClassVar, Generic, List, Optional, Set, Type, TypeVar

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import Base

logger = logging.getLogger(__name__)

ModelType = TypeVar("ModelType", bound=Base)


class BaseRepository(Generic[ModelType]):
    """Repository 基类

    子类应定义 ALLOWED_FILTERS 类变量来指定允许的过滤字段白名单。
    如果未定义，则默认使用模型的所有列作为允许的过滤字段。
    """

    # 允许的过滤字段白名单（子类重写）
    ALLOWED_FILTERS: ClassVar[Set[str]] = set()

    def __init__(self, model: Type[ModelType], session: AsyncSession):
        self.model = model
        self.session = session

    def _get_allowed_filters(self) -> Set[str]:
        """获取允许的过滤字段集合"""
        if self.ALLOWED_FILTERS:
            return self.ALLOWED_FILTERS
        # 默认使用模型的所有列名
        return set(self.model.__table__.columns.keys())

    def _apply_equality_filters(self, query, filters, count_query=None):
        """按白名单把等值过滤条件同时应用到列表与计数查询。

        值为 None 的条件忽略（与既有分页语义一致）；未知字段告警后跳过。
        """
        allowed = self._get_allowed_filters()
        for key, value in filters.items():
            if value is None:
                continue
            if key not in allowed:
                logger.warning(
                    f"Invalid filter field '{key}' for model {self.model.__name__}, ignoring"
                )
                continue
            column = getattr(self.model, key, None)
            if column is None:
                continue
            query = query.where(column == value)
            if count_query is not None:
                count_query = count_query.where(column == value)
        return query, count_query

    async def _paginate(self, query, count_query, page: int, page_size: int):
        """执行分页查询并返回 ``(items, total)``。"""
        offset = (page - 1) * page_size
        result = await self.session.execute(query.offset(offset).limit(page_size))
        items = list(result.scalars().all())
        count_result = await self.session.execute(count_query)
        total = count_result.scalar() or 0
        return items, total

    async def create(self, *, refresh: bool = True, **kwargs) -> ModelType:
        """创建记录

        注意 (DEBT-002 修复)：仅 flush 不 commit，事务由 service 层统一控制，
        以支持多操作原子组合。flush 保证实例主键可用（refresh 可读到行）。

        ``refresh=False`` 可跳过插入后的额外 SELECT；调用方需自行提供/填充
        除主键外的必需字段（如显式时间戳），避免访问过期属性触发懒加载。
        """
        instance = self.model(**kwargs)
        self.session.add(instance)
        await self.session.flush()
        if refresh:
            await self.session.refresh(instance)
        return instance

    async def get(self, id: int) -> Optional[ModelType]:
        """按 ID 获取"""
        result = await self.session.execute(
            select(self.model).where(self.model.id == id)
        )
        return result.scalar_one_or_none()

    async def get_by(self, **filters) -> Optional[ModelType]:
        """按条件获取单条"""
        query = select(self.model)
        allowed = self._get_allowed_filters()
        for key, value in filters.items():
            if key not in allowed:
                logger.warning(f"Invalid filter field '{key}' for model {self.model.__name__}")
                continue
            column = getattr(self.model, key, None)
            if column is not None:
                query = query.where(column == value)
        result = await self.session.execute(query)
        return result.scalar_one_or_none()

    async def list(
        self,
        page: int = 1,
        page_size: int = 20,
        order_by: Optional[str] = None,
        descending: bool = True,
        **filters,
    ) -> tuple[List[ModelType], int]:
        """分页列表查询，返回 (items, total)"""
        # 构建查询
        query = select(self.model)
        count_query = select(func.count()).select_from(self.model)

        # 应用过滤（仅允许白名单字段）
        allowed = self._get_allowed_filters()
        query, count_query = self._apply_equality_filters(query, filters, count_query)

        # 排序
        if order_by:
            if order_by not in allowed:
                logger.warning(f"Invalid order_by field '{order_by}' for model {self.model.__name__}, ignoring")
            else:
                order_col = getattr(self.model, order_by, None)
                if order_col is not None:
                    query = query.order_by(order_col.desc() if descending else order_col.asc())
        else:
            query = query.order_by(self.model.id.desc())

        return await self._paginate(query, count_query, page, page_size)

    async def update(self, id: int, **kwargs) -> Optional[ModelType]:
        """更新记录

        注意 (DEBT-002 修复)：仅 flush 不 commit，事务由 service 层控制。
        """
        instance = await self.get(id)
        if not instance:
            return None
        for key, value in kwargs.items():
            if hasattr(instance, key):
                setattr(instance, key, value)
        await self.session.flush()
        await self.session.refresh(instance)
        return instance

    async def delete(self, id: int) -> bool:
        """删除记录

        注意 (DEBT-002 修复)：仅 flush 不 commit，事务由 service 层控制。
        """
        instance = await self.get(id)
        if not instance:
            return False
        await self.session.delete(instance)
        await self.session.flush()
        return True

    async def count(self, **filters) -> int:
        """计数"""
        query = select(func.count()).select_from(self.model)
        query, _ = self._apply_equality_filters(query, filters)
        result = await self.session.execute(query)
        return result.scalar() or 0
