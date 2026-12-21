"""
N014 并发呼叫性能基准测试

测量并发建立 N 路 SIP 呼叫的性能。
使用 @pytest.mark.benchmark 标记。
"""

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from tests.benchmark.conftest import CONCURRENT_CALL_COUNT


@pytest.mark.benchmark
def test_concurrent_call_setup(benchmark):
    """基准测试：并发呼叫建立（模拟 5ms 建立延迟）。"""
    async def _concurrent_calls():
        async def _make_call(i):
            await asyncio.sleep(0.005)
            return {"call_id": f"call-{i}", "status": "connected"}

        results = await asyncio.gather(
            *[_make_call(i) for i in range(CONCURRENT_CALL_COUNT)]
        )
        return len(results)

    result = benchmark.pedantic(lambda: asyncio.run(_concurrent_calls()), iterations=1, rounds=5)
    assert result == CONCURRENT_CALL_COUNT


@pytest.mark.benchmark
def test_concurrent_call_teardown(benchmark):
    """基准测试：并发呼叫拆除（模拟 2ms 挂断延迟）。"""
    async def _teardown_calls():
        async def _hangup(i):
            await asyncio.sleep(0.002)
            return True

        results = await asyncio.gather(
            *[_hangup(i) for i in range(CONCURRENT_CALL_COUNT)]
        )
        return len(results)

    result = benchmark.pedantic(lambda: asyncio.run(_teardown_calls()), iterations=1, rounds=5)
    assert result == CONCURRENT_CALL_COUNT
