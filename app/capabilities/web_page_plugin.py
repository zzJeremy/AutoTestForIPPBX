"""
Web 自动化能力插件
封装 Playwright Headless 浏览器操作
"""

import asyncio
import logging
import os
from datetime import datetime, timezone
from typing import Any, Optional

from app.capabilities.base_plugin import BasePlugin
from app.config import setting_or

logger = logging.getLogger(__name__)


class WebPagePlugin(BasePlugin):
    """
    Web 自动化插件。
    封装 Playwright Headless 浏览器操作。
    实现 IPPBX Web 管理后台的登录、配置下发、页面截图功能。
    支持浏览器池复用。
    """

    def __init__(self):
        self._playwright = None
        self._browser = None
        self._pages: dict[str, Any] = {}  # page_id -> page
        self._headless = True
        self._screenshot_dir = "data/screenshots"

    @property
    def name(self) -> str:
        return "WebPage"

    @property
    def description(self) -> str:
        return "Web 自动化：Playwright 浏览器操作、页面截图、IPPBX Web 管理"

    @property
    def supported_domains(self) -> list[str]:
        return ["device_mgmt", "security", "auto_attendant"]

    @property
    def supported_actions(self) -> list[str]:
        return [
            "launch",
            "close",
            "navigate",
            "login",
            "logout",
            "click",
            "hover",
            "fill",
            "screenshot",
            "get_text",
            "get_attribute",
            "wait_for",
            "evaluate",
            "check_menu",
            "check_alarm_list",
            # Sprint H-C: F408 固件上传 / F409 恢复出厂 / F410 镜像配置
            "upload_firmware",
            "factory_reset",
            "enable_mirror",
        ]

    def _page(self, page_id: str):
        """取已打开页面；不存在时统一抛 Page not found。"""
        page = self._pages.get(page_id)
        if not page:
            raise ValueError(f"Page not found: {page_id}")
        return page

    @staticmethod
    async def _login_error_text(page) -> str:
        """读取登录失败提示文本（多个常见容器选择器）。"""
        for selector in (".layui-layer-content", ".login-error", "[role='alert']"):
            element = await page.query_selector(selector)
            if element is not None:
                text = (await element.text_content() or "").strip()
                if text:
                    return text
        return ""

    def _browser_is_connected(self) -> bool:
        """Return whether the current Playwright browser can still serve pages."""
        if self._browser is None:
            return False
        try:
            return bool(self._browser.is_connected())
        except Exception:
            return False

    async def setup(self, **kwargs):
        """初始化 Playwright；重复调用复用现有浏览器。"""
        from app.config import get_settings
        settings = get_settings()

        self._headless = settings.playwright_headless
        self._screenshot_dir = settings.screenshot_dir

        # 确保截图目录存在
        os.makedirs(self._screenshot_dir, exist_ok=True)

        # API 启动与每个 worker 批次都会调用 setup_all。已连接时不得覆盖引用，
        # 否则旧 browser 失去所有权且不会被 teardown，最终残留 chromium 进程。
        if self._playwright is not None and self._browser_is_connected():
            logger.debug("WebPagePlugin: Playwright already initialized")
            return

        # 清理断开的 browser 或上次初始化失败留下的半成品。
        if self._playwright is not None or self._browser is not None:
            await self.teardown()

        try:
            from playwright.async_api import async_playwright
            self._playwright = await async_playwright().start()
            self._browser = await self._playwright.chromium.launch(headless=self._headless)
            logger.info("WebPagePlugin: Playwright initialized")
        except Exception as e:
            await self.teardown()
            logger.warning(f"WebPagePlugin: Failed to initialize Playwright: {e}")

    async def teardown(self):
        """清理资源"""
        # 关闭所有页面
        for page_id in list(self._pages.keys()):
            try:
                await self._pages[page_id].close()
            except Exception:
                pass
        self._pages.clear()

        # 关闭浏览器
        if self._browser:
            try:
                await self._browser.close()
            except Exception:
                pass
            self._browser = None

        if self._playwright:
            try:
                await self._playwright.stop()
            except Exception:
                pass
            self._playwright = None

        logger.info("WebPagePlugin: Cleaned up")

    # 动作 → 处理方法名（M12：类级 dispatch 表，原先每次 execute 现建字典）
    _HANDLERS: dict[str, str] = {
        "launch": "_launch",
        "close": "_close",
        "navigate": "_navigate",
        "login": "_login",
        "logout": "_logout",
        "click": "_click",
        "hover": "_hover",
        "fill": "_fill",
        "screenshot": "_screenshot",
        "get_text": "_get_text",
        "get_attribute": "_get_attribute",
        "wait_for": "_wait_for",
        "evaluate": "_evaluate",
        "check_menu": "_check_menu",
        "check_alarm_list": "_check_alarm_list",
        # Sprint H-C
        "upload_firmware": "_upload_firmware",
        "factory_reset": "_factory_reset",
        "enable_mirror": "_enable_mirror",
    }

    async def execute(self, action: str, **kwargs) -> Any:
        """执行动作。

        每个 Web 动作单独持有进程级 Web 会话锁：标准 Web 用例由调度器
        `device:web` 串行；FWD 前转 API 复用同一活跃 PBX 页面，也持同一把锁。
        只锁单动作而非整个用例，FWD 可在 Web 用例动作间插入短 API 调用，
        不再等待整个 Web 用例（此前 10-60s/例）。
        """
        method_name = self._HANDLERS.get(action)
        if not method_name:
            raise ValueError(f"Unsupported action: {action}")

        from app.core.web_session import web_session_guard

        async with web_session_guard():
            return await getattr(self, method_name)(**kwargs)

    async def _launch(self, url: str = "about:blank", **kwargs) -> dict:
        """启动新页面"""
        if not self._browser:
            raise RuntimeError("Browser not initialized")

        page = await self._browser.new_page()
        page_id = f"page-{id(page)}"
        self._pages[page_id] = page

        if url and url != "about:blank":
            await page.goto(url)

        logger.info(f"WebPage: Launched {page_id}")
        return {"page_id": page_id, "url": url}

    async def _close(self, page_id: str, **kwargs) -> dict:
        """关闭页面"""
        self.validate_params("close", {"page_id": page_id}, ["page_id"])

        page = self._page(page_id)

        await page.close()
        del self._pages[page_id]

        logger.info(f"WebPage: Closed {page_id}")
        return {"page_id": page_id, "status": "closed"}

    async def _navigate(self, page_id: Optional[str] = None, url: str = "", **kwargs) -> dict:
        """导航到 URL；无前序 launch 时自动创建页面，避免 page_id 缺失。"""
        if not isinstance(url, str) or not url.strip():
            raise ValueError("WebPagePlugin.navigate missing required params: url")
        url = url.strip()

        auto_launched = not str(page_id or "").strip()
        if auto_launched:
            launch = await self._launch()
            page_id = launch["page_id"]
            logger.info(f"WebPage: Auto-launched {page_id} for navigate")

        self.validate_params("navigate", {"page_id": page_id, "url": url}, ["page_id", "url"])

        page = self._page(page_id)

        try:
            await page.goto(url, wait_until="networkidle")
            title = await page.title()
        except Exception:
            if auto_launched:
                await self._close_page_safely(page_id)
            raise

        logger.info(f"WebPage: Navigated {page_id} to {url}")
        result = {"page_id": page_id, "url": url, "title": title}
        if auto_launched:
            result["auto_launched"] = True
        return result

    async def _login(
        self,
        page_id: str,
        url: str,
        username: str,
        password: str,
        username_selector: str = "input[name='username']",
        password_selector: str = "input[name='password']",
        submit_selector: str = "button.btn-login, .btn-login",
        **kwargs,
    ) -> dict:
        """登录 IPPBX Web 管理"""
        self.validate_params(
            "login",
            {"page_id": page_id, "url": url, "username": username, "password": password},
            ["page_id", "url", "username", "password"]
        )

        page = self._page(page_id)

        # 清理残留会话，避免已登录 cookie 让登录页直接跳转首页。
        try:
            await page.context.clear_cookies()
        except Exception as e:  # noqa: BLE001
            logger.debug(f"WebPage: clear_cookies before login failed: {e}")

        # 导航到登录页
        await page.goto(url, wait_until="networkidle")
        if "login" not in page.url:
            await page.goto(url, wait_until="networkidle")

        # 填写用户名密码
        await page.fill(username_selector, username)
        await page.fill(password_selector, password)

        # PBX 登录页验证码保存在 canvas 的 data-code 属性中。
        captcha_canvas = await page.query_selector("canvas#canvas, canvas[data-code]")
        if captcha_canvas is not None:
            code = await captcha_canvas.get_attribute("data-code")
            if code:
                await page.fill("input#code, input[name='code']", code)
                logger.debug("WebPage: Filled captcha code from canvas data-code")

        # 点击登录
        await page.click(submit_selector)
        await page.wait_for_load_state("networkidle")
        try:
            await page.wait_for_url("**/pbx/views/index", timeout=15000)
        except Exception as exc:
            error_text = await self._login_error_text(page)
            raise RuntimeError(f"Web login failed: {error_text or 'index page did not appear'}") from exc

        # 设备登录后可能异步弹出 LayUI 确认层（如告警响铃）；先关闭，再判断主菜单。
        # 弹层通常不存在，用 0.1s × 10 的即时 count/is_visible 短轮询替代 5s 硬等。
        try:
            confirm = page.locator(".layui-layer-btn0").first
            modal_visible = False
            for _ in range(10):
                if await confirm.count() > 0 and await confirm.is_visible():
                    modal_visible = True
                    break
                await asyncio.sleep(0.1)
            if modal_visible:
                await confirm.click()
                await page.wait_for_load_state("networkidle")
                await page.wait_for_timeout(500)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"WebPage: no dismissible post-login modal: {e}")

        # 不能只凭“点击完成”宣称登录成功；必须出现主菜单或离开登录页。
        try:
            await page.wait_for_selector(
                "#div_menu, .layui-side, a:has-text('退出')", state="attached", timeout=15000
            )
        except Exception as exc:
            error_text = await self._login_error_text(page)
            raise RuntimeError(f"Web login failed: {error_text or 'main menu did not appear'}") from exc

        logger.info(f"WebPage: Logged in to {page.url}")
        return {"page_id": page_id, "url": page.url, "status": "logged_in"}

    async def _click(self, page_id: str, selector: str, **kwargs) -> dict:
        """点击元素"""
        self.validate_params("click", {"page_id": page_id, "selector": selector}, ["page_id", "selector"])

        page = self._page(page_id)

        await page.click(selector)

        logger.debug(f"WebPage: Clicked {selector}")
        return {"page_id": page_id, "selector": selector, "status": "clicked"}

    async def _hover(self, page_id: str, selector: str, **kwargs) -> dict:
        self.validate_params("hover", {"page_id": page_id, "selector": selector}, ["page_id", "selector"])
        page = self._page(page_id)
        await page.hover(selector)
        return {"page_id": page_id, "selector": selector, "status": "hovered"}

    async def _fill(self, page_id: str, selector: str, value: str, **kwargs) -> dict:
        """填写表单"""
        self.validate_params(
            "fill",
            {"page_id": page_id, "selector": selector, "value": value},
            ["page_id", "selector", "value"]
        )

        page = self._page(page_id)

        await page.fill(selector, value)

        logger.debug(f"WebPage: Filled {selector}")
        return {"page_id": page_id, "selector": selector, "status": "filled"}

    async def _screenshot(self, page_id: str, name: Optional[str] = None, **kwargs) -> dict:
        """截图"""
        self.validate_params("screenshot", {"page_id": page_id}, ["page_id"])

        page = self._page(page_id)

        # 生成文件名
        if not name:
            timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            name = f"screenshot_{timestamp}.png"

        filepath = os.path.join(self._screenshot_dir, name)
        await page.screenshot(path=filepath, full_page=True)

        logger.info(f"WebPage: Screenshot saved to {filepath}")
        return {"page_id": page_id, "path": filepath, "status": "saved"}

    async def _get_text(self, page_id: str, selector: str, **kwargs) -> dict:
        """获取元素文本"""
        self.validate_params("get_text", {"page_id": page_id, "selector": selector}, ["page_id", "selector"])

        page = self._page(page_id)

        text = await page.text_content(selector)

        return {"page_id": page_id, "selector": selector, "text": text}

    async def _get_attribute(self, page_id: str, selector: str, attribute: str, **kwargs) -> dict:
        """获取元素属性"""
        self.validate_params(
            "get_attribute",
            {"page_id": page_id, "selector": selector, "attribute": attribute},
            ["page_id", "selector", "attribute"]
        )

        page = self._page(page_id)

        value = await page.get_attribute(selector, attribute)

        return {"page_id": page_id, "selector": selector, "attribute": attribute, "value": value}

    async def _wait_for(self, page_id: str, selector: str, timeout: int = 30000, **kwargs) -> dict:
        """等待元素出现"""
        self.validate_params("wait_for", {"page_id": page_id, "selector": selector}, ["page_id", "selector"])

        page = self._page(page_id)

        await page.wait_for_selector(selector, timeout=timeout, state=kwargs.get("state", "visible"))

        return {"page_id": page_id, "selector": selector, "status": "found"}

    async def _evaluate(self, page_id: str, expression: str, **kwargs) -> dict:
        """执行 JavaScript"""
        self.validate_params("evaluate", {"page_id": page_id, "expression": expression}, ["page_id", "expression"])

        page = self._page(page_id)

        result = await page.evaluate(expression)

        return {"page_id": page_id, "result": result}

    async def _logout(self, page_id: str, **kwargs) -> dict:
        """注销登录"""
        self.validate_params("logout", {"page_id": page_id}, ["page_id"])

        page = self._page(page_id)

        # 尝试点击注销按钮（常见选择器）
        logout_selectors = [
            "a[href*='logout']",
            "button:has-text('注销')",
            "button:has-text('退出')",
            ".logout-btn",
            "#logout",
        ]

        clicked = False
        for selector in logout_selectors:
            try:
                element = await page.query_selector(selector)
                if element:
                    await element.click()
                    await page.wait_for_load_state("networkidle")
                    clicked = True
                    break
            except Exception:
                continue

        if not clicked:
            # 尝试直接导航到注销 URL
            try:
                await page.goto(f"{page.url.split('/')[0]}//{page.url.split('/')[2]}/logout", wait_until="networkidle")
                clicked = True
            except Exception:
                pass

        logger.info(f"WebPage: Logout from {page_id}, clicked={clicked}")
        return {"page_id": page_id, "status": "logged_out", "clicked": clicked}

    async def _check_menu(self, page_id: str, menu_items: list[str], **kwargs) -> dict:
        """
        检查菜单项是否存在

        Args:
            page_id: 页面 ID
            menu_items: 菜单项名称列表
        """
        self.validate_params("check_menu", {"page_id": page_id, "menu_items": menu_items}, ["page_id", "menu_items"])

        page = self._page(page_id)

        results = {}
        for item in menu_items:
            # 尝试多种选择器
            selectors = [
                f"text={item}",
                f"a:has-text('{item}')",
                f"li:has-text('{item}')",
                f".menu-item:has-text('{item}')",
                f"[title='{item}']",
            ]

            found = False
            for selector in selectors:
                try:
                    element = await page.query_selector(selector)
                    if element:
                        found = True
                        break
                except Exception:
                    continue

            results[item] = found

        all_found = all(results.values())
        logger.info(f"WebPage: Menu check: {results}, all_found={all_found}")
        return {"page_id": page_id, "results": results, "all_found": all_found}

    async def _check_alarm_list(self, page_id: str, expected_alarms: list[dict] | None = None, **kwargs) -> dict:
        """
        检查告警列表

        Args:
            page_id: 页面 ID
            expected_alarms: 期望的告警列表 [{"type": "LOS", "level": "critical"}]
        """
        self.validate_params("check_alarm_list", {"page_id": page_id}, ["page_id"])

        page = self._page(page_id)

        # 获取告警列表内容
        alarm_selectors = [
            ".alarm-list",
            ".alarm-table",
            "#alarm-list",
            "table.alarms",
            "[class*='alarm']",
        ]

        alarms = []
        for selector in alarm_selectors:
            try:
                elements = await page.query_selector_all(f"{selector} tr, {selector} .alarm-item, {selector} li")
                for elem in elements:
                    text = await elem.text_content()
                    if text and text.strip():
                        alarms.append({"text": text.strip(), "selector": selector})
                if alarms:
                    break
            except Exception:
                continue

        # 如果没有找到结构化告警，获取页面文本
        if not alarms:
            try:
                body_text = await page.text_content("body")
                if body_text:
                    alarms.append({"text": body_text[:500], "selector": "body"})
            except Exception:
                pass

        # 匹配期望告警
        matched = []
        unmatched = []
        if expected_alarms:
            for expected in expected_alarms:
                found = False
                for alarm in alarms:
                    alarm_text = alarm.get("text", "").upper()
                    if expected.get("type", "").upper() in alarm_text:
                        found = True
                        matched.append(expected)
                        break
                if not found:
                    unmatched.append(expected)

        logger.info(f"WebPage: Alarm list check: {len(alarms)} alarms found, {len(matched)} matched")
        return {
            "page_id": page_id,
            "alarms": alarms,
            "matched": matched,
            "unmatched": unmatched,
            "total": len(alarms),
        }

    # ====================================================================
    # Sprint H-C: F408 程序更新 / F409 恢复出厂 / F410 镜像配置
    # ====================================================================

    # ---- 运维流程（F408/F409/F410）共用 ----

    _PBX_LOGIN_PATH = "/pbx/views/login"

    async def _close_page_safely(self, page_id: str) -> None:
        """关闭运维流程页面；关闭失败只告警，不改变流程结果。"""
        try:
            await self._close(page_id=page_id)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"WebPage: Failed to close page {page_id}: {e}")

    async def _open_and_login(self, url: str, username: str, password: str) -> str:
        """打开新页面并登录网管，返回 page_id"""
        launch = await self._launch(url=url)
        page_id = launch["page_id"]
        logged_in = False
        try:
            await self._login(
                page_id=page_id,
                url=f"{url}{self._PBX_LOGIN_PATH}",
                username=username,
                password=password,
            )
            logged_in = True
        finally:
            if not logged_in:
                await self._close_page_safely(page_id)
        return page_id

    async def _wait_healthy(self, page_id: str, page, check_url: str, attempts: int = 5, retry_interval: float = 10) -> bool:
        """重启后的健康检查：导航成功且页面标题非空即视为恢复。

        导航异常时等待 retry_interval 秒再试；标题为空时立即重试（与原实现一致）。
        """
        for _attempt in range(attempts):
            try:
                await self._navigate(page_id=page_id, url=check_url)
                title = await page.title()
                if title:
                    return True
            except Exception:
                await asyncio.sleep(retry_interval)
        return False

    async def _upload_firmware(
        self,
        file_path: str,
        url: str = "http://198.51.100.1",
        username: str | None = None,
        password: str | None = None,
        firmware_page_path: str = "/pbx/views/systemConfig/firmware",
        reboot_wait: int = 120,
        health_check_url: str = "",
        **kwargs,
    ) -> bool:
        """F408: 上传固件 + 等待重启 + 健康检查。

        Args:
            file_path: 本地固件文件路径
            url: 网管根 URL
            username / password: 网管登录信息
            firmware_page_path: 固件管理页路径
            reboot_wait: 重启等待秒数（默认 120s）
            health_check_url: 健康检查 URL（默认使用 url 根）

        Returns:
            True=上传并重启完成；False=失败
        """
        username = setting_or(username, "device_web_user")
        password = setting_or(password, "device_web_password")
        if not file_path or not os.path.isfile(file_path):
            logger.error(f"F408 upload_firmware: file not found: {file_path}")
            return False

        page_id: str | None = None
        try:
            page_id = await self._open_and_login(url, username, password)
            page = self._pages.get(page_id)
            if not page:
                logger.error("F408 upload_firmware: page lost after login")
                return False

            # 导航到固件管理页
            await self._navigate(page_id=page_id, url=f"{url}{firmware_page_path}")

            # 上传文件：使用 input[type=file] 的 set_input_files
            file_input_selector = "input[type='file']"
            try:
                await page.set_input_files(file_input_selector, file_path)
            except Exception as e:  # noqa: BLE001
                logger.error(f"F408 upload_firmware: set_input_files failed: {e}")
                return False

            # 点击"上传"按钮
            await self._click(page_id=page_id, selector="button:has-text('上传')")
            # 等待上传完成；没有成功证据不得继续触发重启。
            try:
                upload_success = await page.wait_for_selector(
                    "text=上传成功", timeout=60000
                )
            except Exception as e:  # noqa: BLE001
                logger.error(f"F408 upload_firmware: upload success evidence missing: {e}")
                return False
            if not upload_success:
                logger.error("F408 upload_firmware: upload success evidence missing")
                return False

            # 点击"应用并重启"；按钮缺失说明重启未触发。
            try:
                await self._click(page_id=page_id, selector="button:has-text('重启')")
            except Exception as e:  # noqa: BLE001
                logger.error(f"F408 upload_firmware: reboot button not found: {e}")
                return False

            logger.info(f"F408 firmware uploaded, waiting {reboot_wait}s for reboot...")
            await asyncio.sleep(reboot_wait)

            # 健康检查：尝试访问首页或指定 health URL
            if not await self._wait_healthy(page_id, page, health_check_url or url):
                logger.error("F408 upload_firmware: health check failed after reboot")
                return False

            logger.info(f"F408 firmware update completed: file={file_path}")
            return True
        except Exception as e:  # noqa: BLE001
            logger.error(f"F408 upload_firmware failed: {e}", exc_info=True)
            return False
        finally:
            if page_id is not None:
                await self._close_page_safely(page_id)

    async def _factory_reset(
        self,
        url: str = "http://198.51.100.1",
        username: str | None = None,
        password: str | None = None,
        reset_page_path: str = "/pbx/views/systemConfig/factoryReset",
        reboot_wait: int = 120,
        default_username: str | None = None,
        default_password: str | None = None,
        reset_success_selector: str = ".layui-layer-msg:has-text('恢复出厂'):has-text('成功')",
        verification_selector: str = "#div_menu",
        **kwargs,
    ) -> bool:
        """F409: 恢复出厂设置 + 等待重启 + 验证默认数据。

        Args:
            url: 网管根 URL
            username / password: 网管登录信息
            reset_page_path: 恢复出厂页路径
            reboot_wait: 重启等待秒数
            default_username / default_password: 默认凭据（用于验证）
            reset_success_selector: 恢复出厂成功提示选择器
            verification_selector: 默认凭据登录后的已登录界面证据选择器

        Returns:
            True=恢复成功并验证通过；False=失败
        """
        username = setting_or(username, "device_web_user")
        password = setting_or(password, "device_web_password")
        default_username = setting_or(default_username, "device_factory_web_user")
        default_password = setting_or(default_password, "device_factory_web_password")
        page_id: str | None = None
        verify_page_id: str | None = None
        try:
            page_id = await self._open_and_login(url, username, password)

            # 导航到恢复出厂页
            await self._navigate(page_id=page_id, url=f"{url}{reset_page_path}")

            # 点击"恢复出厂"按钮 + 确认弹窗。确认失败不得视为已触发重置。
            page = self._pages.get(page_id)
            if not page:
                logger.error("F409 factory_reset: page lost before reset")
                return False
            page.on("dialog", lambda d: asyncio.ensure_future(d.accept()))
            await self._click(page_id=page_id, selector="button:has-text('恢复出厂')")
            await self._click(page_id=page_id, selector="button:has-text('确定')")

            # 默认账号登录只能证明账号可用；还必须取得本次重置成功证据。
            try:
                reset_success = await page.wait_for_selector(
                    reset_success_selector, timeout=60000
                )
            except Exception as e:  # noqa: BLE001
                logger.error(f"F409 factory_reset: reset success evidence missing: {e}")
                return False
            if not reset_success:
                logger.error("F409 factory_reset: reset success evidence missing")
                return False

            logger.info(f"F409 factory reset triggered, waiting {reboot_wait}s for reboot...")
            await asyncio.sleep(reboot_wait)

            # 验证默认数据：用默认凭据尝试登录，并确认已登录主菜单可见。
            verify_launch = await self._launch(url=url)
            verify_page_id = verify_launch["page_id"]
            try:
                await self._login(
                    page_id=verify_page_id,
                    url=f"{url}/pbx/views/login",
                    username=default_username,
                    password=default_password,
                )
                verify_page = self._pages.get(verify_page_id)
                if not verify_page:
                    logger.error("F409 factory_reset: verification page lost after login")
                    return False
                try:
                    authenticated = await verify_page.wait_for_selector(
                        verification_selector, timeout=15000
                    )
                except Exception as e:  # noqa: BLE001
                    logger.error(f"F409 factory_reset: authenticated page evidence missing: {e}")
                    return False
                if not authenticated:
                    logger.error("F409 factory_reset: authenticated page evidence missing")
                    return False
                logger.info("F409 factory reset verified: reset evidence and default credentials accepted")
                return True
            except Exception as e:  # noqa: BLE001
                logger.error(f"F409 factory_reset: default credentials verification failed: {e}")
                return False
        except Exception as e:  # noqa: BLE001
            logger.error(f"F409 factory_reset failed: {e}", exc_info=True)
            return False
        finally:
            if verify_page_id is not None:
                await self._close_page_safely(verify_page_id)
            if page_id is not None:
                await self._close_page_safely(page_id)

    async def _enable_mirror(
        self,
        interface: str,
        url: str = "http://198.51.100.1",
        username: str | None = None,
        password: str | None = None,
        mirror_page_path: str = "/pbx/views/networkConfig/mirror",
        apply_wait: float = 2.0,
        **kwargs,
    ) -> bool:
        """F410: 启用端口镜像配置。

        Args:
            interface: 镜像目标接口名（如 "eth0" "wan0"）
            url: 网管根 URL
            username / password: 网管登录信息
            mirror_page_path: 镜像配置页路径
            apply_wait: 应用后等待秒数

        Returns:
            True=镜像配置成功；False=失败
        """
        username = setting_or(username, "device_web_user")
        password = setting_or(password, "device_web_password")
        if not interface:
            logger.error("F410 enable_mirror: interface is empty")
            return False

        page_id: str | None = None
        try:
            page_id = await self._open_and_login(url, username, password)

            # 导航到镜像配置页
            await self._navigate(page_id=page_id, url=f"{url}{mirror_page_path}")

            # 勾选"启用镜像"；元素缺失或点击后仍未勾选都不得继续应用。
            page = self._pages.get(page_id)
            if not page:
                logger.error("F410 enable_mirror: page lost after login")
                return False
            checkbox_selector = "input[type='checkbox'][name='enableMirror']"
            checkbox = await page.query_selector(checkbox_selector)
            if checkbox is None:
                logger.error("F410 enable_mirror: enable checkbox not found")
                return False
            if not await checkbox.is_checked():
                await self._click(page_id=page_id, selector=checkbox_selector)
                if not await checkbox.is_checked():
                    logger.error("F410 enable_mirror: enable checkbox is still unchecked")
                    return False

            # 选择镜像目标接口
            await self._fill(
                page_id=page_id,
                selector="input[name='mirrorInterface']",
                value=interface,
            )

            # 应用 + 一键应用
            await self._click(page_id=page_id, selector="button:has-text('应用')")
            await asyncio.sleep(apply_wait)
            await self._click(page_id=page_id, selector="a:has-text('一键应用')")
            await asyncio.sleep(apply_wait)

            # 重新读取页面状态，避免把应用前的 DOM 状态当作最终成功证据。
            applied_checkbox = await page.query_selector(checkbox_selector)
            if applied_checkbox is None or not await applied_checkbox.is_checked():
                logger.error("F410 enable_mirror: mirror is not enabled after apply")
                return False

            logger.info(f"F410 mirror enabled: interface={interface}")
            return True
        except Exception as e:  # noqa: BLE001
            logger.error(f"F410 enable_mirror failed: {e}", exc_info=True)
            return False
        finally:
            if page_id is not None:
                await self._close_page_safely(page_id)
