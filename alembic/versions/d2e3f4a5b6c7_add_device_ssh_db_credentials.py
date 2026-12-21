"""device per-access credentials (ssh/db) for config-effect checks

Revision ID: d2e3f4a5b6c7
Revises: c1d2e3f4a5b6
Create Date: 2026-11-27 01:35:00

设备能力检查凭据：devices 新增 SSH（ssh_user/ssh_port/ssh_password_encrypted）
与设备 MySQL（db_user/db_port/db_password_encrypted）字段，主机复用设备 IP。
用于"SSH 到主控检查配置生效 + 直连 ippbx 库做生效判据/号码字冠采集"。
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d2e3f4a5b6c7"
down_revision: Union[str, Sequence[str], None] = "c1d2e3f4a5b6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("devices", sa.Column("ssh_user", sa.String(length=50), nullable=True, comment="SSH 账号（主控运维）"))
    op.add_column("devices", sa.Column("ssh_port", sa.Integer(), nullable=True, comment="SSH 端口（默认 22）"))
    op.add_column(
        "devices",
        sa.Column("ssh_password", sa.String(length=100), nullable=True, comment="SSH 密码历史明文兼容列（新写入清空）"),
    )
    op.add_column(
        "devices",
        sa.Column("ssh_password_encrypted", sa.String(length=512), nullable=True, comment="SSH 密码可逆密文（enc:v1:，检查链路解密）"),
    )
    op.add_column("devices", sa.Column("db_user", sa.String(length=50), nullable=True, comment="设备 MySQL 账号（ippbx 库）"))
    op.add_column("devices", sa.Column("db_port", sa.Integer(), nullable=True, comment="设备 MySQL 端口（默认 3306，主机=设备 IP）"))
    op.add_column(
        "devices",
        sa.Column("db_password", sa.String(length=100), nullable=True, comment="设备 MySQL 密码历史明文兼容列（新写入清空）"),
    )
    op.add_column(
        "devices",
        sa.Column("db_password_encrypted", sa.String(length=512), nullable=True, comment="设备 MySQL 密码可逆密文（enc:v1:，检查链路解密）"),
    )


def downgrade() -> None:
    op.drop_column("devices", "db_password_encrypted")
    op.drop_column("devices", "db_password")
    op.drop_column("devices", "db_port")
    op.drop_column("devices", "db_user")
    op.drop_column("devices", "ssh_password_encrypted")
    op.drop_column("devices", "ssh_password")
    op.drop_column("devices", "ssh_port")
    op.drop_column("devices", "ssh_user")
