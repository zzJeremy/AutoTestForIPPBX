"""PBX Web 浏览器、context、page 的跨批次生命周期回归。"""

import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.capabilities.pbx_web_plugin import PBXWebPlugin
from app.web.session import PBXSession

pytestmark = pytest.mark.unit


class FakePage:
    def __init__(self, context):
        self.context = context
        self.closed = False
        self.close = AsyncMock(side_effect=self._close)

    def is_closed(self):
        return self.closed

    async def _close(self):
        self.closed = True


class FakeContext:
    def __init__(self, browser):
        self.browser = browser
        self.pages = []
        self.closed = False
        self.new_page = AsyncMock(side_effect=self._new_page)
        self.close = AsyncMock(side_effect=self._close)

    async def _new_page(self):
        page = FakePage(self)
        self.pages.append(page)
        return page

    async def _close(self):
        self.closed = True


class FakeBrowser:
    def __init__(self):
        self.connected = True
        self.contexts = []
        self.new_page = MagicMock()
        self.new_context = AsyncMock(side_effect=self._new_context)
        self.close = AsyncMock(side_effect=self._close)

    def is_connected(self):
        return self.connected

    async def _new_context(self):
        context = FakeContext(self)
        self.contexts.append(context)
        return context

    async def _close(self):
        self.connected = False


def _session():
    return PBXSession(
        device_id="dev-1",
        base_url="http://192.0.2.10",
        username="u",
        password="p",
    )


@pytest.fixture
def playwright_runs(monkeypatch, tmp_path):
    runs = []

    def create_manager():
        browser = FakeBrowser()
        playwright = MagicMock()
        playwright.chromium.launch = AsyncMock(return_value=browser)
        playwright.stop = AsyncMock()
        manager = MagicMock()
        manager.start = AsyncMock(return_value=playwright)
        runs.append((manager, playwright, browser))
        return manager

    factory = MagicMock(side_effect=create_manager)
    monkeypatch.setitem(
        sys.modules,
        "playwright.async_api",
        SimpleNamespace(async_playwright=factory),
    )
    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: SimpleNamespace(
            playwright_headless=True,
            screenshot_dir=str(tmp_path / "screenshots"),
        ),
    )
    return factory, runs


async def test_session_keys_are_normalized_for_evidence_capture():
    plugin = PBXWebPlugin()
    session = plugin._get_or_create_session(1, "http://192.0.2.10", "u", "p")

    assert session.device_id == "1"
    assert plugin._get_session("1") is session
    assert plugin._session_mgr.get(1) is None


async def test_session_page_is_created_from_its_own_context():
    plugin = PBXWebPlugin()
    browser = FakeBrowser()
    plugin._browser = browser
    session = _session()

    await plugin._ensure_session_page(session)

    browser.new_context.assert_awaited_once_with()
    browser.new_page.assert_not_called()
    assert session.page.context is session.context
    assert session.context.browser is browser
    assert session.browser is browser
    assert session.has_page_for_browser(browser) is True


async def test_closed_session_page_is_rebuilt_from_current_browser():
    plugin = PBXWebPlugin()
    browser = FakeBrowser()
    plugin._browser = browser
    session = _session()
    await plugin._ensure_session_page(session)
    old_page, old_context = session.page, session.context
    await old_page.close()

    await plugin._ensure_session_page(session)

    assert old_page.closed is True
    assert old_context.closed is True
    assert session.page is not old_page
    assert session.page.context is session.context
    assert session.context.browser is browser


async def test_session_page_from_old_browser_is_not_reused():
    plugin = PBXWebPlugin()
    old_browser = FakeBrowser()
    new_browser = FakeBrowser()
    plugin._browser = old_browser
    session = _session()
    await plugin._ensure_session_page(session)
    old_page, old_context = session.page, session.context
    plugin._browser = new_browser

    await plugin._ensure_session_page(session)

    assert old_page.closed is True
    assert old_context.closed is True
    assert session.browser is new_browser
    assert session.page.context is session.context
    assert session.context.browser is new_browser
    assert session.has_page_for_browser(old_browser) is False
    assert session.has_page_for_browser(new_browser) is True


async def test_teardown_clears_sessions_and_next_batch_gets_usable_page(
    playwright_runs,
):
    factory, runs = playwright_runs
    plugin = PBXWebPlugin()

    await plugin.setup()
    first_browser = runs[0][2]
    first_session = plugin._session_mgr.get_or_create(
        "dev-1", "http://192.0.2.10", "u", "p"
    )
    await plugin._ensure_session_page(first_session)
    first_session.logged_in = True
    first_page, first_context = first_session.page, first_session.context

    await plugin.teardown()

    assert first_page.closed is True
    assert first_context.closed is True
    assert first_browser.connected is False
    assert plugin._session_mgr.get("dev-1") is None
    assert first_session.page is None
    assert first_session.context is None
    assert first_session.browser is None
    assert first_session.logged_in is False

    await plugin.setup()
    second_browser = runs[1][2]
    second_session = plugin._session_mgr.get_or_create(
        "dev-1", "http://192.0.2.10", "u", "p"
    )
    await plugin._ensure_session_page(second_session)

    assert factory.call_count == 2
    assert second_browser is not first_browser
    assert second_session is not first_session
    assert second_session.page.closed is False
    assert second_session.page.context is second_session.context
    assert second_session.context.browser is second_browser
    assert second_session.has_page_for_browser(second_browser) is True
    await plugin.teardown()
