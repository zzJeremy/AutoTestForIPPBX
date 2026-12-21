"""
SIP 用户代理
通过 pjsua2 SWIG 绑定与 PJSIP 交互

重构说明 (ADR-003 M1/M2):
- Endpoint 生命周期委托给 SipEndpoint 单例
- register/unregister 委托给 SipAccount
- call/dtmf/media 相关方法保持不变（Sprint B 处理）
"""

import asyncio
import logging
import uuid
from collections import defaultdict
from dataclasses import dataclass
from typing import Callable, Optional

from app.core.errors import DependencyUnavailableError
from app.protocol.sip.sip_account import AccountConfig, AccountState, SipAccount
from app.protocol.sip.sip_call import CallState, SipCall
from app.protocol.sip.sip_dtmf import DtmfMode, SipDtmf
from app.protocol.sip.sip_endpoint import (
    EndpointConfig,
    SipEndpoint,
    ensure_mock_plugins_allowed,
)
from app.protocol.sip.sip_supplementary import SipSupplementary

logger = logging.getLogger(__name__)

# FUNC-036：DTMF 收号按 UA 留存（进程级），避免 UA 实例重建/销毁后事件丢失
_DTMF_RECEIVED: dict[str, list[str]] = {}

# SipCall 状态 → SipUserAgent 对外事件名（向后兼容旧 CONNECTED 等命名）。
_CALL_STATE_NAMES = {
    "calling": "CALLING",
    "early": "EARLY",
    "confirmed": "CONNECTED",  # 旧代码用 CONNECTED 表示接听成功
    "disconnected": "DISCONNECTED",
    "hold": "HOLD",
    "connecting": "CONNECTING",
    "incoming": "INCOMING",
}


# pjsua2 Call 子类 — 需要子类化才能接收来电回调
# 注：_MyAccount 已移除（BUG-A11 死代码，SipAccount 已封装 pjsua2.Account 注册回调）
_MyCallBase = None
try:
    import pjsua2 as _pj
    _MyCallBase = _pj.Call
except ImportError:
    pass


@dataclass
class SipUAConfig:
    """SIP UA 配置"""
    ua_id: str
    registrar: str
    username: str
    password: str
    local_port: int = 0  # 0 = 随机端口
    use_tls: bool = False
    tls_port: int = 5061
    display_name: str = ""
    has_video: bool = False


if _MyCallBase is not None:
    class _MyCall(_MyCallBase):
        """PJSIP Call 子类，转发回调到 SipUserAgent 事件系统

        仅用于来电侧（_on_incoming_call）创建 pjsua2 Call 包装；
        SipAccount 已封装 pjsua2.Account 注册回调，无需 _MyAccount。

        Bug 1 修复：增加 _sip_call_ref 引用，并覆写 onCallTsxState，
        使被叫侧 SipCall 也能记录 100/180/200/ACK/BYE 等事务信令。
        """
        def __init__(self, account, call_id, ua: 'SipUserAgent'):
            super().__init__(account, call_id)
            self._ua = ua
            self._sip_call_ref = None  # 由 _on_incoming_call 绑定
            # 永生注册：禁止 GC 在任意线程析构 pjsua2 Call 代理
            from app.protocol.sip.sip_endpoint import pjsua2_keepalive

            pjsua2_keepalive(self)

        def __del__(self):
            # 防止 GC 在非 pjsip 线程析构 pjsua2 Call（INFRA-002）
            try:
                self.thisown = 0
            except Exception:
                pass

        def onCallState(self, prm):
            # 委托给 SipCall._handle_call_state 记录状态转换信令
            sip_call = self._sip_call_ref
            if sip_call is not None:
                try:
                    sip_call._handle_call_state(prm)
                except Exception as e:
                    logger.debug(f"_MyCall.onCallState delegate error: {e}")
            # 同时保留 UA 级事件发射
            self._ua._on_call_state(prm)

        def onDtmfDigit(self, prm):
            # pjsua2 收到的 DTMF（RFC2833 解码后）记录到 UA 级队列，
            # 不依赖 SipCall 生命周期，挂机后仍可回读。
            try:
                self._ua._record_dtmf(getattr(prm, "digit", ""))
            except Exception as e:
                logger.debug(f"_MyCall.onDtmfDigit delegate error: {e}")

        def onCallTsxState(self, prm):
            # 委托给 SipCall._handle_tsx_state 捕获 100/180/200/ACK/BYE 事务
            sip_call = self._sip_call_ref
            if sip_call is not None:
                try:
                    sip_call._handle_tsx_state(prm)
                except Exception as e:
                    logger.debug(f"_MyCall.onCallTsxState delegate error: {e}")
else:
    _MyCall = None


class SipUserAgent:
    """
    Linux 原生 PJSIP 用户代理。
    通过 pjsua2 官方 Python SWIG 绑定与 PJSIP 交互。
    支持：注册/呼叫/DTMF/视频/RTP/T.38传真。

    Endpoint 生命周期委托给 SipEndpoint 单例 (ADR-003 M1)。
    """

    def __init__(self, config: SipUAConfig, endpoint: SipEndpoint | None = None):
        self.config = config
        self._endpoint = endpoint  # 延迟初始化，start() 时获取
        self._account = None  # 旧 pjsua2 Account（兼容）
        # OCR-SIP-H2 修复：存储 loop 引用，避免已弃用的 asyncio.get_event_loop()
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None
        self._sip_account: SipAccount | None = None  # M2: SipAccount 实例
        self._pjsua_account_ref = None  # 防止 GC 析构：持有 pjsua2 Account 引用
        self._call = None  # 保留兼容（send_dtmf 仍使用）
        self._registered = False
        self._event_callbacks: dict[str, list[Callable]] = defaultdict(list)
        self._call_id: str | None = None
        self._sip_call: SipCall | None = None  # M3: 委托给 SipCall
        self._sip_dtmf: SipDtmf | None = None  # M5: 委托给 SipDtmf
        self._sip_supplementary: Optional[SipSupplementary] = None  # M4: 委托给 SipSupplementary
        # 多 call 支持（B-2 修复）
        self._calls: dict[str, SipCall] = {}  # call_id → SipCall
        self._default_call_id: str | None = None
        # 已结束呼叫的信令事件留存（disconnect 时会从 _calls 移除，
        # 但验证器需回读完整序列含 BYE/释放，故在此保留）
        self._completed_signal_events: list[dict] = []
        # DTMF 收号队列：UA 级、跨呼叫保留，供验证器回读
        self._dtmf_digits: list[str] = []

    @property
    def dtmf_digits(self) -> list[str]:
        return list(self._dtmf_digits)

    def _record_dtmf(self, digit: str) -> None:
        digit = str(digit or "")
        if not digit:
            return
        self._dtmf_digits.append(digit)
        _DTMF_RECEIVED.setdefault(self.ua_id, []).append(digit)
        self._emit("dtmf_received", {"digit": digit})
        logger.info(f"UA {self.ua_id} received DTMF: {digit}")

    def _reset_dtmf(self) -> None:
        """清空 UA 级 DTMF 收号队列（新呼叫接通时调用）。

        同时清理模块级留存字典，保证 dtmf_digits 回读只含本次呼叫的收号，
        跨执行/跨呼叫不累积（FUNC-036 实测累积导致断言无法精确匹配）。
        """
        self._dtmf_digits.clear()
        _DTMF_RECEIVED.pop(self.ua_id, None)

    @property
    def ua_id(self) -> str:
        return self.config.ua_id

    @property
    def uri(self) -> str:
        return f"sip:{self.config.username}@{self.config.registrar}"

    @property
    def is_registered(self) -> bool:
        return self._registered

    @property
    def call_id(self) -> str | None:
        return self._default_call_id or self._call_id

    @property
    def calls(self) -> dict[str, SipCall]:
        """返回所有活跃 call 的只读视图"""
        return dict(self._calls)

    @property
    def mock_mode(self) -> bool:
        """是否为 mock 模式（委托给 SipEndpoint）"""
        if self._endpoint is not None:
            return self._endpoint.mock_mode
        return False  # 未初始化不是可用的 mock 模式

    def _require_endpoint(self) -> SipEndpoint:
        """Return a usable endpoint or fail closed before synthetic behavior."""
        if self._endpoint is None:
            raise DependencyUnavailableError(
                "SIP endpoint is not initialized; call SipUserAgent.start() first"
            )
        if self._endpoint.mock_mode:
            ensure_mock_plugins_allowed()
        return self._endpoint

    def on(self, event: str, callback: Callable):
        """注册事件回调"""
        self._event_callbacks[event].append(callback)

    def _get_loop(self) -> asyncio.AbstractEventLoop | None:
        """获取事件循环（优先使用存储的引用，避免弃用 API）"""
        from app.protocol.sip.sip_endpoint import resolve_loop
        return resolve_loop(self)

    def _emit(self, event: str, data: dict):
        """触发事件"""
        # 在 data 中注入事件类型，供下游（SipManager._on_ua_event）使用
        data["type"] = event
        for cb in self._event_callbacks.get(event, []):
            try:
                result = cb(data)
                # 如果回调返回协程，安排在事件循环中执行
                if asyncio.iscoroutine(result):
                    try:
                        loop = self._get_loop()
                        if loop:
                            loop.create_task(result)
                    except RuntimeError:
                        pass
            except Exception as e:
                logger.error(f"Event callback error: {event} - {e}")

    def _is_endpoint_alive(self) -> bool:
        """Endpoint 是否仍处于 RUNNING（INFRA-002 守卫，详见 sip_endpoint）。"""
        from app.protocol.sip.sip_endpoint import endpoint_is_alive
        return endpoint_is_alive(self._endpoint)

    def _emit_threadsafe(self, event: str, data: dict) -> None:
        """从 pjsua2 回调线程安全地触发事件（有 loop 则桥接，否则同步执行）。"""
        loop = self._get_loop()
        if loop:
            loop.call_soon_threadsafe(self._emit, event, data)
        else:
            self._emit(event, data)

    def _on_reg_state(self, prm):
        """处理注册状态变化（PJSIP 线程回调）"""
        if not self._is_endpoint_alive():
            logger.debug(f"UA {self.ua_id} _on_reg_state skipped: endpoint not alive")
            return
        code = prm.code
        self._registered = code == 200
        data = {"ua_id": self.ua_id, "code": code, "reason": prm.reason}
        if code == 200:
            # 注册成功时也触发 "registered" 事件，保持 API 一致性
            self._emit_threadsafe("registered", {"ua_id": self.ua_id, "uri": self.uri})
        self._emit_threadsafe("reg_state", data)
        logger.info(f"UA {self.ua_id} reg_state: {code} {prm.reason}")

    def _on_incoming_call(self, prm):
        """处理来电（PJSIP 线程回调）"""
        if not self._is_endpoint_alive():
            logger.debug(f"UA {self.ua_id} _on_incoming_call skipped: endpoint not alive")
            return
        try:
            cid = str(prm.callId)
            logger.info(f"UA {self.ua_id} incoming call: {cid}")

            # 创建 pjsua2 Call 包装（使用 pjsua2.Account 和 callId）
            pjsua_account = self._sip_account._pjsua_account if self._sip_account else None
            if pjsua_account is None:
                logger.error(f"UA {self.ua_id} incoming call: no pjsua2 account available")
                return
            call = _MyCall(pjsua_account, prm.callId, self)
            self._call = call
            self._call_id = cid
            self._default_call_id = cid

            # 创建 SipCall 包装并存入多 call 字典
            sip_call = self._get_or_create_sip_call(cid)
            # 关键：将被叫侧 pjsua2 Call 关联到 SipCall，answer() 才能操作真实呼叫
            sip_call._pjsip_call = call
            # Bug 1 修复：建立 _MyCall -> SipCall 的反向引用，使回调能委托到 SipCall
            call._sip_call_ref = sip_call
            # 来电时 SipCall 状态应为 INCOMING
            sip_call._set_state(CallState.INCOMING)
            # F201 来电显示：解析 From 头部提取 display_name 和 number
            caller_id = sip_call.update_caller_id()
            self._calls[cid] = sip_call
            logger.info(f"UA {self.ua_id} incoming call {cid}: SipCall created, state=INCOMING")

            # 发出 incoming_call 事件（OCR-SIP-C1 修复 + F201 caller_id）
            self._emit_threadsafe("incoming_call", {
                "ua_id": self.ua_id,
                "call_id": cid,
                "caller_id": caller_id,
            })
        except Exception as e:
            logger.error(f"UA {self.ua_id} incoming_call error: {e}")

    def _on_call_state(self, prm):
        """处理呼叫状态变化（PJSIP 线程回调）"""
        if not self._is_endpoint_alive():
            logger.debug(f"UA {self.ua_id} _on_call_state skipped: endpoint not alive")
            return
        try:
            if self._call is None:
                return
            info = self._call.getInfo()
            state_name = str(info.state).split("_")[-1]  # PJSIP_INV_STATE_CONFIRMED -> CONFIRMED
            if state_name == "CONFIRMED":
                # FUNC-036：新呼叫接通即重置收号队列，dtmf_digits 语义
                # 固定为「本次呼叫收到的 DTMF」，断言可精确判完整序列。
                self._reset_dtmf()
            data = {
                "ua_id": self.ua_id,
                "call_id": self._call_id,
                "state": state_name,
                "code": info.lastStatusCode,
            }
            self._emit_threadsafe("call_state", data)
        except Exception as e:
            logger.error(f"UA {self.ua_id} call_state error: {e}")

    async def start(self) -> None:
        """初始化 SipEndpoint（委托给 SipEndpoint 单例）"""
        if self._endpoint is None:
            from app.config import get_settings
            settings = get_settings()
            ep_cfg = EndpointConfig(
                udp_port=self.config.local_port or 0,
                tls_port=self.config.tls_port if self.config.use_tls else None,
                has_video=self.config.has_video,
            )
            self._endpoint = await SipEndpoint.get_instance(
                ep_cfg, thread_pool_size=settings.pjsip_thread_pool_size
            )
        self._require_endpoint()
        logger.info(f"UA {self.ua_id} started (endpoint mock_mode={self._endpoint.mock_mode})")

    @staticmethod
    async def destroy_endpoint():
        """销毁 PJSIP Endpoint（委托给 SipEndpoint 单例）"""
        if SipEndpoint._instance is not None:
            await SipEndpoint._instance.stop()
            logger.info("PJSIP Endpoint destroyed via SipEndpoint")

    async def register(self, registrar: str, username: str, password: str) -> bool:
        """向 SIP 注册服务器注册（委托给 SipAccount）

        注意: registration_failed 事件由 _on_account_state_change 桥接触发，
        此处不再重复触发。
        """
        try:
            self._require_endpoint()
            # 创建 SipAccount（如果尚未创建）
            if self._sip_account is None:
                acc_cfg = AccountConfig(
                    ua_id=self.ua_id,
                    registrar=registrar,
                    username=username,
                    password=password,
                )
                self._sip_account = SipAccount(
                    ua_id=self.ua_id,
                    config=acc_cfg,
                    endpoint=self._endpoint,
                    ua=self,
                )
                # 桥接 SipAccount 状态回调到 SipUserAgent 事件系统
                self._sip_account.on_state_change(self._on_account_state_change)

            await self._sip_account.register()
            # 防止 GC：register() 创建了 pjsua2 Account，持有引用避免析构
            if self._sip_account._pjsua_account is not None:
                self._pjsua_account_ref = self._sip_account._pjsua_account
            self._registered = self._sip_account.is_registered
            # BUG-A1 修复：注册成功后实例化 SipSupplementary（M4 接入）
            # 供 sip_manager._handle_register_forward 等 9 个 M4 处理器调用，
            # 否则必然抛 RuntimeError("supplementary not initialized")
            if self._sip_supplementary is None and self._sip_account is not None:
                self._sip_supplementary = SipSupplementary(
                    ua_id=self.ua_id,
                    account=self._sip_account,
                    call=self._sip_call,
                    dtmf=self._sip_dtmf,
                )
            return True

        except Exception as e:
            logger.error(f"UA {self.ua_id} registration failed: {e}")
            self._registered = False
            # 仅在 _on_account_state_change 未触发 registration_failed 时手动触发
            # （避免重复触发：SipAccount 状态回调已桥接一次）
            if not self._sip_account or self._sip_account.state != AccountState.FAILED:
                self._emit("registration_failed", {"ua_id": self.ua_id, "error": str(e)})
            return False

    def _on_account_state_change(self, state: AccountState, payload: dict) -> None:
        """桥接 SipAccount 状态变化到 SipUserAgent 事件系统"""
        if state == AccountState.REGISTERED:
            self._registered = True
            self._emit("registered", {"ua_id": self.ua_id, "uri": self.uri})
        elif state == AccountState.UNREGISTERED:
            self._registered = False
            self._emit("unregistered", {"ua_id": self.ua_id})
        elif state == AccountState.FAILED:
            self._registered = False
            self._emit("registration_failed", {"ua_id": self.ua_id, "error": payload.get("reason", "")})

        self._emit("reg_state", payload)

    async def unregister(self) -> None:
        """注销（委托给 SipAccount）

        注意: unregistered 事件由 _on_account_state_change 桥接触发，
        此处不再重复触发。
        """
        if self._sip_account:
            try:
                # 清除 GC 保护引用
                self._pjsua_account_ref = None
                await self._sip_account.unregister()
            except Exception as e:
                logger.error(f"UA {self.ua_id} unregister error: {e}")
        self._sip_account = None
        self._registered = False

    def _get_or_create_sip_call(self, call_id: str | None = None) -> SipCall:
        """获取或创建 SipCall 实例（OCR-SIP-C2 修复：按 call_id 查找）"""
        cid = call_id or str(uuid.uuid4().hex[:8])

        # 按 call_id 在 _calls 字典中查找
        if cid in self._calls:
            return self._calls[cid]

        # 向后兼容：如果未指定 call_id 且 _sip_call 存在，返回它
        if call_id is None and self._sip_call is not None:
            return self._sip_call

        # 创建一个适配器，将 SipAccount 适配为 SipCall 期望的接口
        class _AccountAdapter:
            def __init__(self, sip_account, registered: bool):
                self._sip_account = sip_account
                self._registered = registered
            @property
            def is_registered(self):
                return self._sip_account.is_registered if self._sip_account else self._registered
            @property
            def pjsua_account(self):
                return self._sip_account._pjsua_account if self._sip_account else None

        account = _AccountAdapter(self._sip_account, self._registered)

        sip_call = SipCall(
            ua_id=self.ua_id,
            call_id=cid,
            endpoint=self._require_endpoint(),
            account=account,
        )
        # OCR-SIP-EVT 修复：注入 UA 的事件循环引用到 SipCall。
        # _get_or_create_sip_call 可能在 pjsua2 回调线程（_on_incoming_call）
        # 中被调用，此时 SipCall.__init__ 的 asyncio.get_running_loop()
        # 会失败（pjsua2 线程无 running loop），导致 self._loop=None，
        # _bridge 退化为同步执行，引发事件时序竞争和 create_task 失败。
        ua_loop = self._get_loop()
        if ua_loop is not None and not ua_loop.is_closed():
            sip_call._loop = ua_loop
        # 桥接 SipCall 事件到 SipUserAgent 事件系统
        sip_call.on_state_change(self._on_sip_call_state)

        # 存入 _calls 字典和 _sip_call（向后兼容）
        self._calls[cid] = sip_call
        if self._sip_call is None:
            self._sip_call = sip_call

        return sip_call

    def _get_or_create_sip_dtmf(self, mode: DtmfMode = DtmfMode.RFC2833) -> SipDtmf:
        """获取或创建 SipDtmf 实例"""
        if self._sip_dtmf is None or self._sip_dtmf.mode != mode:
            sip_call = self._get_or_create_sip_call()
            self._sip_dtmf = SipDtmf(
                call=sip_call,
                endpoint=self._require_endpoint(),
                mode=mode,
                ua_id=self.ua_id,
            )
            # 桥接 SipDtmf 事件到 SipUserAgent 事件系统
            self._sip_dtmf.on_dtmf_sent(self._on_dtmf_sent)
        return self._sip_dtmf

    def get_supplementary(self) -> Optional[SipSupplementary]:
        """获取 SipSupplementary 实例（M4 接入）

        Returns:
            SipSupplementary 实例，若未注册则返回 None
        """
        return self._sip_supplementary

    def _refresh_supplementary_call(self) -> None:
        """同步 supplementary 的 call/dtmf 引用（每次呼叫建立后调用）"""
        if self._sip_supplementary is not None:
            # 用当前默认 SipCall / SipDtmf 刷新 supplementary 内部引用，
            # 避免后续 three_party / conference 操作使用过期 call
            try:
                self._sip_supplementary._call = self._sip_call
                self._sip_supplementary._dtmf = self._sip_dtmf
            except Exception:
                pass

    def _on_dtmf_sent(self, data: dict) -> None:
        """桥接 SipDtmf 事件到 SipUserAgent 事件系统"""
        self._emit("dtmf_sent", {
            "ua_id": self.ua_id,
            "call_id": self._call_id,
            "digits": data.get("digits", ""),
        })

    def _on_sip_call_state(self, data: dict) -> None:
        """桥接 SipCall 状态事件到 SipUserAgent 事件系统"""
        new_state = data.get("new_state", "")
        # 映射 SipCall 状态到 SipUserAgent 事件名称（保持向后兼容）
        state_name = _CALL_STATE_NAMES.get(new_state, new_state.upper())
        # 转接时使用 TRANSFER 状态（向后兼容）
        if new_state == "disconnected" and data.get("transfer_target"):
            state_name = "TRANSFER"
        self._emit("call_state", {
            "ua_id": self.ua_id,
            "call_id": data.get("call_id"),
            "state": state_name,
            "to_uri": data.get("target", ""),
            "target": data.get("transfer_target", ""),
        })
        # 更新 call_id
        if new_state == "disconnected":
            cid = data.get("call_id")
            call = self._calls.pop(cid, None)
            # 留存已结束呼叫的信令事件，供验证器回读完整序列（含 BYE/释放）
            if call is not None:
                try:
                    self._completed_signal_events.extend(call.signal_events)
                except Exception as e:
                    # M11：原先静默忽略。丢失这些事件会让 SIP 信令验证看到不完整的序列，必须留下记录
                    logger.warning(f"UA {self.ua_id}: failed to keep signal events of ended call {cid}: {e}")
            if cid == self._default_call_id:
                self._default_call_id = None
            if cid == self._call_id:
                self._call_id = None
                self._sip_call = None
        else:
            self._call_id = data.get("call_id")

    async def make_call(self, to_uri: str) -> str:
        """发起呼叫（委托给 SipCall）"""
        try:
            if not self._registered:
                raise RuntimeError(f"UA {self.ua_id} not registered, cannot make call")

            sip_call = self._get_or_create_sip_call()
            call_id = await sip_call.make_call(to_uri)
            self._call_id = call_id
            self._default_call_id = call_id
            self._calls[call_id] = sip_call
            # 呼叫建立后刷新 supplementary 的 call 引用
            self._refresh_supplementary_call()
            return call_id
        except Exception as e:
            logger.error(f"UA {self.ua_id} make_call failed: {e}")
            raise

    def _resolve_call(self, call_id: str | None = None) -> SipCall | None:
        """根据 call_id 解析 SipCall，None 时使用默认 call"""
        cid = call_id or self._default_call_id
        if cid and cid in self._calls:
            return self._calls[cid]
        return self._sip_call  # 向后兼容

    async def _call_action(self, action: str, call_id: str | None = None):
        """解析目标 SipCall 并调用其同名方法；异常记录后吞掉（原有委托语义）。"""
        try:
            target = self._resolve_call(call_id)
            if target:
                await getattr(target, action)()
        except Exception as e:
            logger.error(f"UA {self.ua_id} {action} error: {e}")

    async def hangup(self, call_id: str | None = None) -> None:
        """挂断呼叫（委托给 SipCall）

        不立即清理 _calls，保留 signal_events 供后续采集
        （由调用方 SipManager._handle_hangup 在采集后清理）。
        """
        await self._call_action("hangup", call_id)

    async def answer(self, call_id: str | None = None) -> None:
        """接听呼叫（委托给 SipCall）"""
        try:
            target = self._resolve_call(call_id)
            if not target:
                # _resolve_call 可能返回 None（_call 字段为空或 call_id 不匹配）
                # 尝试从 _calls 中查找最近的来电
                if self._calls:
                    target = list(self._calls.values())[-1]
                    logger.warning(f"UA {self.ua_id} answer: _resolve_call returned None, using last call from _calls")
            if target:
                logger.info(f"UA {self.ua_id} answer: call state={target.state.value}, call_id={target.call_id}")
                await target.answer()
            else:
                logger.error(f"UA {self.ua_id} answer: no active call found")
        except Exception as e:
            logger.error(f"UA {self.ua_id} answer error: {e}")

    async def send_dtmf(self, digits: str, mode: str = "rfc2833", call_id: str | None = None) -> None:
        """发送 DTMF（委托给 SipDtmf）"""
        try:
            target = self._resolve_call(call_id)
            has_active_call = self._call or target or self._sip_call
            if has_active_call:
                dtmf_mode = DtmfMode(mode)
                dtmf = self._get_or_create_sip_dtmf(dtmf_mode)
                await dtmf.send(digits)
                logger.info(f"UA {self.ua_id} sent DTMF: {digits} (mode={mode})")
        except Exception as e:
            logger.error(f"UA {self.ua_id} send_dtmf error: {e}")

    async def get_media_stats(self, call_id: str | None = None):
        """获取媒体统计（F017，委托给 SipCall._sip_media）

        Args:
            call_id: 可选 call_id；None 时使用默认 call
        """
        target = self._resolve_call(call_id)
        if target is None:
            from app.protocol.sip.sip_media import MediaStats
            return MediaStats(media_active=False)
        return await target.get_media_stats()

    async def check_media_availability(self, call_id: str | None = None) -> bool:
        """检测 RTP 是否正常收发（F015，委托给 SipCall._sip_media）"""
        target = self._resolve_call(call_id)
        if target is None:
            return False
        return await target.check_media_availability()

    async def hold(self, call_id: str | None = None) -> None:
        """保持呼叫（委托给 SipCall；OCR-SIP-M3：不在此强制状态转换）"""
        await self._call_action("hold", call_id)

    async def unhold(self, call_id: str | None = None) -> None:
        """取消保持（委托给 SipCall；OCR-SIP-M3：不在此强制状态转换）"""
        await self._call_action("unhold", call_id)

    async def transfer(self, target: str, call_id: str | None = None) -> None:
        """盲转（委托给 SipCall）"""
        try:
            sip_call = self._resolve_call(call_id)
            if sip_call:
                await sip_call.transfer(target)
                cid = call_id or self._default_call_id or self._call_id
                self._calls.pop(cid, None)
                if cid == self._default_call_id:
                    self._default_call_id = None
                if cid == self._call_id:
                    self._call_id = None
                    self._sip_call = None
        except Exception as e:
            logger.error(f"UA {self.ua_id} transfer error: {e}")

    async def shutdown(self) -> None:
        """关闭 UA"""
        # 挂断所有活跃 call（SipCall._cleanup 会在 pjsip 线程确定性释放）
        for cid in list(self._calls.keys()):
            try:
                await self._calls[cid].hangup()
            except Exception:
                pass
        had_real_calls = bool(self._calls) and not self.mock_mode
        self._calls.clear()
        self._completed_signal_events.clear()
        await self.hangup()
        # 真实模式：等 BYE 在 pjsip 线程完成释放，再删账号。
        # hangup() 只是在 asyncio 线程发出 BYE 并同步 _cleanup 包装，
        # pjsua 侧呼叫要等 BYE 事务结束才进入 disconnected；
        # 紧接着 unregister() 会触发 pjsua_acc_del，日志
        # "deleting account N while call M is still active (forced)"，
        # 强拆会留下悬空回调/陈旧 endpoint 映射，后续 GC 触发 segfault（实测 2026-11-25）。
        if had_real_calls:
            await asyncio.sleep(0.3)
        await self.unregister()
        # 清理 pjsua2 Account 引用，防止 GC 在非 pjsip 线程析构
        # （SipAccount.__del__ 已置 thisown=0；此处再显式置空）
        if self._sip_account is not None:
            self._sip_account._pjsua_account = None
        self._pjsua_account_ref = None
        # 旧 _MyCall 引用置空（其 __del__ 已置 thisown=0）
        self._call = None
        self._sip_call = None
        self._event_callbacks.clear()
        logger.info(f"UA {self.ua_id} shutdown")
