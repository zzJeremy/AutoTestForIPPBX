"""
步骤解析器测试。

测试 register/call/dtmf/forward 参数构建、缺 callee 抛 ValueError、
inject web/ssh 参数等语义。
"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app.engine.executor import TestContext, TestExecutor
from app.engine.step_resolver import (
    ACTION_PLUGIN_MAP,
    StepResolutionError,
    StepResolver,
    build_default_chain,
)
from app.models.test_case import Module, TestCase, YesNo


class MockRegistry:
    """带 SipTerminal 的最小注册表"""

    def __init__(self):
        self._plugins = {"SipTerminal": MagicMock()}

    def get(self, name):
        return self._plugins.get(name)

    def register(self, plugin):
        if plugin:
            self._plugins[plugin.name] = plugin

    def get_for_domain(self, domain):
        return None


@pytest.fixture
def mock_registry():
    return MockRegistry()


@pytest.fixture
def mock_context():
    repos = MagicMock()
    repos.test_result.create = MagicMock(
        return_value=MagicMock(id=1, status="passed", step_name=None)
    )
    from app.models.test_execution import TestExecution
    execution = TestExecution(id=1, batch_id="batch-1", total_cases=1)
    return TestContext(execution=execution, repos=repos)


@pytest.fixture
def test_case():
    """基础 test_case 用于步骤参数测试"""
    return TestCase(
        id=1,
        case_id="TC-001",
        case_name="测试用例",
        module=Module.BASIC_CALL,
        test_steps=None,
        caller_number="633001",
        callee_number="633002",
        verify_method=None,
        verify_points=None,
        timeout_sec=30,
        retry_count=1,
        is_concurrent=YesNo.NO,
        need_capture=YesNo.NO,
        steps=None,
        parameters=None,
        domain=None,





    )
    """测试 ACTION_PLUGIN_MAP 完整性"""

    def test_all_expected_actions_present(self):
        """检查所有预期的 action 都在映射中"""
        expected_actions = {
            "register", "unregister", "off_hook", "call", "answer", "hangup",
            "dtmf", "forward", "register_forward", "cancel_forward",
            "feature_code", "send_feature_code", "hold", "unhold", "transfer",
            "wait", "ssh", "web", "verify", "alarm", "restore", "disconnect",
            "expect_timeout", "expect_4xx", "expect_busy", "cancel", "expect_status",
        }
        present = set(ACTION_PLUGIN_MAP.keys())
        missing = expected_actions - present
        assert not missing, f"Missing actions in ACTION_PLUGIN_MAP: {missing}"

    def test_map_values_are_tuples(self):
        """检查映射值都是 (plugin_name, action_name) 元组"""
        for action, val in ACTION_PLUGIN_MAP.items():
            assert isinstance(val, tuple), f"Action {action}: value should be tuple, got {type(val)}"
            assert len(val) == 2, f"Action {action}: tuple should have 2 elements"
            assert isinstance(val[0], str), f"Action {action}: first element should be str plugin name"
            assert isinstance(val[1], str), f"Action {action}: second element should be str action name"


class TestStepResolver:
    """测试 StepResolver.resolve_steps 和 StepResolver.build_step_params"""

    def test_resolve_steps_with_test_steps(self, mock_registry, mock_context, test_case):
        """测试 test_steps 文本解析"""
        resolver = StepResolver()
        test_case.test_steps = "1.主叫633001摘机;2.拨号633002;3.被叫应答;"

        steps = resolver.resolve_steps(test_case)
        assert len(steps) > 0
        first_step = steps[0]
        assert first_step["plugin"] in ("SipTerminal", "builtin")
        assert first_step["action"] in ("register", "call", "off_hook")

    def test_resolve_steps_with_unnumbered_test_steps(self, mock_registry, mock_context, test_case):
        """生产路径直接支持未编号分句，不再静默跳过。"""
        resolver = StepResolver()
        test_case.test_steps = "主叫摘机;拨号633002;被叫应答;"

        steps = resolver.resolve_steps(test_case)

        assert [step["action"] for step in steps] == ["off_hook", "call", "answer"]
        assert steps[1]["params"]["to_uri"].startswith("sip:633002@")

    @pytest.mark.parametrize(
        "text, expected_action",
        [
            ("web:登录(url=http://198.51.100.8,user=admin,pwd=1)", "pbx_login"),
            ("web:添加号码(号码=633001)", "pbx_add_number"),
            ("web:自定义动作(page=号码配置)", "pbx_call_page_method"),
        ],
    )
    def test_resolve_web_sub_is_not_silently_skipped(
        self, mock_registry, mock_context, test_case, text, expected_action
    ):
        resolver = StepResolver()
        test_case.test_steps = text

        steps = resolver.resolve_steps(test_case)

        assert len(steps) == 1
        assert steps[0]["plugin"] == "PBXWeb"
        assert steps[0]["action"] == expected_action
        assert steps[0]["params"]["sub_action"]

    def test_build_web_sub_uses_case_device_and_plugin_param_names(
        self, mock_registry, mock_context, test_case
    ):
        """通用页面调用补齐用例级设备，并把 page 归一化为 page_name。"""
        resolver = StepResolver()
        step = MagicMock(
            action="web_sub",
            params={"sub_action": "自定义操作", "page": "AlarmLogPage", "method": "query"},
        )
        device_config = {"device_id": 7, "ip_address": "192.0.2.7"}

        params = resolver.build_step_params(step, test_case, device_config)

        assert params["device_id"] == 7
        assert params["page_name"] == "AlarmLogPage"
        assert "page" not in params
        assert params["method"] == "query"
        assert params["params"] == {}

    def test_build_web_login_uses_case_device_credentials_context(
        self, mock_registry, mock_context, test_case
    ):
        """pbx_login 使用用例级设备 URL，并透传完整设备配置解析凭据。"""
        resolver = StepResolver()
        step = MagicMock(action="web_sub", params={"sub_action": "登录"})
        device_config = {
            "device_id": 7,
            "ip_address": "192.0.2.7",
            "web_url": "http://192.0.2.7",
            "web_user": "device-admin",
            "web_password": "device-pass",
        }

        params = resolver.build_step_params(step, test_case, device_config)

        assert params["device_id"] == 7
        assert params["url"] == "http://192.0.2.7"
        assert params["device_config"] is device_config

    def test_build_ssh_uses_case_device_host_and_preserves_command(
        self, mock_registry, mock_context, test_case
    ):
        """SSH host 取用例级设备，命令保持步骤显式值。"""
        resolver = StepResolver()
        step = MagicMock(action="ssh", params={"command": "show version"})

        params = resolver.build_step_params(
            step, test_case, {"ssh_host": "192.0.2.8", "ip_address": "192.0.2.9"}
        )

        assert params == {"command": "show version", "host": "192.0.2.8"}

    def test_resolve_pbx_observation_steps_are_not_executed(
        self, mock_registry, mock_context, test_case
    ):
        """实机失败描述回归：观察句显式 SKIPPED，不得进入插件空参数调用。"""
        resolver = StepResolver()
        test_case.test_steps = (
            "1.在web的其他页面时候，验证告警在任何页面是否有提示;"
            "2.使用WEB维护网页替换提示音，观察是否替换正常，拨打相应业务是否能听到新的提示音;"
            "3.系统运行过程中，是否可以自动生成管理员登录配置等操作日志;"
        )

        steps, report = resolver.resolve_steps_reported(test_case, {"device_id": 1})

        assert steps == []
        assert [item["index"] for item in report["skipped"]] == [1, 2, 3]
        assert all(item["action"] == "skipped" for item in report["skipped"])

    async def test_missing_ugweb_fails_explicitly_instead_of_skipping(
        self, mock_registry, mock_context, test_case
    ):
        registry = MagicMock()
        registry.get.side_effect = lambda name: MagicMock() if name == "WebPage" else None
        executor = TestExecutor.__new__(TestExecutor)
        executor.registry = registry

        with pytest.raises(ValueError, match="Plugin not found: PBXWeb"):
            await executor._run_plugin_step(
                "web_step", "PBXWeb", "pbx_login", {}, test_case, mock_context, MagicMock()
            )

    def test_resolve_steps_with_json_steps(self, mock_registry, mock_context, test_case):
        """测试 JSON steps 回退"""
        resolver = StepResolver()
        test_case.steps = [
            {
                "name": "register",
                "plugin": "SipTerminal",
                "action": "register",
                "params": {"extension": "633001", "password": "1234"},
            }
        ]

        steps = resolver.resolve_steps(test_case)
        assert len(steps) == 1
        assert steps[0]["action"] == "register"

    def test_build_step_params_register(self, mock_registry, mock_context, test_case):
        """测试 register 动作参数构建"""
        resolver = StepResolver()

        step = MagicMock()
        step.action = "register"
        step.params = {"number": "633001"}

        params = resolver.build_step_params(step, test_case)
        assert params.get("extension") == "633001"
        assert "password" in params

    def test_register_callee_extension_uses_peer_device(self, mock_registry, mock_context, test_case):
        """跨机对呼：被叫分机的 register 步骤注册到对端设备（registrar/密码取 callee_device）"""
        resolver = StepResolver()
        device_config = {
            "sip_registrar": "192.0.2.10:5060",
            "sip_password": "caller-pass",
            "callee_device": {
                "sip_registrar": "192.0.2.20:5060",
                "sip_password": "callee-pass",
            },
        }
        step = MagicMock()
        step.action = "register"
        step.params = {}

        caller = resolver.build_step_params(step, test_case, device_config)
        assert caller["registrar"] == "192.0.2.10:5060"
        assert caller["password"] == "caller-pass"

        callee_step = MagicMock()
        callee_step.action = "register"
        callee_step.params = {"number": "633002"}
        callee = resolver.build_step_params(callee_step, test_case, device_config)
        assert callee["extension"] == "633002"
        assert callee["registrar"] == "192.0.2.20:5060"
        assert callee["password"] == "callee-pass"

        # 步骤显式 registrar 始终优先
        explicit_step = MagicMock()
        explicit_step.action = "register"
        explicit_step.params = {"number": "633002", "registrar": "example.com:5060"}
        explicit = resolver.build_step_params(explicit_step, test_case, device_config)
        assert explicit["registrar"] == "example.com:5060"

    def test_register_caller_extension_stays_on_caller_device(self, mock_registry, mock_context, test_case):
        """本机对呼（无 callee_device）：注册行为与历史一致"""
        resolver = StepResolver()
        device_config = {"sip_registrar": "192.0.2.10:5060", "sip_password": "same-pass"}
        step = MagicMock()
        step.action = "register"
        step.params = {"number": "633002"}

        params = resolver.build_step_params(step, test_case, device_config)
        assert params["registrar"] == "192.0.2.10:5060"
        assert params["password"] == "same-pass"

    def test_call_to_uri_defaults_to_caller_domain(self, mock_registry, mock_context, test_case):
        """跨机对呼：INVITE Request-URI 默认仍是主叫侧域（走主叫设备出局路由）"""
        resolver = StepResolver()
        device_config = {
            "sip_registrar": "192.0.2.10:5060",
            "callee_device": {"sip_registrar": "192.0.2.20:5060"},
        }
        step = MagicMock()
        step.action = "call"
        step.params = {}

        params = resolver.build_step_params(step, test_case, device_config)
        assert params["to_uri"] == "sip:633002@192.0.2.10:5060"

    def test_call_to_uri_callee_registrar_override(self, mock_registry, mock_context, test_case):
        """parameters.callee_registrar 显式指定对端域（直连对接场景）"""
        resolver = StepResolver()
        test_case.parameters = {"callee_registrar": "192.0.2.20:5060"}
        device_config = {
            "sip_registrar": "192.0.2.10:5060",
            "callee_device": {"sip_registrar": "192.0.2.20:5060"},
        }
        step = MagicMock()
        step.action = "call"
        step.params = {}

        params = resolver.build_step_params(step, test_case, device_config)
        assert params["to_uri"] == "sip:633002@192.0.2.20:5060"

    def test_build_step_params_register_with_number_key(self, mock_registry, mock_context, test_case):
        """测试 register 步骤 number->extension 映射"""
        resolver = StepResolver()
        step = MagicMock()
        step.action = "register"
        step.params = {"number": "633001"}

        params = resolver.build_step_params(step, test_case)
        assert params.get("extension") == "633001"

    def test_build_step_params_call_missing_callee_raises(self, mock_registry, mock_context, test_case):
        """测试 call 步骤缺少被叫号码抛 ValueError"""
        resolver = StepResolver()
        test_case.callee_number = None

        step = MagicMock()
        step.action = "call"
        step.params = {"from_ua": "633001"}

        with pytest.raises(ValueError, match="缺少被叫号码"):
            resolver.build_step_params(step, test_case)

    def test_build_step_params_call_with_callee(self, mock_registry, mock_context, test_case):
        """测试 call 步骤有 callee 参数"""
        resolver = StepResolver()
        test_case.callee_number = "633002"

        step = MagicMock()
        step.action = "call"
        step.params = {"callee": "633002"}

        params = resolver.build_step_params(step, test_case)
        assert "sip:633002@" in params.get("to_uri", "")

    def test_build_step_params_uses_device_registrar(self, mock_registry, mock_context, test_case):
        resolver = StepResolver()
        device_config = {"sip_registrar": "192.0.2.10:5070", "sip_password": "device-pass"}
        settings = SimpleNamespace(sip_registrar="global.invalid:5060", sip_password="")

        register_step = MagicMock(action="register", params={"number": "633001"})
        call_step = MagicMock(action="call", params={"callee": "633002"}, description="拨号633002")

        with patch("app.config.get_settings", return_value=settings):
            register_params = resolver.build_step_params(register_step, test_case, device_config)
            call_params = resolver.build_step_params(call_step, test_case, device_config)

        assert register_params["registrar"] == "192.0.2.10:5070"
        assert call_params["to_uri"] == "sip:633002@192.0.2.10:5070"

    def test_build_step_params_preserves_explicit_step_registrar(
        self, mock_registry, mock_context, test_case
    ):
        resolver = StepResolver()
        device_config = {"sip_registrar": "192.0.2.10:5070", "sip_password": "device-pass"}
        settings = SimpleNamespace(sip_registrar="global.invalid:5060", sip_password="")
        step = MagicMock(
            action="call",
            params={"callee": "633002", "registrar": "192.0.2.20:5090"},
            description="拨号633002",
        )

        with patch("app.config.get_settings", return_value=settings):
            params = resolver.build_step_params(step, test_case, device_config)

        assert params["to_uri"] == "sip:633002@192.0.2.20:5090"

    def test_build_step_params_blocks_unexpected_self_call(self, mock_registry, mock_context, test_case):
        resolver = StepResolver()
        test_case.callee_number = "633001"

        step = MagicMock()
        step.action = "call"
        step.description = "拨号633001"
        step.params = {}

        with pytest.raises(ValueError, match="意外自呼叫"):
            resolver.build_step_params(step, test_case)

    def test_build_step_params_allows_explicit_self_call_opt_in(self, mock_registry, mock_context, test_case):
        resolver = StepResolver()
        test_case.callee_number = "633001"

        step = MagicMock()
        step.action = "call"
        step.description = "显式自呼叫测试"
        step.params = {"allow_self_call": True}

        params = resolver.build_step_params(step, test_case)

        assert params["from_ua"] == "633001"
        assert params["to_uri"].startswith("sip:633001@")
        assert "allow_self_call" not in params

    def test_case_parameters_can_opt_in_to_self_call(self, mock_registry, mock_context, test_case):
        resolver = StepResolver()
        test_case.callee_number = "633001"
        test_case.parameters = {"allow_self_call": True}

        step = MagicMock()
        step.action = "call"
        step.description = "显式自呼叫测试"
        step.params = {}

        params = resolver.build_step_params(step, test_case)
        assert params["from_ua"] == "633001"
        assert params["to_uri"].startswith("sip:633001@")

    def test_build_step_params_resolves_target_role_a(self, mock_registry, mock_context, test_case):
        """第三方 C 呼叫 A，步骤只给 C 号码时用用例主叫号码解析 A。"""
        resolver = StepResolver()

        step = MagicMock()
        step.action = "call"
        step.description = "非白名单C(489999)呼叫A被拒"
        step.params = {"from_ua": "489999", "callee_role": "A"}

        params = resolver.build_step_params(step, test_case)

        assert params["from_ua"] == "489999"
        assert params["to_uri"].startswith("sip:633001@")
        assert "callee_role" not in params

    def test_build_step_params_preserves_explicit_empty_from_ua_for_inbound_call(
        self, mock_registry, mock_context, test_case
    ):
        resolver = StepResolver()
        test_case.caller_number = "481000"
        test_case.callee_number = "9633888"

        step = MagicMock()
        step.action = "call"
        step.description = "外部经FXO入局呼叫(481000)"
        step.params = {"from_ua": "", "callee": "481000"}

        params = resolver.build_step_params(step, test_case)

        assert params["from_ua"] == ""
        assert params["to_uri"].startswith("sip:481000@")

    def test_resolve_steps_does_not_fall_back_after_blocking_self_call(
        self, mock_registry, mock_context, test_case
    ):
        resolver = StepResolver()
        test_case.test_steps = "1.拨号633001;"

        with pytest.raises(ValueError, match="意外自呼叫"):
            resolver.resolve_steps(test_case)

    def test_resolve_steps_blocks_self_call_in_json_steps(self, mock_registry, mock_context, test_case):
        resolver = StepResolver()
        test_case.test_steps = None
        test_case.steps = [{
            "name": "self_call",
            "action": "call",
            "params": {"from_ua": "633001", "to_uri": "sip:633001@198.51.100.1"},
        }]

        with pytest.raises(ValueError, match="意外自呼叫"):
            resolver.resolve_steps(test_case)

    def test_default_chain_blocks_unexpected_self_call(self, mock_registry, mock_context, test_case):
        test_case.callee_number = "633001"

        with pytest.raises(ValueError, match="意外自呼叫"):
            build_default_chain("basic_call", test_case, "198.51.100.1")

    def test_default_chain_allows_explicit_self_call_opt_in(self, mock_registry, mock_context, test_case):
        test_case.callee_number = "633001"
        test_case.parameters = {"allow_self_call": True}

        chain = build_default_chain("basic_call", test_case, "198.51.100.1")

        assert chain
        make_call = next(params for _, action, params in chain if action == "call")
        assert make_call(test_case)["from_ua"] == "633001"

    def test_build_step_params_feature_code_query_number(self, mock_registry, mock_context, test_case):
        resolver = StepResolver()
        step = MagicMock()
        step.action = "feature_code"
        step.params = {"number": "633001", "feature_code": "number_query"}

        params = resolver.build_step_params(step, test_case)

        assert params["ua_id"] == "633001"
        assert params["code"] == "*7788#"
        assert "feature_code" not in params
        assert "number" not in params

    def test_build_step_params_feature_code_cancel_all(self, mock_registry, mock_context, test_case):
        resolver = StepResolver()
        test_case.parameters = {"supplementary_password": "1234"}
        step = MagicMock()
        step.action = "feature_code"
        step.params = {"feature_code": "cancel_all_supplementary"}

        params = resolver.build_step_params(step, test_case)

        assert params["ua_id"] == "633001"
        assert params["code"] == "#22*1234#"

    def test_build_step_params_dtmf_digits_mapping(self, mock_registry, mock_context, test_case):
        """测试 dtmf 动作 digits 映射"""
        resolver = StepResolver()
        step = MagicMock()
        step.action = "dtmf"
        step.params = {"dtmf": "1234"}

        params = resolver.build_step_params(step, test_case)
        assert params.get("digits") == "1234"
        assert "dtmf" not in params or params.get("dtmf") is None

    def test_inject_missing_params_web(self, mock_registry, mock_context, test_case):
        """测试 WebPage navigate 参数注入"""
        resolver = StepResolver()

        params = {"action": "navigate"}
        launch_results = [{"page_id": "page-123"}]
        result = resolver.inject_missing_params("WebPage", "navigate", params, mock_context, launch_results)
        assert result.get("page_id") == "page-123"

        with patch("app.config.get_settings") as mock_get_settings:
            mock_settings = MagicMock()
            mock_settings.ippbx_web_url = "http://example.com"
            mock_get_settings.return_value = mock_settings
            params2 = {"action": "navigate"}
            result2 = resolver.inject_missing_params("WebPage", "navigate", params2, mock_context, [])
            assert result2.get("url") == "http://example.com"

        params3 = {"page_id": ""}
        result3 = resolver.inject_missing_params(
            "WebPage", "navigate", params3, mock_context,
            [{"page_id": ""}, {"page_id": "page-valid"}],
        )
        assert result3["page_id"] == "page-valid"

    def test_inject_missing_params_ssh(self, mock_registry, mock_context, test_case):
        """测试 SshPlugin execute 参数注入"""
        resolver = StepResolver()

        params = {"action": "execute"}
        result = resolver.inject_missing_params("SshPlugin", "execute", params, mock_context, [])
        assert "host" in result

        mock_context.device_config = {"ssh_host": "198.51.100.49"}
        params2 = {"action": "execute"}
        result2 = resolver.inject_missing_params("SshPlugin", "execute", params2, mock_context, [])
        assert result2.get("host") == "198.51.100.49"

    def test_inject_missing_params_ugweb(self, mock_registry, mock_context, test_case):
        """测试 PBXWeb pbx_login 参数注入"""
        resolver = StepResolver()

        params = {"action": "pbx_login"}
        result = resolver.inject_missing_params("PBXWeb", "pbx_login", params, mock_context, [])
        assert "device_id" in result or "url" in result

    def test_inject_missing_params_ugweb_generic_method(
        self, mock_registry, mock_context, test_case
    ):
        """通用 PBXWeb 调用补 device_id/空 params，但不猜测 page_name/method。"""
        resolver = StepResolver()
        mock_context.device_config = {"device_id": 7, "ip_address": "192.0.2.7"}
        params = {"page_name": "AlarmLogPage", "method": "query"}

        result = resolver.inject_missing_params(
            "PBXWeb", "pbx_call_page_method", params, mock_context, []
        )

        assert result is params
        assert result["device_id"] == 7
        assert result["params"] == {}
        assert result["page_name"] == "AlarmLogPage"
        assert result["method"] == "query"

    @pytest.mark.parametrize(
        "description",
        [
            "CSU1主用时，查看IP，是否由②④⑥工作。做主备切换，查看网管网、局域网、IMS专网是否正常连接，网络不受影响。查看IP，是否由①③⑤工作",
            "通过网管设定设备运行时间，比当前运行时间滞后/超前x分钟、x小时、x天、x年",
            "系统通过网管配置各类数据，用户数据、组网数据等，配置SIU数据、配置TEU数据，系统和IMS连接正常",
            "断开网管连接，重复",
            "断开网管连接，重复",
            "断开网管连接，重复",
            "选择合法文件，上传过程中短暂断开维护网管与设备的连接后恢复，记录程序处理",
            "WAN、LAN、WEB",
            "网管释放方式设置为主叫控制释放方式",
            "网管释放方式设置为被叫控制释放方式",
            "网管释放方式设置为互不控制释放方式",
        ],
    )
    def test_r2_web_descriptions_without_navigation_are_skipped(
        self, mock_registry, mock_context, test_case, description
    ):
        """R2 的 11 条网管描述不是导航动作，即使有设备 URL 也不能假执行。"""
        resolver = StepResolver()
        test_case.test_steps = f"1.{description};"

        steps, report = resolver.resolve_steps_reported(
            test_case, {"web_url": "http://192.0.2.7"}
        )

        assert steps == []
        assert len(report["skipped"]) == 1
        assert report["skipped"][0]["action"] == "skipped"
        assert "没有明确导航动作" in report["skipped"][0]["reason"]

    def test_explicit_web_navigation_uses_case_device_url_without_prior_launch(
        self, mock_registry, mock_context, test_case
    ):
        resolver = StepResolver()
        test_case.test_steps = "1.打开浏览器访问网管地址;"

        steps, report = resolver.resolve_steps_reported(
            test_case, {"web_url": "http://192.0.2.7"}
        )

        assert report["skipped"] == []
        assert steps[0]["plugin"] == "WebPage"
        assert steps[0]["action"] == "navigate"
        assert steps[0]["params"]["url"] == "http://192.0.2.7"
        assert "page_id" not in steps[0]["params"]

    def test_explicit_web_navigation_uses_case_precondition_url(
        self, mock_registry, mock_context, test_case
    ):
        resolver = StepResolver()
        test_case.test_steps = "1.打开浏览器访问网管地址;"
        test_case.precondition = "网管地址 http://192.0.2.9，网络可达"
        settings = SimpleNamespace(
            step_unknown_action_policy="lenient",
            sip_registrar="",
            ippbx_web_url="",
            ippbx_mysql_host="",
        )

        with patch("app.config.get_settings", return_value=settings):
            steps, report = resolver.resolve_steps_reported(test_case, {})

        assert report["skipped"] == []
        assert steps[0]["params"]["url"] == "http://192.0.2.9"

    def test_explicit_web_navigation_without_any_url_is_skipped(
        self, mock_registry, mock_context, test_case
    ):
        resolver = StepResolver()
        test_case.test_steps = "1.打开浏览器访问网管地址;"
        settings = SimpleNamespace(
            step_unknown_action_policy="lenient",
            sip_registrar="",
            ippbx_web_url="",
            ippbx_mysql_host="",
        )

        with patch("app.config.get_settings", return_value=settings):
            steps, report = resolver.resolve_steps_reported(test_case, {})

        assert steps == []
        assert "没有步骤 URL" in report["skipped"][0]["reason"]

    @pytest.mark.parametrize(
        "description",
        [
            "系统运行过程中，进行各种登录、退出、修改配置等操作，操作记录条数是否准确，列表显示内容是否完整包含序号、操作时间、所用IP、操作内容",
            "用户名、密码的首位输入1个或多个空格，观察执行结果为登录失败还是自动左对齐",
            "删除其他用户组，该用户组下的成员登录是否不具备任何权限",
            "设置不允许SSH访问，是否不允许SSH访问",
            "用命令行登录，删除数据库的某一个表，点击恢复出厂设置是否重新建立该表",
        ],
    )
    def test_r2_ssh_descriptions_without_safe_command_are_skipped(
        self, mock_registry, mock_context, test_case, description
    ):
        """R2 的 5 条 SSH 描述无法安全提取只读命令，显式 SKIPPED。"""
        resolver = StepResolver()
        test_case.test_steps = f"1.{description};"

        steps, report = resolver.resolve_steps_reported(
            test_case, {"ssh_host": "192.0.2.8"}
        )

        assert steps == []
        assert len(report["skipped"]) == 1
        assert "安全的只读命令" in report["skipped"][0]["reason"]

    def test_ssh_read_only_intent_is_extracted_and_host_is_injected(
        self, mock_registry, mock_context, test_case
    ):
        resolver = StepResolver()
        test_case.test_steps = "1.SSH登录查询当前E1告警状态;"

        steps, report = resolver.resolve_steps_reported(
            test_case, {"ssh_host": "192.0.2.8"}
        )

        assert report["skipped"] == []
        assert steps[0]["plugin"] == "SshPlugin"
        assert steps[0]["params"] == {
            "command": "show alarms",
            "host": "192.0.2.8",
        }

    def test_explicit_unsafe_ssh_command_is_skipped(
        self, mock_registry, mock_context, test_case
    ):
        resolver = StepResolver()
        test_case.test_steps = "1.SSH: reboot;"

        steps, report = resolver.resolve_steps_reported(
            test_case, {"ssh_host": "192.0.2.8"}
        )

        assert steps == []
        assert "安全的只读命令" in report["skipped"][0]["reason"]

    @pytest.mark.parametrize(
        "description",
        [
            "SIU支持DTMF、FSK来电显示协议",
            "主叫为PBX用户，被叫为对接PEERGW/ALTPBX的PSTN用户：（DTMF方式、FSK方式、超级用户、不显号）",
        ],
    )
    def test_r2_dtmf_protocol_descriptions_without_digits_are_skipped(
        self, mock_registry, mock_context, test_case, description
    ):
        resolver = StepResolver()
        test_case.test_steps = f"1.{description};"

        steps, report = resolver.resolve_steps_reported(test_case)

        assert steps == []
        assert len(report["skipped"]) == 1
        assert "没有可发送的 digits" in report["skipped"][0]["reason"]

    def test_dtmf_digits_are_extracted_from_step_description(
        self, mock_registry, mock_context, test_case
    ):
        resolver = StepResolver()
        test_case.test_steps = "1.发送DTMF 1234;"

        steps, report = resolver.resolve_steps_reported(test_case)

        assert report["skipped"] == []
        assert steps[0]["plugin"] == "SipTerminal"
        assert steps[0]["action"] == "dtmf"
        assert steps[0]["params"]["digits"] == "1234"

    def test_build_step_params_dtmf_extracts_description_for_structured_steps(
        self, mock_registry, mock_context, test_case
    ):
        resolver = StepResolver()
        step = MagicMock(action="dtmf", params={}, description="发送DTMF：*123#")

        params = resolver.build_step_params(step, test_case)

        assert params["digits"] == "*123#"

    def test_build_step_params_forward_target_extraction(self, mock_registry, mock_context, test_case):
        """测试 forward/register_forward 动作 target 提取"""
        resolver = StepResolver()
        test_case.caller_number = "633001"

        step = MagicMock()
        step.action = "forward"
        step.description = "前转至634998"
        step.params = {}

        params = resolver.build_step_params(step, test_case)
        assert params.get("target") == "634998"

    def test_build_step_params_transfer_target_extraction(self, mock_registry, mock_context, test_case):
        """测试 transfer 动作 target 提取"""
        resolver = StepResolver()
        test_case.caller_number = "633001"

        step = MagicMock()
        step.action = "transfer"
        step.description = "转接至634998"
        step.params = {}

        params = resolver.build_step_params(step, test_case)
        assert params.get("target") == "634998"

    def test_build_step_params_expect_actions_noop(self, mock_registry, mock_context, test_case):
        """测试 expect_* 动作参数构建无特殊参数"""
        resolver = StepResolver()
        step = MagicMock()
        step.action = "expect_timeout"
        step.params = {}

        params = resolver.build_step_params(step, test_case)
        assert isinstance(params, dict)

# ---------------------------------------------------------------------------
# P1 解析显式化：resolve_steps_reported 丢弃步骤报告与 strict 策略
# ---------------------------------------------------------------------------

class TestResolveStepsReported:
    """unknown 动作步骤不再静默丢弃：进入报告，strict 策略下拒绝执行"""

    @staticmethod
    def _case(test_steps=None, steps=None):
        return TestCase(
            id=1,
            case_id="TC-UNK-1",
            case_name="未知步骤显式化",
            module=Module.BASIC_CALL,
            test_steps=test_steps,
            caller_number="633001",
            callee_number="633002",
            verify_method=None,
            timeout_sec=30,
            retry_count=1,
            is_concurrent=YesNo.NO,
            need_capture=YesNo.NO,
            steps=steps,
            parameters=None,
        )

    def test_lenient_reports_dropped_without_raising(self, monkeypatch):
        monkeypatch.setattr(
            "app.config.get_settings",
            lambda: SimpleNamespace(step_unknown_action_policy="lenient", sip_registrar=""),
        )
        resolver = StepResolver()
        case = self._case(test_steps="1.拨号633002;\n2.通过会议功能召集A/B/C多方会议;")

        steps, report = resolver.resolve_steps_reported(case)

        assert len(steps) == 1
        assert steps[0]["action"] == "call"
        assert [d["index"] for d in report["dropped"]] == [2]
        assert report["dropped"][0]["action"] == "unknown"
        assert "会议" in report["dropped"][0]["description"]

    def test_resolve_steps_compat_returns_same_steps(self, monkeypatch):
        monkeypatch.setattr(
            "app.config.get_settings",
            lambda: SimpleNamespace(step_unknown_action_policy="lenient", sip_registrar=""),
        )
        resolver = StepResolver()
        case = self._case(test_steps="1.拨号633002;\n2.通过会议功能召集A/B/C多方会议;")

        steps, report = resolver.resolve_steps_reported(case)
        assert resolver.resolve_steps(case) == steps

    def test_strict_policy_raises_with_actionable_message(self, monkeypatch):
        monkeypatch.setattr(
            "app.config.get_settings",
            lambda: SimpleNamespace(step_unknown_action_policy="strict", sip_registrar=""),
        )
        resolver = StepResolver()
        case = self._case(test_steps="1.拨号633002;\n2.通过会议功能召集A/B/C多方会议;")

        with pytest.raises(StepResolutionError) as exc_info:
            resolver.resolve_steps_reported(case)
        message = str(exc_info.value)
        assert "TC-UNK-1" in message
        assert "步骤2" in message
        assert "IPPBX_STEP_UNKNOWN_ACTION_POLICY" in message

    def test_json_fallback_has_empty_report(self, monkeypatch):
        monkeypatch.setattr(
            "app.config.get_settings",
            lambda: SimpleNamespace(step_unknown_action_policy="strict", sip_registrar=""),
        )
        resolver = StepResolver()
        case = self._case(steps=[{
            "name": "call",
            "action": "call",
            "params": {"from_ua": "633001", "to_uri": "sip:633002@198.51.100.6"},
        }])

        steps, report = resolver.resolve_steps_reported(case)

        assert steps == case.steps
        assert report["dropped"] == []

    def test_no_steps_returns_empty_with_report(self):
        resolver = StepResolver()
        steps, report = resolver.resolve_steps_reported(self._case())
        assert steps == []
        assert report["dropped"] == []


# ---------------------------------------------------------------------------
# 改进点2 集成：structured-v1 解析（优先级 0）+ build_step_params 补参复用
# ---------------------------------------------------------------------------

class TestStructuredStepsIntegration:
    """steps 为 structured-v1 dict 时的解析、校验与补参"""

    @staticmethod
    def _case(steps=None, test_steps=None, parameters=None):
        return TestCase(
            id=1,
            case_id="TC-STRUCT-1",
            case_name="结构化步骤",
            module=Module.BASIC_CALL,
            test_steps=test_steps,
            caller_number="633001",
            callee_number="633002",
            verify_method=None,
            timeout_sec=30,
            retry_count=1,
            is_concurrent=YesNo.NO,
            need_capture=YesNo.NO,
            steps=steps,
            parameters=parameters,
        )

    def test_structured_takes_priority_and_enriches_params(self):
        resolver = StepResolver()
        case = self._case(steps={
            "format": "structured-v1",
            "steps": [
                {"name": "dial", "action": "call", "params": {"callee": "633002"}},
                {"name": "wait", "action": "wait", "params": {"duration": 3}},
            ],
        })

        steps, report = resolver.resolve_steps_reported(case, {})

        assert report["source"] == "structured-v1"
        assert report["dropped"] == []
        assert [s["action"] for s in steps] == ["call", "wait"]
        assert steps[0]["plugin"] == "SipTerminal"
        assert steps[0]["params"]["to_uri"].startswith("sip:633002@")
        assert steps[0]["params"]["from_ua"] == "633001"

    def test_structured_parameters_seed_initial_variables(self):
        resolver = StepResolver()
        case = self._case(
            parameters={"callee": "489998"},
            steps={"format": "structured-v1", "steps": [
                {"name": "dial", "action": "call", "params": {"callee": "${callee}"}},
            ]},
        )

        steps, _report = resolver.resolve_steps_reported(case, {})
        assert steps[0]["params"]["to_uri"].startswith("sip:489998@")

    def test_structured_invalid_action_raises_step_resolution_error(self):
        resolver = StepResolver()
        case = self._case(steps={
            "format": "structured-v1",
            "steps": [{"name": "bad", "action": "teleport"}],
        })

        with pytest.raises(StepResolutionError, match="structured-v1 步骤校验失败"):
            resolver.resolve_steps_reported(case)

    def test_structured_capture_key_passthrough(self):
        resolver = StepResolver()
        case = self._case(steps={
            "format": "structured-v1",
            "steps": [{
                "name": "dial", "action": "call",
                "params": {"callee": "633002"},
                "capture": {"code": "result.status"},
            }],
        })

        steps, _report = resolver.resolve_steps_reported(case, {})
        assert steps[0]["capture"] == {"code": "result.status"}

    def test_structured_web_sub_uses_case_device_config(self):
        resolver = StepResolver()
        case = self._case(steps={
            "format": "structured-v1", "steps": [{
                "name": "login", "action": "web_sub",
                "params": {"sub_action": "登录"},
            }],
        })
        device_config = {
            "device_id": 7,
            "web_url": "http://192.0.2.7",
            "web_user": "device-admin",
        }

        steps, _report = resolver.resolve_steps_reported(case, device_config)

        assert steps[0]["action"] == "pbx_login"
        assert steps[0]["params"]["device_id"] == 7
        assert steps[0]["params"]["url"] == "http://192.0.2.7"
        assert steps[0]["params"]["device_config"] is device_config

    def test_structured_missing_plugin_params_are_reported_as_skipped(self):
        resolver = StepResolver()
        case = self._case(steps={
            "format": "structured-v1",
            "steps": [
                {
                    "name": "ssh_login",
                    "action": "ssh",
                    "description": "SSH登录管理账号",
                    "params": {},
                },
                {
                    "name": "dtmf_protocol",
                    "action": "dtmf",
                    "description": "SIU支持DTMF、FSK来电显示协议",
                    "params": {},
                },
            ],
        })
        settings = SimpleNamespace(
            step_unknown_action_policy="strict",
            sip_registrar="",
            ippbx_web_url="",
            ippbx_mysql_host="",
        )

        with patch("app.config.get_settings", return_value=settings):
            steps, report = resolver.resolve_steps_reported(case, {})

        assert steps == []
        assert [item["index"] for item in report["skipped"]] == [1, 2]
        assert all(item["action"] == "skipped" for item in report["skipped"])
        assert report["dropped"] == report["skipped"]

    def test_structured_self_call_still_blocked(self):
        resolver = StepResolver()
        case = self._case(steps={
            "format": "structured-v1",
            "steps": [{"name": "dial", "action": "call", "params": {"callee": "633001"}}],
        })

        with pytest.raises(ValueError, match="意外自呼叫"):
            resolver.resolve_steps_reported(case)
