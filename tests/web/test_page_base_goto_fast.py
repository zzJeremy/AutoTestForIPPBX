"""PBXPageBase goto / wait_page_loaded 固定开销回归（无设备访问）。

覆盖 Phase 1 去固定开销：
- wait_page_loaded 不再 wait_for_selector(iframe, 2000)，改为即时 query_selector；
- goto networkidle 超时 5s，超时但已在目标业务页直接采信，否则仍走
  domcontentloaded(15s) 回退与登录重定向重登逻辑。
"""

from unittest.mock import AsyncMock

import pytest

from app.web import page_base
from app.web.page_base import PBXPageBase
from app.web.session import PBXSession

pytestmark = pytest.mark.unit

BASE = "http://198.51.100.45"
TARGET_PATH = "/pbx/views/testPage"
TARGET_URL = BASE + TARGET_PATH
IFRAME_SEL = "iframe#mainIframe"
CARD_SEL = ".layui-card.inside-card"
STANDBY_SEL = ".standby-warning"

SELECTORS = {
    "common": {
        "iframe": IFRAME_SEL,
        "content_card": CARD_SEL,
        "standby_warning": STANDBY_SEL,
    }
}


class _TargetPage(PBXPageBase):
    PAGE_URL = TARGET_PATH
    PAGE_NAME = "测试页"
    MENU_PATH = []

    def _load_page_selectors(self) -> dict:
        return {}


class FakeFrame:
    def __init__(self, exc=None):
        self.calls = []
        self.exc = exc

    async def wait_for_selector(self, selector, timeout=None, **kwargs):
        self.calls.append((selector, timeout))
        if self.exc is not None:
            raise self.exc
        return object()


class FakeIframeHandle:
    def __init__(self, frame=None, exc=None):
        self.frame = frame
        self.exc = exc
        self.content_frame_calls = 0

    async def content_frame(self):
        self.content_frame_calls += 1
        if self.exc is not None:
            raise self.exc
        return self.frame


class FakePage:
    def __init__(self, url=TARGET_URL):
        self.url = url
        self.goto_calls = []
        self.selector_waits = []
        self.query_calls = []
        self.elements = {}
        self.goto_impl = None
        self.query_exc = None

    async def goto(self, url, **kwargs):
        self.goto_calls.append((url, kwargs))
        if self.goto_impl is not None:
            await self.goto_impl(url, **kwargs)
        return None

    async def title(self):
        return "PBX"

    async def query_selector(self, selector):
        self.query_calls.append(selector)
        if self.query_exc is not None:
            raise self.query_exc
        return self.elements.get(selector)

    async def wait_for_selector(self, selector, timeout=None, state=None):
        self.selector_waits.append((selector, timeout, state))
        return object()


class NoQueryPage:
    def __init__(self):
        self.url = TARGET_URL
        self.selector_waits = []

    async def wait_for_selector(self, selector, timeout=None, state=None):
        self.selector_waits.append((selector, timeout, state))
        return object()


def _session(page):
    return PBXSession(
        device_id="dev1",
        base_url=BASE,
        username="admin",
        password="pw",
        page=page,
        logged_in=True,
    )


def _page(page):
    return _TargetPage(_session(page), SELECTORS)


async def test_wait_page_loaded_queries_iframe_immediately_then_waits_main_card():
    page = FakePage()
    target = _page(page)

    await target.wait_page_loaded(timeout=4321)

    assert page.query_calls == [IFRAME_SEL]
    assert page.selector_waits == [(CARD_SEL, 4321, None)]


async def test_wait_page_loaded_uses_iframe_content_frame_when_present():
    frame = FakeFrame()
    iframe = FakeIframeHandle(frame=frame)
    page = FakePage()
    page.elements[IFRAME_SEL] = iframe
    target = _page(page)

    await target.wait_page_loaded(timeout=999)

    assert page.query_calls == [IFRAME_SEL]
    assert iframe.content_frame_calls == 1
    assert frame.calls == [(CARD_SEL, 999)]
    assert page.selector_waits == []


async def test_wait_page_loaded_falls_back_to_main_when_iframe_lookup_fails():
    frame = FakeFrame()
    iframe = FakeIframeHandle(frame=frame, exc=RuntimeError("frame detached"))
    page = FakePage()
    page.elements[IFRAME_SEL] = iframe
    target = _page(page)

    await target.wait_page_loaded(timeout=777)

    assert frame.calls == []
    assert page.selector_waits == [(CARD_SEL, 777, None)]


async def test_wait_page_loaded_falls_back_when_query_selector_raises():
    page = FakePage()
    page.query_exc = RuntimeError("page navigating")
    target = _page(page)

    await target.wait_page_loaded(timeout=555)

    assert page.query_calls == [IFRAME_SEL]
    assert page.selector_waits == [(CARD_SEL, 555, None)]


async def test_wait_page_loaded_supports_page_without_query_selector():
    page = NoQueryPage()
    target = _page(page)

    await target.wait_page_loaded(timeout=333)

    assert page.selector_waits == [(CARD_SEL, 333, None)]


async def test_goto_uses_domcontentloaded_and_bounded_networkidle_wait():
    page = FakePage(url=TARGET_URL)

    async def goto_impl(url, **kwargs):
        page.url = TARGET_URL

    page.goto_impl = goto_impl
    target = _page(page)

    result = await target.goto(via_menu=True)

    assert page.goto_calls == [(TARGET_URL, {"wait_until": "domcontentloaded", "timeout": 5000})]
    assert page.selector_waits == [(CARD_SEL, 15000, None)]
    assert result == {"url": TARGET_URL, "title": "PBX"}


async def test_goto_falls_back_domcontentloaded_15000_when_first_navigation_fails():
    page = FakePage(url=TARGET_URL)

    async def goto_impl(url, **kwargs):
        if kwargs.get("timeout") == 5000:
            page.url = BASE + "/pbx/views/login"
            raise TimeoutError("navigation timeout")
        page.url = TARGET_URL

    page.goto_impl = goto_impl
    target = _page(page)

    result = await target.goto(via_menu=True)

    assert [call[1] for call in page.goto_calls] == [
        {"wait_until": "domcontentloaded", "timeout": 5000},
        {"wait_until": "domcontentloaded", "timeout": 15000},
    ]
    assert result == {"url": TARGET_URL, "title": "PBX"}


async def test_goto_login_redirect_still_relogs_and_retries(monkeypatch):
    perform_login = AsyncMock(return_value={"status": "logged_in"})
    monkeypatch.setattr(page_base, "perform_login", perform_login)
    page = FakePage(url=TARGET_URL)

    async def goto_impl(url, **kwargs):
        if kwargs.get("timeout") == 5000:
            page.url = BASE + "/pbx/views/login"
            return
        page.url = TARGET_URL

    page.goto_impl = goto_impl
    target = _page(page)

    result = await target.goto(via_menu=True)

    perform_login.assert_awaited_once()
    assert [call[1] for call in page.goto_calls] == [
        {"wait_until": "domcontentloaded", "timeout": 5000},
        {"wait_until": "domcontentloaded", "timeout": 15000},
    ]
    assert result == {"url": TARGET_URL, "title": "PBX"}
