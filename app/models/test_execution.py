"""
测试执行记录模型
"""

import enum
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, Index, Integer, String, Text
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.signaling_trace import SignalingTrace
    from app.models.test_result import TestResult


class ExecutionStatus(str, enum.Enum):
    """执行状态"""
    PENDING = "pending"
    RUNNING = "running"
    PAUSED = "paused"
    PASSED = "passed"
    FAILED = "failed"
    ERROR = "error"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"


class TriggerType(str, enum.Enum):
    """触发方式"""
    MANUAL = "manual"       # 手动触发
    API = "api"             # API 触发
    SCHEDULED = "scheduled" # 定时触发
    MES = "mes"             # MES 触发


class TestExecution(Base, TimestampMixin):
    """测试执行记录表"""
    __tablename__ = "test_executions"
    __table_args__ = (
        Index("ix_test_executions_plan_id", "plan_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    batch_id: Mapped[str] = mapped_column(String(50), unique=True, nullable=False, comment="执行批次号")
    status: Mapped[ExecutionStatus] = mapped_column(SAEnum(ExecutionStatus), default=ExecutionStatus.PENDING, comment="执行状态")
    trigger_type: Mapped[TriggerType] = mapped_column(SAEnum(TriggerType), default=TriggerType.MANUAL, comment="触发方式")

    # 执行信息
    triggered_by: Mapped[str | None] = mapped_column(String(50), comment="触发人")
    start_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), comment="开始时间")
    end_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), comment="结束时间")
    duration: Mapped[int | None] = mapped_column(Integer, comment="执行时长(秒)")

    # 统计
    total_cases: Mapped[int] = mapped_column(Integer, default=0, comment="总用例数")
    passed_count: Mapped[int] = mapped_column(Integer, default=0, comment="通过数")
    failed_count: Mapped[int] = mapped_column(Integer, default=0, comment="失败数")
    error_count: Mapped[int] = mapped_column(Integer, default=0, comment="错误数")
    skipped_count: Mapped[int] = mapped_column(Integer, default=0, comment="跳过数")
    inconclusive_count: Mapped[int] = mapped_column(Integer, default=0, comment="证据不足数")

    # 配置
    # FUNC-017 修复：device_config 改用 JSONB 类型，避免 str(dict) 反序列化
    device_config: Mapped[dict | None] = mapped_column(JSONB, comment="设备配置 JSON")
    # F011/N007：暂停后 worker 会退出，继续时必须能恢复执行计划；
    # worker 将其规范为实际执行顺序，避免仅凭 test_results 反查时在
    # “首个用例完成前暂停”或顺序/并发交错情况下丢用例、跳 checkpoint。
    test_case_ids: Mapped[list[int] | None] = mapped_column(JSONB, comment="执行计划用例 ID 顺序（checkpoint 规范顺序）")
    notes: Mapped[str | None] = mapped_column(Text, comment="执行备注")

    # N007 断点续跑：记录最近完成的步骤序号与时间戳，
    # worker 重启后可基于此恢复未完成的执行
    last_step_index: Mapped[int] = mapped_column(Integer, default=0, server_default="0", comment="最近完成的步骤序号（断点续跑用）")
    checkpoint_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), comment="最近一次 checkpoint 写入时间")

    # 测试方案触发来源（TestPlan.plan_id 业务 ID）；非空即标识方案触发，同方案可多次执行
    plan_id: Mapped[str | None] = mapped_column(String(50), comment="方案触发来源（业务 ID）")

    # 关联
    results: Mapped[list["TestResult"]] = relationship("TestResult", back_populates="execution")
    traces: Mapped[list["SignalingTrace"]] = relationship("SignalingTrace", back_populates="execution")

    def __repr__(self) -> str:
        return f"<TestExecution(id={self.id}, batch_id={self.batch_id}, status={self.status})>"
