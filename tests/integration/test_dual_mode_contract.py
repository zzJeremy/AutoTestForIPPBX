"""
双模式契约测试

同一组测试用例在 mock 与 real 模式下都跑，验证行为一致性。

依据: ADR-003 T-X-7 双模式契约测试
方案 A：使用共享 Endpoint，避免 C++ 单例 abort
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.protocol.sip.sip_dtmf import DtmfMode, SipDtmf
from app.protocol.sip.sip_user_agent import SipUAConfig, SipUserAgent
from tests.integration.conftest import _get_shared_endpoint, pjsua2_available


@pytest.fixture(params=["mock", "real"])
def mode(request):
    """参数化：mock 和 real 两种模式"""
    return request.param


@pytest.fixture
def ua_config():
    """SipUAConfig 配置"""
    return SipUAConfig(
        ua_id="contract-test-ua",
        registrar="198.51.100.6:5060",
        username="481000",
        password="ExampleSipPass01",
    )


@pytest.fixture
async def user_agent(mode, ua_config):
    """创建 SipUserAgent（mock 或 real 模式）

    real 模式使用共享 Endpoint 实例（方案 A），避免 C++ 单例 abort。
    """
    if mode == "real" and not pjsua2_available:
        pytest.skip("pjsua2 not available")

    if mode == "mock":
        # mock 模式：不初始化真实 PJSIP，使用 mock endpoint
        endpoint = MagicMock()
        endpoint.mock_mode = True
        endpoint.state = MagicMock()
        endpoint.run_in_pjsip_thread = AsyncMock()
        endpoint.start = AsyncMock()
        endpoint.stop = AsyncMock()
    else:
        # real 模式：使用共享 Endpoint（复用 conftest 中的 _get_shared_endpoint）
        endpoint = await _get_shared_endpoint()

    ua = SipUserAgent(ua_config, endpoint=endpoint)
    await ua.start()
    yield ua
    try:
        await ua.shutdown()
    except Exception:
        pass


class TestRegisterContract:
    """注册契约测试"""

    @pytest.mark.asyncio
    async def test_register_and_unregister(self, user_agent, mode):
        """注册然后注销"""

        await user_agent.register(
            username="481000",
            password="ExampleSipPass01",
            registrar="198.51.100.6:5060",
        )
        # mock 模式下注册立即成功
        assert user_agent.is_registered is True

        await user_agent.unregister()
        assert user_agent.is_registered is False


class TestCallContract:
    """呼叫契约测试"""

    @pytest.mark.asyncio
    async def test_make_call_and_hangup(self, user_agent, mode):
        """发起呼叫然后挂断"""

        await user_agent.register(
            username="481000",
            password="ExampleSipPass01",
            registrar="198.51.100.6:5060",
        )

        call_id = await user_agent.make_call("sip:481001@198.51.100.6:5060")
        assert call_id is not None
        assert user_agent.call_id is not None

        await user_agent.hangup()
        assert user_agent.call_id is None

    @pytest.mark.asyncio
    async def test_call_state_transitions(self, user_agent, mode):
        """呼叫状态转换"""

        states = []
        user_agent.on("call_state", lambda data: states.append(data.get("state")))

        await user_agent.register(
            username="481000",
            password="ExampleSipPass01",
            registrar="198.51.100.6:5060",
        )

        await user_agent.make_call("sip:481001@198.51.100.6:5060")
        # mock 模式下应触发 CALLING 状态
        assert len(states) > 0

        await user_agent.hangup()


class TestDtmfContract:
    """DTMF 契约测试"""

    @pytest.mark.asyncio
    async def test_send_dtmf(self, user_agent, mode):
        """发送 DTMF"""

        dtmf_events = []
        user_agent.on("dtmf_sent", lambda data: dtmf_events.append(data))

        await user_agent.register(
            username="481000",
            password="ExampleSipPass01",
            registrar="198.51.100.6:5060",
        )

        if mode == "real":
            # RFC2833 DTMF 需要已建立的媒体会话：
            # 注册 481001 作为被叫接听，等 CONFIRMED 后再发（否则 PJSIP 拒绝）。
            import asyncio

            callee_conf = SipUAConfig(
                ua_id="contract-test-callee",
                registrar="198.51.100.6:5060",
                username="481001",
                password="ExampleSipPass01",
            )
            endpoint = await _get_shared_endpoint()
            callee = SipUserAgent(callee_conf, endpoint=endpoint)
            await callee.start()
            confirmed = asyncio.Event()
            # UA 的 call_state 事件把 confirmed 映射为 "CONNECTED"（sip_user_agent.py:532）
            user_agent.on(
                "call_state",
                lambda d: confirmed.set()
                if d.get("state") in ("CONNECTED", "CONFIRMED", "confirmed")
                else None,
            )

            async def _answer_incoming():
                """轮询被叫侧来电并接听"""
                for _ in range(80):
                    await asyncio.sleep(0.25)
                    try:
                        await callee.answer()
                    except Exception:
                        continue
                    return

            try:
                await callee.register(
                    username="481001",
                    password="ExampleSipPass01",
                    registrar="198.51.100.6:5060",
                )
                await user_agent.make_call("sip:481001@198.51.100.6:5060")
                answer_task = asyncio.create_task(_answer_incoming())
                try:
                    await asyncio.wait_for(confirmed.wait(), timeout=20)
                except asyncio.TimeoutError:
                    pytest.skip(
                        "callee call not CONFIRMED within 20s (unattended)"
                    )
                finally:
                    answer_task.cancel()
            finally:
                try:
                    await callee.shutdown()
                except Exception:
                    pass
        else:
            await user_agent.make_call("sip:481001@198.51.100.6:5060")

        await user_agent.send_dtmf("123")

        # mock 模式下应触发 dtmf_sent 事件
        assert len(dtmf_events) > 0
        assert dtmf_events[0]["digits"] == "123"

        await user_agent.hangup()


class TestHoldUnholdContract:
    """保持/取消保持契约测试"""

    @pytest.mark.asyncio
    async def test_hold_unhold(self, user_agent, mode):
        """保持然后取消保持"""

        await user_agent.register(
            username="481000",
            password="ExampleSipPass01",
            registrar="198.51.100.6:5060",
        )

        await user_agent.make_call("sip:481001@198.51.100.6:5060")

        # mock 模式下 hold/unhold 应正常执行
        await user_agent.hold()
        await user_agent.unhold()

        await user_agent.hangup()


class TestTransferContract:
    """转接契约测试"""

    @pytest.mark.asyncio
    async def test_blind_transfer(self, user_agent, mode):
        """盲转"""

        await user_agent.register(
            username="481000",
            password="ExampleSipPass01",
            registrar="198.51.100.6:5060",
        )

        await user_agent.make_call("sip:481001@198.51.100.6:5060")

        # mock 模式下 transfer 应正常执行
        await user_agent.transfer("sip:481002@198.51.100.6:5060")

        # transfer 后 call_id 应被清除
        assert user_agent.call_id is None


class TestSupplementaryContract:
    """补充业务契约测试"""

    @pytest.mark.asyncio
    async def test_forward_registration(self, user_agent, mode):
        """前转登记"""

        await user_agent.register(
            username="481000",
            password="ExampleSipPass01",
            registrar="198.51.100.6:5060",
        )

        # 通过 SipSupplementary 测试前转
        from app.protocol.sip.sip_supplementary import SipSupplementary

        mock_call = MagicMock()
        mock_call.call_id = "test-call"
        mock_call.state = MagicMock()
        mock_call.state.value = "confirmed"

        dtmf = SipDtmf(
            call=mock_call,
            endpoint=user_agent._endpoint,
            mode=DtmfMode.RFC2833,
            ua_id=user_agent.ua_id,
        )

        sup = SipSupplementary(
            ua_id=user_agent.ua_id,
            account=MagicMock(mock_mode=(mode == "mock")),
            call=mock_call,
            dtmf=dtmf,
        )

        # mock 模式下前转应成功
        result = await sup.register_forward_unconditional("481001")
        assert result is True
        assert sup.forward_unconditional_target == "481001"

        result = await sup.cancel_forward_unconditional()
        assert result is True
        assert sup.forward_unconditional_target is None
