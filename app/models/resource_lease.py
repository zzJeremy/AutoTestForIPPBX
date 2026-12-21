"""
资源租约模型

用于在多个 worker/批次之间串行化对独占资源的访问（设备、分机号等）。
同一 (resource_type, resource_id) 在任意时刻最多只有一条租约记录；
执行结束或租约过期后由 Repository 释放/回收。
"""

from datetime import datetime

from sqlalchemy import DateTime, Index, Integer, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class ResourceLease(Base, TimestampMixin):
    """资源租约表"""

    __tablename__ = "resource_leases"
    __table_args__ = (
        UniqueConstraint(
            "resource_type",
            "resource_id",
            name="uq_resource_leases_resource",
        ),
        Index("ix_resource_leases_execution_id", "execution_id"),
        Index("ix_resource_leases_expires_at", "expires_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    resource_type: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="资源类型（device/extension 等）"
    )
    resource_id: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="资源标识（设备键/分机号等）"
    )
    execution_id: Mapped[int] = mapped_column(
        Integer, nullable=False, comment="持有租约的执行记录 ID"
    )
    lease_token: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), nullable=False, unique=True, comment="租约令牌（UUID）"
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, comment="租约到期时间"
    )

    def __repr__(self) -> str:
        return (
            f"<ResourceLease(type={self.resource_type}, id={self.resource_id}, "
            f"execution={self.execution_id})>"
        )
