"""
PBX 网管自动化能力插件
继承 WebPagePlugin，复用 Playwright 原语，新增 PBX 专属 action
"""
import asyncio
import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import yaml

from app.capabilities.web_page_plugin import WebPagePlugin
from app.config import setting_or
from app.web.login_flow import resolve_pbx_credentials
from app.web.scenarios import PBXScenarioOrchestrator
from app.web.session import PBXSession, PBXSessionManager

logger = logging.getLogger(__name__)

# 一次 evaluate 同时读取 title/URL/正文/DOM，避免多次读取跨越导航状态。
# 不读取 input.value，防止把登录密码或其它敏感表单值写入测试证据。
_WEB_CONTEXT_SCRIPT = """() => {
  const clean = (value, limit) => String(value || '').replace(/\\s+/g, ' ').trim().slice(0, limit);
  const body = document.body || {};
  const elements = Array.from(document.querySelectorAll(
    'h1,h2,h3,button,input,select,textarea,a,table,[role="button"],[role="link"]'
  )).filter((el) => {
    const style = window.getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0;
  }).slice(0, 120).map((el) => {
    const id = clean(el.id, 120);
    const name = clean(el.name, 120);
    const tag = clean(el.tagName, 40).toLowerCase();
    const selector = id ? `${tag}#${id}` : name ? `${tag}[name="${name}"]` : tag;
    return {
      selector,
      found: true,
      tag,
      id,
      name,
      type: clean(el.type, 40),
      text: clean(el.innerText || el.textContent, 160),
      placeholder: clean(el.placeholder, 160),
      checked: el.type === 'checkbox' || el.type === 'radio' ? Boolean(el.checked) : undefined
    };
  });
  const pageText = clean(body.innerText || body.textContent, 20000);
  return {
    page_title: clean(document.title, 500),
    url: clean(window.location.href, 2000),
    page_text: pageText,
    dom_elements: elements,
    dom_summary: {
      element_count: elements.length,
      truncated: elements.length >= 120,
      text_length: pageText.length
    }
  };
}"""


class PBXWebPlugin(WebPagePlugin):
    """PBX 网管自动化插件

    继承 WebPagePlugin，复用其 Playwright 初始化、browser/context 管理。
    新增 30+ PBX 专属 action，路由到对应页面对象方法或场景编排方法。
    """

    def __init__(self):
        super().__init__()
        self._session_mgr = PBXSessionManager()
        self._selectors: dict = {}
        self._last_device_id: Optional[str] = None

    # ===== 元信息 =====
    @property
    def name(self) -> str:
        return "PBXWeb"

    @property
    def description(self) -> str:
        return "IPPBX PBX 网管自动化：页面操作、依赖编排、生效处理"

    @property
    def supported_domains(self) -> list[str]:
        return [
            "device_mgmt", "security", "auto_attendant", "route_config",
            "trunk_config", "logging", "maintenance", "base_config",
            "user_config", "system_status", "call_trace", "sys_tools",
        ]

    @property
    def supported_actions(self) -> list[str]:
        return super().supported_actions + [
            "pbx_login", "pbx_logout", "pbx_navigate", "pbx_apply",
            "pbx_apply_and_verify",
            "pbx_one_key_apply", "pbx_one_key_apply_and_verify",
            "pbx_one_key_reboot", "pbx_screenshot",
            "pbx_add_number", "pbx_delete_number", "pbx_query_number",
            "pbx_set_number_state",
            "pbx_add_route", "pbx_delete_route", "pbx_query_route",
            "pbx_setup_route",
            "pbx_setup_ss7_trunk", "pbx_add_fxo_trunk", "pbx_query_trunk",
            "pbx_setup_aa", "pbx_add_holiday",
            "pbx_add_admin_user", "pbx_add_admin_group",
            "pbx_delete_admin_group", "pbx_delete_admin_user",
            "pbx_set_remote_config",
            "pbx_add_white_list", "pbx_disable_white_list", "pbx_delete_white_list",
            "pbx_query_admin_group", "pbx_query_admin_user",
            "pbx_query_remote_config", "pbx_query_white_list",
            "pbx_query_alarm", "pbx_query_operation_log", "pbx_query_cdr",
            "pbx_get_device_status", "pbx_get_call_status",
            "pbx_backup", "pbx_restore", "pbx_ping", "pbx_sync_time",
            "pbx_standard_setup", "pbx_cleanup", "pbx_batch_provision",
            "pbx_setup_security",
            "pbx_call_page_method",
        ]

    # ===== 初始化 =====
    async def setup(self, **kwargs):
        """初始化：父类 setup 加载选择器配置"""
        await super().setup(**kwargs)
        sel_path = Path(__file__).parent.parent / "web" / "selectors.yaml"
        if sel_path.exists():
            with open(sel_path, "r", encoding="utf-8") as f:
                self._selectors = yaml.safe_load(f) or {}
            logger.info(f"PBX selectors loaded from {sel_path}")
        else:
            logger.warning(f"PBX selectors not found: {sel_path}")

    async def teardown(self):
        """关闭批次内全部 PBX 会话，再释放共享浏览器。"""
        sessions = self._session_mgr.drain()
        try:
            for session in sessions:
                await self._close_session(session)
        finally:
            await super().teardown()

    # ===== Action 路由 =====
    async def execute(self, action: str, **kwargs) -> Any:
        """统一 action 路由；页面证据由执行器通过 capture_context 显式采集。"""
        if action in super().supported_actions:
            return await super().execute(action, **kwargs)

        # 约定：动作 pbx_xxx → 方法 _pbx_xxx，声明与分派保持单一来源。
        # 绑定方法表缓存到实例，避免每次 execute 重建 48 项字典。
        handlers = self.__dict__.get("_pbx_action_handlers")
        if handlers is None:
            handlers = {
                action: getattr(self, f"_{action}")
                for action in self.supported_actions
                if action.startswith("pbx_")
            }
            self.__dict__["_pbx_action_handlers"] = handlers

        handler = handlers.get(action)
        if not handler:
            raise ValueError(f"Unsupported action: {action}")
        if kwargs.get("device_id"):
            self._last_device_id = str(kwargs["device_id"])
        from app.core.web_session import web_session_guard

        async with web_session_guard():
            return await handler(**kwargs)

    @staticmethod
    def _safe_evidence_name(value: str) -> str:
        name = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "web")).strip("._")
        return name[:120] or "web"

    async def capture_context(
        self,
        device_id: Optional[str] = None,
        page_id: Optional[str] = None,
        *,
        action: str = "case_end",
        name: Optional[str] = None,
        screenshot_path: Optional[str] = None,
    ) -> dict:
        """采集 PBXWeb 页面证据，供 step_results/device_config 与验证器共同消费。

        采集失败只写入 ``collection_error``/``screenshot_error``，不把已成功的业务动作
        改判为失败。显式截图动作复用其 ``path``，避免同一动作重复截图。
        """
        session = None
        page = None
        resolved_device_id = str(device_id) if device_id else None
        resolved_page_id = str(page_id) if page_id else None

        if resolved_device_id:
            self._last_device_id = resolved_device_id
            try:
                session = self._get_session(resolved_device_id)
            except Exception as exc:
                return {
                    "action": action,
                    "session_id": f"pbx-session:{resolved_device_id}",
                    "page_id": resolved_page_id,
                    "collection_error": str(exc),
                    "captured_at": datetime.now(timezone.utc).isoformat(),
                }
            page = getattr(session, "page", None)
            resolved_page_id = f"pbx-page:{id(page)}" if page is not None else resolved_page_id
            session_id = f"pbx-session:{resolved_device_id}"
        elif resolved_page_id or not self._session_mgr.get(self._last_device_id or ""):
            if not resolved_page_id and self._pages:
                resolved_page_id = next(reversed(self._pages))
            page = self._pages.get(resolved_page_id)
            session_id = "webpage-session"
        else:
            resolved_device_id = self._last_device_id
            session = self._get_session(resolved_device_id)
            page = getattr(session, "page", None)
            resolved_page_id = f"pbx-page:{id(page)}" if page is not None else resolved_page_id
            session_id = f"pbx-session:{resolved_device_id}"

        web_context = {
            "action": action,
            "session_id": session_id,
            "page_id": resolved_page_id,
            "captured_at": datetime.now(timezone.utc).isoformat(),
        }
        if page is None:
            web_context["collection_error"] = "Web page is not available"
            return web_context

        try:
            snapshot = await page.evaluate(_WEB_CONTEXT_SCRIPT)
            if not isinstance(snapshot, dict):
                raise ValueError("Web context snapshot is not a dict")
            for key in ("page_title", "url", "page_text", "dom_elements", "dom_summary"):
                if key in snapshot:
                    web_context[key] = snapshot[key]
        except Exception as exc:
            logger.warning("PBXWeb context collection failed (action=%s): %s", action, exc)
            web_context["collection_error"] = str(exc)

        if screenshot_path:
            web_context["screenshot_path"] = str(screenshot_path)
        else:
            timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            base_name = name or resolved_device_id or resolved_page_id or "web"
            filename = f"{self._safe_evidence_name(base_name)}_{self._safe_evidence_name(action)}_{timestamp}.png"
            filepath = os.path.join(self._screenshot_dir, filename)
            try:
                os.makedirs(self._screenshot_dir, exist_ok=True)
                await page.screenshot(path=filepath, full_page=True)
                web_context["screenshot_path"] = filepath
            except Exception as exc:
                logger.warning("PBXWeb screenshot failed (action=%s): %s", action, exc)
                web_context["screenshot_error"] = str(exc)
        return web_context

    # ===== 会话管理辅助 =====
    def _get_or_create_session(
        self, device_id: str, base_url: str,
        username: str, password: str,
    ) -> PBXSession:
        device_id = str(device_id)
        session = self._session_mgr.get_or_create(
            device_id, base_url, username, password
        )
        # 注入 SSH 插件供 ConfigApplier 做配置生效验证（替代 web 层反查全局注册表）
        if session.ssh_plugin is None:
            session.ssh_plugin = self._get_peer("SshPlugin", "Ssh")
        return session

    async def _close_session(self, session: PBXSession) -> None:
        """关闭单个会话资源；即使浏览器已失效也必须清空本地引用。"""
        try:
            if session.page is not None:
                try:
                    await session.page.close()
                except Exception as exc:
                    logger.debug("PBX session page close failed: %s", exc)
            if session.context is not None:
                try:
                    await session.context.close()
                except Exception as exc:
                    logger.debug("PBX session context close failed: %s", exc)
        finally:
            try:
                from app.core.web_session import clear_active_web_page

                clear_active_web_page(getattr(session, "page", None))
            except Exception:
                pass
            session.invalidate_browser_resources()

    async def _ensure_session_page(self, session: PBXSession) -> None:
        """确保 session 有属于当前 browser 的可用 page。"""
        if not self._browser_is_connected():
            raise RuntimeError("Browser not initialized")
        if session.has_page_for_browser(self._browser):
            try:
                from app.core.web_session import set_active_web_page

                set_active_web_page(session.page)
            except Exception:
                pass
            return

        # 页面关闭、context 与 page 不一致，或 browser 已被上一批次 teardown，
        # 都不能继续复用旧对象；重建时一并关闭残留资源。
        await self._close_session(session)
        session.context = await self._browser.new_context()
        try:
            session.page = await session.context.new_page()
        except Exception:
            await self._close_session(session)
            raise
        session.browser = self._browser
        try:
            from app.core.web_session import set_active_web_page

            set_active_web_page(session.page)
        except Exception:
            pass

    def _get_session(self, device_id: str) -> PBXSession:
        s = self._session_mgr.get(str(device_id))
        if not s:
            raise ValueError(f"Session not found for device: {device_id}")
        return s

    def _orchestrator(self, session: PBXSession) -> PBXScenarioOrchestrator:
        return PBXScenarioOrchestrator(session, self._selectors)

    def _page(self, session: PBXSession, page_cls_name: str):
        from app.web.pages import get_page_class
        cls = get_page_class(page_cls_name)
        return cls(session, self._selectors)

    async def _call_page(self, device_id: str, page_name: str, method: str, *args, **kwargs):
        """取会话页面并调用其方法（PBX action 通用样板）。"""
        page = self._page(self._get_session(device_id), page_name)
        return await getattr(page, method)(*args, **kwargs)

    async def _call_orch(self, device_id: str, method: str, *args, **kwargs):
        """取会话编排器并调用其方法。"""
        orch = self._orchestrator(self._get_session(device_id))
        return await getattr(orch, method)(*args, **kwargs)

    @staticmethod
    def _rows(rows: list) -> dict:
        return {"rows": rows, "count": len(rows)}

    # ===== 会话与导航 =====
    async def _pbx_login(self, device_id: str, url: str,
                         username: Optional[str] = None,
                         password: Optional[str] = None,
                         device_config: Optional[dict] = None,
                         **kw) -> dict:
        username, password = resolve_pbx_credentials(
            device_config, username, password
        )
        if not username or not password:
            raise ValueError("PBX web credentials not configured")
        logger.info(
            "PBX login credentials resolved (device=%s, user=%s)",
            device_id, username,
        )
        session = self._get_or_create_session(
            device_id, url, username, password
        )
        await self._ensure_session_page(session)
        from app.web.pages.login_page import LoginPage
        login_page = LoginPage(session, self._selectors)
        return await login_page.login(username, password)

    async def _pbx_logout(self, device_id: str, **kw) -> dict:
        session = self._get_session(device_id)
        from app.web.pages.login_page import LoginPage
        return await LoginPage(session, self._selectors).logout()

    async def _pbx_navigate(self, device_id: str, page_name: str,
                            via_menu: bool = True, **kw) -> dict:
        return await self._call_page(device_id, page_name, "goto", via_menu=via_menu)

    async def _pbx_apply(self, device_id: str, page_name: str,
                         needs_reboot: Optional[bool] = None, **kw) -> dict:
        return await self._call_page(device_id, page_name, "apply", needs_reboot=needs_reboot)

    async def _pbx_apply_and_verify(
        self,
        device_id: str,
        page_name: str,
        expect_record: Optional[dict] = None,
        needs_reboot: Optional[bool] = None,
        verify_timeout: int = 30,
        **kw,
    ) -> dict:
        """
        应用并做三层生效验证（UI 日志 + DB + fs_cli）。

        Args:
            page_name: 页面对象类名，如 "NumberConfigPage"
            expect_record: 期望的数据库记录，如 {"number": "633000", "fxs_port": 0}
            verify_timeout: 验证超时秒数
        详见 docs/web_automation/06_配置生效验证机制.md
        """
        return await self._call_page(
            device_id, page_name, "apply",
            needs_reboot=needs_reboot,
            verify=True,
            expect_record=expect_record,
            verify_timeout=verify_timeout,
        )

    async def _session_page_url(self, device_id: str) -> str:
        try:
            session = self._get_session(device_id)
        except Exception:  # noqa: BLE001
            return ""
        page = getattr(session, "page", None)
        return str(getattr(page, "url", "") or "")

    async def _notify_black_white_apply(self, device_id: str) -> dict:
        """黑白名单页专用应用：调用 notifyUpdateBlockList/AllowList。

        实测 notifyAll(MSG_OAM_CMD_UPDATE_ALL) 不会刷新黑白名单运行时配置；
        页面“应用”按钮只发 notifyUpdateBlockList / notifyUpdateAllowList。
        """
        session = self._get_session(device_id)
        page = getattr(session, "page", None)
        evaluate = getattr(page, "evaluate", None)
        if not callable(evaluate):
            raise RuntimeError("BlackWhiteList apply: session page.evaluate unavailable")
        results: dict = {}
        for api in ("notifyUpdateBlockList", "notifyUpdateAllowList"):
            expression = f"""async () => {{
                try {{
                  const r = await fetch('/pbx/notify/csu/{api}', {{
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: {{'X-Requested-With': 'XMLHttpRequest'}},
                  }});
                  const text = await r.text();
                  return {{status: r.status, body: text}};
                }} catch (e) {{
                  return {{status: 500, error: String(e)}};
                }}
              }}"""
            try:
                raw = await asyncio.wait_for(evaluate(expression), timeout=15.0)
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(f"{api} evaluate failed: {exc}") from exc
            if not isinstance(raw, dict):
                raise RuntimeError(f"{api} unexpected result: {raw!r}")
            try:
                body_obj = json.loads(raw.get("body") or "{}")
            except Exception:  # noqa: BLE001
                body_obj = {}
            if raw.get("status") != 200 or body_obj.get("code") != 200:
                raise RuntimeError(
                    f"{api} failed: status={raw.get('status')} "
                    f"body={str(raw.get('body') or raw.get('error'))[:200]}"
                )
            results[api] = raw.get("status")
        # 实测黑/白名单应用到运行时生效有 2-3.3s 传播延迟（增/删均如此）；
        # 用例随后仅等 2s 就呼叫，不足以覆盖，这里补足稳定窗口。
        await asyncio.sleep(3.5)
        logger.info("Black/white list apply via %s", sorted(results))
        return results

    async def _pbx_one_key_apply(self, device_id: str, **kw) -> dict:
        if "BlackAndWhiteList" in await self._session_page_url(device_id):
            results = await self._notify_black_white_apply(device_id)
            return {
                "one_key_applied": True,
                "verified": True,
                "notify_apis": sorted(results),
            }
        return await self._call_page(device_id, "LoginPage", "click_one_key_apply")

    async def _pbx_one_key_apply_and_verify(
        self,
        device_id: str,
        verify_timeout: int = 60,
        **kw,
    ) -> dict:
        """一键应用并验证 6 步全成功 + 5 个 profile 都 RUNNING"""
        if "BlackAndWhiteList" in await self._session_page_url(device_id):
            results = await self._notify_black_white_apply(device_id)
            return {
                "one_key_applied": True,
                "verified": True,
                "notify_apis": sorted(results),
            }
        return await self._call_page(
            device_id, "LoginPage", "click_one_key_apply",
            verify=True, verify_timeout=verify_timeout,
        )

    async def _pbx_one_key_reboot(self, device_id: str,
                                  wait: int = 180, **kw) -> dict:
        return await self._call_page(device_id, "LoginPage", "click_one_key_reboot", wait=wait)

    async def _pbx_screenshot(self, device_id: str, name: Optional[str] = None,
                              **kw) -> dict:
        return {"path": await self._call_page(device_id, "LoginPage", "screenshot", name)}

    # ===== 号码 =====
    async def _pbx_add_number(self, device_id: str, phone: str,
                              password: str | None = None,
                              user_type: str = "FXS",
                              port: str = "", **kw) -> dict:
        password = setting_or(password, "provision_default_password")
        return await self._call_page(
            device_id, "NumberConfigPage", "add",
            phone=phone, password=password, user_type=user_type, port=port,
        )

    async def _pbx_delete_number(self, device_id: str, phone: str, **kw) -> dict:
        return await self._call_page(device_id, "NumberConfigPage", "delete", phone)

    async def _pbx_query_number(self, device_id: str, phone: str = "", **kw) -> dict:
        return self._rows(await self._call_page(device_id, "NumberConfigPage", "query", phone))

    async def _pbx_set_number_state(self, device_id: str, phone: str,
                                     enabled: bool, **kw) -> dict:
        return await self._call_page(device_id, "NumberConfigPage", "set_state", phone, enabled)

    # ===== 路由 =====
    async def _pbx_add_route(self, device_id: str, name: str, prefix: str,
                             trunk: str, priority: int = 1, **kw) -> dict:
        return await self._call_page(
            device_id, "RouteConfigPage", "add",
            name=name, prefix=prefix, trunk=trunk, priority=priority,
        )

    async def _pbx_delete_route(self, device_id: str, name: str, **kw) -> dict:
        return await self._call_page(device_id, "RouteConfigPage", "delete", name)

    async def _pbx_query_route(self, device_id: str, name: str = "", **kw) -> dict:
        return self._rows(await self._call_page(device_id, "RouteConfigPage", "query", name))

    async def _pbx_setup_route(self, device_id: str, route_name: str,
                               prefix: str, trunk_name: str,
                               priority: int = 1, **kw) -> dict:
        return await self._call_orch(device_id, "setup_route", route_name, prefix, trunk_name, priority)

    # ===== 中继 =====
    async def _pbx_setup_ss7_trunk(self, device_id: str, opc: str, dpc: str,
                                    linkset: str, cic_start: int,
                                    cic_end: int, **kw) -> dict:
        return await self._call_orch(device_id, "setup_ss7_trunk", opc, dpc, linkset, cic_start, cic_end)

    async def _pbx_add_fxo_trunk(self, device_id: str, name: str, port: str,
                                  answer_mode: str = "auto",
                                  caller_id_mode: str = "FSK",
                                  answer_number: str = "", **kw) -> dict:
        return await self._call_page(
            device_id, "TrunkFxoPage", "add",
            name=name, port=port, answer_mode=answer_mode,
            caller_id_mode=caller_id_mode, answer_number=answer_number,
        )

    async def _pbx_query_trunk(self, device_id: str, trunk_type: str = "",
                                **kw) -> dict:
        # trunk_type 决定走哪个页面
        page_map = {
            "ss7_opc": "TrunkSs7OpcPage",
            "cic_group": "TrunkCicGroupPage",
            "fxo": "TrunkFxoPage",
            "dt_signalling": "DtTrunkSignallingPage",
        }
        page_name = page_map.get(trunk_type, "TrunkCicGroupPage")
        return self._rows(await self._call_page(device_id, page_name, "query"))

    # ===== AA =====
    async def _pbx_setup_aa(self, device_id: str, aa_number: str,
                            script_name: str, greeting_voice: str = "",
                            time_strategy: str = "workday", **kw) -> dict:
        return await self._call_orch(
            device_id, "setup_aa", aa_number, script_name, greeting_voice, time_strategy
        )

    async def _pbx_add_holiday(self, device_id: str, name: str,
                                start_date: str, end_date: str, **kw) -> dict:
        return await self._call_page(device_id, "HolidayConfigPage", "add", name, start_date, end_date)

    # ===== 安全 =====
    async def _pbx_add_admin_user(self, device_id: str, username: str,
                                   password: str, group: str = "default",
                                   enable: bool = False, **kw) -> dict:
        return await self._call_page(
            device_id, "AdminUserPage", "add", username, password, group, enable
        )

    async def _pbx_add_admin_group(self, device_id: str, name: str,
                                    menus: list = None, **kw) -> dict:
        return await self._call_page(device_id, "AdminGroupPage", "add", name, menus or [])

    async def _pbx_set_remote_config(self, device_id: str, http_port: int = 80,
                                      https_port: int = 443,
                                      ssh_enable: bool = True,
                                      ssh_port: int = 22, **kw) -> dict:
        return await self._call_page(
            device_id, "RemoteConfigPage", "set_access_config",
            http_port, https_port, ssh_enable, ssh_port,
        )

    async def _pbx_add_white_list(self, device_id: str, ip: str,
                                   enable: bool = True, **kw) -> dict:
        result = await self._call_page(device_id, "AccessWhiteListPage", "add", ip)
        if result.get("added") is not True:
            return {**result, "enabled": None, "state_readback": None}
        state_result = (
            await self._call_page(device_id, "AccessWhiteListPage", "enable")
            if enable
            else await self._call_page(device_id, "AccessWhiteListPage", "readback", ip)
        )
        return {
            **result,
            "enabled": state_result.get("enabled"),
            "state_readback": state_result.get("readback"),
        }

    async def _pbx_delete_admin_group(self, device_id: str, name: str, **kw) -> dict:
        return await self._call_page(device_id, "AdminGroupPage", "delete", name)

    async def _pbx_delete_admin_user(self, device_id: str, username: str, **kw) -> dict:
        return await self._call_page(device_id, "AdminUserPage", "delete", username)

    async def _pbx_disable_white_list(self, device_id: str, **kw) -> dict:
        return await self._call_page(device_id, "AccessWhiteListPage", "disable")

    async def _pbx_delete_white_list(self, device_id: str, ip: str, **kw) -> dict:
        return await self._call_page(device_id, "AccessWhiteListPage", "delete", ip)

    async def _pbx_query_admin_group(self, device_id: str, **kw) -> dict:
        return self._rows(await self._call_page(device_id, "AdminGroupPage", "query"))

    async def _pbx_query_admin_user(self, device_id: str, **kw) -> dict:
        return self._rows(await self._call_page(device_id, "AdminUserPage", "query"))

    async def _pbx_query_remote_config(self, device_id: str, **kw) -> dict:
        return await self._call_page(device_id, "RemoteConfigPage", "query")

    async def _pbx_query_white_list(self, device_id: str, **kw) -> dict:
        return self._rows(await self._call_page(device_id, "AccessWhiteListPage", "query"))

    # ===== 状态查询 =====
    async def _pbx_query_alarm(self, device_id: str, type: str = "",
                               level: str = "", start: str = "",
                               end: str = "", **kw) -> dict:
        return self._rows(await self._call_page(
            device_id, "AlarmLogPage", "query",
            type=type, level=level, start=start, end=end,
        ))

    async def _pbx_query_operation_log(self, device_id: str, operator: str = "",
                                       start: str = "", end: str = "",
                                       **kw) -> dict:
        return self._rows(await self._call_page(
            device_id, "OperationLogPage", "query",
            operator=operator, start=start, end=end,
        ))

    async def _pbx_query_cdr(self, device_id: str, caller: str = "",
                             callee: str = "", start: str = "",
                             end: str = "", **kw) -> dict:
        return self._rows(await self._call_page(
            device_id, "CdrLogPage", "query",
            caller=caller, callee=callee, start=start, end=end,
        ))

    async def _pbx_get_device_status(self, device_id: str, **kw) -> dict:
        boards = await self._call_page(device_id, "DeviceStatusPage", "get_board_list")
        return {"boards": boards, "count": len(boards)}

    async def _pbx_get_call_status(self, device_id: str, **kw) -> dict:
        calls = await self._call_page(device_id, "CallStatusPage", "get_active_calls")
        return {"calls": calls, "count": len(calls)}

    # ===== 维护 =====
    async def _pbx_backup(self, device_id: str, **kw) -> dict:
        return await self._call_page(device_id, "DataRecoveryPage", "backup")

    async def _pbx_restore(self, device_id: str, file_path: str, **kw) -> dict:
        return await self._call_page(device_id, "DataRecoveryPage", "restore", file_path)

    async def _pbx_ping(self, device_id: str, target_ip: str, **kw) -> dict:
        return await self._call_page(device_id, "NetworkDiagnosePage", "ping", target_ip)

    async def _pbx_sync_time(self, device_id: str, from_pc: bool = True,
                              ntp_server: str = "", enable_ntp: bool = False,
                              **kw) -> dict:
        if from_pc:
            return await self._call_page(device_id, "SystemTimingPage", "sync_from_pc")
        if ntp_server:
            return await self._call_page(
                device_id, "SystemTimingPage", "set_ntp", ntp_server, enable_ntp
            )
        return await self._call_page(device_id, "SystemTimingPage", "disable_ntp")

    # ===== 场景 =====
    async def _pbx_standard_setup(self, device_id: str, **kw) -> dict:
        return await self._call_orch(device_id, "standard_setup", **kw)

    async def _pbx_cleanup(self, device_id: str, **kw) -> dict:
        return await self._call_orch(device_id, "cleanup_all")

    async def _pbx_batch_provision(self, device_id: str, start: int,
                                    count: int, password: str | None = None,
                                    prefix: str = "6330",
                                    user_type: str = "FXS", **kw) -> dict:
        password = setting_or(password, "provision_default_password")
        return await self._call_orch(
            device_id, "batch_provision_numbers", start, count, password, prefix, user_type
        )

    async def _pbx_setup_security(self, device_id: str, **kw) -> dict:
        return await self._call_orch(device_id, "setup_security", **kw)

    # ===== 通用方法调用 =====
    async def _pbx_call_page_method(
        self,
        device_id: Optional[str] = None,
        page_name: Optional[str] = None,
        method: Optional[str] = None,
        params: Optional[dict] = None,
        **kw,
    ) -> dict:
        """通用页面对象方法调用。

        用于尚未封装专属 action 的页面/方法。``params`` 对无参方法可省略，
        默认 ``{}``；``device_id/page_name/method`` 无法安全推断，缺失时给出
        明确契约错误，而不是抛 Python 函数缺参 ``TypeError``。
        """
        missing = [
            name for name, value in (
                ("device_id", device_id),
                ("page_name", page_name),
                ("method", method),
            )
            if value is None or str(value).strip() == ""
        ]
        if missing:
            raise ValueError(
                "PBXWebPlugin.pbx_call_page_method missing required params: "
                f"{', '.join(missing)}. 请使用 web:调用(page=页面对象,"
                "method=方法名,params={}) 显式声明。"
            )
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise ValueError("PBXWebPlugin.pbx_call_page_method params must be a dict")

        session = self._get_session(device_id)
        page = self._page(session, page_name)
        fn = getattr(page, method, None)
        if not fn:
            raise ValueError(
                f"Method {method} not found on {page_name}"
            )
        async def _invoke():
            if asyncio.iscoroutinefunction(fn):
                return await fn(**params)
            return fn(**params)

        try:
            result = await _invoke()
        except Exception as exc:
            reason = getattr(exc, "reason", "")
            if (
                method == "set_service"
                and reason == "readback_mismatch"
            ):
                logger.warning(
                    "PBXWeb set_service readback mismatch, retrying once: %s", exc
                )
                await asyncio.sleep(2)
                result = await _invoke()
            else:
                raise
        return result if isinstance(result, dict) else {"result": result}
