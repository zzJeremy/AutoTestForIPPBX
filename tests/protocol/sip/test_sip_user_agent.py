"""
SipUserAgent 单元测试
测试 mock 模式下的所有 SIP UA 行为
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.core.errors import DependencyUnavailableError
from app.protocol.sip.sip_user_agent import SipUAConfig, SipUserAgent

# ---- Fixtures ----


@pytest.fixture(autouse=True)
def force_mock_mode():
    """强制 mock 模式，避免 pjsua2 真实调用（显式允许 mock 插件）"""
    with patch("app.protocol.sip.sip_endpoint._HAS_PJSUA2", False), patch(
        "app.config.get_settings",
        return_value=SimpleNamespace(
            allow_mock_plugins=True, pjsip_thread_pool_size=1
        ),
    ):
        # 清理单例
        from app.protocol.sip.sip_endpoint import SipEndpoint

        SipEndpoint._instance = None
        yield
        SipEndpoint._instance = None


@pytest.fixture
def ua_config() -> SipUAConfig:
    """测试用 UA 配置"""
    return SipUAConfig(
        ua_id="633000",
        registrar="198.51.100.1:5060",
        username="633000",
        password="ExampleSipPass01",
        local_port=0,
    )


@pytest.fixture
def ua2_config() -> SipUAConfig:
    """第二个测试用 UA 配置"""
    return SipUAConfig(
        ua_id="633001",
        registrar="198.51.100.1:5060",
        username="633001",
        password="5678",
    )


@pytest.fixture
async def ua(ua_config: SipUAConfig) -> SipUserAgent:
    """已启动的 SipUserAgent（mock 模式）"""
    agent = SipUserAgent(ua_config)
    await agent.start()
    yield agent
    await agent.shutdown()


@pytest.fixture
async def registered_ua(ua_config: SipUAConfig) -> SipUserAgent:
    """已注册的 SipUserAgent（mock 模式）"""
    agent = SipUserAgent(ua_config)
    await agent.start()
    await agent.register(ua_config.registrar, ua_config.username, ua_config.password)
    yield agent
    await agent.shutdown()


# ---- SipUAConfig Tests ----


class TestSipUAConfig:
    """SipUAConfig 数据类测试"""

    def test_default_values(self):
        """测试默认值"""
        config = SipUAConfig(
            ua_id="1001",
            registrar="198.51.100.49:5060",
            username="1001",
            password="pass",
        )
        assert config.local_port == 0
        assert config.use_tls is False
        assert config.tls_port == 5061
        assert config.display_name == ""
        assert config.has_video is False

    def test_custom_values(self):
        """测试自定义值"""
        config = SipUAConfig(
            ua_id="1001",
            registrar="198.51.100.49:5061",
            username="1001",
            password="pass",
            local_port=5060,
            use_tls=True,
            tls_port=5062,
            display_name="Test Phone",
            has_video=True,
        )
        assert config.local_port == 5060
        assert config.use_tls is True
        assert config.tls_port == 5062
        assert config.display_name == "Test Phone"
        assert config.has_video is True


# ---- Media Configuration / Mock Gating Tests ----


class TestMediaConfigurationAndMockGating:
    """视频能力与 mock 成功路径必须在生产失败关闭"""

    def test_uninitialized_ua_is_not_implicitly_mock(self, ua_config: SipUAConfig):
        agent = SipUserAgent(ua_config)

        assert agent.mock_mode is False

    @pytest.mark.asyncio
    async def test_call_creation_without_endpoint_fails_closed(self, ua_config: SipUAConfig):
        agent = SipUserAgent(ua_config)

        with pytest.raises(DependencyUnavailableError, match="not initialized"):
            agent._get_or_create_sip_call()

    @pytest.mark.asyncio
    async def test_injected_mock_endpoint_requires_explicit_permission(
        self, ua_config: SipUAConfig
    ):
        agent = SipUserAgent(ua_config, endpoint=SimpleNamespace(mock_mode=True))

        with patch(
            "app.config.get_settings",
            return_value=SimpleNamespace(
                allow_mock_plugins=False,
                pjsip_thread_pool_size=1,
            ),
        ):
            with pytest.raises(RuntimeError, match="mock plugins are disabled"):
                await agent.start()

    @pytest.mark.asyncio
    async def test_start_without_pjsua2_fails_when_mock_is_disabled(
        self, ua_config: SipUAConfig
    ):
        agent = SipUserAgent(ua_config)

        with patch("app.protocol.sip.sip_endpoint._HAS_PJSUA2", False), patch(
            "app.config.get_settings",
            return_value=SimpleNamespace(
                allow_mock_plugins=False,
                pjsip_thread_pool_size=1,
            ),
        ):
            with pytest.raises(RuntimeError, match="mock plugins are disabled"):
                await agent.start()

    @pytest.mark.asyncio
    async def test_start_passes_video_capability_to_endpoint(self):
        config = SipUAConfig(
            ua_id="video-ua",
            registrar="198.51.100.49:5060",
            username="1001",
            password="pass",
            has_video=True,
        )
        agent = SipUserAgent(config)
        endpoint = SimpleNamespace(mock_mode=False)

        with patch(
            "app.protocol.sip.sip_user_agent.SipEndpoint.get_instance",
            new=AsyncMock(return_value=endpoint),
        ) as get_instance:
            await agent.start()

        endpoint_config = get_instance.await_args.args[0]
        assert endpoint_config.has_video is True
        assert agent._endpoint is endpoint


# ---- SipUserAgent Mock Mode Tests ----


class TestSipUserAgentMockMode:
    """SipUserAgent mock 模式测试"""

    @pytest.mark.asyncio
    @pytest.mark.asyncio
    async def test_start_sets_mock_mode(self, ua: SipUserAgent):
        """start() 应设置 mock 模式"""
        assert ua.mock_mode is True
        assert ua.ua_id == "633000"

    @pytest.mark.asyncio
    async def test_uri_property(self, ua_config: SipUAConfig, ua: SipUserAgent):
        """uri 属性应返回正确格式"""
        expected = f"sip:{ua_config.username}@{ua_config.registrar}"
        assert ua.uri == expected

    @pytest.mark.asyncio
    async def test_is_registered_initially_false(self, ua: SipUserAgent):
        """初始注册状态应为 False"""
        assert ua.is_registered is False

    @pytest.mark.asyncio
    async def test_call_id_initially_none(self, ua: SipUserAgent):
        """初始 call_id 应为 None"""
        assert ua.call_id is None

    @pytest.mark.asyncio
    async def test_start_only_once(self, ua_config: SipUAConfig):
        """多次 start() 应只初始化一次"""
        agent1 = SipUserAgent(ua_config)
        agent2 = SipUserAgent(ua_config)

        await agent1.start()
        ep_before = agent1._endpoint
        await agent2.start()
        ep_after = agent2._endpoint

        assert ep_before is ep_after  # 应复用同一个 Endpoint 单例
        await agent1.shutdown()
        await agent2.shutdown()

    @pytest.mark.asyncio
    async def test_parallel_start_with_lock(
        self, ua_config: SipUAConfig, ua2_config: SipUAConfig
    ):
        """并发 start() 应由 SipEndpoint 单例锁保护"""

        async def create_and_start(cfg):
            agent = SipUserAgent(cfg)
            await agent.start()
            return agent

        a1, a2 = await asyncio.gather(
            create_and_start(ua_config),
            create_and_start(ua2_config),
        )
        # 两个 agent 应共享同一个 endpoint
        assert a1._endpoint is a2._endpoint
        await a1.shutdown()
        await a2.shutdown()

    @pytest.mark.asyncio
    async def test_destroy_endpoint_clears_state(self):
        """destroy_endpoint() 应清空 endpoint 状态"""
        agent = SipUserAgent(SipUAConfig("1001", "host", "u", "p"))
        await agent.start()
        assert agent._endpoint is not None

        await SipUserAgent.destroy_endpoint()
        from app.protocol.sip.sip_endpoint import SipEndpoint

        assert SipEndpoint._instance is None


# ---- Registration Tests ----


class TestRegistration:
    """SIP 注册测试"""

    @pytest.mark.asyncio
    async def test_register_success(self, registered_ua: SipUserAgent):
        """mock 注册应成功"""
        assert registered_ua.is_registered is True

    @pytest.mark.asyncio
    async def test_register_emits_event(self, ua_config: SipUAConfig):
        """注册应触发 registered 事件"""
        agent = SipUserAgent(ua_config)
        await agent.start()

        events = []

        def on_registered(data):
            events.append(data)

        agent.on("registered", on_registered)
        await agent.register(
            ua_config.registrar, ua_config.username, ua_config.password
        )

        assert len(events) == 1
        assert events[0]["ua_id"] == "633000"
        assert "uri" in events[0]
        await agent.shutdown()

    @pytest.mark.asyncio
    async def test_unregister_clears_state(self, registered_ua: SipUserAgent):
        """注销应清空注册状态"""
        assert registered_ua.is_registered is True
        await registered_ua.unregister()
        assert registered_ua.is_registered is False

    @pytest.mark.asyncio
    async def test_unregister_emits_event(self, registered_ua: SipUserAgent):
        """注销应触发 unregistered 事件"""
        events = []
        registered_ua.on("unregistered", lambda d: events.append(d))
        await registered_ua.unregister()
        assert len(events) == 1
        assert events[0]["ua_id"] == "633000"

    @pytest.mark.asyncio
    async def test_register_failure_emits_event(self, ua_config: SipUAConfig):
        """注册失败应触发 registration_failed 事件"""
        from unittest.mock import AsyncMock

        agent = SipUserAgent(ua_config)
        await agent.start()

        events = []
        agent.on("registration_failed", lambda d: events.append(d))

        # 模拟注册失败：mock endpoint 的 run_in_pjsip_thread 抛异常
        original_run = agent._endpoint.run_in_pjsip_thread
        agent._endpoint.run_in_pjsip_thread = AsyncMock(
            side_effect=RuntimeError("mock auth failed")
        )

        # 强制非 mock 模式以走真实路径
        agent._endpoint._mock_mode = False

        result = await agent.register("host", "user", "pass")

        # 恢复
        agent._endpoint._mock_mode = True
        agent._endpoint.run_in_pjsip_thread = original_run

        assert result is False
        assert len(events) == 1
        assert "error" in events[0]
        await agent.shutdown()


# ---- Call Control Tests ----


class TestCallControl:
    """呼叫控制测试（mock 模式）"""

    @pytest.mark.asyncio
    async def test_make_call_without_registration_raises(self, ua: SipUserAgent):
        """未注册时发起呼叫应抛出异常"""
        with pytest.raises(RuntimeError, match="not registered"):
            await ua.make_call("sip:1001@198.51.100.1")

    @pytest.mark.asyncio
    async def test_make_call_success(self, registered_ua: SipUserAgent):
        """发起呼叫应返回 call_id"""
        call_id = await registered_ua.make_call("sip:1001@198.51.100.1")
        assert call_id is not None
        assert isinstance(call_id, str)
        assert len(call_id) == 8  # uuid4()[:8]

    @pytest.mark.asyncio
    async def test_make_call_updates_call_id(self, registered_ua: SipUserAgent):
        """发起呼叫后 call_id 属性应更新"""
        assert registered_ua.call_id is None
        call_id = await registered_ua.make_call("sip:1001@198.51.100.1")
        assert registered_ua.call_id == call_id

    @pytest.mark.asyncio
    async def test_make_call_emits_call_state(self, registered_ua: SipUserAgent):
        """发起呼叫应触发 call_state 事件"""
        events = []
        registered_ua.on("call_state", lambda d: events.append(d))

        call_id = await registered_ua.make_call("sip:1001@198.51.100.1")

        assert len(events) >= 1
        assert events[0]["state"] == "CALLING"
        assert events[0]["call_id"] == call_id
        assert events[0]["to_uri"] == "sip:1001@198.51.100.1"

    @pytest.mark.asyncio
    async def test_make_call_then_hangup(self, registered_ua: SipUserAgent):
        """呼叫后挂断应清理状态"""
        call_id = await registered_ua.make_call("sip:1001@198.51.100.1")
        assert registered_ua.call_id == call_id

        await registered_ua.hangup()
        assert registered_ua.call_id is None

    @pytest.mark.asyncio
    async def test_hangup_emits_disconnected(self, registered_ua: SipUserAgent):
        """挂断应触发 DISCONNECTED 事件"""
        events = []
        registered_ua.on("call_state", lambda d: events.append(d))

        await registered_ua.make_call("sip:1001@198.51.100.1")
        events.clear()
        await registered_ua.hangup()

        assert len(events) >= 1
        assert events[-1]["state"] == "DISCONNECTED"

    @pytest.mark.asyncio
    async def test_answer_success(self, registered_ua: SipUserAgent):
        """接听呼叫应触发 CONNECTED 事件"""
        events = []
        registered_ua.on("call_state", lambda d: events.append(d))

        await registered_ua.make_call("sip:1001@198.51.100.1")
        events.clear()
        await registered_ua.answer()

        assert len(events) >= 1
        assert events[-1]["state"] == "CONNECTED"

    @pytest.mark.asyncio
    async def test_hangup_without_call_no_error(self, registered_ua: SipUserAgent):
        """无呼叫时挂断不应报错"""
        await registered_ua.hangup()  # 不应抛出异常

    @pytest.mark.asyncio
    async def test_answer_without_call_no_error(self, registered_ua: SipUserAgent):
        """无呼叫时接听不应报错"""
        await registered_ua.answer()  # 不应抛出异常


# ---- Supplementary Services Tests ----


class TestSupplementaryServices:
    """补充服务测试（mock 模式）"""

    @pytest.mark.asyncio
    async def test_send_dtmf(self, registered_ua: SipUserAgent):
        """DTMF 应触发 dtmf_sent 事件"""
        events = []
        registered_ua.on("dtmf_sent", lambda d: events.append(d))

        await registered_ua.make_call("sip:1001@198.51.100.1")
        await registered_ua.send_dtmf("1234")

        assert len(events) == 1
        assert events[0]["digits"] == "1234"
        assert events[0]["ua_id"] == "633000"

    @pytest.mark.asyncio
    async def test_hold(self, registered_ua: SipUserAgent):
        """保持应触发 HOLD 事件"""
        events = []
        registered_ua.on("call_state", lambda d: events.append(d))

        call_id = await registered_ua.make_call("sip:1001@198.51.100.1")
        # OCR-SIP-M3 修复：hold 需要 CONFIRMED 状态，先手动确认呼叫
        sip_call = registered_ua._calls.get(call_id)
        if sip_call:
            sip_call._set_state(sip_call.state.CONFIRMED)
        events.clear()
        await registered_ua.hold()

        assert len(events) >= 1
        assert events[-1]["state"] == "HOLD"

    @pytest.mark.asyncio
    async def test_unhold(self, registered_ua: SipUserAgent):
        """取消保持应触发 CONNECTED 事件"""
        events = []
        registered_ua.on("call_state", lambda d: events.append(d))

        call_id = await registered_ua.make_call("sip:1001@198.51.100.1")
        sip_call = registered_ua._calls.get(call_id)
        if sip_call:
            sip_call._set_state(sip_call.state.CONFIRMED)
        await registered_ua.hold()
        events.clear()
        await registered_ua.unhold()

        assert len(events) >= 1
        assert events[-1]["state"] == "CONNECTED"

    @pytest.mark.asyncio
    async def test_transfer(self, registered_ua: SipUserAgent):
        """盲转应触发 TRANSFER 事件"""
        events = []
        registered_ua.on("call_state", lambda d: events.append(d))

        await registered_ua.make_call("sip:1001@198.51.100.1")
        events.clear()
        await registered_ua.transfer("sip:1002@198.51.100.1")

        assert len(events) >= 1
        assert events[-1]["state"] == "TRANSFER"
        assert events[-1]["target"] == "sip:1002@198.51.100.1"

    @pytest.mark.asyncio
    async def test_call_lifecycle_full(self, registered_ua: SipUserAgent):
        """完整呼叫生命周期：呼叫→接听→DTMF→保持→取消保持→挂断"""
        events = []
        registered_ua.on("call_state", lambda d: events.append(d))
        dtmf_events = []
        registered_ua.on("dtmf_sent", lambda d: dtmf_events.append(d))

        # 呼叫
        call_id = await registered_ua.make_call("sip:1002@198.51.100.1")
        assert call_id is not None

        # 接听
        await registered_ua.answer()
        assert events[-1]["state"] == "CONNECTED"

        # DTMF
        await registered_ua.send_dtmf("123")
        assert len(dtmf_events) == 1
        assert dtmf_events[0]["digits"] == "123"

        # 保持
        await registered_ua.hold()
        assert events[-1]["state"] == "HOLD"

        # 取消保持
        await registered_ua.unhold()
        assert events[-1]["state"] == "CONNECTED"

        # 挂断
        await registered_ua.hangup()
        assert events[-1]["state"] == "DISCONNECTED"
        assert registered_ua.call_id is None


# ---- Event System Tests ----


class TestEventSystem:
    """事件系统测试"""

    @pytest.mark.asyncio
    async def test_multiple_callbacks(self, ua_config: SipUAConfig):
        """多个回调应全部触发"""
        agent = SipUserAgent(ua_config)
        await agent.start()

        calls = []

        def cb1(d):
            calls.append("cb1")

        def cb2(d):
            calls.append("cb2")

        agent.on("registered", cb1)
        agent.on("registered", cb2)
        await agent.register("host", "user", "pass")

        assert calls == ["cb1", "cb2"]
        await agent.shutdown()

    @pytest.mark.asyncio
    async def test_callback_error_does_not_block(self, ua_config: SipUAConfig):
        """回调中抛出异常不应影响其他回调"""
        agent = SipUserAgent(ua_config)
        await agent.start()

        calls = []

        def bad_cb(d):
            raise ValueError("oops")

        def good_cb(d):
            calls.append("ok")

        agent.on("registered", bad_cb)
        agent.on("registered", good_cb)
        await agent.register("host", "user", "pass")

        assert calls == ["ok"]
        await agent.shutdown()

    @pytest.mark.asyncio
    async def test_event_callbacks_cleared_on_shutdown(
        self, registered_ua: SipUserAgent
    ):
        """shutdown 应清空回调"""
        calls = []

        def cb(d):
            calls.append(True)

        registered_ua.on("unregistered", cb)
        await registered_ua.shutdown()
        assert len(calls) == 1  # shutdown 会触发 unregistered


# ---- Concurrent Access Tests ----


class TestConcurrentAccess:
    """并发访问测试"""

    @pytest.mark.asyncio
    async def test_two_uas_independent(
        self, ua_config: SipUAConfig, ua2_config: SipUAConfig
    ):
        """两个 UA 实例应独立工作"""
        agent1 = SipUserAgent(ua_config)
        agent2 = SipUserAgent(ua2_config)
        await agent1.start()
        await agent2.start()

        # 注册
        await agent1.register(
            ua_config.registrar, ua_config.username, ua_config.password
        )
        await agent2.register(
            ua2_config.registrar, ua2_config.username, ua2_config.password
        )
        assert agent1.is_registered and agent2.is_registered
        assert agent1.ua_id == "633000"
        assert agent2.ua_id == "633001"

        # 并发呼叫
        c1, c2 = await asyncio.gather(
            agent1.make_call("sip:1001@host"),
            agent2.make_call("sip:1002@host"),
        )
        assert c1 != c2

        # 独立挂断
        await agent1.hangup()
        assert agent1.call_id is None
        assert agent2.call_id is not None
        await agent2.hangup()

        await agent1.shutdown()
        await agent2.shutdown()

    @pytest.mark.asyncio
    async def test_concurrent_register_and_call(self, ua_config: SipUAConfig):
        """快速连续注册和呼叫"""
        agent = SipUserAgent(ua_config)
        await agent.start()

        # 快速连续操作
        await agent.register(
            ua_config.registrar, ua_config.username, ua_config.password
        )
        tasks = []
        for i in range(10):
            tasks.append(agent.make_call(f"sip:{i}@host"))
        call_ids = await asyncio.gather(*tasks)

        assert len(call_ids) == 10
        assert all(cid is not None for cid in call_ids)
        await agent.shutdown()


# ---- Shutdown Tests ----


class TestShutdown:
    """关闭清理测试"""

    @pytest.mark.asyncio
    async def test_shutdown_active_call(self, registered_ua: SipUserAgent):
        """有活动呼叫时 shutdown 应能正常清理"""
        await registered_ua.make_call("sip:1001@host")
        assert registered_ua.call_id is not None
        await registered_ua.shutdown()
        assert registered_ua.call_id is None
        assert registered_ua.is_registered is False

    @pytest.mark.asyncio
    async def test_double_shutdown_no_error(self, registered_ua: SipUserAgent):
        """重复 shutdown 不应报错"""
        await registered_ua.shutdown()
        # 第二次不应报错
        await registered_ua.shutdown()

    @pytest.mark.asyncio
    async def test_shutdown_unregistered_ua(self, ua: SipUserAgent):
        """未注册的 UA shutdown 不应报错"""
        await ua.shutdown()
        assert ua.is_registered is False


# ---- Edge Cases ----


class TestEdgeCases:
    """边界情况测试"""

    @pytest.mark.asyncio
    async def test_empty_to_uri(self, registered_ua: SipUserAgent):
        """空的 to_uri 应抛出 ValueError（Sprint B SipCall 校验）"""
        with pytest.raises(ValueError, match="to_uri cannot be empty"):
            await registered_ua.make_call("")

    @pytest.mark.asyncio
    async def test_long_digits_dtmf(self, registered_ua: SipUserAgent):
        """长 DTMF 序列应正常"""
        events = []
        registered_ua.on("dtmf_sent", lambda d: events.append(d))
        await registered_ua.make_call("sip:1001@host")
        await registered_ua.send_dtmf("1234567890*#ABCD")
        assert events[0]["digits"] == "1234567890*#ABCD"

    @pytest.mark.asyncio
    async def test_call_then_dtmf_without_call_no_error(self, ua: SipUserAgent):
        """无呼叫时 DTMF/hold/unhold/transfer 不应报错"""
        await ua.send_dtmf("123")  # 不应报错
        await ua.hold()  # 不应报错
        await ua.unhold()  # 不应报错
        await ua.transfer("sip:x")  # 不应报错
