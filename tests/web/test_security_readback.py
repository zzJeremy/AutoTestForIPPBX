"""F601-F604 页面回读与 PBXWeb action 的单元测试。

只使用 fake page/peer 验证真实页面对象会重新查询已保存的表格或表单控件；
不访问设备，也不把提交参数回显当作回读证据。
"""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.capabilities.pbx_web_plugin import PBXWebPlugin
from app.web.exceptions import ElementNotFoundError
from app.web.pages.security_config.access_white_list_page import AccessWhiteListPage
from app.web.pages.security_config.admin_group_page import AdminGroupPage
from app.web.pages.security_config.admin_user_page import AdminUserPage
from app.web.pages.security_config.remote_config_page import RemoteConfigPage
from app.web.selectors import load_selectors
from app.web.session import PBXSession

pytestmark = pytest.mark.unit


class FakeField:
    def __init__(self, value="", checked=False):
        self.value = value
        self.checked = checked

    async def input_value(self):
        return self.value

    async def is_checked(self):
        return self.checked

    async def text_content(self):
        return str(self.value)

    async def get_attribute(self, name):
        return "layui-disabled" if name == "class" else None

    async def click(self):
        return None


class FakeCell:
    def __init__(self, text):
        self.text = text

    async def text_content(self):
        return self.text


class FakeRow:
    def __init__(self, values):
        self.values = values

    async def query_selector_all(self, selector):
        assert selector == "td"
        return [FakeCell(value) for value in self.values]


class FakePage:
    """最小 LayUI DOM：支持表格分页读取与远程表单控件读取。"""

    def __init__(self, headers, rows, fields=None, delete_on_confirm=False):
        self.headers = headers
        self.rows = rows
        self.fields = fields or {}
        self.delete_on_confirm = delete_on_confirm
        self.events = []
        self.url = "http://192.0.2.1/pbx/views/securityConfig/adminGroup"

    async def goto(self, url, **kwargs):
        self.events.append(("goto", url))
        self.url = url
        return None

    async def title(self):
        return "PBX"

    async def wait_for_selector(self, selector, **kwargs):
        if selector == "iframe#mainIframe":
            return None
        if selector in self.fields:
            return self.fields[selector]
        if selector.startswith("input[name="):
            return self.fields.setdefault(selector, FakeField())
        return FakeField()

    async def query_selector(self, selector):
        if selector in {
            ".standby-warning, .layui-header .warning-tip",
            "a.layui-laypage-next",
        }:
            return None
        if self.delete_on_confirm and selector == ".layui-layer":
            return FakeField("confirm")
        if "td a:has-text('删除')" in selector and any(
            str(value) in selector and any(str(cell) == str(value) for cell in row)
            for row in self.rows
            for value in row
        ):
            return FakeField()
        return self.fields.get(selector)

    async def query_selector_all(self, selector):
        self.events.append(("query_all", selector))
        if selector == ".layui-table-header th:not(.layui-table-patch)":
            return [FakeCell(header) for header in self.headers]
        if selector == ".layui-table-body tr":
            return [FakeRow(row) for row in self.rows]
        return []

    async def click(self, selector, **kwargs):
        self.events.append(("click", selector))
        if selector == ".layui-layer-btn .layui-layer-btn0" and self.delete_on_confirm:
            self.rows.clear()
        if selector.startswith(".layui-form-switch:has(input[name='"):
            name = selector.split("input[name='", 1)[1].split("']", 1)[0]
            field = self.fields.get(f"input[name='{name}'][type='checkbox']")
            if field is not None:
                field.checked = not field.checked

    async def fill(self, selector, value, **kwargs):
        self.events.append(("fill", selector, value))
        self.fields.setdefault(selector, FakeField()).value = value

    async def dispatch_event(self, selector, event):
        self.events.append(("dispatch", selector, event))

    async def wait_for_load_state(self, state):
        self.events.append(("load", state))


def _session(page):
    return PBXSession(
        device_id="dev1",
        base_url="http://192.0.2.1",
        username="admin",
        password="secret",
        page=page,
        logged_in=True,
    )


def test_security_page_routes_match_documented_pbx_routes():
    selectors = load_selectors()
    security = selectors["security_config"]

    assert AdminGroupPage.PAGE_URL == security["admin_group"]["url"] == (
        "/pbx/views/securityConfig/sysAdminGroupConfig"
    )
    assert AdminUserPage.PAGE_URL == security["admin_user"]["url"] == (
        "/pbx/views/securityConfig/sysAdminUserConfig"
    )
    assert AccessWhiteListPage.PAGE_URL == security["access_white_list"]["url"] == (
        "/pbx/views/securityConfig/sysAccessWhiteList"
    )


async def test_admin_group_add_returns_post_submit_table_readback():
    fake_page = FakePage(["用户组", "备注"], [["ops", "audit"]])
    page = AdminGroupPage(_session(fake_page), load_selectors())

    result = await page.add("ops", ["system_status"])

    assert result["added"] is True
    assert result["submitted_menus"] == ["system_status"]
    assert result["readback"] == {
        "name": "ops",
        "found": True,
        "row": {"用户组": "ops", "备注": "audit"},
    }
    save_index = next(
        index
        for index, event in enumerate(fake_page.events)
        if event[0] == "click" and "保存" in event[1]
    )
    readback_index = next(
        index
        for index, event in enumerate(fake_page.events)
        if event == ("query_all", ".layui-table-header th:not(.layui-table-patch)")
    )
    assert readback_index > save_index


async def test_admin_group_add_fails_when_saved_row_is_missing():
    fake_page = FakePage(["用户组", "备注"], [])
    page = AdminGroupPage(_session(fake_page), load_selectors())

    result = await page.add("ops", [])

    assert result["added"] is False
    assert result["readback"]["found"] is False
    assert result["readback"]["row"] is None


@pytest.mark.parametrize(
    "page_cls,method,value,headers,rows",
    [
        (AdminGroupPage, "readback", "ops", ["用户组"], [["ops"]]),
        (AdminUserPage, "readback", "auditor", ["用户名"], [["auditor"]]),
    ],
)
async def test_table_readback_matches_exact_persisted_cell(
    page_cls, method, value, headers, rows
):
    fake_page = FakePage(headers, rows)
    page = page_cls(_session(fake_page), load_selectors())

    result = await getattr(page, method)(value)

    assert result["found"] is True
    assert result["row"] == {headers[0]: value}


async def test_admin_user_add_fails_without_username_readback():
    fake_page = FakePage(["用户名"], [["someone-else"]])
    page = AdminUserPage(_session(fake_page), load_selectors())

    result = await page.add("auditor", "Strong@123", "ops", False)

    assert result["added"] is False
    assert result["readback"]["found"] is False


async def test_remote_config_query_returns_typed_real_control_values():
    selectors = load_selectors()
    remote = selectors["security_config"]["remote_config"]
    fake_page = FakePage(
        [],
        [],
        {
            remote["http_port"]: FakeField("8080"),
            remote["https_port"]: FakeField("8443"),
            remote["ssh_switch"]: FakeField(checked=False),
            remote["ssh_port"]: FakeField("2222"),
        },
    )

    result = await RemoteConfigPage(_session(fake_page), selectors).query()

    assert result == {
        "http_port": 8080,
        "https_port": 8443,
        "ssh_enable": False,
        "ssh_port": 2222,
    }


async def test_remote_config_query_fails_when_a_required_control_is_missing():
    selectors = load_selectors()
    remote = selectors["security_config"]["remote_config"]
    fake_page = FakePage(
        [],
        [],
        {
            remote["https_port"]: FakeField("443"),
            remote["ssh_switch"]: FakeField(checked=True),
            remote["ssh_port"]: FakeField("22"),
        },
    )

    with pytest.raises(ElementNotFoundError, match="http_port"):
        await RemoteConfigPage(_session(fake_page), selectors).query()


async def test_remote_config_query_rejects_non_numeric_port():
    selectors = load_selectors()
    remote = selectors["security_config"]["remote_config"]
    fake_page = FakePage(
        [],
        [],
        {
            remote["http_port"]: FakeField("not-a-port"),
            remote["https_port"]: FakeField("443"),
            remote["ssh_switch"]: FakeField(checked=True),
            remote["ssh_port"]: FakeField("22"),
        },
    )

    with pytest.raises(ValueError, match="http_port"):
        await RemoteConfigPage(_session(fake_page), selectors).query()


async def test_white_list_readback_returns_saved_ip_and_switch_state():
    selectors = load_selectors()
    switch = selectors["security_config"]["access_white_list"]["enable_switch"]
    fake_page = FakePage(
        ["IP地址"], [["192.0.2.10"]], {switch: FakeField(checked=True)}
    )

    result = await AccessWhiteListPage(_session(fake_page), selectors).readback(
        "192.0.2.10"
    )

    assert result == {
        "ip": "192.0.2.10",
        "found": True,
        "row": {"IP地址": "192.0.2.10"},
        "enabled": True,
    }


async def test_white_list_add_fails_when_saved_ip_is_missing():
    selectors = load_selectors()
    switch = selectors["security_config"]["access_white_list"]["enable_switch"]
    fake_page = FakePage(["IP地址"], [], {switch: FakeField(checked=False)})

    result = await AccessWhiteListPage(_session(fake_page), selectors).add(
        "192.0.2.10"
    )

    assert result["added"] is False
    assert result["readback"]["found"] is False


@pytest.mark.parametrize("initially_enabled", [False, True])
async def test_white_list_switch_write_returns_actual_post_apply_state(
    initially_enabled,
):
    selectors = load_selectors()
    switch = selectors["security_config"]["access_white_list"]["enable_switch"]
    fake_page = FakePage(
        ["IP地址"], [["192.0.2.10"]], {switch: FakeField(checked=initially_enabled)}
    )
    page = AccessWhiteListPage(_session(fake_page), selectors)

    result = await (page.enable() if not initially_enabled else page.disable())

    assert result["readback"]["enabled"] is (not initially_enabled)
    assert result["enabled"] is (not initially_enabled)
    assert result["changed"] is True


async def test_white_list_readback_fails_without_switch_selector():
    selectors = deepcopy(load_selectors())
    del selectors["security_config"]["access_white_list"]["enable_switch"]
    fake_page = FakePage(["IP地址"], [["192.0.2.10"]])

    with pytest.raises(ElementNotFoundError, match="enable_switch"):
        await AccessWhiteListPage(_session(fake_page), selectors).readback(
            "192.0.2.10"
        )


@pytest.mark.parametrize(
    "page_cls,value,headers",
    [
        (AdminGroupPage, "ops", ["用户组"]),
        (AdminUserPage, "auditor", ["用户名"]),
        (AccessWhiteListPage, "192.0.2.10", ["IP地址"]),
    ],
)
async def test_security_delete_requires_post_submit_row_absence(
    page_cls, value, headers
):
    fake_page = FakePage(headers, [[value]], delete_on_confirm=True)
    page = page_cls(_session(fake_page), load_selectors())

    result = await page.delete(value)

    assert result["deleted"] is True
    assert result["readback"]["found"] is False
    assert result["readback"]["row"] is None


async def test_security_delete_fails_when_row_remains_after_confirm():
    fake_page = FakePage(["用户组"], [["ops"]])
    page = AdminGroupPage(_session(fake_page), load_selectors())

    result = await page.delete("ops")

    assert result["deleted"] is False
    assert result["readback"]["found"] is True


async def test_admin_user_password_reset_remains_explicitly_unsupported():
    page = AdminUserPage(_session(FakePage(["用户名"], [["auditor"]])), load_selectors())

    with pytest.raises(NotImplementedError, match="password reset"):
        await page.reset_password("auditor", "NewStrong@123")


async def test_remote_config_set_returns_post_apply_control_readback():
    selectors = load_selectors()
    remote = selectors["security_config"]["remote_config"]
    fake_page = FakePage(
        [],
        [],
        {
            remote["ssh_switch"]: FakeField(checked=False),
            remote["ssh_port"]: FakeField("22"),
        },
    )
    page = RemoteConfigPage(_session(fake_page), selectors)
    page.apply = AsyncMock(return_value={"applied": True})

    result = await page.set_access_config(8080, 8443, True, 2222)

    page.apply.assert_awaited_once_with(needs_reboot=True)
    assert result == {
        "http_port": 8080,
        "https_port": 8443,
        "ssh_enable": True,
        "ssh_port": 2222,
        "applied": True,
        "ssh_supported": True,
        "readback": {
            "http_port": 8080,
            "https_port": 8443,
            "ssh_enable": True,
            "ssh_port": 2222,
        },
    }


async def test_remote_login_timeout_remains_explicitly_unsupported():
    page = RemoteConfigPage(_session(FakePage([], [])), load_selectors())

    with pytest.raises(NotImplementedError, match="login timeout"):
        await page.set_login_timeout(300)


def _pbx_plugin_with_page(page):
    plugin = PBXWebPlugin()
    plugin._get_session = lambda device_id: SimpleNamespace()
    plugin._page = lambda session, page_name: page
    return plugin


async def test_pbx_admin_user_defaults_to_disabled():
    page = SimpleNamespace(add=AsyncMock(return_value={"added": True}))
    plugin = _pbx_plugin_with_page(page)

    await plugin.execute(
        "pbx_add_admin_user",
        device_id="dev1",
        username="auditor",
        password="Strong@123",
    )

    page.add.assert_awaited_once_with("auditor", "Strong@123", "default", False)


async def test_pbx_white_list_does_not_enable_when_add_readback_fails():
    page = SimpleNamespace(
        add=AsyncMock(
            return_value={
                "ip": "192.0.2.10",
                "added": False,
                "readback": {"ip": "192.0.2.10", "found": False},
            }
        ),
        enable=AsyncMock(),
    )
    plugin = _pbx_plugin_with_page(page)

    result = await plugin.execute(
        "pbx_add_white_list", device_id="dev1", ip="192.0.2.10", enable=True
    )

    page.enable.assert_not_awaited()
    assert result["added"] is False
    assert result["enabled"] is None
    assert result["state_readback"] is None


async def test_pbx_remote_config_sets_all_fields_once_and_returns_readback():
    page = SimpleNamespace(set_access_config=AsyncMock(return_value={"applied": True}))
    plugin = _pbx_plugin_with_page(page)

    result = await plugin.execute(
        "pbx_set_remote_config",
        device_id="dev1",
        http_port=8080,
        https_port=8443,
        ssh_enable=False,
        ssh_port=2222,
    )

    page.set_access_config.assert_awaited_once_with(8080, 8443, False, 2222)
    assert result == {"applied": True}


async def test_pbx_white_list_combines_row_and_switch_readback():
    page = SimpleNamespace(
        add=AsyncMock(
            return_value={
                "ip": "192.0.2.10",
                "added": True,
                "readback": {"ip": "192.0.2.10", "found": True},
            }
        ),
        enable=AsyncMock(
            return_value={"enabled": True, "readback": {"enabled": True}}
        ),
    )
    plugin = _pbx_plugin_with_page(page)

    result = await plugin.execute(
        "pbx_add_white_list", device_id="dev1", ip="192.0.2.10", enable=True
    )

    page.add.assert_awaited_once_with("192.0.2.10")
    page.enable.assert_awaited_once_with()
    assert result["added"] is True
    assert result["enabled"] is True
    assert result["readback"]["found"] is True
    assert result["state_readback"] == {"enabled": True}


async def test_pbx_white_list_without_enable_reads_actual_state():
    page = SimpleNamespace(
        add=AsyncMock(
            return_value={
                "ip": "192.0.2.10",
                "added": True,
                "readback": {"ip": "192.0.2.10", "found": True},
            }
        ),
        readback=AsyncMock(
            return_value={
                "ip": "192.0.2.10",
                "found": True,
                "enabled": True,
                "row": {"IP地址": "192.0.2.10"},
            }
        ),
        enable=AsyncMock(),
    )
    plugin = _pbx_plugin_with_page(page)

    result = await plugin.execute(
        "pbx_add_white_list", device_id="dev1", ip="192.0.2.10", enable=False
    )

    page.enable.assert_not_awaited()
    page.readback.assert_awaited_once_with("192.0.2.10")
    assert result["enabled"] is True


@pytest.mark.parametrize(
    "action,page_method,params,expected",
    [
        (
            "pbx_delete_admin_group",
            "delete",
            {"name": "ops"},
            ("ops",),
        ),
        (
            "pbx_delete_admin_user",
            "delete",
            {"username": "auditor"},
            ("auditor",),
        ),
        (
            "pbx_disable_white_list",
            "disable",
            {},
            (),
        ),
        (
            "pbx_delete_white_list",
            "delete",
            {"ip": "192.0.2.10"},
            ("192.0.2.10",),
        ),
    ],
)
async def test_pbx_security_delete_and_disable_actions_delegate(
    action, page_method, params, expected
):
    response = {"verified": True}
    page = SimpleNamespace(**{page_method: AsyncMock(return_value=response)})
    plugin = _pbx_plugin_with_page(page)

    result = await plugin.execute(action, device_id="dev1", **params)

    getattr(page, page_method).assert_awaited_once_with(*expected)
    assert result == response


@pytest.mark.parametrize(
    "action,page_method,result",
    [
        ("pbx_query_admin_group", "query", [{"用户组": "ops"}]),
        ("pbx_query_admin_user", "query", [{"用户名": "auditor"}]),
        ("pbx_query_white_list", "query", [{"IP地址": "192.0.2.10"}]),
        (
            "pbx_query_remote_config",
            "query",
            {"http_port": 80, "https_port": 443, "ssh_enable": True, "ssh_port": 22},
        ),
    ],
)
async def test_pbx_security_query_actions_return_page_evidence(
    action, page_method, result
):
    page = SimpleNamespace(**{page_method: AsyncMock(return_value=result)})
    plugin = _pbx_plugin_with_page(page)

    response = await plugin.execute(action, device_id="dev1")

    getattr(page, page_method).assert_awaited_once_with()
    if isinstance(result, list):
        assert response == {"rows": result, "count": len(result)}
    else:
        assert response == result
