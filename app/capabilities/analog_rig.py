"""环回测试台装配（capabilities 层）。

放在 capabilities 的原因：需要同时使用 ``protocol``（SipClient）与 ``services``
（AnalogRig），符合分层守护（engine → capabilities；capabilities → protocol/services）。
设备凭据由调用方（API/执行器/CLI）解析后传入，本模块不碰 db/security。
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from app.protocol.sip.sip_client import SipClient
from app.services.analog_loop.config import get_rig_config
from app.services.analog_loop.rig import AnalogRig

logger = logging.getLogger(__name__)


class WebForwardApi:
    """前转网管开通/关闭能力（capabilities 层，避免 services 越层导入）。

    实测该设备网管单管理员会话，且 notifyAll 重载不能与在途模拟/中继呼叫重叠。
    因此前转不再启动 Playwright 页面走 DOM：复用当前活跃 PBXWeb 网管 page（由
    ``app.core.web_session`` 注册）在全局 Web 会话锁内直接调用
    ``setOneNumberConfig`` / ``notifyAll`` JSON API；活跃会话不可用时才回退自有
    常驻 page 登录。场景仍按车道并行，重载由 rig 的 reload/call 门控串行。
    """

    def __init__(self, host: str, credentials: dict[str, Any], *, shared: bool = False):
        self.host = host
        self.credentials = credentials or {}
        self.shared = bool(shared)
        self._plugin: Any = None
        self._plugin_lock: Any = None
        # 自有回退 page（活跃 PBX 会话不可用时使用）；无论 shared 与否都保留，
        # 非共享模式由调用方在场景末 stop() 销毁。
        self._session: Optional[dict[str, Any]] = {"page_id": None, "login": None}
        self._used = False

    async def _ensure(self) -> Any:
        if self._plugin is not None:
            return self._plugin
        import asyncio

        if self._plugin_lock is None:
            self._plugin_lock = asyncio.Lock()
        async with self._plugin_lock:
            if self._plugin is None:
                from app.capabilities.web_page_plugin import WebPagePlugin

                plugin = WebPagePlugin()
                await plugin.setup()
                self._plugin = plugin
        return self._plugin

    @property
    def _web_url(self) -> str:
        return f"http://{self.host}"

    @staticmethod
    async def _page_authenticated(page: Any, host: str = "") -> bool:
        if page is None:
            return False
        try:
            if page.is_closed():
                return False
            href = await page.evaluate("() => location.href")
            href_text = str(href or "")
            if host and host not in href_text:
                return False
            if "login" in href_text.lower():
                return False
            result = await page.evaluate(
                "() => fetch('/pbx/remoteConfig/getWsInfo',{credentials:'include'})"
                ".then(async r => ({status:r.status, body:await r.text()}))"
            )
            if (result or {}).get("status") != 200:
                return False
            import json

            body = json.loads((result or {}).get("body") or "{}")
            return body.get("code") == 200 and bool(body.get("data"))
        except Exception:
            return False

    async def _reset_own_page(self) -> None:
        plugin = self._plugin
        session = self._session
        if plugin is None or session is None:
            return
        page_id = session.get("page_id")
        if page_id:
            try:
                await plugin.execute("close", page_id=page_id)
            except Exception:  # noqa: BLE001
                pass
        session.clear()
        session["page_id"] = None
        session["login"] = None

    async def _own_page(self) -> Any:
        plugin = await self._ensure()
        session = self._session
        if session is None:
            raise RuntimeError("WebForwardApi own session unavailable")
        page_id = session.get("page_id")
        if page_id:
            page = getattr(plugin, "_pages", {}).get(page_id)
            if await self._page_authenticated(page, self.host):
                return page
            await self._reset_own_page()
        from app.capabilities.forwarding_config import _start_number_session

        page_id, _login = await _start_number_session(
            plugin,
            self._web_url,
            self.credentials.get("web_user") or "",
            self.credentials.get("web_password") or "",
            session=session,
        )
        page = getattr(plugin, "_pages", {}).get(page_id)
        if not await self._page_authenticated(page, self.host):
            await self._reset_own_page()
            raise RuntimeError("forward own web page login not effective")
        return page

    async def _run_with_page(self, callback):
        from app.core.web_session import get_active_web_page, web_session_guard

        async with web_session_guard():
            active = get_active_web_page()
            if await self._page_authenticated(active, self.host):
                return await callback(active)
            page = await self._own_page()
            try:
                return await callback(page)
            except Exception:
                if self._session is not None:
                    await self._reset_own_page()
                raise

    async def open(
        self, subject: str, mode: str, target: str, *, lane: int = 0
    ) -> dict:
        from app.capabilities.forwarding_config import open_forward_via_api_page

        self._used = True
        return await self._run_with_page(
            lambda page: open_forward_via_api_page(
                page, subject, mode, target, apply_wait=2.0, notify=True
            )
        )

    async def close(
        self, subject: str, mode: str, *, notify: bool = True, lane: int = 0
    ) -> dict:
        from app.capabilities.forwarding_config import close_forward_via_api_page

        self._used = True
        return await self._run_with_page(
            lambda page: close_forward_via_api_page(
                page, subject, mode, notify=notify, apply_wait=0.3
            )
        )

    async def prepare_batch(
        self, items: list[dict], *, db_cleanup=None, before_notify=None
    ) -> dict:
        """在同一活跃 PBX 页面上批量完成 close-before-open + 一次 notifyAll。

        items: [{lane, subject, mode, target}, ...]；各车道主体号码互斥，配置
        可一次重载统一生效，避免每例一次全局重载（既降开销也降低对在途呼叫的
        扰动）。apply_wait 由调用方在释放 Web 会话锁后等待。
        """
        import time

        from app.capabilities.forwarding_config import _notify_all_page

        self._used = True

        async def _do(page: Any) -> dict:
            from app.capabilities.forwarding_config import (
                close_forward_via_api_page,
                open_forward_via_api_page,
            )

            close_started = time.monotonic()
            for item in items:
                try:
                    await close_forward_via_api_page(
                        page,
                        str(item["subject"]),
                        str(item["mode"]),
                        notify=False,
                        apply_wait=0.0,
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "batch forward close %s failed: %s", item.get("subject"), exc
                    )
            if db_cleanup is not None:
                await db_cleanup()
            close_elapsed = time.monotonic() - close_started
            open_started = time.monotonic()
            for item in items:
                await open_forward_via_api_page(
                    page,
                    str(item["subject"]),
                    str(item["mode"]),
                    str(item["target"]),
                    apply_wait=0.0,
                    notify=False,
                )
            open_elapsed = time.monotonic() - open_started
            # 设备 setOneNumberConfig 落库可能略滞后于 HTTP 响应；notifyAll 前
            # 必须确认本批全部号码业务行已提交，否则重载会漏掉后写的车道配置。
            wait_started = time.monotonic()
            if before_notify is not None:
                await before_notify()
            wait_elapsed = time.monotonic() - wait_started
            notify_started = time.monotonic()
            await _notify_all_page(page)
            notify_elapsed = time.monotonic() - notify_started
            logger.info(
                "forward batch applied count=%d close=%.2fs open=%.2fs wait=%.2fs notify=%.2fs",
                len(items), close_elapsed, open_elapsed, wait_elapsed, notify_elapsed,
            )
            return {
                "status": "applied",
                "count": len(items),
                "phase_timings": {
                    "close_before_open": round(close_elapsed, 3),
                    "open": round(open_elapsed, 3),
                    "wait_rows": round(wait_elapsed, 3),
                    "notify": round(notify_elapsed, 3),
                },
            }

        return await self._run_with_page(_do)

    async def flush_notify(self) -> None:
        """仅刷新挂起的 notifyAll（相位切换/批次末清理），不销毁活跃页面。"""
        await self._flush_pending_notify()

    async def _flush_pending_notify(self) -> None:
        if not self._used:
            return
        from app.capabilities.forwarding_config import _notify_all_page

        async def _do(page: Any) -> None:
            import asyncio

            await _notify_all_page(page)
            await asyncio.sleep(0.3)

        await self._run_with_page(_do)

    async def stop(self) -> None:
        if self._used:
            try:
                await self._flush_pending_notify()
            except Exception as exc:  # noqa: BLE001
                logger.warning("forward final notifyAll failed: %s", exc)
        if self._plugin is not None:
            try:
                await self._plugin.teardown()
            except Exception:  # noqa: BLE001
                pass
            self._plugin = None
        if self._session is not None:
            self._session.clear()
            self._session["page_id"] = None
            self._session["login"] = None
        self._used = False


async def build_rig(
    *,
    host: Optional[str] = None,
    credentials: dict[str, Any],
    sip_client: Any = None,
    shared: bool = False,
    **kwargs: Any,
) -> AnalogRig:
    """创建并启动 rig；``sip_client`` 不传时自建并负责关闭。"""

    if not credentials:
        raise ValueError("analog rig requires device credentials")
    cfg = get_rig_config()
    own_sip = sip_client is None
    if sip_client is None:
        sip_client = SipClient()
        await sip_client.connect()
    rig = AnalogRig(
        cfg,
        credentials,
        sip_client=sip_client,
        own_sip=own_sip,
        forward_api=WebForwardApi(
            host or cfg.device_host, credentials, shared=shared
        ),
        shared=shared,
        **kwargs,
    )
    await rig.start()
    return rig
