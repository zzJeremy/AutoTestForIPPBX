"""
测试调度器
负责从队列拉取测试任务并分配给执行器
"""

import asyncio
import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

from app.models.test_execution import ExecutionStatus, TestExecution, TriggerType

logger = logging.getLogger(__name__)


class TestScheduler:
    """
    测试调度器。
    支持手动触发、API 触发和定时触发。
    """

    def __init__(self):
        self._running = False
        self._task_queue: asyncio.Queue = asyncio.Queue()
        self._active_executions: dict[str, TestExecution] = {}

    async def start(self):
        """启动调度器"""
        self._running = True
        logger.info("TestScheduler started")

    async def stop(self):
        """停止调度器"""
        self._running = False
        logger.info("TestScheduler stopped")

    def generate_batch_id(self) -> str:
        """生成执行批次号"""
        now = datetime.now(timezone.utc)
        return f"EXEC-{now.strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"

    async def submit_execution(
        self,
        test_case_ids: list[int],
        device_config: Optional[dict] = None,
        trigger_type: TriggerType = TriggerType.MANUAL,
        triggered_by: Optional[str] = None,
    ) -> TestExecution:
        """
        提交测试执行任务

        Args:
            test_case_ids: 测试用例 ID 列表
            device_config: 设备配置
            trigger_type: 触发方式
            triggered_by: 触发人

        Returns:
            TestExecution 对象
        """
        batch_id = self.generate_batch_id()

        execution = TestExecution(
            batch_id=batch_id,
            status=ExecutionStatus.PENDING,
            trigger_type=trigger_type,
            triggered_by=triggered_by,
            total_cases=len(test_case_ids),
            device_config=str(device_config) if device_config else None,
        )

        # 放入队列
        await self._task_queue.put({
            "execution": execution,
            "test_case_ids": test_case_ids,
            "device_config": device_config,
        })

        self._active_executions[batch_id] = execution
        logger.info(f"Execution {batch_id} submitted with {len(test_case_ids)} test cases")

        return execution

    async def cancel_execution(self, batch_id: str) -> bool:
        """取消执行"""
        if batch_id in self._active_executions:
            execution = self._active_executions[batch_id]
            execution.status = ExecutionStatus.CANCELLED
            execution.end_time = datetime.now(timezone.utc)
            logger.info(f"Execution {batch_id} cancelled")
            return True
        return False

    async def get_execution_status(self, batch_id: str) -> Optional[TestExecution]:
        """获取执行状态"""
        return self._active_executions.get(batch_id)

    async def get_queue_size(self) -> int:
        """获取队列大小"""
        return self._task_queue.qsize()

    async def get_active_executions(self) -> list[TestExecution]:
        """获取活跃执行列表"""
        return list(self._active_executions.values())
