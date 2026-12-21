"""WebPagePlugin 运维操作的成功证据与边界测试（F408/F409/F410）。"""

import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.capabilities import web_page_plugin as web_page_plugin_module
from app.capabilities.web_page_plugin import WebPagePlugin

pytestmark = pytest.mark.unit

UPLOAD_SUCCESS_SELECTOR = "text=上传成功"
REBOOT_SELECTOR = "button:has-text('重启')"
RESET_SUCCESS_SELECTOR = ".layui-layer-msg:has-text('恢复出厂'):has-text('成功')"
AUTHENTICATED_SELECTOR = "#div_menu"
MIRROR_CHECKBOX_SELECTOR = "input[type='checkbox'][name='enableMirror']"
MIRROR_INTERFACE_SELECTOR = "input[name='mirrorInterface']"
APPLY_SELECTOR = "button:has-text('应用')"
ONE_KEY_APPLY_SELECTOR = "a:has-text('一键应用')"
LOGIN_MENU_SELECTOR = "#div_menu, .layui-side, a:has-text('退出')"


class FakeCheckbox:
    def __init__(self, checked=False):
        self.checked = checked

    async def is_checked(self):
        return self.checked


class FakePage:
    """最小 Playwright fake：只实现运维流程实际用到的页面能力。"""

    def __init__(self, *, checkbox=None, menu_visible=True):
        self.url = "http://pbx/pbx/views/index"
        self.checkbox = checkbox
        self.menu_visible = menu_visible
        self.missing_click_selectors = set()
        self.missing_wait_selectors = set()
        self.empty_wait_selectors = set()
        self.missing_fill_selectors = set()
        self.clicked_selectors = []
        self.filled_values = []
        self.toggle_checkbox = True
        self.uncheck_after_apply = False

        self.close = AsyncMock()
        self.on = MagicMock()
        self.goto = AsyncMock()
        self.wait_for_load_state = AsyncMock()
        self.title = AsyncMock(return_value="IPPBX")
        self.set_input_files = AsyncMock()
        self.click = AsyncMock(side_effect=self._click)
        self.fill = AsyncMock(side_effect=self._fill)
        self.query_selector = AsyncMock(side_effect=self._query_selector)
        self.wait_for_selector = AsyncMock(side_effect=self._wait_for_selector)

    async def _click(self, selector):
        self.clicked_selectors.append(selector)
        if selector in self.missing_click_selectors:
            raise RuntimeError(f"selector not found: {selector}")
        if selector == MIRROR_CHECKBOX_SELECTOR and self.checkbox is not None and self.toggle_checkbox:
            self.checkbox.checked = not self.checkbox.checked
        if selector == ONE_KEY_APPLY_SELECTOR and self.uncheck_after_apply and self.checkbox is not None:
            self.checkbox.checked = False

    async def _fill(self, selector, value):
        if selector in self.missing_fill_selectors:
            raise RuntimeError(f"selector not found: {selector}")
        self.filled_values.append((selector, value))

    async def _query_selector(self, selector):
        if selector == MIRROR_CHECKBOX_SELECTOR:
            return self.checkbox
        if selector == AUTHENTICATED_SELECTOR and self.menu_visible:
            return object()
        return None

    async def _wait_for_selector(self, selector, timeout=None):
        if selector in self.missing_wait_selectors:
            raise RuntimeError(f"selector not found: {selector}")
        if selector in self.empty_wait_selectors:
            return None
        if selector == AUTHENTICATED_SELECTOR and not self.menu_visible:
            return None
        return object()


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr(web_page_plugin_module.asyncio, "sleep", sleep)
    return sleep


def _install_fake_playwright(monkeypatch, tmp_path):
    runs = []

    def create_manager():
        browser = MagicMock()
        browser.is_connected.return_value = True
        browser.close = AsyncMock()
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


async def test_setup_reuses_connected_browser(monkeypatch, tmp_path):
    factory, runs = _install_fake_playwright(monkeypatch, tmp_path)
    plugin = WebPagePlugin()

    await plugin.setup()
    await plugin.setup()

    assert factory.call_count == 1
    assert len(runs) == 1
    runs[0][1].chromium.launch.assert_awaited_once_with(headless=True)
    await plugin.teardown()


async def test_setup_replaces_disconnected_browser(monkeypatch, tmp_path):
    _factory, runs = _install_fake_playwright(monkeypatch, tmp_path)
    plugin = WebPagePlugin()
    await plugin.setup()
    old_manager, old_playwright, old_browser = runs[0]
    old_browser.is_connected.return_value = False

    await plugin.setup()

    assert len(runs) == 2
    old_browser.close.assert_awaited_once_with()
    old_playwright.stop.assert_awaited_once_with()
    assert plugin._browser is runs[1][2]
    await plugin.teardown()


async def test_setup_after_teardown_creates_new_browser(monkeypatch, tmp_path):
    factory, runs = _install_fake_playwright(monkeypatch, tmp_path)
    plugin = WebPagePlugin()
    await plugin.setup()
    first_browser = plugin._browser

    await plugin.teardown()
    await plugin.setup()

    assert factory.call_count == 2
    assert len(runs) == 2
    assert plugin._browser is runs[1][2]
    assert plugin._browser is not first_browser
    await plugin.teardown()


def _operation_plugin(page, *, healthy=True):
    plugin = WebPagePlugin()
    plugin._pages = {"main": page}
    plugin._open_and_login = AsyncMock(return_value="main")
    plugin._navigate = AsyncMock()
    plugin._wait_healthy = AsyncMock(return_value=healthy)
    return plugin


def _factory_reset_plugin(main_page, verify_page, *, login_error=None):
    plugin = _operation_plugin(main_page)
    plugin._pages["verify"] = verify_page
    plugin._launch = AsyncMock(return_value={"page_id": "verify"})
    plugin._login = AsyncMock(side_effect=login_error)
    return plugin


async def test_navigate_without_page_id_auto_launches_from_url():
    page = FakePage()
    plugin = WebPagePlugin()
    plugin._browser = MagicMock()
    plugin._browser.new_page = AsyncMock(return_value=page)

    result = await plugin._navigate(url="http://192.0.2.7/pbx/views/index")

    plugin._browser.new_page.assert_awaited_once_with()
    page.goto.assert_awaited_once_with(
        "http://192.0.2.7/pbx/views/index", wait_until="networkidle"
    )
    assert result["page_id"] in plugin._pages
    assert result["auto_launched"] is True
    assert result["title"] == "IPPBX"


async def test_navigate_with_explicit_page_id_does_not_launch():
    page = FakePage()
    plugin = WebPagePlugin()
    plugin._pages["main"] = page
    plugin._launch = AsyncMock()

    result = await plugin._navigate(
        page_id="main", url="http://192.0.2.7/pbx/views/index"
    )

    plugin._launch.assert_not_awaited()
    assert result["page_id"] == "main"
    assert "auto_launched" not in result


async def test_navigate_without_url_fails_before_launch():
    plugin = WebPagePlugin()
    plugin._browser = MagicMock()
    plugin._browser.new_page = AsyncMock()

    with pytest.raises(ValueError, match="missing required params: url"):
        await plugin._navigate()

    plugin._browser.new_page.assert_not_awaited()


@pytest.mark.parametrize("missing_mode", ["raises", "returns_none"])
async def test_f408_missing_upload_success_evidence_fails_before_reboot(missing_mode, no_sleep):
    page = FakePage()
    if missing_mode == "raises":
        page.missing_wait_selectors.add(UPLOAD_SUCCESS_SELECTOR)
    else:
        page.empty_wait_selectors.add(UPLOAD_SUCCESS_SELECTOR)
    plugin = _operation_plugin(page)

    assert await plugin._upload_firmware(file_path=__file__, url="http://pbx", reboot_wait=0) is False

    page.wait_for_selector.assert_awaited_once_with(UPLOAD_SUCCESS_SELECTOR, timeout=60000)
    assert REBOOT_SELECTOR not in page.clicked_selectors
    plugin._wait_healthy.assert_not_awaited()
    no_sleep.assert_not_awaited()
    page.close.assert_awaited_once_with()


async def test_f408_missing_reboot_button_fails_before_health_check(no_sleep):
    page = FakePage()
    page.missing_click_selectors.add(REBOOT_SELECTOR)
    plugin = _operation_plugin(page)

    assert await plugin._upload_firmware(file_path=__file__, url="http://pbx", reboot_wait=0) is False

    page.wait_for_selector.assert_awaited_once_with(UPLOAD_SUCCESS_SELECTOR, timeout=60000)
    plugin._wait_healthy.assert_not_awaited()
    no_sleep.assert_not_awaited()
    page.close.assert_awaited_once_with()


async def test_f408_normal_fake_page_requires_evidence_and_passes(no_sleep):
    page = FakePage()
    plugin = _operation_plugin(page, healthy=True)

    assert await plugin._upload_firmware(file_path=__file__, url="http://pbx", reboot_wait=0) is True

    page.set_input_files.assert_awaited_once_with("input[type='file']", __file__)
    page.wait_for_selector.assert_awaited_once_with(UPLOAD_SUCCESS_SELECTOR, timeout=60000)
    assert page.clicked_selectors == ["button:has-text('上传')", REBOOT_SELECTOR]
    no_sleep.assert_awaited_once_with(0)
    plugin._wait_healthy.assert_awaited_once_with("main", page, "http://pbx")
    page.close.assert_awaited_once_with()


async def test_f410_missing_enable_checkbox_fails_without_applying():
    page = FakePage(checkbox=None)
    plugin = _operation_plugin(page)

    assert await plugin._enable_mirror(interface="eth0", url="http://pbx", apply_wait=0) is False

    page.query_selector.assert_awaited_once_with(MIRROR_CHECKBOX_SELECTOR)
    assert page.filled_values == []
    assert APPLY_SELECTOR not in page.clicked_selectors
    assert ONE_KEY_APPLY_SELECTOR not in page.clicked_selectors
    page.close.assert_awaited_once_with()


async def test_f410_unchecked_box_is_enabled_and_final_state_verified():
    checkbox = FakeCheckbox(checked=False)
    page = FakePage(checkbox=checkbox)
    plugin = _operation_plugin(page)

    assert await plugin._enable_mirror(interface="eth0", url="http://pbx", apply_wait=0) is True

    assert page.clicked_selectors == [MIRROR_CHECKBOX_SELECTOR, APPLY_SELECTOR, ONE_KEY_APPLY_SELECTOR]
    assert page.filled_values == [(MIRROR_INTERFACE_SELECTOR, "eth0")]
    assert checkbox.checked is True
    assert page.query_selector.await_count == 2
    page.close.assert_awaited_once_with()


async def test_f410_already_checked_box_is_not_toggled_off():
    checkbox = FakeCheckbox(checked=True)
    page = FakePage(checkbox=checkbox)
    plugin = _operation_plugin(page)

    assert await plugin._enable_mirror(interface="wan0", url="http://pbx", apply_wait=0) is True

    assert MIRROR_CHECKBOX_SELECTOR not in page.clicked_selectors
    assert page.clicked_selectors == [APPLY_SELECTOR, ONE_KEY_APPLY_SELECTOR]
    assert checkbox.checked is True
    page.close.assert_awaited_once_with()


async def test_f410_click_that_does_not_check_box_fails_before_apply():
    checkbox = FakeCheckbox(checked=False)
    page = FakePage(checkbox=checkbox)
    page.toggle_checkbox = False
    plugin = _operation_plugin(page)

    assert await plugin._enable_mirror(interface="eth0", url="http://pbx", apply_wait=0) is False

    assert page.filled_values == []
    assert APPLY_SELECTOR not in page.clicked_selectors
    page.close.assert_awaited_once_with()


async def test_f410_box_unchecked_after_apply_fails():
    checkbox = FakeCheckbox(checked=False)
    page = FakePage(checkbox=checkbox)
    page.uncheck_after_apply = True
    plugin = _operation_plugin(page)

    assert await plugin._enable_mirror(interface="eth0", url="http://pbx", apply_wait=0) is False

    assert page.clicked_selectors == [MIRROR_CHECKBOX_SELECTOR, APPLY_SELECTOR, ONE_KEY_APPLY_SELECTOR]
    assert checkbox.checked is False
    page.close.assert_awaited_once_with()


async def test_f410_missing_apply_button_fails():
    page = FakePage(checkbox=FakeCheckbox(checked=True))
    page.missing_click_selectors.add(APPLY_SELECTOR)
    plugin = _operation_plugin(page)

    assert await plugin._enable_mirror(interface="eth0", url="http://pbx", apply_wait=0) is False

    assert ONE_KEY_APPLY_SELECTOR not in page.clicked_selectors
    page.close.assert_awaited_once_with()


async def test_f409_missing_confirmation_fails_before_verification(no_sleep):
    main_page = FakePage()
    main_page.missing_click_selectors.add("button:has-text('确定')")
    verify_page = FakePage()
    plugin = _factory_reset_plugin(main_page, verify_page)

    assert (
        await plugin._factory_reset(
            url="http://pbx",
            username="u",
            password="p",
            default_username="factory-user",
            default_password="factory-password",
            reboot_wait=0,
        )
        is False
    )

    main_page.wait_for_selector.assert_not_awaited()
    plugin._launch.assert_not_awaited()
    plugin._login.assert_not_awaited()
    no_sleep.assert_not_awaited()
    main_page.close.assert_awaited_once_with()
    verify_page.close.assert_not_awaited()


@pytest.mark.parametrize("missing_mode", ["raises", "returns_none"])
async def test_f409_missing_reset_success_evidence_fails_before_verification(missing_mode, no_sleep):
    main_page = FakePage()
    if missing_mode == "raises":
        main_page.missing_wait_selectors.add(RESET_SUCCESS_SELECTOR)
    else:
        main_page.empty_wait_selectors.add(RESET_SUCCESS_SELECTOR)
    verify_page = FakePage()
    plugin = _factory_reset_plugin(main_page, verify_page)

    assert (
        await plugin._factory_reset(
            url="http://pbx",
            username="u",
            password="p",
            default_username="factory-user",
            default_password="factory-password",
            reboot_wait=0,
        )
        is False
    )

    main_page.wait_for_selector.assert_awaited_once_with(RESET_SUCCESS_SELECTOR, timeout=60000)
    plugin._launch.assert_not_awaited()
    plugin._login.assert_not_awaited()
    no_sleep.assert_not_awaited()
    main_page.close.assert_awaited_once_with()
    verify_page.close.assert_not_awaited()


async def test_f409_default_login_without_authenticated_menu_is_not_success():
    main_page = FakePage()
    verify_page = FakePage(menu_visible=False)
    plugin = _factory_reset_plugin(main_page, verify_page)

    assert (
        await plugin._factory_reset(
            url="http://pbx",
            username="u",
            password="p",
            default_username="factory-user",
            default_password="factory-password",
            reboot_wait=0,
        )
        is False
    )

    plugin._login.assert_awaited_once_with(
        page_id="verify",
        url="http://pbx/pbx/views/login",
        username="factory-user",
        password="factory-password",
    )
    verify_page.wait_for_selector.assert_awaited_once_with(AUTHENTICATED_SELECTOR, timeout=15000)
    main_page.close.assert_awaited_once_with()
    verify_page.close.assert_awaited_once_with()


async def test_f409_normal_fake_page_requires_reset_and_login_evidence(no_sleep):
    main_page = FakePage()
    verify_page = FakePage(menu_visible=True)
    plugin = _factory_reset_plugin(main_page, verify_page)

    assert (
        await plugin._factory_reset(
            url="http://pbx",
            username="u",
            password="p",
            default_username="factory-user",
            default_password="factory-password",
            reboot_wait=0,
        )
        is True
    )

    assert main_page.clicked_selectors == ["button:has-text('恢复出厂')", "button:has-text('确定')"]
    main_page.wait_for_selector.assert_awaited_once_with(RESET_SUCCESS_SELECTOR, timeout=60000)
    no_sleep.assert_awaited_once_with(0)
    verify_page.wait_for_selector.assert_awaited_once_with(AUTHENTICATED_SELECTOR, timeout=15000)
    main_page.close.assert_awaited_once_with()
    verify_page.close.assert_awaited_once_with()


class FakeLoginLocator:
    def __init__(self, *, counts=None, visibles=None, click_error=None):
        self.count = AsyncMock(side_effect=counts or [0] * 20)
        self.is_visible = AsyncMock(side_effect=visibles or [False] * 20)
        self.click = AsyncMock(side_effect=click_error)


class FakeLoginLocatorHandle:
    def __init__(self, locator):
        self.first = locator


class FakeLoginPage:
    def __init__(self, locator, *, login_error=None):
        self.url = "http://pbx/pbx/views/login"
        self.context = SimpleNamespace(clear_cookies=AsyncMock())
        self.goto = AsyncMock()
        self.fill = AsyncMock()
        self.click = AsyncMock()
        self.query_selector = AsyncMock(return_value=None)
        self.wait_for_load_state = AsyncMock()
        self.wait_for_url = AsyncMock()
        self.wait_for_selector = AsyncMock()
        self.wait_for_timeout = AsyncMock()
        self.locator = MagicMock(
            return_value=FakeLoginLocatorHandle(locator)
        )
        self.login_error = login_error
        if login_error is not None:
            self.wait_for_url.side_effect = TimeoutError("index page did not appear")


def _login_plugin(page):
    plugin = WebPagePlugin()
    plugin._pages = {"main": page}
    return plugin


async def test_login_missing_post_login_modal_uses_short_poll_not_5s_wait(no_sleep):
    locator = FakeLoginLocator(counts=[0] * 10)
    page = FakeLoginPage(locator)
    plugin = _login_plugin(page)

    result = await plugin._login(
        page_id="main", url="http://pbx/pbx/views/login",
        username="admin", password="pw",
    )

    assert result["status"] == "logged_in"
    assert locator.count.await_count == 10
    assert locator.is_visible.await_count == 0
    assert locator.click.await_count == 0
    assert no_sleep.await_count == 10
    assert all(call.args == (0.1,) for call in no_sleep.await_args_list)
    assert page.wait_for_selector.await_args.args[0] == LOGIN_MENU_SELECTOR
    assert page.wait_for_selector.await_args.kwargs == {
        "state": "attached", "timeout": 15000,
    }


async def test_login_delayed_post_login_modal_is_still_clicked(no_sleep):
    locator = FakeLoginLocator(
        counts=[1, 1, 1],
        visibles=[False, True, True],
    )
    page = FakeLoginPage(locator)
    plugin = _login_plugin(page)

    result = await plugin._login(
        page_id="main", url="http://pbx/pbx/views/login",
        username="admin", password="pw",
    )

    assert result["status"] == "logged_in"
    assert no_sleep.await_count == 1
    assert no_sleep.await_args_list[0].args == (0.1,)
    locator.click.assert_awaited_once_with()
    page.wait_for_load_state.assert_any_await("networkidle")
    page.wait_for_timeout.assert_awaited_once_with(500)
    assert page.wait_for_selector.await_args.args[0] == LOGIN_MENU_SELECTOR


async def test_login_modal_click_failure_is_not_success_without_menu(no_sleep):
    locator = FakeLoginLocator(counts=[1], visibles=[True], click_error=RuntimeError("modal gone"))
    page = FakeLoginPage(locator)
    plugin = _login_plugin(page)

    result = await plugin._login(
        page_id="main", url="http://pbx/pbx/views/login",
        username="admin", password="pw",
    )

    # 弹层点击失败只降级 debug，仍以主菜单断言决定登录结果。
    assert result["status"] == "logged_in"
    page.wait_for_timeout.assert_not_awaited()
    assert page.wait_for_selector.await_args.args[0] == LOGIN_MENU_SELECTOR
