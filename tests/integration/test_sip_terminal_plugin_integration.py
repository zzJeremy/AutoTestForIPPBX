"""
SipTerminalPlugin 集成测试
需要正在运行的 SipManager 服务与真实 PBX；显式设置 IPPBX_RUN_LIVE_SIP_INTEGRATION=1 才运行。
"""

import os
from unittest.mock import patch

import pytest

from app.capabilities.sip_terminal_plugin import SipTerminalPlugin

pytestmark = pytest.mark.skipif(
    os.getenv("IPPBX_RUN_LIVE_SIP_INTEGRATION") != "1",
    reason="set IPPBX_RUN_LIVE_SIP_INTEGRATION=1 to run live SipManager/PBX tests",
)

# ---- 集成测试：需要 SipManager ----


class TestWithSipManager:
    """需要正在运行的 SipManager 的集成测试"""

    @pytest.fixture
    def socket_path(self):
        """使用默认 socket 路径"""
        return os.getenv("IPPBX_SIP_SOCKET_PATH", "/run/sipp/manager.sock")

    @pytest.mark.asyncio
    async def test_plugin_connects_to_running_manager(self, socket_path):
        """插件应能连接到运行中的 SipManager"""
        with patch("app.config.get_settings") as mock_settings:
            mock_settings.return_value.sip_socket_path = socket_path

            plugin = SipTerminalPlugin()
            await plugin.setup()

            # setup 不应抛出异常
            assert plugin._client is not None

            # 执行 ping 验证连接
            result = await plugin._client.ping()
            assert result["status"] == "ok"

            await plugin.teardown()

    @pytest.mark.asyncio
    async def test_full_call_flow_via_plugin(self, socket_path):
        """通过插件执行完整呼叫流程"""
        with patch("app.config.get_settings") as mock_settings:
            mock_settings.return_value.sip_socket_path = socket_path

            plugin = SipTerminalPlugin()
            await plugin.setup()

            # 1. 注册终端
            reg = await plugin.execute(
                "register",
                extension="481000",
                password="ExampleSipPass01",
                registrar="198.51.100.6:5060",
            )
            assert reg["status"] == "registered"
            ua_id = reg["ua_id"]

            # 2. 获取状态
            status = await plugin.execute("status", ua_id=ua_id)
            assert status["registered"] is True

            # 3. 发起呼叫
            call = await plugin.execute(
                "call", from_ua=ua_id, to_uri="sip:481001@198.51.100.6"
            )
            assert call["status"] == "calling"
            assert call["call_id"] is not None

            # 4. 发送 DTMF
            dtmf = await plugin.execute("dtmf", ua_id=ua_id, digits="123")
            assert dtmf["status"] == "sent"

            # 5. 保持
            hold = await plugin.execute("hold", ua_id=ua_id)
            assert hold["status"] == "hold"

            # 6. 取消保持
            unhold = await plugin.execute("unhold", ua_id=ua_id)
            assert unhold["status"] == "unhold"

            # 7. 盲转
            transfer = await plugin.execute(
                "transfer", ua_id=ua_id, target="sip:481002@198.51.100.6"
            )
            assert transfer["status"] == "transferred"

            # 8. 挂断
            hangup = await plugin.execute("hangup", ua_id=ua_id)
            assert hangup["status"] == "hung_up"

            # 9. 注销
            unreg = await plugin.execute("unregister", ua_id=ua_id)
            assert unreg["status"] == "unregistered"

            await plugin.teardown()

    @pytest.mark.asyncio
    async def test_convenience_methods_via_plugin(self, socket_path):
        """通过插件执行便捷方法"""
        with patch("app.config.get_settings") as mock_settings:
            mock_settings.return_value.sip_socket_path = socket_path

            plugin = SipTerminalPlugin()
            await plugin.setup()

            # register_and_call
            result = await plugin.register_and_call(
                from_ext="481000",
                from_password="ExampleSipPass01",
                to_ext="481001",
                registrar="198.51.100.6:5060",
            )
            assert result["caller"]["status"] == "registered"
            assert result["call"]["status"] == "calling"

            # 清理
            ua_id = result["caller"]["ua_id"]
            await plugin.execute("unregister", ua_id=ua_id)

            # two_party_call
            result2 = await plugin.two_party_call(
                ext_a="481000",
                password_a="1234",
                ext_b="481001",
                password_b="1234",
                registrar="198.51.100.6:5060",
            )
            assert result2["caller"]["status"] == "registered"
            assert result2["callee"]["status"] == "registered"
            assert result2["call"]["status"] == "calling"

            # 清理双方
            await plugin.execute("unregister", ua_id=result2["caller"]["ua_id"])
            await plugin.execute("unregister", ua_id=result2["callee"]["ua_id"])

            await plugin.teardown()
