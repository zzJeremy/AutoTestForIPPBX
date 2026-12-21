"""
SIP Account 管理

封装 pjsua2 Account 子类，负责 SIP 注册/注销/认证/注册态机。
每个 SipAccount 对应一个 IPPBX 终端身份。
注册状态变化通过 SipEventBridge 发布到 Redis。

依据: ADR-003 M2 Account 管理
需求: F014 注册/注销
"""

import asyncio
import enum
import logging
import socket
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable
from urllib.parse import urlsplit

from app.protocol.sip.sip_endpoint import SipEndpoint

if TYPE_CHECKING:
    from app.protocol.sip.sip_user_agent import SipUserAgent

logger = logging.getLogger(__name__)

# 每账号媒体传输端口池：PJSIP AccountMediaConfig.transportConfig 为每个账号
# 创建独立媒体传输；若所有账号都用默认 port=0/portRange=0（都从 4000 起），
# 多账号并发呼叫会互相抢 4000-4050 端口并把 pj_ioqueue free_list 打空触发
# assert 崩溃。按账号分配互不重叠的 RTP/RTCP 端口段，保留 boundAddress/
# publicAddress 多网卡 SDP 地址修正，同时支持同进程并发呼叫。
_MEDIA_PORT_START = 26000
_MEDIA_PORT_STRIDE = 20
_MEDIA_PORT_SLOTS = 300
_MEDIA_PORT_USED: set[int] = set()
_MEDIA_PORT_LOCK = threading.Lock()


def _alloc_media_port_slot() -> int:
    with _MEDIA_PORT_LOCK:
        for slot in range(_MEDIA_PORT_SLOTS):
            if slot not in _MEDIA_PORT_USED:
                _MEDIA_PORT_USED.add(slot)
                return slot
    raise RuntimeError("no free PJSIP media port range slot")


def _free_media_port_slot(slot: int | None) -> None:
    if slot is not None:
        with _MEDIA_PORT_LOCK:
            _MEDIA_PORT_USED.discard(slot)


def _resolve_media_local_ip(registrar: str) -> str | None:
    """按到 registrar 的路由选择本机媒体/SDP 地址。

    PJSIP 默认媒体地址由 pj_gethostip 选第一块网卡，多网卡主机上可能是
    198.51.100.7/198.51.100.8 而非设备可达的 198.51.100.3；设备收到
    SDP 后可能直接 BYE。以 UDP connect（不发包）取路由源地址并显式绑定。
    """
    if not registrar:
        return None
    try:
        parsed = urlsplit(f"//{registrar}")
        host = parsed.hostname
        port = parsed.port or 5060
        if not host:
            return None
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect((host, int(port)))
            ip = sock.getsockname()[0]
        finally:
            sock.close()
        if not ip or ip.startswith("127.") or ip == "0.0.0.0":
            return None
        return ip
    except (OSError, ValueError):
        return None


# pjsua2 可选依赖
_HAS_PJSUA2 = False
try:
    import pjsua2
    _HAS_PJSUA2 = True
except ImportError:
    pjsua2 = None  # type: ignore


class AccountState(str, enum.Enum):
    """SIP 账户注册状态"""
    UNREGISTERED = "unregistered"
    REGISTERING = "registering"
    REGISTERED = "registered"
    FAILED = "failed"
    EXPIRED = "expired"


@dataclass
class AccountConfig:
    """SIP 账户配置

    password 必填（OCR blocker #2）。
    registrar 必填。
    """
    ua_id: str
    registrar: str            # host[:port]
    username: str
    password: str             # 必填，OCR blocker #2
    display_name: str = ""
    local_port: int = 0
    use_tls: bool = False
    expires_seconds: int = 60
    refresh_before_seconds: int = 10

    def __post_init__(self):
        if not self.password:
            raise ValueError("password is required (OCR blocker #2)")
        if not self.registrar:
            raise ValueError("registrar is required")
        if not self.ua_id:
            raise ValueError("ua_id is required")


# pjsua2 Account 子类（仅在 pjsua2 可用时定义）
_PjsipAccountBase = None
if _HAS_PJSUA2:
    _PjsipAccountBase = pjsua2.Account


class SipAccount:
    """
    SIP 账户管理器。

    负责:
    - SIP 注册/注销
    - 注册状态机管理
    - 认证凭据配置
    - 状态变化回调通知

    依据: ADR-003 M2 Account 管理
    """

    def __init__(self, ua_id: str, config: AccountConfig, endpoint: SipEndpoint,
                 ua: "SipUserAgent | None" = None):
        self._ua_id = ua_id
        self._config = config
        self._endpoint = endpoint
        self._ua = ua  # 反向引用 SipUserAgent（用于转发 onIncomingCall）
        self._state = AccountState.UNREGISTERED
        self.__pjsua_account = None  # pjsua2.Account 实例（经属性 setter 安全置空）
        self._callbacks: list[Callable] = []
        self._lock = asyncio.Lock()
        self._media_port_slot: int | None = None
        # OCR-SIP-H2 修复：存储 loop 引用
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None

    def __del__(self):
        """防止 GC 在非 pjsip 线程析构 pjsua2 Account 对象

        pjsua2 Account 的 C++ 析构函数会调用 pjlib 函数，
        必须在已注册的线程中执行，否则触发 assert abort。
        通过设置 thisown=0 阻止 SWIG 自动调用 C++ 析构函数。
        """
        if self._pjsua_account is not None:
            try:
                self._pjsua_account.thisown = 0
            except Exception:
                pass
        slot = getattr(self, "_media_port_slot", None)
        if slot is not None:
            _free_media_port_slot(slot)
            self._media_port_slot = None

    def _release_media_port(self) -> None:
        slot = getattr(self, "_media_port_slot", None)
        if slot is not None:
            _free_media_port_slot(slot)
            self._media_port_slot = None

    @property
    def _pjsua_account(self):
        """pjsua2.Account 实例（受保护引用）"""
        return self.__pjsua_account

    @_pjsua_account.setter
    def _pjsua_account(self, value):
        """安全置空：丢弃旧 pjsua2 Account 引用前强制 thisown=0。

        否则直接赋 None 会丢掉 SWIG proxy 最后引用，GC 在调用方线程
        （通常为 asyncio 主线程，而非 pjsip 线程）执行 C++
        __swig_destroy__ → pjlib assert abort（2026-11-25 实测
        test_pjsip_call.py teardown 崩溃根因）。
        """
        old = getattr(self, "_SipAccount__pjsua_account", None)
        if old is not None and old is not value:
            try:
                old.thisown = 0
            except Exception:
                pass
        self.__pjsua_account = value

    @property
    def ua_id(self) -> str:
        return self._ua_id

    @property
    def config(self) -> AccountConfig:
        return self._config

    @property
    def state(self) -> AccountState:
        """当前注册状态"""
        return self._state

    @property
    def is_registered(self) -> bool:
        """是否已注册"""
        return self._state == AccountState.REGISTERED

    def on_state_change(self, callback: Callable[[AccountState, dict], None]) -> None:
        """注册状态变化回调"""
        self._callbacks.append(callback)

    def _notify_callbacks(self, state: AccountState, payload: dict) -> None:
        """通知所有回调"""
        for cb in self._callbacks:
            try:
                cb(state, payload)
            except Exception as e:
                logger.error(f"Account callback error: {e}")

    async def register(self) -> None:
        """向 SIP 注册服务器注册

        状态转换: UNREGISTERED → REGISTERING → REGISTERED/FAILED
        幂等: 已注册时直接返回。

        Raises:
            ValueError: 配置校验失败
            RuntimeError: 注册失败
        """
        if self._state == AccountState.REGISTERED:
            logger.debug(f"Account {self._ua_id} already registered")
            return

        async with self._lock:
            if self._endpoint.mock_mode:
                # Mock 模式: 直接合成注册成功
                self._state = AccountState.REGISTERING
                self._state = AccountState.REGISTERED
                payload = {
                    "ua_id": self._ua_id,
                    "code": 200,
                    "reason": "OK",
                    "state": AccountState.REGISTERED,
                }
                self._notify_callbacks(AccountState.REGISTERED, payload)
                logger.info(f"[MOCK] Account {self._ua_id} registered to {self._config.registrar}")
                return

            if not _HAS_PJSUA2 or pjsua2 is None:
                raise RuntimeError("pjsua2 not available")

            # 真实模式
            self._state = AccountState.REGISTERING

            try:
                # 构造 pjsua2 AccountConfig
                acc_cfg = pjsua2.AccountConfig()

                # 认证凭据 - 使用账号作为 username
                # IPPBX 使用账号 (7633xxx) 进行认证，号码 (633xxx) 作为 SIP URI
                auth_username = self._config.username
                # 如果是号码格式 (6xxxxx)，转换为账号格式 (76xxxxx)
                if auth_username.startswith("6") and len(auth_username) == 6:
                    auth_username = "7" + auth_username
                    logger.info(f"Converting extension {self._config.username} to account {auth_username} for auth")

                # 使用账号作为 SIP URI（FreeSWITCH 要求 From/To 使用账号）
                acc_cfg.idUri = f"sip:{auth_username}@{self._config.registrar}"
                acc_cfg.regConfig.registrarUri = f"sip:{self._config.registrar}"
                acc_cfg.regConfig.timeoutSec = self._config.expires_seconds

                # 显式绑定媒体传输到 registrar 路由源地址，避免多网卡主机上
                # PJSIP 选错 SDP 媒体 IP 导致对端设备 200 OK 后立即 BYE。
                media_ip = _resolve_media_local_ip(self._config.registrar)
                if media_ip:
                    media_tp_cfg = acc_cfg.mediaConfig.transportConfig
                    media_tp_cfg.boundAddress = media_ip
                    media_tp_cfg.publicAddress = media_ip
                    if self._media_port_slot is None:
                        self._media_port_slot = _alloc_media_port_slot()
                    media_tp_cfg.port = (
                        _MEDIA_PORT_START + self._media_port_slot * _MEDIA_PORT_STRIDE
                    )
                    media_tp_cfg.portRange = _MEDIA_PORT_STRIDE

                # 认证凭据使用账号
                acc_cfg.sipConfig.authCreds.append(
                    pjsua2.AuthCredInfo(
                        "digest", "*", auth_username, 0, self._config.password
                    )
                )

                # 创建 pjsua2 Account 子类
                self._pjsua_account = _PjsipAccountProxy(self)
                await self._endpoint.run_in_pjsip_thread(
                    self._pjsua_account.create, acc_cfg
                )

                logger.info(f"Account {self._ua_id} registration initiated to {self._config.registrar}")

                # 等待注册完成（最多 10 秒）；注册态在进程内更新，0.05s 细轮询
                # 可在注册完成瞬间返回，总超时上限保持 10s 不变。
                register_timeout = 10.0
                poll_interval = 0.05
                for _ in range(int(register_timeout / poll_interval)):
                    if self._state == AccountState.REGISTERED:
                        logger.info(f"Account {self._ua_id} registered successfully")
                        return
                    elif self._state == AccountState.FAILED:
                        raise RuntimeError(f"Account {self._ua_id} registration failed")
                    await asyncio.sleep(poll_interval)

                # 超时
                raise RuntimeError(f"Account {self._ua_id} registration timeout after {register_timeout}s")

            except Exception as e:
                if self._state != AccountState.FAILED:
                    self._state = AccountState.FAILED
                payload = {
                    "ua_id": self._ua_id,
                    "code": 0,
                    "reason": str(e),
                    "state": AccountState.FAILED,
                }
                self._notify_callbacks(AccountState.FAILED, payload)
                logger.error(f"Account {self._ua_id} registration failed: {e}")
                raise RuntimeError(f"Registration failed: {e}") from e

    async def unregister(self) -> None:
        """注销 SIP 账户

        状态转换: REGISTERED → UNREGISTERED
        幂等: 非 REGISTERED 状态直接返回。
        """
        if self._state != AccountState.REGISTERED:
            logger.debug(f"Account {self._ua_id} not registered, unregister skipped")
            return

        async with self._lock:
            if self._endpoint.mock_mode:
                # Mock 模式
                self._state = AccountState.UNREGISTERED
                payload = {
                    "ua_id": self._ua_id,
                    "code": 0,
                    "reason": "unregistered",
                    "state": AccountState.UNREGISTERED,
                }
                self._notify_callbacks(AccountState.UNREGISTERED, payload)
                logger.info(f"[MOCK] Account {self._ua_id} unregistered")
                return

            if self._pjsua_account is not None:
                try:
                    # 阻止 GC 析构时 SWIG 再次调用 C++ __swig_destroy__
                    # shutdown() 已清理 Account，后续析构无需再调用
                    self._pjsua_account.thisown = 0
                    await self._endpoint.run_in_pjsip_thread(
                        self._pjsua_account.shutdown
                    )
                except Exception as e:
                    logger.error(f"Account {self._ua_id} shutdown error: {e}")

            self._state = AccountState.UNREGISTERED
            self._pjsua_account = None
            self._release_media_port()
            payload = {
                "ua_id": self._ua_id,
                "code": 0,
                "reason": "unregistered",
                "state": AccountState.UNREGISTERED,
            }
            self._notify_callbacks(AccountState.UNREGISTERED, payload)
            logger.info(f"Account {self._ua_id} unregistered")

    def _handle_reg_state(self, prm) -> None:
        """处理注册状态变化（PJSIP 线程回调）

        由 _PjsipAccountProxy.onRegState 调用。
        通过 loop.call_soon_threadsafe 桥接到 asyncio 线程。
        """
        # 存活守卫（INFRA-002）：Endpoint 已停止或线程未注册时，
        # 不再读取 prm（SWIG 对象访问仍可能触碰 pjlib），直接 no-op。
        # BUG-A12 修复：移除死导入 _is_registered_pjsip_thread（本方法不使用，
        # 见下方注释说明为何不调用线程守卫；该函数仍在 sip_call.py 中使用，
        # 故 sip_endpoint.py 中的定义保留）。
        from app.protocol.sip.sip_endpoint import EndpointState
        ep = self._endpoint
        if ep is None:
            return
        # 存活守卫（INFRA-002）：仅在 Endpoint 已停止/不存在时丢弃回调。
        # 注意：不可要求 _is_registered_pjsip_thread() —— pjsua2 的 onRegState
        # 由库内部 SIP 工作线程触发，该线程不在本进程的 _registered_thread_ids
        # 集合中，若要求已注册线程则会错误丢弃 200 OK 注册成功通知，导致
        # 注册永远超时（见 2026-07-13 排查）。读取 prm.code/reason 是纯值、
        # 任意线程安全；本函数随后通过 call_soon_threadsafe 桥接回 asyncio，
        # 不在回调线程上触碰任何 pjlib 析构，因此无 INFRA-002 崩溃风险。
        if ep.state != EndpointState.RUNNING and not ep.mock_mode:
            logger.debug(f"Account {self._ua_id} _handle_reg_state skipped: endpoint not RUNNING")
            return
        code = prm.code
        reason = prm.reason

        new_state = AccountState.REGISTERED if code == 200 else AccountState.FAILED

        # OCR-SIP-H3 修复：不在 PJSIP 线程上修改状态，移入桥接回调
        payload = {
            "ua_id": self._ua_id,
            "code": code,
            "reason": reason,
            "state": new_state,
        }

        def _apply_and_notify():
            """在 asyncio 线程上更新状态并通知回调"""
            self._state = new_state
            self._notify_callbacks(new_state, payload)

        # 桥接到 asyncio 线程
        loop = self._loop if (self._loop is not None and not self._loop.is_closed()) else None
        if loop is None:
            try:
                loop = asyncio.get_running_loop()
                self._loop = loop
            except RuntimeError:
                loop = None
        if loop and loop.is_running():
            loop.call_soon_threadsafe(_apply_and_notify)
        else:
            _apply_and_notify()

        logger.info(f"Account {self._ua_id} reg_state: {code} {reason} -> {new_state}")


# pjsua2 Account 代理类（仅在 pjsua2 可用时定义）
if _HAS_PJSUA2 and _PjsipAccountBase is not None:
    class _PjsipAccountProxy(_PjsipAccountBase):
        """pjsua2.Account 子类，转发 onRegState / onIncomingCall 到 SipAccount"""

        def __init__(self, owner: SipAccount):
            super().__init__()
            self._owner = owner
            # 永生注册：禁止 GC 在任意线程析构 pjsua2 Account 代理
            from app.protocol.sip.sip_endpoint import pjsua2_keepalive

            pjsua2_keepalive(self)

        def onRegState(self, prm):
            self._owner._handle_reg_state(prm)

        def onIncomingCall(self, prm):
            # 转发到来电处理（SipUserAgent 负责创建 SipCall 并存 _calls）
            if self._owner._ua is not None:
                self._owner._ua._on_incoming_call(prm)
            else:
                logger.error(f"Account {self._owner._ua_id} onIncomingCall: no UA reference")
else:
    _PjsipAccountProxy = None  # type: ignore
