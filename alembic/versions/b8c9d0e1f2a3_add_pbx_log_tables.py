"""add pbx log module tables

Revision ID: b8c9d0e1f2a3
Revises: c3d4e5f6a7b8
Create Date: 2026-11-28

PBX 设备日志模块：单板日志配置快照、用例级采集会话、逐行日志证据、分析结论。
原始日志同时落压缩归档，数据库只保存会话窗口内的相关行。
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "b8c9d0e1f2a3"
down_revision: Union[str, Sequence[str], None] = "c3d4e5f6a7b8"


def upgrade() -> None:
    op.create_table(
        "pbx_log_boards",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("device_id", sa.Integer(), nullable=False, comment="所属被测设备"),
        sa.Column("board_ip", sa.String(50), nullable=False, comment="单板管理/背板 IP"),
        sa.Column("ssh_ip", sa.String(50), nullable=True, comment="SSH 管理地址（线卡管理网）"),
        sa.Column(
            "board_name", sa.String(30), nullable=False, comment="板位名：csu/teu/siu/miu/csu_backup"
        ),
        sa.Column(
            "board_type", sa.String(20), nullable=True, comment="atca-get-board-type 结果"
        ),
        sa.Column("slot", sa.Integer(), nullable=True, comment="硬件板位（atca-get-board-id）"),
        sa.Column("conf_path", sa.String(200), nullable=True, comment="单板日志配置路径"),
        sa.Column("logger_config", sa.JSON(), nullable=True, comment="[Logger] 段解析结果"),
        sa.Column("source_mode", sa.String(20), nullable=True, comment="network/file/cli/unknown"),
        sa.Column("reachable", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True, comment="最近一次探测错误（已脱敏）"),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("device_id", "board_ip", name="uq_pbx_log_boards_device_ip"),
    )
    op.create_index("ix_pbx_log_boards_device", "pbx_log_boards", ["device_id"])

    op.create_table(
        "pbx_log_sessions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("session_key", sa.String(32), nullable=False, comment="接收端会话键"),
        sa.Column("execution_id", sa.Integer(), nullable=False),
        sa.Column("test_case_id", sa.Integer(), nullable=False),
        sa.Column("result_id", sa.Integer(), nullable=True),
        sa.Column("device_id", sa.Integer(), nullable=True),
        sa.Column("case_code", sa.String(50), nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("source_mode", sa.String(20), nullable=False),
        sa.Column("boards", sa.JSON(), nullable=True),
        sa.Column("board_map", sa.JSON(), nullable=True),
        sa.Column("match_keys", sa.JSON(), nullable=True),
        sa.Column("profile", sa.JSON(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("event_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("finding_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("truncated", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("archive_path", sa.String(300), nullable=True),
        sa.Column("archive_sha256", sa.String(64), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("details", sa.JSON(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("session_key", name="uq_pbx_log_sessions_key"),
    )
    op.create_index("ix_pbx_log_sessions_execution", "pbx_log_sessions", ["execution_id"])
    op.create_index("ix_pbx_log_sessions_case", "pbx_log_sessions", ["test_case_id"])
    op.create_index("ix_pbx_log_sessions_status", "pbx_log_sessions", ["status"])

    op.create_table(
        "pbx_log_events",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("session_id", sa.Integer(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=True),
        sa.Column("board", sa.String(30), nullable=True),
        sa.Column("board_ip", sa.String(50), nullable=True),
        sa.Column("board_type", sa.String(20), nullable=True),
        sa.Column("module", sa.String(40), nullable=True),
        sa.Column("level", sa.String(10), nullable=True),
        sa.Column("protocol", sa.String(10), nullable=True),
        sa.Column("message", sa.String(60), nullable=True),
        sa.Column("direction", sa.String(10), nullable=True),
        sa.Column("call_key", sa.String(120), nullable=True),
        sa.Column("caller", sa.String(50), nullable=True),
        sa.Column("callee", sa.String(50), nullable=True),
        sa.Column("line", sa.Text(), nullable=False, comment="日志原文（逐字）"),
        sa.Column("parsed", sa.JSON(), nullable=True),
        sa.Column("packet_id", sa.String(64), nullable=True),
        sa.Column("packet_line", sa.Integer(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["session_id"], ["pbx_log_sessions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_pbx_log_events_session_seq", "pbx_log_events", ["session_id", "seq"])
    op.create_index("ix_pbx_log_events_session_board", "pbx_log_events", ["session_id", "board"])
    op.create_index("ix_pbx_log_events_session_key", "pbx_log_events", ["session_id", "call_key"])
    op.create_index("ix_pbx_log_events_ts", "pbx_log_events", ["ts"])

    op.create_table(
        "pbx_log_findings",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("session_id", sa.Integer(), nullable=False),
        sa.Column("rule_id", sa.String(40), nullable=False),
        sa.Column("severity", sa.String(10), nullable=False, comment="info/warn/error"),
        sa.Column("verdict", sa.String(20), nullable=True, comment="OK/FAIL/INCOMPLETE/SUSPECT"),
        sa.Column("message", sa.Text(), nullable=False, comment="中文结论"),
        sa.Column("call_key", sa.String(120), nullable=True),
        sa.Column("board", sa.String(30), nullable=True),
        sa.Column("event_seq_start", sa.Integer(), nullable=True),
        sa.Column("event_seq_end", sa.Integer(), nullable=True),
        sa.Column("details", sa.JSON(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["session_id"], ["pbx_log_sessions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_pbx_log_findings_session", "pbx_log_findings", ["session_id"])
    op.create_index("ix_pbx_log_findings_severity", "pbx_log_findings", ["severity"])


def downgrade() -> None:
    op.drop_index("ix_pbx_log_findings_severity", table_name="pbx_log_findings")
    op.drop_index("ix_pbx_log_findings_session", table_name="pbx_log_findings")
    op.drop_table("pbx_log_findings")

    op.drop_index("ix_pbx_log_events_ts", table_name="pbx_log_events")
    op.drop_index("ix_pbx_log_events_session_key", table_name="pbx_log_events")
    op.drop_index("ix_pbx_log_events_session_board", table_name="pbx_log_events")
    op.drop_index("ix_pbx_log_events_session_seq", table_name="pbx_log_events")
    op.drop_table("pbx_log_events")

    op.drop_index("ix_pbx_log_sessions_status", table_name="pbx_log_sessions")
    op.drop_index("ix_pbx_log_sessions_case", table_name="pbx_log_sessions")
    op.drop_index("ix_pbx_log_sessions_execution", table_name="pbx_log_sessions")
    op.drop_table("pbx_log_sessions")

    op.drop_index("ix_pbx_log_boards_device", table_name="pbx_log_boards")
    op.drop_table("pbx_log_boards")
