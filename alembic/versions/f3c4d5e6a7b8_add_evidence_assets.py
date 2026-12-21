"""add evidence assets registry

Revision ID: f3c4d5e6a7b8
Revises: e1f2a3b4c5d6
Create Date: 2026-12-16

R-06 follow-up：新增 evidence_assets 表，统一登记截图/PCAP/PBX 日志归档/SIPp
日志等非判据二进制与归档证据的存储元数据；只新增表，不修改既有表/数据。
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "f3c4d5e6a7b8"
down_revision: Union[str, Sequence[str], None] = "e1f2a3b4c5d6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "evidence_assets",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("execution_id", sa.Integer(), nullable=False, comment="执行记录 ID"),
        sa.Column("result_id", sa.Integer(), nullable=True, comment="关联的 test_results 行"),
        sa.Column("test_case_id", sa.Integer(), nullable=True, comment="用例 ID"),
        sa.Column(
            "kind",
            sa.String(32),
            nullable=False,
            comment="证据资产类型 screenshot/pcap/pbx_log_archive/sipp_log/other",
        ),
        sa.Column(
            "storage",
            sa.String(16),
            nullable=False,
            server_default="local",
            comment="证据存储方式 local/s3",
        ),
        sa.Column(
            "uri",
            sa.String(500),
            nullable=True,
            comment="证据存储位置 URI（本地相对路径或 s3://）",
        ),
        sa.Column("sha256", sa.String(64), nullable=True, comment="证据内容 SHA-256"),
        sa.Column("size_bytes", sa.Integer(), nullable=True, comment="证据字节数"),
        sa.Column("mime_type", sa.String(100), nullable=True, comment="证据 MIME 类型"),
        sa.Column(
            "original_path",
            sa.String(500),
            nullable=True,
            comment="旧本地证据原始路径（审计/回填用）",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["result_id"], ["test_results.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_evidence_assets_execution_id", "evidence_assets", ["execution_id"]
    )
    op.create_index("ix_evidence_assets_result_id", "evidence_assets", ["result_id"])
    op.create_index(
        "ix_evidence_assets_test_case_id", "evidence_assets", ["test_case_id"]
    )
    op.create_index("ix_evidence_assets_kind", "evidence_assets", ["kind"])
    op.create_index("ix_evidence_assets_sha256", "evidence_assets", ["sha256"])


def downgrade() -> None:
    op.drop_index("ix_evidence_assets_sha256", table_name="evidence_assets")
    op.drop_index("ix_evidence_assets_kind", table_name="evidence_assets")
    op.drop_index("ix_evidence_assets_test_case_id", table_name="evidence_assets")
    op.drop_index("ix_evidence_assets_result_id", table_name="evidence_assets")
    op.drop_index("ix_evidence_assets_execution_id", table_name="evidence_assets")
    op.drop_table("evidence_assets")
