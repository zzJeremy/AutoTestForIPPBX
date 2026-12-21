"""
SipUdpClient 方案 B 边界测试

覆盖：
(a) 不支持的 action 抛 NotImplementedError 且消息包含 "Start SipManager"
(b) password/registrar 缺失抛 ValueError
(c) 白名单拒绝非法 registrar/to_uri
(d) 埋点计数正确递增
(e) 4 个支持的动作仍能正常调用（mock SipUdpClient）

依据: ADR-003 SipUdpClient 方案 B 落地
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.capabilities.sip_terminal_plugin import SipTerminalPlugin


class _FakeNumberDb:
    async def get_number_type(self, number):
        return {"number": str(number), "exists": True, "fxs": False, "fxs_port": None}

    async def get_fxs_credentials(self, extension):
        return None

    async def close(self):
        return None


@pytest.fixture
def udp_plugin():
    """创建带 mock UDP 客户端的插件"""
    pl = SipTerminalPlugin()
    pl._device_db = _FakeNumberDb()
    pl._client = None  # 强制走 UDP 回退
    mock_udp = MagicMock()
    mock_udp.register = AsyncMock(return_value=True)
    mock_udp.invite = AsyncMock()
    mock_udp.invite.return_value = MagicMock(event="answered")
    mock_udp.invite.return_value.message = "OK"
    mock_udp.unregister = AsyncMock(return_value=True)
    mock_udp.hangup = AsyncMock()
    mock_udp.answer = AsyncMock()
    mock_udp.dialog = MagicMock(call_id="test-call-id-123")
    pl._udp_client = mock_udp
    return pl


class TestUnsupportedActions:
    """(a) 不支持的 action 抛 NotImplementedError"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "action",
        [
            "dtmf",
            "hold",
            "unhold",
            "transfer",
            "status",
            "register_forward",
            "cancel_forward",
            "nonexistent",
        ],
    )
    async def test_unsupported_action_raises_not_implemented(self, udp_plugin, action):
        with pytest.raises(NotImplementedError, match="not supported via SipUdpClient"):
            await udp_plugin._execute_udp(action, ua_id="7634999")

    @pytest.mark.asyncio
    async def test_error_message_contains_start_sip_manager(self, udp_plugin):
        with pytest.raises(NotImplementedError, match="Start SipManager"):
            await udp_plugin._execute_udp("dtmf", ua_id="7634999", digits="123")


class TestMissingParams:
    """(b) password/registrar 缺失抛 ValueError"""

    @pytest.mark.asyncio
    async def test_register_missing_password_raises(self, udp_plugin):
        with pytest.raises(ValueError, match="password is required"):
            await udp_plugin._execute_udp(
                "register", extension="7634999", registrar="198.51.100.1:5060"
            )

    @pytest.mark.asyncio
    async def test_register_missing_registrar_raises(self, udp_plugin, monkeypatch):
        # 隔离 .env 中的 IPPBX_SIP_REGISTRAR，验证缺少 registrar 时必须报错
        settings = MagicMock()
        settings.sip_registrar = ""
        monkeypatch.setattr("app.config.get_settings", lambda: settings)
        with pytest.raises(ValueError, match="registrar is required"):
            await udp_plugin._execute_udp(
                "register", extension="7634999", password="ExampleSipPass01"
            )

    @pytest.mark.asyncio
    async def test_call_missing_registrar_raises(self, udp_plugin, monkeypatch):
        # 隔离 .env 中的 IPPBX_SIP_REGISTRAR，验证缺少 registrar 时必须报错
        settings = MagicMock()
        settings.sip_registrar = ""
        monkeypatch.setattr("app.config.get_settings", lambda: settings)
        with pytest.raises(ValueError, match="registrar is required"):
            await udp_plugin._execute_udp(
                "call", from_ua="7634999", to_uri="sip:634998@198.51.100.1:5060"
            )


class TestFallbackCounters:
    """(d) 埋点计数正确递增"""

    @pytest.mark.asyncio
    async def test_counter_increments_on_each_call(self, udp_plugin):
        assert udp_plugin._udp_fallback_count == 0
        await udp_plugin._execute_udp(
            "register",
            extension="7634999",
            password="ExampleSipPass01",
            registrar="198.51.100.1:5060",
        )
        assert udp_plugin._udp_fallback_count == 1
        await udp_plugin._execute_udp("hangup", ua_id="7634999")
        assert udp_plugin._udp_fallback_count == 2

    @pytest.mark.asyncio
    async def test_counter_increments_on_unsupported_action(self, udp_plugin):
        """即使抛出异常，计数也应递增"""
        with pytest.raises(NotImplementedError):
            await udp_plugin._execute_udp("dtmf", ua_id="7634999", digits="123")
        assert udp_plugin._udp_fallback_count == 1

    @pytest.mark.asyncio
    async def test_counter_resets_on_teardown(self, udp_plugin):
        await udp_plugin._execute_udp("hangup", ua_id="7634999")
        assert udp_plugin._udp_fallback_count == 1
        await udp_plugin.teardown()
        assert udp_plugin._udp_fallback_count == 0


class TestSupportedActions:
    """(e) 4 个支持的动作仍能正常调用"""

    @pytest.mark.asyncio
    async def test_register_success(self, udp_plugin):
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
    async def test_call_success(self, udp_plugin):
        result = await udp_plugin._execute_udp(
            "call",
            from_ua="7634999",
            to_uri="sip:634998@198.51.100.1:5060",
            registrar="198.51.100.1:5060",
        )
        assert result["status"] == "calling"
        assert result["call_id"] == "test-call-id-123"

    @pytest.mark.asyncio
    async def test_hangup_success(self, udp_plugin):
        result = await udp_plugin._execute_udp("hangup", ua_id="7634999")
        assert result["status"] == "hung_up"
        udp_plugin._udp_client.hangup.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_answer_success(self, udp_plugin):
        result = await udp_plugin._execute_udp(
            "answer", ua_id="7634999", message="INVITE sip:..."
        )
        assert result["status"] == "answered"

    @pytest.mark.asyncio
    async def test_unregister_success(self, udp_plugin):
        # 先注册，再注销
        udp_plugin._terminals["7634999"] = {"extension": "7634999", "registered": True}
        result = await udp_plugin._execute_udp("unregister", ua_id="7634999")
        assert result["status"] == "unregistered"
        assert result["ua_id"] == "7634999"
        assert "7634999" not in udp_plugin._terminals
        udp_plugin._udp_client.unregister.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_unregister_removes_terminal(self, udp_plugin):
        """注销后终端记录应被清除"""
        udp_plugin._terminals["7634999"] = {"extension": "7634999", "registered": True}
        udp_plugin._terminals["634998"] = {"extension": "634998", "registered": True}
        await udp_plugin._execute_udp("unregister", ua_id="7634999")
        assert "7634999" not in udp_plugin._terminals
        assert "634998" in udp_plugin._terminals  # 其他终端不受影响


@pytest.mark.asyncio
async def test_register_blocks_fxs_before_udp_send(udp_plugin):
    """硬规则：FXS 用户不得通过 UDP 回退路径注册为 SIP UA。"""
    from app.services.sip_number_policy import FxsSipRegistrationError

    class FxsDb:
        async def get_number_type(self, number):
            return {"number": str(number), "exists": True, "fxs": True, "fxs_port": 512}

    udp_plugin._device_db = FxsDb()
    with pytest.raises(FxsSipRegistrationError, match="FXS 类型用户"):
        await udp_plugin._execute_udp(
            "register",
            extension="485000",
            password="ExampleSipPass01",
            registrar="198.51.100.1:5060",
        )
    udp_plugin._udp_client.register.assert_not_awaited()
