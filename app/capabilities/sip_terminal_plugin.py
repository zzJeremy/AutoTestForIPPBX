"""
SIP 终端能力插件
封装 SIP 注册、呼叫建立、挂断、DTMF 发送功能
"""

import asyncio
import logging
import math
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Optional

from app.capabilities.base_plugin import BasePlugin
from app.core.sip_registrar import first_registrar
from app.protocol.sip.sip_client import SipClient
from app.services.sip_number_policy import (
    FxsSipRegistrationError,
    fxs_sip_exception_reason,
    fxs_sip_exception_reason_from_params,
)

logger = logging.getLogger(__name__)

# SIP UA 常驻池参数（docs/design/refactor-case-execution-10x-20261218.md §3.3）
UA_POOL_MAX_SIZE = 64
UA_POOL_IDLE_TTL_SECONDS = 1800.0
UA_IDLE_POLL_INTERVAL = 0.1
UA_IDLE_TIMEOUT_SECONDS = 5.0


@dataclass
class _ResidentUa:
    """池中空闲 UA 的登记信息（不归属任何用例作用域）。"""

    ua_id: str
    terminal: dict = field(default_factory=dict)
    last_used_at: float = 0.0


@dataclass
class _SipCaseResources:
    """单个用例创建的 SIP 资源；可被 executor 的 wait_for 子任务继承。"""

    terminals: set[str] = field(default_factory=set)
    calls: dict[str, str] = field(default_factory=dict)
    active: bool = True
    # 当前用例（用于读取 parameters.fxs_sip_exception 例外说明）
    test_case: Any = None
    device_config: dict = field(default_factory=dict)


class SipTerminalPlugin(BasePlugin):
    """
    SIP 终端插件。
    封装 SIP 注册、呼叫、DTMF、保持、转接等功能。
    通过 SipClient 与 SipManager 进程通信。
    """

    def __init__(self):
        self._client: Optional[SipClient] = None
        self._client_pool: Optional[Any] = None  # SipClientPool 连接池
        self._udp_client: Optional[Any] = None  # SipUdpClient 回退实例
        self._terminals: dict[str, dict] = {}  # ua_id -> info（当前活跃用例）
        self._terminal_owners: dict[str, _SipCaseResources] = {}
        # 跨用例常驻池：用例 teardown 校验空闲后移入，独立于当前用例作用域。
        self._resident_pool: dict[str, _ResidentUa] = {}
        self._case_resources: ContextVar[Optional[_SipCaseResources]] = ContextVar(
            "sip_terminal_case_resources", default=None
        )
        self._udp_fallback_count: int = 0  # 埋点统计：UDP 回退次数
        self._allowed_registrars: list[str] = []  # registrar 白名单
        self._allowed_targets: list[str] = []  # to_uri host 白名单
        self._device_db: Optional[Any] = None  # IPPBX 设备数据库（FXS 凭据/号码类型查询）
        self._number_type_cache: dict[str, dict] = {}  # 号码类型短缓存（按插件生命周期）
        self._credential_cache: dict[str, tuple[str, str]] = {}  # DB 解析出的账号/密码

    def begin_case(self) -> None:
        """为当前用例建立独立的 UA/call 资源作用域。"""
        current = self._case_resources.get()
        if current is not None and current.active:
            raise RuntimeError("SIP case scope already active")
        self._case_resources.set(_SipCaseResources())

    def _active_case_resources(self) -> _SipCaseResources:
        resources = self._case_resources.get()
        if resources is None or not resources.active:
            resources = _SipCaseResources()
            self._case_resources.set(resources)
        return resources

    def set_case_context(self, test_case: Any, device_config: Optional[dict] = None) -> None:
        """绑定当前用例上下文（executor 调用；用于读取异常用例例外说明）。"""
        resources = self._active_case_resources()
        resources.test_case = test_case
        resources.device_config = dict(device_config or {})

    def _ensure_terminal_available(self, ua_id: str) -> None:
        owner = self._terminal_owners.get(ua_id)
        resources = self._active_case_resources()
        if owner is not None and owner is not resources and owner.active:
            raise RuntimeError(f"UA {ua_id} is in use by another test case")

    def _claim_terminal(self, ua_id: str, info: dict) -> bool:
        resources = self._active_case_resources()
        owner = self._terminal_owners.get(ua_id)
        if owner is not None and owner is not resources and owner.active:
            return False
        self._resident_pool.pop(ua_id, None)
        self._terminals[ua_id] = info
        self._terminal_owners[ua_id] = resources
        resources.terminals.add(ua_id)
        return True

    def _release_terminal(self, ua_id: str) -> None:
        resources = self._active_case_resources()
        owner = self._terminal_owners.get(ua_id)
        if owner is not None and owner is not resources and owner.active:
            return
        self._terminals.pop(ua_id, None)
        self._terminal_owners.pop(ua_id, None)
        self._resident_pool.pop(ua_id, None)
        resources.terminals.discard(ua_id)

    def _track_call(self, call_id: Optional[str], ua_id: str) -> None:
        if call_id:
            self._active_case_resources().calls[str(call_id)] = ua_id

    def _release_calls_for_ua(self, ua_id: str) -> None:
        resources = self._active_case_resources()
        for call_id, call_ua in list(resources.calls.items()):
            if call_ua == ua_id:
                resources.calls.pop(call_id, None)

    @property
    def name(self) -> str:
        return "SipTerminal"

    @property
    def description(self) -> str:
        return "SIP 终端管理：注册、呼叫、DTMF、保持、转接"

    @property
    def supported_domains(self) -> list[str]:
        return ["basic_call", "supplementary", "trunk"]

    @property
    def supported_actions(self) -> list[str]:
        return [
            "register",
            "unregister",
            "call",
            "hangup",
            "answer",
            "dtmf",
            "hold",
            "unhold",
            "transfer",
            "status",
            "get_signal_events",
            "register_forward",
            "cancel_forward",
            "send_feature_code",
        ]

    async def setup(self, **kwargs):
        """初始化 SIP 客户端连接"""
        from app.config import get_settings
        settings = get_settings()

        # 白名单初始化（复用 sip_validators 的 validate_registrar/validate_to_uri）
        # 方案A: 支持 device_config 中的 sip_registrar（来自测试用例参数或设备配置）
        # 优先使用显式传入的 device_config.sip_registrar
        allowed_registrars: list[str] = []
        if settings.sip_registrar:
            allowed_registrars = [r.strip() for r in settings.sip_registrar.split(",") if r.strip()]
        dc = kwargs.get("device_config") if kwargs else None
        if dc and isinstance(dc, dict):
            dc_registrar = dc.get("sip_registrar")
            if dc_registrar:
                for part in str(dc_registrar).split(","):
                    dc_reg = part.strip()
                    if dc_reg and dc_reg not in allowed_registrars:
                        allowed_registrars.append(dc_reg)
        if allowed_registrars:
            self._allowed_registrars = allowed_registrars
            self._allowed_targets = [r.split(":")[0] for r in allowed_registrars]

        # 使用连接池或单连接
        use_pool = kwargs.get("use_pool", False)
        pool_size = kwargs.get("pool_size", settings.sip_client_pool_size)

        if use_pool:
            from app.protocol.sip.sip_client import SipClientPool
            self._client_pool = SipClientPool(
                pool_size=pool_size,
                socket_path=settings.sip_socket_path
            )
            try:
                await self._client_pool.connect()
                # 也设置单客户端以保持向后兼容
                self._client = await self._client_pool.get_client()
                logger.info(f"SipTerminalPlugin: Connected to SipManager with pool size {pool_size}")
            except Exception as e:
                logger.warning(f"SipTerminalPlugin: Failed to connect pool to SipManager: {e}")
                self._client_pool = None
                self._client = None
        else:
            self._client_pool = None
            self._client = SipClient(socket_path=settings.sip_socket_path)
            try:
                await self._client.connect()
                logger.info("SipTerminalPlugin: Connected to SipManager")
            except Exception as e:
                logger.warning(f"SipTerminalPlugin: Failed to connect to SipManager: {e}")
                # 连接失败时回退到 SipUdpClient
                self._client = None
                try:
                    from app.protocol.sip.sip_udp_client import SipUdpClient
                    self._udp_client = SipUdpClient()
                    logger.info("SipTerminalPlugin: Using SipUdpClient fallback")
                except ImportError:
                    self._udp_client = None
                    logger.warning("SipTerminalPlugin: No SIP backend available")

        # 新的执行/重连会重新校验号码类型与数据库密码，避免旧缓存绕过硬规则。
        self._number_type_cache.clear()
        self._credential_cache.clear()

        # 设备级 registrar（由被测设备 IP 推导）已被加入上面的本地白名单，
        # 必须同步给 SipManager 服务级白名单，否则 create_ua 仍会被服务端拒绝。
        if self._client is not None and allowed_registrars:
            try:
                await self._client.add_allowed_registrars(allowed_registrars)
            except Exception as e:
                # 同步失败不阻断连接：create_ua 仍会给出明确的服务端白名单错误。
                logger.warning(f"SipTerminalPlugin: failed to sync registrars to SipManager: {e}")

        # Ensure _udp_client is initialized even when SipManager connects
        if self._udp_client is None and hasattr(self, '_udp_client'):
            try:
                from app.protocol.sip.sip_udp_client import SipUdpClient
                self._udp_client = SipUdpClient()
            except ImportError:
                pass

    async def teardown(self):
        """清理资源（批次末销毁活跃终端与整个常驻池）"""
        # 断开连接池
        if self._client_pool:
            try:
                await self._client_pool.disconnect()
            except Exception as e:
                logger.warning(f"Error disconnecting client pool: {e}")
            self._client_pool = None

        if self._client:
            # 注销所有终端（活跃终端 + 常驻池 UA 一并销毁）
            terminal_ids = list(dict.fromkeys([*self._terminals.keys(), *self._resident_pool.keys()]))
            for ua_id in terminal_ids:
                try:
                    await self._client.destroy_terminal(ua_id)
                except Exception:
                    pass
            await self._client.disconnect()
            self._client = None
        self._terminals.clear()
        self._terminal_owners.clear()
        self._resident_pool.clear()
        self._case_resources.set(None)
        # 关闭 IPPBX 设备数据库连接池（FXS 凭据查询用）
        if self._device_db is not None:
            try:
                await self._device_db.close()
            except Exception as e:
                logger.warning(f"Error closing device db pool: {e}")
            self._device_db = None
        self._number_type_cache.clear()
        self._credential_cache.clear()
        # 埋点统计：退场时输出 UDP 回退次数
        if self._udp_fallback_count > 0:
            logger.warning(
                f"SipUdpClient fallback was used {self._udp_fallback_count} times during this session. "
                "Consider ensuring SipManager is running."
            )
        self._udp_fallback_count = 0

    def _require_client(self) -> None:
        """SipManager 客户端未初始化时统一报错（各动作前置检查）。"""
        if not self._client:
            raise RuntimeError("SIP client not initialized")

    async def _try_reconnect_sip_manager(self) -> None:
        """尝试按需重连 SipManager（从 setup() 失败中恢复）。

        当 setup() 因 SipManager 暂时不可用（如服务正在重启、socket 尚未创建）
        而将 _client 置为 None 时，此方法在 execute() 入口被惰性调用，给
        SipClient 第二次连接机会。成功则恢复完整 SIP 功能（pjsua2），避免
        永久退化为 SipUdpClient 回退（不支持 407 Proxy Auth 重试、信令采集等），
        解决 SipManager 在测试执行期间重启导致 403/500/407/注册失败的问题。
        """
        try:
            from app.config import get_settings
            settings = get_settings()
            client = SipClient(socket_path=settings.sip_socket_path)
            await client.connect()
            if client._connected:
                self._client = client
                logger.info(
                    "SipTerminalPlugin: Reconnected to SipManager on-demand "
                    f"(socket={settings.sip_socket_path})"
                )
        except Exception as e:
            logger.debug(f"SipTerminalPlugin: On-demand SipManager reconnect failed: {e}")

    def _extract_ua_id(self, action: str, kwargs: dict) -> Optional[str]:
        """从动作参数中提取 UA ID。

        不同动作使用不同的参数名引用终端：
        - register: extension
        - call: from_ua
        - hangup/answer/dtmf/hold/unhold/transfer/status/get_signal_events/...: ua_id
        """
        if action == "register":
            return kwargs.get("extension")
        if action == "call":
            return kwargs.get("from_ua")
        return kwargs.get("ua_id")

    async def _reregister_ua_if_cached(self, ua_id: str) -> bool:
        """SipManager 重启后 UA 状态丢失的恢复：基于本地缓存重新注册终端。

        当 SipManager 进程崩溃/重启后，其内存中的 UA 注册表被清空，
        但本插件 _terminals 缓存仍认为终端已注册，导致后续 call/hangup/
        get_signal_events 等动作收到 "UA not found" 错误。此方法：
        1. 查找本地缓存中该 UA 的注册信息（extension/password/registrar）
        2. 调用 _register() 重新向 SipManager 注册终端
        3. 成功后更新缓存，返回 True；否则返回 False

        Args:
            ua_id: 终端 ID（通常为分机号）

        Returns:
            True 若重新注册成功，False 若 UA 不在缓存或注册失败
        """
        terminal = self._terminals.get(ua_id)
        if not terminal:
            return False
        extension = terminal.get("extension", ua_id)
        registrar = terminal.get("registrar", "")
        password = terminal.get("password", "")
        if not registrar or not password:
            logger.warning(
                f"Cannot re-register UA {ua_id}: missing credentials in cache "
                f"(registrar={bool(registrar)}, password={bool(password)})"
            )
            return False
        try:
            logger.info(f"Re-registering UA {ua_id} after SipManager restart")
            result = await self._register(
                extension=extension,
                password=password,
                registrar=registrar,
            )
            ok = result.get("status") == "registered" or result.get("registered") is True
            if ok:
                logger.info(f"UA {ua_id} re-registered successfully after SipManager restart")
            else:
                logger.warning(f"UA {ua_id} re-registration returned non-success: {result}")
            return ok
        except Exception as e:
            logger.warning(f"UA {ua_id} re-registration failed: {e}")
            return False

    # SipManager 路径支持的动作 → 处理方法名（M12：原先每次 execute 都现建一份字典）
    _MANAGER_HANDLERS: dict[str, str] = {
        "register": "_register",
        "unregister": "_unregister",
        "call": "_call",
        "hangup": "_hangup",
        "answer": "_answer",
        "dtmf": "_dtmf",
        "hold": "_hold",
        "unhold": "_unhold",
        "transfer": "_transfer",
        "status": "_status",
        "get_signal_events": "_get_signal_events",
        "clear_signal_events": "_clear_signal_events",
        "register_forward": "_register_forward",
        "cancel_forward": "_cancel_forward",
        "send_feature_code": "_send_feature_code",
    }

    async def execute(self, action: str, **kwargs) -> Any:
        """执行动作

        连接策略：
        - 若 SipManager 客户端（_client）存在，优先使用它。SipClient._send 具备
          自动重连能力，即使当前 _connected 为 False 也会先尝试重连，因此不应仅
          因瞬时断连就回退到 SipUdpClient（UDP 回退不支持 get_signal_events 等
          完整 SIP 功能，会导致负向场景验证丢失信令数据）。
        - 仅当 _client 根本无法创建/连接（为 None）时，才回退到 SipUdpClient，
          且仅对 UDP 支持的动作生效；UDP 不支持的动作直接报错，避免静默失败。
        - 惰性重连：若 _client 为 None（setup() 时 SipManager 不可用），
          先尝试按需重连，从 SipManager 服务重启等瞬时故障中恢复。

        UA 状态恢复：
        - SipManager 重启后内存中的 UA 注册表被清空，但本地 _terminals 缓存
          仍认为终端已注册。当动作收到 "UA ... not found" 错误时，若该 UA
          存在于本地缓存，则使用缓存凭据重新注册后重试原动作。
        """
        method_name = self._MANAGER_HANDLERS.get(action)
        if not method_name:
            raise ValueError(f"Unsupported action: {action}. Supported: {self.supported_actions}")

        if self._client is None:
            await self._try_reconnect_sip_manager()

        if self._client is not None:
            handler = getattr(self, method_name)
            try:
                return await handler(**kwargs)
            except RuntimeError as e:
                return await self._recover_and_retry(action, handler, kwargs, e)

        # _client 为 None：回退到 SipUdpClient（仅支持有限动作）
        if hasattr(self, '_udp_client') and self._udp_client:
            return await self._execute_udp(action, **kwargs)
        raise RuntimeError("No SIP backend available")

    async def _recover_and_retry(self, action: str, handler, kwargs: dict, error: RuntimeError) -> Any:
        """SipManager 路径动作失败后的恢复，按顺序：

        1. "UA ... not found"（SipManager 重启后 UA 状态丢失）且本地缓存有该 UA：
           用缓存凭据重新注册后重试一次；重试仍失败则抛出重试的异常。
           错误经 SipClient 包装为 RuntimeError("SipManager error: UA {ua_id} not found")。
        2. "SipManager not available"（_send 自动重连后仍不可用）：再重连 3 次，
           成功则重试；仍不可用时，UDP 支持的动作回退到 SipUdpClient，否则抛出。
        3. 其他错误：原样抛出。
        """
        err_str = str(error)
        if "not found" in err_str and action != "register":
            ua_id = self._extract_ua_id(action, kwargs)
            if ua_id and ua_id in self._terminals:
                if await self._reregister_ua_if_cached(ua_id):
                    try:
                        return await handler(**kwargs)
                    except RuntimeError as e2:
                        # 重试仍失败：向上抛出，由用例验证步骤判定
                        logger.warning(f"execute('{action}'): retry after re-register failed: {e2}")
                        raise
                # 重新注册失败：继续向下尝试 SipManager 不可用路径或抛出
        if "SipManager not available" not in err_str:
            raise error
        return await self._retry_after_manager_unavailable(action, handler, kwargs)

    async def _retry_after_manager_unavailable(self, action: str, handler, kwargs: dict) -> Any:
        # OCR Should-Fix #7 修复：原 3×2s=6s 阻塞重试在 50 步用例套件中累计 5 分钟死等。
        # 改为 3×0.5s=1.5s，覆盖 SipManager 瞬时抖动即可，长时间不可用由 executor 的
        # SKIPPED 路径处理（不再返回 warning dict）。
        logger.warning(f"execute('{action}'): SipManager 不可用, 尝试重连 (3次, 间隔0.5秒)")
        reconnected = False
        for _attempt in range(3):
            await asyncio.sleep(0.5)
            await self._try_reconnect_sip_manager()
            if self._client is not None and getattr(self._client, '_connected', False):
                reconnected = True
                logger.info(f"execute('{action}'): SipManager 重连成功 (attempt {_attempt+1}/3)")
                break
        if reconnected:
            try:
                return await handler(**kwargs)
            except RuntimeError as e2:
                if "SipManager not available" not in str(e2):
                    raise
        if action in self._UDP_SUPPORTED_ACTIONS and getattr(self, '_udp_client', None):
            logger.warning(f"execute('{action}'): SipManager 不可用，回退 SipUdpClient")
            return await self._execute_udp(action, **kwargs)
        # OCR Should-Fix #8 修复：原返回 {"status": "warning"} 字典会被 executor 视为成功，
        # 导致 SipManager 不可用时用例仍标 PASSED。改为抛 RuntimeError（错误信息含
        # "SipManager not available"，executor 记为 SKIPPED 而非 FAILED）。
        raise RuntimeError(f"SipManager not available after 3 retries for action '{action}'")

    def _get_device_db(self):
        """获取设备数据库访问对象（惰性创建并复用连接池）。"""
        if self._device_db is None:
            from app.config import get_settings
            from app.services.device_db import DeviceDb
            self._device_db = DeviceDb.from_settings(get_settings())
        return self._device_db

    async def _get_number_type(self, extension: str) -> dict:
        """查询号码类型（缓存于插件生命周期内；teardown 清空）。"""
        key = str(extension)
        if key in self._number_type_cache:
            return self._number_type_cache[key]
        db = self._get_device_db()
        info = await db.get_number_type(key)
        if not isinstance(info, dict):
            info = {"number": key, "exists": False, "fxs": False, "fxs_port": None}
        self._number_type_cache[key] = info
        return info

    async def assert_sip_registration_number_allowed(
        self,
        extension: str,
        *,
        test_case: Any = None,
        params: Optional[dict] = None,
        log_prefix: str = "",
    ) -> None:
        """SIP UA 注册前硬校验：FXS 用户（CSU/TEU/MIU/SIU）禁止作为 SIP 注册类用例。

        例外只接受显式登记原因的异常用例：用例 ``parameters`` 中
        ``fxs_sip_exception`` / ``fxs_sip_exception_reason`` 为非空字符串
        （或步骤参数中同名键）。数据库不可用于判定时 fail-closed。
        """
        extension = str(extension)
        resources = self._active_case_resources()
        case = test_case if test_case is not None else resources.test_case
        reason = fxs_sip_exception_reason(case) or fxs_sip_exception_reason_from_params(params)
        if reason:
            logger.info(
                f"{log_prefix}号码 {extension} 按异常用例例外说明放行 SIP 注册: {reason}"
            )
            return
        try:
            info = await self._get_number_type(extension)
        except Exception as exc:
            raise FxsSipRegistrationError(
                f"无法确认号码 {extension} 的用户类型（设备数据库查询失败），"
                f"按硬规则禁止未确认类型的 SIP UA 注册: {exc}"
            ) from exc
        if info.get("fxs"):
            raise FxsSipRegistrationError(
                f"号码 {extension} 是 FXS 类型用户（fxs_port={info.get('fxs_port')}，"
                "CSU/TEU/MIU/SIU 均适用），硬规则禁止作为 SIP 注册类用例的 SIP UA 注册；"
                "仅特殊说明的异常测试用例可在 parameters 登记 fxs_sip_exception 原因放行"
            )

    async def resolve_register_credentials(
        self, extension: str, fallback_password: str = ""
    ) -> tuple[str, str]:
        """解析 SIP 注册账号/密码（供 UA 生命周期/插件共用）。

        密码以设备库 ``num_account`` 为准（未命中才使用 fallback_password）。
        """
        return await self._resolve_sip_credentials(
            str(extension), fallback_password, log_prefix="[SipTerminal] "
        )

    async def _resolve_sip_credentials(self, extension: str, password: str, log_prefix: str = "") -> tuple[str, str]:
        """解析分机的 SIP 注册账号与密码。

        设备库 ``num_account`` 是密码的唯一权威来源：
        - FXS 分机（如 631000）账号名在 num_attribute.fxs_account；
        - 纯 SIP / 平台 UA 分机（如 634997、487001）账号名在
          num_associated.username（或等于分机号本身）；
        - 从 num_account.password 取该账号实际密码（可能不是默认 ExampleSipPass01）。
        只有数据库无该账号/密码时才退回调用方传入的 password（兼容外部账号）。

        注意：调用方必须先通过 ``assert_sip_registration_number_allowed``；
        FXS 分机仅限显式登记例外的异常用例才会走到这里。
        """
        cache_key = str(extension)
        if cache_key in self._credential_cache:
            return self._credential_cache[cache_key]
        try:
            fxs_creds = await self._get_fxs_credentials(extension)
            if (
                fxs_creds
                and fxs_creds.get("fxs_account")
                and fxs_creds.get("password")
            ):
                sip_username = str(fxs_creds["fxs_account"])
                sip_password = str(fxs_creds["password"])
                logger.info(
                    f"{log_prefix}extension {extension} -> SIP account {sip_username} "
                    f"(password from IPPBX num_account)"
                )
                result = (sip_username, sip_password)
                self._credential_cache[cache_key] = result
                return result
        except Exception as e:
            logger.warning(
                f"{log_prefix}credential query failed for {extension} ({e}), "
                f"falling back to direct registration with extension number"
            )
        return str(extension), str(password)

    # ---- 常驻 UA 池 ----

    def _resident_pool_enabled(self) -> bool:
        """读取常驻池开关；每次惰性读取，便于测试/运行期 monkeypatch。"""
        try:
            from app.config import get_settings

            return bool(getattr(get_settings(), "sip_ua_resident_pool", True))
        except Exception:
            return True

    def _resident_pool_limits(self) -> tuple[int, float]:
        """返回 (池上限, 空闲 TTL 秒数)，允许通过 settings 覆盖模块默认值。"""
        max_size = int(UA_POOL_MAX_SIZE)
        idle_ttl = float(UA_POOL_IDLE_TTL_SECONDS)
        try:
            from app.config import get_settings

            settings = get_settings()
            max_size = int(getattr(settings, "sip_ua_pool_max_size", max_size))
            idle_ttl = float(getattr(settings, "sip_ua_pool_idle_ttl_seconds", idle_ttl))
        except Exception:
            pass
        return max_size, idle_ttl

    def _discard_resident_entry(self, ua_id: str) -> None:
        self._resident_pool.pop(str(ua_id), None)

    @staticmethod
    def _status_is_registered(status: Any) -> bool:
        if not isinstance(status, dict):
            return False
        return bool(status.get("registered")) or status.get("status") == "registered"

    @staticmethod
    def _status_is_idle(status: Any) -> bool:
        """UA 无活动呼叫：call_id 为空且未返回非空 calls/active_calls。"""
        if not isinstance(status, dict):
            return False
        if status.get("call_id"):
            return False
        for key in ("calls", "active_calls"):
            if status.get(key):
                return False
        return True

    async def _destroy_resident_ua(self, entry: _ResidentUa) -> None:
        if self._client is None:
            return
        try:
            await self._client.destroy_terminal(entry.ua_id)
        except Exception as e:
            if "not found" not in str(e).lower():
                logger.warning(f"Failed to destroy resident UA {entry.ua_id}: {e}")

    async def _evict_resident_pool(self, now: Optional[float] = None) -> list[str]:
        """淘汰超 TTL 或超过上限的空闲 UA，并销毁对应 SipManager 终端。"""
        if not self._resident_pool:
            return []
        current = time.monotonic() if now is None else now
        max_size, idle_ttl = self._resident_pool_limits()
        evict_ids: list[str] = []
        for ua_id, entry in self._resident_pool.items():
            if idle_ttl >= 0 and current - entry.last_used_at >= idle_ttl:
                evict_ids.append(ua_id)
        if max_size < 0:
            max_size = 0
        evicted_set = set(evict_ids)
        remaining = [
            entry for ua_id, entry in self._resident_pool.items()
            if ua_id not in evicted_set
        ]
        overflow = len(remaining) - max_size
        if overflow > 0:
            remaining.sort(key=lambda entry: entry.last_used_at)
            evict_ids.extend(entry.ua_id for entry in remaining[:overflow])

        evicted: list[str] = []
        seen: set[str] = set()
        for ua_id in evict_ids:
            if ua_id in seen or ua_id not in self._resident_pool:
                continue
            seen.add(ua_id)
            entry = self._resident_pool.pop(ua_id)
            evicted.append(ua_id)
            await self._destroy_resident_ua(entry)
        if evicted:
            logger.info("SIP resident UA pool evicted: %s", evicted)
        return evicted

    def _return_terminal_to_pool(
        self, ua_id: str, terminal: dict, now: Optional[float] = None
    ) -> None:
        """将已确认空闲的 UA 从用例作用域移入常驻池。"""
        self._terminals.pop(ua_id, None)
        self._terminal_owners.pop(ua_id, None)
        self._resident_pool[ua_id] = _ResidentUa(
            ua_id=ua_id,
            terminal=dict(terminal),
            last_used_at=time.monotonic() if now is None else now,
        )

    async def _wait_ua_idle_and_registered(self, ua_id: str) -> bool:
        """轮询确认 UA 无活动呼叫且仍处于 registered（间隔 0.1s，上限 5s）。"""
        if self._client is None:
            return False
        poll_interval = float(UA_IDLE_POLL_INTERVAL)
        if poll_interval <= 0:
            poll_interval = 0.1
        timeout = float(UA_IDLE_TIMEOUT_SECONDS)
        if timeout <= 0:
            attempts = 1
        else:
            attempts = max(1, int(math.ceil(timeout / poll_interval)) + 1)
        for attempt in range(attempts):
            try:
                status = await self._client.get_status(ua_id)
            except Exception as e:
                logger.debug(f"teardown_case: idle status check for {ua_id} failed: {e}")
                status = None
            if self._status_is_registered(status) and self._status_is_idle(status):
                return True
            if attempt + 1 < attempts:
                await asyncio.sleep(poll_interval)
        return False

    async def _clear_ua_signal_events_for_pool(self, ua_id: str) -> bool:
        """返回常驻池前清除该 UA 的历史信令事件，失败则不允许入池。"""
        if self._client is None:
            return False
        try:
            await self._client.clear_signal_events(ua_id)
            return True
        except Exception as e:
            logger.warning(
                f"teardown_case: clear_signal_events failed for UA {ua_id}: {e}"
            )
            return False

    async def _destroy_ua_for_teardown(self, ua_id: str) -> None:
        """teardown 失败路径：销毁终端并清理本地登记，便于下一用例重建。"""
        self._discard_resident_entry(ua_id)
        if self._client is None:
            return
        try:
            await self._client.destroy_terminal(ua_id)
        except Exception as e:
            if "not found" in str(e).lower():
                logger.debug(f"teardown_case: destroy {ua_id}: {e}")
            else:
                logger.warning(f"teardown_case: destroy {ua_id} failed: {e}")

    async def _recreate_terminal(
        self, extension: str, sip_password: str, registrar: str, sip_username: str
    ) -> str:
        self._discard_resident_entry(extension)
        try:
            await self._client.destroy_terminal(extension)
        except Exception as destroy_err:
            if "not found" not in str(destroy_err).lower():
                logger.warning(
                    f"UA {extension} destroy during recreate failed: {destroy_err}"
                )
                raise
        return await self._client.create_terminal(
            extension, sip_password, registrar, username=sip_username
        )

    async def _create_terminal_idempotent(self, extension: str, sip_password: str, registrar: str, sip_username: str) -> str:
        """创建终端；SipManager 中已存在同名 UA 时：已注册且空闲 → 复用；
        未注册、存在活动呼叫或状态查询失败 → 销毁后重建。
        """
        await self._evict_resident_pool()
        try:
            ua_id = await self._client.create_terminal(
                extension, sip_password, registrar, username=sip_username
            )
            self._discard_resident_entry(str(ua_id or extension))
            return ua_id
        except RuntimeError as e:
            if "already exists" not in str(e):
                raise
        logger.info(f"UA {extension} already exists in SipManager, checking status")
        try:
            status = await self._client.get_status(extension)
        except Exception as status_err:
            # 状态查询失败：按不可复用处理，销毁重建（与拆分前一致）
            logger.warning(f"UA {extension} status check failed ({status_err}), attempting recreate")
            return await self._recreate_terminal(
                extension, sip_password, registrar, sip_username
            )

        if self._status_is_registered(status) and self._status_is_idle(status):
            logger.info(f"UA {extension} already registered and idle, reusing")
            self._discard_resident_entry(extension)
            return extension
        if self._status_is_registered(status):
            logger.info(f"UA {extension} exists but has active call(s), recreating")
        else:
            logger.info(f"UA {extension} exists but not registered, recreating")
        return await self._recreate_terminal(
            extension, sip_password, registrar, sip_username
        )

    async def _wait_registered(self, ua_id: str, attempts: int, poll_interval: float, debug_suffix: str = "") -> bool:
        """轮询注册状态，最多 attempts 次"""
        for _ in range(attempts):
            try:
                status = await self._client.get_status(ua_id)
                if status.get("registered") or status.get("status") == "registered":
                    return True
            except Exception as e:
                logger.debug(f"Registration status check failed{debug_suffix}: {e}")
            await asyncio.sleep(poll_interval)
        return False

    async def _register(self, extension: str, password: str, registrar: str, **kwargs) -> dict:
        """注册 SIP 终端并等待注册确认

        具备幂等性：若 SipManager 中已存在同名 UA，则根据状态复用
        （已注册 → 直接成功；存在但未注册 → 先销毁再重建），避免批次内
        多个用例使用同一分机时触发 "UA already exists"。
        """
        registrar = first_registrar(str(registrar))
        self.validate_params("register", kwargs, [])  # kwargs already has required params

        self._require_client()

        register_timeout = kwargs.get("register_timeout", 5.0)
        poll_interval = kwargs.get("poll_interval", 0.5)

        # 硬规则：SIP UA 注册前先校验号码类型（FXS 用户禁止注册为 SIP 账号）。
        await self.assert_sip_registration_number_allowed(
            extension, params=kwargs, log_prefix="[SipTerminal] "
        )

        sip_username, sip_password = await self._resolve_sip_credentials(extension, password)
        self._ensure_terminal_available(extension)
        ua_id = await self._create_terminal_idempotent(extension, sip_password, registrar, sip_username)
        terminal_info = {
            "extension": extension,
            "registrar": registrar,
            "registered": False,
            # 缓存凭据用于 SipManager 重启后自动重新注册（UA 状态丢失恢复）。
            # 存储原始 password（_register 会重新解析 FXS 凭据）和已解析的
            # sip_username/sip_password（供 _reregister_ua_if_cached 快速路径使用）。
            "password": password,
            "sip_username": sip_username,
            "sip_password": sip_password,
        }
        if not self._claim_terminal(ua_id, terminal_info):
            raise RuntimeError(f"UA {ua_id} is in use by another test case")

        registered = await self._wait_registered(ua_id, int(register_timeout / poll_interval), poll_interval)
        if not registered:
            # 增加额外重试（再等 10 秒）
            logger.warning(f"UA {extension} registration not confirmed within {register_timeout}s, retrying with extended timeout...")
            registered = await self._wait_registered(
                ua_id, int(10 / poll_interval), poll_interval, debug_suffix=" during retry"
            )

        if not registered:
            logger.error(f"UA {extension} registration failed after extended retry")
            return {"ua_id": ua_id, "extension": extension, "status": "failed", "registered": False, "error": f"UA {extension} registration not confirmed after extended retry"}

        self._terminals[ua_id]["registered"] = True

        logger.info(f"SIP terminal registered: {extension}")
        return {"ua_id": ua_id, "extension": extension, "status": "registered"}

    async def _get_fxs_credentials(self, extension: str) -> dict | None:
        """查询 IPPBX 数据库获取 FXS 分机的 SIP 账户凭据。

        FXS 模拟分机的 SIP 账户名存储在 num_attribute.fxs_account 字段，
        密码存储在 num_account 表中。若该分机无 fxs_account（纯 SIP 分机），
        返回 None，由调用方保持原逻辑。

        DeviceDb 实例惰性创建并复用，连接池在 teardown 中统一关闭。
        """
        return await self._get_device_db().get_fxs_credentials(extension)

    async def _unregister(self, ua_id: str, **kwargs) -> dict:
        """注销 SIP 终端"""
        self.validate_params("unregister", {"ua_id": ua_id}, ["ua_id"])

        self._require_client()

        await self._client.destroy_terminal(ua_id)
        self._release_terminal(ua_id)
        self._release_calls_for_ua(ua_id)

        logger.info(f"SIP terminal unregistered: {ua_id}")
        return {"ua_id": ua_id, "status": "unregistered"}

    async def _call(self, from_ua: str, to_uri: str, **kwargs) -> dict:
        """发起呼叫"""
        self.validate_params("call", {"from_ua": from_ua, "to_uri": to_uri}, ["from_ua", "to_uri"])

        self._require_client()

        call_id = await self._client.make_call(from_ua, to_uri)
        self._track_call(call_id, from_ua)

        # 等待 SIP 响应到达。原固定 0.5s 等待可能导致信令未完整捕获
        # （IPPBX 处理 INVITE 到返回 180/200 可能需要 1-3s）。改为轮询
        # 信令事件，等待呼叫进入 EARLY/CONNECTING/CONFIRMED 或被拒绝/释放，
        # 确保关键信令已被 pjsua2 回调记录后再返回，避免验证时仅捕获到 INVITE。
        call_timeout = kwargs.get("call_timeout", 10.0)
        await self._wait_for_call_progress(from_ua, timeout=call_timeout)

        logger.info(f"SIP call: {from_ua} -> {to_uri}, call_id={call_id}")
        # 包含 ua_id 字段（= from_ua），供 PhoneStatusVerifier 追踪呼叫状态历史。
        # 此前仅返回 from_ua，而验证器 _extract_status_from_steps 按 ua_id/extension
        # 查找 UA，导致 "calling" 状态未被记录，off_hook/calling 期望无法匹配。
        return {"call_id": call_id, "from_ua": from_ua, "ua_id": from_ua, "to_uri": to_uri, "status": "calling"}

    async def _wait_for_call_progress(self, ua_id: str, timeout: float = 10.0) -> None:
        """轮询 UA 信令事件，等待呼叫进入 EARLY/CONNECTING/CONFIRMED/DISCONNECTED 状态。

        确保关键信令（180/200/ACK/4xx）已被 pjsua2 回调记录到 signal_events，
        避免验证器读取时信令序列不完整（仅捕获到 INVITE）。
        """
        # 呼叫进入 CALLING 即可返回：IP-to-IP 用例的 answer 是后续独立步骤，
        # 若等待 early/connecting/confirmed 会必然烧满 10s 超时；挂机/应答步骤
        # 及收尾信令采集会继续补齐后续 180/200/ACK/BYE 事件。
        terminal_states = {"calling", "early", "connecting", "confirmed", "disconnected", "error"}
        interval = 0.1
        waited = 0.0
        while waited < timeout:
            await asyncio.sleep(interval)
            waited += interval
            try:
                events = await self._client.get_signal_events(ua_id)
                if not isinstance(events, list):
                    events = events.get("events", []) if isinstance(events, dict) else []
                for ev in events:
                    state = ev.get("state", "")
                    if state in terminal_states:
                        logger.info(
                            f"Call progress detected for {ua_id}: state={state} "
                            f"(waited {waited:.1f}s)"
                        )
                        return
            except Exception as e:
                logger.debug(f"_wait_for_call_progress {ua_id} poll error: {e}")
        logger.warning(
            f"Call progress wait timeout ({timeout}s) for {ua_id}, continuing"
        )

    async def _hangup(self, ua_id: str, **kwargs) -> dict:
        """挂断呼叫"""
        self.validate_params("hangup", {"ua_id": ua_id}, ["ua_id"])

        self._require_client()

        # hangup_call 现在在 SipManager 端采集 signal_events 并返回
        result = await self._client._send({"method": "hangup_call", "params": {"ua_id": ua_id}})
        self._release_calls_for_ua(ua_id)

        signal_events = result.get("signal_events", []) if isinstance(result, dict) else []
        logger.info(f"SIP hangup: {ua_id}, signal_events count: {len(signal_events)}")
        return {"ua_id": ua_id, "status": "hung_up", "signal_events": signal_events}

    async def _answer(self, ua_id: str, **kwargs) -> dict:
        """接听呼叫。

        高并发下 SipManager 的 create_ua/INVITE 事件桥接存在数百毫秒延迟，
        call 步骤返回 CALLING 后紧跟的 answer 会抢在来电到达 UA 前执行，
        在 SipManager 侧被记为 "no active call found" 并静默返回（后续
        DTMF/媒体验证才暴露）。这里先有界轮询 UA 是否已出现 call_id（最多
        4s），确保来电已建立再下发应答；无来电时明确报错而不是假成功。
        """
        self.validate_params("answer", {"ua_id": ua_id}, ["ua_id"])

        self._require_client()

        deadline = time.monotonic() + 8.0
        last_status: Any = None
        while True:
            try:
                last_status = await self._client.get_status(ua_id)
            except Exception as exc:  # noqa: BLE001 - UA 尚未就绪时继续轮询
                last_status = {"error": str(exc)}
            if isinstance(last_status, dict) and last_status.get("call_id"):
                break
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    f"UA {ua_id} answer: no incoming call within 8s "
                    f"(status={last_status})"
                )
            await asyncio.sleep(0.05)

        await self._client.answer(ua_id)

        logger.info(f"SIP answer: {ua_id}")
        return {"ua_id": ua_id, "status": "answered"}

    async def _dtmf(self, ua_id: str, digits: Optional[str] = None, **kwargs) -> dict:
        """发送 DTMF；兼容旧参数名 dtmf，缺失时给出可诊断校验错误。"""
        if not digits:
            digits = kwargs.get("dtmf")
        if not isinstance(digits, str) or not digits.strip():
            raise ValueError("SipTerminalPlugin.dtmf missing required params: digits")
        digits = digits.strip()
        self.validate_params("dtmf", {"ua_id": ua_id, "digits": digits}, ["ua_id", "digits"])

        self._require_client()

        await self._client.send_dtmf(ua_id, digits)

        logger.info(f"SIP DTMF: {ua_id} -> {digits}")
        return {"ua_id": ua_id, "digits": digits, "status": "sent"}

    async def _hold(self, ua_id: str, **kwargs) -> dict:
        """保持呼叫"""
        self.validate_params("hold", {"ua_id": ua_id}, ["ua_id"])

        self._require_client()

        await self._client.hold(ua_id)

        logger.info(f"SIP hold: {ua_id}")
        return {"ua_id": ua_id, "status": "hold"}

    async def _unhold(self, ua_id: str, **kwargs) -> dict:
        """取消保持"""
        self.validate_params("unhold", {"ua_id": ua_id}, ["ua_id"])

        self._require_client()

        await self._client.unhold(ua_id)

        logger.info(f"SIP unhold: {ua_id}")
        return {"ua_id": ua_id, "status": "unhold"}

    async def _transfer(self, ua_id: str, target: str, **kwargs) -> dict:
        """盲转"""
        self.validate_params("transfer", {"ua_id": ua_id, "target": target}, ["ua_id", "target"])

        self._require_client()

        await self._client.transfer(ua_id, target)

        logger.info(f"SIP transfer: {ua_id} -> {target}")
        return {"ua_id": ua_id, "target": target, "status": "transferred"}

    async def _status(self, ua_id: str, **kwargs) -> dict:
        """获取终端状态"""
        self.validate_params("status", {"ua_id": ua_id}, ["ua_id"])

        self._require_client()

        status = await self._client.get_status(ua_id)
        return status

    async def get_rtp_stats(self, ua_id: str) -> dict:
        """获取指定 UA 的 RTP 统计信息

        通过 SipClient -> SipManager -> SipUserAgent -> SipMedia 链路获取
        pjsua2 媒体统计，映射为 RtpVerifier 期望的字段格式。

        Returns:
            {"packets_sent": int, "packets_received": int, "packets_lost": int,
             "bytes_sent": int, "bytes_received": int}
            呼叫已结束或统计不可用时返回空 dict。
        """
        if not self._client:
            return {}
        try:
            result = await self._client.get_media_stats(ua_id)
            if not result or not isinstance(result, dict):
                return {}
            tx_pkt = int(result.get("audio_tx_packets", 0) or 0)
            rx_pkt = int(result.get("audio_rx_packets", 0) or 0)
            loss_rate = float(result.get("audio_loss_rate", 0.0) or 0.0)
            total = tx_pkt + rx_pkt
            packets_lost = int(loss_rate * total) if total > 0 else 0
            return {
                "packets_sent": tx_pkt,
                "packets_received": rx_pkt,
                "packets_lost": packets_lost,
                "bytes_sent": int(result.get("audio_tx_bytes", 0) or 0),
                "bytes_received": int(result.get("audio_rx_bytes", 0) or 0),
            }
        except Exception as e:
            logger.warning(f"Failed to get RTP stats for {ua_id}: {e}")
            return {}

    async def _get_signal_events(self, ua_id: str, **kwargs) -> dict:
        """获取指定 UA 已采集的 SIP 信令事件序列

        用于无显式 hangup 步骤的负向场景（如忙音、超时不应答），
        信令事件在呼叫过程中已记录，可通过此动作回读验证。
        """
        self._require_client()

        result = await self._client.get_signal_events(ua_id)
        if isinstance(result, dict):
            events = result.get("events", []) or []
            # FUNC-036：透传 UA 级 DTMF 收号队列，挂机后仍可回读
            dtmf_digits = result.get("dtmf_digits", []) or []
        else:
            events = result if isinstance(result, list) else []
            dtmf_digits = []
        return {"ua_id": ua_id, "signal_events": events, "dtmf_digits": dtmf_digits}

    async def _clear_signal_events(self, ua_id: str, **kwargs) -> dict:
        """清除指定 UA 的全部 SIP 信令事件（用于测试用例间隔离）

        在测试用例开始前调用，清理上一用例残留的信令事件，
        避免跨用例信令泄漏导致验证器误报。
        """
        self._require_client()

        result = await self._client.clear_signal_events(ua_id)
        cleared = result.get("cleared", 0) if isinstance(result, dict) else 0
        logger.info(f"Cleared {cleared} signal events for UA {ua_id}")
        return {"ua_id": ua_id, "cleared": cleared}

    async def _register_forward(self, ua_id: str, target: str, forward_type: str = "unconditional", **kwargs) -> dict:
        """
        登记呼叫前转

        Args:
            ua_id: 终端 ID
            target: 前转目标号码
            forward_type: 前转类型 (unconditional/busy/no_answer)
        """
        self.validate_params("register_forward", {"ua_id": ua_id, "target": target}, ["ua_id", "target"])

        self._require_client()

        # 通过 DTMF 登记无条件前转: *57*target
        if forward_type == "unconditional":
            dtmf_code = f"*57*{target}"
        elif forward_type == "busy":
            dtmf_code = f"*67*{target}"
        elif forward_type == "no_answer":
            dtmf_code = f"*61*{target}"
        else:
            raise ValueError(f"Unsupported forward type: {forward_type}")

        await self._client.send_dtmf(ua_id, dtmf_code)

        logger.info(f"SIP register_forward: {ua_id} -> {target} (type={forward_type})")
        return {
            "ua_id": ua_id,
            "target": target,
            "forward_type": forward_type,
            "dtmf_code": dtmf_code,
            "status": "forward_registered"
        }

    async def _cancel_forward(self, ua_id: str, forward_type: str = "unconditional", **kwargs) -> dict:
        """
        取消呼叫前转

        Args:
            ua_id: 终端 ID
            forward_type: 前转类型 (unconditional/busy/no_answer/all)
        """
        self.validate_params("cancel_forward", {"ua_id": ua_id}, ["ua_id"])

        self._require_client()

        # 通过 DTMF 取消无条件前转: #57#
        if forward_type == "unconditional":
            dtmf_code = "#57#"
        elif forward_type == "busy":
            dtmf_code = "#67#"
        elif forward_type == "no_answer":
            dtmf_code = "#61#"
        elif forward_type == "all":
            dtmf_code = "#57#"
        else:
            raise ValueError(f"Unsupported forward type: {forward_type}")

        await self._client.send_dtmf(ua_id, dtmf_code)

        logger.info(f"SIP cancel_forward: {ua_id} (type={forward_type})")
        return {
            "ua_id": ua_id,
            "forward_type": forward_type,
            "dtmf_code": dtmf_code,
            "status": "forward_cancelled"
        }

    async def _send_feature_code(self, ua_id: str, code: str, **kwargs) -> dict:
        """发送 DTMF 功能码（F210 闹钟 / F211 遇忙回叫 / F217 指定代接 / F218 同组代接）。

        Args:
            ua_id: 终端 ID
            code: 完整 DTMF 功能码（如 ``*55*0830#``、``*59#``、``*11*633001#``、``*11#``）
        """
        self.validate_params("send_feature_code", {"ua_id": ua_id, "code": code}, ["ua_id", "code"])

        self._require_client()

        # 复用 send_dtmf 通道发送功能码（DTMF 字符集已覆盖 * #）
        await self._client.send_dtmf(ua_id, code)

        logger.info(f"SIP feature code: {ua_id} -> {code}")
        return {"ua_id": ua_id, "code": code, "status": "sent"}

    async def teardown_case(self) -> None:
        """结束当前用例作用域：释放 call/UA，常驻池启用时将空闲 UA 移入池中。

        worker 在调用 executor 前执行 ``begin_case()``；ContextVar 会被
        ``asyncio.wait_for`` 等子任务继承，因此注册/呼叫都能归入同一用例。
        用例结束时必须在本作用域内调用本方法，确保异常路径也释放 RTP 端口。

        开关 ``sip_ua_resident_pool=False`` 时完整恢复旧的每用例销毁行为。
        """
        resources = self._case_resources.get()
        if resources is None:
            return
        try:
            if self._resident_pool_enabled():
                await self._teardown_case_with_pool(resources)
            else:
                await self._teardown_case_legacy(resources)
        finally:
            resources.active = False
            self._case_resources.set(None)

    async def _teardown_case_legacy(self, resources: _SipCaseResources) -> None:
        """旧行为（开关关闭）：挂机后直接销毁当前用例的全部 UA。"""
        if resources.calls and self._client is not None:
            for call_id, ua_id in list(resources.calls.items()):
                try:
                    await self._client.hangup(ua_id, call_id=call_id)
                except Exception as e:
                    logger.debug(
                        f"teardown_case: hangup call {call_id} for {ua_id} failed: {e}"
                    )
        elif resources.calls and self._udp_client is not None:
            try:
                await self._udp_client.hangup()
            except Exception as e:
                logger.debug(f"teardown_case: UDP hangup failed: {e}")

        for ua_id in list(resources.terminals):
            if self._terminal_owners.get(ua_id) is not resources:
                continue
            terminal = self._terminals.get(ua_id, {})
            cleaned = False
            if terminal.get("udp") and self._udp_client is not None:
                try:
                    await self._udp_client.unregister()
                    cleaned = True
                except Exception as e:
                    logger.debug(
                        f"teardown_case: UDP unregister {ua_id} failed: {e}"
                    )
            elif self._client is not None:
                try:
                    await self._client.destroy_terminal(ua_id)
                    cleaned = True
                except Exception as e:
                    if "not found" in str(e).lower():
                        cleaned = True
                    else:
                        logger.debug(
                            f"teardown_case: destroy {ua_id} failed (ignored): {e}"
                        )
            if cleaned:
                self._terminals.pop(ua_id, None)
                self._terminal_owners.pop(ua_id, None)
                resources.terminals.discard(ua_id)

    async def _teardown_case_with_pool(self, resources: _SipCaseResources) -> None:
        """挂机并轮询确认空闲+registered 后入池；失败/超时销毁后重建。"""
        hangup_failed_uas: set[str] = set()
        if resources.calls and self._client is not None:
            for call_id, ua_id in list(resources.calls.items()):
                try:
                    await self._client.hangup(ua_id, call_id=call_id)
                except Exception as e:
                    logger.warning(
                        f"teardown_case: hangup call {call_id} for {ua_id} failed: {e}"
                    )
                    hangup_failed_uas.add(str(ua_id))
            resources.calls.clear()
        elif resources.calls and self._udp_client is not None:
            try:
                await self._udp_client.hangup()
            except Exception as e:
                logger.warning(f"teardown_case: UDP hangup failed: {e}")
            resources.calls.clear()

        await self._evict_resident_pool()

        for ua_id in list(resources.terminals):
            if self._terminal_owners.get(ua_id) is not resources:
                resources.terminals.discard(ua_id)
                continue
            terminal = dict(self._terminals.get(ua_id, {}))
            try:
                if terminal.get("udp") or self._client is None:
                    # UDP 探针终端只注销，不进入常驻池。
                    if terminal.get("udp") and self._udp_client is not None:
                        try:
                            await self._udp_client.unregister()
                        except Exception as e:
                            logger.warning(
                                f"teardown_case: UDP unregister {ua_id} failed: {e}"
                            )
                    elif self._client is not None:
                        await self._destroy_ua_for_teardown(ua_id)
                    self._discard_resident_entry(ua_id)
                elif ua_id in hangup_failed_uas:
                    logger.warning(
                        f"teardown_case: destroying UA {ua_id} after hangup failure"
                    )
                    await self._destroy_ua_for_teardown(ua_id)
                elif not terminal.get("registered"):
                    await self._destroy_ua_for_teardown(ua_id)
                elif await self._wait_ua_idle_and_registered(ua_id):
                    if await self._clear_ua_signal_events_for_pool(ua_id):
                        self._return_terminal_to_pool(ua_id, terminal)
                    else:
                        logger.warning(
                            f"teardown_case: UA {ua_id} signal events not cleared; destroying"
                        )
                        await self._destroy_ua_for_teardown(ua_id)
                else:
                    logger.warning(
                        f"teardown_case: UA {ua_id} did not confirm idle+registered within "
                        f"{UA_IDLE_TIMEOUT_SECONDS}s; destroying"
                    )
                    await self._destroy_ua_for_teardown(ua_id)
            finally:
                resources.terminals.discard(ua_id)
                self._terminals.pop(ua_id, None)
                self._terminal_owners.pop(ua_id, None)

        await self._evict_resident_pool()

    # ---- SipUdpClient 回退方法 ----

    # ---- SipUdpClient 方案 B：仅 5 个动作 + 信令探针 ----
    _UDP_SUPPORTED_ACTIONS = {"register", "unregister", "call", "hangup", "answer"}
    _UDP_HANDLERS: dict[str, str] = {
        "register": "_udp_register",
        "call": "_udp_call",
        "unregister": "_udp_unregister",
        "hangup": "_udp_hangup",
        "answer": "_udp_answer",
    }

    async def _execute_udp(self, action: str, **kwargs) -> Any:
        """通过 SipUdpClient 执行 SIP 动作（方案 B：仅信令探针）"""
        from app.protocol.sip.sip_udp_client import SipUdpClient
        udp: SipUdpClient = self._udp_client

        # 埋点：入口日志
        ua_id = kwargs.get("ua_id") or kwargs.get("extension") or kwargs.get("from_ua", "")
        logger.info("SipUdpClient fallback invoked: action=%s, ua_id=%s", action, ua_id)
        self._udp_fallback_count += 1

        method_name = self._UDP_HANDLERS.get(action)
        if method_name is None:
            raise NotImplementedError(
                f"Action '{action}' is not supported via SipUdpClient. "
                "Start SipManager to use full SIP features (DTMF, hold, transfer, etc.)."
            )
        return await getattr(self, method_name)(udp, kwargs)

    @staticmethod
    def _udp_registrar(kwargs: dict, missing_message: str) -> str:
        """registrar 优先取 kwargs，回退到 settings.sip_registrar；都没有则报错"""
        registrar = kwargs.get("registrar")
        if not registrar:
            from app.config import get_settings
            registrar = get_settings().sip_registrar or ""
        registrar = first_registrar(str(registrar))
        if not registrar:
            raise ValueError(missing_message)
        return registrar

    async def _udp_register(self, udp, kwargs: dict) -> dict:
        extension = kwargs.get("extension", "")
        password = kwargs.get("password")
        if not password:
            raise ValueError("password is required for UDP fallback")
        registrar = self._udp_registrar(kwargs, "registrar is required for UDP fallback")
        # 白名单校验（复用 sip_validators；不再为两个纯函数加载整个 sip_manager）
        from app.protocol.sip.sip_validators import validate_registrar
        if not validate_registrar(registrar, self._allowed_registrars):
            raise ValueError(f"Registrar '{registrar}' not in whitelist")

        self._ensure_terminal_available(extension)
        # 硬规则：UDP 回退注册同样必须先校验号码类型（FXS 用户禁止作为 SIP UA）。
        await self.assert_sip_registration_number_allowed(
            extension, params=kwargs, log_prefix="UDP fallback "
        )
        # 与 _register() 一致：FXS 模拟分机需查询真实 SIP 账户名和密码，否则 FXS 分机
        # （如 634997 使用 7634997 凭据）会注册失败（TC-SUP-014 "auto-registration failed"）
        sip_username, sip_password = await self._resolve_sip_credentials(
            extension, password, log_prefix="UDP fallback "
        )

        ok = await udp.register(sip_username, sip_password, registrar)
        if not ok:
            raise RuntimeError(f"Register failed for {extension}")
        terminal_info = {
            "extension": extension,
            "registrar": registrar,
            "registered": True,
            "udp": True,
            # 缓存凭据用于 SipManager 恢复后重新注册
            "password": password,
            "sip_username": sip_username,
            "sip_password": sip_password,
        }
        if not self._claim_terminal(extension, terminal_info):
            raise RuntimeError(f"UA {extension} is in use by another test case")
        return {"ua_id": extension, "extension": extension, "status": "registered"}

    async def _udp_call(self, udp, kwargs: dict) -> dict:
        import re

        from_ua = kwargs.get("from_ua", "")
        to_uri = kwargs.get("to_uri", "")
        callee_match = re.search(r"sip:([^@]+)", to_uri)
        callee_number = callee_match.group(1) if callee_match else to_uri
        # call 的 params 通常不含 registrar（to_uri 已编码主机），但 UDP P2P INVITE
        # 需要独立 registrar 指定 IPPBX 地址（TC-VAS-001）
        registrar = self._udp_registrar(
            kwargs,
            "registrar is required for UDP fallback "
            "(not provided in kwargs nor configured in settings.sip_registrar)",
        )
        from app.protocol.sip.sip_validators import validate_to_uri
        if not validate_to_uri(to_uri, self._allowed_targets):
            raise ValueError(f"Target '{to_uri}' not in whitelist")

        # 使用 P2P 模式（被叫已注册，直接发送 INVITE）
        result = await udp.invite(from_ua, callee_number, registrar)
        if result.event != "answered":
            err_msg = f"{result.event} ({result.message})" if result.message else result.event
            # 401/407/500 多为瞬时问题（SipManager 重启/PBX 抖动），与主路径 _call() 的
            # _wait_for_call_progress 超时继续策略一致，不阻断用例，由后续验证步骤判定
            if getattr(result, 'status_code', None) in (401, 407, 500):
                logger.warning(
                    f"UDP fallback call {from_ua} -> {callee_number} not answered "
                    f"({err_msg}), continuing as non-fatal (transient PBX/SipManager issue)"
                )
            else:
                raise RuntimeError(f"Call failed: {err_msg}")
        call_id = udp.dialog.call_id if udp.dialog else "unknown"
        self._track_call(call_id, from_ua)
        return {"call_id": call_id,
                "from_ua": from_ua, "to_uri": to_uri, "status": "calling"}

    async def _udp_unregister(self, udp, kwargs: dict) -> dict:
        ua_id = kwargs.get("ua_id", "")
        await udp.unregister()
        self._release_terminal(ua_id)
        self._release_calls_for_ua(ua_id)
        return {"ua_id": ua_id, "status": "unregistered"}

    async def _udp_hangup(self, udp, kwargs: dict) -> dict:
        ua_id = kwargs.get("ua_id", "")
        await udp.hangup()
        self._release_calls_for_ua(ua_id)
        return {"ua_id": ua_id, "status": "hung_up"}

    async def _udp_answer(self, udp, kwargs: dict) -> dict:
        await udp.answer(kwargs.get("message", ""))
        return {"ua_id": kwargs.get("ua_id", ""), "status": "answered"}

    # ---- 便捷方法 ----

    async def register_and_call(
        self,
        from_ext: str,
        from_password: str,
        to_ext: str,
        registrar: str,
    ) -> dict:
        """注册并发起呼叫"""
        # 注册主叫
        caller = await self._register(from_ext, from_password, registrar)

        # 发起呼叫
        to_uri = f"sip:{to_ext}@{registrar}"
        call = await self._call(caller["ua_id"], to_uri)

        return {
            "caller": caller,
            "call": call,
        }

    async def two_party_call(
        self,
        ext_a: str,
        password_a: str,
        ext_b: str,
        password_b: str,
        registrar: str,
    ) -> dict:
        """建立双方呼叫"""
        # 注册双方
        ua_a = await self._register(ext_a, password_a, registrar)
        ua_b = await self._register(ext_b, password_b, registrar)

        # A 呼叫 B
        to_uri = f"sip:{ext_b}@{registrar}"
        call = await self._call(ua_a["ua_id"], to_uri)

        return {
            "caller": ua_a,
            "callee": ua_b,
            "call": call,
        }
