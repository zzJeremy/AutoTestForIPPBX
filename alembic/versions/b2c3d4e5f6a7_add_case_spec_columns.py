"""add case spec columns

Revision ID: b2c3d4e5f6a7
Revises: f9e8d7c6b5a4
Create Date: 2026-11-28

用例场景化：新增 scenario_id / scenario_version / spec_review_status。
步骤本体继续存 test_cases.steps（case-spec-v2 JSON）。
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b2c3d4e5f6a7"
down_revision: Union[str, Sequence[str], None] = "f9e8d7c6b5a4"


def upgrade() -> None:
    op.add_column("test_cases", sa.Column("scenario_id", sa.String(80), nullable=True))
    op.add_column("test_cases", sa.Column("scenario_version", sa.Integer(), nullable=True))
    op.add_column("test_cases", sa.Column("spec_review_status", sa.String(20), nullable=True))
    op.create_index(
        "ix_test_cases_scenario",
        "test_cases",
        ["scenario_id", "scenario_version"],
    )


def downgrade() -> None:
    op.drop_index("ix_test_cases_scenario", table_name="test_cases")
    op.drop_column("test_cases", "spec_review_status")
    op.drop_column("test_cases", "scenario_version")
    op.drop_column("test_cases", "scenario_id")
