"""
SipSupplementary 单元测试

覆盖：
- 每个功能码 DTMF 序列正确
- 前转登记/撤销状态
- 呼叫等待/免打扰状态切换
- 三方通话完整流程
- 会议召集/离开
- 非法状态调用被拒绝
- mock 模式所有动作返回 True
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.protocol.sip.sip_dtmf import DtmfMode, SipDtmf
from app.protocol.sip.sip_supplementary import SipSupplementary


@pytest.fixture
def mock_account():
    """创建 mock SipAccount"""
    account = MagicMock()
    account.mock_mode = True
    account.is_registered = True
    return account


@pytest.fixture
def mock_dtmf():
    """创建 mock SipDtmf"""
    dtmf = MagicMock()
    dtmf.send = AsyncMock()
    return dtmf


@pytest.fixture
def mock_call():
    """创建 mock SipCall"""
    call = MagicMock()
    call.call_id = "test-call-001"
    call.state = MagicMock()
    call.state.value = "confirmed"
    call.hangup = AsyncMock()
    return call


@pytest.fixture
def supplementary(mock_account, mock_call, mock_dtmf):
    """创建 SipSupplementary 实例"""
    return SipSupplementary(
        ua_id="ua-001",
        account=mock_account,
        call=mock_call,
        dtmf=mock_dtmf,
    )


class TestForwardUnconditional:
    """无条件前转 (*57*DN# / #57#)"""

    @pytest.mark.asyncio
    async def test_register_forward_unconditional(self, supplementary, mock_dtmf):
        result = await supplementary.register_forward_unconditional("634998")
        assert result is True
        assert supplementary.forward_unconditional_target == "634998"
        mock_dtmf.send.assert_awaited_once_with("*57*634998#")

    @pytest.mark.asyncio
    async def test_cancel_forward_unconditional(self, supplementary, mock_dtmf):
        await supplementary.register_forward_unconditional("634998")
        mock_dtmf.send.reset_mock()
        result = await supplementary.cancel_forward_unconditional()
        assert result is True
        assert supplementary.forward_unconditional_target is None
        mock_dtmf.send.assert_awaited_once_with("#57#")

    @pytest.mark.asyncio
    async def test_register_forward_empty_target_raises(self, supplementary):
        with pytest.raises(ValueError, match="Target number is required"):
            await supplementary.register_forward_unconditional("")

    @pytest.mark.asyncio
    async def test_register_forward_invalid_target_raises(self, supplementary):
        with pytest.raises(ValueError, match="Invalid target number"):
            await supplementary.register_forward_unconditional("abc")


class TestForwardNoAnswer:
    """无应答前转 (*41*DN# / #41#)"""

    @pytest.mark.asyncio
    async def test_register_forward_no_answer(self, supplementary, mock_dtmf):
        result = await supplementary.register_forward_no_answer("634998", timeout=20)
        assert result is True
        assert supplementary.forward_no_answer_target == "634998"
        mock_dtmf.send.assert_awaited_once_with("*41*634998#")

    @pytest.mark.asyncio
    async def test_cancel_forward_no_answer(self, supplementary, mock_dtmf):
        await supplementary.register_forward_no_answer("634998")
        mock_dtmf.send.reset_mock()
        result = await supplementary.cancel_forward_no_answer()
        assert result is True
        assert supplementary.forward_no_answer_target is None
        mock_dtmf.send.assert_awaited_once_with("#41#")


class TestForwardBusy:
    """遇忙前转 (*40*DN# / #40#)"""

    @pytest.mark.asyncio
    async def test_register_forward_busy(self, supplementary, mock_dtmf):
        result = await supplementary.register_forward_busy("634998")
        assert result is True
        assert supplementary.forward_busy_target == "634998"
        mock_dtmf.send.assert_awaited_once_with("*40*634998#")

    @pytest.mark.asyncio
    async def test_cancel_forward_busy(self, supplementary, mock_dtmf):
        await supplementary.register_forward_busy("634998")
        mock_dtmf.send.reset_mock()
        result = await supplementary.cancel_forward_busy()
        assert result is True
        assert supplementary.forward_busy_target is None
        mock_dtmf.send.assert_awaited_once_with("#40#")


class TestCallWaiting:
    """呼叫等待 (*58# / #58#)"""

    @pytest.mark.asyncio
    async def test_enable_call_waiting(self, supplementary, mock_dtmf):
        result = await supplementary.enable_call_waiting()
        assert result is True
        assert supplementary.call_waiting_enabled is True
        mock_dtmf.send.assert_awaited_once_with("*58#")

    @pytest.mark.asyncio
    async def test_disable_call_waiting(self, supplementary, mock_dtmf):
        await supplementary.enable_call_waiting()
        mock_dtmf.send.reset_mock()
        result = await supplementary.disable_call_waiting()
        assert result is True
        assert supplementary.call_waiting_enabled is False
        mock_dtmf.send.assert_awaited_once_with("#58#")


class TestDND:
    """免打扰 (*56# / #56#)"""

    @pytest.mark.asyncio
    async def test_enable_dnd(self, supplementary, mock_dtmf):
        result = await supplementary.enable_dnd()
        assert result is True
        assert supplementary.dnd_enabled is True
        mock_dtmf.send.assert_awaited_once_with("*56#")

    @pytest.mark.asyncio
    async def test_disable_dnd(self, supplementary, mock_dtmf):
        await supplementary.enable_dnd()
        mock_dtmf.send.reset_mock()
        result = await supplementary.disable_dnd()
        assert result is True
        assert supplementary.dnd_enabled is False
        mock_dtmf.send.assert_awaited_once_with("#56#")


class TestThreeParty:
    """三方通话 (DTMF "3")"""

    @pytest.mark.asyncio
    async def test_start_three_party(self, supplementary, mock_dtmf, mock_call):
        third_call = MagicMock()
        third_call.call_id = "third-call-002"
        result = await supplementary.start_three_party(third_call)
        assert result is True
        assert supplementary.in_three_party is True
        assert len(supplementary._three_party_calls) == 1
        mock_dtmf.send.assert_awaited_once_with("3")

    @pytest.mark.asyncio
    async def test_start_three_party_no_call_raises(self, mock_account, mock_dtmf):
        sup = SipSupplementary(
            ua_id="ua-001", account=mock_account, call=None, dtmf=mock_dtmf
        )
        with pytest.raises(RuntimeError, match="No active call"):
            await sup.start_three_party(MagicMock())

    @pytest.mark.asyncio
    async def test_start_three_party_wrong_state_raises(self, supplementary, mock_call):
        mock_call.state.value = "calling"
        with pytest.raises(RuntimeError, match="must be CONFIRMED"):
            await supplementary.start_three_party(MagicMock())


class TestConference:
    """多方会议 (*6)"""

    @pytest.mark.asyncio
    async def test_start_conference(self, supplementary, mock_dtmf, mock_call):
        result = await supplementary.start_conference()
        assert result is True
        assert supplementary.in_conference is True
        assert len(supplementary._conference_members) == 1
        mock_dtmf.send.assert_awaited_once_with("*6")

    @pytest.mark.asyncio
    async def test_leave_conference(self, supplementary, mock_dtmf, mock_call):
        await supplementary.start_conference()
        mock_dtmf.send.reset_mock()
        result = await supplementary.leave_conference()
        assert result is True
        assert supplementary.in_conference is False
        assert len(supplementary._conference_members) == 0
        mock_call.hangup.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_start_conference_no_call_raises(self, mock_account, mock_dtmf):
        sup = SipSupplementary(
            ua_id="ua-001", account=mock_account, call=None, dtmf=mock_dtmf
        )
        with pytest.raises(RuntimeError, match="No active call"):
            await sup.start_conference()

    @pytest.mark.asyncio
    async def test_leave_conference_not_in_conference_raises(self, supplementary):
        with pytest.raises(RuntimeError, match="Not in conference"):
            await supplementary.leave_conference()


class TestCallbacks:
    """事件回调"""

    @pytest.mark.asyncio
    async def test_forward_triggers_callback(self, supplementary):
        events = []
        supplementary.on_supplementary_event(lambda data: events.append(data))
        await supplementary.register_forward_unconditional("634998")
        assert len(events) == 1
        assert events[0]["action"] == "forward_unconditional_registered"

    @pytest.mark.asyncio
    async def test_call_waiting_triggers_callback(self, supplementary):
        events = []
        supplementary.on_supplementary_event(lambda data: events.append(data))
        await supplementary.enable_call_waiting()
        assert len(events) == 1
        assert events[0]["action"] == "call_waiting_enabled"

    @pytest.mark.asyncio
    async def test_dnd_triggers_callback(self, supplementary):
        events = []
        supplementary.on_supplementary_event(lambda data: events.append(data))
        await supplementary.enable_dnd()
        assert len(events) == 1
        assert events[0]["action"] == "dnd_enabled"

    @pytest.mark.asyncio
    async def test_conference_triggers_callback(self, supplementary):
        events = []
        supplementary.on_supplementary_event(lambda data: events.append(data))
        await supplementary.start_conference()
        assert len(events) == 1
        assert events[0]["action"] == "conference_started"

    @pytest.mark.asyncio
    async def test_callback_exception_does_not_break(self, supplementary):
        def bad_callback(data):
            raise RuntimeError("boom")

        supplementary.on_supplementary_event(bad_callback)
        # 应该不抛异常
        result = await supplementary.register_forward_unconditional("634998")
        assert result is True


class TestMockMode:
    """mock 模式验证"""

    @pytest.mark.asyncio
    async def test_all_actions_return_true(self, supplementary):
        """所有动作在 mock 模式下返回 True"""
        assert await supplementary.register_forward_unconditional("634998") is True
        assert await supplementary.cancel_forward_unconditional() is True
        assert await supplementary.register_forward_no_answer("634998") is True
        assert await supplementary.cancel_forward_no_answer() is True
        assert await supplementary.register_forward_busy("634998") is True
        assert await supplementary.cancel_forward_busy() is True
        assert await supplementary.enable_call_waiting() is True
        assert await supplementary.disable_call_waiting() is True
        assert await supplementary.enable_dnd() is True
        assert await supplementary.disable_dnd() is True

    @pytest.mark.asyncio
    async def test_state_switches_correctly(self, supplementary):
        """状态字段正确切换"""
        await supplementary.register_forward_unconditional("634998")
        assert supplementary.forward_unconditional_target == "634998"
        await supplementary.cancel_forward_unconditional()
        assert supplementary.forward_unconditional_target is None

        await supplementary.enable_call_waiting()
        assert supplementary.call_waiting_enabled is True
        await supplementary.disable_call_waiting()
        assert supplementary.call_waiting_enabled is False

        await supplementary.enable_dnd()
        assert supplementary.dnd_enabled is True
        await supplementary.disable_dnd()
        assert supplementary.dnd_enabled is False


class TestNoDtmf:
    """DTMF 发送器不可用时"""

    @pytest.mark.asyncio
    async def test_no_dtmf_returns_false(self, mock_account):
        """DTMF 不可用时返回 False 并记录错误"""
        sup = SipSupplementary(
            ua_id="ua-001", account=mock_account, call=None, dtmf=None
        )
        result = await sup.register_forward_unconditional("634998")
        assert result is False


class FeatureDtmfEndpoint:
    mock_mode = True

    async def run_in_pjsip_thread(self, fn, *args, **kwargs):
        return fn(*args, **kwargs)


class FeatureDtmfCall:
    call_id = "feature-call-001"
    pjsip_call = None


@pytest.fixture
def recording_dtmf():
    return SipDtmf(
        call=FeatureDtmfCall(),
        endpoint=FeatureDtmfEndpoint(),
        mode=DtmfMode.RFC2833,
        ua_id="ua-001",
    )


@pytest.fixture
def requirement_supplementary(recording_dtmf):
    return SipSupplementary(
        ua_id="ua-001",
        account=SimpleNamespace(mock_mode=True),
        call=SimpleNamespace(call_id="feature-call-001"),
        dtmf=recording_dtmf,
    )


class TestCancelAllRequirement:
    """F221：经真实 SipDtmf 记录最终发送序列并验证本地状态复位。"""

    @pytest.mark.asyncio
    async def test_default_password_and_state_reset(
        self, requirement_supplementary, recording_dtmf
    ):
        await requirement_supplementary.register_forward_unconditional("634998")
        await requirement_supplementary.register_forward_no_answer("634999")
        await requirement_supplementary.register_forward_busy("634997")
        await requirement_supplementary.enable_call_waiting()
        await requirement_supplementary.enable_dnd()

        result = await requirement_supplementary.cancel_all()

        assert result is True
        assert recording_dtmf.sent_digits[-1] == "#22*0000#"
        assert requirement_supplementary.forward_unconditional_target is None
        assert requirement_supplementary.forward_no_answer_target is None
        assert requirement_supplementary.forward_busy_target is None
        assert requirement_supplementary.call_waiting_enabled is False
        assert requirement_supplementary.dnd_enabled is False

    @pytest.mark.asyncio
    async def test_custom_password_is_sent(self, requirement_supplementary, recording_dtmf):
        assert await requirement_supplementary.cancel_all("1234") is True
        assert recording_dtmf.sent_digits == ["#22*1234#"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("ssss", ["", None, "123", "12345", "12a4", "１２３４"])
    async def test_invalid_password_preserves_state_and_sends_nothing(
        self, requirement_supplementary, recording_dtmf, ssss
    ):
        await requirement_supplementary.register_forward_unconditional("634998")
        sent_before = list(recording_dtmf.sent_digits)

        result = await requirement_supplementary.cancel_all(ssss)

        assert result is False
        assert recording_dtmf.sent_digits == sent_before
        assert requirement_supplementary.forward_unconditional_target == "634998"
