"""
执行进度、心跳与操作日志广播。

从 TestExecutor 中拆出，保持事件格式、频道与异常吞掉策略不变。
"""

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Optional

from app.models.test_result import ResultStatus

if TYPE_CHECKING:
    from app.models.test_case import TestCase

logger = logging.getLogger(__name__)


class ProgressReporter:
    """执行进度事件广播器。"""

    @staticmethod
    async def _publish(channel: str, payload: dict) -> None:
        """发布事件到 Redis 总线（异常由各广播方法统一吞掉）。"""
        from app.events.event_bus import get_event_bus
        await get_event_bus().publish(channel, payload)

    @staticmethod
    def _case_statuses(context) -> dict:
        """收集每个用例的最新结果状态（一个用例只计一次）。

        优先使用 TestContext.case_statuses（由 add_result 维护）；兼容仅填充
        context.results 的旧调用/测试，按 test_case_id 取最后一条结果。
        """
        recorded = getattr(context, "case_statuses", None)
        if recorded:
            return dict(recorded)
        latest: dict = {}
        for result in getattr(context, "results", None) or []:
            case_id = getattr(result, "test_case_id", None)
            if case_id is None:
                continue
            latest[case_id] = getattr(result, "status", None)
        return latest

    @staticmethod
    def _normalize_status(status) -> Optional[str]:
        value = getattr(status, "value", status)
        return str(value) if value is not None else None

    async def broadcast_progress(
        self,
        context,
        test_case: "TestCase",
        status: str,
        current_step_name: Optional[str] = None,
        current_step_index: Optional[int] = None,
    ):
        """广播执行进度到 Redis 事件总线"""
        try:
            passed = failed = 0
            for case_status in self._case_statuses(context).values():
                normalized = self._normalize_status(case_status)
                if normalized == ResultStatus.PASSED.value:
                    passed += 1
                elif normalized == ResultStatus.FAILED.value:
                    failed += 1
            payload = {
                "type": "progress",
                "batch_id": context.execution.batch_id,
                "execution_id": context.execution.id,
                "test_case_id": test_case.id,
                "test_case_name": test_case.case_name,
                "status": status,
                "passed": passed,
                "failed": failed,
                "total": context.execution.total_cases,
            }
            if current_step_name is not None:
                payload["current_step_name"] = current_step_name
            if current_step_index is not None:
                payload["current_step_index"] = current_step_index
            await self._publish("execution:progress", payload)
        except Exception as e:
            logger.warning(f"Failed to broadcast progress: {e}")

    async def broadcast_heartbeat(
        self,
        context,
        test_case: "TestCase",
        step_name: str,
        elapsed: float,
    ):
        """广播心跳进度（轻量级，用于长步骤期间）"""
        try:
            await self._publish("execution:progress", {
                "type": "heartbeat",
                "batch_id": context.execution.batch_id,
                "execution_id": context.execution.id,
                "test_case_id": test_case.id,
                "current_step_name": step_name,
                "elapsed_seconds": round(elapsed, 1),
            })
        except Exception as e:
            logger.debug(f"Heartbeat broadcast failed: {e}")

    async def run_with_heartbeat(
        self,
        coro,
        context,
        test_case: "TestCase",
        step_name: str,
    ):
        """运行协程，同时每秒发送心跳"""
        heartbeat_task = None
        start = time.time()

        async def _heartbeat_loop():
            while True:
                await asyncio.sleep(1)
                await self.broadcast_heartbeat(
                    context, test_case, step_name, time.time() - start
                )

        try:
            heartbeat_task = asyncio.create_task(_heartbeat_loop())
            return await coro
        finally:
            if heartbeat_task:
                heartbeat_task.cancel()
                try:
                    await heartbeat_task
                except asyncio.CancelledError:
                    pass

    async def push_operation_log(
        self,
        context,
        message: str,
        level: str = "info",
    ):
        """推送操作级日志到事件总线"""
        try:
            await self._publish("execution:log", {
                "type": "operation_log",
                "batch_id": context.execution.batch_id,
                "execution_id": context.execution.id,
                "message": message,
                "level": level,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            })
        except Exception as e:
            logger.debug(f"Operation log push failed: {e}")
