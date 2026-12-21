"""func017_jsonb_fk_index_n007

Sprint G-P1 综合迁移：
- FUNC-017: test_executions.device_config 列类型 String → JSONB
- FK 索引: 为 test_results.execution_id、test_results.test_case_id、
  signaling_traces.execution_id、signaling_traces.result_id 添加索引
- N007: test_executions 新增 last_step_index / checkpoint_at 字段，支持断点续跑
- F003: 新建 settings 表持久化系统设置

Revision ID: c4d5e6f7a8b9
Revises: b3c4d5e6f7a8
Create Date: 2026-07-22 20:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'c4d5e6f7a8b9'
down_revision: Union[str, Sequence[str], None] = 'b3c4d5e6f7a8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # ---- FUNC-017: device_config String → JSONB ----
    # 旧数据若是 Python repr 写入（如 "{'key': 'value'}"），需要先修复为 JSON 格式
    # 使用 REPLACE 将单引号替换为双引号，然后转换为 JSONB
    op.execute("""
        UPDATE test_executions 
        SET device_config = REPLACE(REPLACE(device_config, '''', '"'), '"', '"')
        WHERE device_config LIKE '{%}' 
        AND device_config NOT LIKE '{"%'
    """)
    op.alter_column(
        'test_executions',
        'device_config',
        existing_type=sa.String(),
        type_=postgresql.JSONB(astext_type=sa.Text()),
        existing_nullable=True,
        existing_comment='设备配置 JSON',
        postgresql_using="NULLIF(device_config, '')::jsonb",
    )

    # ---- FK 索引（PERF：大数据量 FK 查询加速） ----
    op.create_index(
        'ix_test_results_execution_id',
        'test_results',
        ['execution_id'],
    )
    op.create_index(
        'ix_test_results_test_case_id',
        'test_results',
        ['test_case_id'],
    )
    op.create_index(
        'ix_signaling_traces_execution_id',
        'signaling_traces',
        ['execution_id'],
    )
    op.create_index(
        'ix_signaling_traces_result_id',
        'signaling_traces',
        ['result_id'],
    )

    # ---- N007: 测试执行 checkpoint 字段 ----
    op.add_column(
        'test_executions',
        sa.Column(
            'last_step_index',
            sa.Integer(),
            nullable=False,
            server_default='0',
            comment='最近完成的步骤序号（断点续跑用）',
        ),
    )
    op.add_column(
        'test_executions',
        sa.Column(
            'checkpoint_at',
            sa.DateTime(timezone=True),
            nullable=True,
            comment='最近一次 checkpoint 写入时间',
        ),
    )

    # ---- F003: 系统设置表 ----
    op.create_table(
        'settings',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('key', sa.String(length=100), nullable=False, comment='设置键'),
        sa.Column('value', sa.Text(), nullable=True, comment='设置值（字符串或 JSON）'),
        sa.Column('category', sa.String(length=50), nullable=True, comment='设置分类'),
        sa.Column('description', sa.String(length=255), nullable=True, comment='描述'),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('key'),
    )


def downgrade() -> None:
    """Downgrade schema."""
    # F003
    op.drop_table('settings')

    # N007
    op.drop_column('test_executions', 'checkpoint_at')
    op.drop_column('test_executions', 'last_step_index')

    # FK 索引
    op.drop_index('ix_signaling_traces_result_id', table_name='signaling_traces')
    op.drop_index('ix_signaling_traces_execution_id', table_name='signaling_traces')
    op.drop_index('ix_test_results_test_case_id', table_name='test_results')
    op.drop_index('ix_test_results_execution_id', table_name='test_results')

    # FUNC-017
    op.alter_column(
        'test_executions',
        'device_config',
        existing_type=postgresql.JSONB(astext_type=sa.Text()),
        type_=sa.String(),
        existing_nullable=True,
        existing_comment='设备配置 JSON',
    )
