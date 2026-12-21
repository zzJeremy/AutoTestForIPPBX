"""PBX 设备日志采集、证据与判定模型。

设计要点（详见 docs/design/pbx-log-module-design.md）：

- ``UgLogBoard``：单板日志配置快照（板型、conf 路径、[Logger] 解析结果）。
  板型以 ``atca-get-board-type`` 为准，conf 内手填 slot 不可信。
- ``UgLogSession``：一次用例执行的日志采集会话（时间窗、单板、关联键）。
- ``UgLogEvent``：会话内逐行日志（原文 + 解析字段），用于证据固定与统一分析。
- ``UgLogFinding``：规则/流程分析结论（SIP 失败码、PRI/SS7 cause、E1 链路异常等）。

原始日志同时落压缩归档（data/pbx_log/evidence），数据库只保留会话窗口内
与本次执行相关的行，避免把设备全量日志灌进业务库。
"""

import enum
from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class UgLogSessionStatus(str, enum.Enum):
    """采集会话状态。"""

    CAPTURING = "capturing"      # 接收端正在写 spool
    FINALIZED = "finalized"      # 已停止并完成入库/分析
    PARTIAL = "partial"          # 接收端异常/超限，已保留部分证据
    BLOCKED = "blocked"          # 设备未开日志或接收端不可用
    FAILED = "failed"            # 采集/入库失败


class UgLogSourceMode(str, enum.Enum):
    """日志来源方式。"""

    NETWORK = "network"  # [Logger] disp=2，UDP syslog 到平台/Vector
    FILE = "file"        # [Logger] disp=1，单板文件经 SSH 读取
    CLI = "cli"          # [Logger] disp=0，单板标准输出/CLI 9003
    ES = "es"            # 从既有 Vector→Elasticsearch 管道回查
    MIXED = "mixed"
    NONE = "none"


class UgLogBoard(Base, TimestampMixin):
    """单板日志配置快照。"""

    __tablename__ = "pbx_log_boards"
    __table_args__ = (
        UniqueConstraint("device_id", "board_ip", name="uq_pbx_log_boards_device_ip"),
        Index("ix_pbx_log_boards_device", "device_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    device_id: Mapped[int] = mapped_column(
        ForeignKey("devices.id", ondelete="CASCADE"), nullable=False, comment="所属被测设备"
    )
    board_ip: Mapped[str] = mapped_column(String(50), nullable=False, comment="单板管理/背板 IP")
    ssh_ip: Mapped[str | None] = mapped_column(String(50), comment="SSH 管理地址（线卡管理网）")
    backplane_ip: Mapped[str | None] = mapped_column(
        String(50)
    )
    main_slot: Mapped[int | None] = mapped_column(Integer)
    board_name: Mapped[str] = mapped_column(
        String(30), nullable=False, comment="板位名：csu/teu/siu/miu/csu_backup"
    )
    board_type: Mapped[str | None] = mapped_column(
        String(20), comment="atca-get-board-type 结果"
    )
    slot: Mapped[int | None] = mapped_column(Integer, comment="硬件板位（atca-get-board-id）")
    conf_path: Mapped[str | None] = mapped_column(
        String(200), comment="单板日志配置路径"
    )
    logger_config: Mapped[dict | None] = mapped_column(
        JSON, comment="[Logger] 段解析结果"
    )
    source_mode: Mapped[str | None] = mapped_column(
        String(20), comment="network/file/cli/unknown"
    )
    reachable: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
    last_seen_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    last_error: Mapped[str | None] = mapped_column(Text, comment="最近一次探测错误（已脱敏）")
    notes: Mapped[str | None] = mapped_column(Text)


class UgLogSession(Base, TimestampMixin):
    """一次用例执行的 PBX 日志采集会话。"""

    __tablename__ = "pbx_log_sessions"
    __table_args__ = (
        UniqueConstraint("session_key", name="uq_pbx_log_sessions_key"),
        Index("ix_pbx_log_sessions_execution", "execution_id"),
        Index("ix_pbx_log_sessions_case", "test_case_id"),
        Index("ix_pbx_log_sessions_status", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_key: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="接收端会话键"
    )
    execution_id: Mapped[int] = mapped_column(Integer, nullable=False)
    test_case_id: Mapped[int] = mapped_column(Integer, nullable=False)
    result_id: Mapped[int | None] = mapped_column(Integer)
    device_id: Mapped[int | None] = mapped_column(Integer)
    case_code: Mapped[str | None] = mapped_column(String(50))

    status: Mapped[str] = mapped_column(
        String(20), default=UgLogSessionStatus.CAPTURING.value, nullable=False
    )
    source_mode: Mapped[str] = mapped_column(
        String(20), default=UgLogSourceMode.NETWORK.value, nullable=False
    )
    boards: Mapped[list | None] = mapped_column(JSON)
    board_map: Mapped[dict | None] = mapped_column(JSON)
    match_keys: Mapped[list | None] = mapped_column(
        JSON
    )
    profile: Mapped[dict | None] = mapped_column(JSON)

    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    ended_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    event_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    finding_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    truncated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    archive_path: Mapped[str | None] = mapped_column(
        String(300)
    )
    archive_sha256: Mapped[str | None] = mapped_column(String(64))
    error: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict | None] = mapped_column(JSON)


class UgLogEvent(Base, TimestampMixin):
    """会话内一条 PBX 日志（保留原文，解析字段可重建）。"""

    __tablename__ = "pbx_log_events"
    __table_args__ = (
        Index("ix_pbx_log_events_session_seq", "session_id", "seq"),
        Index("ix_pbx_log_events_session_board", "session_id", "board"),
        Index("ix_pbx_log_events_session_key", "session_id", "call_key"),
        Index("ix_pbx_log_events_session_uuid", "session_id", "uuid"),
        Index("ix_pbx_log_events_session_call_id", "session_id", "call_id"),
        Index("ix_pbx_log_events_session_line", "session_id", "line_no"),
        Index("ix_pbx_log_events_ts", "ts"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(
        ForeignKey("pbx_log_sessions.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    ts: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    board: Mapped[str | None] = mapped_column(String(30))
    board_ip: Mapped[str | None] = mapped_column(String(50))
    board_type: Mapped[str | None] = mapped_column(String(20))
    module: Mapped[str | None] = mapped_column(String(40))
    level: Mapped[str | None] = mapped_column(String(10))
    protocol: Mapped[str | None] = mapped_column(String(10))
    message: Mapped[str | None] = mapped_column(String(60))
    direction: Mapped[str | None] = mapped_column(String(10))
    call_key: Mapped[str | None] = mapped_column(String(120))
    uuid: Mapped[str | None] = mapped_column(String(40))
    call_id: Mapped[str | None] = mapped_column(String(50))
    cr: Mapped[str | None] = mapped_column(String(20))
    e1: Mapped[str | None] = mapped_column(String(10))
    channel: Mapped[str | None] = mapped_column(String(10))
    cic: Mapped[str | None] = mapped_column(String(20))
    line_no: Mapped[str | None] = mapped_column(String(20))
    caller: Mapped[str | None] = mapped_column(String(50))
    callee: Mapped[str | None] = mapped_column(String(50))
    line: Mapped[str] = mapped_column(Text, nullable=False, comment="日志原文（逐字）")
    parsed: Mapped[dict | None] = mapped_column(JSON)
    packet_id: Mapped[str | None] = mapped_column(String(64))
    packet_line: Mapped[int | None] = mapped_column(Integer)


class UgLogFinding(Base, TimestampMixin):
    """日志分析结论（可追溯到事件序号区间）。"""

    __tablename__ = "pbx_log_findings"
    __table_args__ = (
        Index("ix_pbx_log_findings_session", "session_id"),
        Index("ix_pbx_log_findings_severity", "severity"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(
        ForeignKey("pbx_log_sessions.id", ondelete="CASCADE"), nullable=False
    )
    rule_id: Mapped[str] = mapped_column(String(40), nullable=False)
    severity: Mapped[str] = mapped_column(
        String(10), nullable=False, comment="info/warn/error"
    )
    verdict: Mapped[str | None] = mapped_column(String(20), comment="OK/FAIL/INCOMPLETE/SUSPECT")
    message: Mapped[str] = mapped_column(Text, nullable=False, comment="中文结论")
    call_key: Mapped[str | None] = mapped_column(String(120))
    board: Mapped[str | None] = mapped_column(String(30))
    event_seq_start: Mapped[int | None] = mapped_column(Integer)
    event_seq_end: Mapped[int | None] = mapped_column(Integer)
    details: Mapped[dict | None] = mapped_column(JSON)


__all__ = [
    "UgLogBoard",
    "UgLogEvent",
    "UgLogFinding",
    "UgLogSession",
    "UgLogSessionStatus",
    "UgLogSourceMode",
]
