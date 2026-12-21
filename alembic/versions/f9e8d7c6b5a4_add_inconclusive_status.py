"""add inconclusive status and execution counter

Revision ID: f9e8d7c6b5a4
Revises: b7c8d9e0f1a2
Create Date: 2026-11-28

新增 INCONCLUSIVE 结果状态（执行完成但关键判据无证据），
并为 test_executions 增加 inconclusive_count 统计列。
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f9e8d7c6b5a4"
down_revision: Union[str, Sequence[str], None] = "b7c8d9e0f1a2"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        # 枚举加值必须在事务外提交（PG 允许 ADD VALUE，但不能同事务使用新值）。
        with op.get_context().autocommit_block():
            # SQLAlchemy SAEnum 默认按枚举名入库（PASSED/FAILED/...），此处同样用大写名。
            op.execute("ALTER TYPE resultstatus ADD VALUE IF NOT EXISTS 'INCONCLUSIVE'")

    op.add_column(
        "test_executions",
        sa.Column(
            "inconclusive_count",
            sa.Integer(),
            nullable=False,
            server_default="0",
            comment="证据不足数",
        ),
    )


def downgrade() -> None:
    op.drop_column("test_executions", "inconclusive_count")
    # PostgreSQL 不支持删除枚举值；保留 inconclusive 以避免破坏历史结果。
