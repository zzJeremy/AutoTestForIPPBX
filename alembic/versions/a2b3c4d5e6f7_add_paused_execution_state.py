"""add paused execution state and resumable case ids

F011/F012:
- ``executionstatus`` 增加 ``PAUSED`` 标签；
- ``test_executions.test_case_ids`` 保存规范后的执行计划顺序，确保首个用例
  完成前暂停也能继续，并让顺序/并发交错批次的 checkpoint 按实际执行顺序切片。

Downgrade safety:
- PostgreSQL 不支持 ``ALTER TYPE ... DROP VALUE``，因此 downgrade 会在确认
  没有 ``status='PAUSED'`` 的行之后，先锁表、重建枚举、转换列，最后删除
  ``test_case_ids`` 列；若仍有暂停批次则直接失败并保留全部数据，避免把
  正在暂停的执行截断为非法枚举值。
- 删除 ``test_case_ids`` 会丢弃恢复所需的用例顺序快照，应在确认不再需要
  回退后的恢复能力后执行。整个 downgrade 在 Alembic 事务内完成。

Revision ID: a2b3c4d5e6f7
Revises: f1a2b3c4d5e6
Create Date: 2026-11-24 19:45:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a2b3c4d5e6f7"
down_revision: Union[str, Sequence[str], None] = "f1a2b3c4d5e6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema - add PAUSED and persist the original ordered case ids."""
    op.execute("ALTER TYPE executionstatus ADD VALUE IF NOT EXISTS 'PAUSED'")
    op.add_column(
        "test_executions",
        sa.Column(
            "test_case_ids",
            postgresql.JSONB(),
            nullable=True,
            comment="执行计划用例 ID 顺序（checkpoint 规范顺序）",
        ),
    )


def downgrade() -> None:
    """Safely remove PAUSED, refusing to discard paused executions."""
    # Serialize against pause/resume writers while checking and rebuilding.
    op.execute("LOCK TABLE test_executions IN ACCESS EXCLUSIVE MODE")
    paused_count = op.get_bind().execute(
        sa.text("SELECT COUNT(*) FROM test_executions WHERE status = 'PAUSED'")
    ).scalar_one()
    if paused_count:
        raise RuntimeError(
            f"无法降级：仍有 {paused_count} 个 PAUSED 执行批次；"
            "请先全部 resume 或 stop，再重试 downgrade"
        )

    old_enum = postgresql.ENUM(
        "PENDING",
        "RUNNING",
        "PASSED",
        "FAILED",
        "ERROR",
        "CANCELLED",
        "TIMEOUT",
        name="executionstatus_without_paused",
        create_type=True,
    )
    old_enum.create(op.get_bind(), checkfirst=True)
    op.execute(
        "ALTER TABLE test_executions "
        "ALTER COLUMN status TYPE executionstatus_without_paused "
        "USING status::text::executionstatus_without_paused"
    )
    op.execute("DROP TYPE executionstatus")
    op.execute("ALTER TYPE executionstatus_without_paused RENAME TO executionstatus")
    op.drop_column("test_executions", "test_case_ids")
