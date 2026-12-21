"""INCONCLUSIVE 状态传播与 suite 汇总测试。"""

import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.engine.executor import TestExecutor
from app.models.test_case import Module, TestCase
from app.models.test_result import ResultStatus
from app.workers.test_tasks import _SuiteCounts


def _case() -> TestCase:
    return TestCase(
        id=1,
        case_id="TC-PBXTRK-022",
        case_name="容量验收",
        module=Module.TRUNK,
        test_steps="1. 呼叫2W次；",
        verify_method="CDR话单",
    )


def _make_executor(verify_result: dict) -> TestExecutor:
    executor = TestExecutor.__new__(TestExecutor)

    async def fake_verify(*args, **kwargs):
        return verify_result

    executor._verify = fake_verify
    executor._inspect_verify_result = lambda *args, **kwargs: None

    async def fake_broadcast(*args, **kwargs):
        return None

    executor._broadcast_progress = fake_broadcast
    return executor


async def _finish(executor, step_results):
    context = MagicMock()
    context.add_result = AsyncMock(return_value=MagicMock(status=ResultStatus.INCONCLUSIVE))
    await executor._finish_with_verification(
        _case(),
        context,
        step_results=step_results,
        start_time=time.time(),
        device_config={},
    )
    return context.add_result.call_args.kwargs


@pytest.mark.unit
class TestInconclusiveStatus:
    def test_enum_exists(self):
        assert ResultStatus.INCONCLUSIVE.value == "inconclusive"

    async def test_inconclusive_verify_status_maps_to_inconclusive(self):
        executor = _make_executor(
            {"status": "inconclusive", "passed": False, "message": "CDR 无证据"}
        )
        kwargs = await _finish(executor, [{"status": "passed"}])
        assert kwargs["status"] == ResultStatus.INCONCLUSIVE
        assert "证据不足" in kwargs["error_message"]

    async def test_blocked_verify_status_maps_to_inconclusive(self):
        executor = _make_executor({"status": "blocked", "passed": False})
        kwargs = await _finish(executor, [{"status": "passed"}])
        assert kwargs["status"] == ResultStatus.INCONCLUSIVE

    async def test_skipped_with_executed_steps_is_inconclusive(self):
        executor = _make_executor(
            {"status": "skipped", "passed": True, "message": "验证未执行"}
        )
        kwargs = await _finish(executor, [{"status": "passed"}])
        assert kwargs["status"] == ResultStatus.INCONCLUSIVE
        assert "关键判据无证据" in kwargs["error_message"]

    async def test_skipped_without_executed_steps_stays_skipped(self):
        executor = _make_executor({"status": "skipped", "passed": True})
        kwargs = await _finish(executor, [])
        assert kwargs["status"] == ResultStatus.SKIPPED

    async def test_passed_with_evidence_stays_passed(self):
        executor = _make_executor({"status": "passed", "passed": True, "message": ""})
        kwargs = await _finish(executor, [{"status": "passed"}])
        assert kwargs["status"] == ResultStatus.PASSED
        assert kwargs["error_message"] is None


@pytest.mark.unit
class TestSuiteCounts:
    def test_inconclusive_breaks_all_ok(self):
        counts = _SuiteCounts()
        counts.add_status("passed")
        counts.add_status("inconclusive")
        assert counts.inconclusive == 1
        assert counts.all_ok is False

    def test_only_inconclusive_is_not_ok(self):
        counts = _SuiteCounts()
        counts.add_status("inconclusive")
        assert counts.all_ok is False

    def test_all_passed_is_ok(self):
        counts = _SuiteCounts()
        counts.add_status("passed")
        assert counts.all_ok is True
