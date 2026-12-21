"""
信令抓包控制。

从 TestExecutor 中拆出，插件名、失败 warning 与 capture_data 写入语义保持不变。
"""

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.engine.executor import TestContext
    from app.models.test_case import TestCase

logger = logging.getLogger(__name__)


class SignalingCapture:
    """基于 SignalingTrace 插件的抓包控制器。"""

    def __init__(self, registry):
        self.registry = registry

    async def start(self, test_case: "TestCase", context: "TestContext") -> bool:
        """B-612: 开始抓包"""
        try:
            plugin = self.registry.get("SignalingTrace")
            if plugin:
                await plugin.execute("start_capture", case_id=test_case.case_id)
                logger.info(f"Started capture for {test_case.case_id}")
                return True
        except Exception as e:
            logger.warning(f"Failed to start capture: {e}")
        return False

    async def stop(self, test_case: "TestCase", context: "TestContext"):
        """B-612: 停止抓包"""
        try:
            plugin = self.registry.get("SignalingTrace")
            if plugin:
                result = await plugin.execute("stop_capture", case_id=test_case.case_id)
                logger.info(f"Stopped capture for {test_case.case_id}")
                # 将抓包数据存入上下文
                if result and isinstance(result, dict):
                    context.device_config.setdefault("capture_data", {})[test_case.case_id] = result
        except Exception as e:
            logger.warning(f"Failed to stop capture: {e}")
