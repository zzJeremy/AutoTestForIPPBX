"""add_device_password_hash

SEC-003 修复：为 devices 表新增 password_hash 列，存储 bcrypt 哈希后的 SIP 密码。
保留原 sip_password / web_password 列以兼容历史数据，新写入应使用 password_hash。

Revision ID: b3c4d5e6f7a8
Revises: a1b2c3d4e5f6
Create Date: 2026-07-22 19:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'b3c4d5e6f7a8'
down_revision: Union[str, Sequence[str], None] = 'a1b2c3d4e5f6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema: 新增 devices.password_hash 列。"""
    op.add_column(
        'devices',
        sa.Column(
            'password_hash',
            sa.String(length=255),
            nullable=True,
            comment='SIP 密码哈希（bcrypt）',
        ),
    )


def downgrade() -> None:
    """Downgrade schema: 删除 devices.password_hash 列。"""
    op.drop_column('devices', 'password_hash')
