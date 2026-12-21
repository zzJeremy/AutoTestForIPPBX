"""插件注册表单元测试（M5）

覆盖 app.engine.plugin_registry：
- 声明表驱动的内置注册：必需插件失败即抛出、可选插件失败跳过、PBXWeb → WebPage 回退
- 显式域绑定不被后注册的插件覆盖
- auto_discover 幂等：不替换已注册实例、不注册 import 进来的父类、不改写域归属
- 全局单例在必需插件失败时不留下半初始化状态
"""

from types import SimpleNamespace

import pytest

from app.capabilities.base_plugin import BasePlugin
from app.engine import plugin_registry as pr
from app.engine.plugin_registry import (
    BUILTIN_PLUGINS,
    PluginRegistry,
    PluginSpec,
    register_builtin_plugins,
)

pytestmark = pytest.mark.unit


def _plugin_class(plugin_name, domains=()):
    class _P(BasePlugin):
        @property
        def name(self):
            return plugin_name

        @property
        def supported_domains(self):
            return list(domains)

        async def execute(self, action, **kwargs):
            return None

    _P.__name__ = f"{plugin_name}Plugin"
    return _P


@pytest.fixture
def fake_modules(monkeypatch):
    """把注册表模块里的 importlib 换成假模块表（只影响 plugin_registry，不影响全局导入）；
    值为 Exception 时导入失败"""
    table: dict = {}

    def _import(name):
        value = table[name]
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(pr, "importlib", SimpleNamespace(import_module=_import))
    return table


def _module(**classes):
    return SimpleNamespace(**classes)


# ---------------------------------------------------------------------------
# 声明表
# ---------------------------------------------------------------------------

def test_builtin_table_lists_expected_plugins():
    assert [s.cls for s in BUILTIN_PLUGINS] == [
        "SippPlugin",
        "SipTerminalPlugin",
        "PBXWebPlugin",
        "SshPlugin",
        "E1TrunkPlugin",
        "SipTrunkPlugin",
        "IvrPlugin",
        "SecurityAuditPlugin",
        "SignalingTracePlugin",
        "RoutingPlugin",
    ]
    assert [s.cls for s in BUILTIN_PLUGINS if s.required] == ["SippPlugin", "SipTerminalPlugin"]
    pbx = next(s for s in BUILTIN_PLUGINS if s.cls == "PBXWebPlugin")
    assert pbx.fallback == PluginSpec("app.capabilities.web_page_plugin", "WebPagePlugin")


def test_real_builtin_registration_and_bindings():
    registry = PluginRegistry()
    register_builtin_plugins(registry)

    for name in ("SIPp", "SipTerminal", "SshPlugin", "IvrPlugin", "SecurityAuditPlugin"):
        assert registry.has(name), name
    assert registry.get_for_domain("basic_call").name == "SipTerminal"
    assert registry.get_for_domain("supplementary").name == "SipTerminal"
    assert registry.get_for_domain("trunk").name == "SipTerminal"
    assert registry.get_for_domain("security").name == "SshPlugin"
    assert registry.get_for_domain("device_mgmt").name in ("PBXWeb", "WebPage")


# ---------------------------------------------------------------------------
# 必需 / 可选 / 回退
# ---------------------------------------------------------------------------

def test_required_plugin_failure_raises(fake_modules):
    fake_modules["m.req"] = ImportError("pjsua2 missing")

    with pytest.raises(ImportError, match="pjsua2"):
        register_builtin_plugins(PluginRegistry(), specs=(PluginSpec("m.req", "Req", required=True),))


def test_optional_plugin_failure_is_skipped(fake_modules):
    fake_modules["m.bad"] = ImportError("no asyncssh")
    fake_modules["m.ok"] = _module(Ok=_plugin_class("Ok"))
    registry = PluginRegistry()

    register_builtin_plugins(registry, specs=(PluginSpec("m.bad", "Bad"), PluginSpec("m.ok", "Ok")))

    assert registry.has("Ok")
    assert not registry.has("Bad")


def test_optional_plugin_constructor_failure_is_skipped(fake_modules):
    class Boom(BasePlugin):
        name = "Boom"

        def __init__(self):
            raise RuntimeError("init failed")

        async def execute(self, action, **kwargs):
            return None

    fake_modules["m.boom"] = _module(Boom=Boom)
    registry = PluginRegistry()

    register_builtin_plugins(registry, specs=(PluginSpec("m.boom", "Boom"),))

    assert registry.list_plugins() == []


def test_fallback_used_when_primary_unavailable(fake_modules):
    fake_modules["m.pbx"] = ImportError("playwright missing")
    fake_modules["m.web"] = _module(Web=_plugin_class("WebPage", ["device_mgmt"]))
    registry = PluginRegistry()

    register_builtin_plugins(
        registry, specs=(PluginSpec("m.pbx", "PBX", fallback=PluginSpec("m.web", "Web")),)
    )

    assert registry.has("WebPage")
    assert registry.get_for_domain("device_mgmt").name == "WebPage"


def test_fallback_not_used_when_primary_ok(fake_modules):
    fake_modules["m.pbx"] = _module(PBX=_plugin_class("PBXWeb", ["device_mgmt"]))
    fake_modules["m.web"] = _module(Web=_plugin_class("WebPage", ["device_mgmt"]))
    registry = PluginRegistry()

    register_builtin_plugins(
        registry, specs=(PluginSpec("m.pbx", "PBX", fallback=PluginSpec("m.web", "Web")),)
    )

    assert registry.has("PBXWeb")
    assert not registry.has("WebPage")


def test_both_primary_and_fallback_unavailable(fake_modules):
    fake_modules["m.pbx"] = ImportError("a")
    fake_modules["m.web"] = ImportError("b")
    registry = PluginRegistry()

    register_builtin_plugins(registry, specs=(PluginSpec("m.pbx", "PBX", fallback=PluginSpec("m.web", "Web")),))

    assert registry.list_plugins() == []


def test_preferred_binding_picks_first_available(fake_modules):
    fake_modules["m.ssh"] = _module(Ssh=_plugin_class("SshPlugin", ["alarm"]))
    registry = PluginRegistry()

    register_builtin_plugins(registry, specs=(PluginSpec("m.ssh", "Ssh"),))

    # E1Trunk 未注册，alarm 退到 SshPlugin
    assert registry.get_for_domain("alarm").name == "SshPlugin"


# ---------------------------------------------------------------------------
# 域绑定保护
# ---------------------------------------------------------------------------

def test_bound_domain_not_overwritten_by_later_registration():
    registry = PluginRegistry()
    registry.register(_plugin_class("A", ["trunk"])())
    registry.bind_domain("trunk", "A")

    registry.register(_plugin_class("B", ["trunk", "other"])())

    assert registry.get_for_domain("trunk").name == "A"
    assert registry.get_for_domain("other").name == "B"


def test_unbound_domain_still_last_registered_wins():
    registry = PluginRegistry()
    registry.register(_plugin_class("A", ["x"])())
    registry.register(_plugin_class("B", ["x"])())

    assert registry.get_for_domain("x").name == "B"


def test_claim_taken_domains_false_only_takes_free_domains():
    registry = PluginRegistry()
    registry.register(_plugin_class("A", ["x"])())

    registry.register(_plugin_class("B", ["x", "y"])(), claim_taken_domains=False)

    assert registry.get_for_domain("x").name == "A"
    assert registry.get_for_domain("y").name == "B"


def test_register_binds_lookup():
    registry = PluginRegistry()
    plugin = _plugin_class("A")()
    registry.register(plugin)
    assert plugin._plugin_lookup is registry


# ---------------------------------------------------------------------------
# auto_discover
# ---------------------------------------------------------------------------

def test_auto_discover_after_builtins_changes_nothing():
    """回归：worker 每次任务都调 auto_discover，原实现会替换所有插件实例并改写域归属"""
    registry = PluginRegistry()
    register_builtin_plugins(registry)
    instances = {p["name"]: registry.get(p["name"]) for p in registry.list_plugins()}
    names = set(instances)
    domains = dict(registry._domain_plugins)

    assert registry.auto_discover() == []

    assert {p["name"] for p in registry.list_plugins()} == names
    for name, inst in instances.items():
        assert registry.get(name) is inst, f"{name} 被替换"
    for domain, owner in domains.items():
        assert registry._domain_plugins[domain] == owner, f"域 {domain} 被改写"


def test_auto_discover_is_idempotent():
    registry = PluginRegistry()
    registry.auto_discover()
    count = len(registry.list_plugins())

    assert registry.auto_discover() == []
    assert len(registry.list_plugins()) == count


def test_auto_discover_skips_imported_parent_classes(fake_modules, tmp_path):
    Parent = _plugin_class("Parent")
    Parent.__module__ = "app.capabilities.parent_plugin"
    Child = _plugin_class("Child")
    Child.__module__ = "app.capabilities.child_plugin"
    (tmp_path / "child_plugin.py").write_text("")
    fake_modules["app.capabilities.child_plugin"] = SimpleNamespace(
        __name__="app.capabilities.child_plugin", Parent=Parent, Child=Child
    )
    registry = PluginRegistry()

    added = registry.auto_discover(str(tmp_path))

    assert added == ["Child"]
    assert not registry.has("Parent")


def test_auto_discover_skips_base_class_covered_by_registered_subclass(fake_modules, tmp_path):
    """PBXWeb 等子类注册后，不再为继承来的基类另起一份浏览器实例。"""
    Parent = _plugin_class("Parent")
    Parent.__module__ = "app.capabilities.parent_plugin"
    Child = type(
        "ChildPlugin",
        (Parent,),
        {
            "__module__": "app.capabilities.child_plugin",
            "name": property(lambda self: "Child"),
        },
    )
    (tmp_path / "child_plugin.py").write_text("")
    (tmp_path / "parent_plugin.py").write_text("")
    fake_modules["app.capabilities.child_plugin"] = SimpleNamespace(
        __name__="app.capabilities.child_plugin", Child=Child
    )
    fake_modules["app.capabilities.parent_plugin"] = SimpleNamespace(
        __name__="app.capabilities.parent_plugin", Parent=Parent
    )
    registry = PluginRegistry()

    added = registry.auto_discover(str(tmp_path))

    assert added == ["Child"]
    assert registry.has("Child")
    assert not registry.has("Parent")


def test_auto_discover_import_failure_is_logged_not_raised(fake_modules, tmp_path):
    (tmp_path / "broken_plugin.py").write_text("")
    fake_modules["app.capabilities.broken_plugin"] = SyntaxError("bad")

    assert PluginRegistry().auto_discover(str(tmp_path)) == []


def test_auto_discover_missing_dir(tmp_path):
    assert PluginRegistry().auto_discover(str(tmp_path / "nope")) == []


# ---------------------------------------------------------------------------
# 全局单例
# ---------------------------------------------------------------------------

def test_global_registry_not_published_when_required_plugin_fails(monkeypatch):
    monkeypatch.setattr(pr, "_global_registry", None)

    def _boom(registry):
        raise ImportError("pjsua2 missing")

    monkeypatch.setattr(pr, "register_builtin_plugins", _boom)

    with pytest.raises(ImportError):
        pr.get_plugin_registry()
    assert pr._global_registry is None
