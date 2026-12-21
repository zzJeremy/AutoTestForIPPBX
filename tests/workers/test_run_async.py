"""Worker event loop 复用回归（PERF-003）。

旧实现每个任务新建并关闭 loop；这里锁定"同一进程复用同一 loop，
且任务异常不会关闭 loop"的契约。
"""

import asyncio

import pytest

from app.workers.test_tasks import _get_worker_loop, run_async


async def _running_loop_id() -> int:
    return id(asyncio.get_running_loop())


def test_run_async_reuses_process_loop():
    first = run_async(_running_loop_id())
    second = run_async(_running_loop_id())
    assert first == second


def test_run_async_keeps_loop_after_exception():
    async def boom():
        raise ValueError("boom")

    with pytest.raises(ValueError):
        run_async(boom())
    loop = _get_worker_loop()
    assert not loop.is_closed()
    # 异常后仍可继续执行
    assert run_async(_running_loop_id()) == id(loop)
