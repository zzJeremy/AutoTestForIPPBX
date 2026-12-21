"""PBX 登录页面对象"""
from app.web.login_flow import LOGIN_URL, perform_login
from app.web.page_base import PBXPageBase


class LoginPage(PBXPageBase):
    """PBX 登录页"""

    PAGE_URL = LOGIN_URL
    PAGE_NAME = "登录"
    MENU_PATH: list[str] = []  # 登录页不在菜单中

    SELECTOR_PATH = ("login",)

    async def login(self, username: str, password: str) -> dict:
        """登录到 PBX 网管（流程实现见 app.web.login_flow.perform_login）

        Returns:
            {"status": "logged_in", "url": ...}

        Raises:
            SessionExpiredError: 登录失败（密码错误/被拒）
        """
        return await perform_login(self.session, self.selectors, username, password)

    async def logout(self) -> dict:
        """注销"""
        # 主题栏右上角退出按钮
        logout_selectors = [
            "a:has-text('退出登录')",
            "a:has-text('退出')",
            "a:has-text('注销')",
            "button:has-text('退出')",
            "button:has-text('注销')",
            ".logout-btn",
            "#logout",
            "[title='退出']",
            "[title='注销']",
            ".layui-nav-item a:has-text('退出')",
        ]
        clicked = False
        for sel in logout_selectors:
            try:
                btn = await self.page.query_selector(sel)
                if not btn:
                    continue
                visible = True
                if callable(getattr(btn, "is_visible", None)):
                    visible = await btn.is_visible()
                if not visible:
                    continue
                await btn.click(timeout=5000)
                clicked = True
                break
            except Exception:
                continue

        if not clicked:
            # JS fallback: find any visible element with logout text
            try:
                clicked = await self.page.evaluate(
                    """() => {
                         const words = ['退出登录','退出','注销','Logout','Log out'];
                         const nodes = [...document.querySelectorAll('a,button,span,div')];
                         for (const el of nodes) {
                           const text = (el.innerText || el.textContent || '').trim();
                           if (!words.some(w => text === w || text.includes(w))) continue;
                           const r = el.getBoundingClientRect();
                           const style = window.getComputedStyle(el);
                           if (r.width <= 0 || r.height <= 0) continue;
                           if (style.visibility === 'hidden' || style.display === 'none') continue;
                           el.click();
                           return true;
                         }
                         return false;
                       }"""
                )
            except Exception:
                clicked = False

        if not clicked:
            return {"status": "logout_btn_not_found"}

        # Wait for navigation to login page, but never hang.
        for state, timeout in (("domcontentloaded", 8000), ("load", 5000)):
            try:
                await self.page.wait_for_load_state(state, timeout=timeout)
                break
            except Exception:
                continue

        # Confirm logout by URL or login form presence; treat as success if we clicked.
        try:
            await self.page.wait_for_timeout(500)
        except Exception:
            pass
        url = ""
        try:
            url = self.page.url or ""
        except Exception:
            pass
        login_visible = False
        try:
            login_visible = await self.page.locator(
                "input[name='username'], input[type='password'], #username, #password"
            ).first.is_visible()
        except Exception:
            login_visible = False
        if "login" in url.lower() or login_visible:
            self.session.logged_in = False
            return {"status": "logged_out", "url": url}
        self.session.logged_in = False
        return {"status": "logged_out", "url": url, "confirmed": False}

    async def check_logged_in(self) -> bool:
        """检测当前是否处于已登录状态（主菜单可见）"""
        try:
            elem = await self.page.query_selector(self.common_sel["menu_container"])
            return elem is not None
        except Exception:
            return False
