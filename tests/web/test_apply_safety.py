"""0B.4 Web/SSH 应用安全回归：错误提示、超时、缺少 NOTIFY_API。"""

from datetime import datetime, timezone

import pytest

from app.web import apply_verifier
from app.web.apply_verifier import ConfigApplier
from app.web.exceptions import ApplyTimeoutError, ApplyVerificationError
from app.web.page_base import PBXPageBase
from app.web.session import PBXSession

pytestmark = pytest.mark.unit

SELECTORS = {
    "common": {
        "apply_btn": "#apply",
        "one_key_apply": "#one-key-apply",
        "one_key_reboot": "#one-key-reboot",
        "layer_msg_success": ".ok",
        "layer_msg_error": ".err",
    }
}
BASE = "http://198.51.100.45"


class FakeElement:
    def __init__(self, text=None):
        self._text = text

    async def text_content(self):
        return self._text


class FakePage:
    def __init__(self, *, error=False, success=False, wait_timeout=False):
        self.url = BASE + "/pbx/views/index"
        self._error = FakeElement("应用失败") if error else None
        self._success = FakeElement("应用成功") if success else None
        self._wait_timeout = wait_timeout
        self.clicks = []
        self.waited = []

    async def click(self, selector, timeout=None):
        self.clicks.append(selector)

    async def query_selector(self, selector):
        if selector == SELECTORS["common"]["layer_msg_error"]:
            return self._error
        if selector == SELECTORS["common"]["layer_msg_success"]:
            return self._success
        return None

    async def wait_for_selector(self, selector, timeout=None):
        self.waited.append(selector)
        if self._wait_timeout:
            raise TimeoutError(selector)
        if selector == SELECTORS["common"]["layer_msg_error"]:
            return self._error
        return self._success


def _session(page):
    return PBXSession(
        device_id="dev1",
        base_url=BASE,
        username="admin",
        password="pw",
        page=page,
        logged_in=True,
    )


class _ApplyPage(PBXPageBase):
    PAGE_NAME = "测试页"
    NOTIFY_API = "notifyUpdateRoute"

    def _load_page_selectors(self):
        return {}


class _NoNotifyPage(_ApplyPage):
    NOTIFY_API = None


async def test_error_toast_fails_apply():
    page = _ApplyPage(_session(FakePage(error=True)), SELECTORS)

    with pytest.raises(ApplyVerificationError) as exc_info:
        await page.apply()

    assert exc_info.value.reason == "error_toast"
    assert "应用失败" in str(exc_info.value)


async def test_timeout_is_not_verified():
    page = _ApplyPage(_session(FakePage(wait_timeout=True)), SELECTORS)

    with pytest.raises(ApplyTimeoutError) as exc_info:
        await page.apply()

    assert exc_info.value.reason == "ui_timeout"
    assert exc_info.value.verified is False
    assert exc_info.value.result_status == "timeout"


async def test_verification_timeout_fails_apply(monkeypatch):
    class FakeApplier:
        def __init__(self, **kwargs):
            pass

        async def verify_apply(self, **kwargs):
            return {
                "notify_api": "notifyUpdateRoute",
                "verified": False,
                "status": "timeout",
                "log_verified": True,
                "db_verified": None,
                "fs_verified": None,
            }

    monkeypatch.setattr(apply_verifier, "ConfigApplier", FakeApplier)
    page = _ApplyPage(_session(FakePage(success=True)), SELECTORS)

    with pytest.raises(ApplyVerificationError) as exc_info:
        await page.apply(verify=True)

    assert exc_info.value.reason == "timeout"
    assert exc_info.value.details["verified"] is False


async def test_missing_notify_api_rejects_apply():
    page = _NoNotifyPage(_session(FakePage(success=True)), SELECTORS)

    with pytest.raises(ApplyVerificationError) as exc_info:
        await page.apply()

    assert exc_info.value.reason == "no_notify_api"
    assert page.page.clicks == []


async def test_missing_notify_api_is_not_verified_in_verifier():
    result = await ConfigApplier(
        ssh_host=BASE, ssh_user="u", ssh_password="p"
    ).verify_apply(notify_api="")

    assert result["verified"] is False
    assert result["status"] == "skipped"
    assert result["log_verified"] is False
    assert result["error"]


async def test_missing_notify_api_page_verification_is_not_verified():
    page = _NoNotifyPage(_session(FakePage(success=True)), SELECTORS)

    result = await page._verify_apply_effect(
        None, None, datetime.now(timezone.utc), 1
    )

    assert result["verified"] is False
    assert result["status"] == "skipped"
    assert result["log_verified"] is False
