"""
进度广播测试。

测试 ProgressReporter 的 publish 频道/事件字段、publish 异常不抛出。
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.engine.executor import TestContext
from app.engine.progress import ProgressReporter
from app.models.test_case import (
    Module,
    TestCase,
    YesNo,
)
from app.models.test_execution import TestExecution


@pytest.fixture
def mock_context():
    repos = MagicMock()
    execution = TestExecution(id=1, batch_id="batch-1", total_cases=1)
    return TestContext(execution=execution, repos=repos)


@pytest.fixture
def test_case():
    return TestCase(
        id=1,
        case_id="TC-001",
        case_name="Test Case",
        module=Module.BASIC_CALL,
        test_steps=None,
        caller_number="633001",
        callee_number="633002",
        verify_method=None,
        verify_points=None,
        timeout_sec=30,
        retry_count=1,
        is_concurrent=YesNo.NO,
        need_capture=YesNo.NO,
        steps=None,
        parameters=None,
        domain=None,





    )


class TestProgressReporter:
    """测试 ProgressReporter"""

    @pytest.mark.asyncio
    async def test_broadcast_progress_publishes_to_event_bus(self, mock_context, test_case):
        """测试广播进度发布到事件总线"""
        reporter = ProgressReporter()

        with patch("app.events.event_bus.get_event_bus") as mock_get_bus:
            mock_bus = AsyncMock()
            mock_get_bus.return_value = mock_bus

            await reporter.broadcast_progress(mock_context, test_case, "running")

            mock_bus.publish.assert_called_once()
            call_args = mock_bus.publish.call_args
            assert call_args[0][0] == "execution:progress"
            payload = call_args[0][1]
            assert payload["type"] == "progress"
            assert payload["batch_id"] == "batch-1"
            assert payload["execution_id"] == 1
            assert payload["test_case_id"] == 1
            assert payload["status"] == "running"

    @pytest.mark.asyncio
    async def test_broadcast_progress_with_step_info(self, mock_context, test_case):
        """测试广播进度包含步骤信息"""
        reporter = ProgressReporter()

        with patch("app.events.event_bus.get_event_bus") as mock_get_bus:
            mock_bus = AsyncMock()
            mock_get_bus.return_value = mock_bus

            await reporter.broadcast_progress(
                mock_context, test_case, "running",
                current_step_name="call_step",
                current_step_index=2,
            )

            mock_bus.publish.assert_called_once()
            payload = mock_bus.publish.call_args[0][1]
            assert payload["current_step_name"] == "call_step"
            assert payload["current_step_index"] == 2

    @pytest.mark.asyncio
    async def test_broadcast_progress_exception_not_raised(self, mock_context, test_case):
        """测试广播异常被吞掉，不抛出"""
        reporter = ProgressReporter()

        with patch("app.events.event_bus.get_event_bus") as mock_get_bus:
            mock_bus = AsyncMock()
            mock_bus.publish.side_effect = RuntimeError("Redis connection failed")
            mock_get_bus.return_value = mock_bus

            await reporter.broadcast_progress(mock_context, test_case, "running")

    @pytest.mark.asyncio
    async def test_broadcast_heartbeat_publishes_heartbeat(self, mock_context, test_case):
        """测试心跳广播"""
        reporter = ProgressReporter()

        with patch("app.events.event_bus.get_event_bus") as mock_get_bus:
            mock_bus = AsyncMock()
            mock_get_bus.return_value = mock_bus

            await reporter.broadcast_heartbeat(mock_context, test_case, "wait_step", 5.5)

            mock_bus.publish.assert_called_once()
            payload = mock_bus.publish.call_args[0][1]
            assert payload["type"] == "heartbeat"
            assert payload["current_step_name"] == "wait_step"
            assert payload["elapsed_seconds"] == 5.5

    @pytest.mark.asyncio
    async def test_broadcast_heartbeat_exception_not_raised(self, mock_context, test_case):
        """测试心跳异常被吞掉"""
        reporter = ProgressReporter()

        with patch("app.events.event_bus.get_event_bus") as mock_get_bus:
            mock_bus = AsyncMock()
            mock_bus.publish.side_effect = RuntimeError("Redis error")
            mock_get_bus.return_value = mock_bus

            await reporter.broadcast_heartbeat(mock_context, test_case, "wait", 1.0)

    @pytest.mark.asyncio
    async def test_run_with_heartbeat_sends_heartbeats(self, mock_context, test_case):
        """测试 run_with_heartbeat 发送心跳并返回协程结果"""
        reporter = ProgressReporter()

        with patch("app.events.event_bus.get_event_bus") as mock_get_bus:
            mock_bus = AsyncMock()
            mock_get_bus.return_value = mock_bus

            async def mock_coro():
                import asyncio
                await asyncio.sleep(1.2)  # 超过 1 秒确保心跳触发
                return "result"

            result = await reporter.run_with_heartbeat(mock_coro(), mock_context, test_case, "wait_step")

            assert result == "result"
            assert mock_bus.publish.called

    @pytest.mark.asyncio
    async def test_run_with_heartbeat_cancels_heartbeat_on_exception(self, mock_context, test_case):
        """测试 run_with_heartbeat 协程异常时取消心跳"""
        reporter = ProgressReporter()

        with patch("app.events.event_bus.get_event_bus") as mock_get_bus:
            mock_bus = AsyncMock()
            mock_get_bus.return_value = mock_bus

            async def failing_coro():
                import asyncio
                await asyncio.sleep(0.05)
                raise ValueError("coro failed")

            with pytest.raises(ValueError, match="coro failed"):
                await reporter.run_with_heartbeat(failing_coro(), mock_context, test_case, "wait_step")

    @pytest.mark.asyncio
    async def test_push_operation_log_publishes_to_event_bus(self, mock_context):
        """测试推送操作日志"""
        reporter = ProgressReporter()

        with patch("app.events.event_bus.get_event_bus") as mock_get_bus:
            mock_bus = AsyncMock()
            mock_get_bus.return_value = mock_bus

            await reporter.push_operation_log(mock_context, "测试日志", "info")

            mock_bus.publish.assert_called_once()
            call_args = mock_bus.publish.call_args
            assert call_args[0][0] == "execution:log"
            payload = call_args[0][1]
            assert payload["type"] == "operation_log"
            assert payload["message"] == "测试日志"
            assert payload["level"] == "info"

    @pytest.mark.asyncio
    async def test_push_operation_log_exception_not_raised(self, mock_context):
        """测试操作日志异常被吞掉"""
        reporter = ProgressReporter()

        with patch("app.events.event_bus.get_event_bus") as mock_get_bus:
            mock_bus = AsyncMock()
            mock_bus.publish.side_effect = RuntimeError("Redis error")
            mock_get_bus.return_value = mock_bus

            await reporter.push_operation_log(mock_context, "测试日志", "error")


class TestProgressCaseCounts:
    """F-16：进度 passed/failed 按用例计数，不把步骤结果重复计数。"""

    @staticmethod
    def _wire_create(context):
        from types import SimpleNamespace
        context.repos.test_result.create = AsyncMock(
            side_effect=lambda **kwargs: SimpleNamespace(**kwargs)
        )

    @staticmethod
    async def _progress_payload(reporter, context, test_case, status="running"):
        with patch("app.events.event_bus.get_event_bus") as mock_get_bus:
            mock_bus = AsyncMock()
            mock_get_bus.return_value = mock_bus
            await reporter.broadcast_progress(context, test_case, status)
            return mock_bus.publish.call_args[0][1]

    @pytest.mark.asyncio
    async def test_multiple_step_results_for_one_case_count_once(self, mock_context, test_case):
        from app.models.test_result import ResultStatus

        self._wire_create(mock_context)
        await mock_context.add_result(test_case_id=1, status=ResultStatus.PASSED, step_name="s1")
        await mock_context.add_result(test_case_id=1, status=ResultStatus.PASSED, step_name="s2")
        await mock_context.add_result(test_case_id=1, status=ResultStatus.PASSED, step_name="s3")
        await mock_context.add_result(test_case_id=1, status=ResultStatus.PASSED, step_name="test_complete")

        payload = await self._progress_payload(ProgressReporter(), mock_context, test_case)

        assert payload["passed"] == 1
        assert payload["failed"] == 0
        assert set(payload) >= {"passed", "failed", "total", "status", "test_case_id"}

    @pytest.mark.asyncio
    async def test_failed_case_counts_once_even_with_passed_steps(self, mock_context, test_case):
        from app.models.test_result import ResultStatus

        self._wire_create(mock_context)
        await mock_context.add_result(test_case_id=1, status=ResultStatus.PASSED, step_name="s1")
        await mock_context.add_result(test_case_id=1, status=ResultStatus.PASSED, step_name="s2")
        await mock_context.add_result(test_case_id=1, status=ResultStatus.FAILED, step_name="test_complete")

        payload = await self._progress_payload(ProgressReporter(), mock_context, test_case, "failed")

        assert payload["passed"] == 0
        assert payload["failed"] == 1

    @pytest.mark.asyncio
    async def test_multiple_cases_count_once_per_case(self, mock_context, test_case):
        from app.models.test_result import ResultStatus

        self._wire_create(mock_context)
        for case_id in (1, 2):
            await mock_context.add_result(
                test_case_id=case_id, status=ResultStatus.PASSED, step_name="step"
            )
            await mock_context.add_result(
                test_case_id=case_id, status=ResultStatus.PASSED, step_name="test_complete"
            )
        await mock_context.add_result(
            test_case_id=3, status=ResultStatus.PASSED, step_name="step"
        )
        await mock_context.add_result(
            test_case_id=3, status=ResultStatus.FAILED, step_name="test_complete"
        )

        payload = await self._progress_payload(ProgressReporter(), mock_context, test_case)

        assert payload["passed"] == 2
        assert payload["failed"] == 1

    @pytest.mark.asyncio
    async def test_legacy_context_results_fallback_groups_by_case(self, mock_context, test_case):
        from types import SimpleNamespace

        from app.models.test_result import ResultStatus

        # 兼容未维护 case_statuses、只填充 results 的旧上下文/桩
        mock_context.case_statuses = {}
        mock_context.results = [
            SimpleNamespace(test_case_id=1, status=ResultStatus.PASSED),
            SimpleNamespace(test_case_id=1, status=ResultStatus.FAILED),
            SimpleNamespace(test_case_id=2, status=ResultStatus.PASSED),
            SimpleNamespace(test_case_id=2, status=ResultStatus.PASSED),
        ]

        payload = await self._progress_payload(ProgressReporter(), mock_context, test_case)

        assert payload["passed"] == 1
        assert payload["failed"] == 1