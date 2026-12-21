"""批次级证据采集池复用（CDR/告警采集器 + DeviceDb）单元测试。"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.engine.evidence_scope import (
    activate_batch_scope,
    close_batch_scope,
    get_batch_pool,
)
from app.services import device_access
from app.services.evidence_pool import EvidenceBatchPool

pytestmark = pytest.mark.unit


def _settings(**overrides):
    base = dict(
        ippbx_mysql_host="192.0.2.10",
        ippbx_mysql_port=3306,
        ippbx_mysql_user="u",
        ippbx_mysql_password="p",
        ippbx_mysql_database="ippbx",
        ippbx_cdr_table_prefix="cdr",
        ippbx_cdr_lookback_days=2,
        device_timezone="Asia/Shanghai",
    )
    base.update(overrides)
    return SimpleNamespace(**base)


class _FakeCollector:
    created = 0

    def __init__(self, **kwargs):
        type(self).created += 1
        self.kwargs = kwargs
        self.close = AsyncMock()
        self.query_with_retry = AsyncMock(return_value=[])


async def test_open_collector_reuses_instance_inside_batch_pool(monkeypatch):
    from app.engine.verification import _close_collector, _open_collector
    from app.services.cdr_collector import CdrDataCollector

    _FakeCollector.created = 0
    pool = activate_batch_scope()
    try:
        assert isinstance(pool, EvidenceBatchPool)
        assert get_batch_pool() is pool
        settings = _settings()
        case = SimpleNamespace(caller_device_id=None)
        with patch(
            "app.services.cdr_collector.CdrDataCollector.from_settings",
            side_effect=lambda s: _FakeCollector(host=s.ippbx_mysql_host),
        ):
            first = await _open_collector(CdrDataCollector, case, None, {}, settings)
            second = await _open_collector(CdrDataCollector, case, None, {}, settings)
            assert first is second
            assert _FakeCollector.created == 1
            # 池内实例逐例 _close_collector 不关闭
            await _close_collector(first)
            first.close.assert_not_awaited()

            # 不同连接参数 → 不同实例
            third = await _open_collector(
                CdrDataCollector, case, None, {}, _settings(ippbx_mysql_host="192.0.2.11"),
            )
            assert third is not first
            assert _FakeCollector.created == 2
    finally:
        await close_batch_scope(pool)
    first.close.assert_awaited_once()
    third.close.assert_awaited_once()
    assert get_batch_pool() is None

    # 池关闭后重新打开 → 新实例
    _FakeCollector.created = 0
    pool2 = activate_batch_scope()
    try:
        settings = _settings()
        case = SimpleNamespace(caller_device_id=None)
        with patch(
            "app.services.cdr_collector.CdrDataCollector.from_settings",
            side_effect=lambda s: _FakeCollector(host=s.ippbx_mysql_host),
        ):
            fresh = await _open_collector(CdrDataCollector, case, None, {}, settings)
            assert fresh is not first
            assert _FakeCollector.created == 1
    finally:
        await close_batch_scope(pool2)


async def test_close_collector_without_pool_still_closes(monkeypatch):
    collector = MagicMock(close=AsyncMock())
    from app.engine.verification import _close_collector

    assert get_batch_pool() is None
    await _close_collector(collector)
    collector.close.assert_awaited_once()


async def test_device_db_reused_inside_batch_scope_and_closed_once():
    created = []

    def _factory(**kwargs):
        db = MagicMock()
        db.kwargs = kwargs
        db.close = AsyncMock()
        created.append(db)
        return db

    conn_params = {"host": "192.0.2.10", "port": 3306, "user": "u", "password": "p", "db": "ippbx"}
    # 未激活批次池：每次打开/关闭（保持旧行为）
    with patch("app.services.device_db.DeviceDb", side_effect=_factory):
        async with device_access._device_db(conn_params) as db1:
            pass
        async with device_access._device_db(conn_params) as db2:
            pass
    assert db1 is not db2
    db1.close.assert_awaited_once()
    db2.close.assert_awaited_once()
    created.clear()

    # 激活批次池：同连接参数复用同一 DeviceDb，批次结束统一关闭
    pool = activate_batch_scope()
    try:
        with patch("app.services.device_db.DeviceDb", side_effect=_factory):
            async with device_access._device_db(conn_params) as db_a:
                async with device_access._device_db(dict(conn_params)) as db_b:
                    assert db_b is db_a
                db_a.close.assert_not_awaited()
            assert len(created) == 1
        assert get_batch_pool() is pool
    finally:
        await close_batch_scope(pool)
    db_a.close.assert_awaited_once()
    assert get_batch_pool() is None


async def test_batch_pool_get_or_create_is_concurrent_safe():
    import asyncio

    pool = EvidenceBatchPool()
    calls = []

    async def _run(key):
        lock = pool.lock_for(key)
        async with lock:
            if key not in pool.collectors:
                await asyncio.sleep(0.01)
                calls.append(key)
                pool.collectors[key] = object()
            return pool.collectors[key]

    results = await asyncio.gather(*[_run("k") for _ in range(5)])
    assert len(calls) == 1
    assert len({id(item) for item in results}) == 1
