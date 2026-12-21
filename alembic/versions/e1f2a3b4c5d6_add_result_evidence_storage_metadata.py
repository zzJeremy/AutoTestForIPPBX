"""add result evidence storage metadata

Revision ID: e1f2a3b4c5d6
Revises: d0e1f2a3c4b5
Create Date: 2026-12-15

R-06：为 result_evidence 增加存储抽象元数据列（storage/uri/sha256/size_bytes/
mime_type），全部可空并带 storage 默认值 inline，兼容既有 payload 行。
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "e1f2a3b4c5d6"
down_revision: Union[str, Sequence[str], None] = "d0e1f2a3c4b5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "result_evidence",
        sa.Column(
            "storage",
            sa.String(16),
            nullable=True,
            server_default="inline",
            comment="证据存储方式 inline/local/s3",
        ),
    )
    op.add_column(
        "result_evidence",
        sa.Column(
            "uri",
            sa.String(500),
            nullable=True,
            comment="证据存储位置 URI（本地相对路径或 s3://）",
        ),
    )
    op.add_column(
        "result_evidence",
        sa.Column(
            "sha256",
            sa.String(64),
            nullable=True,
            comment="证据内容 SHA-256",
        ),
    )
    op.add_column(
        "result_evidence",
        sa.Column(
            "size_bytes",
            sa.Integer(),
            nullable=True,
            comment="证据字节数",
        ),
    )
    op.add_column(
        "result_evidence",
        sa.Column(
            "mime_type",
            sa.String(100),
            nullable=True,
            comment="证据 MIME 类型",
        ),
    )


def downgrade() -> None:
    for column in ("mime_type", "size_bytes", "sha256", "uri", "storage"):
        op.drop_column("result_evidence", column)
