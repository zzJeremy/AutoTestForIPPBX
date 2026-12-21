"""
PBX 网管登录流程（M2）

从 LoginPage.login 抽出的登录步骤，只依赖会话对象与选择器字典，不依赖 PBXPageBase。
原先 PBXPageBase._do_login 为了会话过期后自动重登录，要在函数内导入 LoginPage，
而 LoginPage 又继承 PBXPageBase，形成 page_base ↔ login_page 循环依赖。
现在两者都调用这里的 perform_login。
"""

import logging

from app.web.exceptions import SessionExpiredError
from app.web.session import PBXSession

logger = logging.getLogger(__name__)

LOGIN_URL = "/pbx/views/login"

# 设备配置里的 Web 凭据键。web_user/web_password 是设备模型的当前字段，
# web_username 保留为历史别名（部分用例/集成配置仍在使用）。
_DEVICE_WEB_USER_KEYS = ("web_user", "web_username")
_DEVICE_WEB_PASSWORD_KEYS = ("web_password",)


def _clean_credential(value) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _first_non_empty(*values) -> str:
    for value in values:
        text = _clean_credential(value)
        if text:
            return text
    return ""


def resolve_pbx_credentials(
    device_config: dict | None = None,
    username: str | None = None,
    password: str | None = None,
) -> tuple[str, str]:
    """解析 PBX 网管登录凭据（设备级优先，向后兼容 ippbx_web_*）。

    优先级（用户名/密码各自取第一个非空值）：

    1. ``device_config`` 中的 Web 凭据（``web_user``/``web_username``、``web_password``）
    2. 调用方显式传入的 ``username``/``password``（步骤中明确写出时）
    3. ``settings.device_web_user`` / ``settings.device_web_password``
    4. ``settings.ippbx_web_user`` / ``settings.ippbx_web_password``（历史兼容）

    仅返回凭据，不记录日志。调用方只能记录用户名与来源，禁止输出密码。
    """
    dc = device_config if isinstance(device_config, dict) else {}

    from app.config import get_settings

    settings = get_settings()

    def from_device_config(keys: tuple[str, ...]) -> str:
        return _first_non_empty(*(dc.get(key) for key in keys))

    return (
        _first_non_empty(
            from_device_config(_DEVICE_WEB_USER_KEYS),
            username,
            getattr(settings, "device_web_user", ""),
            getattr(settings, "ippbx_web_user", ""),
        ),
        _first_non_empty(
            from_device_config(_DEVICE_WEB_PASSWORD_KEYS),
            password,
            getattr(settings, "device_web_password", ""),
            getattr(settings, "ippbx_web_password", ""),
        ),
    )


async def perform_login(
    session: PBXSession,
    selectors: dict,
    username: str,
    password: str,
) -> dict:
    """登录到 PBX 网管

    Args:
        session: 网管会话（需已有 page）
        selectors: 全量选择器字典（使用其中的 "login" 与 "common" 两节）
        username: 用户名
        password: 密码

    Returns:
        {"status": "logged_in", "url": ...}

    Raises:
        RuntimeError: 会话没有可用的 page
        SessionExpiredError: 登录失败（密码错误/被拒）
    """
    page = session.page
    if not page:
        raise RuntimeError("Session page not initialized")
    login_sel = selectors.get("login", {})
    common_sel = selectors.get("common", {})
    url = session.base_url + LOGIN_URL
    success_sel = login_sel.get("success_indicator") or common_sel.get("menu_container", "#menu")

    async def _goto(url: str, *, wait_until: str = "domcontentloaded", timeout: int = 20000):
        try:
            return await page.goto(url, wait_until=wait_until, timeout=timeout)
        except TypeError:
            # Compat with simple test doubles that only accept (url, wait_until=...).
            return await page.goto(url, wait_until=wait_until)

    async def _menu_visible() -> bool:
        try:
            loc = page.locator(success_sel).first
            if await loc.count() > 0 and await loc.is_visible():
                return True
        except Exception:
            pass
        try:
            # Broader fallback: any PBX main shell/menu indicator
            for sel in [success_sel, "#menu", ".layui-side", ".layui-layout-admin", "#Hui-userbar"]:
                if not sel:
                    continue
                loc = page.locator(sel).first
                if await loc.count() > 0 and await loc.is_visible():
                    return True
        except Exception:
            pass
        return False

    async def _dismiss_overlays() -> None:
        for sel in [
            ".layui-layer-shade",
            ".layui-layer-btn0",
            "button:has-text('确定')",
            "button:has-text('关闭')",
        ]:
            try:
                loc = page.locator(sel).first
                if await loc.count() > 0 and await loc.is_visible():
                    await loc.click(timeout=1000)
                    await page.wait_for_timeout(200)
            except Exception:
                continue

    # Already logged in? (handles env flakiness / reused session)
    try:
        current = page.url or ""
    except Exception:
        current = ""
    if LOGIN_URL not in current and await _menu_visible():
        session.logged_in = True
        session.update_active()
        logger.info(f"PBX login reused existing session: {username}@{session.base_url}")
        return {"status": "logged_in", "url": current, "reused": True}

    last_err = None
    for attempt in range(2):
        try:
            # Clear stale cookies to avoid redirect loops, but tolerate failure.
            try:
                await page.context.clear_cookies()
            except Exception as e:
                logger.debug(f"clear_cookies before login failed (may be ignored): {e}")
            session.logged_in = False

            try:
                await _goto(url, wait_until="domcontentloaded", timeout=20000)
            except Exception:
                try:
                    await _goto(url, wait_until="commit", timeout=20000)
                except Exception:
                    await _goto(url, wait_until="domcontentloaded", timeout=20000)
            try:
                await page.wait_for_load_state("networkidle", timeout=5000)
            except Exception:
                pass

            # If redirected to index, check menu; if not, force back to login.
            if LOGIN_URL not in (page.url or ""):
                if await _menu_visible():
                    session.logged_in = True
                    session.update_active()
                    return {"status": "logged_in", "url": page.url, "reused": True}
                try:
                    await _goto(url, wait_until="domcontentloaded", timeout=20000)
                except Exception:
                    pass

            await _dismiss_overlays()

            # Fill credentials; wait only if immediate fill fails (compat with test doubles).
            user_sel = login_sel.get("username", "input[name='username']")
            pass_sel = login_sel.get("password", "input[name='password']")
            try:
                await page.fill(user_sel, username)
            except Exception:
                await page.wait_for_selector(user_sel, timeout=15000)
                await page.fill(user_sel, username)
            try:
                await page.fill(pass_sel, password)
            except Exception:
                await page.wait_for_selector(pass_sel, timeout=15000)
                await page.fill(pass_sel, password)

            # Handle captcha if present
            captcha_canvas_sel = login_sel.get("captcha_canvas", "canvas#canvas")
            captcha_input_sel = login_sel.get("captcha_input", "input#code")
            try:
                canvas = await page.query_selector(captcha_canvas_sel)
                if canvas:
                    code = await canvas.get_attribute("data-code")
                    if code:
                        await page.fill(captcha_input_sel, code)
                        logger.debug("Filled captcha code from canvas data-code attr")
            except Exception as e:
                logger.debug(f"Captcha handling skipped: {e}")

            await page.click(login_sel["submit"])

            # Wait for success: menu visible or URL leaves login
            success_seen = False
            try:
                await page.wait_for_selector(success_sel, timeout=15000)
                success_seen = True
            except Exception:
                # Fallback checks before declaring failure
                try:
                    await page.wait_for_load_state("domcontentloaded", timeout=5000)
                except Exception:
                    pass
                if LOGIN_URL not in (page.url or "") or await _menu_visible():
                    success_seen = True
                else:
                    err = await page.query_selector(login_sel.get("error_msg", ".error-msg"))
                    if err:
                        msg = await err.text_content()
                        raise SessionExpiredError(f"Login failed: {msg or 'unknown error'}")
                    # Last attempt: reload and check once more (env flakiness)
                    if attempt == 0:
                        logger.warning("Login menu not appeared, retrying once")
                        last_err = SessionExpiredError("Login failed: menu not appeared")
                        try:
                            await page.reload(wait_until="domcontentloaded", timeout=15000)
                        except Exception:
                            pass
                        continue
                    raise SessionExpiredError("Login failed: menu not appeared")

            if not success_seen and not await _menu_visible() and LOGIN_URL in (page.url or ""):
                if attempt == 0:
                    last_err = SessionExpiredError("Login failed: menu not appeared")
                    continue
                raise SessionExpiredError("Login failed: menu not appeared")

            session.logged_in = True
            session.update_active()
            logger.info(f"PBX login success: {username}@{session.base_url}")
            return {"status": "logged_in", "url": page.url}
        except SessionExpiredError as e:
            last_err = e
            if "password" in str(e).lower() or "unknown error" in str(e).lower():
                # Real auth failure - don't blindly retry same bad creds
                if attempt == 0 and "menu not appeared" in str(e).lower():
                    continue
                raise
            if attempt >= 1:
                raise
        except Exception as e:
            last_err = e
            logger.warning("Login attempt %s failed: %s", attempt + 1, e)
            if attempt >= 1:
                break
    if isinstance(last_err, SessionExpiredError):
        raise last_err
    raise SessionExpiredError(f"Login failed: {last_err or 'unknown error'}")
