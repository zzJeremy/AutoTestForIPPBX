"""R-01-A 单测：keepalive 观测/软上限（不淘汰对象）+ SipManager 空闲受控回收。"""

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import app.protocol.sip.sip_endpoint as ep_mod
import app.protocol.sip.sip_manager as manager_mod
from app.protocol.sip.sip_endpoint import (
    EndpointConfig,
    EndpointState,
    SipEndpoint,
    check_keepalive_thresholds,
    consume_recycle_request,
    endpoint_recycle_requested,
    keepalive_stats,
    keepalive_thresholds,
    pjsua2_keepalive,
    reset_keepalive_recycle_request,
)
from app.protocol.sip.sip_manager import SipManager
from app.protocol.sip.sip_ua_registry import SipUaRegistry

R01_ENV_VARS = (
    "IPPBX_PJSUA2_MAX_KEEPALIVE",
    "IPPBX_PJSUA2_MAX_RSS_MB",
    "IPPBX_PJSUA2_RECYCLE_AFTER_CALLS",
    "IPPBX_PJSUA2_IDLE_RECYCLE_SECONDS",
    "IPPBX_PJSUA2_RECYCLE_ENABLED",
    "IPPBX_PJSUA2_RECYCLE_CHECK_SECONDS",
)


@pytest.fixture(autouse=True)
def r01_state(monkeypatch):
    """隔离 keepalive 全局状态：替换列表（不丢弃真实代理引用）并清空计数/环境变量。"""
    monkeypatch.setattr(ep_mod, "_PJSUA2_KEEPALIVE", [])
    for name in R01_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    ep_mod._reset_keepalive_state_for_tests()
    yield
    ep_mod._reset_keepalive_state_for_tests()


class _FakeCall:
    pass


class _FakeAccountProxy:
    pass


class TestKeepaliveStats:
    def test_counts_by_type_and_tag_and_is_read_only(self):
        a, b = _FakeCall(), _FakeCall()
        c = _FakeAccountProxy()
        pjsua2_keepalive(a)
        pjsua2_keepalive(b)
        pjsua2_keepalive(c, tag="account")

        stats = keepalive_stats()
        assert stats["count"] == 3
        assert stats["by_type"] == {"_FakeCall": 2, "account": 1}
        assert stats["calls_registered"] == 2
        assert stats["rss_bytes"] > 0
        assert stats["rss_mb"] > 0
        assert stats["uptime_seconds"] >= 0
        assert stats["generation"] == 0
        assert stats["recycle_requested"] is False
        assert stats["recycle_reason"] is None
        thresholds = stats["thresholds"]
        assert thresholds["max_keepalive"] == 50000
        assert thresholds["max_rss_mb"] == 1536
        assert thresholds["recycle_after_calls"] == 20000
        assert thresholds["idle_recycle_seconds"] == 300.0
        assert thresholds["recycle_enabled"] is True
        assert thresholds["recycle_check_seconds"] == 60.0

        # 快照只读：对象列表保持不变
        assert ep_mod._PJSUA2_KEEPALIVE == [a, b, c]
        assert keepalive_stats()["count"] == 3

    def test_backward_compatible_signature_without_tag(self):
        obj = object()
        pjsua2_keepalive(obj)
        assert ep_mod._PJSUA2_KEEPALIVE == [obj]
        assert keepalive_stats()["by_type"] == {"object": 1}

    def test_env_overrides_thresholds(self, monkeypatch):
        monkeypatch.setenv("IPPBX_PJSUA2_MAX_KEEPALIVE", "123")
        monkeypatch.setenv("IPPBX_PJSUA2_MAX_RSS_MB", "2048")
        monkeypatch.setenv("IPPBX_PJSUA2_RECYCLE_AFTER_CALLS", "456")
        monkeypatch.setenv("IPPBX_PJSUA2_IDLE_RECYCLE_SECONDS", "42")
        monkeypatch.setenv("IPPBX_PJSUA2_RECYCLE_ENABLED", "false")
        monkeypatch.setenv("IPPBX_PJSUA2_RECYCLE_CHECK_SECONDS", "7.5")

        thresholds = keepalive_thresholds()
        assert thresholds == {
            "max_keepalive": 123,
            "max_rss_mb": 2048,
            "recycle_after_calls": 456,
            "idle_recycle_seconds": 42.0,
            "recycle_enabled": False,
            "recycle_check_seconds": 7.5,
        }
        assert keepalive_stats()["thresholds"] == thresholds

    def test_invalid_env_falls_back_to_defaults(self, monkeypatch):
        monkeypatch.setenv("IPPBX_PJSUA2_MAX_KEEPALIVE", "not-a-number")
        monkeypatch.setenv("IPPBX_PJSUA2_MAX_RSS_MB", "-5")
        monkeypatch.setenv("IPPBX_PJSUA2_RECYCLE_ENABLED", "maybe")
        thresholds = keepalive_thresholds()
        assert thresholds["max_keepalive"] == 50000
        assert thresholds["max_rss_mb"] == 1536
        assert thresholds["recycle_enabled"] is True


class TestKeepaliveSoftLimits:
    def test_count_threshold_requests_recycle_without_eviction(self, monkeypatch, caplog):
        monkeypatch.setenv("IPPBX_PJSUA2_MAX_KEEPALIVE", "2")
        caplog.set_level(logging.WARNING, logger=ep_mod.logger.name)

        first, second, third = _FakeCall(), _FakeCall(), _FakeCall()
        pjsua2_keepalive(first)
        assert endpoint_recycle_requested() is False
        pjsua2_keepalive(second)

        stats = keepalive_stats()
        assert stats["recycle_requested"] is True
        assert "keepalive_count=2>=2" in stats["recycle_reason"]
        assert endpoint_recycle_requested() is True
        # 软上限绝不删除/淘汰对象
        assert ep_mod._PJSUA2_KEEPALIVE == [first, second]
        assert len(ep_mod._PJSUA2_KEEPALIVE) == 2

        # 继续注册仍保留全部对象，且告警只记录一次
        pjsua2_keepalive(third)
        assert ep_mod._PJSUA2_KEEPALIVE == [first, second, third]
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1
        assert "soft threshold" in warnings[0].getMessage()

    def test_rss_threshold_requests_recycle(self, monkeypatch, caplog):
        monkeypatch.setenv("IPPBX_PJSUA2_MAX_RSS_MB", "1")
        monkeypatch.setattr(ep_mod, "_read_rss_bytes", lambda *a, **k: 2 * 1024 * 1024)
        caplog.set_level(logging.WARNING, logger=ep_mod.logger.name)
        obj = _FakeAccountProxy()
        pjsua2_keepalive(obj)

        stats = keepalive_stats()
        assert stats["rss_bytes"] == 2 * 1024 * 1024
        assert stats["recycle_requested"] is True
        assert "rss_bytes=" in stats["recycle_reason"]
        assert ep_mod._PJSUA2_KEEPALIVE == [obj]
        # 重复检查不重复告警
        assert check_keepalive_thresholds() == stats["recycle_reason"]
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1

    def test_calls_threshold_counts_call_proxies_only(self, monkeypatch):
        monkeypatch.setenv("IPPBX_PJSUA2_RECYCLE_AFTER_CALLS", "2")
        pjsua2_keepalive(_FakeAccountProxy())
        pjsua2_keepalive(_FakeCall())
        assert endpoint_recycle_requested() is False
        pjsua2_keepalive(_FakeCall())
        stats = keepalive_stats()
        assert stats["calls_registered"] == 2
        assert stats["recycle_requested"] is True
        assert "calls_registered=2>=2" in stats["recycle_reason"]

    def test_disabled_never_requests_recycle(self, monkeypatch):
        monkeypatch.setenv("IPPBX_PJSUA2_MAX_KEEPALIVE", "1")
        monkeypatch.setenv("IPPBX_PJSUA2_RECYCLE_ENABLED", "false")
        for _ in range(3):
            pjsua2_keepalive(_FakeCall())
        stats = keepalive_stats()
        assert stats["recycle_requested"] is False
        assert stats["recycle_reason"] is None
        assert check_keepalive_thresholds() is None
        assert len(ep_mod._PJSUA2_KEEPALIVE) == 3

    def test_consume_and_reset_request(self, monkeypatch):
        monkeypatch.setenv("IPPBX_PJSUA2_MAX_KEEPALIVE", "1")
        pjsua2_keepalive(_FakeCall())
        assert endpoint_recycle_requested() is True
        reason = consume_recycle_request()
        assert reason and "keepalive_count=1>=1" in reason
        assert endpoint_recycle_requested() is False
        assert keepalive_stats()["recycle_requested"] is False
        assert consume_recycle_request() is None

        pjsua2_keepalive(_FakeCall())
        assert endpoint_recycle_requested() is True
        reset_keepalive_recycle_request()
        assert endpoint_recycle_requested() is False
        assert keepalive_stats()["recycle_reason"] is None


class TestEndpointGeneration:
    async def test_generation_increments_on_start_and_stop(self):
        with patch(
            "app.config.get_settings",
            return_value=SimpleNamespace(allow_mock_plugins=True),
        ):
            ep = SipEndpoint(mock_mode=True)
            assert keepalive_stats()["generation"] == 0
            await ep.start(EndpointConfig())
            assert keepalive_stats()["generation"] == 1
            assert ep.keepalive_stats()["generation"] == 1
            await ep.stop()
            assert keepalive_stats()["generation"] == 2


def _make_manager(tmp_path) -> SipManager:
    return SipManager(socket_path=str(tmp_path / "manager.sock"))


class TestManagerRecycle:
    async def test_idle_recycle_stops_and_sets_exit_requested(self, tmp_path, monkeypatch):
        monkeypatch.setenv("IPPBX_PJSUA2_IDLE_RECYCLE_SECONDS", "300")
        mgr = _make_manager(tmp_path)
        mgr._clock = lambda: 1000.0
        mgr._last_activity_at = 0.0
        mgr.stop = AsyncMock()
        mgr.request_recycle("unit-idle")

        assert await mgr._maybe_recycle() is True
        mgr.stop.assert_awaited_once()
        assert mgr.exit_requested is True
        # 已请求退出后不再重复回收
        assert await mgr._maybe_recycle() is False
        mgr.stop.assert_awaited_once()

    async def test_endpoint_threshold_request_triggers_recycle(self, tmp_path, monkeypatch):
        monkeypatch.setenv("IPPBX_PJSUA2_MAX_KEEPALIVE", "1")
        pjsua2_keepalive(_FakeCall())
        mgr = _make_manager(tmp_path)
        mgr._clock = lambda: 1000.0
        mgr._last_activity_at = 0.0
        mgr.stop = AsyncMock()

        assert await mgr._maybe_recycle() is True
        mgr.stop.assert_awaited_once()
        assert mgr.exit_requested is True
        assert endpoint_recycle_requested() is False

    async def test_active_ua_busy_pending_recent_activity_defer(
        self, tmp_path, monkeypatch, caplog
    ):
        monkeypatch.setenv("IPPBX_PJSUA2_IDLE_RECYCLE_SECONDS", "300")
        caplog.set_level(logging.WARNING, logger=manager_mod.logger.name)
        mgr = _make_manager(tmp_path)
        mgr._clock = lambda: 1000.0
        mgr._last_activity_at = 0.0
        mgr.stop = AsyncMock()
        mgr.request_recycle("busy-check")

        # 活跃 UA
        mgr.uas["633000"] = MagicMock()
        assert await mgr._maybe_recycle(1000.0) is False
        mgr.uas.clear()
        # busy 标志
        mgr._busy = True
        assert await mgr._maybe_recycle(1000.0) is False
        mgr._busy = False
        # 有在途命令
        mgr._pending_cmd_count = 1
        assert await mgr._maybe_recycle(1000.0) is False
        mgr._pending_cmd_count = 0
        # 活动时间不足 idle 秒
        mgr._last_activity_at = 900.0
        assert await mgr._maybe_recycle(1000.0) is False
        mgr.stop.assert_not_awaited()
        # 只告警一次 deferred
        deferred = [r for r in caplog.records if "recycle deferred" in r.getMessage()]
        assert len(deferred) == 1

        # 全部空闲条件满足后才执行
        mgr._last_activity_at = 0.0
        assert await mgr._maybe_recycle(1000.0) is True
        mgr.stop.assert_awaited_once()
        assert mgr.exit_requested is True

    async def test_registry_in_call_and_health_error_defer(self, tmp_path):
        mgr = _make_manager(tmp_path)
        mgr._clock = lambda: 1000.0
        mgr._last_activity_at = 0.0
        mgr.stop = AsyncMock()
        mgr.request_recycle("registry")
        registry = MagicMock()
        registry.health = AsyncMock(
            return_value=SimpleNamespace(total=0, registered=0, in_call=1)
        )
        mgr._registry = registry

        assert await mgr._maybe_recycle(1000.0) is False
        registry.health = AsyncMock(side_effect=RuntimeError("health failed"))
        assert await mgr._maybe_recycle(1000.0) is False
        mgr.stop.assert_not_awaited()
        assert mgr.exit_requested is False

    async def test_disabled_never_recycles(self, tmp_path, monkeypatch):
        monkeypatch.setenv("IPPBX_PJSUA2_RECYCLE_ENABLED", "false")
        mgr = _make_manager(tmp_path)
        mgr._clock = lambda: 1000.0
        mgr._last_activity_at = 0.0
        mgr.stop = AsyncMock()
        mgr.request_recycle("disabled")

        assert await mgr._maybe_recycle(1000.0) is False
        mgr.stop.assert_not_awaited()
        assert mgr.exit_requested is False

    async def test_records_activity_ignores_readonly_commands(self, tmp_path):
        mgr = _make_manager(tmp_path)
        mgr._clock = lambda: 50.0
        mgr._last_activity_at = 0.0
        await mgr._dispatch({"method": "ping", "params": {}})
        assert mgr._last_activity_at == 0.0
        await mgr._dispatch({"method": "get_keepalive_stats", "params": {}})
        assert mgr._last_activity_at == 0.0
        await mgr._dispatch({
            "method": "add_allowed_registrars",
            "params": {"registrars": ["198.51.100.6:5060"]},
        })
        assert mgr._last_activity_at == 50.0

    async def test_ping_busy_and_health_include_keepalive_stats(self, tmp_path):
        mgr = _make_manager(tmp_path)
        busy = await mgr._dispatch({"method": "set_busy", "params": {}})
        assert busy["result"] == {"busy": True}
        assert mgr.busy is True

        ping = await mgr._dispatch({"method": "ping", "params": {}})
        result = ping["result"]
        assert result["status"] == "ok"
        assert result["busy"] is True
        assert result["recycle_requested"] is False
        assert result["keepalive"]["count"] == 0
        assert "thresholds" in result["keepalive"]

        stats = await mgr._dispatch({"method": "get_keepalive_stats", "params": {}})
        payload = stats["result"]
        assert payload["manager"]["busy"] is True
        assert payload["manager"]["ua_count"] == 0
        assert "rss_bytes" in payload and "generation" in payload

        released = await mgr._dispatch({"method": "release_busy", "params": {}})
        assert released["result"] == {"busy": False}
        assert mgr.busy is False

        mgr._registry = SipUaRegistry(
            endpoint=SimpleNamespace(mock_mode=True, state=EndpointState.RUNNING)
        )
        health = await mgr._handle_get_registry_health({})
        assert health["total"] == 0
        assert health["recycle_requested"] is False
        assert health["keepalive"]["count"] == 0

    async def test_stop_cancels_monitor_task_and_is_idempotent(self, tmp_path, monkeypatch):
        monkeypatch.setenv("IPPBX_PJSUA2_RECYCLE_CHECK_SECONDS", "0.05")
        mgr = _make_manager(tmp_path)
        mgr._running = True
        task = asyncio.create_task(mgr._recycle_monitor())
        mgr._recycle_task = task
        await asyncio.sleep(0)
        with patch.object(manager_mod.SipUserAgent, "destroy_endpoint", new=AsyncMock()):
            await mgr.stop()
            await mgr.stop()  # 幂等
        assert task.done()
        assert mgr._recycle_task is None
        assert mgr._running is False

    async def test_monitor_continues_after_exception(self, tmp_path, monkeypatch):
        monkeypatch.setenv("IPPBX_PJSUA2_RECYCLE_CHECK_SECONDS", "0.05")
        mgr = _make_manager(tmp_path)
        mgr._running = True
        mgr._maybe_recycle = AsyncMock(side_effect=RuntimeError("boom"))
        task = asyncio.create_task(mgr._recycle_monitor())
        try:
            await asyncio.sleep(0.16)
            assert not task.done()
            assert mgr._maybe_recycle.await_count >= 1
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    async def test_monitor_triggers_recycle_when_idle(self, tmp_path, monkeypatch):
        monkeypatch.setenv("IPPBX_PJSUA2_RECYCLE_CHECK_SECONDS", "0.05")
        mgr = _make_manager(tmp_path)
        mgr._running = True
        mgr._clock = lambda: 1000.0
        mgr._last_activity_at = 0.0
        mgr.stop = AsyncMock()
        mgr.request_recycle("monitor")
        task = asyncio.create_task(mgr._recycle_monitor())
        mgr._recycle_task = task
        for _ in range(50):
            if mgr.exit_requested:
                break
            await asyncio.sleep(0.02)
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert mgr.exit_requested is True
        mgr.stop.assert_awaited_once()

    async def test_run_loop_returns_zero_and_stops(self, tmp_path):
        mgr = _make_manager(tmp_path)
        mgr.start = AsyncMock()
        mgr.stop = AsyncMock()
        mgr._running = True
        mgr.exit_requested = True
        assert await mgr.run() == 0
        mgr.start.assert_awaited_once()
        mgr.stop.assert_awaited_once()
