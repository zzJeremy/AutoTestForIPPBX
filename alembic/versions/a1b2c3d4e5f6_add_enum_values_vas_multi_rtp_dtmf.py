"""add_enum_values_vas_multi_rtp_dtmf

Revision ID: a1b2c3d4e5f6
Revises: 9f32024708e6
Create Date: 2026-07-22 18:30:00.000000

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'a1b2c3d4e5f6'
down_revision: Union[str, Sequence[str], None] = '9f32024708e6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema - add new enum labels used by the 102 imported test cases.

    1. module: add VAS ("增值功能", 增值功能) for 增值功能 test cases.
    2. protocoltype: add MULTI ("多协议"), RTP, DTMF for 多协议/RTP/DTMF protocols.

    Uses IF NOT EXISTS semantics so the migration is idempotent on a database
    where these labels were already added directly (e.g. ad-hoc DDL during the
    2026-07-22 case-import session).
    """
    # module enum: 增值功能 / VAS
    op.execute("ALTER TYPE module ADD VALUE IF NOT EXISTS 'VAS'")

    # protocoltype enum: 多协议 / MULTI, RTP, DTMF
    op.execute("ALTER TYPE protocoltype ADD VALUE IF NOT EXISTS 'MULTI'")
    op.execute("ALTER TYPE protocoltype ADD VALUE IF NOT EXISTS 'RTP'")
    op.execute("ALTER TYPE protocoltype ADD VALUE IF NOT EXISTS 'DTMF'")


def downgrade() -> None:
    """Downgrade schema - remove the added enum labels.

    PostgreSQL does NOT support `ALTER TYPE ... DROP VALUE`. Dropping a single
    enum value requires recreating the type (rename -> create new -> convert
    columns -> drop old), which is unsafe when any row still references the value
    (e.g. the imported 增值功能 / 多协议 cases). Therefore this downgrade is a
    no-op by design; to fully revert, restore a pre-migration database dump.
    """
    # Intentionally left empty: DROP VALUE is unsupported and unsafe in PG.
    pass
