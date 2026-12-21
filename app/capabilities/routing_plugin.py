"""
路由与信令网关配置能力插件

Sprint H-C:
- F306 路由配置：通过 PBXWeb 配置/删除路由，以远端查询结果验证；
  本地路由表仅作为 list_routes 与显式 preview_route 的缓存/演算输入
- F307 信令网关配置：SIP 信令网关的配置与验证
  （本期不进行 SS7/PRI 数字中继仿真，仅保留 SIP 网关配置）

设计原则：
- F306 生产动作必须通过注入或注册表解析的 PBXWeb 兼容插件执行
- 缺少 Web/PBXWeb 路由能力时抛出 DependencyUnavailableError，禁止本地假成功
- 配置/删除必须同时校验应用结果与远端持久化证据，之后才更新本地副本
- 纯本地演算仅通过显式 preview_route 动作提供，不能作为生产验证通过依据
"""

import asyncio
import logging
from typing import Any, Optional

from app.capabilities.base_plugin import BasePlugin
from app.config import setting_or
from app.core.errors import DependencyUnavailableError, WebAutomationError

logger = logging.getLogger(__name__)


# 网管页面 URL（相对于 ippbx_url 根）
SIGNALING_GATEWAY_PATH = "/pbx/views/trunkConfig/signalingGateway"

# 应用按钮选择器（沿用 forwarding_config.py 约定）
APPLY_SELECTOR = "button:has-text('应用')"
ONE_CLICK_APPLY_SELECTOR = "a:has-text('一键应用')"

# F306 使用 PBXWeb 的高层路由动作；基础 WebPage 仅有浏览器原语，不能作为路由后端。
_F306_REQUIRED_WEB_ACTIONS = frozenset(
    {
        "pbx_login",
        "pbx_add_route",
        "pbx_delete_route",
        "pbx_query_route",
        "pbx_one_key_apply_and_verify",
    }
)


class RoutingPlugin(BasePlugin):
    """
    路由与信令网关配置插件。

    F306: 路由前缀 → 出中继映射；通过网管 Web 配置并维护本地副本
    F307: SIP 信令网关配置（本期不含 SS7/PRI 数字中继仿真）
    """

    def __init__(self):
        # 本地路由表：prefix -> {"target": str, "priority": int}
        self._routes: list[dict[str, Any]] = []
        # 信令网关配置：gw_type -> {"local_ip", "remote_ip", "port"}
        self._signaling_gateways: dict[str, dict[str, Any]] = {}

    @property
    def name(self) -> str:
        return "Routing"

    @property
    def description(self) -> str:
        return "路由配置 + 信令网关配置（F306/F307）"

    @property
    def supported_domains(self) -> list[str]:
        return ["trunk", "device_mgmt"]

    @property
    def supported_actions(self) -> list[str]:
        return [
            "configure_route",
            "delete_route",
            "verify_route",
            "preview_route",
            "list_routes",
            "configure_signaling_gateway",
            "verify_signaling_gateway",
        ]

    async def setup(self, **kwargs):
        """初始化"""
        logger.info("RoutingPlugin: Initialized")

    async def teardown(self):
        """清理"""
        self._routes.clear()
        self._signaling_gateways.clear()
        logger.info("RoutingPlugin: Cleaned up")

    async def execute(self, action: str, **kwargs) -> Any:
        """执行动作"""
        handlers = {
            "configure_route": self._configure_route,
            "delete_route": self._delete_route,
            "verify_route": self._verify_route,
            "preview_route": self._preview_route,
            "list_routes": self._list_routes,
            "configure_signaling_gateway": self._configure_signaling_gateway,
            "verify_signaling_gateway": self._verify_signaling_gateway,
        }

        handler = handlers.get(action)
        if not handler:
            raise ValueError(f"Unsupported action: {action}")

        return await handler(**kwargs)

    # ====================================================================
    # F306 路由配置
    # ====================================================================

    def _require_route_web_plugin(self, web_plugin: Optional[Any]) -> Any:
        """解析并校验 PBXWeb 兼容依赖，缺失时 fail-closed。"""
        plugin = web_plugin if web_plugin is not None else self._get_peer("PBXWeb", "WebPage")
        if plugin is None or not callable(getattr(plugin, "execute", None)):
            raise DependencyUnavailableError(
                "F306 requires an available PBXWeb-compatible web_plugin",
                details={"missing_dependency": "PBXWeb/WebPage"},
            )

        supported_actions = getattr(plugin, "supported_actions", None)
        if supported_actions is not None:
            missing = _F306_REQUIRED_WEB_ACTIONS.difference(supported_actions)
            if missing:
                raise DependencyUnavailableError(
                    "F306 requires PBXWeb route actions; the resolved Web/PBXWeb plugin is insufficient",
                    details={
                        "plugin": getattr(plugin, "name", type(plugin).__name__),
                        "missing_actions": sorted(missing),
                    },
                )
        return plugin

    @staticmethod
    async def _web_execute(web_plugin: Any, action: str, **kwargs) -> Any:
        """执行 Web 动作并拒绝空结果、False 与显式失败状态。"""
        try:
            result = await web_plugin.execute(action, **kwargs)
        except (DependencyUnavailableError, WebAutomationError):
            raise
        except Exception as exc:
            if "Browser not initialized" in str(exc):
                raise DependencyUnavailableError(
                    "F306 Web backend is not initialized",
                    details={"action": action},
                ) from exc
            raise WebAutomationError(
                f"F306 web action '{action}' failed: {exc}",
                details={"action": action},
            ) from exc

        failed_statuses = {"failed", "error", "login_failed", "unavailable"}
        if (
            result is False
            or result is None
            or (isinstance(result, dict) and result.get("status") in failed_statuses)
            or (isinstance(result, dict) and result.get("success") is False)
            or (isinstance(result, dict) and result.get("ok") is False)
        ):
            raise WebAutomationError(
                f"F306 web action '{action}' returned no success evidence",
                details={"action": action},
            )
        return result

    @classmethod
    async def _web_login(
        cls,
        web_plugin: Any,
        *,
        device_id: str,
        ippbx_url: str,
        username: str | None,
        password: str | None,
    ) -> None:
        result = await cls._web_execute(
            web_plugin,
            "pbx_login",
            device_id=device_id,
            url=ippbx_url,
            username=username,
            password=password,
        )
        if not isinstance(result, dict) or result.get("status") != "logged_in":
            raise WebAutomationError(
                "F306 login evidence is missing",
                details={"expected_status": "logged_in"},
            )

    @classmethod
    async def _web_apply_and_verify(cls, web_plugin: Any, *, device_id: str) -> None:
        result = await cls._web_execute(
            web_plugin,
            "pbx_one_key_apply_and_verify",
            device_id=device_id,
        )
        if (
            not isinstance(result, dict)
            or result.get("one_key_applied") is not True
            or result.get("verified") is not True
        ):
            raise WebAutomationError(
                "F306 one-key apply verification evidence is missing",
                details={"expected": {"one_key_applied": True, "verified": True}},
            )

    @staticmethod
    def _route_field(row: dict[str, Any], *aliases: str) -> Any:
        normalized = {
            str(key).strip().lower().replace("_", "").replace(" ", ""): value
            for key, value in row.items()
        }
        for alias in aliases:
            key = alias.strip().lower().replace("_", "").replace(" ", "")
            if key in normalized:
                return normalized[key]
        return None

    @classmethod
    def _normalize_remote_route(cls, row: Any) -> dict[str, Any]:
        if not isinstance(row, dict):
            raise WebAutomationError(
                "F306 route query evidence contains a non-object row",
                details={"row_type": type(row).__name__},
            )
        name = cls._route_field(row, "name", "route_name", "routeName", "路由名称", "路由名", "名称")
        prefix = cls._route_field(row, "prefix", "called_prefix", "calledPrefix", "前缀", "字冠")
        target = cls._route_field(
            row,
            "target",
            "trunk",
            "trunk_name",
            "trunkName",
            "中继",
            "出中继",
            "中继名称",
        )
        priority = cls._route_field(row, "priority", "优先级")
        try:
            normalized_priority = int(priority)
        except (TypeError, ValueError) as exc:
            raise WebAutomationError(
                "F306 route query evidence has no valid priority",
                details={"row": row},
            ) from exc
        if prefix is None or target is None or normalized_priority < 1:
            raise WebAutomationError(
                "F306 route query evidence is missing prefix/target/priority",
                details={"row": row},
            )
        return {
            "name": "" if name is None else str(name).strip(),
            "prefix": str(prefix).strip(),
            "target": str(target).strip(),
            "priority": normalized_priority,
        }

    @classmethod
    def _parse_remote_routes(cls, result: Any) -> list[dict[str, Any]]:
        if not isinstance(result, dict) or not isinstance(result.get("rows"), list):
            raise WebAutomationError(
                "F306 route query evidence must contain a rows list",
                details={"result_type": type(result).__name__},
            )
        rows = result["rows"]
        count = result.get("count")
        if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count != len(rows)):
            raise WebAutomationError(
                "F306 route query evidence count does not match rows",
                details={"count": count, "row_count": len(rows)},
            )
        return [cls._normalize_remote_route(row) for row in rows]

    @classmethod
    async def _query_remote_routes(
        cls,
        web_plugin: Any,
        *,
        device_id: str,
        name: str = "",
    ) -> list[dict[str, Any]]:
        kwargs: dict[str, Any] = {"device_id": device_id}
        if name:
            kwargs["name"] = name
        result = await cls._web_execute(web_plugin, "pbx_query_route", **kwargs)
        return cls._parse_remote_routes(result)

    @staticmethod
    def _matching_remote_routes(
        rows: list[dict[str, Any]],
        *,
        prefix: str,
        target: Optional[str] = None,
        name: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        return [
            row
            for row in rows
            if row["prefix"] == prefix
            and (target is None or row["target"] == target)
            and (name is None or row["name"] == name)
        ]

    @staticmethod
    def _select_route_match(
        rows: list[dict[str, Any]],
        called_number: str,
    ) -> Optional[dict[str, Any]]:
        candidates = [row for row in rows if called_number.startswith(row["prefix"])]
        if not candidates:
            return None
        return min(candidates, key=lambda row: (row["priority"], -len(row["prefix"])))

    async def _configure_route(
        self,
        prefix: str,
        target: str,
        priority: int = 1,
        web_plugin: Optional[Any] = None,
        ippbx_url: str = "http://198.51.100.1",
        ippbx_user: str | None = None,
        ippbx_password: str | None = None,
        apply_wait: float = 2.0,
        name: Optional[str] = None,
        device_id: str = "default",
        **kwargs,
    ) -> bool:
        """F306: 通过 PBXWeb 配置路由，并验证远端持久化证据。

        Args:
            prefix: 被叫号码前缀（如 "86" "0" "9"）
            target: 出中继名称（如 "SipTrunk-1" "E1-SS7-1"）
            priority: 路由优先级（数字越小优先级越高）
            web_plugin: 注入的 PBXWeb 兼容插件；省略时从注册表解析
            ippbx_url / ippbx_user / ippbx_password: 网管登录信息
            apply_wait: 兼容旧调用参数；PBXWeb 动作自行等待应用完成
            name: 网管路由名称；默认根据 prefix/target 生成
            device_id: PBXWeb 会话标识

        Raises:
            DependencyUnavailableError: Web/PBXWeb 路由依赖不可用
            WebAutomationError: Web 执行或证据校验失败
        """
        del apply_wait  # PBXWeb 的 apply-and-verify 动作负责等待与验证。
        web_plugin = self._require_route_web_plugin(web_plugin)
        ippbx_user = setting_or(ippbx_user, "device_web_user")
        ippbx_password = setting_or(ippbx_password, "device_web_password")
        if not isinstance(prefix, str) or not prefix or not isinstance(target, str) or not target:
            logger.error(f"F306 configure_route: prefix/target empty prefix={prefix} target={target}")
            return False
        if not isinstance(priority, int) or isinstance(priority, bool) or priority < 1:
            logger.warning(f"F306 configure_route: invalid priority {priority}, fallback to 1")
            priority = 1
        if not isinstance(device_id, str) or not device_id:
            logger.error("F306 configure_route: empty device_id")
            return False

        route_name = str(name).strip() if name is not None else ""
        if not route_name:
            route_name = f"route-{prefix}-{target}"

        await self._web_login(
            web_plugin,
            device_id=device_id,
            ippbx_url=ippbx_url,
            username=ippbx_user,
            password=ippbx_password,
        )
        added = await self._web_execute(
            web_plugin,
            "pbx_add_route",
            device_id=device_id,
            name=route_name,
            prefix=prefix,
            trunk=target,
            priority=priority,
        )
        if (
            not isinstance(added, dict)
            or added.get("added") is not True
            or added.get("name") != route_name
        ):
            raise WebAutomationError(
                "F306 add-route evidence is missing",
                details={"expected": {"name": route_name, "added": True}},
            )

        await self._web_apply_and_verify(web_plugin, device_id=device_id)
        remote_routes = await self._query_remote_routes(web_plugin, device_id=device_id, name=route_name)
        persisted = self._matching_remote_routes(
            remote_routes,
            prefix=prefix,
            target=target,
            name=route_name,
        )
        if not persisted or persisted[0]["priority"] != priority:
            raise WebAutomationError(
                "F306 configure_route did not return persisted route evidence",
                details={"name": route_name, "prefix": prefix, "target": target, "priority": priority},
            )

        # 只有在网管执行、生效验证、远端查询都通过后，才更新本地副本。
        self._routes = [
            route
            for route in self._routes
            if not (route["prefix"] == prefix and route["target"] == target)
        ]
        self._routes.append({"prefix": prefix, "target": target, "priority": priority})
        self._routes.sort(key=lambda route: (route["priority"], len(route["prefix"])))

        logger.info(
            f"F306 route configured and verified: name={route_name} prefix={prefix} "
            f"target={target} priority={priority}"
        )
        return True

    async def _delete_route(
        self,
        prefix: str,
        target: Optional[str] = None,
        web_plugin: Optional[Any] = None,
        ippbx_url: str = "http://198.51.100.1",
        ippbx_user: str | None = None,
        ippbx_password: str | None = None,
        apply_wait: float = 2.0,
        name: Optional[str] = None,
        device_id: str = "default",
        **kwargs,
    ) -> bool:
        """F306: 通过 PBXWeb 删除路由，并验证远端已不存在。"""
        del apply_wait
        web_plugin = self._require_route_web_plugin(web_plugin)
        ippbx_user = setting_or(ippbx_user, "device_web_user")
        ippbx_password = setting_or(ippbx_password, "device_web_password")
        if not isinstance(prefix, str) or not prefix:
            logger.error("F306 delete_route: empty prefix")
            return False
        if target is not None and (not isinstance(target, str) or not target):
            logger.error("F306 delete_route: empty target")
            return False
        if not isinstance(device_id, str) or not device_id:
            logger.error("F306 delete_route: empty device_id")
            return False
        route_name = str(name).strip() if name is not None else ""

        await self._web_login(
            web_plugin,
            device_id=device_id,
            ippbx_url=ippbx_url,
            username=ippbx_user,
            password=ippbx_password,
        )
        remote_routes = await self._query_remote_routes(
            web_plugin,
            device_id=device_id,
            name=route_name,
        )
        candidates = self._matching_remote_routes(
            remote_routes,
            prefix=prefix,
            target=target,
            name=route_name or None,
        )
        if not candidates:
            logger.info(f"F306 delete_route: remote route not found prefix={prefix} target={target}")
            return False

        deleted_names: list[str] = []
        for route in candidates:
            deleted_name = route["name"]
            if not deleted_name:
                raise WebAutomationError(
                    "F306 delete-route evidence has no route name",
                    details={"route": route},
                )
            deleted = await self._web_execute(
                web_plugin,
                "pbx_delete_route",
                device_id=device_id,
                name=deleted_name,
            )
            if (
                not isinstance(deleted, dict)
                or deleted.get("deleted") is not True
                or deleted.get("name") != deleted_name
            ):
                raise WebAutomationError(
                    "F306 delete-route evidence is missing",
                    details={"expected": {"name": deleted_name, "deleted": True}},
                )
            deleted_names.append(deleted_name)

        await self._web_apply_and_verify(web_plugin, device_id=device_id)
        remaining = await self._query_remote_routes(web_plugin, device_id=device_id)
        still_present = self._matching_remote_routes(
            remaining,
            prefix=prefix,
            target=target,
            name=route_name or None,
        )
        if still_present:
            raise WebAutomationError(
                "F306 delete_route did not return absence evidence",
                details={"prefix": prefix, "target": target, "remaining": still_present},
            )

        before = len(self._routes)
        self._routes = [
            route
            for route in self._routes
            if not (
                route["prefix"] == prefix
                and (target is None or route["target"] == target)
            )
        ]
        logger.info(
            f"F306 routes deleted and verified: names={deleted_names} "
            f"local_removed={before - len(self._routes)}"
        )
        return True

    async def _verify_route(
        self,
        called_number: str,
        web_plugin: Optional[Any] = None,
        ippbx_url: str = "http://198.51.100.1",
        ippbx_user: str | None = None,
        ippbx_password: str | None = None,
        device_id: str = "default",
        **kwargs,
    ) -> str:
        """F306: 查询 PBXWeb 远端路由并验证被叫号码的出中继。

        Returns:
            匹配的出中继名称；远端查询成功但无匹配时返回空字符串。
        """
        web_plugin = self._require_route_web_plugin(web_plugin)
        ippbx_user = setting_or(ippbx_user, "device_web_user")
        ippbx_password = setting_or(ippbx_password, "device_web_password")
        if not isinstance(called_number, str) or not called_number:
            logger.warning("F306 verify_route: empty called_number")
            return ""
        if not isinstance(device_id, str) or not device_id:
            logger.error("F306 verify_route: empty device_id")
            return ""

        await self._web_login(
            web_plugin,
            device_id=device_id,
            ippbx_url=ippbx_url,
            username=ippbx_user,
            password=ippbx_password,
        )
        remote_routes = await self._query_remote_routes(web_plugin, device_id=device_id)
        matched = self._select_route_match(remote_routes, called_number)
        if matched is None:
            logger.info(f"F306 verify_route: remote no match for {called_number}")
            return ""

        logger.info(f"F306 verify_route: remote {called_number} -> {matched['target']}")
        return matched["target"]

    async def _preview_route(
        self,
        prefix: str,
        target: str,
        priority: int = 1,
        called_number: str = "",
        **kwargs,
    ) -> dict:
        """显式纯本地预览：不调用 Web，不修改生产副本，也不能作为验证通过。"""
        if not isinstance(prefix, str) or not prefix or not isinstance(target, str) or not target:
            raise ValueError("preview_route requires non-empty prefix and target")
        if not isinstance(priority, int) or isinstance(priority, bool) or priority < 1:
            priority = 1

        proposed = {"prefix": prefix, "target": target, "priority": priority}
        routes = [
            dict(route)
            for route in self._routes
            if not (route["prefix"] == prefix and route["target"] == target)
        ]
        routes.append(proposed)
        routes.sort(key=lambda route: (route["priority"], len(route["prefix"])))
        matched = self._select_route_match(routes, called_number) if called_number else None
        return {
            "preview": True,
            "configured": False,
            "verified": False,
            "source": "local_preview",
            "routes": routes,
            "target": matched["target"] if matched else "",
        }

    async def _list_routes(self, **kwargs) -> dict:
        """F306: 列出本地缓存路由；这不是远端配置验证证据。"""
        return {
            "routes": list(self._routes),
            "total": len(self._routes),
        }

    # ====================================================================
    # F307 信令网关配置
    # ====================================================================

    async def _configure_signaling_gateway(
        self,
        local_ip: str,
        remote_ip: str,
        port: int = 5060,
        gw_type: str = "sip",
        web_plugin: Optional[Any] = None,
        ippbx_url: str = "http://198.51.100.1",
        ippbx_user: str | None = None,
        ippbx_password: str | None = None,
        apply_wait: float = 2.0,
        **kwargs,
    ) -> bool:
        """F307: 配置信令网关。

        Args:
            local_ip: 本地信令 IP
            remote_ip: 对端信令 IP
            port: 信令端口（SIP 默认 5060）
            gw_type: 信令网关类型（本期仅支持 "sip"）
            web_plugin: WebPagePlugin 实例（可选）
        """
        ippbx_user = setting_or(ippbx_user, "device_web_user")
        ippbx_password = setting_or(ippbx_password, "device_web_password")
        gw_type = gw_type.lower()
        if gw_type != "sip":
            logger.error(
                f"F307 configure_signaling_gateway: invalid gw_type={gw_type}, "
                f"only 'sip' is supported in this phase (SS7/PRI trunk signaling "
                f"simulation is not implemented; trunk calls are tested by dialing "
                f"prefix via SipTerminal against a real interconnected IPPBX)"
            )
            return False
        if not local_ip or not remote_ip:
            logger.error(
                f"F307 configure_signaling_gateway: ip empty local={local_ip} remote={remote_ip}"
            )
            return False
        if not (1 <= port <= 65535):
            logger.warning(f"F307 configure_signaling_gateway: invalid port {port}, fallback 5060")
            port = 5060

        web_status = "skipped"
        if web_plugin is not None:
            try:
                launch = await web_plugin.execute("launch", url=ippbx_url)
                page_id = launch["page_id"]
                await web_plugin.execute(
                    "login",
                    page_id=page_id,
                    url=f"{ippbx_url}/pbx/views/login",
                    username=ippbx_user,
                    password=ippbx_password,
                )
                try:
                    await web_plugin.execute(
                        "navigate",
                        page_id=page_id,
                        url=f"{ippbx_url}{SIGNALING_GATEWAY_PATH}",
                    )
                    # 选择网关类型 Tab
                    await web_plugin.execute(
                        "click", page_id=page_id, selector=f"a:has-text('{gw_type.upper()}')"
                    )
                    await web_plugin.execute(
                        "fill",
                        page_id=page_id,
                        selector="input[name='localIp']",
                        value=local_ip,
                    )
                    await web_plugin.execute(
                        "fill",
                        page_id=page_id,
                        selector="input[name='remoteIp']",
                        value=remote_ip,
                    )
                    await web_plugin.execute(
                        "fill",
                        page_id=page_id,
                        selector="input[name='port']",
                        value=str(port),
                    )
                    await web_plugin.execute("click", page_id=page_id, selector=APPLY_SELECTOR)
                    await asyncio.sleep(apply_wait)
                    await web_plugin.execute("click", page_id=page_id, selector=ONE_CLICK_APPLY_SELECTOR)
                    await asyncio.sleep(apply_wait)
                    web_status = "applied"
                finally:
                    try:
                        await web_plugin.execute("close", page_id=page_id)
                    except Exception as e:  # noqa: BLE001
                        logger.warning(f"F307 close page failed: {e}")
            except Exception as e:  # noqa: BLE001
                logger.error(f"F307 web automation failed: {e}", exc_info=True)
                return False

        # 更新本地副本
        self._signaling_gateways[gw_type] = {
            "local_ip": local_ip,
            "remote_ip": remote_ip,
            "port": port,
            "active": True,
        }
        logger.info(
            f"F307 signaling gateway configured: type={gw_type} "
            f"local={local_ip} remote={remote_ip}:{port} web={web_status}"
        )
        return True

    async def _verify_signaling_gateway(
        self,
        gw_type: str,
        **kwargs,
    ) -> dict:
        """F307: 校验信令网关配置。

        Args:
            gw_type: 信令网关类型（本期仅支持 "sip"）

        Returns:
            {"configured": bool, "config": dict|None}
        """
        gw_type = gw_type.lower()
        cfg = self._signaling_gateways.get(gw_type)
        if not cfg:
            return {"configured": False, "config": None, "gw_type": gw_type}
        return {
            "configured": True,
            "config": cfg,
            "gw_type": gw_type,
        }
