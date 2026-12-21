"""
资源租约 Repository

提供基于 PostgreSQL 原子 upsert 的租约获取/释放/续约/回收：
- 同一 (resource_type, resource_id) 只允许一个未过期的执行持有；
- 过期租约或同一执行再次获取时允许接管/续租；
- 被其他未过期执行持有时抛出 ResourceBusyError（HTTP 409 / 用例 skipped）。

事务由调用方控制（与 BaseRepository 一致，仅执行语句，不 commit）。
调用方必须在执行前 commit，保证其他进程能立即看到租约。
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ResourceBusyError
from app.models.resource_lease import ResourceLease
from app.repositories.base import BaseRepository

DEFAULT_LEASE_TTL_SECONDS = 7200

# acquire / renew 返回的租约列（保持顺序与 Lease 字段一致）
_LEASE_COLUMNS = (
    ResourceLease.resource_type,
    ResourceLease.resource_id,
    ResourceLease.execution_id,
    ResourceLease.lease_token,
    ResourceLease.expires_at,
)


@dataclass(frozen=True)
class Lease:
    """一次成功获取/续约后返回的租约快照"""

    resource_type: str
    resource_id: str
    execution_id: int
    token: str
    expires_at: datetime


def _utcnow(now: Optional[datetime] = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _lease_from_row(row) -> Lease:
    return Lease(
        resource_type=row.resource_type,
        resource_id=row.resource_id,
        execution_id=row.execution_id,
        token=str(row.lease_token),
        expires_at=row.expires_at,
    )


class ResourceLeaseRepository(BaseRepository[ResourceLease]):
    """资源租约仓储"""

    def __init__(self, session: AsyncSession):
        super().__init__(ResourceLease, session)

    async def acquire(
        self,
        resource_type: str,
        resource_id: str,
        execution_id: int,
        ttl: int = DEFAULT_LEASE_TTL_SECONDS,
        *,
        now: Optional[datetime] = None,
    ) -> Lease:
        """原子获取租约。

        通过 `INSERT ... ON CONFLICT DO UPDATE ... WHERE expired OR same execution`
        在一条语句内完成"插入 / 接管过期 / 同执行重入"，避免 check-then-act 竞态。

        Raises:
            ResourceBusyError: 资源被其他未过期执行持有。
        """
        if not resource_type or not resource_id:
            raise ValueError("resource_type/resource_id must be non-empty")
        if ttl <= 0:
            raise ValueError("ttl must be positive")

        current = _utcnow(now)
        expires_at = current + timedelta(seconds=int(ttl))
        token = str(uuid.uuid4())

        stmt = (
            pg_insert(ResourceLease)
            .values(
                resource_type=resource_type,
                resource_id=resource_id,
                execution_id=execution_id,
                lease_token=token,
                expires_at=expires_at,
            )
            .on_conflict_do_update(
                index_elements=[
                    ResourceLease.resource_type,
                    ResourceLease.resource_id,
                ],
                set_={
                    "execution_id": execution_id,
                    "lease_token": token,
                    "expires_at": expires_at,
                },
                where=(
                    (ResourceLease.expires_at <= current)
                    | (ResourceLease.execution_id == execution_id)
                ),
            )
            .returning(*_LEASE_COLUMNS)
        )

        # 极端竞态（冲突行刚好被删除）时重试一次，避免把可获取误报为忙。
        for _ in range(2):
            result = await self.session.execute(stmt)
            row = result.first()
            if row is not None:
                return _lease_from_row(row)

            existing = await self._holder(resource_type, resource_id)
            if existing is None:
                # 行已消失，重试插入。
                continue

            raise ResourceBusyError(
                f"资源 {resource_type}:{resource_id} 正被执行 "
                f"{existing.execution_id} 占用，租约到期时间 {existing.expires_at}",
                details={
                    "resource_type": resource_type,
                    "resource_id": resource_id,
                    "holder_execution_id": existing.execution_id,
                    "expires_at": (
                        existing.expires_at.isoformat()
                        if existing.expires_at is not None
                        else None
                    ),
                },
            )

        existing = await self._holder(resource_type, resource_id)
        holder = existing.execution_id if existing is not None else None
        raise ResourceBusyError(
            f"资源 {resource_type}:{resource_id} 获取失败（并发竞争）",
            details={
                "resource_type": resource_type,
                "resource_id": resource_id,
                "holder_execution_id": holder,
            },
        )

    async def _holder(self, resource_type: str, resource_id: str):
        """读取当前持租约的行（执行 ID/到期时间）；不存在返回 None。"""
        return (
            await self.session.execute(
                select(
                    ResourceLease.execution_id,
                    ResourceLease.expires_at,
                ).where(
                    ResourceLease.resource_type == resource_type,
                    ResourceLease.resource_id == resource_id,
                )
            )
        ).first()

    async def release(
        self,
        token: str,
        *,
        execution_id: Optional[int] = None,
    ) -> bool:
        """按令牌释放租约；令牌不存在时返回 False。

        execution_id 可选，用于额外约束只能释放自己执行的租约。
        """
        if not token:
            return False
        stmt = delete(ResourceLease).where(ResourceLease.lease_token == token)
        if execution_id is not None:
            stmt = stmt.where(ResourceLease.execution_id == execution_id)
        result = await self.session.execute(stmt)
        return (result.rowcount or 0) > 0

    async def release_by_execution(self, execution_id: int) -> int:
        """释放某次执行持有的全部租约（含中断恢复前旧 worker 遗留的令牌）。"""
        if execution_id is None:
            return 0
        result = await self.session.execute(
            delete(ResourceLease).where(ResourceLease.execution_id == execution_id)
        )
        return result.rowcount or 0

    async def renew(
        self,
        token: str,
        ttl: int = DEFAULT_LEASE_TTL_SECONDS,
        *,
        now: Optional[datetime] = None,
    ) -> Optional[Lease]:
        """续约；令牌不存在或已过期时返回 None（过期租约不可复活）。"""
        if not token:
            return None
        if ttl <= 0:
            raise ValueError("ttl must be positive")

        current = _utcnow(now)
        expires_at = current + timedelta(seconds=int(ttl))
        stmt = (
            update(ResourceLease)
            .where(
                ResourceLease.lease_token == token,
                ResourceLease.expires_at > current,
            )
            .values(expires_at=expires_at)
            .returning(*_LEASE_COLUMNS)
        )
        row = (await self.session.execute(stmt)).first()
        if row is None:
            return None
        return _lease_from_row(row)

    async def reap_expired(self, *, now: Optional[datetime] = None) -> int:
        """删除所有已过期租约，返回回收数量。"""
        current = _utcnow(now)
        result = await self.session.execute(
            delete(ResourceLease).where(ResourceLease.expires_at <= current)
        )
        return result.rowcount or 0
