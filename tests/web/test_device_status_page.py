"""设备状态页路由测试（真实固件 frame 路由 + 旧固件回退）。"""

import pytest

from app.web import page_base
from app.web.exceptions import LayUIRenderError
from app.web.pages.system_status.device_status_page import DeviceStatusPage
from app.web.selectors import load_selectors
from app.web.session import PBXSession

pytestmark = pytest.mark.unit

FRAME_URL = "/pbx/views/systemStatus/frame"
LEGACY_URL = "/pbx/views/systemStatus/deviceStatus"


def _session():
    return PBXSession(
        device_id="dev1", base_url="http://198.51.100.45", username="u", password="p"
    )


def test_device_status_page_uses_real_frame_route():
    assert DeviceStatusPage.PAGE_URL == FRAME_URL
    assert DeviceStatusPage.LEGACY_PAGE_URL == LEGACY_URL


def test_selectors_device_status_url_matches_page():
    selectors = load_selectors()

    assert selectors["system_status"]["device_status"]["url"] == DeviceStatusPage.PAGE_URL


async def test_goto_falls_back_to_legacy_route(monkeypatch):
    calls = []

    async def fake_goto(self, via_menu=True):
        calls.append((self.PAGE_URL, via_menu))
        if self.PAGE_URL == FRAME_URL:
            raise LayUIRenderError("frame route not found")
        return {"url": self.PAGE_URL}

    monkeypatch.setattr(page_base.PBXPageBase, "goto", fake_goto)
    page = DeviceStatusPage(_session(), load_selectors())

    result = await page.goto(via_menu=False)

    assert result == {"url": LEGACY_URL}
    assert calls == [(FRAME_URL, False), (LEGACY_URL, False)]
    assert page.PAGE_URL == FRAME_URL


async def test_goto_restores_route_when_legacy_also_fails(monkeypatch):
    async def fake_goto(self, via_menu=True):
        raise LayUIRenderError(f"route failed: {self.PAGE_URL}")

    monkeypatch.setattr(page_base.PBXPageBase, "goto", fake_goto)
    page = DeviceStatusPage(_session(), load_selectors())

    with pytest.raises(LayUIRenderError, match="route failed"):
        await page.goto(via_menu=False)

    assert page.PAGE_URL == FRAME_URL
