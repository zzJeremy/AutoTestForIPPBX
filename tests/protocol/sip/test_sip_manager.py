"""
SipManager 单元测试
测试 UA 生命周期管理、白名单验证、并发控制
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.protocol.sip.sip_manager import MAX_CLIENTS, SipManager
from app.protocol.sip.sip_user_agent import SipUserAgent


@pytest.fixture
def manager():
    """SipManager 实例"""
    return SipManager(
        socket_path="/tmp/test-ippbx-sip.sock",
        allowed_registrars=["198.51.100.1:5060"],
        allowed_targets=["198.51.100.1"],
    )


@pytest.fixture
def mock_ua():
    """Mock SipUserAgent"""
    ua = AsyncMock(spec=SipUserAgent)
    ua.ua_id = "633000"
    ua.uri = "sip:633000@198.51.100.1:5060"
    ua.is_registered = True
    ua.call_id = None
    # SipManager._handle_hangup 访问 ua._calls / ua._default_call_id 等实例属性
    ua._calls = {}
    ua._default_call_id = None
    ua._call_id = None
    ua._sip_call = None
    ua.calls = {}
    return ua


class TestClearSignalEvents:
    """跨用例信令隔离：clear_signal_events 必须清空活跃与已结束呼叫的事件。"""

    async def test_clear_removes_active_and_completed_events(self, manager: SipManager, mock_ua):
        call = MagicMock()
        call.signal_events = [{"sip_method": "INVITE"}, {"sip_code": "200"}]
        mock_ua.calls = {"c1": call}
        mock_ua._completed_signal_events = [{"sip_method": "BYE"}]
        manager.uas["633000"] = mock_ua

        result = await manager._handle_clear_signal_events({"ua_id": "633000"})

        assert result["cleared"] == 3
        assert call.signal_events == []
        assert mock_ua._completed_signal_events == []

    async def test_clear_unknown_ua_is_noop(self, manager: SipManager):
        result = await manager._handle_clear_signal_events({"ua_id": "no-such-ua"})
        assert result == {"ua_id": "no-such-ua", "cleared": 0}


class TestSipManagerInit:
    """SipManager 初始化测试"""

    def test_default_config(self):
        """默认配置（SEC-007：socket 不再使用 /tmp）"""
        m = SipManager()
        assert m.socket_path == "/run/sipp/manager.sock"
        assert m.allowed_registrars == []
        assert m.allowed_targets == []
        assert m.uas == {}
        assert m._running is False

    def test_custom_config(self):
        """自定义配置"""
        m = SipManager(
            socket_path="/var/run/test.sock",
            allowed_registrars=["host1", "host2"],
            allowed_targets=["198.51.100.49"],
        )
        assert m.allowed_registrars == ["host1", "host2"]
        assert m.allowed_targets == ["198.51.100.49"]


class TestWhitelistValidation:
    """白名单验证测试"""

    def test_validate_registrar_empty_allowlist(self):
        """空白名单应允许所有"""
        m = SipManager()
        assert m._validate_registrar("any-host") is True

    def test_validate_registrar_allowed(self):
        """在白名单中的应通过"""
        m = SipManager(allowed_registrars=["198.51.100.1:5060"])
        assert m._validate_registrar("198.51.100.1:5060") is True

    def test_validate_registrar_denied(self):
        """不在白名单中的应拒绝"""
        m = SipManager(allowed_registrars=["198.51.100.1:5060"])
        assert m._validate_registrar("evil-host:5060") is False

    def test_validate_to_uri_exact_match(self):
        """to_uri 精确匹配 host"""
        m = SipManager(allowed_targets=["198.51.100.1"])
        # 正确匹配
        assert m._validate_to_uri("sip:1001@198.51.100.1") is True
        assert m._validate_to_uri("sip:1001@198.51.100.1:5060") is True
        # 应拒绝子域名绕过
        assert m._validate_to_uri("sip:1001@198.51.100.1.evil.com") is False
        assert m._validate_to_uri("sip:1001@evil-198.51.100.1.com") is False

    def test_validate_to_uri_malformed(self):
        """格式错误的 URI 应拒绝"""
        m = SipManager(allowed_targets=["198.51.100.49"])
        assert m._validate_to_uri("") is False
        assert m._validate_to_uri("not-a-uri") is False

    def test_validate_to_uri_empty_allowlist(self):
        """空的白名单应允许所有"""
        m = SipManager()
        assert m._validate_to_uri("sip:any@anywhere") is True


class TestUAManagement:
    """UA 管理测试"""

    @pytest.mark.asyncio
    async def test_create_ua_success(self, manager: SipManager):
        """创建 UA 成功"""
        # Mock SipUserAgent
        with patch("app.protocol.sip.sip_manager.SipUserAgent") as mock_ua_cls:
            mock_ua_instance = AsyncMock()
            mock_ua_cls.return_value = mock_ua_instance

            params = {
                "ua_id": "633000",
                "config": {
                    "registrar": "198.51.100.1:5060",
                    "username": "633000",
                    "password": "1234",
                },
            }
            result = await manager._handle_create_ua(params)

            assert result["ua_id"] == "633000"
            assert result["status"] == "registered"
            mock_ua_instance.start.assert_awaited_once()
            mock_ua_instance.register.assert_awaited_once()
            assert "633000" in manager.uas

    @pytest.mark.asyncio
    async def test_create_ua_duplicate(self, manager: SipManager, mock_ua):
        """重复创建 UA 应报错"""
        manager.uas["633000"] = mock_ua
        with pytest.raises(ValueError, match="already exists"):
            await manager._handle_create_ua(
                {"ua_id": "633000", "config": {"registrar": "198.51.100.1:5060"}}
            )

    @pytest.mark.asyncio
    async def test_create_ua_registrar_not_allowed(self, manager: SipManager):
        """registrar 不在白名单应拒绝"""
        with pytest.raises(ValueError, match="not in whitelist"):
            await manager._handle_create_ua(
                {"ua_id": "1001", "config": {"registrar": "evil-host"}}
            )

    @pytest.mark.asyncio
    async def test_destroy_ua(self, manager: SipManager, mock_ua):
        """销毁 UA"""
        manager.uas["633000"] = mock_ua
        result = await manager._handle_destroy_ua({"ua_id": "633000"})
        assert result["status"] == "destroyed"
        assert "633000" not in manager.uas
        mock_ua.shutdown.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_destroy_ua_not_found(self, manager: SipManager):
        """销毁不存在的 UA 应报错"""
        with pytest.raises(ValueError, match="not found"):
            await manager._handle_destroy_ua({"ua_id": "nonexistent"})


class TestCallControl:
    """呼叫控制测试"""

    @pytest.mark.asyncio
    async def test_make_call(self, manager: SipManager, mock_ua):
        """发起呼叫"""
        mock_ua.make_call = AsyncMock(return_value="call-001")
        manager.uas["633000"] = mock_ua

        result = await manager._handle_make_call(
            {"from_ua": "633000", "to_uri": "sip:1001@198.51.100.1"}
        )

        assert result["call_id"] == "call-001"
        mock_ua.make_call.assert_awaited_once_with("sip:1001@198.51.100.1")

    @pytest.mark.asyncio
    async def test_make_call_from_not_found(self, manager: SipManager):
        """不存在的 UA 发起呼叫应报错"""
        with pytest.raises(ValueError, match="not found"):
            await manager._handle_make_call(
                {"from_ua": "nonexistent", "to_uri": "sip:1001@198.51.100.1"}
            )

    @pytest.mark.asyncio
    async def test_make_call_target_not_allowed(self, manager: SipManager, mock_ua):
        """目标 URI 不在白名单的应拒绝"""
        manager.uas["633000"] = mock_ua
        with pytest.raises(ValueError, match="not allowed"):
            await manager._handle_make_call(
                {"from_ua": "633000", "to_uri": "sip:1001@evil.com"}
            )

    @pytest.mark.asyncio
    async def test_hangup(self, manager: SipManager, mock_ua):
        """挂断呼叫"""
        manager.uas["633000"] = mock_ua
        result = await manager._handle_hangup({"ua_id": "633000"})
        assert result["status"] == "hung_up"
        mock_ua.hangup.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_answer(self, manager: SipManager, mock_ua):
        """接听呼叫"""
        manager.uas["633000"] = mock_ua
        result = await manager._handle_answer({"ua_id": "633000"})
        assert result["status"] == "answered"
        mock_ua.answer.assert_awaited_once()


class TestDualWriteConsistency:
    """M8 双写一致性测试"""

    @pytest.mark.asyncio
    async def test_registry_uas_consistency_after_create(self, manager: SipManager):
        """创建 UA 后 uas 和 registry._uas 应保持一致"""
        from app.protocol.sip.sip_ua_registry import SipUaRegistry

        manager._registry = SipUaRegistry(
            endpoint=MagicMock(),
            allowed_registrars=["198.51.100.1:5060"],
            allowed_targets=["198.51.100.1"],
        )

        with patch("app.protocol.sip.sip_manager.SipUserAgent") as mock_ua_cls:
            mock_ua_instance = AsyncMock()
            mock_ua_cls.return_value = mock_ua_instance

            await manager._handle_create_ua(
                {
                    "ua_id": "633000",
                    "config": {
                        "registrar": "198.51.100.1:5060",
                        "password": "1234",
                    },
                }
            )

            assert set(manager.uas.keys()) == set(manager._registry._uas.keys())
            assert "633000" in manager.uas
            assert "633000" in manager._registry._uas

    @pytest.mark.asyncio
    async def test_registry_uas_consistency_after_destroy(
        self, manager: SipManager, mock_ua
    ):
        """销毁 UA 后 uas 和 registry._uas 应保持一致"""
        from app.protocol.sip.sip_ua_registry import SipUaRegistry

        manager._registry = SipUaRegistry(
            endpoint=MagicMock(),
            allowed_registrars=["198.51.100.1:5060"],
            allowed_targets=["198.51.100.1"],
        )
        manager.uas["633000"] = mock_ua
        manager._registry._uas["633000"] = mock_ua

        await manager._handle_destroy_ua({"ua_id": "633000"})

        assert "633000" not in manager.uas
        assert "633000" not in manager._registry._uas
        assert set(manager.uas.keys()) == set(manager._registry._uas.keys())


class TestConcurrency:
    """并发控制测试"""

    @pytest.mark.asyncio
    async def test_max_clients_limit(self, manager: SipManager):
        """超过最大连接数应拒绝"""
        mock_reader = AsyncMock()
        mock_writer = AsyncMock()

        manager._client_count = MAX_CLIENTS
        await manager._handle_client(mock_reader, mock_writer)

        mock_writer.close.assert_called_once()
        mock_writer.wait_closed.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_dispatch_unknown_method(self, manager: SipManager):
        """未知方法应返回错误"""
        response = await manager._dispatch({"method": "unknown", "params": {}})
        assert "error" in response
        assert "Unknown" in response["error"]

    @pytest.mark.asyncio
    async def test_dispatch_success(self, manager: SipManager):
        """已知方法应正确分发"""
        response = await manager._dispatch({"method": "ping", "params": {}})
        assert "result" in response
        assert response["result"]["status"] == "ok"


class TestDynamicWhitelist:
    """执行期设备级 registrar 白名单同步。

    回归 EXEC-20261129132653-216d45：插件本地放行 device_config.sip_registrar，
    SipManager 服务级白名单却不含该地址，导致 create_ua 被拒。
    """

    @pytest.mark.asyncio
    async def test_add_allowed_registrars_then_create_ua(self, manager: SipManager):
        """同步设备级 registrar 后，create_ua 不再被服务端白名单拒绝"""
        with patch("app.protocol.sip.sip_manager.SipUserAgent") as mock_ua_cls:
            mock_ua_cls.return_value = AsyncMock()
            params = {
                "ua_id": "489999",
                "config": {
                    "registrar": "198.51.100.21:5060",
                    "username": "489999",
                    "password": "1234",
                },
            }
            with pytest.raises(ValueError, match="not in whitelist"):
                await manager._handle_create_ua(params)

            result = await manager._handle_add_allowed_registrars(
                {"registrars": ["198.51.100.21:5060", "198.51.100.1:5060", "  "]}
            )
            assert result["added"] == ["198.51.100.21:5060"]
            assert "198.51.100.21:5060" in manager.allowed_registrars
            assert "198.51.100.21" in manager.allowed_targets
            if manager._registry is not None:  # 单测未 start() 时注册表尚未建立
                assert manager._registry._allowed_registrars is manager.allowed_registrars

            created = await manager._handle_create_ua(params)
            assert created["status"] == "registered"

    @pytest.mark.asyncio
    async def test_dispatch_add_allowed_registrars(self, manager: SipManager):
        """新 RPC 可由 _dispatch 正常分发"""
        response = await manager._dispatch({
            "method": "add_allowed_registrars",
            "params": {"registrars": ["198.51.100.21:5060"]},
        })
        assert "result" in response
        assert response["result"]["added"] == ["198.51.100.21:5060"]
