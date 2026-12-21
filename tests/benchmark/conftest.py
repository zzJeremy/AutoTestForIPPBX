"""
N014 基准测试公共配置

配置基准参数、mock 策略和公共 fixtures。
所有基准测试使用 @pytest.mark.benchmark 标记。
"""

import asyncio
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

try:
    pytest.importorskip("pytest_benchmark", reason="pytest-benchmark not installed")
    _BENCHMARK_AVAILABLE = True
except pytest.skip.Exception:
    _BENCHMARK_AVAILABLE = False

# 确保项目根目录在 PYTHONPATH 中
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

# 基准参数
BATCH_REGISTER_COUNT = 50  # 批量注册 UA 数量
CONCURRENT_CALL_COUNT = 20  # 并发呼叫数量
REPORT_QUERY_ITERATIONS = 100  # 报告查询迭代次数
MOCK_REGISTER_DELAY_MS = 10  # mock 注册延迟（毫秒）


@pytest.fixture
def event_loop():
    """为每个测试提供独立的事件循环"""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture
def mock_sip_account_register():
    """Mock SipAccount.register，添加模拟延迟。

    基准测试在 mock 模式下运行，模拟真实 SIP 注册延迟，
    实际生产环境的性能可能因网络延迟和 SIP 服务器负载而有所不同。
    """
    from app.protocol.sip.sip_account import AccountState, SipAccount

    async def mock_register(self):
        await asyncio.sleep(MOCK_REGISTER_DELAY_MS / 1000.0)
        self._state = AccountState.REGISTERED

    with patch.object(SipAccount, "register", mock_register):
        yield


def pytest_collection_modifyitems(config, items):
    """自动为 benchmark 目录下所有测试添加 benchmark 标记"""
    for item in items:
        if "benchmark" in str(item.fspath):
            item.add_marker(pytest.mark.benchmark)
            if not _BENCHMARK_AVAILABLE:
                item.add_marker(
                    pytest.mark.skip(reason="pytest-benchmark not installed")
                )
