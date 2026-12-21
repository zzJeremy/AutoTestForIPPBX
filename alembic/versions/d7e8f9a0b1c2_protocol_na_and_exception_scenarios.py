"""add_protocol_na_enum_and_exception_scenarios_col

Revision ID: d7e8f9a0b1c2
Revises: c4d5e6f7a8b9
Create Date: 2026-07-23 15:30:00.000000

两处变更：
1. protocoltype 枚举新增 "不适用"(NA)，用于非呼叫类用例(设备管理/告警/系统工具)。
2. test_cases 表新增 exception_scenarios JSON 列(可空)，持久化父用例的异常场景设计参考。

"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'd7e8f9a0b1c2'
down_revision: Union[str, Sequence[str], None] = 'c4d5e6f7a8b9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # 1. protocoltype 枚举新增 "不适用" (NA)
    #    IF NOT EXISTS 保证幂等：在已直接 DDL 添加过的库上重跑不会报错。
    op.execute("ALTER TYPE protocoltype ADD VALUE IF NOT EXISTS 'NA'")

    # 2. test_cases 表新增 exception_scenarios JSON 列(可空)
    #    PostgreSQL 原生 JSON；与 ORM 的 JSON 类型对齐。
    op.add_column(
        "test_cases",
        sa.Column(
            "exception_scenarios",
            sa.JSON(),
            nullable=True,
            comment="异常场景列表(设计参考，不参与执行)",
        ),
    )


def downgrade() -> None:
    """Downgrade schema."""
    # 删除列(安全)
    op.drop_column("test_cases", "exception_scenarios")
    # 注意：PostgreSQL 不支持 ALTER TYPE ... DROP VALUE，枚举值 NA 不可移除。
    # 如需完全回退，须重建类型，参见 a1b2c3d4e5f6 迁移的说明。
