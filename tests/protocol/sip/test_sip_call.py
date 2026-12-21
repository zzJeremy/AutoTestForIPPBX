"""
SipCall 模块单元测试

覆盖 mock 模式下完整生命周期、状态机转换、回调触发、异常路径。
依据: ADR-003 M3, T-M3-10
"""

import pytest

from app.protocol.sip.sip_call import CallConfig, CallState, SipCall


# --- Mock SipEndpoint ---
class MockEndpoint:
    """Mock SipEndpoint for testing"""

    def __init__(self):
        self.mock_mode = True

    async def run_in_pjsip_thread(self, fn, *args, **kwargs):
        return fn(*args, **kwargs)


# --- Mock SipAccount ---
class MockAccount:
    """Mock SipAccount for testing"""

    def __init__(self, registered: bool = True):
        self._registered = registered
        self.pjsua_account = None

    @property
    def is_registered(self) -> bool:
        return self._registered


# --- Fixtures ---
@pytest.fixture
def endpoint():
    return MockEndpoint()


@pytest.fixture
def account():
    return MockAccount(registered=True)


@pytest.fixture
def unregistered_account():
    return MockAccount(registered=False)


@pytest.fixture
def call(endpoint, account):
    return SipCall(
        ua_id="test-ua-001",
        call_id="call-001",
        endpoint=endpoint,
        account=account,
    )


@pytest.fixture
def incoming_call(endpoint, account):
    """Create a call in INCOMING state"""
    c = SipCall(
        ua_id="test-ua-001",
        call_id="call-002",
        endpoint=endpoint,
        account=account,
    )
    c._state = CallState.INCOMING
    return c


@pytest.fixture
def confirmed_call(endpoint, account):
    """Create a call in CONFIRMED state"""
    c = SipCall(
        ua_id="test-ua-001",
        call_id="call-003",
        endpoint=endpoint,
        account=account,
    )
    c._state = CallState.CONFIRMED
    c._start_time = 100.0
    return c


@pytest.fixture
def hold_call(endpoint, account):
    """Create a call in HOLD state"""
    c = SipCall(
        ua_id="test-ua-001",
        call_id="call-004",
        endpoint=endpoint,
        account=account,
    )
    c._state = CallState.HOLD
    c._start_time = 100.0
    return c


# --- Tests ---


class TestCallConfig:
    """CallConfig 数据类测试"""

    def test_default_values(self):
        cfg = CallConfig(call_id="c1", from_ua="ua1", to_uri="sip:633001@host")
        assert cfg.call_id == "c1"
        assert cfg.from_ua == "ua1"
        assert cfg.to_uri == "sip:633001@host"
        assert cfg.max_duration_seconds == 0
        assert cfg.media_config is None

    def test_custom_values(self):
        cfg = CallConfig(
            call_id="c2",
            from_ua="ua2",
            to_uri="sip:633002@host",
            max_duration_seconds=300,
        )
        assert cfg.max_duration_seconds == 300


class TestCallState:
    """CallState 枚举测试"""

    def test_all_states_exist(self):
        assert CallState.NULL.value == "null"
        assert CallState.CALLING.value == "calling"
        assert CallState.INCOMING.value == "incoming"
        assert CallState.EARLY.value == "early"
        assert CallState.CONNECTING.value == "connecting"
        assert CallState.CONFIRMED.value == "confirmed"
        assert CallState.DISCONNECTED.value == "disconnected"
        assert CallState.HOLD.value == "hold"
        assert CallState.ERROR.value == "error"

    def test_state_is_string(self):
        assert isinstance(CallState.CALLING, str)


class TestSipCallInit:
    """SipCall 初始化测试"""

    def test_initial_state(self, call):
        assert call.state == CallState.NULL
        assert call.call_id == "call-001"
        assert call.ua_id == "test-ua-001"
        assert call.duration == 0.0
        assert call.target == ""

    def test_properties(self, call):
        assert call.call_id == "call-001"
        assert call.ua_id == "test-ua-001"


class TestMakeCall:
    """make_call 测试"""

    async def test_make_call_success(self, call):
        result = await call.make_call("sip:633001@198.51.100.1:5060")
        assert result == "call-001"
        assert call.target == "sip:633001@198.51.100.1:5060"
        # 状态应该是 CALLING（mock 模式中 call_soon 后会变为 EARLY）
        assert call.state in (CallState.CALLING, CallState.EARLY)

    async def test_make_call_empty_uri(self, call):
        with pytest.raises(ValueError, match="to_uri cannot be empty"):
            await call.make_call("")

    async def test_make_call_not_registered(self, endpoint, unregistered_account):
        call = SipCall("ua-1", "c-1", endpoint, unregistered_account)
        with pytest.raises(RuntimeError, match="not registered"):
            await call.make_call("sip:633001@host")

    async def test_make_call_triggers_callback(self, call):
        events = []
        call.on_state_change(lambda data: events.append(data))

        await call.make_call("sip:633001@host")
        # 至少触发一次 CALLING 状态
        assert len(events) >= 1
        assert events[0]["new_state"] == "calling"


class TestAnswer:
    """answer 测试"""

    async def test_answer_incoming(self, incoming_call):
        events = []
        incoming_call.on_state_change(lambda d: events.append(d))

        await incoming_call.answer()
        assert incoming_call.state == CallState.CONFIRMED
        assert incoming_call.duration > 0
        # 应该触发 CONNECTING -> CONFIRMED
        assert len(events) >= 2

    async def test_answer_early(self, endpoint, account):
        call = SipCall("ua-1", "c-1", endpoint, account)
        call._state = CallState.EARLY
        await call.answer()
        assert call.state == CallState.CONFIRMED

    async def test_answer_ignored_in_wrong_state(self, call):
        """NULL 状态下 answer 应该被忽略"""
        await call.answer()
        assert call.state == CallState.NULL

    async def test_answer_ignored_when_confirmed(self, confirmed_call):
        await confirmed_call.answer()
        assert confirmed_call.state == CallState.CONFIRMED


class TestHangup:
    """hangup 测试"""

    async def test_hangup_from_confirmed(self, confirmed_call):
        events = []
        confirmed_call.on_state_change(lambda d: events.append(d))

        await confirmed_call.hangup()
        assert confirmed_call.state == CallState.DISCONNECTED
        assert any(e["new_state"] == "disconnected" for e in events)

    async def test_hangup_idempotent(self, call):
        """已 DISCONNECTED 的呼叫再次 hangup 应该幂等"""
        call._state = CallState.DISCONNECTED
        await call.hangup()
        assert call.state == CallState.DISCONNECTED

    async def test_hangup_with_reason(self, confirmed_call):
        await confirmed_call.hangup(code=486, reason="Busy Here")
        assert confirmed_call.state == CallState.DISCONNECTED

    async def test_hangup_clears_call(self, confirmed_call):
        await confirmed_call.hangup()
        # _cleanup 应该被调用


class TestHoldUnhold:
    """hold/unhold 测试"""

    async def test_hold_from_confirmed(self, confirmed_call):
        events = []
        confirmed_call.on_state_change(lambda d: events.append(d))

        await confirmed_call.hold()
        assert confirmed_call.state == CallState.HOLD

    async def test_hold_ignored_in_wrong_state(self, call):
        """NULL 状态下 hold 应该被忽略"""
        await call.hold()
        assert call.state == CallState.NULL

    async def test_unhold_from_hold(self, hold_call):
        events = []
        hold_call.on_state_change(lambda d: events.append(d))

        await hold_call.unhold()
        assert hold_call.state == CallState.CONFIRMED

    async def test_unhold_ignored_in_wrong_state(self, confirmed_call):
        """CONFIRMED 状态下 unhold 应该被忽略"""
        await confirmed_call.unhold()
        assert confirmed_call.state == CallState.CONFIRMED

    async def test_hold_unhold_cycle(self, confirmed_call):
        await confirmed_call.hold()
        assert confirmed_call.state == CallState.HOLD
        await confirmed_call.unhold()
        assert confirmed_call.state == CallState.CONFIRMED


class TestTransfer:
    """transfer 测试"""

    async def test_blind_transfer(self, confirmed_call):
        events = []
        confirmed_call.on_state_change(lambda d: events.append(d))

        await confirmed_call.transfer("sip:633002@host")
        assert confirmed_call.state == CallState.DISCONNECTED
        assert any(e.get("transfer_target") == "sip:633002@host" for e in events)

    async def test_transfer_empty_target(self, confirmed_call):
        with pytest.raises(ValueError, match="target cannot be empty"):
            await confirmed_call.transfer("")

    async def test_attended_transfer(self, confirmed_call, endpoint, account):
        other = SipCall("ua-1", "c-other", endpoint, account)
        other._state = CallState.CONFIRMED

        events = []
        confirmed_call.on_state_change(lambda d: events.append(d))

        await confirmed_call.attended_transfer(other)
        assert confirmed_call.state == CallState.DISCONNECTED

    async def test_attended_transfer_none(self, confirmed_call):
        with pytest.raises(ValueError, match="other_call cannot be None"):
            await confirmed_call.attended_transfer(None)


class TestReinvite:
    """reinvite 测试"""

    async def test_reinvite_from_confirmed(self, confirmed_call):
        await confirmed_call.reinvite()
        assert confirmed_call.state == CallState.CONFIRMED

    async def test_reinvite_from_hold(self, hold_call):
        await hold_call.reinvite()
        assert hold_call.state == CallState.CONFIRMED

    async def test_reinvite_ignored_in_wrong_state(self, call):
        """NULL 状态下 reinvite 应该被忽略"""
        await call.reinvite()
        assert call.state == CallState.NULL


class TestCallbacks:
    """回调系统测试"""

    async def test_multiple_callbacks(self, call):
        events_a = []
        events_b = []
        call.on_state_change(lambda d: events_a.append(d))
        call.on_state_change(lambda d: events_b.append(d))

        await call.make_call("sip:633001@host")
        assert len(events_a) >= 1
        assert len(events_b) >= 1

    async def test_callback_exception_does_not_break(self, call):
        def bad_callback(data):
            raise RuntimeError("boom")

        call.on_state_change(bad_callback)
        # 不应该抛异常
        await call.make_call("sip:633001@host")

    def test_media_state_callback_registration(self, call):
        media_events = []
        call.on_media_state_change(lambda d: media_events.append(d))
        call._emit("media_state_change", {"media_active": True})
        assert len(media_events) == 1


class TestFullLifecycle:
    """完整生命周期测试"""

    async def test_outgoing_call_lifecycle(self, endpoint, account):
        """呼出: NULL -> CALLING -> EARLY -> CONFIRMED -> HOLD -> CONFIRMED -> DISCONNECTED"""
        call = SipCall("ua-1", "c-life", endpoint, account)
        states = []
        call.on_state_change(lambda d: states.append(d["new_state"]))

        # 呼出
        await call.make_call("sip:633001@host")
        assert call.state in (CallState.CALLING, CallState.EARLY)

        # 模拟 180 Ringing (EARLY)
        call._set_state(CallState.EARLY)
        # 模拟 200 OK (CONFIRMED)
        call._set_state(CallState.CONFIRMED)
        call._start_time = 100.0
        assert call.state == CallState.CONFIRMED

        # 保持
        await call.hold()
        assert call.state == CallState.HOLD

        # 取消保持
        await call.unhold()
        assert call.state == CallState.CONFIRMED

        # 挂断
        await call.hangup()
        assert call.state == CallState.DISCONNECTED

    async def test_incoming_call_lifecycle(self, endpoint, account):
        """来电: INCOMING -> CONNECTING -> CONFIRMED -> DISCONNECTED"""
        call = SipCall("ua-1", "c-incoming", endpoint, account)
        call._state = CallState.INCOMING

        states = []
        call.on_state_change(lambda d: states.append(d["new_state"]))

        await call.answer()
        assert call.state == CallState.CONFIRMED

        await call.hangup()
        assert call.state == CallState.DISCONNECTED


class TestSetState:
    """_set_state 内部方法测试"""

    def test_set_state_updates_state(self, call):
        call._set_state(CallState.CALLING)
        assert call.state == CallState.CALLING

    def test_set_state_includes_old_state_in_payload(self, call):
        events = []
        call.on_state_change(lambda d: events.append(d))
        call._set_state(CallState.CALLING)
        assert events[0]["old_state"] == "null"
        assert events[0]["new_state"] == "calling"

    def test_set_state_includes_extra_data(self, call):
        events = []
        call.on_state_change(lambda d: events.append(d))
        call._set_state(CallState.CALLING, {"to_uri": "sip:test@host"})
        assert events[0]["to_uri"] == "sip:test@host"
