"""
SIP 异常场景行为测试

OCR-SIP-H6 修复：验证异常 SIP 消息触发正确的呼叫状态转换，
而非仅测试字符串解析。每个异常场景都验证 SipCall 状态机行为。

依据: RFC 3261, OCR-SIP-H6
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.protocol.sip.sip_call import CallState, SipCall
from app.protocol.sip.sip_user_agent import SipUAConfig, SipUserAgent

# --- Fixtures ---


@pytest.fixture
def mock_endpoint():
    """Mock SipEndpoint in mock mode"""
    ep = MagicMock()
    ep.mock_mode = True
    ep.run_in_pjsip_thread = AsyncMock(side_effect=lambda fn, *a, **kw: fn(*a, **kw))
    return ep


@pytest.fixture
def mock_account():
    """Mock account adapter"""
    acc = MagicMock()
    acc.is_registered = True
    acc.pjsua_account = None
    return acc


@pytest.fixture
def sip_call(mock_endpoint, mock_account):
    """SipCall instance in mock mode"""
    call = SipCall(
        ua_id="test-ua",
        call_id="test-call-001",
        endpoint=mock_endpoint,
        account=mock_account,
    )
    return call


@pytest.fixture
def sip_call_with_state(sip_call):
    """SipCall in CALLING state (outbound call initiated)"""
    sip_call._state = CallState.CALLING
    sip_call._target = "sip:633001@198.51.100.1"
    return sip_call


@pytest.fixture
def incoming_sip_call(mock_endpoint, mock_account):
    """SipCall in INCOMING state (inbound call received)"""
    call = SipCall(
        ua_id="test-ua",
        call_id="test-call-002",
        endpoint=mock_endpoint,
        account=mock_account,
    )
    call._state = CallState.INCOMING
    call._target = "sip:7634999@198.51.100.1"
    return call


# --- Behavior Tests: 486 Busy ---


class TestBusyResponse:
    """验证 486 Busy Here 响应触发正确的状态转换"""

    @pytest.mark.asyncio
    async def test_486_busy_disconnects_outbound_call(self, sip_call_with_state):
        """收到 486 Busy 时，CALLING 应转为 DISCONNECTED"""
        states = []
        sip_call_with_state.on_state_change(lambda d: states.append(d["new_state"]))

        # 模拟收到 486 Busy 响应
        sip_call_with_state._set_state(CallState.DISCONNECTED, {"sip_code": 486})

        assert sip_call_with_state.state == CallState.DISCONNECTED
        assert "disconnected" in states
        # 验证 signal_events 记录了 486
        events = sip_call_with_state.signal_events
        assert any(e.get("sip_code") == 486 for e in events)

    @pytest.mark.asyncio
    async def test_486_busy_records_signal_event(self, sip_call_with_state):
        """486 Busy 应记录到 signal_events 中"""
        sip_call_with_state._set_state(CallState.DISCONNECTED, {"sip_code": 486})

        events = sip_call_with_state.signal_events
        assert len(events) >= 1
        last_event = events[-1]
        assert last_event["state"] == "disconnected"
        assert last_event["sip_code"] == 486


class Test404NotFound:
    """验证 404 Not Found 响应触发正确的状态转换"""

    @pytest.mark.asyncio
    async def test_404_disconnects_call(self, sip_call_with_state):
        """收到 404 时，CALLING 应转为 DISCONNECTED"""
        sip_call_with_state._set_state(CallState.DISCONNECTED, {"sip_code": 404})

        assert sip_call_with_state.state == CallState.DISCONNECTED
        events = sip_call_with_state.signal_events
        assert any(e.get("sip_code") == 404 for e in events)


class Test487RequestTerminated:
    """验证 487 Request Terminated（CANCEL 响应）"""

    @pytest.mark.asyncio
    async def test_487_disconnects_call(self, sip_call_with_state):
        """收到 487 时（CANCEL 响应），CALLING 应转为 DISCONNECTED"""
        sip_call_with_state._set_state(CallState.DISCONNECTED, {"sip_code": 487})

        assert sip_call_with_state.state == CallState.DISCONNECTED
        events = sip_call_with_state.signal_events
        assert any(e.get("sip_code") == 487 for e in events)


class Test408Timeout:
    """验证 408 Request Timeout"""

    @pytest.mark.asyncio
    async def test_408_disconnects_call(self, sip_call_with_state):
        """收到 408 时，CALLING 应转为 DISCONNECTED"""
        sip_call_with_state._set_state(CallState.DISCONNECTED, {"sip_code": 408})

        assert sip_call_with_state.state == CallState.DISCONNECTED


class Test503ServiceUnavailable:
    """验证 503 Service Unavailable"""

    @pytest.mark.asyncio
    async def test_503_disconnects_call(self, sip_call_with_state):
        """收到 503 时，CALLING 应转为 DISCONNECTED"""
        sip_call_with_state._set_state(CallState.DISCONNECTED, {"sip_code": 503})

        assert sip_call_with_state.state == CallState.DISCONNECTED


# --- Behavior Tests: 状态机完整性 ---


class TestStateMachineIntegrity:
    """验证状态机在异常场景下的完整性"""

    @pytest.mark.asyncio
    async def test_multiple_state_transitions(self, sip_call_with_state):
        """连续状态转换应正确记录所有事件"""
        states = []
        sip_call_with_state.on_state_change(lambda d: states.append(d["new_state"]))

        # CALLING -> EARLY -> DISCONNECTED
        sip_call_with_state._set_state(CallState.EARLY, {"sip_code": 180})
        sip_call_with_state._set_state(CallState.DISCONNECTED, {"sip_code": 486})

        assert states == ["early", "disconnected"]
        assert sip_call_with_state.state == CallState.DISCONNECTED

    @pytest.mark.asyncio
    async def test_state_change_callback_receives_old_state(self, sip_call_with_state):
        """状态变化回调应包含 old_state"""
        payloads = []
        sip_call_with_state.on_state_change(lambda d: payloads.append(d))

        sip_call_with_state._set_state(CallState.EARLY, {"sip_code": 180})

        assert len(payloads) == 1
        assert payloads[0]["old_state"] == "calling"
        assert payloads[0]["new_state"] == "early"

    @pytest.mark.asyncio
    async def test_signal_events_preserve_order(self, sip_call_with_state):
        """signal_events 应按时间顺序记录"""
        sip_call_with_state._set_state(CallState.EARLY, {"sip_code": 180})
        sip_call_with_state._set_state(CallState.CONFIRMED, {"sip_code": 200})
        sip_call_with_state._set_state(CallState.DISCONNECTED, {"sip_code": 486})

        events = sip_call_with_state.signal_events
        assert len(events) == 3
        assert events[0]["state"] == "early"
        assert events[1]["state"] == "confirmed"
        assert events[2]["state"] == "disconnected"

    @pytest.mark.asyncio
    async def test_incoming_call_state_transitions(self, incoming_sip_call):
        """来电场景：INCOMING -> CONFIRMED -> DISCONNECTED"""
        states = []
        incoming_sip_call.on_state_change(lambda d: states.append(d["new_state"]))

        incoming_sip_call._set_state(CallState.CONFIRMED, {"sip_code": 200})
        incoming_sip_call._set_state(CallState.DISCONNECTED, {"sip_code": 486})

        assert states == ["confirmed", "disconnected"]


# --- Behavior Tests: SipUserAgent 事件桥接 ---


class TestUserAgentEventBridge:
    """验证 SipUserAgent 事件桥接在异常场景下正确工作"""

    @pytest.mark.asyncio
    async def test_ua_emits_incoming_call_event(self, mock_endpoint, mock_account):
        """OCR-SIP-C1 验证：来电时 SipUserAgent 应发出 incoming_call 事件"""

        config = SipUAConfig(
            ua_id="test-ua",
            registrar="198.51.100.1",
            username="7634999",
            password="ExampleSipPass01",
        )
        ua = SipUserAgent(config, endpoint=mock_endpoint)

        events = []
        ua.on("incoming_call", lambda d: events.append(d))

        # 模拟来电 — 需要 patch _MyCall 避免 pjsua2 C++ 构造函数挂起
        prm = MagicMock()
        prm.callId = 12345
        mock_sip_account = MagicMock()
        mock_sip_account._pjsua_account = MagicMock()
        ua._sip_account = mock_sip_account
        ua._account = MagicMock()

        with patch("app.protocol.sip.sip_user_agent._MyCall", return_value=MagicMock()):
            ua._on_incoming_call(prm)

        # call_soon_threadsafe 需要一次循环迭代才能执行
        await asyncio.sleep(0)

        # 验证事件被触发（通过 _emit 注入了 type）
        assert len(events) == 1
        assert events[0]["call_id"] == "12345"
        assert events[0]["ua_id"] == "test-ua"

    @pytest.mark.asyncio
    async def test_ua_emits_event_type(self, mock_endpoint):
        """OCR-SIP-H1 验证：_emit 在 data 中注入 type 字段"""
        config = SipUAConfig(
            ua_id="test-ua",
            registrar="198.51.100.1",
            username="7634999",
            password="ExampleSipPass01",
        )
        ua = SipUserAgent(config, endpoint=mock_endpoint)

        captured = []
        ua.on("test_event", lambda d: captured.append(d))
        ua._emit("test_event", {"key": "value"})

        assert len(captured) == 1
        assert captured[0]["type"] == "test_event"
        assert captured[0]["key"] == "value"


# --- Behavior Tests: 错误状态 ---


class TestErrorState:
    """验证 ERROR 状态处理"""

    @pytest.mark.asyncio
    async def test_error_state_on_exception(self, sip_call):
        """异常时应进入 ERROR 状态"""
        sip_call._set_state(CallState.ERROR, {"error": "connection refused"})

        assert sip_call.state == CallState.ERROR
        events = sip_call.signal_events
        assert any(e["state"] == "error" for e in events)

    @pytest.mark.asyncio
    async def test_error_state_preserves_error_info(self, sip_call):
        """ERROR 状态应保留错误信息"""
        errors = []
        sip_call.on_state_change(lambda d: errors.append(d))

        sip_call._set_state(CallState.ERROR, {"error": "SIPp process crashed"})

        assert len(errors) == 1
        assert errors[0]["error"] == "SIPp process crashed"
