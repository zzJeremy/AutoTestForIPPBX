"""PBX 网管登录凭据解析与插件接入测试。

覆盖 device_config → 显式参数 → settings.device_web_* → settings.ippbx_web_*
的优先级，以及 PBXWebPlugin 不会把密码写入日志。
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import app.config as config_module
from app.capabilities.pbx_web_plugin import PBXWebPlugin
from app.web.login_flow import resolve_pbx_credentials
from app.web.session import PBXSession

pytestmark = pytest.mark.unit


def _settings(**overrides):
    values = {
        "device_web_user": "admin",
        "device_web_password": "ExampleAdminPass01",
        "ippbx_web_user": "root",
        "ippbx_web_password": "rootpw",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.fixture
def settings(monkeypatch):
    s = _settings()
    monkeypatch.setattr(config_module, "get_settings", lambda: s)
    return s


def test_device_config_credentials_win_over_explicit_and_settings(settings):
    user, password = resolve_pbx_credentials(
        {"web_user": "dev-admin", "web_password": "dev-secret"},
        username="explicit",
        password="explicit-secret",
    )

    assert (user, password) == ("dev-admin", "dev-secret")


def test_device_config_web_username_alias_is_supported(settings):
    user, password = resolve_pbx_credentials(
        {"web_username": "alias-admin", "web_password": "alias-secret"}
    )

    assert (user, password) == ("alias-admin", "alias-secret")


def test_explicit_credentials_win_when_device_config_has_none(settings):
    user, password = resolve_pbx_credentials(None, username="step-user", password="step-secret")

    assert (user, password) == ("step-user", "step-secret")


def test_device_web_settings_win_over_ippbx_settings(settings):
    user, password = resolve_pbx_credentials({})

    assert (user, password) == ("admin", "ExampleAdminPass01")


def test_ippbx_settings_are_legacy_fallback(settings):
    settings.device_web_user = ""
    settings.device_web_password = ""

    user, password = resolve_pbx_credentials({})

    assert (user, password) == ("root", "rootpw")


def test_blank_values_are_ignored(settings):
    settings.device_web_user = "  "
    settings.device_web_password = ""

    user, password = resolve_pbx_credentials(
        {"web_user": "", "web_username": "   ", "web_password": None},
        username="",
        password=None,
    )

    assert (user, password) == ("root", "rootpw")


async def test_plugin_login_uses_device_config_credentials_without_logging_password(monkeypatch, caplog):
    plugin = PBXWebPlugin()
    captured = {}

    def fake_get_or_create(device_id, base_url, username, password):
        captured.update(
            device_id=device_id, url=base_url, username=username, password=password
        )
        return PBXSession(
            device_id=device_id, base_url=base_url, username=username, password=password
        )

    plugin._get_or_create_session = fake_get_or_create
    plugin._ensure_session_page = AsyncMock()
    login = AsyncMock(return_value={"status": "logged_in", "url": "http://dev/pbx/views/index"})
    monkeypatch.setattr(
        "app.web.pages.login_page.LoginPage.login",
        login,
    )

    result = await plugin._pbx_login(
        device_id="dev-1",
        url="http://dev",
        username="root",
        password="rootpw",
        device_config={"web_user": "dev-admin", "web_password": "dev-secret"},
    )

    assert result["status"] == "logged_in"
    assert captured == {
        "device_id": "dev-1",
        "url": "http://dev",
        "username": "dev-admin",
        "password": "dev-secret",
    }
    login.assert_awaited_once_with("dev-admin", "dev-secret")
    assert "dev-secret" not in caplog.text
    assert "rootpw" not in caplog.text


async def test_plugin_login_falls_back_to_settings_device_web(monkeypatch, settings):
    plugin = PBXWebPlugin()
    captured = {}

    def fake_get_or_create(device_id, base_url, username, password):
        captured.update(username=username, password=password)
        return PBXSession(
            device_id=device_id, base_url=base_url, username=username, password=password
        )

    plugin._get_or_create_session = fake_get_or_create
    plugin._ensure_session_page = AsyncMock()
    monkeypatch.setattr(
        "app.web.pages.login_page.LoginPage.login",
        AsyncMock(return_value={"status": "logged_in"}),
    )

    await plugin._pbx_login(device_id="dev-1", url="http://dev")

    assert captured == {"username": "admin", "password": "ExampleAdminPass01"}


async def test_plugin_login_rejects_missing_credentials(monkeypatch):
    settings_obj = _settings(device_web_user="", device_web_password="", ippbx_web_user="", ippbx_web_password="")
    monkeypatch.setattr(config_module, "get_settings", lambda: settings_obj)
    plugin = PBXWebPlugin()

    with pytest.raises(ValueError, match="credentials not configured"):
        await plugin._pbx_login(device_id="dev-1", url="http://dev")
