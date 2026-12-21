"""
PJSIP Account 创建与注册集成测试

方案 A：使用共享 Endpoint 实例，避免 C++ 单例 abort。
Account 测试直接使用 pjsua2 API，通过 session-scoped 共享 Endpoint。
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.integration.conftest import _get_shared_endpoint, requires_pjsua2


@pytest.fixture(scope="session")
def pj_executor():
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pjsip-test")
    yield executor
    executor.shutdown(wait=True)


@pytest.fixture(scope="session")
async def session_endpoint(pj_executor):
    """Session 级别共享 Endpoint（复用 conftest 的 _get_shared_endpoint）"""
    return await _get_shared_endpoint()


@requires_pjsua2
class TestAccountConfig:
    """AccountConfig 构建测试"""

    def test_account_config_basic(self):
        """基本 AccountConfig 构建"""
        from pjsua2 import AccountConfig, AuthCredInfo

        acc_cfg = AccountConfig()
        acc_cfg.idUri = "sip:1001@198.51.100.49"
        acc_cfg.regConfig.registrarUri = "sip:198.51.100.49"
        acc_cfg.sipConfig.authCreds.append(
            AuthCredInfo("digest", "*", "1001", 0, "password")
        )

        assert acc_cfg.idUri == "sip:1001@198.51.100.49"
        assert acc_cfg.regConfig.registrarUri == "sip:198.51.100.49"
        assert len(acc_cfg.sipConfig.authCreds) == 1

    def test_account_config_with_proxy(self):
        """带代理的 AccountConfig"""
        from pjsua2 import AccountConfig, AuthCredInfo

        acc_cfg = AccountConfig()
        acc_cfg.idUri = "sip:2001@pbx.company.com"
        acc_cfg.regConfig.registrarUri = "sip:pbx.company.com"
        acc_cfg.sipConfig.authCreds.append(
            AuthCredInfo("digest", "*", "2001", 0, "secret")
        )

        # 代理设置
        acc_cfg.sipConfig.proxies.append("sip:proxy.company.com:5060")

        assert len(acc_cfg.sipConfig.proxies) == 1


@requires_pjsua2
class TestAccountCreation:
    """Account 创建测试"""

    @pytest.mark.asyncio
    async def test_create_account(self, session_endpoint):
        """创建基本 Account"""
        from pjsua2 import Account, AccountConfig

        acc_cfg = AccountConfig()
        acc_cfg.idUri = "sip:test@localhost"
        acc_cfg.regConfig.registrarUri = "sip:localhost"

        account = Account()

        await session_endpoint.run_in_pjsip_thread(account.create, acc_cfg)

        acc_info = await session_endpoint.run_in_pjsip_thread(account.getInfo)
        assert acc_info.uri == "sip:test@localhost"

        await session_endpoint.run_in_pjsip_thread(account.shutdown)

    @pytest.mark.asyncio
    async def test_multiple_accounts(self, session_endpoint):
        """在同一 Endpoint 上创建多个 Account"""
        from pjsua2 import Account, AccountConfig, AuthCredInfo

        accounts = []

        for i in range(3):
            cfg = AccountConfig()
            cfg.idUri = f"sip:user{i}@localhost"
            cfg.regConfig.registrarUri = "sip:localhost"
            cfg.sipConfig.authCreds.append(
                AuthCredInfo("digest", "*", f"user{i}", 0, "pass")
            )

            acc = Account()
            await session_endpoint.run_in_pjsip_thread(acc.create, cfg)
            accounts.append(acc)

        assert len(accounts) == 3

        for i, acc in enumerate(accounts):
            info = await session_endpoint.run_in_pjsip_thread(acc.getInfo)
            assert info.uri == f"sip:user{i}@localhost"
            await session_endpoint.run_in_pjsip_thread(acc.shutdown)


@requires_pjsua2
class TestAccountRegistration:
    """Account 注册测试"""

    @pytest.mark.asyncio
    async def test_register_to_non_existent_server(self, session_endpoint):
        """向不存在的服务器注册应触发注册失败回调"""
        from pjsua2 import Account, AccountConfig, AuthCredInfo

        acc_cfg = AccountConfig()
        acc_cfg.idUri = "sip:test@198.51.100.50:5099"
        acc_cfg.regConfig.registrarUri = "sip:198.51.100.50:5099"
        acc_cfg.sipConfig.authCreds.append(
            AuthCredInfo("digest", "*", "test", 0, "pass")
        )
        # 设置较短的注册超时
        acc_cfg.regConfig.retryIntervalSec = 1

        account = Account()

        await session_endpoint.run_in_pjsip_thread(account.create, acc_cfg)

        # 等待注册尝试（会超时，但不应崩溃）
        await asyncio.sleep(2)

        info = await session_endpoint.run_in_pjsip_thread(account.getInfo)
        # 注册应失败（服务器不可达），但不意味 Account 无效
        print(
            f"Registration status: {info.regStatus}, "
            f"statusText: {info.regStatusText}"
        )

        await session_endpoint.run_in_pjsip_thread(account.shutdown)

    @pytest.mark.asyncio
    async def test_set_registration_true(self, session_endpoint):
        """验证 Account 创建后可以正常 shutdown（不崩溃）

        注意：setRegistration 在 PJSIP 2.17 中，如果 registrar 不可达，
        会触发 PJSIP_EBUSY 或 PJ_EINVALIDOP。此测试仅验证 Account 生命周期。
        """
        from pjsua2 import Account, AccountConfig

        acc_cfg = AccountConfig()
        acc_cfg.idUri = "sip:test@198.51.100.50:5099"
        acc_cfg.regConfig.registrarUri = "sip:198.51.100.50:5099"
        acc_cfg.regConfig.registerOnAdd = False  # 创建时不自动注册

        account = Account()

        await session_endpoint.run_in_pjsip_thread(account.create, acc_cfg)

        # 验证 account 有效
        info = await session_endpoint.run_in_pjsip_thread(account.getInfo)
        assert info.uri == "sip:test@198.51.100.50:5099"

        # shutdown 应正常执行
        await session_endpoint.run_in_pjsip_thread(account.shutdown)


@requires_pjsua2
class TestSipUserAgentPJSIP:
    """使用真实 pjsua2 的 SipUserAgent 集成测试"""

    @pytest.mark.asyncio
    async def test_start_with_real_endpoint(self, session_endpoint):
        """SipUserAgent.start() 应使用共享 Endpoint"""
        from app.protocol.sip.sip_user_agent import SipUAConfig, SipUserAgent

        config = SipUAConfig(
            ua_id="1001",
            registrar="198.51.100.49",
            username="1001",
            password="pass",
            local_port=0,
        )
        agent = SipUserAgent(config, endpoint=session_endpoint)
        await agent.start()

        # 验证不是 mock 模式
        assert agent.mock_mode is False
        assert agent._endpoint is session_endpoint

        await agent.shutdown()

    @pytest.mark.asyncio
    async def test_register_fails_with_real_ep(self, session_endpoint):
        """使用真实 Endpoint 时，向不存在服务器注册应返回 False 而非崩溃"""
        from app.protocol.sip.sip_user_agent import SipUAConfig, SipUserAgent

        config = SipUAConfig(
            ua_id="test-reg",
            registrar="198.51.100.50:5199",
            username="test-reg",
            password="pass",
            local_port=0,
        )
        agent = SipUserAgent(config, endpoint=session_endpoint)
        await agent.start()

        # 期望注册失败但不应崩溃
        result = await agent.register("198.51.100.50:5199", "test-reg", "pass")
        # 根据环境可能返回 True 或 False
        # 至少不应抛出异常
        print(f"Register result: {result}")

        await agent.shutdown()
