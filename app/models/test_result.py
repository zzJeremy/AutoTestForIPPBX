"""
测试结果明细模型
"""

import enum
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.signaling_trace import SignalingTrace
    from app.models.test_case import TestCase
    from app.models.test_execution import TestExecution


class ResultStatus(str, enum.Enum):
    """结果状态"""
    PASSED = "passed"
    FAILED = "failed"
    ERROR = "error"
    SKIPPED = "skipped"
    INCONCLUSIVE = "inconclusive"  # 执行完成但关键判据无证据，不能判通过
    TIMEOUT = "timeout"


class TestResult(Base, TimestampMixin):
    """测试结果明细表"""
    __tablename__ = "test_results"
    __table_args__ = (
        Index("ix_test_results_execution_id", "execution_id"),
        Index("ix_test_results_test_case_id", "test_case_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    execution_id: Mapped[int] = mapped_column(Integer, ForeignKey("test_executions.id"), nullable=False, comment="执行记录 ID")
    test_case_id: Mapped[int] = mapped_column(Integer, ForeignKey("test_cases.id"), nullable=False, comment="用例 ID")

    # 结果
    status: Mapped[ResultStatus] = mapped_column(SAEnum(ResultStatus), nullable=False, comment="结果状态")
    step_name: Mapped[str | None] = mapped_column(String(100), comment="步骤名称")
    duration: Mapped[float | None] = mapped_column(Float, comment="耗时(秒)")

    # 日志与截图
    error_message: Mapped[str | None] = mapped_column(Text, comment="错误信息")
    stack_trace: Mapped[str | None] = mapped_column(Text, comment="堆栈跟踪")
    screenshot_path: Mapped[str | None] = mapped_column(String(500), comment="截图路径")
    log_path: Mapped[str | None] = mapped_column(String(500), comment="日志路径")

    # 步骤详情
    step_index: Mapped[int | None] = mapped_column(Integer, comment="步骤序号")
    actual_result: Mapped[str | None] = mapped_column(Text, comment="实际结果")

    # 时间
    start_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), comment="步骤开始时间")
    end_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), comment="步骤结束时间")

    # 关联
    execution: Mapped["TestExecution"] = relationship("TestExecution", back_populates="results")
    test_case: Mapped["TestCase"] = relationship("TestCase", back_populates="results")
    traces: Mapped[list["SignalingTrace"]] = relationship("SignalingTrace", back_populates="result")

    def __repr__(self) -> str:
        return f"<TestResult(id={self.id}, status={self.status}, case_id={self.test_case_id})>"
