"""
数据库模型包
确保所有模型都被导入，以便 SQLAlchemy 正确解析关系
"""

from app.models.base import Base, TimestampMixin
from app.models.device import Device, DeviceStatus, DeviceType
from app.models.evidence_asset import EvidenceAsset
from app.models.resource_lease import ResourceLease
from app.models.result_evidence import ResultEvidence
from app.models.settings_model import SettingsModel
from app.models.signaling_trace import MessageDirection, ProtocolType, SignalingTrace
from app.models.test_case import Priority, TestCase, TestDomain
from app.models.test_execution import ExecutionStatus, TestExecution, TriggerType
from app.models.test_plan import PlanStatus, TestPlan, TestPlanCase
from app.models.test_result import ResultStatus, TestResult
from app.models.pbx_log import (
    UgLogBoard,
    UgLogEvent,
    UgLogFinding,
    UgLogSession,
    UgLogSessionStatus,
    UgLogSourceMode,
)
from app.models.user import User, UserRole

__all__ = [
    "Base",
    "TimestampMixin",
    "TestCase",
    "Priority",
    "TestDomain",
    "TestExecution",
    "ExecutionStatus",
    "TriggerType",
    "TestResult",
    "ResultStatus",
    "ResultEvidence",
    "EvidenceAsset",
    "Device",
    "DeviceType",
    "DeviceStatus",
    "ResourceLease",
    "SignalingTrace",
    "ProtocolType",
    "MessageDirection",
    "SettingsModel",
    "User",
    "UserRole",
    "TestPlan",
    "TestPlanCase",
    "PlanStatus",
    "UgLogBoard",
    "UgLogSession",
    "UgLogEvent",
    "UgLogFinding",
    "UgLogSessionStatus",
    "UgLogSourceMode",
]
