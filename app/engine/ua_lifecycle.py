"""
SIP UA 凭证解析与生命周期辅助。

集中处理 SIP 密码来源与“动作前 UA 未注册时自动注册”的复用逻辑。
"""

import asyncio
import inspect
import logging
import re
from dataclasses import dataclass
from typing import Any, Callable, Optional

from app.services.sip_number_policy import FxsSipRegistrationError

logger = logging.getLogger(__name__)

# 兼容旧行为的兜底密码的默认值，仅在未配置任何 SIP 密码时使用。
# M15：实际取 settings.sip_default_password（默认即此值，可用 IPPBX_SIP_DEFAULT_PASSWORD 覆盖）
# 注意：真实注册时 SipTerminalPlugin 会优先从设备库 num_account 读取账号密码，
# 本常量只作为设备库无该账号时的兼容兜底，不得视为账号的真实密码。
COMPAT_SIP_PASSWORD = "ExampleSipPass01"
_compat_password_warned = False


async def _resolve_registration_password(plugin, ua_id: str, fallback: str) -> str:
    """优先使用插件从设备库 num_account 解析出的密码（数据库为准）。"""
    resolver = getattr(plugin, "resolve_register_credentials", None)
    if not callable(resolver):
        return fallback
    try:
        resolved = resolver(ua_id, fallback)
        if inspect.isawaitable(resolved):
            resolved = await resolved
        if isinstance(resolved, (tuple, list)) and len(resolved) == 2 and resolved[1]:
            return str(resolved[1])
    except Exception as exc:  # noqa: BLE001 - 解析失败回退，插件注册入口仍会查库
        logger.debug("resolve_register_credentials(%s) failed: %s", ua_id, exc)
    return fallback


class SipCredentials:
    """SIP 凭证。

    密码解析优先级：
    1. 显式参数（如步骤 params["password"]）
    2. device_config 的 sip_password / password
    3. settings.sip_password
    4. 兼容常量 "ExampleSipPass01"（仅最后一档，并记录一次 warning）
    """

    def __init__(self, password: str, source: str):
        self.password = password
        self.source = source

    @classmethod
    def resolve(
        cls,
        explicit: Optional[str] = None,
        device_config: Optional[dict] = None,
    ) -> "SipCredentials":
        global _compat_password_warned

        if explicit:
            return cls(str(explicit), "explicit")

        device_config = device_config or {}
        for key in ("sip_password", "password"):
            value = device_config.get(key)
            if value:
                return cls(str(value), f"device_config.{key}")

        from app.config import get_settings
        settings = get_settings()
        if settings.sip_password:
            return cls(str(settings.sip_password), "settings.sip_password")

        # 测试里 settings 可能是 SimpleNamespace / MagicMock，取不到字符串时用常量
        fallback = getattr(settings, "sip_default_password", None)
        if not isinstance(fallback, str) or not fallback:
            fallback = COMPAT_SIP_PASSWORD
        if not _compat_password_warned:
            logger.warning(
                "未配置 SIP 密码（device_config/ settings.sip_password 均为空），"
                "使用兼容默认密码（settings.sip_default_password）"
            )
            _compat_password_warned = True
        return cls(fallback, "compat_default")


@dataclass
class RegistrationOutcome:
    """自动注册结果，由 executor 负责写入 step_results / DB。"""

    step_name: str
    status: str
    ua_id: str
    role: str
    duration: float = 0.0
    result: Any = None
    error: Optional[str] = None

    def to_step_result(self) -> dict:
        data = {
            "step": self.step_name,
            "status": self.status,
            "duration": self.duration,
        }
        if self.result is not None:
            data["result"] = self.result
        if self.error is not None:
            data["error"] = self.error
        return data


class SipUaSession:
    """单个测试用例内的 UA 注册会话。"""

    def __init__(
        self,
        registry,
        context,
        test_case,
        *,
        registrar: Optional[str] = None,
        device_config: Optional[dict] = None,
        wait_for_manager: Optional[Callable] = None,
        retry_delay: float = 1.0,
    ):
        from app.config import get_settings

        self.registry = registry
        self.context = context
        self.test_case = test_case
        self.device_config = (
            device_config if device_config is not None
            else (getattr(context, "device_config", None) or {})
        )
        settings = get_settings()
        # 方案A: 优先使用 device_config 中的 sip_registrar，回退到 settings
        self.registrar = (
            registrar
            or (self.device_config.get("sip_registrar") if self.device_config else None)
            or settings.sip_registrar
            or "198.51.100.1:5060"
        )
        # 白名单可能配置多个 registrar（逗号分隔），单个 UA 只能注册到一个地址
        from app.core.sip_registrar import first_registrar

        self.registrar = first_registrar(str(self.registrar)) or str(self.registrar)
        # 多设备对呼：被叫 UA 注册到对端设备（嵌套 callee_device）；本机对呼时为 None，
        # 被叫与主叫共用 registrar/密码（历史行为不变）。
        from app.services.device_config import callee_device_config, resolve_role_registrar

        self.callee_device = callee_device_config(self.device_config)
        self.callee_registrar = (
            resolve_role_registrar(self.callee_device) or None if self.callee_device else None
        )
        self.wait_for_manager = wait_for_manager
        self.retry_delay = retry_delay
        self.registered_uas: set[str] = set()

    def mark_registered(self, ua_id: str) -> None:
        if ua_id:
            self.registered_uas.add(str(ua_id))

    def is_marked(self, ua_id: str) -> bool:
        return str(ua_id) in self.registered_uas

    async def is_registered(self, ua_id: str, status_plugin=None) -> bool:
        """查询 UA 是否已注册；查询异常按未注册处理。"""
        return await self._check_status(ua_id, status_plugin, suppress_errors=True)

    async def _check_status(
        self,
        ua_id: str,
        status_plugin=None,
        *,
        suppress_errors: bool,
    ) -> bool:
        try:
            if status_plugin is not None:
                status = await status_plugin.execute("status", ua_id=ua_id)
            else:
                plugin = self.registry.get("SipTerminal")
                if not plugin or not getattr(plugin, "_client", None):
                    return False
                status = await plugin._client.get_status(ua_id)
            return bool(status.get("registered") or status.get("status") == "registered")
        except Exception:
            if suppress_errors:
                return False
            raise

    async def require_registered(self, ua_id: str, action: str, status_plugin=None) -> None:
        """默认链前置检查：已注册则记录，否则抛出与原逻辑一致的错误。"""
        if self.is_marked(ua_id):
            return
        logger.warning(
            f"UA {ua_id} not registered before {action}, checking registration status..."
        )
        try:
            if await self._check_status(
                ua_id, status_plugin, suppress_errors=False
            ):
                self.mark_registered(ua_id)
                return
            raise RuntimeError(f"UA {ua_id} not registered, cannot execute {action}")
        except Exception as e:
            raise RuntimeError(
                f"UA {ua_id} not registered, cannot execute {action}: {e}"
            )

    async def ensure_before_action(
        self,
        ua_id: str,
        action: str,
        params: dict,
    ) -> list[RegistrationOutcome]:
        """动作前确保 UA 已注册（主叫重试 3 次，被叫 best-effort）。"""
        if self.is_marked(ua_id):
            return []

        plugin = self.registry.get("SipTerminal")
        if not plugin or not getattr(plugin, "_client", None):
            return []

        # FUNC-EXEC-001: SipManager 就绪检测
        if not getattr(plugin._client, "_connected", True):
            logger.info("SipManager not connected, waiting for readiness...")
            ready = await self.wait_for_manager() if self.wait_for_manager else False
            if not ready:
                raise RuntimeError(
                    "SipManager not available after waiting 60s. "
                    "Please ensure ippbx-test-sip.service is running."
                )

        # 先检查是否已在 SipManager 中注册
        if await self.is_registered(ua_id):
            self.mark_registered(ua_id)
            logger.info(f"UA {ua_id} already registered in SipManager")
            return []

        params = params if isinstance(params, dict) else {}
        password = SipCredentials.resolve(
            explicit=params.get("password"),
            device_config=self.device_config,
        ).password
        password = await _resolve_registration_password(plugin, ua_id, password)

        outcomes: list[RegistrationOutcome] = []

        # 1) 先注册主叫（必选，含重试；失败不阻断用例）
        caller_ua = ua_id
        # 硬规则前置：FXS 用户（CSU/TEU/MIU/SIU）不得作为 SIP UA 注册。
        # 规则违反不重试、不降级；插件注册入口还有一次同等校验（双保险）。
        checker = getattr(plugin, "assert_sip_registration_number_allowed", None)
        if callable(checker):
            checked = checker(
                caller_ua,
                test_case=self.test_case,
                params=params,
                log_prefix="[auto-register] ",
            )
            if inspect.isawaitable(checked):
                await checked
        if not self.is_marked(caller_ua):
            outcomes.append(
                await self._register_caller_with_retry(plugin, caller_ua, password)
            )

        # 2) 尽力注册被叫（可选，失败忽略）
        # 多设备对呼：被叫 UA 注册到对端设备（callee_device），密码/域名取对端
        # 配置；本机对呼时与主叫同域同密码（历史行为）。
        callee_ua = None
        if action == "call":
            to_uri = params.get("to_uri", "")
            callee_match = re.search(r'sip:(\d+)@', to_uri)
            if callee_match:
                callee_ua = callee_match.group(1)

        if (
            callee_ua
            and callee_ua != caller_ua
            and not self.is_marked(callee_ua)
        ):
            if self.callee_device:
                # 跨机对呼：密码取对端设备配置；仅 to_password 是被叫侧显式值，
                # 主叫步骤的 password 显式值不能代表对端凭据。
                callee_password = SipCredentials.resolve(
                    explicit=params.get("to_password"),
                    device_config=self.callee_device,
                ).password
            else:
                # 本机对呼：与主叫同密码（仅作为兜底，插件仍以数据库为准）
                callee_password = password
            callee_password = await _resolve_registration_password(
                plugin, callee_ua, callee_password
            )
            outcome = await self._register_callee_best_effort(
                plugin, callee_ua, callee_password,
                registrar=self.callee_registrar or self.registrar,
            )
            if outcome is not None:
                outcomes.append(outcome)

        return outcomes

    async def _register(
        self,
        plugin,
        ua_id: str,
        password: str,
        registrar: Optional[str],
        role: str,
    ) -> RegistrationOutcome:
        """执行一次 REGISTER 并校验返回契约；失败抛异常（由调用方决定重试/降级）。"""
        reg_result = await plugin.execute(
            "register",
            extension=ua_id,
            password=password,
            registrar=registrar or self.registrar,
        )
        # _register 在注册确认超时时返回 status=failed 而非抛异常；不校验会把
        # 未创建的 UA 标记为已注册，后续步骤报 "UA not found"。
        if isinstance(reg_result, dict) and reg_result.get("status") == "failed":
            raise RuntimeError(
                f"UA {ua_id} registration failed: "
                f"{reg_result.get('error', 'registration not confirmed')}"
            )
        self.mark_registered(ua_id)
        return RegistrationOutcome(
            step_name=f"auto_register_{ua_id}",
            status="passed",
            ua_id=ua_id,
            role=role,
            result=reg_result,
        )

    async def _register_caller_with_retry(
        self,
        plugin,
        caller_ua: str,
        password: str,
    ) -> RegistrationOutcome:
        max_attempts = 3
        for attempt in range(1, max_attempts + 1):
            try:
                logger.info(
                    f"Auto-registering caller UA {caller_ua} to {self.registrar} "
                    f"(attempt {attempt}/{max_attempts})"
                )
                return await self._register(
                    plugin, caller_ua, password, self.registrar, "caller"
                )
            except FxsSipRegistrationError:
                # 硬规则违反不重试、不降级为 warning
                raise
            except Exception as e:
                if attempt < max_attempts:
                    logger.warning(
                        f"Caller UA {caller_ua} registration attempt {attempt} "
                        f"failed ({e}), retrying..."
                    )
                    await asyncio.sleep(self.retry_delay)
                else:
                    logger.warning(
                        f"Caller UA {caller_ua} auto-registration failed after "
                        f"{max_attempts} attempts (non-fatal, transient): {e}"
                    )

        return RegistrationOutcome(
            step_name=f"auto_register_{caller_ua}",
            status="warning",
            ua_id=caller_ua,
            role="caller",
            error="caller registration failed (transient, non-fatal)",
        )

    async def _register_callee_best_effort(
        self,
        plugin,
        callee_ua: str,
        password: str,
        registrar: Optional[str] = None,
    ) -> Optional[RegistrationOutcome]:
        try:
            logger.info(
                f"Auto-registering callee UA {callee_ua} to "
                f"{registrar or self.registrar} (best-effort)"
            )
            return await self._register(plugin, callee_ua, password, registrar, "callee")
        except FxsSipRegistrationError as e:
            # 被叫 FXS 用户可被 SIP 主叫呼入，但绝不能自动注册成 SIP UA；
            # 跳过被叫注册（best-effort），由呼叫/验证步骤判定。
            logger.warning(
                f"Callee UA {callee_ua} is FXS user; skip SIP UA auto-registration: {e}"
            )
            return None
        except Exception as e:
            logger.warning(
                f"Callee UA {callee_ua} auto-registration skipped "
                f"(non-fatal, likely non-existent number): {e}"
            )
            return None
