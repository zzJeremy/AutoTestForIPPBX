"""PBX 网管登录流程单元测试（M2）

覆盖 app.web.login_flow.perform_login（用假的 Playwright page，不启动浏览器），
以及拆环后的两个调用方：
- LoginPage.login 委托 perform_login
- PBXPageBase._do_login（会话过期自动重登录）直接调用 perform_login，不再导入 LoginPage
"""

from unittest.mock import AsyncMock

import pytest

from app.web.exceptions import SessionExpiredError
from app.web.login_flow import LOGIN_URL, perform_login
from app.web.session import PBXSession

pytestmark = pytest.mark.unit

SELECTORS = {
    "common": {"menu_container": "#menu"},
    "login": {
        "username": "#user",
        "password": "#pwd",
        "submit": "#submit",
        "error_msg": ".err",
    },
}
BASE = "http://198.51.100.45"


class FakeElement:
    def __init__(self, text=None, attrs=None):
        self._text = text
        self._attrs = attrs or {}

    async def text_content(self):
        return self._text

    async def get_attribute(self, name):
        return self._attrs.get(name)


class FakeContext:
    def __init__(self, fail=False):
        self.cleared = 0
        self.fail = fail
        self.new_page = AsyncMock()

    async def clear_cookies(self):
        if self.fail:
            raise RuntimeError("context closed")
        self.cleared += 1


class FakePage:
    def __init__(
        self,
        *,
        urls_after_goto=None,
        elements=None,
        wait_ok=True,
        query_error=False,
        context=None,
    ):
        self.context = context or FakeContext()
        self.url = "about:blank"
        self._urls = list(urls_after_goto or [BASE + LOGIN_URL])
        self.elements = elements or {}
        self.wait_ok = wait_ok
        self.query_error = query_error
        self.gotos = []
        self.fills = []
        self.clicks = []
        self.waited = []

    async def goto(self, url, wait_until=None):
        self.gotos.append(url)
        self.url = self._urls.pop(0) if self._urls else url

    async def fill(self, selector, value):
        self.fills.append((selector, value))

    async def click(self, selector):
        self.clicks.append(selector)

    async def query_selector(self, selector):
        if self.query_error and selector != SELECTORS["login"]["error_msg"]:
            raise RuntimeError("frame detached")
        return self.elements.get(selector)

    async def wait_for_selector(self, selector, timeout=None):
        self.waited.append(selector)
        if not self.wait_ok:
            raise TimeoutError(selector)


def _session(page):
    return PBXSession(device_id="dev1", base_url=BASE, username="admin", password="pw", page=page)


# ---------------------------------------------------------------------------
# perform_login
# ---------------------------------------------------------------------------

async def test_login_success():
    page = FakePage()
    session = _session(page)

    result = await perform_login(session, SELECTORS, "admin", "secret")

    assert result == {"status": "logged_in", "url": BASE + LOGIN_URL}
    assert session.logged_in is True
    assert page.context.cleared == 1
    assert page.gotos == [BASE + LOGIN_URL]
    assert page.fills == [("#user", "admin"), ("#pwd", "secret")]
    assert page.clicks == ["#submit"]
    assert page.waited == ["#menu"]


async def test_login_goes_back_to_login_page_when_redirected():
    page = FakePage(urls_after_goto=[BASE + "/pbx/views/index", BASE + LOGIN_URL])

    await perform_login(_session(page), SELECTORS, "admin", "pw")

    assert page.gotos == [BASE + LOGIN_URL, BASE + LOGIN_URL]


async def test_login_fills_captcha_from_canvas():
    page = FakePage(elements={"canvas#canvas": FakeElement(attrs={"data-code": "7x9k"})})

    await perform_login(_session(page), SELECTORS, "admin", "pw")

    assert ("input#code", "7x9k") in page.fills


async def test_login_custom_captcha_selectors():
    selectors = {**SELECTORS, "login": {**SELECTORS["login"], "captcha_canvas": "#cv", "captcha_input": "#ci"}}
    page = FakePage(elements={"#cv": FakeElement(attrs={"data-code": "1234"})})

    await perform_login(_session(page), selectors, "admin", "pw")

    assert ("#ci", "1234") in page.fills


async def test_login_captcha_errors_are_ignored():
    page = FakePage(query_error=True)

    result = await perform_login(_session(page), SELECTORS, "admin", "pw")

    assert result["status"] == "logged_in"


async def test_login_clear_cookie_failure_is_ignored():
    page = FakePage(context=FakeContext(fail=True))

    result = await perform_login(_session(page), SELECTORS, "admin", "pw")

    assert result["status"] == "logged_in"


async def test_login_prefers_success_indicator():
    selectors = {**SELECTORS, "login": {**SELECTORS["login"], "success_indicator": ".welcome"}}
    page = FakePage()

    await perform_login(_session(page), selectors, "admin", "pw")

    assert page.waited == [".welcome"]


async def test_login_failure_reports_page_error_message():
    page = FakePage(wait_ok=False, elements={".err": FakeElement(text="密码错误")})
    session = _session(page)

    with pytest.raises(SessionExpiredError, match="密码错误"):
        await perform_login(session, SELECTORS, "admin", "bad")
    assert session.logged_in is False


async def test_login_failure_without_error_message():
    page = FakePage(wait_ok=False)

    with pytest.raises(SessionExpiredError, match="menu not appeared"):
        await perform_login(_session(page), SELECTORS, "admin", "bad")


async def test_login_failure_with_empty_error_text():
    page = FakePage(wait_ok=False, elements={".err": FakeElement(text="")})

    with pytest.raises(SessionExpiredError, match="unknown error"):
        await perform_login(_session(page), SELECTORS, "admin", "bad")


async def test_login_without_page_raises():
    with pytest.raises(RuntimeError, match="page not initialized"):
        await perform_login(_session(None), SELECTORS, "admin", "pw")


# ---------------------------------------------------------------------------
# 调用方
# ---------------------------------------------------------------------------

async def test_login_page_delegates_to_perform_login(monkeypatch):
    from app.web.pages import login_page as module

    fake = AsyncMock(return_value={"status": "logged_in", "url": "x"})
    monkeypatch.setattr(module, "perform_login", fake)
    session = _session(FakePage())
    page = module.LoginPage(session, SELECTORS)

    result = await page.login("admin", "pw")

    assert result == {"status": "logged_in", "url": "x"}
    fake.assert_awaited_once_with(session, SELECTORS, "admin", "pw")
    assert module.LoginPage.PAGE_URL == LOGIN_URL


async def test_page_base_relogin_uses_perform_login(monkeypatch):
    from app.web import page_base as module

    fake = AsyncMock(return_value={"status": "logged_in"})
    monkeypatch.setattr(module, "perform_login", fake)

    class _Page(module.PBXPageBase):
        PAGE_NAME = "t"

        def _load_page_selectors(self) -> dict:
            return {}

    session = _session(FakePage())
    await _Page(session, SELECTORS)._do_login()

    fake.assert_awaited_once_with(session, SELECTORS, "admin", "pw")
    assert session.logged_in is True


async def test_page_base_relogin_recreates_closed_page(monkeypatch):
    from app.web import page_base as module

    monkeypatch.setattr(module, "perform_login", AsyncMock())

    class _Page(module.PBXPageBase):
        PAGE_NAME = "t"

        def _load_page_selectors(self) -> dict:
            return {}

    context = FakeContext()
    new_page = FakePage()
    context.new_page.return_value = new_page
    session = PBXSession(
        device_id="dev1", base_url=BASE, username="admin", password="pw", page=None, context=context
    )

    await _Page(session, SELECTORS)._do_login()

    context.new_page.assert_awaited_once()
    assert session.page is new_page
