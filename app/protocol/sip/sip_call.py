"""
SIP 呼叫控制模块

封装 pjsua2 Call 子类，提供呼出、接听、挂断、保持、取消保持、
盲转、咨询转、重协商。每个 SipCall 对应一个活跃呼叫对话。

依据: ADR-003 M3 Call 控制
需求: F014 注册/注销/呼叫发起/接听/保持/转接/会议
"""

from __future__ import annotations

import asyncio
import enum
import logging
import re
import time
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Optional

from app.protocol.sip.sip_media import MediaStats, SipMedia

if TYPE_CHECKING:
    from app.protocol.sip.sip_account import SipAccount
    from app.protocol.sip.sip_endpoint import SipEndpoint

logger = logging.getLogger(__name__)

# From URI 解析热路径正则（每次来电都会执行），模块级预编译。
_FROM_DISPLAY_NAME_RE = re.compile(r'"([^"]*)"')
_FROM_URI_NUMBER_RE = re.compile(r'<\s*sip:([^@>;]+)@', re.IGNORECASE)
_FROM_SIP_NUMBER_RE = re.compile(r'\bsip:([^@>;]+)@', re.IGNORECASE)
_FROM_BARE_NUMBER_RE = re.compile(r'([^<>\s@;]+)@')

# pjsua2 可选依赖
_HAS_PJSUA2 = False
try:
    import pjsua2
    _HAS_PJSUA2 = True
except ImportError:
    pjsua2 = None  # type: ignore


class CallState(str, enum.Enum):
    """呼叫状态机（基于 PJSIP pjsip_inv_state）"""
    NULL = "null"
    CALLING = "calling"
    INCOMING = "incoming"
    EARLY = "early"
    CONNECTING = "connecting"
    CONFIRMED = "confirmed"
    DISCONNECTED = "disconnected"
    HOLD = "hold"
    ERROR = "error"


# --- PJSIP inv_state 映射 ---
_INV_STATE_MAP = {}
if _HAS_PJSUA2:
    _INV_STATE_MAP = {
        pjsua2.PJSIP_INV_STATE_NULL: CallState.NULL,
        pjsua2.PJSIP_INV_STATE_CALLING: CallState.CALLING,
        pjsua2.PJSIP_INV_STATE_INCOMING: CallState.INCOMING,
        pjsua2.PJSIP_INV_STATE_EARLY: CallState.EARLY,
        pjsua2.PJSIP_INV_STATE_CONNECTING: CallState.CONNECTING,
        pjsua2.PJSIP_INV_STATE_CONFIRMED: CallState.CONFIRMED,
        pjsua2.PJSIP_INV_STATE_DISCONNECTED: CallState.DISCONNECTED,
    }


@dataclass
class CallConfig:
    """呼叫配置"""
    call_id: str
    from_ua: str
    to_uri: str
    max_duration_seconds: int = 0  # 0 = 不限制
    media_config: object | None = None  # 来自 M6 MediaConfig


# --- pjsua2 Call 子类 ---
_PjsipCallBase = None
if _HAS_PJSUA2:
    _PjsipCallBase = pjsua2.Call


class _PjsipCall(_PjsipCallBase if _PjsipCallBase else object):
    """
    pjsua2 Call 子类，转发回调到 SipCall。

    仅在 pjsua2 可用时定义。
    """

    def __init__(self, owner: SipCall, account, call_id: int = -1):
        if _PjsipCallBase is not None:
            super().__init__(account, call_id)
        self._owner = owner
        # 永生注册：禁止 GC 在任意线程析构 pjsua2 Call 代理（本 __del__ 的
        # thisown=0 只是防御 SWIG 自动析构；GC 本身不碰才是治本）
        from app.protocol.sip.sip_endpoint import pjsua2_keepalive

        pjsua2_keepalive(self)

    def __del__(self):
        """防止 GC 在非 pjsip 线程析构 pjsua2 Call 对象

        pjsua2 Call 的 C++ 析构函数会调用 pjlib 函数（如
        pjsua_call_set_user_data），必须在已注册线程中执行，否则触发
        `os_core_unix.c:975` / `pjsua_call.c:2739` 断言 → abort。
        通过设置 thisown=0 阻止 SWIG 自动调用 C++ 析构函数；
        真正的释放由 SipCall._cleanup 在 pjsip 线程上确定性完成。
        """
        try:
            self.thisown = 0
        except Exception:
            pass

    def onCallState(self, prm):
        """呼叫状态变化回调"""
        self._owner._handle_call_state(prm)

    def onCallTsxState(self, prm):
        """事务状态变化回调（捕获 100/180/183/200/486/404/487 等中间响应）"""
        self._owner._handle_tsx_state(prm)

    def onCallMediaState(self, prm):
        """媒体状态变化回调"""
        self._owner._handle_media_state(prm)

    def onCallTransferStatus(self, prm):
        """转接状态回调"""
        self._owner._handle_transfer_status(prm)

    def onCallReplaceRequest(self, prm):
        """呼叫替换请求（用于咨询转）"""
        logger.info(f"Call {self._owner.call_id} replace request received")


class SipCall:
    """
    SIP 呼叫控制器。

    封装单个呼叫的完整生命周期：呼出/接听/挂断/保持/转接/重协商。
    状态变化通过回调通知外部（M7 SipEventBridge）。

    依据: ADR-003 M3 Call 控制
    """

    def __init__(
        self,
        ua_id: str,
        call_id: str,
        endpoint: SipEndpoint,
        account: SipAccount,
    ):
        self._ua_id = ua_id
        self._call_id = call_id
        self._endpoint = endpoint
        self._account = account
        self._state = CallState.NULL
        self._signal_events: list[dict] = []
        self._dtmf_digits: list[str] = []
        self._pjsip_call: _PjsipCall | None = None
        self._callbacks: dict[str, list[Callable]] = {}
        self._start_time: float | None = None
        self._target: str = ""
        # BUG-A2 修复：M6 SipMedia 实例（呼叫建立后实例化）
        self._sip_media: Optional[SipMedia] = None
        # F201 来电显示：从 From 头部解析得到的 caller_id
        self._caller_id: dict = {"name": "", "number": "", "anonymous": True}
        # OCR-SIP-H2 修复：存储 loop 引用
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None

    def _record_dtmf(self, digit: str) -> None:
        """记录 pjsua2 收到的 RFC2833/INFO DTMF，供验证器判定收号。"""
        digit = str(digit or "")
        if not digit:
            return
        self._dtmf_digits.append(digit)
        self._signal_events.append(
            {"state": "dtmf", "digit": digit, "timestamp": time.monotonic()}
        )
        logger.info(f"DTMF received on {self._ua_id}/{self._call_id}: {digit}")

    @property
    def ua_id(self) -> str:
        return self._ua_id

    @property
    def call_id(self) -> str:
        return self._call_id

    def _get_loop(self) -> asyncio.AbstractEventLoop | None:
        """获取事件循环（避免弃用的 asyncio.get_event_loop()）"""
        from app.protocol.sip.sip_endpoint import resolve_loop
        return resolve_loop(self)

    @property
    def state(self) -> CallState:
        """当前呼叫状态"""
        return self._state

    @property
    def duration(self) -> float:
        """呼叫持续时间（秒），未建立返回 0"""
        if self._start_time is None:
            return 0.0
        return time.monotonic() - self._start_time

    @property
    def target(self) -> str:
        """呼叫目标 URI"""
        return self._target

    @property
    def pjsip_call(self):
        """底层 pjsua2 Call 对象（真实模式）"""
        return self._pjsip_call

    @property
    def caller_id(self) -> dict:
        """F201 来电显示信息：{name, number, anonymous}"""
        return dict(self._caller_id)

    def update_caller_id(self) -> dict:
        """F201 来电显示：从 pjsua2 CallInfo 解析 From 头部，提取 display_name 和 number。

        在 onIncomingCall 回调路径中调用（由 SipUserAgent._on_incoming_call 触发），
        将解析结果缓存到 ``self._caller_id`` 并通过 ``caller_id`` 事件回调发布。

        Returns:
            {"name": str, "number": str, "anonymous": bool}

        解析规则：
        - display_name 取 From 头部引号内的内容（如 ``"张三"``）
        - number 取 ``<sip:number@host>`` 中 user 部分
        - anonymous 判定：number 为空、URI 含 ``anonymous`` 字样、或 display_name 为
          ``Anonymous``/``anonymous``
        """
        if self._pjsip_call is None or self._endpoint.mock_mode:
            # mock 模式或无 pjsip_call：保留默认空 caller_id
            return dict(self._caller_id)

        try:
            info = self._pjsip_call.getInfo()
            remote_uri = getattr(info, "remoteUri", "") or ""
            self._caller_id = self._parse_from_uri(remote_uri)
        except Exception as e:
            logger.warning(
                f"Call {self._call_id} update_caller_id parse failed: {e}"
            )
            self._caller_id = {"name": "", "number": "", "anonymous": True}

        # 发布 caller_id 事件
        data = {
            "ua_id": self._ua_id,
            "call_id": self._call_id,
            "caller_id": dict(self._caller_id),
        }
        self._emit("caller_id", data)
        logger.info(
            f"Call {self._call_id} caller_id: {self._caller_id}"
        )
        return dict(self._caller_id)

    @staticmethod
    def _parse_from_uri(uri: str) -> dict:
        """解析 SIP From URI，提取 display_name / number / anonymous 标志。

        支持以下格式：
        - ``"Display Name" <sip:number@host;params>``
        - ``Display Name <sip:number@host>``
        - ``<sip:number@host>``
        - ``sip:number@host``
        - ``number@host``

        Returns:
            {"name": str, "number": str, "anonymous": bool}
        """
        if not uri:
            return {"name": "", "number": "", "anonymous": True}

        display_name = ""
        number = ""

        # 1. 提取 display_name：优先取双引号内的内容，否则取 '<' 之前的非空文本
        if '"' in uri:
            m = _FROM_DISPLAY_NAME_RE.search(uri)
            if m:
                display_name = m.group(1).strip()
        elif "<" in uri:
            prefix = uri.split("<", 1)[0].strip()
            if prefix:
                display_name = prefix

        # 2. 提取 number：先匹配 <sip:NUMBER@...>，再回退到 sip:NUMBER@ 或 NUMBER@
        m = _FROM_URI_NUMBER_RE.search(uri)
        if not m:
            m = _FROM_SIP_NUMBER_RE.search(uri)
        if not m:
            m = _FROM_BARE_NUMBER_RE.search(uri)
        if m:
            number = m.group(1).strip()

        # 3. anonymous 判定
        anonymous = (
            not number
            or "anonymous" in uri.lower()
            or display_name.lower() == "anonymous"
        )

        return {"name": display_name, "number": number, "anonymous": anonymous}

    def _get_or_create_sip_media(self) -> SipMedia:
        """获取或创建 SipMedia 实例（BUG-A2 修复：M6 接入）

        在呼叫已建立（CONFIRMED）或 _pjsip_call 已就绪时实例化 SipMedia，
        委托 RTP 统计、媒体可用性检测、音频播放等功能给 M6 模块。
        """
        if self._sip_media is None:
            self._sip_media = SipMedia(call=self, endpoint=self._endpoint)
        return self._sip_media

    async def get_media_stats(self) -> MediaStats:
        """获取媒体统计（F017 路径，委托给 SipMedia）

        Returns:
            MediaStats；呼叫未建立时返回 media_active=False 的空统计
        """
        if self._state not in (CallState.CONFIRMED, CallState.HOLD, CallState.EARLY, CallState.CONNECTING):
            return MediaStats(media_active=False)
        media = self._get_or_create_sip_media()
        return await media.get_stats()

    async def check_media_availability(self) -> bool:
        """检测 RTP 是否正常收发（F015 路径，委托给 SipMedia）

        Returns:
            True 如果媒体可用
        """
        if self._state not in (CallState.CONFIRMED, CallState.HOLD, CallState.EARLY, CallState.CONNECTING):
            return False
        media = self._get_or_create_sip_media()
        return await media.check_availability()

    async def play_audio_file(self, path: str) -> None:
        """播放音频文件（委托给 SipMedia）"""
        media = self._get_or_create_sip_media()
        await media.play_audio_file(path)

    @property
    def signal_events(self) -> list[dict]:
        """SIP 信令事件序列（状态码+状态变化，供验证器使用）"""
        return self._signal_events

    def on_state_change(self, callback: Callable[[CallState, dict], None]) -> None:
        """注册状态变化回调"""
        self._callbacks.setdefault("state_change", []).append(callback)

    def on_media_state_change(self, callback: Callable[[dict], None]) -> None:
        """注册媒体状态变化回调"""
        self._callbacks.setdefault("media_state_change", []).append(callback)

    def _emit(self, event: str, data: dict) -> None:
        """触发事件回调"""
        for cb in self._callbacks.get(event, []):
            try:
                cb(data)
            except Exception as e:
                logger.error(f"Call {self._call_id} callback error: {event} - {e}")

    def _set_state(self, new_state: CallState, data: dict | None = None) -> None:
        """内部状态转换 + 触发回调"""
        old_state = self._state
        self._state = new_state
        payload = {
            "ua_id": self._ua_id,
            "call_id": self._call_id,
            "old_state": old_state.value,
            "new_state": new_state.value,
            "target": self._target,
            **(data or {}),
        }
        # FIX: 必须先记录信令事件，再触发 _emit 回调。
        # 否则 DISCONNECTED 状态下 _emit 会立即 pop call 并复制 signal_events
        # 到 _completed_signal_events，但此时 DISCONNECTED 事件尚未写入，
        # 导致 BYE 轨迹丢失（TC-SUP-025/027/028 SIP 信令不完整）
        self._signal_events.append({
            "state": new_state.value,
            "old_state": old_state.value,
            "sip_code": (data or {}).get("sip_code"),
            "target": self._target,
            "timestamp": time.monotonic(),
        })
        logger.info(
            f"Call {self._call_id} state: {old_state.value} -> {new_state.value}"
            f" (sip_code={data.get('sip_code') if data else None}, "
            f"reason={data.get('last_reason') if data else None})"
        )
        self._emit("state_change", payload)

    async def _invoke(self, method: str, *args) -> None:
        """构造 CallOpParam 并在 PJSIP 线程调用底层 Call 方法；异常记录后原样抛出。"""
        from pjsua2 import CallOpParam
        try:
            await self._endpoint.run_in_pjsip_thread(
                getattr(self._pjsip_call, method), *args, CallOpParam()
            )
        except Exception as e:
            logger.error(f"Call {self._call_id} {method} error: {e}")
            raise

    # --- 核心呼叫控制方法 ---

    async def make_call(self, to_uri: str) -> str:
        """
        发起呼叫。

        Args:
            to_uri: 被叫 URI（如 "sip:633001@198.51.100.1:5060"）

        Returns:
            call_id

        Raises:
            RuntimeError: 账号未注册或呼叫失败
            ValueError: to_uri 为空
        """
        if not to_uri:
            raise ValueError("to_uri cannot be empty")

        if not self._account.is_registered:
            raise RuntimeError(
                f"UA {self._ua_id} not registered, cannot make call"
            )

        self._target = to_uri

        if self._endpoint.mock_mode:
            # Mock 模式: 合成状态转换
            self._call_id = self._call_id or uuid.uuid4().hex[:8]
            self._set_state(CallState.CALLING, {"to_uri": to_uri})
            # 模拟异步延迟后进入 EARLY
            loop = self._get_loop()
            loop.call_soon(lambda: self._set_state(CallState.EARLY, {"to_uri": to_uri}))
            return self._call_id

        # 真实模式: 通过 pjsua2 发起呼叫
        try:
            from pjsua2 import CallOpParam

            pjsua_account = self._account.pjsua_account
            if pjsua_account is None:
                raise RuntimeError("Account not initialized")

            self._pjsip_call = _PjsipCall(self, pjsua_account, -1)
            # 只建音频流：默认 textCount=1 会为每条腿额外建文本流并占用
            # pjlib 64 槽 ioqueue 句柄，多路并发呼叫会触发 select ioqueue
            # free_list 耗尽断言崩溃（2026-12-19 真机并发复现）。
            call_prm = CallOpParam(True)
            call_prm.opt.textCount = 0
            call_prm.opt.videoCount = 0

            await self._endpoint.run_in_pjsip_thread(
                self._pjsip_call.makeCall, to_uri, call_prm
            )

            self._call_id = str(id(self._pjsip_call))
            self._set_state(CallState.CALLING, {"to_uri": to_uri})
            return self._call_id

        except Exception as e:
            self._set_state(CallState.ERROR, {"error": str(e)})
            raise RuntimeError(f"make_call failed: {e}") from e

    async def answer(self, code: int = 200) -> None:
        """
        接听来电。

        Args:
            code: SIP 响应码（默认 200）
        """
        if self._state not in (CallState.INCOMING, CallState.EARLY, CallState.CALLING):
            logger.warning(
                f"Call {self._call_id} answer() ignored: state={self._state.value}"
            )
            return

        if self._endpoint.mock_mode:
            self._set_state(CallState.CONNECTING)
            self._set_state(CallState.CONFIRMED)
            self._start_time = time.monotonic()
            return

        # 真实模式
        try:
            from pjsua2 import CallOpParam
            prm = CallOpParam(True)
            prm.statusCode = code
            prm.opt.textCount = 0
            prm.opt.videoCount = 0

            await self._endpoint.run_in_pjsip_thread(
                self._pjsip_call.answer, prm
            )
        except Exception as e:
            logger.error(f"Call {self._call_id} answer error: {e}")
            # OCR-SIP-M1 修复：answer() 失败时设置 ERROR 状态（与 make_call 一致）
            self._set_state(CallState.ERROR, {"error": str(e)})
            raise

    async def hangup(self, code: int = 200, reason: str = "") -> None:
        """
        挂断呼叫。

        Args:
            code: SIP 响应码（默认 200）
            reason: 原因短语

        任何状态都可调用，已 DISCONNECTED 时幂等返回。
        """
        if self._state == CallState.DISCONNECTED:
            return

        if self._endpoint.mock_mode:
            self._set_state(CallState.DISCONNECTED, {"code": code, "reason": reason})
            self._cleanup()
            return

        # 真实模式
        try:
            from pjsua2 import CallOpParam
            prm = CallOpParam()
            prm.statusCode = code
            if reason:
                prm.reason = reason

            if self._pjsip_call:
                await self._endpoint.run_in_pjsip_thread(
                    self._pjsip_call.hangup, prm
                )
        except Exception as e:
            logger.error(f"Call {self._call_id} hangup error: {e}")
        finally:
            self._set_state(CallState.DISCONNECTED, {"code": code, "reason": reason})
            self._cleanup()

    async def hold(self) -> None:
        """
        保持呼叫。

        仅在 CONFIRMED 状态有效。
        """
        if self._state != CallState.CONFIRMED:
            logger.warning(
                f"Call {self._call_id} hold() ignored: state={self._state.value}"
            )
            return

        if self._endpoint.mock_mode:
            self._set_state(CallState.HOLD)
            return

        # 真实模式
        await self._invoke("setHold")
        self._set_state(CallState.HOLD)

    async def unhold(self) -> None:
        """
        取消保持。

        仅在 HOLD 状态有效。
        """
        if self._state != CallState.HOLD:
            logger.warning(
                f"Call {self._call_id} unhold() ignored: state={self._state.value}"
            )
            return

        if self._endpoint.mock_mode:
            self._set_state(CallState.CONFIRMED)
            return

        # 真实模式: reinvite 取消保持
        await self._invoke("reinvite")
        self._set_state(CallState.CONFIRMED)

    async def transfer(self, target: str) -> None:
        """
        盲转。

        Args:
            target: 转接目标 URI

        Raises:
            ValueError: target 为空
        """
        if not target:
            raise ValueError("transfer target cannot be empty")

        if self._endpoint.mock_mode:
            self._set_state(CallState.DISCONNECTED, {"transfer_target": target})
            self._cleanup()
            return

        # 真实模式（pjsua2 2.x 没有 xferBlind；盲转 API 是 Call.xfer(dest_uri, prm)）
        await self._invoke("xfer", target)
        self._set_state(CallState.DISCONNECTED, {"transfer_target": target})
        self._cleanup()

    async def attended_transfer(self, other_call: SipCall) -> None:
        """
        咨询转。

        Args:
            other_call: 另一个 SipCall 实例（咨询通话）

        Raises:
            ValueError: other_call 为 None
        """
        if other_call is None:
            raise ValueError("other_call cannot be None")

        if self._endpoint.mock_mode:
            self._set_state(CallState.DISCONNECTED, {
                "transfer_type": "attended",
                "other_call_id": other_call.call_id,
            })
            self._cleanup()
            return

        # 真实模式
        if other_call.pjsip_call is None:
            raise RuntimeError("Other call has no pjsua2 call object")
        await self._invoke("xferReplaces", other_call.pjsip_call)
        self._set_state(CallState.DISCONNECTED, {
            "transfer_type": "attended",
            "other_call_id": other_call.call_id,
        })
        self._cleanup()

    async def reinvite(self, sdp: str | None = None) -> None:
        """
        发送 re-INVITE 用于媒体重协商。

        Args:
            sdp: 可选 SDP，None 时使用默认

        仅在 CONFIRMED/HOLD 状态有效。
        """
        if self._state not in (CallState.CONFIRMED, CallState.HOLD):
            logger.warning(
                f"Call {self._call_id} reinvite() ignored: state={self._state.value}"
            )
            return

        if self._endpoint.mock_mode:
            self._set_state(CallState.CONFIRMED, {"reinvite": True})
            return

        # 真实模式
        await self._invoke("reinvite")
        self._set_state(CallState.CONFIRMED, {"reinvite": True})

    # --- PJSIP 回调处理 ---

    def _bridge(self, fn, *args) -> None:
        """线程安全地桥接 pjsua2 回调到 asyncio 循环。

        若当前无可用事件循环（例如 SipManager 进程未绑定 loop，或回调
        触发时已无 running loop），则直接同步执行 fn，避免
        'NoneType' object has no attribute 'call_soon_threadsafe'。

        BUG-A10 修复：退化路径（loop 不可用）添加 logger.warning，
        记录 call_id/ua_id/降级原因；若降级后 fn 执行失败记录 logger.error。
        """
        try:
            loop = self._get_loop()
            if loop is not None and not loop.is_closed():
                loop.call_soon_threadsafe(fn, *args)
            else:
                # BUG-A10 修复：loop 不可用，退化为同步执行并记录告警
                logger.warning(
                    f"Call bridging degraded: asyncio loop unavailable "
                    f"(loop={loop}, closed={loop.is_closed() if loop is not None else 'N/A'}), "
                    f"falling back to synchronous execution "
                    f"(call_id={self._call_id}, ua_id={self._ua_id})"
                )
                try:
                    fn(*args)
                except Exception as e:
                    logger.error(
                        f"Call bridging degraded and failed: {e} "
                        f"(call_id={self._call_id}, ua_id={self._ua_id})"
                    )
        except (RuntimeError, AttributeError) as e:
            # BUG-A10 修复：loop 不可用，退化为同步执行并记录告警
            logger.warning(
                f"Call bridging degraded: {type(e).__name__}: {e}, "
                f"falling back to synchronous execution "
                f"(call_id={self._call_id}, ua_id={self._ua_id})"
            )
            try:
                fn(*args)
            except Exception as e2:
                logger.error(
                    f"Call bridging degraded and failed: {e2} "
                    f"(call_id={self._call_id}, ua_id={self._ua_id})"
                )

    def _handle_call_state(self, prm) -> None:
        """
        处理呼叫状态变化（PJSIP 线程回调）。

        映射 PJSIP inv_state 到 CallState 枚举。
        通过 loop.call_soon_threadsafe 桥接到 asyncio。
        """
        # 存活守卫（INFRA-002）：Endpoint 已停止或当前线程未向 pjlib 注册时，
        # 不再触碰 pjsua2 C++ 对象，避免 unknown-thread 断言崩溃。
        if not self._is_endpoint_alive():
            logger.debug(f"Call {self._call_id} _handle_call_state skipped: endpoint not alive")
            return
        try:
            info = self._pjsip_call.getInfo()
            pj_state = info.state
            new_state = _INV_STATE_MAP.get(pj_state, CallState.ERROR)

            # CONFIRMED 时记录开始时间
            if new_state == CallState.CONFIRMED and self._start_time is None:
                self._start_time = time.monotonic()

            # 桥接到 asyncio
            self._bridge(
                self._set_state, new_state,
                {"sip_code": info.lastStatusCode, "last_reason": info.lastReason}
            )

            # DISCONNECTED 时清理
            if new_state == CallState.DISCONNECTED:
                self._bridge(self._cleanup)

        except Exception as e:
            logger.error(f"Call {self._call_id} _handle_call_state error: {e}")
            # OCR-SIP-M4 修复：异常时强制 DISCONNECTED 状态
            self._bridge(self._set_state, CallState.DISCONNECTED, {"error": str(e)})

    def _is_endpoint_alive(self) -> bool:
        """Endpoint 是否仍处于 RUNNING（INFRA-002 守卫，详见 sip_endpoint）。"""
        from app.protocol.sip.sip_endpoint import endpoint_is_alive
        return endpoint_is_alive(self._endpoint)

    def _handle_tsx_state(self, prm) -> None:
        """处理 SIP 事务状态变化（PJSIP 线程回调）。

        捕获 INVITE 事务过程中的中间响应（100 Trying / 180 Ringing /
        183 Session Progress / 200 OK / 486 Busy / 404 Not Found / 487 /
        CANCEL 等），补充 onCallState 仅记录 inv_state 边界的不足，
        使 SipSignalVerifier 能看到完整信令序列。
        """
        if not self._is_endpoint_alive():
            logger.debug(f"Call {self._call_id} _handle_tsx_state skipped: endpoint not alive")
            return
        try:
            tsx_event = getattr(prm, "e", None)
            if tsx_event is None:
                return
            tsx = getattr(tsx_event, "tsx", None)
            if tsx is None:
                return

            method = getattr(tsx, "method", "") or ""
            status_code = getattr(tsx, "statusCode", 0) or 0
            # pjsua2 SipTransaction.role 为 int: 0=UAC(主叫侧) 1=UAS(被叫侧)
            role_int = getattr(tsx, "role", 0) or 0
            role_val = "UAC" if role_int == 0 else "UAS"

            # 仅记录有意义的事务：INVITE 相关且带状态码（响应），
            # 或 CANCEL/BYE 等方法的请求侧。
            if not method:
                return
            # 记录带状态码的响应（>=100），以及 CANCEL/BYE 请求
            if status_code >= 100 or method.upper() in ("CANCEL", "BYE", "ACK"):
                self._signal_events.append({
                    "state": "tsx",
                    "sip_method": method.upper(),
                    "sip_code": status_code,
                    "role": role_val,
                    "target": self._target,
                    "timestamp": time.monotonic(),
                })
                logger.debug(
                    f"Call {self._call_id} tsx: {method} {status_code} "
                    f"(role={role_val})"
                )
        except Exception as e:
            logger.debug(f"Call {self._call_id} _handle_tsx_state error: {e}")

    def _handle_media_state(self, prm) -> None:
        """
        处理媒体状态变化（PJSIP 线程回调）。

        BUG-A2 修复：通过 M6 SipMedia 模块获取统计信息，
        并触发 media_state_change 回调（供 M7 SipEventBridge 监听）。
        pjsua2 2.17 API: CallInfo.media 是 CallMediaInfoVector，
        每个元素含 .status（PJSUA_CALL_MEDIA_ACTIVE 等）。
        """
        if not self._is_endpoint_alive():
            logger.debug(f"Call {self._call_id} _handle_media_state skipped: endpoint not alive")
            return
        try:
            info = self._pjsip_call.getInfo()
            # pjsua2 2.17: 媒体状态在 info.media 向量中，逐个检查是否 ACTIVE
            media_active = False
            try:
                media_vec = getattr(info, "media", None)
                if media_vec is not None:
                    for mi in media_vec:
                        if getattr(mi, "status", None) == pjsua2.PJSUA_CALL_MEDIA_ACTIVE:
                            media_active = True
                            break
                else:
                    # 兼容旧 API（已不存在于 2.17）
                    media_active = info.mediaStatus == pjsua2.PJSUA_CALL_MEDIA_ACTIVE
            except Exception:
                media_active = False

            data = {
                "ua_id": self._ua_id,
                "call_id": self._call_id,
                "media_active": media_active,
            }

            # BUG-A2 修复：实例化 SipMedia（首次媒体状态回调时建立），
            # 后续 get_media_stats / check_media_availability / play_audio_file
            # 均通过 _sip_media 走 M6 路径
            try:
                self._get_or_create_sip_media()
            except Exception as media_err:
                logger.debug(f"Call {self._call_id} SipMedia init deferred: {media_err}")

            self._bridge(self._emit, "media_state_change", data)

        except Exception as e:
            logger.error(f"Call {self._call_id} _handle_media_state error: {e}")

    def _handle_transfer_status(self, prm) -> None:
        """处理转接状态（PJSIP 线程回调）"""
        try:
            data = {
                "ua_id": self._ua_id,
                "call_id": self._call_id,
                "status_code": prm.statusCode,
                "reason": prm.reason if hasattr(prm, 'reason') else "",
            }

            self._bridge(self._emit, "transfer_status", data)

        except Exception as e:
            logger.error(f"Call {self._call_id} _handle_transfer_status error: {e}")

    def _cleanup(self) -> None:
        """清理呼叫资源

        显式释放底层 pjsua2 Call 的 C++ 对象并置 thisown=0，
        避免 Python GC 在 asyncio 事件循环线程（pjlib 未知线程）上
        析构时触发线程断言崩溃（INFRA-002：pjsua_call.c:2739 call_id>=0）。

        线程安全策略：
        - 当前线程若已是向 pjlib 注册的 pjsip 线程 → 直接在本线程释放。
        - 当前线程未注册（通常是 asyncio 事件循环线程）→ 仅置 thisown=0，
          真正的 C++ 析构交由 pjsip 线程上的后续操作或进程退出时处理，
          绝不在此线程调用 pjlib 析构。
        """
        call = self._pjsip_call
        self._pjsip_call = None
        if call is None or self._endpoint is None or self._endpoint.mock_mode:
            return
        # 无论何种线程，先置 thisown=0 阻止 SWIG 自动析构（GC 安全）
        try:
            call.thisown = 0
        except Exception:
            pass
        # 仅在已注册的 pjsip 线程上执行 C++ 析构，避免 unknown-thread 断言
        from app.protocol.sip.sip_endpoint import _is_registered_pjsip_thread
        if _is_registered_pjsip_thread():
            try:
                del call
            except Exception as e:
                logger.error(f"Call {self._call_id} pjsip cleanup error: {e}")
