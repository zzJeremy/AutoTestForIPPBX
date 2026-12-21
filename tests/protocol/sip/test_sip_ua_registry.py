"""
SipUaRegistry 单元测试

覆盖：
- create + get + list_status + destroy 完整流程
- 重复 ua_id 抛错
- 白名单拒绝非法 registrar
- password 缺失抛错
- health 字段正确
- shutdown_all 并行关闭
- mock 模式全流程
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.protocol.sip.sip_ua_registry import (
    AccountConfig,
    SipUaRegistry,
)


@pytest.fixture
def mock_endpoint():
    """创建 mock SipEndpoint"""
    ep = MagicMock()
    ep.mock_mode = True
    ep.state = MagicMock()
    ep.state.__eq__ = lambda self, other: True  # EndpointState.RUNNING
    ep.run_in_pjsip_thread = AsyncMock()
    return ep


@pytest.fixture
def mock_event_bridge():
    """创建 mock SipEventBridge"""
    bridge = MagicMock()
    bridge.publish = AsyncMock()
    return bridge


@pytest.fixture
def registry(mock_endpoint, mock_event_bridge):
    """创建 SipUaRegistry 实例"""
    return SipUaRegistry(
        endpoint=mock_endpoint,
        event_bridge=mock_event_bridge,
        allowed_registrars=["198.51.100.1:5060"],
        allowed_targets=["198.51.100.1"],
    )


@pytest.fixture
def valid_config():
    """创建有效的 AccountConfig"""
    return AccountConfig(
        ua_id="ua-001",
        registrar="198.51.100.1:5060",
        username="7634999",
        password="ExampleSipPass01",
    )


class TestCreate:
    """create 方法测试"""

    @pytest.mark.asyncio
    async def test_create_success(self, registry, valid_config):
        """创建 UA 成功"""
        with patch("app.protocol.sip.sip_user_agent.SipUserAgent") as MockUA:
            mock_ua = MagicMock()
            mock_ua.start = AsyncMock()
            mock_ua.register = AsyncMock()
            mock_ua.is_registered = True
            mock_ua.uri = "sip:7634999@198.51.100.1"
            mock_ua.call_id = None
            mock_ua.on = MagicMock()
            MockUA.return_value = mock_ua

            ua_id = await registry.create(valid_config)
            assert ua_id == "ua-001"
            assert registry.get("ua-001") is mock_ua
            mock_ua.start.assert_awaited_once()
            mock_ua.register.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_create_duplicate_ua_id_raises(self, registry, valid_config):
        """重复 ua_id 抛 ValueError"""
        with patch("app.protocol.sip.sip_user_agent.SipUserAgent") as MockUA:
            mock_ua = MagicMock()
            mock_ua.start = AsyncMock()
            mock_ua.register = AsyncMock()
            mock_ua.on = MagicMock()
            MockUA.return_value = mock_ua

            await registry.create(valid_config)
            with pytest.raises(ValueError, match="already exists"):
                await registry.create(valid_config)

    @pytest.mark.asyncio
    async def test_create_empty_ua_id_raises(self, registry):
        """空 ua_id 抛 ValueError"""
        config = AccountConfig(
            ua_id="", registrar="198.51.100.1:5060", username="test", password="ExampleSipPass01"
        )
        with pytest.raises(ValueError, match="Invalid ua_id"):
            await registry.create(config)

    @pytest.mark.asyncio
    async def test_create_missing_password_raises(self, registry):
        """缺失 password 抛 ValueError"""
        config = AccountConfig(
            ua_id="ua-001", registrar="198.51.100.1:5060", username="test", password=""
        )
        with pytest.raises(ValueError, match="password is required"):
            await registry.create(config)

    @pytest.mark.asyncio
    async def test_create_registrar_not_in_whitelist_raises(self, registry):
        """registrar 不在白名单抛 ValueError"""
        config = AccountConfig(
            ua_id="ua-001", registrar="evil.com:5060", username="test", password="ExampleSipPass01"
        )
        with pytest.raises(ValueError, match="not in whitelist"):
            await registry.create(config)

    @pytest.mark.asyncio
    async def test_create_empty_whitelist_allows_all(
        self, mock_endpoint, mock_event_bridge
    ):
        """空白名单允许所有 registrar"""
        registry = SipUaRegistry(endpoint=mock_endpoint, event_bridge=mock_event_bridge)
        config = AccountConfig(
            ua_id="ua-001", registrar="any.com:5060", username="test", password="ExampleSipPass01"
        )

        with patch("app.protocol.sip.sip_user_agent.SipUserAgent") as MockUA:
            mock_ua = MagicMock()
            mock_ua.start = AsyncMock()
            mock_ua.register = AsyncMock()
            mock_ua.on = MagicMock()
            MockUA.return_value = mock_ua

            ua_id = await registry.create(config)
            assert ua_id == "ua-001"


class TestDestroy:
    """destroy 方法测试"""

    @pytest.mark.asyncio
    async def test_destroy_success(self, registry, valid_config):
        """销毁 UA 成功"""
        with patch("app.protocol.sip.sip_user_agent.SipUserAgent") as MockUA:
            mock_ua = MagicMock()
            mock_ua.start = AsyncMock()
            mock_ua.register = AsyncMock()
            mock_ua.shutdown = AsyncMock()
            mock_ua.on = MagicMock()
            MockUA.return_value = mock_ua

            await registry.create(valid_config)
            await registry.destroy("ua-001")
            assert registry.get("ua-001") is None
            mock_ua.shutdown.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_destroy_not_found_raises(self, registry):
        """销毁不存在的 UA 抛 ValueError"""
        with pytest.raises(ValueError, match="not found"):
            await registry.destroy("nonexistent")

    @pytest.mark.asyncio
    async def test_destroy_removes_on_shutdown_error(self, registry, valid_config):
        """shutdown 异常时仍从注册表删除"""
        with patch("app.protocol.sip.sip_user_agent.SipUserAgent") as MockUA:
            mock_ua = MagicMock()
            mock_ua.start = AsyncMock()
            mock_ua.register = AsyncMock()
            mock_ua.shutdown = AsyncMock(side_effect=RuntimeError("boom"))
            mock_ua.on = MagicMock()
            MockUA.return_value = mock_ua

            await registry.create(valid_config)
            await registry.destroy("ua-001")
            assert registry.get("ua-001") is None


class TestListStatus:
    """list_status 方法测试"""

    @pytest.mark.asyncio
    async def test_list_status_empty(self, registry):
        """空注册表返回空列表"""
        result = registry.list_status()
        assert result == []

    @pytest.mark.asyncio
    async def test_list_status_with_uas(self, registry, valid_config):
        """列出 UA 状态"""
        with patch("app.protocol.sip.sip_user_agent.SipUserAgent") as MockUA:
            mock_ua = MagicMock()
            mock_ua.start = AsyncMock()
            mock_ua.register = AsyncMock()
            mock_ua.is_registered = True
            mock_ua.uri = "sip:7634999@198.51.100.1"
            mock_ua.call_id = None
            mock_ua.on = MagicMock()
            MockUA.return_value = mock_ua

            await registry.create(valid_config)
            statuses = registry.list_status()
            assert len(statuses) == 1
            assert statuses[0].ua_id == "ua-001"
            assert statuses[0].registered is True
            assert statuses[0].state == "registered"


class TestHealth:
    """health 方法测试"""

    @pytest.mark.asyncio
    async def test_health_empty(self, registry):
        """空注册表健康状态"""
        health = await registry.health()
        assert health.total == 0
        assert health.registered == 0
        assert health.in_call == 0
        assert health.mock_mode is True

    @pytest.mark.asyncio
    async def test_health_with_uas(self, registry, valid_config):
        """有 UA 时的健康状态"""
        with patch("app.protocol.sip.sip_user_agent.SipUserAgent") as MockUA:
            mock_ua = MagicMock()
            mock_ua.start = AsyncMock()
            mock_ua.register = AsyncMock()
            mock_ua.is_registered = True
            mock_ua.uri = "sip:7634999@198.51.100.1"
            mock_ua.call_id = "call-001"
            mock_ua.on = MagicMock()
            MockUA.return_value = mock_ua

            await registry.create(valid_config)
            health = await registry.health()
            assert health.total == 1
            assert health.registered == 1
            assert health.in_call == 1
            assert health.mock_mode is True


class TestShutdownAll:
    """shutdown_all 方法测试"""

    @pytest.mark.asyncio
    async def test_shutdown_all_empty(self, registry):
        """空注册表 shutdown_all 不报错"""
        await registry.shutdown_all()

    @pytest.mark.asyncio
    async def test_shutdown_all_clears(self, registry, valid_config):
        """shutdown_all 清空注册表"""
        with patch("app.protocol.sip.sip_user_agent.SipUserAgent") as MockUA:
            mock_ua = MagicMock()
            mock_ua.start = AsyncMock()
            mock_ua.register = AsyncMock()
            mock_ua.shutdown = AsyncMock()
            mock_ua.on = MagicMock()
            MockUA.return_value = mock_ua

            await registry.create(valid_config)
            assert len(registry.list_status()) == 1
            await registry.shutdown_all()
            assert len(registry.list_status()) == 0


class TestGet:
    """get 方法测试"""

    def test_get_not_found(self, registry):
        """获取不存在的 UA 返回 None"""
        assert registry.get("nonexistent") is None


class TestMockMode:
    """mock 模式验证"""

    def test_mock_mode_from_endpoint(self, registry):
        """mock_mode 委托给 endpoint"""
        assert registry.mock_mode is True

    @pytest.mark.asyncio
    async def test_create_in_mock_mode(self, registry, valid_config):
        """mock 模式下创建 UA 成功"""
        with patch("app.protocol.sip.sip_user_agent.SipUserAgent") as MockUA:
            mock_ua = MagicMock()
            mock_ua.start = AsyncMock()
            mock_ua.register = AsyncMock()
            mock_ua.on = MagicMock()
            MockUA.return_value = mock_ua

            ua_id = await registry.create(valid_config)
            assert ua_id == "ua-001"
