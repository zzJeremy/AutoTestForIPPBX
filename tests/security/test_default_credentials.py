"""默认凭据配置化单元测试（M15）

- 新配置项的默认值与原先硬编码的值完全一致（行为不变）
- setting_or：显式传值优先（包括空字符串），None 时读配置，配置被 mock 时退回字段默认值
- 可通过配置覆盖：ConfigApplier、SipCredentials 兜底密码
- 静态守护：app/ 中（config.py 除外）不再有凭据类参数使用硬编码字符串默认值
"""

import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import app.config as config_module
from app.config import Settings, setting_or

pytestmark = pytest.mark.unit

APP = Path(__file__).resolve().parents[2] / "app"

OLD_DEFAULTS = {
    "device_ssh_user": "root",
    "device_ssh_password": "ExampleSshPass01",
    "device_db_user": "root",
    "device_db_password": "ExampleDbPass01",
    "device_admin_user": "admin",
    "device_admin_password": "ExampleAdminPass02",
    "device_web_user": "admin",
    "device_web_password": "ExampleAdminPass01",
    "device_factory_web_user": "admin",
    "device_factory_web_password": "ExampleAdminPass01",
    "sip_default_password": "ExampleSipPass01",
    "provision_default_password": "ExampleProvisionPass01",
}


@pytest.mark.parametrize("name, value", sorted(OLD_DEFAULTS.items()))
def test_defaults_unchanged(name, value):
    assert Settings.model_fields[name].default == value


@pytest.fixture
def settings(monkeypatch):
    """把 app.config.get_settings 换成可修改的 Settings 实例"""
    s = Settings()
    monkeypatch.setattr(config_module, "get_settings", lambda: s)
    return s


def test_setting_or_explicit_value_wins(settings):
    settings.device_ssh_user = "configured"
    assert setting_or("explicit", "device_ssh_user") == "explicit"


def test_setting_or_empty_string_is_explicit(settings):
    """与改动前一致：显式传 "" 不会被默认值替换"""
    assert setting_or("", "device_ssh_password") == ""


def test_setting_or_none_reads_config(settings):
    settings.device_ssh_user = "configured"
    assert setting_or(None, "device_ssh_user") == "configured"


@pytest.mark.parametrize("fake", [MagicMock(), SimpleNamespace()])
def test_setting_or_falls_back_to_field_default_when_settings_mocked(monkeypatch, fake):
    monkeypatch.setattr(config_module, "get_settings", lambda: fake)
    assert setting_or(None, "device_admin_password") == "ExampleAdminPass02"


def test_setting_or_unknown_name(monkeypatch):
    monkeypatch.setattr(config_module, "get_settings", lambda: SimpleNamespace())
    with pytest.raises(AttributeError, match="Unknown setting"):
        setting_or(None, "no_such_setting")


def test_env_override(monkeypatch):
    monkeypatch.setenv("IPPBX_DEVICE_SSH_PASSWORD", "from-env")
    assert Settings().device_ssh_password == "from-env"


# ---------------------------------------------------------------------------
# 接入点
# ---------------------------------------------------------------------------

def test_config_applier_db_credentials_from_config(settings):
    from app.web.apply_verifier import ConfigApplier

    default = ConfigApplier(ssh_host="h", ssh_user="u", ssh_password="p")
    assert (default.db_user, default.db_password) == ("root", "ExampleDbPass01")

    settings.device_db_user = "dbu"
    settings.device_db_password = "dbp"
    overridden = ConfigApplier(ssh_host="h", ssh_user="u", ssh_password="p")
    assert (overridden.db_user, overridden.db_password) == ("dbu", "dbp")

    explicit = ConfigApplier(ssh_host="h", ssh_user="u", ssh_password="p", db_user="x", db_password="y")
    assert (explicit.db_user, explicit.db_password) == ("x", "y")


async def test_page_base_ssh_credentials_from_config(monkeypatch, settings):
    from app.web import apply_verifier
    from app.web.page_base import PBXPageBase
    from app.web.session import PBXSession

    captured = {}

    class FakeApplier:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        async def verify_apply(self, **kwargs):
            return {}

    monkeypatch.setattr(apply_verifier, "ConfigApplier", FakeApplier)

    class _Page(PBXPageBase):
        PAGE_NAME = "t"

        def _load_page_selectors(self):
            return {}

    session = PBXSession(device_id="d", base_url="http://198.51.100.45", username="a", password="b")
    page = _Page(session, {"common": {}})

    await page._verify_apply_effect("notifyUpdateRoute", None, None, 5)
    assert (captured["ssh_user"], captured["ssh_password"]) == ("root", "ExampleSshPass01")

    settings.device_ssh_user = "ops"
    settings.device_ssh_password = "s3cret"
    await page._verify_apply_effect("notifyUpdateRoute", None, None, 5)
    assert (captured["ssh_user"], captured["ssh_password"]) == ("ops", "s3cret")


def test_sip_credentials_compat_fallback_uses_config(monkeypatch):
    from app.engine import ua_lifecycle

    s = Settings()
    s.sip_password = ""
    s.sip_default_password = "from-config"
    monkeypatch.setattr(config_module, "get_settings", lambda: s)

    creds = ua_lifecycle.SipCredentials.resolve(device_config={})
    assert (creds.password, creds.source) == ("from-config", "compat_default")


def test_sip_credentials_compat_fallback_with_mocked_settings(monkeypatch):
    from app.engine import ua_lifecycle

    monkeypatch.setattr(config_module, "get_settings", lambda: SimpleNamespace(sip_password=""))

    creds = ua_lifecycle.SipCredentials.resolve(device_config={})
    assert creds.password == ua_lifecycle.COMPAT_SIP_PASSWORD == "ExampleSipPass01"


# ---------------------------------------------------------------------------
# 静态守护
# ---------------------------------------------------------------------------

CREDENTIAL_VALUES = {"root", "admin", "ExampleAdminPass01", "ExampleSipPass01", "ExampleProvisionPass01"}
CREDENTIAL_HINTS = ("user", "password", "pwd", "passwd")


def test_no_hardcoded_credential_defaults_in_app():
    offenders = []
    for path in APP.rglob("*.py"):
        if "__pycache__" in path.parts or path.name == "config.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            args = node.args.args + node.args.kwonlyargs
            defaults = [None] * (len(node.args.args) - len(node.args.defaults)) + list(node.args.defaults)
            defaults += list(node.args.kw_defaults)
            for arg, default in zip(args, defaults, strict=True):
                if (
                    isinstance(default, ast.Constant)
                    and default.value in CREDENTIAL_VALUES
                    and any(h in arg.arg.lower() for h in CREDENTIAL_HINTS)
                ):
                    offenders.append(f"{path.relative_to(APP)}:{node.lineno} {node.name}({arg.arg}={default.value!r})")
    assert not offenders, "凭据默认值请改为 None + setting_or(...)：\n" + "\n".join(offenders)
