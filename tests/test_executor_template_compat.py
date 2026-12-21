"""
执行器模板兼容性测试
B-905: 5 条示例用例端到端执行（mock 插件）
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.engine.executor import TestContext, TestExecutor
from app.engine.plugin_registry import PluginRegistry
from app.models.test_case import (
    Module,
    YesNo,
)


# Mock 插件
class MockSipTerminalPlugin:
    """Mock SIP 终端插件"""

    name = "SipTerminal"
    description = "Mock SIP Terminal"
    supported_domains = ["basic_call", "supplementary", "trunk"]
    supported_actions = [
        "register",
        "call",
        "hangup",
        "answer",
        "dtmf",
        "register_forward",
        "cancel_forward",
    ]

    async def execute(self, action: str, **kwargs):
        """Mock 执行"""
        if action == "register":
            return {"ua_id": kwargs.get("extension", "mock"), "status": "registered"}
        elif action == "call":
            return {"call_id": "mock-call-001", "status": "calling"}
        elif action == "hangup":
            return {"status": "hungup"}
        elif action == "answer":
            return {"status": "answered"}
        elif action == "dtmf":
            return {"status": "dtmf_sent"}
        elif action == "register_forward":
            return {"status": "forward_registered"}
        elif action == "cancel_forward":
            return {"status": "forward_cancelled"}
        return {"status": "ok"}

    async def setup(self, **kwargs):
        pass

    async def teardown(self):
        pass


class MockWebPagePlugin:
    """Mock WebPage 插件"""

    name = "WebPage"
    description = "Mock WebPage"
    supported_domains = ["device_mgmt", "security"]
    supported_actions = [
        "launch",
        "login",
        "navigate",
        "screenshot",
        "check_menu",
        "check_alarm_list",
    ]

    def __init__(self):
        self._pages = {}

    async def execute(self, action: str, **kwargs):
        if action == "launch":
            page_id = f"page-{id(self)}"
            self._pages[page_id] = MagicMock()
            return {"page_id": page_id}
        elif action == "login":
            return {"status": "logged_in"}
        elif action == "navigate":
            return {"status": "navigated"}
        elif action == "screenshot":
            return {"path": "/tmp/mock_screenshot.png"}
        elif action == "check_menu":
            return {"all_found": True}
        elif action == "check_alarm_list":
            return {"alarms": [], "total": 0}
        return {"status": "ok"}

    async def setup(self, **kwargs):
        pass

    async def teardown(self):
        pass


class MockSshPlugin:
    """Mock SSH 插件"""

    name = "SshPlugin"
    description = "Mock SSH"
    supported_domains = ["alarm", "device_mgmt"]
    supported_actions = [
        "execute",
        "check_alarm",
        "check_link_status",
        "inject_alarm",
        "clear_alarm",
    ]

    async def execute(self, action: str, **kwargs):
        if action == "execute":
            return {"stdout": "mock output", "exit_code": 0}
        elif action == "check_alarm":
            return {"alarms": [{"type": "LOS", "active": True}], "total": 1}
        elif action == "check_link_status":
            return {"state": "down", "alarm": "LOS"}
        elif action == "inject_alarm":
            return {"injected": True}
        elif action == "clear_alarm":
            return {"cleared": True}
        return {"status": "ok"}

    async def setup(self, **kwargs):
        pass

    async def teardown(self):
        pass


class MockE1TrunkPlugin:
    """Mock E1 中继插件"""

    name = "E1Trunk"
    description = "Mock E1 Trunk"
    supported_domains = ["alarm", "trunk"]
    supported_actions = [
        "inject_alarm",
        "clear_alarm",
        "check_link_status",
        "check_alarm",
    ]

    async def execute(self, action: str, **kwargs):
        if action == "inject_alarm":
            return {"injected": True, "alarm_type": kwargs.get("alarm_type", "LOS")}
        elif action == "clear_alarm":
            return {"cleared": True}
        elif action == "check_link_status":
            return {"state": "up", "alarm": None}
        elif action == "check_alarm":
            return {"found": True}
        return {"status": "ok"}

    async def setup(self, **kwargs):
        pass

    async def teardown(self):
        pass


class MockSipTrunkPlugin:
    """Mock SIP 中继插件"""

    name = "SipTrunk"
    description = "Mock SIP Trunk"
    supported_domains = ["trunk"]
    supported_actions = [
        "configure",
        "start_responder",
        "stop_responder",
        "simulate_outbound",
        "get_call_stats",
    ]

    async def execute(self, action: str, **kwargs):
        if action == "configure":
            return {"configured": True}
        elif action == "start_responder":
            return {"status": "started"}
        elif action == "stop_responder":
            return {"status": "stopped"}
        elif action == "simulate_outbound":
            return {
                "status": "completed",
                "caller": kwargs.get("caller"),
                "callee": kwargs.get("callee"),
            }
        elif action == "get_call_stats":
            return {"total_calls": 1, "completed": 1}
        return {"status": "ok"}

    async def setup(self, **kwargs):
        pass

    async def teardown(self):
        pass


@pytest.fixture
def mock_registry():
    """创建包含所有 mock 插件的注册表"""
    registry = PluginRegistry()
    registry.register(MockSipTerminalPlugin())
    registry.register(MockWebPagePlugin())
    registry.register(MockSshPlugin())
    registry.register(MockE1TrunkPlugin())
    registry.register(MockSipTrunkPlugin())
    return registry


@pytest.fixture
def mock_repos():
    """Mock Repositories"""
    repos = MagicMock()
    repos.test_result.create = AsyncMock(
        side_effect=lambda **kwargs: MagicMock(
            id=1,
            status=kwargs.get("status"),
            step_name=kwargs.get("step_name"),
        )
    )
    return repos


@pytest.fixture
def mock_execution():
    """Mock TestExecution"""
    return MagicMock(id=1, batch_id="batch-1", total_cases=1)


@pytest.fixture
def mock_context(mock_repos, mock_execution):
    """创建 TestContext"""
    return TestContext(execution=mock_execution, repos=mock_repos)


def _make_case(**overrides):
    """构造执行器用例桩：所有模板用例共享同一组默认属性。"""
    defaults = dict(
        id=1,
        case_id=None,
        case_name=None,
        module=Module.BASIC_CALL,
        test_steps=None,
        caller_number=None,
        callee_number=None,
        verify_method=None,
        verify_points=None,
        timeout_sec=30,
        retry_count=1,
        is_concurrent=YesNo.NO,
        need_capture=YesNo.NO,
        steps=None,
        parameters=None,
        domain=None,
        steps_json=None,
    )
    defaults.update(overrides)
    return MagicMock(**defaults)


# ---- TC-CALL-001 本局互拨 ----


class TestTcCall001:
    """TC-CALL-001 本局互拨测试"""

    @pytest.mark.asyncio
    async def test_basic_call_with_step_text(self, mock_registry, mock_context):
        """TC-CALL-001: 使用 test_steps 文本执行"""
        executor = TestExecutor(mock_registry)

        test_case = _make_case(
            id=1,
            case_id="TC-CALL-001",
            case_name="本局互拨",
            module=Module.BASIC_CALL,
            test_steps="1.主叫633001摘机;\n2.拨号633002;\n3.被叫应答;\n4.通话;\n5.挂机;",
            caller_number="633001",
            callee_number="633002",
            verify_method="SIP信令",
            verify_points="检查 INVITE/200/ACK/BYE 完整性",
        )

        result = await executor.execute_test_case(test_case, mock_context)
        assert result is not None

    @pytest.mark.asyncio
    async def test_basic_call_with_json_steps(self, mock_registry, mock_context):
        """TC-CALL-001: 使用 JSON steps 执行"""
        executor = TestExecutor(mock_registry)

        test_case = _make_case(
            id=1,
            case_id="TC-CALL-001",
            case_name="本局互拨",
            module=Module.BASIC_CALL,
            caller_number="633001",
            callee_number="633002",
            verify_method="SIP信令",
            verify_points="检查 INVITE/200/ACK/BYE 完整性",
            steps=[
                {
                    "name": "register",
                    "plugin": "SipTerminal",
                    "action": "register",
                    "params": {
                        "extension": "633001",
                        "password": "1234",
                        "registrar": "198.51.100.1",
                    },
                },
                {
                    "name": "call",
                    "plugin": "SipTerminal",
                    "action": "call",
                    "params": {
                        "from_ua": "633001",
                        "to_uri": "sip:633002@198.51.100.1",
                    },
                },
                {
                    "name": "hangup",
                    "plugin": "SipTerminal",
                    "action": "hangup",
                    "params": {"ua_id": "633001"},
                },
            ],
        )

        result = await executor.execute_test_case(test_case, mock_context)
        assert result is not None


# ---- TC-SUP-001 无条件前转 ----


class TestTcSup001:
    """TC-SUP-001 无条件前转测试"""

    @pytest.mark.asyncio
    async def test_call_forward(self, mock_registry, mock_context):
        """TC-SUP-001: 无条件前转"""
        executor = TestExecutor(mock_registry)

        test_case = _make_case(
            id=2,
            case_id="TC-SUP-001",
            case_name="无条件前转",
            module=Module.SUPPLEMENTARY,
            test_steps="1.被叫633002登记无条件前转至633003;\n2.主叫633001拨号633002;\n3.验证633003响铃;\n4.633003应答;\n5.通话;\n6.挂机;\n7.被叫633002撤销前转;",
            caller_number="633001",
            callee_number="633002",
            verify_method="SIP信令",
            verify_points="检查 INVITE 改发至 633003",
        )

        result = await executor.execute_test_case(test_case, mock_context)
        assert result is not None


# ---- TC-TRK-001 SIP 中继出局 ----


class TestTcTrk001:
    """TC-TRK-001 SIP 中继出局测试"""

    @pytest.mark.asyncio
    async def test_sip_trunk_outbound(self, mock_registry, mock_context):
        """TC-TRK-001: SIP 中继出局呼叫"""
        executor = TestExecutor(mock_registry)

        test_case = _make_case(
            id=3,
            case_id="TC-TRK-001",
            case_name="SIP中继出局",
            module=Module.TRUNK,
            test_steps="1.注册终端633001;\n2.拨号9633002;\n3.等待呼叫建立;\n4.通话;\n5.挂机;",
            caller_number="633001",
            callee_number="9633002",
            verify_method="CDR话单",
            verify_points="校验号码变换（去前缀9）",
        )

        result = await executor.execute_test_case(test_case, mock_context)
        assert result is not None


# ---- TC-MGT-001 Web 网管登录 ----


class TestTcMgt001:
    """TC-MGT-001 Web 网管登录测试"""

    @pytest.mark.asyncio
    async def test_web_login(self, mock_registry, mock_context):
        """TC-MGT-001: Web 网管登录"""
        executor = TestExecutor(mock_registry)

        test_case = _make_case(
            id=4,
            case_id="TC-MGT-001",
            case_name="Web网管登录",
            module=Module.DEVICE_MGMT,
            test_steps="1.打开浏览器;\n2.输入网址http://198.51.100.1;\n3.输入用户名admin;\n4.输入密码ExampleAdminPass01;\n5.点击登录;\n6.验证登录成功;\n7.注销;",
            verify_method="Web网管",
            verify_points="检查登录后页面包含'系统管理'菜单",
        )

        result = await executor.execute_test_case(test_case, mock_context)
        assert result is not None


# ---- TC-ALM-001 E1 LOS 告警 ----


class TestTcAlm001:
    """TC-ALM-001 E1 LOS 告警测试"""

    @pytest.mark.asyncio
    async def test_e1_alarm(self, mock_registry, mock_context):
        """TC-ALM-001: E1 LOS 告警"""
        executor = TestExecutor(mock_registry)

        test_case = _make_case(
            id=5,
            case_id="TC-ALM-001",
            case_name="E1 LOS告警",
            module=Module.ALARM,
            test_steps="1.登录设备;\n2.注入E1 LOS告警;\n3.查询告警状态;\n4.验证告警列表;\n5.清除告警;\n6.验证告警恢复;",
            verify_method="告警日志,SSH命令",
            verify_points="检查 LOS 告警存在和清除",
        )

        result = await executor.execute_test_case(test_case, mock_context)
        assert result is not None


# ---- 并发执行测试 ----


class TestConcurrentExecution:
    """并发执行测试"""

    @pytest.mark.asyncio
    async def test_concurrent_batch(self, mock_registry, mock_context):
        """并发执行多个用例"""
        executor = TestExecutor(mock_registry)

        test_cases = []
        for i in range(3):
            tc = _make_case(
                id=i + 1,
                case_id=f"TC-CONC-{i:03d}",
                case_name=f"并发测试{i}",
                module=Module.BASIC_CALL,
                test_steps="1.主叫摘机;\n2.拨号;\n3.挂机;",
                caller_number=f"63300{i}",
                callee_number=f"63300{i + 1}",
                is_concurrent=YesNo.YES,
            )
            test_cases.append(tc)

        results = await executor.execute_batch(test_cases, mock_context)
        assert len(results) == 3


# ---- 重试测试 ----


class TestRetryExecution:
    """重试执行测试"""

    @pytest.mark.asyncio
    async def test_retry_on_failure(self, mock_registry, mock_context):
        """失败后重试"""
        executor = TestExecutor(mock_registry)

        # 创建一个会失败的 mock 插件
        class FailingPlugin:
            name = "SipTerminal"
            description = "Failing plugin"
            supported_domains = ["basic_call"]
            supported_actions = ["register"]
            call_count = 0

            async def execute(self, action: str, **kwargs):
                FailingPlugin.call_count += 1
                if FailingPlugin.call_count <= 1:
                    raise RuntimeError("First call fails")
                return {"status": "ok"}

            async def setup(self, **kwargs):
                pass

            async def teardown(self):
                pass

        # 替换插件
        failing_plugin = FailingPlugin()
        mock_registry._plugins["SipTerminal"] = failing_plugin

        test_case = _make_case(
            id=1,
            case_id="TC-RETRY-001",
            case_name="重试测试",
            caller_number="633001",
            callee_number="633002",
            retry_count=2,
            steps=[
                {
                    "name": "register",
                    "plugin": "SipTerminal",
                    "action": "register",
                    "params": {"extension": "633001"},
                },
            ],
        )

        result = await executor.execute_test_case(test_case, mock_context)
        assert result is not None
