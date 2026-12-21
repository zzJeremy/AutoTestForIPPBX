"""add_device_model_unified_gateway

Revision ID: e8f9a0b1c2d3
Revises: d7e8f9a0b1c2
Create Date: 2026-11-23 14:00:00.000000

devicemodel 枚举新增统一网关型号与“其他”：
  PBX_2U = "IPPBX-2U统一网关"
  PBX_3U = "IPPBX-3U统一网关"
  PBX_4U = "IPPBX-4U统一网关"
  OTHER = "其他"
（SQLAlchemy SAEnum 以枚举 name 入库，故此处添加的是 name。）
"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'e8f9a0b1c2d3'
down_revision: Union[str, Sequence[str], None] = 'd7e8f9a0b1c2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # IF NOT EXISTS 保证幂等。
    for label in ("PBX_2U", "PBX_3U", "PBX_4U", "OTHER"):
        op.execute(f"ALTER TYPE devicemodel ADD VALUE IF NOT EXISTS '{label}'")


def downgrade() -> None:
    """Downgrade schema."""
    # PostgreSQL 不支持 ALTER TYPE ... DROP VALUE，枚举值不可移除。
    # 如需完全回退，须重建类型，参见 a1b2c3d4e5f6 迁移的说明。
    pass
