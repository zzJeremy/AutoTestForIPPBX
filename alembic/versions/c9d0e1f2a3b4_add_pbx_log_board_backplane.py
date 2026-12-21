"""add pbx log board backplane/main slot

Revision ID: c9d0e1f2a3b4
Revises: b8c9d0e1f2a3
Create Date: 2026-11-29

板位探测需要记录主控同网段背板地址与主控槽位，用于 disp=2 默认落点：
主控直送平台接收端；接口板默认送主控 relay。使用 IF NOT EXISTS 兼容
已先应用 b8c9d0e1f2a3 的库。
"""

from typing import Sequence, Union

from alembic import op

revision: str = "c9d0e1f2a3b4"
down_revision: Union[str, Sequence[str], None] = "b8c9d0e1f2a3"


def upgrade() -> None:
    op.execute(
        "ALTER TABLE pbx_log_boards ADD COLUMN IF NOT EXISTS backplane_ip VARCHAR(50)"
    )
    op.execute(
        "ALTER TABLE pbx_log_boards ADD COLUMN IF NOT EXISTS main_slot INTEGER"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE pbx_log_boards DROP COLUMN IF EXISTS main_slot")
    op.execute("ALTER TABLE pbx_log_boards DROP COLUMN IF EXISTS backplane_ip")
