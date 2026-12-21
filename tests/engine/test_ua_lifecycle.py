"""
UA 生命周期测试。

测试 SipUaSession 的自动注册逻辑：
1. 主叫首次失败后重试成功
2. status=failed 视为失败
3. 被叫失败不阻断
4. 已注册跳过
"""

from unittest.mock import MagicMock

import pytest

from app.engine.ua_lifecycle import (
    COMPAT_SIP_PASSWORD,
    RegistrationOutcome,
    SipCredentials,
    SipUaSession,
)


class MockRegistry:
    """带 SipTerminal 的 mock 注册表"""

    def __init__(self):
        self._plugins = {"SipTerminal": MagicMock()}

    def get(self, name):
        return self._plugins.get(name)


class MockSipTerminalPlugin:
    """Mock SipTerminal 插件"""

    name = "SipTerminal"
    description = "Mock SIP Terminal"

    def __init__(self, register_result=None):
        self.register_result = register_result
        self._client = MagicMock()
        self._client._connected = True

    async def execute(self, action: str, **kwargs):
        if action == "register":
            if isinstance(self.register_result, Exception):
                raise self.register_result
            if isinstance(self.register_result, dict) and self.register_result.get("status") == "failed":
                return self.register_result
            return {"ua_id": kwargs.get("extension", "mock"), "status": "registered"}
        elif action == "get_status":
            return {"registered": True}
        return {"status": "ok"}


def _make_context():
    repos = MagicMock()
    from app.models.test_execution import TestExecution
    execution = TestExecution(id=1, batch_id="batch-1", total_cases=1)
    return MagicMock(
        execution=execution,
        repos=repos,
        device_config={},
    )


@pytest.fixture
def mock_context():
    return _make_context()


class TestSipUaSessionRegistration:
    """测试 SipUaSession 自动注册"""

    @pytest.fixture
    def session(self, mock_context):
        session = SipUaSession(
            registry=MagicMock(),
            context=mock_context,
            test_case=MagicMock(),
            device_config={},
            wait_for_manager=None,
            retry_delay=0.0,
        )
        return session

    @pytest.mark.asyncio
    async def test_caller_auto_register_success(self, session):
        """主叫首次注册成功"""
        plugin = MockSipTerminalPlugin()
        session.registry.get = MagicMock(return_value=plugin)

        outcomes = await session.ensure_before_action(
            "633001", "call", {"to_uri": "sip:633002@registrar", "password": "1234"}
        )

        assert len(outcomes) > 0
        assert outcomes[0].status == "passed"
        assert outcomes[0].step_name == "auto_register_633001"

    @pytest.mark.asyncio
    async def test_caller_registration_failed_after_retries(self, session):
        """主叫注册失败（status=failed）后重试 3 次并最终失败（warning）"""
        plugin = MockSipTerminalPlugin(register_result={"status": "failed", "error": "registration timeout"})
        session.registry.get = MagicMock(return_value=plugin)

        outcomes = await session.ensure_before_action(
            "633001", "call", {"to_uri": "sip:633002@registrar", "password": "1234"}
        )

        assert len(outcomes) == 1
        assert outcomes[0].status == "warning"

    @pytest.mark.asyncio
    async def test_callee_registration_best_effort(self, session):
        """被叫注册失败不阻断（best-effort）"""
        plugin = MockSipTerminalPlugin(register_result={"status": "failed", "error": "no such UA"})
        session.registry.get = MagicMock(return_value=plugin)

        outcomes = await session.ensure_before_action(
            "633001", "call", {"to_uri": "sip:633002@registrar", "password": "1234"}
        )

        assert isinstance(outcomes, list)

    @pytest.mark.asyncio
    async def test_already_registered_skips(self, session):
        """已注册的 UA 跳过自动注册"""
        session.mark_registered("633001")

        plugin = MockSipTerminalPlugin()
        session.registry.get = MagicMock(return_value=plugin)

        outcomes = await session.ensure_before_action(
            "633001", "call", {"to_uri": "sip:633002@registrar", "password": "1234"}
        )

        assert len(outcomes) == 0

    @pytest.mark.asyncio
    async def test_callee_registers_to_peer_device_registrar(self):
        """跨机对呼：被叫 UA 自动注册到对端设备 registrar，密码取对端配置"""
        calls: list[tuple[str, dict]] = []

        class RecordingPlugin(MockSipTerminalPlugin):
            async def execute(self, action: str, **kwargs):
                if action == "register":
                    calls.append((kwargs.get("extension"), kwargs))
                return await super().execute(action, **kwargs)

        plugin = RecordingPlugin()
        registry = MagicMock()
        registry.get = MagicMock(return_value=plugin)

        session = SipUaSession(
            registry=registry,
            context=_make_context(),
            test_case=MagicMock(callee_number="633002"),
            device_config={
                "sip_registrar": "192.0.2.10:5060",
                "sip_password": "caller-pass",
                "callee_device": {
                    "sip_registrar": "192.0.2.20:5060",
                    "sip_password": "callee-pass",
                },
            },
            wait_for_manager=None,
            retry_delay=0.0,
        )

        await session.ensure_before_action(
            "633001", "call", {"to_uri": "sip:633002@192.0.2.10:5060", "password": "caller-pass"}
        )

        by_ext = {ext: kwargs for ext, kwargs in calls}
        assert by_ext["633001"]["registrar"] == "192.0.2.10:5060"
        assert by_ext["633001"]["password"] == "caller-pass"
        assert by_ext["633002"]["registrar"] == "192.0.2.20:5060"
        assert by_ext["633002"]["password"] == "callee-pass"

    @pytest.mark.asyncio
    async def test_callee_same_device_keeps_caller_registrar(self):
        """本机对呼：被叫与主叫同 registrar 同密码（历史行为不变）"""
        calls: list[tuple[str, dict]] = []

        class RecordingPlugin(MockSipTerminalPlugin):
            async def execute(self, action: str, **kwargs):
                if action == "register":
                    calls.append((kwargs.get("extension"), kwargs))
                return await super().execute(action, **kwargs)

        plugin = RecordingPlugin()
        registry = MagicMock()
        registry.get = MagicMock(return_value=plugin)

        session = SipUaSession(
            registry=registry,
            context=_make_context(),
            test_case=MagicMock(callee_number="633002"),
            device_config={"sip_registrar": "192.0.2.10:5060", "sip_password": "same-pass"},
            wait_for_manager=None,
            retry_delay=0.0,
        )

        await session.ensure_before_action(
            "633001", "call", {"to_uri": "sip:633002@192.0.2.10:5060", "password": "same-pass"}
        )

        by_ext = {ext: kwargs for ext, kwargs in calls}
        assert by_ext["633002"]["registrar"] == "192.0.2.10:5060"
        assert by_ext["633002"]["password"] == "same-pass"


class TestSipCredentials:
    """测试 SipCredentials 优先级"""

    def test_explicit_priority(self):
        creds = SipCredentials.resolve(explicit="explicit_pwd", device_config={"sip_password": "dc"})
        assert creds.password == "explicit_pwd"

    def test_device_config_priority(self):
        creds = SipCredentials.resolve(device_config={"sip_password": "dc_pwd"})
        assert creds.password == "dc_pwd"

    def test_settings_priority(self):
        from app.config import get_settings
        settings = get_settings()
        orig = settings.sip_password
        settings.sip_password = "settings_pwd"
        try:
            creds = SipCredentials.resolve(device_config={})
            assert creds.password == "settings_pwd"
        finally:
            settings.sip_password = orig

    def test_compat_default(self):
        from app.config import get_settings
        settings = get_settings()
        orig = settings.sip_password
        settings.sip_password = None
        try:
            creds = SipCredentials.resolve(device_config={})
            assert creds.password == COMPAT_SIP_PASSWORD
        finally:
            settings.sip_password = orig


class TestRegistrationOutcome:
    """测试 RegistrationOutcome 结构"""

    def test_to_step_result_passed(self):
        outcome = RegistrationOutcome(
            step_name="auto_register_633001",
            status="passed",
            ua_id="633001",
            role="caller",
            duration=0.0,
        )
        result = outcome.to_step_result()
        assert result["step"] == "auto_register_633001"
        assert result["status"] == "passed"

    def test_to_step_result_warning_has_error(self):
        outcome = RegistrationOutcome(
            step_name="auto_register_633001",
            status="warning",
            ua_id="633001",
            role="caller",
            error="caller registration failed (transient, non-fatal)",
        )
        result = outcome.to_step_result()
        assert result["status"] == "warning"
        assert "error" in result

@pytest.mark.asyncio
async def test_fxs_caller_auto_register_violation_is_not_retried():
    """硬规则：FXS 主叫自动注册违规必须直接上抛，不重试/不降级 warning。"""
    from app.services.sip_number_policy import FxsSipRegistrationError

    class FxsPlugin(MockSipTerminalPlugin):
        async def assert_sip_registration_number_allowed(self, extension, **kwargs):
            raise FxsSipRegistrationError(f"号码 {extension} 是 FXS 类型用户")

    plugin = FxsPlugin()
    registry = MagicMock()
    registry.get = MagicMock(return_value=plugin)
    session = SipUaSession(
        registry=registry,
        context=_make_context(),
        test_case=MagicMock(),
        device_config={},
        wait_for_manager=None,
        retry_delay=0.0,
    )

    with pytest.raises(FxsSipRegistrationError, match="FXS 类型用户"):
        await session.ensure_before_action(
            "485085", "call", {"to_uri": "sip:485084@registrar", "password": "1234"}
        )


@pytest.mark.asyncio
async def test_fxs_callee_auto_register_is_skipped_but_caller_registers():
    """被叫为 FXS 用户时只跳过被叫自动注册，不阻断 SIP 主叫呼叫 FXS 被叫。"""
    from app.services.sip_number_policy import FxsSipRegistrationError

    class CalleeFxsPlugin(MockSipTerminalPlugin):
        async def execute(self, action: str, **kwargs):
            if action == "register" and kwargs.get("extension") == "486016":
                raise FxsSipRegistrationError("callee 486016 是 FXS 类型用户")
            return await super().execute(action, **kwargs)

    plugin = CalleeFxsPlugin()
    registry = MagicMock()
    registry.get = MagicMock(return_value=plugin)
    session = SipUaSession(
        registry=registry,
        context=_make_context(),
        test_case=MagicMock(),
        device_config={},
        wait_for_manager=None,
        retry_delay=0.0,
    )

    outcomes = await session.ensure_before_action(
        "489999", "call", {"to_uri": "sip:486016@registrar", "password": "1234"}
    )

    assert [item.ua_id for item in outcomes] == ["489999"]
    assert outcomes[0].status == "passed"
    assert not session.is_marked("486016")


@pytest.mark.asyncio
async def test_auto_register_uses_database_password_from_plugin_resolver():
    """自动注册密码优先使用插件从设备库 num_account 解析的值，而非固定 1234。"""
    calls = []

    class DbPasswordPlugin(MockSipTerminalPlugin):
        async def resolve_register_credentials(self, extension, fallback_password=""):
            return str(extension), "db-only-16chars"

        async def execute(self, action: str, **kwargs):
            if action == "register":
                calls.append(kwargs)
            return await super().execute(action, **kwargs)

    plugin = DbPasswordPlugin()
    registry = MagicMock()
    registry.get = MagicMock(return_value=plugin)
    session = SipUaSession(
        registry=registry,
        context=_make_context(),
        test_case=MagicMock(),
        device_config={},
        wait_for_manager=None,
        retry_delay=0.0,
    )

    outcomes = await session.ensure_before_action(
        "487001", "call", {"to_uri": "sip:487002@registrar", "password": "1234"}
    )

    assert outcomes and outcomes[0].status == "passed"
    by_ext = {item["extension"]: item for item in calls}
    assert by_ext["487001"]["password"] == "db-only-16chars"
    assert by_ext["487002"]["password"] == "db-only-16chars"
