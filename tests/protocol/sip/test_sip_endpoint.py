"""
SipEndpoint 单元测试

覆盖:
- EndpointConfig 默认值与自定义值
- mock 模式 start/stop/run_in_pjsip_thread
- get_instance 单例 + 并发安全
- 双 start 幂等
- 未 start 直接 stop 不报错
- stop 后再次 get_instance 能重新创建
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.protocol.sip.sip_endpoint import (
    EndpointConfig,
    EndpointState,
    SipEndpoint,
)


@pytest.fixture(autouse=True)
def reset_singleton():
    """每个测试前重置单例状态，并显式允许单元测试使用 mock。"""
    SipEndpoint._instance = None
    with patch(
        "app.config.get_settings",
        return_value=SimpleNamespace(allow_mock_plugins=True),
    ):
        yield
    SipEndpoint._instance = None


class TestEndpointConfig:
    """EndpointConfig 测试"""

    def test_default_values(self):
        cfg = EndpointConfig()
        assert cfg.log_level == 4
        assert cfg.log_console_level == 3
        assert cfg.clock_rate == 16000
        assert cfg.snd_clock_rate == 16000
        assert cfg.has_video is False
        assert cfg.null_audio_device is True
        assert cfg.udp_port == 0
        assert cfg.tls_port is None

    def test_custom_values(self):
        cfg = EndpointConfig(
            log_level=5,
            clock_rate=8000,
            has_video=True,
            udp_port=5060,
            tls_port=5061,
        )
        assert cfg.log_level == 5
        assert cfg.clock_rate == 8000
        assert cfg.has_video is True
        assert cfg.udp_port == 5060
        assert cfg.tls_port == 5061


class TestSipEndpointMockMode:
    """mock 模式测试（不依赖 pjsua2）"""

    @pytest.mark.asyncio
    async def test_mock_mode_start(self):
        ep = SipEndpoint(mock_mode=True)
        assert ep.state == EndpointState.UNINITIALIZED
        assert ep.has_video is False

        cfg = EndpointConfig()
        await ep.start(cfg)

        assert ep.state == EndpointState.RUNNING
        assert ep.mock_mode is True
        assert ep.has_video is False

    @pytest.mark.asyncio
    async def test_mock_mode_start_persists_video_configuration(self):
        ep = SipEndpoint(mock_mode=True)

        await ep.start(EndpointConfig(has_video=True))

        assert ep.has_video is True

    @pytest.mark.asyncio
    async def test_mock_mode_start_fails_when_mock_is_disabled(self):
        ep = SipEndpoint(mock_mode=True)

        with patch(
            "app.config.get_settings",
            return_value=SimpleNamespace(allow_mock_plugins=False),
        ):
            with pytest.raises(RuntimeError, match="mock plugins are disabled"):
                await ep.start(EndpointConfig())

        assert ep.state == EndpointState.ERROR

    @pytest.mark.asyncio
    async def test_mock_mode_thread_execution_fails_when_mock_is_disabled(self):
        ep = SipEndpoint(mock_mode=True)

        with patch(
            "app.config.get_settings",
            return_value=SimpleNamespace(allow_mock_plugins=False),
        ):
            with pytest.raises(RuntimeError, match="mock plugins are disabled"):
                await ep.run_in_pjsip_thread(lambda: True)

    @pytest.mark.asyncio
    async def test_mock_mode_stop(self):
        ep = SipEndpoint(mock_mode=True)
        await ep.start(EndpointConfig())
        assert ep.state == EndpointState.RUNNING

        await ep.stop()
        assert ep.state == EndpointState.STOPPED

    @pytest.mark.asyncio
    async def test_mock_mode_run_in_pjsip_thread(self):
        ep = SipEndpoint(mock_mode=True)
        await ep.start(EndpointConfig())

        result = await ep.run_in_pjsip_thread(lambda: 42)
        assert result == 42

    @pytest.mark.asyncio
    async def test_mock_mode_run_in_pjsip_thread_with_args(self):
        ep = SipEndpoint(mock_mode=True)
        await ep.start(EndpointConfig())

        def add(a, b):
            return a + b

        result = await ep.run_in_pjsip_thread(add, 3, 4)
        assert result == 7

    @pytest.mark.asyncio
    async def test_mock_mode_run_in_pjsip_thread_exception(self):
        ep = SipEndpoint(mock_mode=True)
        await ep.start(EndpointConfig())

        with pytest.raises(ZeroDivisionError):
            await ep.run_in_pjsip_thread(lambda: 1 / 0)

    @pytest.mark.asyncio
    async def test_mock_mode_start_idempotent(self):
        """双 start 幂等"""
        ep = SipEndpoint(mock_mode=True)
        await ep.start(EndpointConfig())
        assert ep.state == EndpointState.RUNNING

        # 第二次 start 应直接返回
        await ep.start(EndpointConfig())
        assert ep.state == EndpointState.RUNNING

    @pytest.mark.asyncio
    async def test_stop_without_start(self):
        """未 start 直接 stop 不报错"""
        ep = SipEndpoint(mock_mode=True)
        await ep.stop()
        assert ep.state == EndpointState.UNINITIALIZED

    @pytest.mark.asyncio
    async def test_double_stop(self):
        """重复 stop 不报错"""
        ep = SipEndpoint(mock_mode=True)
        await ep.start(EndpointConfig())
        await ep.stop()
        assert ep.state == EndpointState.STOPPED

        # 第二次 stop 直接返回
        await ep.stop()
        assert ep.state == EndpointState.STOPPED


class TestSipEndpointGetInstance:
    """get_instance 单例测试（mock 模式）"""

    @pytest.fixture(autouse=True)
    def force_mock_mode(self):
        """强制 mock 模式，避免 pjsua2 线程问题（显式允许 mock 插件）"""
        with patch("app.protocol.sip.sip_endpoint._HAS_PJSUA2", False), patch(
            "app.config.get_settings",
            return_value=SimpleNamespace(allow_mock_plugins=True),
        ):
            yield

    @pytest.mark.asyncio
    async def test_get_instance_creates_singleton(self):
        cfg = EndpointConfig()
        ep1 = await SipEndpoint.get_instance(cfg)
        ep2 = await SipEndpoint.get_instance()

        assert ep1 is ep2
        assert ep1.state == EndpointState.RUNNING
        assert ep1.mock_mode is True

    @pytest.mark.asyncio
    async def test_get_instance_requires_config_first(self):
        """首次调用未提供 config 抛 ValueError"""
        with pytest.raises(ValueError, match="EndpointConfig required"):
            await SipEndpoint.get_instance()

    @pytest.mark.asyncio
    async def test_get_instance_concurrent(self):
        """并发调用 get_instance 只创建 1 个实例"""
        cfg = EndpointConfig()

        results = await asyncio.gather(
            *[SipEndpoint.get_instance(cfg) for _ in range(10)]
        )

        # 所有结果都指向同一实例
        assert all(r is results[0] for r in results)

    @pytest.mark.asyncio
    async def test_get_instance_recreate_after_stop(self):
        """stop 后再次 get_instance 能重新创建"""
        cfg = EndpointConfig()
        ep1 = await SipEndpoint.get_instance(cfg)
        await ep1.stop()

        ep2 = await SipEndpoint.get_instance(cfg)
        assert ep2 is not ep1
        assert ep2.state == EndpointState.RUNNING

    @pytest.mark.asyncio
    async def test_get_instance_recreate_after_error(self):
        """ERROR 状态后再次 get_instance 能重新创建"""
        cfg = EndpointConfig()
        ep1 = await SipEndpoint.get_instance(cfg)
        ep1._state = EndpointState.ERROR

        ep2 = await SipEndpoint.get_instance(cfg)
        assert ep2 is not ep1
        assert ep2.state == EndpointState.RUNNING


class TestGetInstanceMockGating:
    """0A.6：pjsua2 不可用时的 mock 开关（fail-closed）"""

    @pytest.mark.asyncio
    async def test_pjsua2_unavailable_fails_closed_by_default(self):
        with patch("app.protocol.sip.sip_endpoint._HAS_PJSUA2", False), patch(
            "app.config.get_settings",
            return_value=SimpleNamespace(allow_mock_plugins=False),
        ):
            with pytest.raises(RuntimeError, match="mock plugins are disabled"):
                await SipEndpoint.get_instance(EndpointConfig())

    @pytest.mark.asyncio
    async def test_pjsua2_unavailable_allows_explicit_mock(self):
        with patch("app.protocol.sip.sip_endpoint._HAS_PJSUA2", False), patch(
            "app.config.get_settings",
            return_value=SimpleNamespace(allow_mock_plugins=True),
        ):
            ep = await SipEndpoint.get_instance(EndpointConfig())

        assert ep.mock_mode is True
        assert ep.state == EndpointState.RUNNING


class TestEndpointState:
    """EndpointState 枚举测试"""

    def test_state_values(self):
        assert EndpointState.UNINITIALIZED == "uninitialized"
        assert EndpointState.STARTING == "starting"
        assert EndpointState.RUNNING == "running"
        assert EndpointState.STOPPING == "stopping"
        assert EndpointState.STOPPED == "stopped"
        assert EndpointState.ERROR == "error"
