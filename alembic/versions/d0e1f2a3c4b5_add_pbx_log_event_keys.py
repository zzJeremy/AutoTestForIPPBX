"""add pbx log event correlation keys

Revision ID: d0e1f2a3c4b5
Revises: c9d0e1f2a3b4
Create Date: 2026-11-29

把 UUID/call_id/CR/E1/channel/CIC/Line 从 parsed JSON 提升为独立列，
用于同一呼叫跨板精确筛选与索引。
"""

from typing import Sequence, Union

from alembic import op

revision: str = "d0e1f2a3c4b5"
down_revision: Union[str, Sequence[str], None] = "c9d0e1f2a3b4"


def upgrade() -> None:
    op.execute(
        "ALTER TABLE pbx_log_events ADD COLUMN IF NOT EXISTS uuid VARCHAR(40)"
    )
    op.execute(
        "ALTER TABLE pbx_log_events ADD COLUMN IF NOT EXISTS call_id VARCHAR(50)"
    )
    op.execute("ALTER TABLE pbx_log_events ADD COLUMN IF NOT EXISTS cr VARCHAR(20)")
    op.execute("ALTER TABLE pbx_log_events ADD COLUMN IF NOT EXISTS e1 VARCHAR(10)")
    op.execute("ALTER TABLE pbx_log_events ADD COLUMN IF NOT EXISTS channel VARCHAR(10)")
    op.execute("ALTER TABLE pbx_log_events ADD COLUMN IF NOT EXISTS cic VARCHAR(20)")
    op.execute("ALTER TABLE pbx_log_events ADD COLUMN IF NOT EXISTS line_no VARCHAR(20)")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_pbx_log_events_session_uuid "
        "ON pbx_log_events (session_id, uuid)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_pbx_log_events_session_call_id "
        "ON pbx_log_events (session_id, call_id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_pbx_log_events_session_line "
        "ON pbx_log_events (session_id, line_no)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_pbx_log_events_session_line")
    op.execute("DROP INDEX IF EXISTS ix_pbx_log_events_session_call_id")
    op.execute("DROP INDEX IF EXISTS ix_pbx_log_events_session_uuid")
    for column in ("line_no", "cic", "channel", "e1", "cr", "call_id", "uuid"):
        op.execute(f"ALTER TABLE pbx_log_events DROP COLUMN IF EXISTS {column}")
