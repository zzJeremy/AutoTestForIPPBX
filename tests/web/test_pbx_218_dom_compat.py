"""R4/.218 Web DOM 兼容与写后回读回归（无设备访问）。"""

import pytest

from app.web.exceptions import ApplyVerificationError
from app.web.pages.call_trace.signal_trace_page import SignalTracePage
from app.web.pages.call_trace.sip_trace_page import SipTracePage
from app.web.pages.route_config.black_white_list_page import BlackWhiteListPage
from app.web.pages.route_config.route_config_page import RouteConfigPage
from app.web.pages.route_config.route_group_page import RouteGroupPage
from app.web.pages.security_config.firewall_config_page import FirewallConfigPage
from app.web.pages.sys_tools.network_diagnose_page import NetworkDiagnosePage
from app.web.pages.sys_tools.system_timing_page import SystemTimingPage
from app.web.pages.user_config.service_manage_page import ServiceManagePage
from app.web.selectors import load_selectors
from app.web.session import PBXSession

pytestmark = pytest.mark.unit


class FakeField:
    def __init__(
        self,
        value="",
        *,
        checked=False,
        visible=True,
        enabled=True,
        text="",
    ):
        self.value = value
        self.checked = checked
        self.visible = visible
        self.enabled = enabled
        self.text = text

    async def input_value(self):
        return self.value

    async def is_checked(self):
        return self.checked

    async def is_visible(self):
        return self.visible

    async def is_enabled(self):
        return self.enabled

    async def text_content(self):
        return self.text or self.value

    async def get_attribute(self, name):
        if name == "class":
            return "layui-disabled" if not self.enabled else ""
        return None

    async def click(self, **kwargs):
        return None

    async def evaluate(self, script, *args):
        if "closest('.layui-form-switch')" in script:
            self.checked = not self.checked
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


class Fake218Page:
    """最小 .218 DOM：旧选择器不存在，新选择器可用。"""

    def __init__(self, *, headers=None, rows=None):
        self.url = "http://198.51.100.38/pbx/views/index"
        self.headers = headers or []
        self.rows = [list(row) for row in (rows or [])]
        self.fields = {}
        self.buttons = {}
        self.clicks = []
        self.fills = []
        self.hovers = []
        self.evaluations = []
        self.gotos = []
        self.dialog = None
        self.success = None
        self.error = None
        self.pending_delete = None
        self.row_lookups = 0
        self.row_misses = 0
        self.service_mode = False
        self.persisted_switches = {}
        self.persist_on_save = True
        self.firewall_mode = False
        self.trace_state_changes = True

    def add_field(self, selector, value="", *, checked=False, visible=True):
        field = FakeField(value, checked=checked, visible=visible)
        for candidate in selector.split(","):
            self.fields[candidate.strip()] = field
        return field

    def add_button(self, selector, *, visible=True):
        button = FakeField(visible=visible)
        for candidate in selector.split(","):
            self.buttons[candidate.strip()] = button
        return button

    async def goto(self, url, **kwargs):
        self.gotos.append(url)
        self.url = url
        if self.service_mode:
            for selector, field in self.fields.items():
                if "input[name='on'][id='" in selector:
                    business_id = selector.split("id='", 1)[1].split("'", 1)[0]
                    field.checked = self.persisted_switches.get(business_id, False)
        return None

    async def title(self):
        return "PBX"

    async def wait_for_selector(self, selector, **kwargs):
        if selector == "iframe#mainIframe":
            return None
        if selector == ".layui-layer-dialog":
            if self.dialog is None:
                raise TimeoutError(selector)
            return self.dialog
        if selector == ".layui-layer":
            if self.pending_delete is None and self.dialog is None:
                raise TimeoutError(selector)
            return FakeField()
        if selector == self.fields.get(selector) and selector in self.fields:
            return self.fields[selector]
        if selector in self.fields:
            return self.fields[selector]
        if selector in self.buttons:
            return self.buttons[selector]
        if selector == ".layui-layer-msg .layui-layer-ico1, .layui-layer-msg .layui-layer-success, .layui-layer-msg:has-text('成功')":
            if self.success is None:
                raise TimeoutError(selector)
            return self.success
        if selector == ".layui-layer-msg .layui-layer-ico2, .layui-layer-msg .layui-layer-error, .layui-layer-msg:has-text('失败'), .layui-layer-msg:has-text('错误')":
            return self.error
        if selector == ".layui-card.inside-card":
            return FakeField()
        raise TimeoutError(selector)

    async def query_selector(self, selector):
        if selector in {
            ".standby-warning, .layui-header .warning-tip",
            "a.layui-laypage-next",
        }:
            return None
        if selector == ".layui-layer-dialog":
            return self.dialog
        if selector == ".layui-layer .layui-layer-content":
            return FakeField(text="确定 取消") if self.pending_delete is not None else None
        if selector == ".layui-layer-msg .layui-layer-ico1, .layui-layer-msg .layui-layer-success, .layui-layer-msg:has-text('成功')":
            return self.success
        if selector == ".layui-layer-msg .layui-layer-ico2, .layui-layer-msg .layui-layer-error, .layui-layer-msg:has-text('失败'), .layui-layer-msg:has-text('错误')":
            return self.error
        return self.fields.get(selector) or self.buttons.get(selector)

    async def query_selector_all(self, selector):
        if selector == ".layui-table-header th:not(.layui-table-patch)":
            return [FakeCell(header) for header in self.headers]
        if selector == ".layui-table-body tr":
            return [FakeRow(row) for row in self.rows]
        if selector == "input[name='on']":
            return [
                field
                for selector, field in self.fields.items()
                if selector.startswith("input[name='on']")
            ]
        if selector == "input[name='on']:checked":
            return [
                field
                for selector, field in self.fields.items()
                if selector.startswith("input[name='on']") and field.checked
            ]
        return []

    async def click(self, selector, **kwargs):
        self.clicks.append(selector)
        element = self.fields.get(selector) or self.buttons.get(selector)
        if element is None or not element.visible:
            raise TimeoutError(selector)
        if "启动抓包" in selector and self.trace_state_changes:
            element.visible = False
            element.enabled = False
            self.buttons["button:has-text('停止抓包')"].visible = True
            self.buttons["button:has-text('停止抓包')"].enabled = True
        elif "停止抓包" in selector and self.trace_state_changes:
            element.visible = False
            element.enabled = False
            self.buttons["button:has-text('启动抓包')"].visible = True
            self.buttons["button:has-text('启动抓包')"].enabled = True
        elif "同步PC时间" in selector:
            self.fields["input[name='currentTime']"].value = "2026-11-27 10:00:01"
            self.success = FakeField(text="同步成功")
        elif selector == "#li_notifyAll":
            self.dialog = FakeField(text="确定 取消")
        elif selector == ".layui-layer-btn .layui-layer-btn0":
            if self.pending_delete is not None:
                self.rows = [
                    row for row in self.rows if self.pending_delete not in row
                ]
                self.pending_delete = None
            self.dialog = None
            self.success = FakeField(text="一键应用成功")
        elif "保存" in selector and self.service_mode:
            if self.persist_on_save:
                for field_selector, field in self.fields.items():
                    if "input[name='on'][id='" in field_selector:
                        business_id = field_selector.split("id='", 1)[1].split("'", 1)[0]
                        self.persisted_switches[business_id] = field.checked
        elif "保存" in selector and self.firewall_mode:
            self.rows = [["block-rule"]]
        return None

    async def hover(self, selector, **kwargs):
        self.hovers.append(selector)
        if selector in self.fields or selector in self.buttons:
            self.buttons["#li_notifyAll"].visible = True

    async def fill(self, selector, value, **kwargs):
        self.fills.append((selector, value))
        if selector not in self.fields:
            raise TimeoutError(selector)
        self.fields[selector].value = str(value)

    async def input_value(self, selector):
        if selector not in self.fields:
            raise TimeoutError(selector)
        return self.fields[selector].value

    async def dispatch_event(self, selector, event):
        return None

    async def wait_for_load_state(self, state):
        return None

    async def wait_for_timeout(self, timeout):
        return None

    async def evaluate(self, script, *args):
        self.evaluations.append((script, args))
        if "number search result" in script or "document.body.innerText" in script:
            return args[0] in self.rows[0] if self.rows else False
        if "const [expected, actionText, aliases]" in script:
            expected, action_text, aliases = args[0]
            self.row_lookups += 1
            if self.row_lookups <= self.row_misses:
                return "notfound"
            for index, row in enumerate(self.rows):
                if expected not in row:
                    continue
                if action_text in {"删除", "编辑"}:
                    self.pending_delete = expected
                    return "clicked"
                if aliases:
                    return "clicked"
            return "notfound"
        if "tbody tr" in script and ".some((td)" in script:
            expected = args[0]
            return any(expected in row for row in self.rows)
        if "document.querySelector(selector)" in script and "closest('.layui-form-switch')" in script:
            selector = args[0]
            if selector in self.fields:
                self.fields[selector].checked = not self.fields[selector].checked
            return None
        if "input[name='on']" in script and "forEach" in script:
            for selector, field in self.fields.items():
                if selector.startswith("input[name='on']"):
                    field.checked = False
            return None
        if ".layui-layer-msg" in script:
            return self.success.text if self.success else ""
        if ".layui-layer-close" in script:
            return None
        if "map((td)" in script:
            return next((row[0] for row in self.rows if row), "")
        return None


def _session(page):
    return PBXSession(
        device_id="218",
        base_url="http://198.51.100.38",
        username="admin",
        password="secret",
        page=page,
        logged_in=True,
    )


def _page(page_cls, fake):
    return page_cls(_session(fake), load_selectors())


def test_shipped_selectors_include_218_dom_entrypoints():
    selectors = load_selectors()
    assert "#li_notifyAll" in selectors["common"]["one_key_apply"]
    assert "启动抓包" in selectors["call_trace"]["sip_trace"]["start_btn"]
    assert "同步PC时间" in selectors["sys_tools"]["system_timing"]["sync_btn"]
    assert "#selectNumber" in selectors["user_config"]["service_manage"]["query_input"]


async def test_sip_trace_starts_unfiltered_when_218_filter_control_is_absent():
    fake = Fake218Page()
    fake.add_button("button:has-text('启动抓包')")
    fake.add_button("button:has-text('停止抓包')", visible=False)
    fake.buttons["button:has-text('停止抓包')"].enabled = False

    result = await _page(SipTracePage, fake).start("480001")

    assert result["started"] is True
    assert result["filter_applied"] is False
    assert result["filter"] is None
    assert "button:has-text('启动抓包')" in fake.clicks


async def test_signal_trace_uses_218_start_button_and_confirms_running_state():
    fake = Fake218Page()
    fake.add_button("button:has-text('启动抓包')")
    fake.add_button("button:has-text('停止抓包')", visible=False)
    fake.buttons["button:has-text('停止抓包')"].enabled = False

    result = await _page(SignalTracePage, fake).start()

    assert result["started"] is True
    assert result["link_applied"] is False


async def test_sip_trace_start_fails_without_observed_state_transition():
    fake = Fake218Page()
    fake.trace_state_changes = False
    fake.add_button("button:has-text('启动抓包')")
    fake.add_button("button:has-text('停止抓包')", visible=False)
    fake.buttons["button:has-text('停止抓包')"].enabled = False

    with pytest.raises(ApplyVerificationError, match="not confirmed"):
        await _page(SipTracePage, fake).start()


async def test_sip_trace_stop_confirms_start_button_becomes_enabled():
    fake = Fake218Page()
    fake.add_button("button:has-text('启动抓包')", visible=False)
    fake.buttons["button:has-text('启动抓包')"].enabled = False
    fake.add_button("button:has-text('停止抓包')")

    result = await _page(SipTracePage, fake).stop()

    assert result["stopped"] is True
    assert fake.buttons["button:has-text('启动抓包')"].enabled is True


async def test_network_diagnose_falls_back_to_218_ip_field_and_reads_it_back():
    fake = Fake218Page()
    fake.add_field("input[name='ipAddress']")
    fake.add_button("button:has-text('PING')")
    fake.add_field("#pingResult", "64 bytes from 192.0.2.1")

    page = _page(NetworkDiagnosePage, fake)
    result = await page.ping("192.0.2.1")

    assert result["started"] is True
    assert result["target_readback"] == "192.0.2.1"
    assert result["target_selector"] == "input[name='ipAddress']"
    assert await page.get_result() == "64 bytes from 192.0.2.1"


async def test_time_sync_uses_218_button_and_confirms_time_readback():
    fake = Fake218Page()
    fake.add_field("input[name='currentTime']", "2026-11-27 10:00:00")
    fake.add_button("button:has-text('同步PC时间')")

    result = await _page(SystemTimingPage, fake).sync_from_pc()

    assert result["synced"] is True
    assert result["time_after"] == "2026-11-27 10:00:01"


async def test_ntp_write_returns_actual_control_readback():
    fake = Fake218Page()
    fake.add_field("input[name='ntpServer']", "old.example")
    fake.add_field("input[name='ntpEnable'][type='checkbox']", checked=False)
    fake.add_button("button:has-text('应用'), a.layui-btn:has-text('应用')")

    result = await _page(SystemTimingPage, fake).set_ntp("ntp.example", True)

    assert result["applied"] is True
    assert result["readback"]["ntp_server"] == "ntp.example"
    assert result["readback"]["enable"] is True


@pytest.mark.parametrize("page_cls", [RouteConfigPage, RouteGroupPage])
async def test_route_delete_retries_row_render_and_confirms_absence(page_cls):
    fake = Fake218Page(headers=["名称"], rows=[["ATIP-ROUTE"]])
    fake.add_field("input[name='routeName']" if page_cls is RouteConfigPage else "input[name='searchName']")
    fake.add_button("#selectBtn, button:has-text('筛选')")
    fake.add_button(".layui-layer-btn .layui-layer-btn0")
    fake.row_misses = 1

    result = await _page(page_cls, fake).delete("ATIP-ROUTE")

    assert result["deleted"] is True
    assert result["readback"]["found"] is False
    assert fake.row_lookups >= 2
    assert fake.rows == []


async def test_service_set_searches_number_and_returns_persisted_switch_state():
    fake = Fake218Page(headers=["号码"], rows=[["486037"]])
    fake.service_mode = True
    fake.add_field("#selectNumber")
    fake.add_button("#selectBtn, button:has-text('搜索'), button:has-text('查询'), button:has-text('筛选')")
    fake.add_field("input[name='on'][id='10']", checked=False)
    fake.add_button("button:has-text('保存'), .layui-btn:has-text('保存'), button:has-text('确定'), .layui-layer-btn0")

    result = await _page(ServiceManagePage, fake).set_service("486037", "dnd", True)

    assert result["set"] is True
    assert result["business_id"] == 10
    assert result["readback"]["enable"] is True
    assert ("#selectNumber", "486037") in fake.fills
    assert not any("编辑" in selector for selector in fake.clicks)


async def test_service_set_fails_when_saved_switch_readback_disagrees():
    fake = Fake218Page(headers=["号码"], rows=[["486037"]])
    fake.service_mode = True
    fake.persist_on_save = False
    fake.add_field("#selectNumber")
    fake.add_button("#selectBtn, button:has-text('搜索'), button:has-text('查询'), button:has-text('筛选')")
    fake.add_field("input[name='on'][id='10']", checked=False)
    fake.add_button("button:has-text('保存'), .layui-btn:has-text('保存'), button:has-text('确定'), .layui-layer-btn0")

    with pytest.raises(ApplyVerificationError, match="readback mismatch"):
        await _page(ServiceManagePage, fake).set_service("486037", "dnd", True)


async def test_one_key_apply_enters_shell_opens_user_menu_and_confirms():
    fake = Fake218Page()
    fake.url = "http://198.51.100.38/pbx/views/routeConfig/BlackAndWhiteList"
    fake.add_field("#Hui-userbar .dropDown_hover > a.dropDown_A")
    fake.add_button("#li_notifyAll", visible=False)
    fake.add_button(".layui-layer-btn .layui-layer-btn0")
    fake.dialog = None

    result = await _page(BlackWhiteListPage, fake).click_one_key_apply()

    assert result["one_key_applied"] is True
    assert fake.gotos[-1].endswith("/pbx/views/index")
    assert fake.hovers == ["#Hui-userbar .dropDown_hover > a.dropDown_A"]
    assert "#li_notifyAll" in fake.clicks
    assert ".layui-layer-btn .layui-layer-btn0" in fake.clicks


async def test_blacklist_delete_returns_post_confirm_row_absence():
    fake = Fake218Page()
    fake.rows = [["480001", "左匹配"]]
    fake.add_button("#selectBlackNumber")
    fake.add_button(".layui-layer-btn .layui-layer-btn0")

    result = await _page(BlackWhiteListPage, fake).delete("480001")

    assert result["deleted"] is True
    assert result["readback"]["found"] is False


async def test_firewall_rule_add_requires_table_readback():
    fake = Fake218Page(headers=["规则名称"], rows=[])
    fake.firewall_mode = True
    fake.add_button("button:has-text('添加'), button:has-text('添加规则'), .layui-btn:has-text('添加')")
    fake.add_field("input[name='name']")
    fake.add_button("button:has-text('保存'), .layui-btn:has-text('保存'), button:has-text('确定'), .layui-layer-btn0")

    result = await _page(FirewallConfigPage, fake).add_rule({"name": "block-rule"})

    assert result["added"] is True
    assert result["readback"] == {
        "found": True,
        "row": {"规则名称": "block-rule"},
        "confirmed": True,
    }


async def test_firewall_enable_returns_actual_switch_state():
    fake = Fake218Page()
    fake.add_field(
        "input[name='firewallEnable'][type='checkbox'], input[name='enable'][type='checkbox']",
        checked=False,
    )
    fake.add_button("button:has-text('应用'), a.layui-btn:has-text('应用')")

    result = await _page(FirewallConfigPage, fake).enable()

    assert result["enabled"] is True
    assert result["readback"]["enabled"] is True
