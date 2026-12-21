"""test plan tables (test_plans / test_plan_cases) + test_executions.plan_id

Revision ID: b7c8d9e0f1a2
Revises: d2e3f4a5b6c7
Create Date: 2026-11-27 10:00:00

测试方案层：面向测试目标的用例包（回归/冒烟/验收）。
- test_plans：方案元数据（plan_id 业务 ID / name / objective / dynamic_filter / device_id / status）
- test_plan_cases：静态用例包（有序可备注，UNIQUE(plan_id, test_case_id)，随方案级联删除）
- test_executions.plan_id：方案触发来源（String 业务 ID，非空即标识方案触发）
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "b7c8d9e0f1a2"
down_revision: Union[str, Sequence[str], None] = "d2e3f4a5b6c7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "test_plans",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("plan_id", sa.String(length=50), nullable=False, comment="方案ID TP-日期-序号"),
        sa.Column("name", sa.String(length=200), nullable=False, comment="方案名称"),
        sa.Column("objective", sa.Text(), nullable=True, comment="测试目标（回归/冒烟/验收说明）"),
        sa.Column("dynamic_filter", postgresql.JSONB(), nullable=True, comment="动态筛选条件 JSON"),
        sa.Column("device_id", sa.Integer(), nullable=True, comment="默认执行设备 ID"),
        sa.Column("execution_config", postgresql.JSONB(), nullable=True, comment="执行配置 JSON（v1 预留）"),
        sa.Column(
            "status",
            sa.Enum("DRAFT", "ACTIVE", "DEPRECATED", name="planstatus"),
            nullable=False,
            server_default="DRAFT",
            comment="方案状态",
        ),
        sa.Column("designer", sa.String(length=100), nullable=True, comment="设计者"),
        sa.Column("remark", sa.Text(), nullable=True, comment="备注"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("plan_id", name="uq_test_plans_plan_id"),
    )
    op.create_index(op.f("ix_test_plans_plan_id"), "test_plans", ["plan_id"], unique=True)

    op.create_table(
        "test_plan_cases",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("plan_id", sa.Integer(), nullable=False, comment="方案 DB ID"),
        sa.Column("test_case_id", sa.Integer(), nullable=False, comment="用例 DB ID"),
        sa.Column("seq", sa.Integer(), nullable=False, server_default="0", comment="顺序"),
        sa.Column("note", sa.String(length=200), nullable=True, comment="本方案内备注"),
        sa.ForeignKeyConstraint(["plan_id"], ["test_plans.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["test_case_id"], ["test_cases.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("plan_id", "test_case_id", name="uq_plan_case"),
    )
    op.create_index("ix_test_plan_cases_plan_seq", "test_plan_cases", ["plan_id", "seq"])

    op.add_column(
        "test_executions",
        sa.Column("plan_id", sa.String(length=50), nullable=True, comment="方案触发来源（业务 ID）"),
    )
    op.create_index("ix_test_executions_plan_id", "test_executions", ["plan_id"])


def downgrade() -> None:
    op.drop_index("ix_test_executions_plan_id", table_name="test_executions")
    op.drop_column("test_executions", "plan_id")
    op.drop_index("ix_test_plan_cases_plan_seq", table_name="test_plan_cases")
    op.drop_table("test_plan_cases")
    op.drop_index(op.f("ix_test_plans_plan_id"), table_name="test_plans")
    op.drop_table("test_plans")
    sa.Enum(name="planstatus").drop(op.get_bind(), checkfirst=True)
