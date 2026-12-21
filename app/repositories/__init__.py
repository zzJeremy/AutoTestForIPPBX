"""
Repository 工厂
统一创建和管理 Repository 实例
"""

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.device_repo import DeviceRepository
from app.repositories.evidence_asset_repo import EvidenceAssetRepository
from app.repositories.resource_lease_repo import ResourceLeaseRepository
from app.repositories.result_evidence_repo import ResultEvidenceRepository
from app.repositories.signaling_trace_repo import SignalingTraceRepository
from app.repositories.test_case_repo import TestCaseRepository
from app.repositories.test_execution_repo import TestExecutionRepository
from app.repositories.test_plan_repo import TestPlanRepository
from app.repositories.test_result_repo import TestResultRepository
from app.repositories.pbx_log_repo import (
    UgLogBoardRepository,
    UgLogEventRepository,
    UgLogFindingRepository,
    UgLogSessionRepository,
)


class Repositories:
    """Repository 容器"""

    def __init__(self, session: AsyncSession):
        self.session = session
        self.test_case = TestCaseRepository(session)
        self.test_execution = TestExecutionRepository(session)
        self.test_plan = TestPlanRepository(session)
        self.test_result = TestResultRepository(session)
        self.device = DeviceRepository(session)
        self.signaling_trace = SignalingTraceRepository(session)
        self.resource_lease = ResourceLeaseRepository(session)
        self.result_evidence = ResultEvidenceRepository(session)
        self.evidence_asset = EvidenceAssetRepository(session)
        self.pbx_log_board = UgLogBoardRepository(session)
        self.pbx_log_session = UgLogSessionRepository(session)
        self.pbx_log_event = UgLogEventRepository(session)
        self.pbx_log_finding = UgLogFindingRepository(session)
