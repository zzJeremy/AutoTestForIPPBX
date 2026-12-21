"""add case device binding (multi-DUT cross calls)

Revision ID: c1d2e3f4a5b6
Revises: d5e6f7a8b9c0
Create Date: 2026-11-26 18:00:00

用例级设备绑定：test_cases 新增 caller_device_id / callee_device_id（可空），
支持多台被测设备对呼对测。被叫设备为空或等于主叫设备 = 本机对呼（历史行为）。
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c1d2e3f4a5b6"
down_revision: Union[str, Sequence[str], None] = "d5e6f7a8b9c0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "test_cases",
        sa.Column(
            "caller_device_id",
            sa.Integer(),
            nullable=True,
            comment="主叫侧被测设备 ID（devices.id）；空=执行级设备/唯一设备",
        ),
    )
    op.add_column(
        "test_cases",
        sa.Column(
            "callee_device_id",
            sa.Integer(),
            nullable=True,
            comment="被叫侧被测设备 ID；空或等于主叫设备=本机对呼",
        ),
    )


def downgrade() -> None:
    op.drop_column("test_cases", "callee_device_id")
    op.drop_column("test_cases", "caller_device_id")
