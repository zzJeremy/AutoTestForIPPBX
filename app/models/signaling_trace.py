"""
信令跟踪记录模型
"""

import enum
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.test_execution import TestExecution
    from app.models.test_result import TestResult


class ProtocolType(str, enum.Enum):
    """协议类型"""
    SIP = "sip"
    SS7 = "ss7"
    ISUP = "isup"
    PRI = "pri"
    CHINA1 = "china1"


class MessageDirection(str, enum.Enum):
    """消息方向"""
    INCOMING = "incoming"   # 入方向
    OUTGOING = "outgoing"   # 出方向


class SignalingTrace(Base, TimestampMixin):
    """信令跟踪记录表"""
    __tablename__ = "signaling_traces"
    __table_args__ = (
        Index("ix_signaling_traces_execution_id", "execution_id"),
        Index("ix_signaling_traces_result_id", "result_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    execution_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("test_executions.id"), comment="关联执行记录")
    result_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("test_results.id"), comment="关联测试结果")

    # 协议信息
    protocol: Mapped[ProtocolType] = mapped_column(SAEnum(ProtocolType), nullable=False, comment="协议类型")
    direction: Mapped[MessageDirection] = mapped_column(SAEnum(MessageDirection), nullable=False, comment="消息方向")

    # 地址信息
    source_ip: Mapped[str | None] = mapped_column(String(50), comment="源 IP")
    source_port: Mapped[int | None] = mapped_column(Integer, comment="源端口")
    dest_ip: Mapped[str | None] = mapped_column(String(50), comment="目的 IP")
    dest_port: Mapped[int | None] = mapped_column(Integer, comment="目的端口")

    # 消息内容
    method: Mapped[str | None] = mapped_column(String(50), comment="SIP 方法或消息类型")
    status_code: Mapped[int | None] = mapped_column(Integer, comment="SIP 状态码")
    raw_message: Mapped[str | None] = mapped_column(Text, comment="原始消息内容")
    parsed_fields: Mapped[str | None] = mapped_column(Text, comment="解析后的字段 JSON")

    # 时间
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False, comment="消息时间戳")

    # 关联
    execution: Mapped["TestExecution | None"] = relationship("TestExecution", back_populates="traces")
    result: Mapped["TestResult | None"] = relationship("TestResult", back_populates="traces")

    def __repr__(self) -> str:
        return f"<SignalingTrace(id={self.id}, protocol={self.protocol}, method={self.method})>"
