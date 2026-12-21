"""add reversible encrypted device credentials

Revision ID: d5e6f7a8b9c0
Revises: b4c5d6e7f8a9
Create Date: 2026-11-25 00:20:00.000000

Schema-only migration: legacy plaintext/hash columns remain readable for fallback,
and are cleared by the application on the next credential write. No live data is
rewritten by this migration.
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "d5e6f7a8b9c0"
down_revision: Union[str, Sequence[str], None] = "b4c5d6e7f8a9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """新增 SIP/Web 可逆密文列；不迁移或清空历史数据。"""
    op.add_column(
        "devices",
        sa.Column(
            "sip_password_encrypted",
            sa.String(length=512),
            nullable=True,
            comment="SIP 密码可逆密文（enc:v1:，运行链路解密）",
        ),
    )
    op.add_column(
        "devices",
        sa.Column(
            "web_password_encrypted",
            sa.String(length=512),
            nullable=True,
            comment="Web 密码可逆密文（enc:v1:，运行链路解密）",
        ),
    )


def downgrade() -> None:
    """删除可逆密文列；旧 password_hash/明文兼容列保持不变。"""
    op.drop_column("devices", "web_password_encrypted")
    op.drop_column("devices", "sip_password_encrypted")
