"""PBXWeb 通用页面方法调用契约回归。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.capabilities.pbx_web_plugin import PBXWebPlugin


class _EvidencePage:
    def __init__(self, snapshot=None):
        self.evaluate = AsyncMock(return_value=snapshot or {
            "page_title": "告警日志",
            "url": "http://192.0.2.10/pbx/views/alarm",
            "page_text": "当前无告警",
            "dom_elements": [{
                "selector": "button#query", "found": True, "tag": "button", "text": "查询",
            }],
            "dom_summary": {"element_count": 1, "truncated": False, "text_length": 6},
        })
        self.screenshot = AsyncMock()


def _plugin_with_page(page, tmp_path):
    plugin = PBXWebPlugin()
    plugin._screenshot_dir = str(tmp_path)
    plugin._get_session = MagicMock(return_value=SimpleNamespace(page=page))
    return plugin


@pytest.mark.asyncio
async def test_generic_page_method_missing_params_has_actionable_error():
    plugin = PBXWebPlugin()

    with pytest.raises(ValueError, match="device_id, page_name, method") as exc_info:
        await plugin.execute("pbx_call_page_method")

    message = str(exc_info.value)
    assert "web:调用" in message
    assert "TypeError" not in message


@pytest.mark.asyncio
async def test_generic_page_method_defaults_params_to_empty_dict():
    class Page:
        def query(self):
            return {"rows": []}

    plugin = PBXWebPlugin()
    plugin._get_session = MagicMock(return_value=object())
    plugin._page = MagicMock(return_value=Page())

    result = await plugin.execute(
        "pbx_call_page_method",
        device_id="device-1",
        page_name="AlarmLogPage",
        method="query",
    )

    assert result == {"rows": []}


@pytest.mark.asyncio
async def test_generic_page_method_rejects_non_dict_params():
    plugin = PBXWebPlugin()

    with pytest.raises(ValueError, match="params must be a dict"):
        await plugin.execute(
            "pbx_call_page_method",
            device_id="device-1",
            page_name="AlarmLogPage",
            method="query",
            params=[],
        )


@pytest.mark.asyncio
async def test_capture_context_writes_complete_page_evidence(tmp_path):
    page = _EvidencePage()
    plugin = _plugin_with_page(page, tmp_path)

    context = await plugin.capture_context(
        "device-1", action="pbx_query_alarm", name="../TC-ALM_case_end",
    )

    assert context["page_title"] == "告警日志"
    assert context["url"] == "http://192.0.2.10/pbx/views/alarm"
    assert context["page_text"] == "当前无告警"
    assert context["dom_summary"]["element_count"] == 1
    assert context["dom_elements"][0]["selector"] == "button#query"
    assert context["session_id"] == "pbx-session:device-1"
    assert context["page_id"].startswith("pbx-page:")
    assert context["screenshot_path"].startswith(str(tmp_path))
    assert ".." not in context["screenshot_path"]
    page.evaluate.assert_awaited_once()
    page.screenshot.assert_awaited_once()


@pytest.mark.asyncio
async def test_context_collection_failure_is_returned_as_evidence_error(tmp_path):
    page = _EvidencePage()
    page.evaluate.side_effect = RuntimeError("navigation context destroyed")
    page.screenshot.side_effect = RuntimeError("page closed")
    plugin = _plugin_with_page(page, tmp_path)

    context = await plugin.capture_context("device-1", action="pbx_query_number")

    assert "navigation context destroyed" in context["collection_error"]
    assert "page closed" in context["screenshot_error"]
    assert context["session_id"] == "pbx-session:device-1"


@pytest.mark.asyncio
async def test_capture_context_supports_inherited_webpage_target(tmp_path):
    page = _EvidencePage()
    plugin = PBXWebPlugin()
    plugin._screenshot_dir = str(tmp_path)
    plugin._pages["page-1"] = page

    context = await plugin.capture_context(page_id="page-1", action="click")

    assert context["page_id"] == "page-1"
    assert context["session_id"] == "webpage-session"
    assert context["page_text"] == "当前无告警"


@pytest.mark.asyncio
async def test_capture_context_reuses_explicit_screenshot(tmp_path):
    page = _EvidencePage()
    plugin = _plugin_with_page(page, tmp_path)

    context = await plugin.capture_context(
        "device-1", action="pbx_screenshot", screenshot_path="/tmp/explicit.png",
    )

    assert context["screenshot_path"] == "/tmp/explicit.png"
    page.screenshot.assert_not_awaited()
