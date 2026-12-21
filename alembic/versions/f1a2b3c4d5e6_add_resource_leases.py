"""add_resource_leases

0B.5 资源租约（最小可用版本）：
- 新增 resource_leases 表，用于在并发 worker/批次之间串行化设备与分机号；
- 唯一约束 (resource_type, resource_id) 保证同一资源只有一个未过期持有者；
- lease_token 唯一，支持按令牌释放/续约；
- 附 execution_id / expires_at 索引，便于按执行排查与过期回收。

仅新增表与索引，不修改/删除既有数据。

Revision ID: f1a2b3c4d5e6
Revises: e8f9a0b1c2d3
Create Date: 2026-11-24 00:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'f1a2b3c4d5e6'
down_revision: Union[str, Sequence[str], None] = 'e8f9a0b1c2d3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'resource_leases',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column(
            'resource_type', sa.String(length=32), nullable=False,
            comment='资源类型（device/extension 等）',
        ),
        sa.Column(
            'resource_id', sa.String(length=128), nullable=False,
            comment='资源标识（设备键/分机号等）',
        ),
        sa.Column(
            'execution_id', sa.Integer(), nullable=False,
            comment='持有租约的执行记录 ID',
        ),
        sa.Column(
            'lease_token', postgresql.UUID(as_uuid=False), nullable=False,
            comment='租约令牌（UUID）',
        ),
        sa.Column(
            'expires_at', sa.DateTime(timezone=True), nullable=False,
            comment='租约到期时间',
        ),
        sa.Column(
            'created_at', sa.DateTime(timezone=True),
            server_default=sa.text('now()'), nullable=False,
        ),
        sa.Column(
            'updated_at', sa.DateTime(timezone=True),
            server_default=sa.text('now()'), nullable=False,
        ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint(
            'resource_type', 'resource_id',
            name='uq_resource_leases_resource',
        ),
        sa.UniqueConstraint('lease_token', name='uq_resource_leases_lease_token'),
    )
    op.create_index(
        'ix_resource_leases_execution_id',
        'resource_leases',
        ['execution_id'],
    )
    op.create_index(
        'ix_resource_leases_expires_at',
        'resource_leases',
        ['expires_at'],
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_resource_leases_expires_at', table_name='resource_leases')
    op.drop_index('ix_resource_leases_execution_id', table_name='resource_leases')
    op.drop_table('resource_leases')
