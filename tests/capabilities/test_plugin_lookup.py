"""插件查找器注入（PluginLookup）单元测试

覆盖拆除 capabilities/web → engine.plugin_registry 反向依赖后的行为：
- PluginRegistry.register() 注入查找器，插件通过 _get_peer() 获取协作插件
- 未绑定注册表时不再回退到全局注册表
- ConfigApplier 使用注入的 ssh_plugin
- PBXWebPlugin 创建会话时注入 SshPlugin，page_base 透传给 ConfigApplier

（"capabilities / web 不得导入 engine" 的静态守护已统一到 tests/architecture/test_layering.py）
"""

from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest

from app.capabilities.base_plugin import BasePlugin
from app.engine.plugin_registry import PluginRegistry

pytestmark = pytest.mark.unit


class _DummyPlugin(BasePlugin):
    def __init__(self, name: str):
        self._name = name
        self.execute_mock = AsyncMock(return_value={"exit_code": 0, "stdout": "ok"})

    @property
    def name(self) -> str:
        return self._name

    async def execute(self, action: str, **kwargs):
        return await self.execute_mock(action=action, **kwargs)


# ---------------------------------------------------------------------------
# BasePlugin / PluginRegistry
# ---------------------------------------------------------------------------

def test_register_binds_lookup_and_get_peer_resolves():
    registry = PluginRegistry()
    a, b = _DummyPlugin("A"), _DummyPlugin("B")
    registry.register(a)
    registry.register(b)

    assert a._plugin_lookup is registry
    assert a._get_peer("B") is b


def test_get_peer_tries_names_in_order():
    registry = PluginRegistry()
    caller, fallback = _DummyPlugin("Caller"), _DummyPlugin("Ssh")
    registry.register(caller)
    registry.register(fallback)

    assert caller._get_peer("SshPlugin", "Ssh") is fallback
    assert caller._get_peer("Missing1", "Missing2") is None


def test_unbound_plugin_get_peer_returns_none():
    assert _DummyPlugin("Lonely")._get_peer("Anything") is None


def test_registries_are_isolated():
    """插件只看得到注入给它的注册表，不会串到全局注册表"""
    r1, r2 = PluginRegistry(), PluginRegistry()
    p1, peer = _DummyPlugin("P1"), _DummyPlugin("Peer")
    r1.register(p1)
    r2.register(peer)

    assert p1._get_peer("Peer") is None


# ---------------------------------------------------------------------------
# IvrPlugin / SecurityAuditPlugin
# ---------------------------------------------------------------------------

def test_ivr_plugin_resolves_sip_terminal_via_registry():
    from app.capabilities.ivr_plugin import IvrPlugin

    registry = PluginRegistry()
    ivr, sip = IvrPlugin(), _DummyPlugin("SipTerminal")
    registry.register(ivr)
    registry.register(sip)

    ivr._ensure_sip()
    assert ivr._sip_plugin is sip


def test_ivr_plugin_raises_when_sip_terminal_missing():
    from app.capabilities.ivr_plugin import IvrPlugin

    registry = PluginRegistry()
    ivr = IvrPlugin()
    registry.register(ivr)

    with pytest.raises(RuntimeError, match="SipTerminalPlugin not available"):
        ivr._ensure_sip()


def test_ivr_plugin_unbound_does_not_fall_back_to_global(monkeypatch):
    from app.capabilities.ivr_plugin import IvrPlugin
    from app.engine import plugin_registry as pr

    def _boom():
        raise AssertionError("must not consult the global registry")

    monkeypatch.setattr(pr, "get_plugin_registry", _boom)

    with pytest.raises(RuntimeError, match="SipTerminalPlugin not available"):
        IvrPlugin()._ensure_sip()


async def test_ivr_setup_with_registry_kwarg_still_supported():
    from app.capabilities.ivr_plugin import IvrPlugin

    registry = PluginRegistry()
    sip = _DummyPlugin("SipTerminal")
    registry.register(sip)

    ivr = IvrPlugin()  # 未注册，仅通过 setup(registry=...) 注入
    await ivr.setup(registry=registry)
    ivr._ensure_sip()
    assert ivr._sip_plugin is sip


def test_security_audit_resolves_ssh_via_registry():
    from app.capabilities.security_audit_plugin import SecurityAuditPlugin

    registry = PluginRegistry()
    audit, ssh = SecurityAuditPlugin(), _DummyPlugin("SshPlugin")
    registry.register(audit)
    registry.register(ssh)

    audit._ensure_ssh()
    assert audit._ssh_plugin is ssh


def test_security_audit_raises_when_ssh_missing():
    from app.capabilities.security_audit_plugin import SecurityAuditPlugin

    registry = PluginRegistry()
    audit = SecurityAuditPlugin()
    registry.register(audit)

    with pytest.raises(RuntimeError, match="SshPlugin not available"):
        audit._ensure_ssh()


# ---------------------------------------------------------------------------
# ConfigApplier（web 层）
# ---------------------------------------------------------------------------

def _applier(ssh_plugin):
    from app.web.apply_verifier import ConfigApplier

    return ConfigApplier(
        ssh_host="198.51.100.45",
        ssh_user="root",
        ssh_password="secret",
        ssh_port=2222,
        ssh_plugin=ssh_plugin,
    )


async def test_config_applier_uses_injected_ssh_plugin():
    ssh = _DummyPlugin("SshPlugin")
    result = await _applier(ssh)._ssh_exec("echo alive", timeout=5)

    assert result == {"exit_code": 0, "stdout": "ok"}
    kwargs = ssh.execute_mock.await_args.kwargs
    assert kwargs["action"] == "execute"
    assert kwargs["host"] == "198.51.100.45"
    assert kwargs["port"] == 2222
    assert kwargs["command"] == "echo alive"
    assert kwargs["timeout"] == 5


async def test_config_applier_without_plugin_returns_error_result():
    result = await _applier(None)._ssh_exec("echo alive")

    assert result["exit_code"] == -1
    assert result["stderr"] == "SshPlugin not provided"
    assert result["host"] == "198.51.100.45"


async def test_config_applier_plugin_exception_is_captured():
    ssh = _DummyPlugin("SshPlugin")
    ssh.execute_mock.side_effect = OSError("connection refused")

    result = await _applier(ssh)._ssh_exec("ls")

    assert result["exit_code"] == -1
    assert "connection refused" in result["stderr"]


# ---------------------------------------------------------------------------
# PBXWebPlugin → PBXSession → page_base → ConfigApplier
# ---------------------------------------------------------------------------

def test_pbx_web_plugin_injects_ssh_plugin_into_session():
    from app.capabilities.pbx_web_plugin import PBXWebPlugin

    registry = PluginRegistry()
    pbx, ssh = PBXWebPlugin(), _DummyPlugin("SshPlugin")
    registry.register(pbx)
    registry.register(ssh)

    session = pbx._get_or_create_session("dev1", "http://198.51.100.45/", "admin", "pw")
    assert session.ssh_plugin is ssh


def test_pbx_web_plugin_session_without_ssh_plugin_is_none():
    from app.capabilities.pbx_web_plugin import PBXWebPlugin

    registry = PluginRegistry()
    pbx = PBXWebPlugin()
    registry.register(pbx)

    session = pbx._get_or_create_session("dev1", "http://198.51.100.45", "admin", "pw")
    assert session.ssh_plugin is None


async def test_page_base_passes_session_ssh_plugin_to_config_applier(monkeypatch):
    from app.web import apply_verifier
    from app.web.page_base import PBXPageBase
    from app.web.session import PBXSession

    captured = {}

    class FakeApplier:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        async def verify_apply(self, **kwargs):
            return {"log_verified": True}

    monkeypatch.setattr(apply_verifier, "ConfigApplier", FakeApplier)

    class _Page(PBXPageBase):
        PAGE_NAME = "test_page"

        def _load_page_selectors(self) -> dict:
            return {}

    ssh = _DummyPlugin("SshPlugin")
    session = PBXSession(
        device_id="dev1",
        base_url="http://198.51.100.46",
        username="admin",
        password="pw",
        ssh_plugin=ssh,
    )
    page = _Page(session, {"common": {}})

    result = await page._verify_apply_effect(
        "notifyUpdateRoute", {"plan_id": 1}, datetime.now(timezone.utc), 10
    )

    assert result == {"log_verified": True}
    assert captured["ssh_plugin"] is ssh
    assert captured["ssh_host"] == "198.51.100.46"
