"""测试方案模型——面向测试目标的用例包（回归/冒烟/验收）

设计文档: docs/design/test-plan-design.md
"""

import enum
import uuid
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Optional

from sqlalchemy import Enum as SAEnum
from sqlalchemy import ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.device import Device
    from app.models.test_case import TestCase


class PlanStatus(str, enum.Enum):
    """方案状态（与用例状态机同风格）"""
    DRAFT = "草稿"
    ACTIVE = "已激活"
    DEPRECATED = "已废弃"


def generate_plan_id() -> str:
    """生成方案业务 ID：TP-{YYYYMMDD}-{6hex}"""
    now = datetime.now(timezone.utc)
    return f"TP-{now.strftime('%Y%m%d')}-{uuid.uuid4().hex[:6]}"


class TestPlan(Base, TimestampMixin):
    """测试方案表——一组测试用例的持久化包"""

    __tablename__ = "test_plans"
    __table_args__ = (
        # 历史遗留的独立唯一索引，与 uq_test_plans_plan_id 约束并存（DB 现状）
        Index("ix_test_plans_plan_id", "plan_id", unique=True),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    plan_id: Mapped[str] = mapped_column(String(50), unique=True, nullable=False, comment="方案ID TP-日期-序号")
    name: Mapped[str] = mapped_column(String(200), nullable=False, comment="方案名称")
    objective: Mapped[str | None] = mapped_column(Text, comment="测试目标（回归/冒烟/验收说明）")

    # 动态筛选：{"modules": [...], "priorities": [...], "case_types": [...], "keyword": "..."}
    # 执行时解析；与静态列表合并（静态优先，动态补充）
    dynamic_filter: Mapped[dict | None] = mapped_column(JSONB, comment="动态筛选条件 JSON")

    # 默认执行设备（run 时可覆盖）；device_id 即 devices.id（DB int）
    device_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("devices.id"), comment="默认执行设备 ID")

    # v1 预留（并发/失败策略等），暂不消费
    execution_config: Mapped[dict | None] = mapped_column(JSONB, comment="执行配置 JSON（v1 预留）")

    status: Mapped[PlanStatus] = mapped_column(
        SAEnum(PlanStatus), default=PlanStatus.DRAFT, comment="方案状态"
    )
    designer: Mapped[str | None] = mapped_column(String(100), comment="设计者")
    remark: Mapped[str | None] = mapped_column(Text, comment="备注")

    # 静态用例列表（有序）
    cases: Mapped[list["TestPlanCase"]] = relationship(
        "TestPlanCase",
        back_populates="plan",
        cascade="all, delete-orphan",
        order_by="TestPlanCase.seq",
    )
    device: Mapped[Optional["Device"]] = relationship("Device", lazy="selectin")

    def __repr__(self) -> str:
        return f"<TestPlan(id={self.id}, plan_id={self.plan_id}, name={self.name})>"


class TestPlanCase(Base):
    """方案-用例关联（静态用例包，有序可备注）

    注意：plan_id 为 DB int 外键（沿 test_result.execution_id 惯例）；
    TestPlan.plan_id / test_executions.plan_id 为 String 业务 ID。
    """

    __tablename__ = "test_plan_cases"
    __table_args__ = (
        UniqueConstraint("plan_id", "test_case_id", name="uq_plan_case"),
        Index("ix_test_plan_cases_plan_seq", "plan_id", "seq"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    plan_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("test_plans.id", ondelete="CASCADE"), nullable=False, comment="方案 DB ID"
    )
    test_case_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("test_cases.id"), nullable=False, comment="用例 DB ID"
    )
    seq: Mapped[int] = mapped_column(Integer, default=0, comment="顺序")
    note: Mapped[str | None] = mapped_column(String(200), comment="本方案内备注")

    plan: Mapped["TestPlan"] = relationship("TestPlan", back_populates="cases")
    test_case: Mapped["TestCase"] = relationship("TestCase", lazy="selectin")

    def __repr__(self) -> str:
        return f"<TestPlanCase(plan_id={self.plan_id}, test_case_id={self.test_case_id}, seq={self.seq})>"
