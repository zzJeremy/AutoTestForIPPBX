"""
能力插件单元测试
"""

import sys
from types import SimpleNamespace

import pytest

from app.capabilities.base_plugin import BasePlugin
from app.capabilities.e1_trunk_plugin import E1TrunkPlugin
from app.capabilities.sip_trunk_plugin import SipTrunkPlugin
from app.capabilities.ssh_plugin import SshPlugin
from app.capabilities.web_page_plugin import WebPagePlugin
from app.engine.plugin_registry import PluginRegistry, get_plugin_registry

# ---- SshPlugin ----


class TestSshPlugin:
    """SSH 插件测试"""

    @pytest.mark.asyncio
    async def test_execute_without_credentials_fails_closed(self, monkeypatch):
        """缺少 SSH 凭据时必须报错，不得静默进入 mock。"""
        monkeypatch.setattr(
            "app.config.get_settings",
            lambda: SimpleNamespace(
                ippbx_web_user="", ippbx_web_password="", allow_mock_plugins=False
            ),
        )
        plugin = SshPlugin()
        with pytest.raises(ValueError, match="SSH credentials not configured"):
            await plugin.execute(
                "execute", host="198.51.100.49", command="show version"
            )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "kwargs, missing",
        [
            ({"host": "198.51.100.49"}, "command"),
            ({"command": "show version"}, "host"),
            ({"host": "198.51.100.49", "command": "   "}, "command"),
        ],
    )
    async def test_execute_missing_params_fails_with_contract_error(self, kwargs, missing):
        """缺参必须是可诊断 ValueError，不能泄漏为函数签名 TypeError。"""
        plugin = SshPlugin()
        with pytest.raises(ValueError, match=f"missing required params: {missing}"):
            await plugin.execute("execute", **kwargs)

    @pytest.mark.asyncio
    async def test_check_alarm(self):
        """检查告警"""
        plugin = SshPlugin()
        result = await plugin.execute("check_alarm", host="198.51.100.49")
        assert "alarms" in result

    @pytest.mark.asyncio
    async def test_check_link_status(self):
        """检查链路状态"""
        plugin = SshPlugin()
        result = await plugin.execute(
            "check_link_status", host="198.51.100.49", interface="E1-0"
        )
        assert "status" in result

    @pytest.mark.asyncio
    async def test_inject_alarm_without_credentials_fails_closed(self, monkeypatch):
        """缺少 SSH 凭据时不得伪造告警注入成功。"""
        monkeypatch.setattr(
            "app.config.get_settings",
            lambda: SimpleNamespace(
                ippbx_web_user="", ippbx_web_password="", allow_mock_plugins=False
            ),
        )
        plugin = SshPlugin()
        with pytest.raises(ValueError, match="SSH credentials not configured"):
            await plugin.execute(
                "inject_alarm", host="198.51.100.49", alarm_type="LOS", interface="E1-0"
            )

    @pytest.mark.asyncio
    async def test_asyncssh_import_error_fails_closed_by_default(self, monkeypatch):
        """0A.6：asyncssh 缺失且未显式允许 mock 时必须报错。"""
        monkeypatch.setitem(sys.modules, "asyncssh", None)
        monkeypatch.setattr(
            "app.config.get_settings",
            lambda: SimpleNamespace(allow_mock_plugins=False),
        )
        plugin = SshPlugin()
        with pytest.raises(RuntimeError, match="asyncssh is not installed"):
            await plugin._get_connection("198.51.100.49", "u", "p")

    @pytest.mark.asyncio
    async def test_asyncssh_import_error_mock_when_explicitly_allowed(self, monkeypatch):
        """0A.6：显式允许 mock 时保留原有 mock 回退。"""
        monkeypatch.setitem(sys.modules, "asyncssh", None)
        monkeypatch.setattr(
            "app.config.get_settings",
            lambda: SimpleNamespace(allow_mock_plugins=True),
        )
        plugin = SshPlugin()
        assert await plugin._get_connection("198.51.100.49", "u", "p") is None

    def test_supported_domains(self):
        """支持的域"""
        plugin = SshPlugin()
        assert "alarm" in plugin.supported_domains
        assert "device_mgmt" in plugin.supported_domains

    def test_supported_actions(self):
        """支持的动作"""
        plugin = SshPlugin()
        assert "execute" in plugin.supported_actions
        assert "check_alarm" in plugin.supported_actions
        assert "inject_alarm" in plugin.supported_actions
        assert "capture_packets" in plugin.supported_actions
        assert "configure_auto_backup" in plugin.supported_actions
        assert "verify_backup_exists" in plugin.supported_actions


# ---- E1TrunkPlugin ----


class TestE1TrunkPlugin:
    """E1 中继插件测试"""

    @pytest.mark.asyncio
    async def test_inject_alarm(self):
        """注入告警"""
        plugin = E1TrunkPlugin()
        result = await plugin.execute("inject_alarm", link_id="E1-0", alarm_type="LOS")
        assert result["injected"] is True
        assert result["alarm_type"] == "LOS"

    @pytest.mark.asyncio
    async def test_clear_alarm(self):
        """清除告警"""
        plugin = E1TrunkPlugin()
        await plugin.execute("inject_alarm", link_id="E1-0", alarm_type="LOS")
        result = await plugin.execute("clear_alarm", link_id="E1-0")
        assert result["cleared"] is True

    @pytest.mark.asyncio
    async def test_check_link_status_down(self):
        """链路状态（有告警）"""
        plugin = E1TrunkPlugin()
        await plugin.execute("inject_alarm", link_id="E1-0", alarm_type="LOS")
        result = await plugin.execute("check_link_status", link_id="E1-0")
        assert result["state"] == "down"
        assert result["alarm"] == "LOS"

    @pytest.mark.asyncio
    async def test_check_link_status_up(self):
        """链路状态（无告警）"""
        plugin = E1TrunkPlugin()
        result = await plugin.execute("check_link_status", link_id="E1-0")
        assert result["state"] == "up"
        assert result["alarm"] is None

    @pytest.mark.asyncio
    async def test_check_alarm(self):
        """检查特定告警"""
        plugin = E1TrunkPlugin()
        await plugin.execute("inject_alarm", link_id="E1-0", alarm_type="RAI")
        result = await plugin.execute("check_alarm", link_id="E1-0", alarm_type="RAI")
        assert result["found"] is True

    @pytest.mark.asyncio
    async def test_get_alarms(self):
        """获取告警列表"""
        plugin = E1TrunkPlugin()
        await plugin.execute("inject_alarm", link_id="E1-0", alarm_type="LOS")
        await plugin.execute("inject_alarm", link_id="E1-1", alarm_type="RAI")
        result = await plugin.execute("get_alarms")
        assert result["total"] == 2

    def test_supported_domains(self):
        """支持的域"""
        plugin = E1TrunkPlugin()
        assert "alarm" in plugin.supported_domains
        assert "trunk" in plugin.supported_domains


# ---- SipTrunkPlugin ----


class TestSipTrunkPlugin:
    """SIP 中继插件测试"""

    @pytest.mark.asyncio
    async def test_configure(self):
        """配置中继"""
        plugin = SipTrunkPlugin()
        result = await plugin.execute(
            "configure",
            trunk_id="trunk-1",
            remote_host="198.51.100.2",
            remote_port=5080,
        )
        assert result["configured"] is True

    @pytest.mark.asyncio
    async def test_start_stop_responder(self):
        """启停响应器"""
        plugin = SipTrunkPlugin()
        await plugin.execute(
            "configure", trunk_id="trunk-1", remote_host="198.51.100.2"
        )

        result = await plugin.execute("start_responder", trunk_id="trunk-1")
        assert result["status"] == "started"

        result = await plugin.execute("stop_responder", trunk_id="trunk-1")
        assert result["status"] == "stopped"

    @pytest.mark.asyncio
    async def test_simulate_outbound_success(self):
        """模拟出局呼叫成功"""
        plugin = SipTrunkPlugin()
        await plugin.execute(
            "configure", trunk_id="trunk-1", remote_host="198.51.100.2"
        )

        result = await plugin.execute(
            "simulate_outbound",
            trunk_id="trunk-1",
            caller="633001",
            callee="633002",
            duration=5,
            result="success",
        )
        assert result["status"] == "completed"
        assert result["caller"] == "633001"

    @pytest.mark.asyncio
    async def test_simulate_outbound_busy(self):
        """模拟出局呼叫忙"""
        plugin = SipTrunkPlugin()
        await plugin.execute(
            "configure", trunk_id="trunk-1", remote_host="198.51.100.2"
        )

        result = await plugin.execute(
            "simulate_outbound",
            trunk_id="trunk-1",
            caller="633001",
            callee="633002",
            result="busy",
        )
        assert result["status"] == "busy"

    @pytest.mark.asyncio
    async def test_simulate_inbound(self):
        """模拟入局呼叫"""
        plugin = SipTrunkPlugin()
        await plugin.execute(
            "configure", trunk_id="trunk-1", remote_host="198.51.100.2"
        )

        result = await plugin.execute(
            "simulate_inbound",
            trunk_id="trunk-1",
            caller="81633001",
            callee="633001",
        )
        assert result["direction"] == "inbound"
        assert result["status"] == "ringing"

    @pytest.mark.asyncio
    async def test_get_call_stats(self):
        """获取呼叫统计"""
        plugin = SipTrunkPlugin()
        await plugin.execute(
            "configure", trunk_id="trunk-1", remote_host="198.51.100.2"
        )
        await plugin.execute(
            "simulate_outbound",
            trunk_id="trunk-1",
            caller="633001",
            callee="633002",
            result="success",
        )

        result = await plugin.execute("get_call_stats", trunk_id="trunk-1")
        assert result["total_calls"] == 1
        assert result["completed"] == 1

    def test_supported_domains(self):
        """支持的域"""
        plugin = SipTrunkPlugin()
        assert "trunk" in plugin.supported_domains


# ---- WebPagePlugin (B-703 新增动作) ----


class TestWebPagePluginEnhanced:
    """WebPage 插件增强测试"""

    def test_supported_actions(self):
        """支持的动作"""
        plugin = WebPagePlugin()
        assert "logout" in plugin.supported_actions
        assert "check_menu" in plugin.supported_actions
        assert "check_alarm_list" in plugin.supported_actions


# ---- PluginRegistry (B-707 域映射) ----


class TestPluginRegistryDomains:
    """插件注册表域映射测试"""

    def test_device_mgmt_domain(self):
        """device_mgmt 域显式映射到 PBXWeb（不可用时回退 WebPage）"""
        registry = get_plugin_registry()
        plugin = registry.get_for_domain("device_mgmt")
        assert plugin is not None
        assert plugin.name in ("PBXWeb", "WebPage")
        assert "device_mgmt" in plugin.supported_domains

    def test_alarm_domain(self):
        """alarm 域显式映射到 E1Trunk（不可用时回退 SshPlugin）"""
        registry = get_plugin_registry()
        plugin = registry.get_for_domain("alarm")
        assert plugin is not None
        assert plugin.name in ("E1Trunk", "SshPlugin")
        assert "alarm" in plugin.supported_domains

    def test_trunk_domain(self):
        """trunk 域显式映射到 SipTerminal（默认链使用 call 动作）"""
        registry = get_plugin_registry()
        plugin = registry.get_for_domain("trunk")
        assert plugin is not None
        assert plugin.name == "SipTerminal"

    def test_basic_call_domain(self):
        """basic_call 域显式映射到 SipTerminal"""
        registry = get_plugin_registry()
        plugin = registry.get_for_domain("basic_call")
        assert plugin is not None
        assert plugin.name == "SipTerminal"

    def test_supplementary_domain(self):
        """supplementary 域显式映射到 SipTerminal"""
        registry = get_plugin_registry()
        plugin = registry.get_for_domain("supplementary")
        assert plugin is not None
        assert plugin.name == "SipTerminal"

    def test_security_domain(self):
        """security 域显式映射到 SshPlugin"""
        registry = get_plugin_registry()
        plugin = registry.get_for_domain("security")
        assert plugin is not None
        assert plugin.name == "SshPlugin"

    def test_all_plugins_registered(self):
        """所有内置插件已注册"""
        registry = get_plugin_registry()
        plugins = registry.list_plugins()
        names = [p["name"] for p in plugins]
        assert "SIPp" in names
        assert "SipTerminal" in names
        # Web 插件优先注册 PBXWeb，不可用时回退 WebPage
        assert "PBXWeb" in names or "WebPage" in names
        assert "SshPlugin" in names
        assert "E1Trunk" in names
        assert "SipTrunk" in names
        assert "Routing" in names
        assert "IvrPlugin" in names
        assert "SecurityAuditPlugin" in names
        assert "SignalingTrace" in names


class _StubPlugin(BasePlugin):
    """用于域绑定测试的最小插件"""

    def __init__(self, name: str, domains: list[str]):
        self._name = name
        self._domains = domains

    @property
    def name(self) -> str:
        return self._name

    @property
    def supported_domains(self) -> list[str]:
        return self._domains

    async def execute(self, action: str, **kwargs):
        return {}


class TestPluginRegistryBindDomain:
    """bind_domain 显式绑定测试"""

    def test_bind_domain_missing_plugin_raises(self):
        """绑定不存在的插件应抛 ValueError"""
        registry = PluginRegistry()
        with pytest.raises(ValueError, match="unregistered plugin"):
            registry.bind_domain("basic_call", "MissingPlugin")
        assert registry.get_for_domain("basic_call") is None

    def test_bind_domain_overrides_registration_order(self):
        """显式绑定优先于 register() 的自动域映射"""
        registry = PluginRegistry()
        first = _StubPlugin("First", ["trunk"])
        second = _StubPlugin("Second", ["trunk"])

        registry.register(first)
        registry.register(second)
        assert registry.get_for_domain("trunk").name == "Second"

        registry.bind_domain("trunk", "First")
        assert registry.get_for_domain("trunk").name == "First"
