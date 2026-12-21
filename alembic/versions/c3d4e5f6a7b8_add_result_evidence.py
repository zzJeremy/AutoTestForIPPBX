"""add result evidence

Revision ID: c3d4e5f6a7b8
Revises: b2c3d4e5f6a7
Create Date: 2026-11-28

新增 result_evidence 表：每条判据/验证器的执行证据落库，
PASSED 必须能追溯到证据。
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c3d4e5f6a7b8"
down_revision: Union[str, Sequence[str], None] = "b2c3d4e5f6a7"


def upgrade() -> None:
    op.create_table(
        "result_evidence",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("result_id", sa.Integer(), nullable=True, comment="关联的 test_results 行"),
        sa.Column("execution_id", sa.Integer(), nullable=False, comment="执行记录 ID"),
        sa.Column("test_case_id", sa.Integer(), nullable=False, comment="用例 ID"),
        sa.Column("assertion_id", sa.String(80), nullable=False, comment="判据 ID"),
        sa.Column("assertion_type", sa.String(30), nullable=False, comment="判据类型/验证器"),
        sa.Column("status", sa.String(20), nullable=False, comment="pass/fail/missing/inconclusive/skipped"),
        sa.Column("source", sa.String(40), nullable=True, comment="证据来源"),
        sa.Column("payload", sa.JSON(), nullable=True, comment="原始证据载荷"),
        sa.Column("digest", sa.String(64), nullable=True, comment="载荷摘要"),
        sa.Column("step_index", sa.Integer(), nullable=True, comment="关联步骤序号"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["result_id"], ["test_results.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_result_evidence_execution", "result_evidence", ["execution_id"])
    op.create_index("ix_result_evidence_case", "result_evidence", ["test_case_id"])


def downgrade() -> None:
    op.drop_index("ix_result_evidence_case", table_name="result_evidence")
    op.drop_index("ix_result_evidence_execution", table_name="result_evidence")
    op.drop_table("result_evidence")
