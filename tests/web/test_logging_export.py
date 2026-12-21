"""PBX .218 日志导出与 AA 脚本按钮回归（不访问真实设备）。"""

import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from app.web.exceptions import ElementNotFoundError
from app.web.pages.aa_config.script_config_page import ScriptConfigPage
from app.web.pages.logging.alarm_log_page import AlarmLogPage
from app.web.pages.logging.cdr_log_page import CdrLogPage
from app.web.pages.logging.log_export import LogExportError
from app.web.pages.logging.operation_log_page import OperationLogPage
from app.web.selectors import load_selectors
from app.web.session import PBXSession

pytestmark = pytest.mark.unit


class FakeDownload:
    def __init__(self, filename="export.xlsx", content=b"exported-data"):
        self.suggested_filename = filename
        self.content = content
        self.saved_to = None

    async def save_as(self, path):
        self.saved_to = path
        Path(path).write_bytes(self.content)


class FakeDownloadContext:
    def __init__(self, page):
        self.page = page
        self._download = None

    async def __aenter__(self):
        self.page.download_contexts += 1
        return self

    async def __aexit__(self, exc_type, exc, tb):
        if exc_type is not None:
            return False
        if self.page.pending_download is None:
            raise PlaywrightTimeoutError('waiting for event "download"')
        self._download = self.page.pending_download
        self.page.pending_download = None
        return False

    @property
    async def value(self):
        return self._download


class FakeLocator:
    def __init__(self, page, selector):
        self.page = page
        self.selector = selector

    @property
    def first(self):
        return self

    async def wait_for(self, state, timeout=None):
        self.page.waits.append((self.selector, state, timeout))
        if self.selector in self.page.hidden_selectors:
            raise PlaywrightTimeoutError("control not visible")
        if "layui-layer" in self.selector:
            if not self.page.confirm_visible:
                raise PlaywrightTimeoutError("confirm dialog not visible")
            return
        if not self.page.export_visible:
            raise PlaywrightTimeoutError("export control not visible")

    async def click(self, timeout=None):
        self.page.clicks.append((self.selector, timeout))
        if "layui-layer" in self.selector:
            if self.page.download_on_confirm is not None:
                self.page.pending_download = self.page.download_on_confirm
            return
        if self.page.download_on_click is not None:
            self.page.pending_download = self.page.download_on_click


class FakePage:
    def __init__(
        self,
        *,
        export_visible=True,
        confirm_visible=False,
        download_on_click=None,
        download_on_confirm=None,
        download_on_link=None,
        evidence=None,
        hidden_selectors=None,
    ):
        self.url = "http://192.0.2.1/pbx/views/logging/logAlarm"
        self.export_visible = export_visible
        self.confirm_visible = confirm_visible
        self.download_on_click = download_on_click
        self.download_on_confirm = download_on_confirm
        self.download_on_link = download_on_link
        self.evidence = evidence or {"messages": [], "links": [], "url": self.url}
        self.hidden_selectors = set(hidden_selectors or [])
        self.pending_download = None
        self.download_contexts = 0
        self.clicks = []
        self.waits = []
        self.evaluations = []

    def locator(self, selector):
        return FakeLocator(self, selector)

    def expect_download(self, timeout=None):
        return FakeDownloadContext(self)

    async def evaluate(self, script, arg=None):
        self.evaluations.append((script, arg))
        if "node.href === href" in script:
            if self.download_on_link is not None:
                self.pending_download = self.download_on_link
            return any(
                link.get("href") == arg for link in self.evidence.get("links", [])
            )
        return deepcopy(self.evidence)

    async def wait_for_load_state(self, state):
        return None

    async def click(self, selector, timeout=None):
        self.clicks.append((selector, timeout))


def _session(page):
    return PBXSession(
        device_id="dev1",
        base_url="http://192.0.2.1",
        username="u",
        password="p",
        page=page,
        logged_in=True,
    )


def _page(page_cls, fake_page):
    obj = page_cls(_session(fake_page), load_selectors())
    obj.goto = AsyncMock(return_value={"url": fake_page.url})
    return obj


@pytest.fixture
def artifact_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: SimpleNamespace(screenshot_dir=str(tmp_path)),
    )
    return tmp_path


def test_logging_and_script_selectors_cover_button_and_anchor():
    selectors = load_selectors()

    for key in ("alarm_log", "operation_log", "cdr_log"):
        selector = selectors["logging"][key]["export_btn"]
        assert "button:has-text('导出')" in selector
        assert "a:has-text('导出')" in selector

    add_selector = selectors["aa_config"]["script_config"]["add_btn"]
    fallback_selector = selectors["aa_config"]["script_config"]["add_btn_fallback"]
    assert "button:has-text('添加脚本')" in add_selector
    assert "a:has-text('添加脚本')" in add_selector
    assert "button:has-text('添加')" in fallback_selector
    assert "a:has-text('添加')" in fallback_selector


@pytest.mark.parametrize(
    ("page_cls", "selector_key", "filename"),
    [
        (AlarmLogPage, "alarm_log", "alarm.xlsx"),
        (OperationLogPage, "operation_log", "operation.xlsx"),
        (CdrLogPage, "cdr_log", "cdr.csv"),
    ],
)
async def test_export_saves_real_browser_download(
    page_cls, selector_key, filename, artifact_dir
):
    download = FakeDownload(filename)
    fake_page = FakePage(download_on_click=download)
    page = _page(page_cls, fake_page)

    path = await page.export()

    assert Path(path).read_bytes() == download.content
    assert download.saved_to == path
    assert fake_page.download_contexts == 1
    assert fake_page.clicks[0][0] == load_selectors()["logging"][selector_key]["export_btn"]


async def test_export_confirms_dialog_inside_download_listener(artifact_dir):
    download = FakeDownload("alarm.xlsx")
    fake_page = FakePage(confirm_visible=True, download_on_confirm=download)
    page = _page(AlarmLogPage, fake_page)

    path = await page.export()

    assert Path(path).read_bytes() == b"exported-data"
    assert fake_page.download_contexts == 1
    assert any("layui-layer" in selector for selector, _ in fake_page.clicks)


async def test_export_without_download_saves_explicit_success_message(artifact_dir):
    message = "导出成功，文件路径：/data/log/alarm.xlsx"
    fake_page = FakePage(
        evidence={
            "messages": [message],
            "links": [],
            "url": "http://192.0.2.1/pbx/views/logging/logAlarm",
        }
    )
    page = _page(AlarmLogPage, fake_page)

    path = await page.export()
    payload = json.loads(Path(path).read_text(encoding="utf-8"))

    assert payload["download_observed"] is False
    assert payload["evidence_kind"] == "ui_message"
    assert payload["success_messages"] == [message]


async def test_export_follows_generated_download_link(artifact_dir):
    href = "http://192.0.2.1/files/operation.xlsx"
    fake_page = FakePage(
        download_on_link=FakeDownload("operation.xlsx", b"link-download"),
        evidence={
            "messages": ["导出文件已生成"],
            "links": [{"text": "下载", "href": href, "download": True}],
            "url": "http://192.0.2.1/pbx/views/logging/operationLog",
        },
    )
    page = _page(OperationLogPage, fake_page)

    path = await page.export()

    assert Path(path).read_bytes() == b"link-download"
    assert fake_page.download_contexts == 2
    assert any(arg == href for _, arg in fake_page.evaluations)


async def test_export_saves_download_link_when_link_does_not_emit_download(artifact_dir):
    href = "http://192.0.2.1/files/alarm.xlsx"
    fake_page = FakePage(
        evidence={
            "messages": [],
            "links": [{"text": "下载", "href": href, "download": True}],
            "url": "http://192.0.2.1/pbx/views/logging/logAlarm",
        }
    )
    page = _page(AlarmLogPage, fake_page)

    path = await page.export()
    payload = json.loads(Path(path).read_text(encoding="utf-8"))

    assert payload["download_observed"] is False
    assert payload["evidence_kind"] == "download_link"
    assert payload["links"][0]["href"] == href


@pytest.mark.parametrize("message", ["查询完成", "确定要导出文件吗？"])
async def test_export_without_download_or_success_evidence_fails(artifact_dir, message):
    fake_page = FakePage(
        evidence={
            "messages": [message],
            "links": [],
            "url": "http://192.0.2.1/pbx/views/logging/logAlarm",
        }
    )
    page = _page(AlarmLogPage, fake_page)

    with pytest.raises(LogExportError, match="no download or explicit success evidence"):
        await page.export()


async def test_cdr_without_export_control_saves_marked_table_snapshot(artifact_dir):
    fake_page = FakePage(export_visible=False)
    page = _page(CdrLogPage, fake_page)
    rows = [{"主叫号码": "486119", "被叫号码": "486120"}]
    page.get_table_data = AsyncMock(return_value=rows)

    path = await page.export()
    payload = json.loads(Path(path).read_text(encoding="utf-8"))

    assert payload["export_available"] is False
    assert payload["download_observed"] is False
    assert payload["evidence_kind"] == "table_snapshot"
    assert payload["reason"] == "export_control_not_present"
    assert payload["row_count"] == 1
    assert payload["rows"] == rows
    page.get_table_data.assert_awaited_once_with()


async def test_alarm_without_export_control_does_not_fake_success(artifact_dir):
    page = _page(AlarmLogPage, FakePage(export_visible=False))

    with pytest.raises(ElementNotFoundError, match="export button"):
        await page.export()


@pytest.mark.parametrize("use_fallback", [False, True])
async def test_script_add_uses_218_compatible_button_selector(use_fallback):
    selectors = load_selectors()
    add_selector = selectors["aa_config"]["script_config"]["add_btn"]
    fallback_selector = selectors["aa_config"]["script_config"]["add_btn_fallback"]
    fake_page = FakePage(
        hidden_selectors={add_selector} if use_fallback else set(),
    )
    page = _page(ScriptConfigPage, fake_page)
    page.fill_form = AsyncMock()
    page._lookup_script_id = AsyncMock(return_value="17")

    result = await page.add("ATIP_PBX_SCRIPT_003")
    script_id = result.get("script_id") if isinstance(result, dict) else result

    expected_selector = fallback_selector if use_fallback else add_selector
    assert script_id == "17"
    assert fake_page.clicks[0] == (expected_selector, 5000)
    page.fill_form.assert_awaited_once_with({"scriptName": "ATIP_PBX_SCRIPT_003"})
    page._lookup_script_id.assert_awaited_once_with("ATIP_PBX_SCRIPT_003")
