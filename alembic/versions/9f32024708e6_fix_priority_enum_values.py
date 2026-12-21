"""fix_priority_enum_values

Revision ID: 9f32024708e6
Revises: f65f11e57d5c
Create Date: 2026-06-29 02:19:37.850546

"""
from typing import Sequence, Union

from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '9f32024708e6'
down_revision: Union[str, Sequence[str], None] = 'f65f11e57d5c'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema - migrate priority enum values from P0_CRITICAL/P1_HIGH/... to P0/P1/P2/P3."""
    # 1. Create new enum type with correct values
    priority_new = postgresql.ENUM(
        'P0', 'P1', 'P2', 'P3',
        name='priority_new', create_type=True
    )
    priority_new.create(op.get_bind(), checkfirst=True)

    # 2. Alter column to use new enum with value mapping
    op.execute("""
        ALTER TABLE test_cases
        ALTER COLUMN priority TYPE priority_new
        USING CASE priority::text
            WHEN 'P0_CRITICAL' THEN 'P0'::priority_new
            WHEN 'P1_HIGH' THEN 'P1'::priority_new
            WHEN 'P2_MEDIUM' THEN 'P2'::priority_new
            WHEN 'P3_LOW' THEN 'P3'::priority_new
            ELSE 'P2'::priority_new
        END
    """)

    # 3. Drop old enum type
    op.execute("DROP TYPE IF EXISTS priority")

    # 4. Rename new enum to original name
    op.execute("ALTER TYPE priority_new RENAME TO priority")


def downgrade() -> None:
    """Downgrade schema - revert priority enum values."""
    # 1. Create old enum type
    priority_old = postgresql.ENUM(
        'P0_CRITICAL', 'P1_HIGH', 'P2_MEDIUM', 'P3_LOW',
        name='priority_old', create_type=True
    )
    priority_old.create(op.get_bind(), checkfirst=True)

    # 2. Alter column to use old enum with value mapping
    op.execute("""
        ALTER TABLE test_cases
        ALTER COLUMN priority TYPE priority_old
        USING CASE priority::text
            WHEN 'P0' THEN 'P0_CRITICAL'::priority_old
            WHEN 'P1' THEN 'P1_HIGH'::priority_old
            WHEN 'P2' THEN 'P2_MEDIUM'::priority_old
            WHEN 'P3' THEN 'P3_LOW'::priority_old
            ELSE 'P2_MEDIUM'::priority_old
        END
    """)

    # 3. Drop new enum type
    op.execute("DROP TYPE IF EXISTS priority")

    # 4. Rename old enum to original name
    op.execute("ALTER TYPE priority_old RENAME TO priority")
