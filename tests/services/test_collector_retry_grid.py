"""CDR/告警重试前密后疏网格回归（mock，不连 DB/设备）。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services import alarm_collector, cdr_collector
from app.services.alarm_collector import AlarmCollector
from app.services.cdr_collector import CdrDataCollector

pytestmark = pytest.mark.unit


def _patch_sleep(monkeypatch, module):
    delays = []

    async def fake_sleep(delay):
        delays.append(delay)

    monkeypatch.setattr(module, "asyncio", SimpleNamespace(sleep=fake_sleep))
    return delays


def test_retry_delay_grid_front_dense_back_sparse():
    for module in (cdr_collector, alarm_collector):
        delay = module._retry_delay
        assert delay(0.0, 2.0) == 0.25
        assert delay(1.99, 2.0) == 0.25
        assert delay(2.0, 2.0) == 1.0
        assert delay(4.99, 2.0) == 1.0
        assert delay(5.0, 2.0) == 2.0
        assert delay(9.0, 2.0) == 2.0
        assert delay(0.0, 0) == 0.0
        assert delay(0.0, -1) == 0.0
        # 原间隔小于网格时取原间隔，不慢于旧实现
        assert delay(0.0, 0.1) == 0.1
        assert delay(3.0, 0.5) == 0.5


async def test_cdr_retry_grid_total_wait_window_unchanged(monkeypatch):
    delays = _patch_sleep(monkeypatch, cdr_collector)
    collector = CdrDataCollector(host="db", user="u", password="p")
    collector.query_by_caller_callee = AsyncMock(return_value=[])

    result = await collector.query_with_retry(
        "633001", "633002", max_retries=6, retry_interval=2.0
    )

    assert result == []
    # 旧实现总等待 (6-1)*2 = 10s；新网格总等待不变。
    assert sum(delays) == pytest.approx(10.0)
    assert delays[:8] == [0.25] * 8
    assert delays[8:11] == [1.0] * 3
    assert delays[11:] == [2.0, 2.0, 1.0]
    assert collector.query_by_caller_callee.await_count == len(delays) + 1
    first_call = collector.query_by_caller_callee.await_args_list[0]
    assert first_call.args == ("633001", "633002")
    assert first_call.kwargs == {
        "since": None,
        "until": None,
        "min_duration": 1,
        "raise_on_error": False,
    }


async def test_cdr_retry_discovers_record_during_dense_window(monkeypatch):
    delays = _patch_sleep(monkeypatch, cdr_collector)
    collector = CdrDataCollector(host="db", user="u", password="p")
    record = {"caller": "633001", "callee": "633002", "duration": 3}
    collector.query_by_caller_callee = AsyncMock(
        side_effect=[[], [], [], [record]]
    )

    result = await collector.query_with_retry(
        "633001", "633002", max_retries=6, retry_interval=2.0
    )

    assert result == [record]
    # 旧网格第 4 次查询发生在 6s 后；新网格 0.75s 即命中并提前返回。
    assert delays == [0.25, 0.25, 0.25]
    assert collector.query_by_caller_callee.await_count == 4


async def test_cdr_retry_interval_zero_and_single_attempt_keep_old_behavior(monkeypatch):
    delays = _patch_sleep(monkeypatch, cdr_collector)
    collector = CdrDataCollector(host="db", user="u", password="p")
    collector.query_by_caller_callee = AsyncMock(return_value=[])

    assert await collector.query_with_retry(
        "1", "2", max_retries=3, retry_interval=0
    ) == []
    assert collector.query_by_caller_callee.await_count == 3
    assert delays == [0, 0]

    delays.clear()
    collector.query_by_caller_callee.reset_mock()
    assert await collector.query_with_retry(
        "1", "2", max_retries=1, retry_interval=2.0
    ) == []
    assert collector.query_by_caller_callee.await_count == 1
    assert delays == []


async def test_alarm_retry_grid_total_wait_window_unchanged(monkeypatch):
    delays = _patch_sleep(monkeypatch, alarm_collector)
    collector = AlarmCollector(host="db", user="u", password="p")
    collector.query_recent = AsyncMock(return_value=[])

    result = await collector.query_with_retry(
        expected_type="LOS", max_retries=5, retry_interval=2.0
    )

    assert result == []
    # 旧实现总等待 (5-1)*2 = 8s。
    assert sum(delays) == pytest.approx(8.0)
    assert delays[:8] == [0.25] * 8
    assert delays[8:11] == [1.0] * 3
    assert delays[11:] == [2.0, 1.0]
    assert collector.query_recent.await_count == len(delays) + 1
    collector.query_recent.assert_awaited_with(
        since=None, until=None, raise_on_error=False
    )


async def test_alarm_retry_returns_matched_records_early(monkeypatch):
    delays = _patch_sleep(monkeypatch, alarm_collector)
    collector = AlarmCollector(host="db", user="u", password="p")
    matched = {"type": "LOS", "message": "LOS alarm", "level": "critical"}
    collector.query_recent = AsyncMock(side_effect=[[], [matched]])

    result = await collector.query_with_retry(
        expected_type="LOS", max_retries=5, retry_interval=2.0
    )

    assert result == [matched]
    assert delays == [0.25]
    assert collector.query_recent.await_count == 2


async def test_alarm_retry_edge_cases_keep_old_behavior(monkeypatch):
    delays = _patch_sleep(monkeypatch, alarm_collector)
    collector = AlarmCollector(host="db", user="u", password="p")
    collector.query_recent = AsyncMock(return_value=[])

    assert await collector.query_with_retry(max_retries=0) == []
    assert collector.query_recent.await_count == 0
    assert delays == []

    collector.query_recent.reset_mock()
    assert await collector.query_with_retry(
        max_retries=3, retry_interval=0
    ) == []
    assert collector.query_recent.await_count == 3
    assert delays == [0, 0]

    delays.clear()
    collector.query_recent.reset_mock()
    assert await collector.query_with_retry(
        max_retries=1, retry_interval=2.0
    ) == []
    assert collector.query_recent.await_count == 1
    assert delays == []
