"""
SipAccount 单元测试

覆盖:
- AccountConfig 必填字段缺失抛 ValueError
- mock 模式 register/unregister 状态转换
- 回调被触发且 payload 正确
- 重复 register 幂等
- 未注册直接 unregister 不报错
- 并发 register 串行化
"""

import asyncio
from unittest.mock import MagicMock, patch

import pytest

from app.protocol.sip.sip_account import (
    AccountConfig,
    AccountState,
    SipAccount,
)
from app.protocol.sip.sip_endpoint import EndpointConfig, SipEndpoint


@pytest.fixture(autouse=True)
def force_mock_mode():
    """强制 mock 模式"""
    with patch("app.protocol.sip.sip_endpoint._HAS_PJSUA2", False):
        SipEndpoint._instance = None
        yield
        SipEndpoint._instance = None


@pytest.fixture
async def endpoint() -> SipEndpoint:
    """mock 模式 endpoint"""
    ep = SipEndpoint(mock_mode=True)
    await ep.start(EndpointConfig())
    yield ep
    await ep.stop()


@pytest.fixture
def account_config() -> AccountConfig:
    """测试用账户配置"""
    return AccountConfig(
        ua_id="test-ua-001",
        registrar="198.51.100.1:5060",
        username="633000",
        password="secret123",
    )


@pytest.fixture
def account(account_config, endpoint) -> SipAccount:
    """测试用 SipAccount"""
    return SipAccount(
        ua_id="test-ua-001",
        config=account_config,
        endpoint=endpoint,
    )


class TestAccountConfig:
    """AccountConfig 测试"""

    def test_valid_config(self):
        cfg = AccountConfig(
            ua_id="1001",
            registrar="host:5060",
            username="1001",
            password="pass",
        )
        assert cfg.ua_id == "1001"
        assert cfg.registrar == "host:5060"
        assert cfg.password == "pass"
        assert cfg.expires_seconds == 60

    def test_missing_password_raises(self):
        """password 为空应抛 ValueError（OCR blocker #2）"""
        with pytest.raises(ValueError, match="password is required"):
            AccountConfig(
                ua_id="1001",
                registrar="host:5060",
                username="1001",
                password="",
            )

    def test_missing_registrar_raises(self):
        """registrar 为空应抛 ValueError"""
        with pytest.raises(ValueError, match="registrar is required"):
            AccountConfig(
                ua_id="1001",
                registrar="",
                username="1001",
                password="pass",
            )

    def test_missing_ua_id_raises(self):
        """ua_id 为空应抛 ValueError"""
        with pytest.raises(ValueError, match="ua_id is required"):
            AccountConfig(
                ua_id="",
                registrar="host:5060",
                username="1001",
                password="pass",
            )

    def test_default_values(self):
        cfg = AccountConfig(
            ua_id="1001",
            registrar="host:5060",
            username="1001",
            password="pass",
        )
        assert cfg.display_name == ""
        assert cfg.local_port == 0
        assert cfg.use_tls is False
        assert cfg.expires_seconds == 60
        assert cfg.refresh_before_seconds == 10


class TestAccountState:
    """AccountState 枚举测试"""

    def test_state_values(self):
        assert AccountState.UNREGISTERED == "unregistered"
        assert AccountState.REGISTERING == "registering"
        assert AccountState.REGISTERED == "registered"
        assert AccountState.FAILED == "failed"
        assert AccountState.EXPIRED == "expired"


class TestSipAccountMockMode:
    """SipAccount mock 模式测试"""

    @pytest.mark.asyncio
    async def test_initial_state(self, account):
        """初始状态应为 UNREGISTERED"""
        assert account.state == AccountState.UNREGISTERED
        assert account.is_registered is False

    @pytest.mark.asyncio
    async def test_register_success(self, account):
        """mock 注册应成功"""
        await account.register()
        assert account.state == AccountState.REGISTERED
        assert account.is_registered is True

    @pytest.mark.asyncio
    async def test_register_triggers_callback(self, account):
        """注册应触发回调"""
        events = []
        account.on_state_change(lambda state, data: events.append((state, data)))

        await account.register()

        assert len(events) == 1
        state, payload = events[0]
        assert state == AccountState.REGISTERED
        assert payload["ua_id"] == "test-ua-001"
        assert payload["code"] == 200

    @pytest.mark.asyncio
    async def test_register_idempotent(self, account):
        """重复 register 应幂等返回"""
        await account.register()
        await account.register()
        assert account.state == AccountState.REGISTERED

    @pytest.mark.asyncio
    async def test_unregister_success(self, account):
        """注销应成功"""
        await account.register()
        await account.unregister()
        assert account.state == AccountState.UNREGISTERED
        assert account.is_registered is False

    @pytest.mark.asyncio
    async def test_unregister_triggers_callback(self, account):
        """注销应触发回调"""
        events = []
        account.on_state_change(lambda state, data: events.append((state, data)))

        await account.register()
        events.clear()
        await account.unregister()

        assert len(events) == 1
        state, payload = events[0]
        assert state == AccountState.UNREGISTERED

    @pytest.mark.asyncio
    async def test_unregister_without_register(self, account):
        """未注册时 unregister 不应报错"""
        await account.unregister()
        assert account.state == AccountState.UNREGISTERED

    @pytest.mark.asyncio
    async def test_multiple_callbacks(self, account):
        """多个回调应全部触发"""
        events1 = []
        events2 = []
        account.on_state_change(lambda state, data: events1.append(state))
        account.on_state_change(lambda state, data: events2.append(state))

        await account.register()

        assert len(events1) == 1
        assert len(events2) == 1
        assert events1[0] == AccountState.REGISTERED
        assert events2[0] == AccountState.REGISTERED

    @pytest.mark.asyncio
    async def test_callback_error_does_not_block(self, account):
        """回调异常不应影响其他回调"""
        events = []
        account.on_state_change(lambda state, data: 1 / 0)  # 会抛 ZeroDivisionError
        account.on_state_change(lambda state, data: events.append(state))

        await account.register()

        assert len(events) == 1
        assert events[0] == AccountState.REGISTERED

    @pytest.mark.asyncio
    async def test_handle_reg_state_success(self, account, endpoint):
        """_handle_reg_state 处理 200 OK"""
        # 模拟 prm 对象
        prm = MagicMock()
        prm.code = 200
        prm.reason = "OK"

        account._handle_reg_state(prm)
        # OCR-SIP-H3 修复：状态修改移入桥接回调，需要让 loop 处理
        await asyncio.sleep(0)

        assert account.state == AccountState.REGISTERED

    @pytest.mark.asyncio
    async def test_handle_reg_state_failure(self, account, endpoint):
        """_handle_reg_state 处理 403 Forbidden"""
        prm = MagicMock()
        prm.code = 403
        prm.reason = "Forbidden"

        account._handle_reg_state(prm)
        await asyncio.sleep(0)

        assert account.state == AccountState.FAILED

    @pytest.mark.asyncio
    async def test_concurrent_register(self, account):
        """并发 register 应串行化"""
        await asyncio.gather(
            account.register(),
            account.register(),
            account.register(),
        )
        assert account.state == AccountState.REGISTERED
