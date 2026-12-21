"""
SipTerminalPlugin 单元测试
测试插件元数据、参数验证、动作分发和便捷方法
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest

from app.capabilities.sip_terminal_plugin import SipTerminalPlugin
from app.services.sip_number_policy import FxsSipRegistrationError


class _FakeNumberDb:
    """号码类型查询测试桩：默认 IP 用户；可指定 FXS 号码与数据库凭据。"""

    def __init__(self, fxs_numbers=(), credentials=None):
        self._fxs = {str(n) for n in fxs_numbers}
        self._credentials = dict(credentials or {})

    async def get_number_type(self, number):
        number = str(number)
        if number in self._fxs:
            return {"number": number, "exists": True, "fxs": True, "fxs_port": 597}
        return {"number": number, "exists": True, "fxs": False, "fxs_port": None}

    async def get_fxs_credentials(self, extension):
        return self._credentials.get(str(extension))

    async def close(self):
        return None


@pytest.fixture
def plugin():
    """SipTerminalPlugin 实例"""
    pl = SipTerminalPlugin()
    pl._device_db = _FakeNumberDb()
    return pl


@pytest.fixture
async def connected_plugin():
    """已连接 SipManager 的插件实例"""
    pl = SipTerminalPlugin()
    pl._device_db = _FakeNumberDb()
    mock_client = MagicMock()
    # create_terminal 返回传入的 extension（模拟 SipManager 行为）
    mock_client.create_terminal = AsyncMock(side_effect=lambda ext, pw, reg, **kw: ext)
    mock_client.destroy_terminal = AsyncMock(return_value=None)
    mock_client.make_call = AsyncMock(return_value="call-001")
    mock_client.hangup = AsyncMock(return_value=None)
    mock_client.answer = AsyncMock(return_value=None)
    mock_client.send_dtmf = AsyncMock(return_value=None)
    mock_client.hold = AsyncMock(return_value=None)
    mock_client.unhold = AsyncMock(return_value=None)
    mock_client.transfer = AsyncMock(return_value=None)
    mock_client.get_status = AsyncMock(
        return_value={"ua_id": "1001", "registered": True, "call_id": None}
    )
    mock_client.disconnect = AsyncMock(return_value=None)
    # _hangup 调用 self._client._send() 而非 self._client.hangup()
    mock_client._send = AsyncMock(return_value={})
    pl._client = mock_client
    return pl


# ---- 元数据测试 ----


class TestPluginMetadata:
    """插件元数据测试"""

    def test_name(self, plugin: SipTerminalPlugin):
        """插件名称"""
        assert plugin.name == "SipTerminal"

    def test_description(self, plugin: SipTerminalPlugin):
        """插件描述"""
        assert len(plugin.description) > 0

    def test_version(self, plugin: SipTerminalPlugin):
        """插件版本"""
        assert plugin.version == "1.0.0"

    def test_supported_domains(self, plugin: SipTerminalPlugin):
        """支持的功能域"""
        domains = plugin.supported_domains
        assert "basic_call" in domains
        assert "supplementary" in domains
        assert "trunk" in domains
        assert len(domains) == 3

    def test_supported_actions(self, plugin: SipTerminalPlugin):
        """支持的动作包含关键动作（允许新增动作）"""
        actions = set(plugin.supported_actions)
        required = {
            "register",
            "unregister",
            "call",
            "hangup",
            "answer",
            "dtmf",
            "hold",
            "unhold",
            "transfer",
            "status",
            "get_signal_events",
            "register_forward",
            "cancel_forward",
            "send_feature_code",
        }
        assert required <= actions


# ---- 生命周期测试 ----


class TestPluginLifecycle:
    """插件生命周期测试"""

    @pytest.mark.asyncio
    async def test_setup_creates_client(self):
        """setup 应创建 SipClient 并尝试连接"""
        with patch("app.capabilities.sip_terminal_plugin.SipClient") as mock_cls:
            mock_instance = MagicMock()
            mock_instance.connect = AsyncMock()
            mock_cls.return_value = mock_instance

            plugin = SipTerminalPlugin()
            await plugin.setup()

            assert plugin._client is not None
            mock_instance.connect.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_setup_handles_connection_failure(self):
        """setup 连接失败不应抛出异常（允许 mock 模式）"""
        with patch("app.capabilities.sip_terminal_plugin.SipClient") as mock_cls:
            mock_instance = MagicMock()
            mock_instance.connect = AsyncMock(
                side_effect=ConnectionRefusedError("No manager")
            )
            mock_cls.return_value = mock_instance

            plugin = SipTerminalPlugin()
            await plugin.setup()

            # 连接失败时 _client 应为 None，回退到 _udp_client
            assert plugin._client is None
            assert plugin._udp_client is not None

    @pytest.mark.asyncio
    async def test_teardown_cleans_terminals(self, connected_plugin: SipTerminalPlugin):
        """teardown 应清理所有已注册的终端"""
        connected_plugin._terminals["1001"] = {"extension": "1001"}
        connected_plugin._terminals["1002"] = {"extension": "1002"}

        await connected_plugin.teardown()

        assert len(connected_plugin._terminals) == 0
        assert connected_plugin._client is None

    @pytest.mark.asyncio
    async def test_teardown_without_setup_no_error(self, plugin: SipTerminalPlugin):
        """未 setup 时 teardown 不应报错"""
        await plugin.teardown()

    @pytest.mark.asyncio
    async def test_health_check(self, plugin: SipTerminalPlugin):
        """健康检查"""
        result = await plugin.health_check()
        assert result["plugin"] == "SipTerminal"
        assert result["status"] == "ok"


# ---- 用例级资源隔离测试 ----


class TestCaseResourceIsolation:
    """并发/重试/异常路径只清理当前用例创建的 SIP call/UA。"""

    @pytest.mark.asyncio
    async def test_teardown_case_only_cleans_owning_scope(
        self, connected_plugin: SipTerminalPlugin
    ):
        plugin = connected_plugin
        plugin._resolve_sip_credentials = AsyncMock(
            side_effect=lambda extension, password: (extension, password)
        )
        plugin._wait_registered = AsyncMock(return_value=True)
        other_started = asyncio.Event()
        release_other = asyncio.Event()

        async def other_case():
            plugin.begin_case()
            await plugin.execute(
                "register", extension="1002", password="pass", registrar="198.51.100.49"
            )
            other_started.set()
            await release_other.wait()
            await plugin.teardown_case()

        other_task = asyncio.create_task(other_case())
        await other_started.wait()
        plugin.begin_case()
        await plugin.execute(
            "register", extension="1001", password="pass", registrar="198.51.100.49"
        )

        await plugin.teardown_case()

        assert plugin._client.destroy_terminal.await_args_list == [call("1001")]
        assert set(plugin._terminals) == {"1002"}

        release_other.set()
        await other_task
        assert plugin._client.destroy_terminal.await_args_list == [call("1001"), call("1002")]
        assert not plugin._terminals

    @pytest.mark.asyncio
    async def test_active_ua_owned_by_another_scope_is_not_destroyed(
        self, connected_plugin: SipTerminalPlugin
    ):
        plugin = connected_plugin
        plugin._resolve_sip_credentials = AsyncMock(
            side_effect=lambda extension, password: (extension, password)
        )
        plugin._wait_registered = AsyncMock(return_value=True)
        registered = asyncio.Event()
        release_owner = asyncio.Event()

        async def owner_case():
            plugin.begin_case()
            await plugin.execute(
                "register", extension="1001", password="pass", registrar="198.51.100.49"
            )
            registered.set()
            await release_owner.wait()
            await plugin.teardown_case()

        owner_task = asyncio.create_task(owner_case())
        await registered.wait()
        plugin.begin_case()
        with pytest.raises(RuntimeError, match="in use by another test case"):
            await plugin.execute(
                "register", extension="1001", password="pass", registrar="198.51.100.49"
            )
        await plugin.teardown_case()

        plugin._client.create_terminal.assert_awaited_once()
        plugin._client.destroy_terminal.assert_not_awaited()
        assert "1001" in plugin._terminals

        release_owner.set()
        await owner_task
        plugin._client.destroy_terminal.assert_awaited_once_with("1001")

    @pytest.mark.asyncio
    async def test_failed_registration_is_tracked_for_case_cleanup(
        self, connected_plugin: SipTerminalPlugin
    ):
        plugin = connected_plugin
        plugin._resolve_sip_credentials = AsyncMock(
            side_effect=lambda extension, password: (extension, password)
        )
        plugin._wait_registered = AsyncMock(return_value=False)
        plugin.begin_case()

        result = await plugin.execute(
            "register", extension="1001", password="pass", registrar="198.51.100.49"
        )

        assert result["status"] == "failed"
        assert "1001" in plugin._terminals
        await plugin.teardown_case()
        plugin._client.destroy_terminal.assert_awaited_once_with("1001")
        assert not plugin._terminals

    @pytest.mark.asyncio
    async def test_case_cleanup_hangs_up_call_before_destroying_ua(
        self, connected_plugin: SipTerminalPlugin
    ):
        plugin = connected_plugin
        plugin._resolve_sip_credentials = AsyncMock(
            side_effect=lambda extension, password: (extension, password)
        )
        plugin._wait_registered = AsyncMock(return_value=True)
        plugin._wait_for_call_progress = AsyncMock()
        cleanup_order = []
        plugin._client.hangup.side_effect = lambda ua_id, call_id=None: cleanup_order.append(
            ("hangup", ua_id, call_id)
        )
        plugin._client.destroy_terminal.side_effect = lambda ua_id: cleanup_order.append(
            ("destroy", ua_id)
        )
        plugin.begin_case()

        # executor 使用 wait_for 子任务；用例作用域必须继承到子任务。
        await asyncio.wait_for(
            plugin.execute(
                "register", extension="1001", password="pass", registrar="198.51.100.49"
            ),
            timeout=1,
        )
        await asyncio.wait_for(
            plugin.execute("call", from_ua="1001", to_uri="sip:1002@198.51.100.49"),
            timeout=1,
        )
        await plugin.teardown_case()

        assert cleanup_order == [
            ("hangup", "1001", "call-001"),
            ("destroy", "1001"),
        ]
        assert plugin._case_resources.get() is None


# ---- 动作分发测试 ----


class TestActionDispatch:
    """动作分发测试"""

    @pytest.mark.asyncio
    async def test_execute_register(self, connected_plugin: SipTerminalPlugin):
        """执行 register 动作"""
        result = await connected_plugin.execute(
            "register", extension="1001", password="pass", registrar="198.51.100.49"
        )
        assert result["status"] == "registered"
        assert result["extension"] == "1001"
        assert "1001" in connected_plugin._terminals

    @pytest.mark.asyncio
    async def test_execute_call(self, connected_plugin: SipTerminalPlugin):
        """执行 call 动作"""
        result = await connected_plugin.execute(
            "call", from_ua="1001", to_uri="sip:1002@198.51.100.49"
        )
        assert result["status"] == "calling"
        assert result["call_id"] == "call-001"

    @pytest.mark.asyncio
    async def test_execute_hangup(self, connected_plugin: SipTerminalPlugin):
        """执行 hangup 动作"""
        result = await connected_plugin.execute("hangup", ua_id="1001")
        assert result["status"] == "hung_up"

    @pytest.mark.asyncio
    async def test_execute_answer(self, connected_plugin: SipTerminalPlugin):
        """执行 answer 动作"""
        connected_plugin._client.get_status.return_value = {
            "ua_id": "1001", "registered": True, "call_id": "call-001",
        }
        result = await connected_plugin.execute("answer", ua_id="1001")
        assert result["status"] == "answered"

    @pytest.mark.asyncio
    async def test_execute_answer_waits_for_incoming_call(self, connected_plugin: SipTerminalPlugin):
        """来电尚未桥接完成时 answer 有界等待，不静默假成功。"""
        statuses = [
            {"ua_id": "1001", "registered": True, "call_id": None},
            {"ua_id": "1001", "registered": True, "call_id": None},
            {"ua_id": "1001", "registered": True, "call_id": "call-001"},
        ]
        connected_plugin._client.get_status = AsyncMock(side_effect=statuses)
        result = await connected_plugin.execute("answer", ua_id="1001")
        assert result["status"] == "answered"
        assert connected_plugin._client.get_status.await_count == 3
        connected_plugin._client.answer.assert_awaited_once_with("1001")

    @pytest.mark.asyncio
    async def test_execute_dtmf(self, connected_plugin: SipTerminalPlugin):
        """执行 dtmf 动作"""
        result = await connected_plugin.execute("dtmf", ua_id="1001", digits="1234")
        assert result["status"] == "sent"
        assert result["digits"] == "1234"

    @pytest.mark.asyncio
    async def test_execute_dtmf_accepts_legacy_dtmf_param(self, connected_plugin: SipTerminalPlugin):
        """旧参数名 dtmf 归一化为 digits，避免直接调用时缺参。"""
        result = await connected_plugin.execute("dtmf", ua_id="1001", dtmf="*123#")

        connected_plugin._client.send_dtmf.assert_awaited_once_with("1001", "*123#")
        assert result["digits"] == "*123#"

    @pytest.mark.asyncio
    async def test_execute_hold(self, connected_plugin: SipTerminalPlugin):
        """执行 hold 动作"""
        result = await connected_plugin.execute("hold", ua_id="1001")
        assert result["status"] == "hold"

    @pytest.mark.asyncio
    async def test_execute_unhold(self, connected_plugin: SipTerminalPlugin):
        """执行 unhold 动作"""
        result = await connected_plugin.execute("unhold", ua_id="1001")
        assert result["status"] == "unhold"

    @pytest.mark.asyncio
    async def test_execute_transfer(self, connected_plugin: SipTerminalPlugin):
        """执行 transfer 动作"""
        result = await connected_plugin.execute(
            "transfer", ua_id="1001", target="sip:1003@198.51.100.49"
        )
        assert result["status"] == "transferred"
        assert result["target"] == "sip:1003@198.51.100.49"

    @pytest.mark.asyncio
    async def test_execute_status(self, connected_plugin: SipTerminalPlugin):
        """执行 status 动作"""
        result = await connected_plugin.execute("status", ua_id="1001")
        assert result["registered"] is True

    @pytest.mark.asyncio
    async def test_execute_unknown_action(self, plugin: SipTerminalPlugin):
        """未知动作应抛出 ValueError（不支持的动作）"""
        with pytest.raises(ValueError, match="Unsupported action"):
            await plugin.execute("nonexistent")

    @pytest.mark.asyncio
    async def test_execute_without_client(self, plugin: SipTerminalPlugin):
        """未初始化 client 时执行动作应抛出 RuntimeError（无可用后端）"""
        # 注意：实际行为会先尝试 _try_reconnect_sip_manager，若重连成功则不抛出
        # 此处模拟 SipManager 连接失败的情形
        with patch.object(plugin, '_try_reconnect_sip_manager', new_callable=AsyncMock) as mock_reconnect:
            mock_reconnect.return_value = None
            plugin._client = None
            plugin._udp_client = None
            with pytest.raises(RuntimeError, match="No SIP backend available"):
                await plugin.execute(
                    "register", extension="1001", password="pass", registrar="198.51.100.49"
                )


# ---- 参数验证测试 ----


class TestParamValidation:
    """参数验证测试"""

    @pytest.mark.asyncio
    async def test_register_missing_params(self, connected_plugin: SipTerminalPlugin):
        """register 缺少必需参数（Python 函数签名强制校验）"""
        with pytest.raises(TypeError):
            await connected_plugin.execute("register", extension="1001")

    @pytest.mark.asyncio
    async def test_call_missing_from_ua(self, connected_plugin: SipTerminalPlugin):
        """call 缺少 from_ua"""
        with pytest.raises(TypeError):
            await connected_plugin.execute("call", to_uri="sip:1002@host")

    @pytest.mark.asyncio
    async def test_dtmf_missing_digits(self, connected_plugin: SipTerminalPlugin):
        """dtmf 缺少 digits 时给出可诊断 ValueError，而不是 Python TypeError。"""
        with pytest.raises(ValueError, match="missing required params: digits"):
            await connected_plugin.execute("dtmf", ua_id="1001")

    @pytest.mark.asyncio
    async def test_transfer_missing_target(self, connected_plugin: SipTerminalPlugin):
        """transfer 缺少 target"""
        with pytest.raises(TypeError):
            await connected_plugin.execute("transfer", ua_id="1001")

    @pytest.mark.asyncio
    async def test_hangup_missing_ua_id(self, connected_plugin: SipTerminalPlugin):
        """hangup 缺少 ua_id"""
        with pytest.raises(TypeError):
            await connected_plugin.execute("hangup")


# ---- 便捷方法测试 ----


class TestConvenienceMethods:
    """便捷方法测试"""

    @pytest.mark.asyncio
    async def test_register_and_call(self, connected_plugin: SipTerminalPlugin):
        """register_and_call 应注册并呼叫"""
        result = await connected_plugin.register_and_call(
            from_ext="1001",
            from_password="pass",
            to_ext="1002",
            registrar="198.51.100.49",
        )

        assert "caller" in result
        assert "call" in result
        assert result["caller"]["extension"] == "1001"
        assert result["call"]["status"] == "calling"

    @pytest.mark.asyncio
    async def test_two_party_call(self, connected_plugin: SipTerminalPlugin):
        """two_party_call 应注册双方并建立呼叫"""
        result = await connected_plugin.two_party_call(
            ext_a="1001",
            password_a="pass",
            ext_b="1002",
            password_b="pass",
            registrar="198.51.100.49",
        )

        assert "caller" in result
        assert "callee" in result
        assert "call" in result
        assert result["caller"]["extension"] == "1001"
        assert result["callee"]["extension"] == "1002"

    @pytest.mark.asyncio
    async def test_register_and_call_tracks_terminals(
        self, connected_plugin: SipTerminalPlugin
    ):
        """便捷方法应追踪注册的终端"""
        await connected_plugin.register_and_call(
            "1001", "pass", "1002", "198.51.100.49"
        )
        assert "1001" in connected_plugin._terminals


# ---- 错误处理测试 ----


class TestErrorHandling:
    """错误处理测试"""

    @pytest.mark.asyncio
    async def test_sip_client_error_propagates(
        self, connected_plugin: SipTerminalPlugin
    ):
        """SipClient 错误应传播"""
        connected_plugin._client.make_call = AsyncMock(
            side_effect=RuntimeError("SipManager error: UA 1001 not found")
        )

        # 先注册
        await connected_plugin.execute(
            "register", extension="1001", password="pass", registrar="198.51.100.49"
        )

        with pytest.raises(RuntimeError, match="SipManager error: UA 1001 not found"):
            await connected_plugin.execute(
                "call", from_ua="1001", to_uri="sip:1002@198.51.100.49"
            )

    @pytest.mark.asyncio
    async def test_register_fxs_number_rejected_before_terminal_created(
        self, connected_plugin: SipTerminalPlugin
    ):
        """硬规则：FXS 用户（CSU/TEU/MIU/SIU）注册前被拦截，不调用 SipManager。"""
        connected_plugin._device_db = _FakeNumberDb(fxs_numbers=["485085"])

        with pytest.raises(FxsSipRegistrationError, match="FXS 类型用户"):
            await connected_plugin.execute(
                "register", extension="485085", password="pass", registrar="198.51.100.49"
            )

        connected_plugin._client.create_terminal.assert_not_awaited()
        assert "485085" not in connected_plugin._terminals

    @pytest.mark.asyncio
    async def test_register_fxs_number_allowed_with_documented_exception(
        self, connected_plugin: SipTerminalPlugin
    ):
        """特殊说明的异常测试用例：parameters 登记原因后才允许 FXS 号码注册。"""
        connected_plugin._device_db = _FakeNumberDb(fxs_numbers=["485085"])
        case = SimpleNamespace(
            parameters={"fxs_sip_exception": "异常测试：验证 FXS 账号直接注册被拒"}
        )
        connected_plugin.begin_case()
        connected_plugin.set_case_context(case, {})
        try:
            result = await connected_plugin.execute(
                "register", extension="485085", password="pass", registrar="198.51.100.49"
            )
        finally:
            await connected_plugin.teardown_case()

        assert result["status"] == "registered"
        connected_plugin._client.create_terminal.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_register_fails_closed_when_number_type_unavailable(
        self, connected_plugin: SipTerminalPlugin
    ):
        """无法查询号码类型时按硬规则 fail-closed，不允许未确认的 SIP 注册。"""
        class BrokenDb:
            async def get_number_type(self, number):
                raise RuntimeError("db down")

        connected_plugin._device_db = BrokenDb()

        with pytest.raises(FxsSipRegistrationError, match="无法确认号码"):
            await connected_plugin.execute(
                "register", extension="485085", password="pass", registrar="198.51.100.49"
            )
        connected_plugin._client.create_terminal.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_register_uses_database_password_over_fixed_password(
        self, connected_plugin: SipTerminalPlugin
    ):
        """注册密码以设备库 num_account 为准，覆盖步骤/默认固定密码。"""
        connected_plugin._device_db = _FakeNumberDb(
            credentials={
                "487001": {
                    "fxs_account": "487001",
                    "password": "db-only-16chars",
                }
            }
        )

        result = await connected_plugin.execute(
            "register", extension="487001", password="ExampleSipPass01", registrar="198.51.100.49"
        )

        assert result["status"] == "registered"
        args, kwargs = connected_plugin._client.create_terminal.await_args
        assert args[0] == "487001"
        assert args[1] == "db-only-16chars"
        assert kwargs.get("username") == "487001"

    @pytest.mark.asyncio
    async def test_udp_register_uses_database_password_over_fixed_password(self):
        """UDP 回退路径同样以数据库 num_account 密码为准。"""
        pl = SipTerminalPlugin()
        mock_udp = MagicMock()
        mock_udp.register = AsyncMock(return_value=True)
        pl._udp_client = mock_udp
        pl._device_db = _FakeNumberDb(
            credentials={
                "487002": {
                    "fxs_account": "487002",
                    "password": "db-only-16chars",
                }
            }
        )

        await pl._execute_udp(
            "register",
            extension="487002",
            password="ExampleSipPass01",
            registrar="198.51.100.1:5060",
        )

        mock_udp.register.assert_awaited_once_with(
            "487002", "db-only-16chars", "198.51.100.1:5060"
        )

    @pytest.mark.asyncio
    async def test_register_deduplication(self, connected_plugin: SipTerminalPlugin):
        """重复注册同一终端"""
        result1 = await connected_plugin.execute(
            "register", extension="1001", password="pass", registrar="198.51.100.49"
        )
        assert result1["status"] == "registered"

        result2 = await connected_plugin.execute(
            "register", extension="1001", password="pass", registrar="198.51.100.49"
        )
        assert result2["status"] == "registered"
        # SipTerminalPlugin 本身不做去重，依赖于 SipManager 的校验


# ---- 与 PluginRegistry 集成 ----


class TestPluginRegistryIntegration:
    """与 PluginRegistry 集成测试"""

    @pytest.mark.asyncio
    async def test_plugin_registers_correctly(self):
        """SipTerminalPlugin 可通过注册表正常工作"""
        from app.engine.plugin_registry import get_plugin_registry

        registry = get_plugin_registry()

        plugin = registry.get("SipTerminal")
        assert plugin is not None
        assert plugin.name == "SipTerminal"
        assert "basic_call" in plugin.supported_domains

    @pytest.mark.asyncio
    async def test_plugin_domain_lookup(self):
        """通过功能域查找插件"""
        from app.engine.plugin_registry import get_plugin_registry

        registry = get_plugin_registry()

        # 基本呼叫域
        plugin = registry.get_for_domain("basic_call")
        assert plugin is not None
        assert plugin.name == "SipTerminal"

        # 补充服务域
        plugin = registry.get_for_domain("supplementary")
        assert plugin is not None
        assert plugin.name == "SipTerminal"

        # 中继域
        plugin = registry.get_for_domain("trunk")
        assert plugin is not None
        assert plugin.name == "SipTerminal"


# ---- _execute_udp 回退路径测试 (OCR should-fix #4) ----


class TestExecuteUdpFallback:
    """_execute_udp 回退路径测试 — 覆盖 6 个 action 分支 + 不支持 action"""

    @pytest.fixture
    def udp_plugin(self):
        """使用 SipUdpClient 回退的插件实例"""
        pl = SipTerminalPlugin()
        pl._device_db = _FakeNumberDb()
        pl._client = None  # SipClient 不可用
        mock_udp = MagicMock()
        mock_udp.register = AsyncMock(return_value=True)
        mock_udp.invite = AsyncMock(
            return_value=MagicMock(event="answered", message="OK")
        )
        mock_udp.hangup = AsyncMock(return_value=None)
        mock_udp.answer = AsyncMock(return_value=True)
        mock_udp.dialog = MagicMock(call_id="udp-call-001")
        mock_udp.send_dtmf = AsyncMock(return_value=None)
        pl._udp_client = mock_udp
        return pl

    @pytest.mark.asyncio
    async def test_udp_register(self, udp_plugin):
        """register 通过 UDP 回退"""
        result = await udp_plugin._execute_udp(
            "register",
            extension="7634999",
            password="ExampleSipPass01",
            registrar="198.51.100.1:5060",
        )
        assert result["status"] == "registered"
        assert result["ua_id"] == "7634999"
        udp_plugin._udp_client.register.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_udp_register_blocks_fxs_user(self, udp_plugin):
        """UDP 回退注册同样在发送前拦截 FXS 用户。"""
        udp_plugin._device_db = _FakeNumberDb(fxs_numbers=["485085"])

        with pytest.raises(FxsSipRegistrationError, match="FXS 类型用户"):
            await udp_plugin._execute_udp(
                "register",
                extension="485085",
                password="ExampleSipPass01",
                registrar="198.51.100.1:5060",
            )
        udp_plugin._udp_client.register.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_udp_call(self, udp_plugin):
        """call 通过 UDP 回退"""
        # 先注册以设置 registrar
        await udp_plugin._execute_udp(
            "register",
            extension="7634999",
            password="ExampleSipPass01",
            registrar="198.51.100.1:5060",
        )
        result = await udp_plugin._execute_udp(
            "call",
            from_ua="7634999",
            to_uri="sip:634998@198.51.100.1:5060",
            registrar="198.51.100.1:5060",
        )
        assert result["status"] == "calling"

    @pytest.mark.asyncio
    async def test_udp_hangup(self, udp_plugin):
        """hangup 通过 UDP 回退"""
        result = await udp_plugin._execute_udp("hangup", ua_id="7634999")
        assert result["status"] == "hung_up"
        udp_plugin._udp_client.hangup.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_udp_answer(self, udp_plugin):
        """answer 通过 UDP 回退"""
        result = await udp_plugin._execute_udp(
            "answer", ua_id="7634999", message="INVITE sip:..."
        )
        assert result["status"] == "answered"

    @pytest.mark.asyncio
    async def test_udp_register_forward_raises(self, udp_plugin):
        """register_forward 通过 UDP 回退应抛 NotImplementedError（方案 B）"""
        with pytest.raises(NotImplementedError, match="not supported via SipUdpClient"):
            await udp_plugin._execute_udp(
                "register_forward", ua_id="7634999", target="634998"
            )

    @pytest.mark.asyncio
    async def test_udp_cancel_forward_raises(self, udp_plugin):
        """cancel_forward 通过 UDP 回退应抛 NotImplementedError（方案 B）"""
        with pytest.raises(NotImplementedError, match="not supported via SipUdpClient"):
            await udp_plugin._execute_udp("cancel_forward", ua_id="7634999")

    @pytest.mark.asyncio
    async def test_udp_unsupported_action(self, udp_plugin):
        """不支持的 action 应抛出 NotImplementedError（方案 B）"""
        with pytest.raises(NotImplementedError, match="not supported via SipUdpClient"):
            await udp_plugin._execute_udp("nonexistent_action")

    @pytest.mark.asyncio
    async def test_udp_forward_no_send_dtmf_raises(self):
        """register_forward 始终抛 NotImplementedError（方案 B：不再检查 send_dtmf）"""
        pl = SipTerminalPlugin()
        pl._client = None
        mock_udp = MagicMock(spec=[])
        mock_udp.register = AsyncMock(return_value=True)
        pl._udp_client = mock_udp

        with pytest.raises(NotImplementedError, match="not supported via SipUdpClient"):
            await pl._execute_udp("register_forward", ua_id="7634999", target="634998")


async def test_call_progress_returns_quickly_on_calling_state(connected_plugin):
    import time

    connected_plugin._client.get_signal_events = AsyncMock(
        return_value={"events": [{"state": "calling"}], "dtmf_digits": []}
    )
    started = time.monotonic()
    await connected_plugin._wait_for_call_progress("1001", timeout=2.0)
    assert time.monotonic() - started < 1.0
