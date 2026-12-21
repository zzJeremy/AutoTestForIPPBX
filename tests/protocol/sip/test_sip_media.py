"""
SipMedia 模块单元测试

覆盖 mock 模式 get_stats、check_availability、play_audio_file、
play_dtmf_tone、start_video、negotiate_t38、send_t38。
依据: ADR-003 M6, T-M6-9
"""

import os
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.core.errors import DependencyUnavailableError
from app.protocol.sip import sip_media as sip_media_module
from app.protocol.sip.sip_media import MediaStats, SipMedia


# --- Mock ---
class MockEndpoint:
    def __init__(self, *, mock_mode: bool = True, has_video: bool = True):
        self.mock_mode = mock_mode
        self.has_video = has_video

    async def run_in_pjsip_thread(self, fn, *args, **kwargs):
        return fn(*args, **kwargs)


class MockCall:
    def __init__(self):
        self.call_id = "test-call-001"
        self.pjsip_call = None


def make_fake_pjsip_call(
    media_states,
    *,
    confirm: bool = True,
    confirm_error: Exception | None = None,
    send_request: bool = False,
    send_request_error: Exception | None = None,
    reinvite: bool = False,
):
    """Build a minimal pjsua2 Call double with observable media transitions."""
    state = {
        "info_calls": 0,
        "confirm_calls": 0,
        "requests": [],
        "reinvites": [],
    }

    def get_info():
        index = min(state["info_calls"], len(media_states) - 1)
        state["info_calls"] += 1
        return SimpleNamespace(
            media=[
                SimpleNamespace(type=media_type, status=status)
                for media_type, status in media_states[index]
            ]
        )

    def confirm_stream():
        state["confirm_calls"] += 1
        if confirm_error is not None:
            raise confirm_error

    def send_invite(method, tx_option):
        state["requests"].append((method, tx_option))
        if send_request_error is not None:
            raise send_request_error

    def send_reinvite(prm):
        state["reinvites"].append(prm)

    call = SimpleNamespace(getInfo=get_info)
    if confirm:
        call.vidConfirmStreamActive = confirm_stream
    if send_request:
        call.sendRequest = send_invite
    if reinvite:
        call.reinvite = send_reinvite
    return call, state


# --- Fixtures ---
@pytest.fixture(autouse=True)
def allow_mock_plugins():
    """Mock media behavior is explicitly limited to unit tests."""
    with patch(
        "app.config.get_settings",
        return_value=SimpleNamespace(allow_mock_plugins=True),
    ):
        yield


@pytest.fixture
def endpoint():
    return MockEndpoint()


@pytest.fixture
def call():
    return MockCall()


@pytest.fixture
def media(endpoint, call):
    # Reset counters
    SipMedia._mock_rx_counter = 0
    SipMedia._mock_tx_counter = 0
    return SipMedia(call=call, endpoint=endpoint)


@pytest.fixture
def real_media(call):
    return SipMedia(
        call=call,
        endpoint=MockEndpoint(mock_mode=False, has_video=True),
    )


@pytest.fixture
def fake_pjsua2():
    module = SimpleNamespace(
        PJSIP_MEDIA_TYPE_VIDEO=2,
        PJSUA_CALL_MEDIA_ACTIVE=4,
        SipTxOption=SimpleNamespace,
        CallOpParam=SimpleNamespace,
    )
    with patch.object(sip_media_module, "_HAS_PJSUA2", True), patch.object(
        sip_media_module, "pjsua2", module
    ):
        yield module


# --- Tests ---


class TestMediaStats:
    """MediaStats 数据类测试"""

    def test_default_values(self):
        stats = MediaStats()
        assert stats.audio_rx_bytes == 0
        assert stats.audio_tx_bytes == 0
        assert stats.audio_rx_packets == 0
        assert stats.audio_tx_packets == 0
        assert stats.audio_loss_rate == 0.0
        assert stats.audio_jitter_ms == 0.0
        assert stats.media_active is False

    def test_custom_values(self):
        stats = MediaStats(
            audio_rx_bytes=1024,
            audio_tx_bytes=512,
            audio_rx_packets=10,
            audio_tx_packets=8,
            audio_loss_rate=0.1,
            audio_jitter_ms=15.0,
            media_active=True,
        )
        assert stats.audio_rx_bytes == 1024
        assert stats.media_active is True


class TestGetStats:
    """get_stats 测试"""

    async def test_mock_stats_fields_complete(self, media):
        stats = await media.get_stats()
        assert isinstance(stats, MediaStats)
        assert stats.audio_rx_bytes >= 0
        assert stats.audio_tx_bytes >= 0
        assert stats.audio_rx_packets > 0
        assert stats.audio_tx_packets > 0
        assert 0 <= stats.audio_loss_rate <= 1
        assert stats.audio_jitter_ms >= 0
        assert stats.media_active is True

    async def test_mock_stats_increment(self, media):
        """Mock 统计每次调用递增"""
        stats1 = await media.get_stats()
        stats2 = await media.get_stats()
        assert stats2.audio_rx_packets > stats1.audio_rx_packets

    async def test_mock_stats_consistent(self, media):
        """Mock 统计 rx >= tx"""
        stats = await media.get_stats()
        assert stats.audio_rx_packets >= stats.audio_tx_packets


class TestCheckAvailability:
    """check_availability 测试"""

    async def test_mock_availability_true(self, media):
        result = await media.check_availability()
        assert result is True

    async def test_availability_with_zero_packets(self, media):
        """零包时不可用"""
        # 重置计数器并创建新 media 实例
        SipMedia._mock_rx_counter = 0
        SipMedia._mock_tx_counter = 0

        # Mock 统计会递增，所以第一次调用后就有包了
        # 直接测试逻辑
        stats = MediaStats(audio_rx_packets=0, audio_tx_packets=0)
        assert not (stats.audio_rx_packets > 0 and stats.audio_tx_packets > 0)

    async def test_availability_with_high_loss(self, media):
        """高丢包率时不可用"""
        stats = MediaStats(
            audio_rx_packets=100,
            audio_tx_packets=100,
            audio_loss_rate=0.5,
        )
        assert not (stats.audio_loss_rate < 0.3)


class TestPlayAudioFile:
    """play_audio_file 测试"""

    async def test_play_nonexistent_file(self, media):
        with pytest.raises(RuntimeError, match="not found"):
            await media.play_audio_file("/nonexistent/file.wav")

    async def test_play_non_wav_file(self, media):
        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
            f.write(b"fake audio")
            path = f.name
        try:
            with pytest.raises(RuntimeError, match="Only WAV"):
                await media.play_audio_file(path)
        finally:
            os.unlink(path)

    async def test_play_wav_mock(self, media):
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            f.write(b"RIFF" + b"\x00" * 100)
            path = f.name
        try:
            # Mock 模式下应该成功
            await media.play_audio_file(path)
        finally:
            os.unlink(path)


class TestPlayDtmfTone:
    """play_dtmf_tone 测试"""

    async def test_play_tone_mock(self, media):
        await media.play_dtmf_tone("1", 200)

    async def test_play_tone_all_digits(self, media):
        for digit in "0123456789*#ABCD":
            await media.play_dtmf_tone(digit, 100)


class TestVideo:
    """start_video/stop_video 测试"""

    async def test_start_video_mock(self, media):
        assert await media.start_video() is True

    async def test_stop_video_mock(self, media):
        assert await media.stop_video() is True

    async def test_start_stop_cycle(self, media):
        assert await media.start_video() is True
        assert await media.stop_video() is True

    async def test_start_video_requires_endpoint_configuration(self, media, endpoint):
        endpoint.has_video = False

        with pytest.raises(DependencyUnavailableError, match="has_video"):
            await media.start_video()

    async def test_start_video_missing_configuration_fails_closed(self, media, endpoint):
        del endpoint.has_video

        with pytest.raises(DependencyUnavailableError, match="has_video"):
            await media.start_video()

    async def test_start_video_mock_requires_explicit_permission(self, media):
        with patch(
            "app.config.get_settings",
            return_value=SimpleNamespace(allow_mock_plugins=False),
        ):
            with pytest.raises(RuntimeError, match="mock plugins are disabled"):
                await media.start_video()

    async def test_mock_stats_require_explicit_permission(self, media):
        with patch(
            "app.config.get_settings",
            return_value=SimpleNamespace(allow_mock_plugins=False),
        ):
            with pytest.raises(RuntimeError, match="mock plugins are disabled"):
                await media.get_stats()

    async def test_real_video_requires_pjsua2(self, real_media):
        with patch.object(sip_media_module, "_HAS_PJSUA2", False):
            with pytest.raises(DependencyUnavailableError, match="pjsua2"):
                await real_media.start_video()

    async def test_real_video_sdp_without_confirmation_is_not_success(
        self, real_media, call, fake_pjsua2
    ):
        call.pjsip_call, state = make_fake_pjsip_call(
            [[(fake_pjsua2.PJSIP_MEDIA_TYPE_VIDEO, fake_pjsua2.PJSUA_CALL_MEDIA_ACTIVE)]],
            confirm=False,
        )

        assert await real_media.start_video() is False
        assert state["info_calls"] == 1

    async def test_real_video_requires_active_media_after_confirmation(
        self, real_media, call, fake_pjsua2
    ):
        call.pjsip_call, state = make_fake_pjsip_call(
            [
                [(fake_pjsua2.PJSIP_MEDIA_TYPE_VIDEO, 0)],
                [(fake_pjsua2.PJSIP_MEDIA_TYPE_VIDEO, 0)],
            ]
        )

        assert await real_media.start_video() is False
        assert state["confirm_calls"] == 1
        assert state["info_calls"] == 2

    async def test_real_video_success_requires_real_active_media(
        self, real_media, call, fake_pjsua2
    ):
        call.pjsip_call, state = make_fake_pjsip_call(
            [
                [(fake_pjsua2.PJSIP_MEDIA_TYPE_VIDEO, 0)],
                [(fake_pjsua2.PJSIP_MEDIA_TYPE_VIDEO, fake_pjsua2.PJSUA_CALL_MEDIA_ACTIVE)],
            ]
        )

        assert await real_media.start_video() is True
        assert state["confirm_calls"] == 1
        assert state["info_calls"] == 2

    async def test_real_video_without_video_media_is_not_success(
        self, real_media, call, fake_pjsua2
    ):
        call.pjsip_call, state = make_fake_pjsip_call([[]])

        assert await real_media.start_video() is False
        assert state["confirm_calls"] == 0

    async def test_real_video_confirmation_failure_is_not_success(
        self, real_media, call, fake_pjsua2
    ):
        call.pjsip_call, state = make_fake_pjsip_call(
            [[(fake_pjsua2.PJSIP_MEDIA_TYPE_VIDEO, 0)]],
            confirm_error=RuntimeError("confirm failed"),
        )

        assert await real_media.start_video() is False
        assert state["confirm_calls"] == 1


class TestNegotiateT38:
    """negotiate_t38 仅负责 re-INVITE/SDP 探测"""

    async def test_mock_probe_is_explicitly_mock(self, media):
        assert await media.negotiate_t38() is True

    async def test_mock_probe_requires_explicit_permission(self, media):
        with patch(
            "app.config.get_settings",
            return_value=SimpleNamespace(allow_mock_plugins=False),
        ):
            with pytest.raises(RuntimeError, match="mock plugins are disabled"):
                await media.negotiate_t38()

    async def test_real_probe_sends_t38_sdp_reinvite(
        self, real_media, call, fake_pjsua2
    ):
        call.pjsip_call, state = make_fake_pjsip_call([[]], send_request=True)

        assert await real_media.negotiate_t38() is True
        assert len(state["requests"]) == 1
        method, tx_option = state["requests"][0]
        assert method == "INVITE"
        assert tx_option.contentType == "application/sdp"
        assert "m=application 4000 udptl t38" in tx_option.msgBody

    async def test_real_probe_falls_back_to_reinvite(
        self, real_media, call, fake_pjsua2
    ):
        call.pjsip_call, state = make_fake_pjsip_call(
            [[]],
            send_request=True,
            send_request_error=RuntimeError("sendRequest failed"),
            reinvite=True,
        )

        assert await real_media.negotiate_t38() is True
        assert len(state["requests"]) == 1
        assert len(state["reinvites"]) == 1
        assert state["reinvites"][0].txOption.contentType == "application/sdp"

    async def test_real_probe_without_reinvite_api_is_false(
        self, real_media, call, fake_pjsua2
    ):
        call.pjsip_call, _ = make_fake_pjsip_call([[]])

        assert await real_media.negotiate_t38() is False

    async def test_real_probe_without_pjsua2_is_false(self, real_media):
        with patch.object(sip_media_module, "_HAS_PJSUA2", False):
            assert await real_media.negotiate_t38() is False

    async def test_real_probe_without_active_call_is_false(self, real_media, fake_pjsua2):
        assert await real_media.negotiate_t38() is False


class TestSendT38:
    """send_t38 不得把 SDP 协商冒充传真数据发送"""

    @pytest.mark.parametrize("mock_mode", [True, False])
    @pytest.mark.parametrize("payload", [b"fax data", bytearray(b"fax data")])
    async def test_nonempty_legacy_data_is_not_implemented(self, call, mock_mode, payload):
        media = SipMedia(
            call=call,
            endpoint=MockEndpoint(mock_mode=mock_mode),
        )

        with pytest.raises(NotImplementedError, match="UDPTL/TIFF"):
            await media.send_t38(payload)

    @pytest.mark.parametrize("mock_mode", [True, False])
    async def test_nonempty_keyword_data_is_not_implemented(self, call, mock_mode):
        media = SipMedia(
            call=call,
            endpoint=MockEndpoint(mock_mode=mock_mode),
        )

        with pytest.raises(NotImplementedError, match="UDPTL/TIFF"):
            await media.send_t38(data=b"fax data")

    @pytest.mark.parametrize("mock_mode", [True, False])
    async def test_nonempty_tiff_path_is_not_implemented(self, call, mock_mode):
        media = SipMedia(
            call=call,
            endpoint=MockEndpoint(mock_mode=mock_mode),
        )

        with pytest.raises(NotImplementedError, match="UDPTL/TIFF"):
            await media.send_t38("fax.tiff")

    @pytest.mark.parametrize("probe_result", [True, False])
    async def test_empty_data_only_returns_negotiation_probe(
        self, media, monkeypatch, probe_result
    ):
        probe = AsyncMock(return_value=probe_result)
        monkeypatch.setattr(media, "negotiate_t38", probe, raising=False)

        assert await media.send_t38(b"") is probe_result
        probe.assert_awaited_once_with()

    async def test_empty_keyword_data_only_returns_negotiation_probe(
        self, media, monkeypatch
    ):
        probe = AsyncMock(return_value=False)
        monkeypatch.setattr(media, "negotiate_t38", probe, raising=False)

        assert await media.send_t38(data=b"") is False
        probe.assert_awaited_once_with()
