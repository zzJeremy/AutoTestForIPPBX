"""
SIP 媒体引擎模块

实现 F015 的 RTP 媒体收发与媒体可用性检测、
F105 视频通话、F106 T.38 传真。
提供媒体统计给 F017 状态监控。

依据: ADR-003 M6 媒体引擎
需求: F015/F105/F106
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.core.errors import DependencyUnavailableError
from app.protocol.sip.sip_dtmf import _play_tone_on_call
from app.protocol.sip.sip_endpoint import ensure_mock_plugins_allowed

if TYPE_CHECKING:
    from app.protocol.sip.sip_call import SipCall
    from app.protocol.sip.sip_endpoint import SipEndpoint

logger = logging.getLogger(__name__)

# pjsua2 可选依赖
_HAS_PJSUA2 = False
try:
    import pjsua2
    _HAS_PJSUA2 = True
except ImportError:
    pjsua2 = None  # type: ignore


@dataclass
class MediaStats:
    """媒体统计信息"""
    audio_rx_bytes: int = 0
    audio_tx_bytes: int = 0
    audio_rx_packets: int = 0
    audio_tx_packets: int = 0
    audio_loss_rate: float = 0.0       # 0.0 ~ 1.0
    audio_jitter_ms: float = 0.0
    audio_rx_ptime: int = 0
    video_rx_bytes: int = 0
    video_tx_bytes: int = 0
    video_loss_rate: float = 0.0
    media_active: bool = False
    # OCR Info 修复：标记 getStreamStat 调用是否失败，
    # 让调用方（如 check_availability / RtpVerifier）能区分
    # "媒体未建立"与"统计获取失败"，避免静默降级掩盖真实故障。
    stats_error: bool = False


class SipMedia:
    """
    媒体引擎。

    提供 RTP 统计、媒体可用性检测、音频播放、视频控制、T.38 传真。
    mock 模式下返回合成数据。

    依据: ADR-003 M6 媒体引擎
    """

    # Mock 模式计数器（每次调用递增模拟活跃流量）
    _mock_rx_counter = 0
    _mock_tx_counter = 0

    def __init__(self, call: SipCall, endpoint: SipEndpoint):
        self._call = call
        self._endpoint = endpoint
        # BUG-A5 修复：视频窗口引用（pjsua2 VideoWindow），headless 服务器不渲染
        self._video_window = None

    def _ensure_mock_behavior_allowed(self) -> None:
        """Fail closed before any mock branch can report synthetic success."""
        if getattr(self._endpoint, "mock_mode", False):
            ensure_mock_plugins_allowed()

    async def get_stats(self) -> MediaStats:
        """
        获取媒体统计信息。

        Returns:
            MediaStats 包含音频/视频收发字节数、丢包率、抖动等
        """
        if self._endpoint.mock_mode:
            self._ensure_mock_behavior_allowed()
            return self._get_mock_stats()

        # 真实模式
        try:
            pjsip_call = self._call.pjsip_call
            if pjsip_call is None:
                return MediaStats(media_active=False)

            info = await self._endpoint.run_in_pjsip_thread(pjsip_call.getInfo)

            stats = MediaStats()
            audio_type = getattr(pjsua2, "PJMEDIA_TYPE_AUDIO", 0)
            media_idx = 0
            if info.media:
                for idx, media_info in enumerate(info.media):
                    if getattr(media_info, "type", audio_type) == audio_type:
                        media_idx = idx
                        stats.media_active = (
                            media_info.status == pjsua2.PJSUA_CALL_MEDIA_ACTIVE
                        )
                        break
                else:
                    media_info = info.media[0]
                    stats.media_active = (
                        media_info.status == pjsua2.PJSUA_CALL_MEDIA_ACTIVE
                    )

            # 从 Call.getStreamStat(audio_idx) 获取 RTP 统计；高并发/媒体刚建立
            # 瞬间可能瞬时失败，重试几次避免返回全零误判为无 RTP。
            last_err = ""
            for attempt in range(3):
                try:
                    stream_stat = await self._endpoint.run_in_pjsip_thread(
                        lambda: pjsip_call.getStreamStat(media_idx)
                    )
                    rtcp = stream_stat.rtcp
                    rx_stat = rtcp.rxStat
                    tx_stat = rtcp.txStat

                    stats.audio_rx_packets = int(getattr(rx_stat, "pkt", 0) or 0)
                    stats.audio_tx_packets = int(getattr(tx_stat, "pkt", 0) or 0)
                    stats.audio_rx_bytes = int(getattr(rx_stat, "bytes", 0) or 0)
                    stats.audio_tx_bytes = int(getattr(tx_stat, "bytes", 0) or 0)

                    rx_pkt = stats.audio_rx_packets
                    rx_loss = int(getattr(rx_stat, "loss", 0) or 0)
                    stats.audio_loss_rate = (
                        float(rx_loss) / float(rx_pkt) if rx_pkt > 0 else 0.0
                    )
                    jitter_raw = getattr(rx_stat, "jitterUsec", 0)
                    if hasattr(jitter_raw, "last"):
                        jitter_raw = getattr(jitter_raw, "last", 0) or 0
                    stats.audio_jitter_ms = float(jitter_raw or 0) / 1000.0
                    stats.stats_error = False
                    last_err = ""
                    break
                except Exception as stat_e:  # noqa: BLE001
                    last_err = str(stat_e)
                    stats.stats_error = True
                    if attempt < 2:
                        import asyncio

                        await asyncio.sleep(0.05)
            if last_err:
                logger.warning(
                    "getStreamStat failed after retries idx=%s media_active=%s: %s",
                    media_idx, stats.media_active, last_err,
                )

            return stats

        except Exception as e:
            logger.error(f"get_stats error: {e}")
            return MediaStats(media_active=False)

    async def check_availability(self) -> bool:
        """
        检测 RTP 是否正常收发。

        Returns:
            True 如果媒体可用
        """
        try:
            stats = await self.get_stats()
            return (
                stats.audio_rx_packets > 0
                and stats.audio_tx_packets > 0
                and stats.audio_loss_rate < 0.3
            )
        except Exception as e:
            logger.error(f"check_availability error: {e}")
            return False

    async def play_audio_file(self, path: str) -> None:
        """
        播放音频文件。

        Args:
            path: WAV 文件路径

        Raises:
            RuntimeError: 文件不存在或格式错误
        """
        if not os.path.exists(path):
            raise RuntimeError(f"Audio file not found: {path}")

        if not path.lower().endswith('.wav'):
            raise RuntimeError(f"Only WAV files supported: {path}")

        if self._endpoint.mock_mode:
            self._ensure_mock_behavior_allowed()
            logger.info(f"[MOCK] Playing audio: {path}")
            return

        # 真实模式
        try:
            # pjsua2 的 AudioMedia.playWav
            # 需要通过 audDevManager 获取 AudioMedia
            await self._endpoint.run_in_pjsip_thread(
                self._play_wav_real, path
            )
            logger.info(f"Playing audio: {path}")
        except Exception as e:
            logger.error(f"play_audio_file error: {e}")
            raise RuntimeError(f"Failed to play audio: {e}") from e

    def _play_wav_real(self, path: str):
        """真实模式播放 WAV（在 PJSIP 线程中执行）"""
        # pjsua2 播放 WAV 需要 AudPlayer
        # 这是一个简化实现，实际需要更复杂的媒体端口连接
        pjsua2.Endpoint.instance()
        player = pjsua2.AudioMediaPlayer()
        player.createPlayer(path)
        # 连接到呼叫的音频媒体
        call_media = self._call.pjsip_call.getAudioMedia(-1)
        player.startTransmit(call_media)

    async def play_dtmf_tone(self, digit: str, duration_ms: int = 200) -> bool:
        """
        播放 DTMF 音调（用于 INBAND 模式）。

        使用 pjsua2 ToneGenerator 生成 DTMF 双音并桥接到呼叫音频媒体。
        duration_ms 控制音持续时间（毫秒）。

        Args:
            digit: 单个 DTMF 字符（0-9, *, #, A-D）
            duration_ms: 持续时间（毫秒）

        Returns:
            True 播放成功，False 播放失败（失败时 logger.warning）

        Raises:
            ValueError: digit 为非法 DTMF 字符
        """
        # 校验 digit 合法性
        if not digit or len(digit) != 1 or digit.upper() not in "0123456789*#ABCD":
            raise ValueError(
                f"Invalid DTMF digit: {digit!r}. "
                f"Allowed: 0-9, *, #, A-D"
            )

        if self._endpoint.mock_mode:
            self._ensure_mock_behavior_allowed()
            logger.info(f"[MOCK] Playing DTMF tone: {digit} for {duration_ms}ms")
            return True

        # 真实模式: 通过 pjsua2 ToneGenerator
        try:
            ok = await self._endpoint.run_in_pjsip_thread(
                self._play_tone_real, digit, duration_ms
            )
            return bool(ok)
        except Exception as e:
            logger.warning(f"play_dtmf_tone failed for digit {digit!r}: {e}")
            return False

    def _play_tone_real(self, digit: str, duration_ms: int) -> bool:
        """真实模式播放 DTMF 音调（在 PJSIP 线程内同步执行）。"""
        ok = _play_tone_on_call(
            self._call.pjsip_call, digit.upper(), duration_ms, "play_dtmf_tone"
        )
        if ok:
            logger.info(f"Playing DTMF tone {digit} for {duration_ms}ms (real mode)")
        return ok

    async def start_video(self) -> bool:
        """
        启动视频（F105）。

        成功要求 Endpoint 配置启用视频，并且激活后重新读取到视频媒体
        ``PJSUA_CALL_MEDIA_ACTIVE``。SDP 中存在视频媒体本身不代表流可用。

        Returns:
            True 真实视频媒体已激活；False 激活或验证失败。
            明确启用的 unit-test mock 可返回合成 True。

        Raises:
            DependencyUnavailableError: endpoint 未配置 has_video，或真实模式缺少 pjsua2。
            RuntimeError: 无活动呼叫。
        """
        if not getattr(self._endpoint, "has_video", False):
            raise DependencyUnavailableError(
                "Video support is not configured: EndpointConfig.has_video must be True"
            )

        if self._endpoint.mock_mode:
            self._ensure_mock_behavior_allowed()
            logger.info("[MOCK] Video started (synthetic unit-test result)")
            return True

        if not _HAS_PJSUA2 or pjsua2 is None:
            raise DependencyUnavailableError(
                "Video support requires the real pjsua2 dependency"
            )

        pjsip_call = self._call.pjsip_call
        if pjsip_call is None:
            raise RuntimeError("No active call")

        try:
            info = await self._endpoint.run_in_pjsip_thread(pjsip_call.getInfo)
        except Exception as e:
            logger.warning(f"start_video: failed to inspect call media: {e}")
            return False

        video_media = [
            media
            for media in (getattr(info, "media", None) or [])
            if getattr(media, "type", None) == pjsua2.PJSIP_MEDIA_TYPE_VIDEO
        ]
        if not video_media:
            logger.warning("start_video: no video media in call SDP")
            return False

        if not hasattr(pjsip_call, "vidConfirmStreamActive"):
            logger.warning(
                "start_video: pjsua2 has no vidConfirmStreamActive method; "
                "cannot verify a real active video stream"
            )
            return False

        try:
            await self._endpoint.run_in_pjsip_thread(
                pjsip_call.vidConfirmStreamActive
            )
        except Exception as e:
            logger.warning(f"start_video: vidConfirmStreamActive failed: {e}")
            return False

        # 激活调用返回不代表媒体已经 ACTIVE，必须重新读取真实媒体状态。
        try:
            active_info = await self._endpoint.run_in_pjsip_thread(pjsip_call.getInfo)
        except Exception as e:
            logger.warning(f"start_video: failed to verify active video media: {e}")
            return False

        video_media_active = any(
            getattr(media, "type", None) == pjsua2.PJSIP_MEDIA_TYPE_VIDEO
            and getattr(media, "status", None) == pjsua2.PJSUA_CALL_MEDIA_ACTIVE
            for media in (getattr(active_info, "media", None) or [])
        )
        if not video_media_active:
            logger.warning("start_video: video media is not ACTIVE after confirmation")
            return False

        # 创建 VideoWindow（headless 服务器仅持有引用，不渲染）。
        # getInfo/create 均经 PJSIP 线程，避免跨线程访问 SWIG 对象。
        if hasattr(pjsua2, "VideoWindow"):
            try:
                self._video_window = await self._endpoint.run_in_pjsip_thread(
                    lambda: pjsua2.VideoWindow(active_info.vidWin[0].winId)
                )
            except Exception as e:
                logger.debug(f"VideoWindow not created (headless): {e}")
                self._video_window = None

        logger.info(f"Video started with verified ACTIVE media for call {self._call.call_id}")
        return True

    async def stop_video(self) -> bool:
        """停止视频（F105）。

        调用 setVideoStream 关闭视频流（pjsua2 有此方法则调用）。

        Returns:
            True 视频流已停止，False 关闭失败
        """
        if self._endpoint.mock_mode:
            self._ensure_mock_behavior_allowed()
            logger.info("[MOCK] Video stopped")
            return True

        try:
            pjsip_call = self._call.pjsip_call
            if pjsip_call is None:
                logger.warning("stop_video: no active call")
                return False

            # 调用 setVideoStream 关闭视频流
            if hasattr(pjsip_call, "setVideoStream"):
                try:
                    # pjsua2 CallVidSetStreamParam: PJSUA_CALL_VID_STREAM_DISABLE
                    if _HAS_PJSUA2 and hasattr(pjsua2, "CallVidSetStreamParam"):
                        prm = pjsua2.CallVidSetStreamParam()
                        await self._endpoint.run_in_pjsip_thread(
                            pjsip_call.setVideoStream,
                            pjsua2.PJSUA_CALL_VID_STREAM_DISABLE,
                            prm,
                        )
                    else:
                        await self._endpoint.run_in_pjsip_thread(
                            pjsip_call.setVideoStream,
                            pjsua2.PJSUA_CALL_VID_STREAM_DISABLE,
                        )
                    logger.info(f"Video stream disabled for call {self._call.call_id}")
                except Exception as e:
                    logger.warning(f"setVideoStream failed: {e}")
                    return False
            else:
                logger.warning(
                    "pjsua2 has no setVideoStream method, "
                    "cannot disable video stream"
                )
                return False

            # 释放 VideoWindow
            self._video_window = None
            logger.info(f"Video stopped for call {self._call.call_id}")
            return True
        except Exception as e:
            logger.error(f"stop_video error: {e}")
            return False

    async def get_video_stats(self) -> dict:
        """获取视频流状态统计（F105）。

        headless 服务器以"流激活 + 统计"为主，返回视频流状态、编解码、
        分辨率等。pjsua2 不可用或无视频媒体时返回空 dict。

        Returns:
            dict 包含 active/codec/dir/resolution 等键
        """
        stats: dict = {"active": False}
        if not getattr(self._endpoint, "has_video", False):
            stats["reason"] = "video not configured"
            return stats

        if self._endpoint.mock_mode:
            self._ensure_mock_behavior_allowed()
            return {
                "active": True,
                "codec": "H.264",
                "direction": "sendrecv",
                "resolution": "640x480",
                "mock": True,
            }

        if not _HAS_PJSUA2 or pjsua2 is None:
            logger.warning("get_video_stats: pjsua2 not available")
            return stats

        try:
            pjsip_call = self._call.pjsip_call
            if pjsip_call is None:
                return stats

            info = await self._endpoint.run_in_pjsip_thread(pjsip_call.getInfo)
            video_media = [
                m for m in (info.media or [])
                if m.type == pjsua2.PJSIP_MEDIA_TYPE_VIDEO
            ]
            if not video_media:
                stats["reason"] = "no video media in SDP"
                return stats

            vm = video_media[0]
            stats["active"] = (
                vm.status == pjsua2.PJSUA_CALL_MEDIA_ACTIVE
                if hasattr(vm, "status") else False
            )
            if hasattr(vm, "codec"):
                stats["codec"] = vm.codec
            if hasattr(vm, "dir"):
                stats["direction"] = vm.dir
            if hasattr(vm, "width") and hasattr(vm, "height"):
                stats["resolution"] = f"{vm.width}x{vm.height}"
            stats["video_window_created"] = self._video_window is not None
            return stats
        except Exception as e:
            logger.warning(f"get_video_stats error: {e}")
            return stats

    async def negotiate_t38(self) -> bool:
        """发送 T.38 re-INVITE/SDP 探测，不传输传真数据。

        Returns:
            True 仅表示 re-INVITE/SDP 请求已提交；不表示对端已接受协商，
            更不表示 UDPTL/TIFF 传真已发送。False 表示依赖、呼叫或提交失败。
        """
        if self._endpoint.mock_mode:
            self._ensure_mock_behavior_allowed()
            logger.info("[MOCK] T.38 re-INVITE/SDP probe submitted (no fax data)")
            return True

        if not _HAS_PJSUA2 or pjsua2 is None:
            logger.warning("T.38 SDP probe failed: pjsua2 not available")
            return False

        try:
            pjsip_call = self._call.pjsip_call
            if pjsip_call is None:
                logger.warning("T.38 SDP probe failed: no active pjsua2 call")
                return False

            t38_sdp = self._build_t38_sdp()
            probe_submitted = False

            if hasattr(pjsip_call, "sendRequest"):
                try:
                    tx_opt = pjsua2.SipTxOption()
                    tx_opt.contentType = "application/sdp"
                    tx_opt.msgBody = t38_sdp
                    await self._endpoint.run_in_pjsip_thread(
                        pjsip_call.sendRequest, "INVITE", tx_opt
                    )
                    probe_submitted = True
                    logger.info(
                        "T.38 re-INVITE/SDP probe submitted via sendRequest "
                        f"(call={self._call.call_id})"
                    )
                except Exception as e:
                    logger.warning(
                        f"T.38 re-INVITE via sendRequest failed: {e}; "
                        "falling back to reinvite"
                    )

            if not probe_submitted and hasattr(pjsip_call, "reinvite"):
                try:
                    prm = pjsua2.CallOpParam()
                    tx_opt = pjsua2.SipTxOption()
                    tx_opt.contentType = "application/sdp"
                    tx_opt.msgBody = t38_sdp
                    prm.txOption = tx_opt
                    await self._endpoint.run_in_pjsip_thread(
                        pjsip_call.reinvite, prm
                    )
                    probe_submitted = True
                    logger.info(
                        "T.38 re-INVITE/SDP probe submitted via reinvite "
                        f"(call={self._call.call_id})"
                    )
                except Exception as e:
                    logger.warning(f"T.38 re-INVITE via reinvite failed: {e}")

            if not probe_submitted:
                logger.warning(
                    "T.38 SDP probe failed: no re-INVITE request was submitted "
                    f"(call={self._call.call_id})"
                )
            return probe_submitted
        except Exception as e:
            logger.warning(f"T.38 SDP probe failed: {e}")
            return False

    async def send_t38(self, tiff_file: str = "", *, data: bytes = b"") -> bool:
        """发送真实 T.38 传真数据（F106）。

        UDPTL/TIFF 传输尚未实现。非空数据或非空 TIFF 路径必须明确失败，
        不能把 ``negotiate_t38()`` 的 SDP 探测结果当作传真发送成功。

        Args:
            tiff_file: TIFF 传真文件路径。位置参数传入 bytes/bytearray 时按
                legacy data 参数处理。
            data: keyword-only legacy 传真数据。

        Returns:
            仅当数据为空时返回 ``negotiate_t38()`` 的协商探测结果。

        Raises:
            NotImplementedError: 请求发送任何非空传真数据或 TIFF 文件。
        """
        if isinstance(tiff_file, (bytes, bytearray)):
            data = bytes(tiff_file)
            tiff_file = ""

        if data or tiff_file:
            raise NotImplementedError(
                "T.38 UDPTL/TIFF transmission is not implemented; "
                "use negotiate_t38() for an SDP-only probe"
            )

        return await self.negotiate_t38()

    @staticmethod
    def _build_t38_sdp() -> str:
        """构造 T.38 媒体协商 SDP。

        SDP 中包含 ``m=application udptl t38`` 行及 T.38 属性（a=T38FaxVersion 等）。
        用于 re-INVITE 协商 T.38 传真媒体类型。
        """
        # SDP 模板：m=application <port> udptl t38
        # a=T38FaxVersion / a=T38MaxBitRate / a=T38FaxRateManagement 等
        return (
            "v=0\r\n"
            "o=- 0 0 IN IP4 0.0.0.0\r\n"
            "s=-\r\n"
            "c=IN IP4 0.0.0.0\r\n"
            "t=0 0\r\n"
            "m=application 4000 udptl t38\r\n"
            "a=T38FaxVersion:0\r\n"
            "a=T38MaxBitRate:9600\r\n"
            "a=T38FaxRateManagement:transferredTCF\r\n"
            "a=T38FaxMaxBuffer:262\r\n"
            "a=T38FaxMaxDatagram:72\r\n"
            "a=T38FaxUdpEC:t38UDPRedundancy\r\n"
        )

    def _get_mock_stats(self) -> MediaStats:
        """生成合成的媒体统计数据"""
        SipMedia._mock_rx_counter += 100
        SipMedia._mock_tx_counter += 95

        return MediaStats(
            audio_rx_bytes=SipMedia._mock_rx_counter * 160,
            audio_tx_bytes=SipMedia._mock_tx_counter * 160,
            audio_rx_packets=SipMedia._mock_rx_counter,
            audio_tx_packets=SipMedia._mock_tx_counter,
            audio_loss_rate=0.02,
            audio_jitter_ms=5.0,
            audio_rx_ptime=20,
            video_rx_bytes=0,
            video_tx_bytes=0,
            video_loss_rate=0.0,
            media_active=True,
        )
