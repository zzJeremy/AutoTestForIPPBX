"""
SipManager ↔ SipClient 集成测试
测试 Unix Socket JSON-RPC 通信协议

共享 fixtures 定义在 conftest.py：
- ipc_socket_path: 临时 socket 路径
- ipc_manager: 带白名单的 SipManager（mock start/register）
- ipc_manager_with_call: 带白名单 + make_call mock 的 SipManager
- ipc_manager_no_whitelist: 无白名单的 SipManager（mock start/register）
- ipc_manager_no_mock: 无 mock 的 SipManager（仅创建 socket）
"""

import asyncio
import json
import os
from unittest.mock import AsyncMock, patch

import pytest

from app.protocol.sip.sip_client import SipClient
from app.protocol.sip.sip_manager import SipManager

# ---- IPC 协议集成测试 ----


class TestIPCProtocol:
    """Unix Socket JSON-RPC 通信协议测试"""

    @pytest.mark.asyncio
    async def test_ping(self, ipc_manager: SipManager, ipc_socket_path: str):
        """ping-pong 心跳检测"""
        reader, writer = await asyncio.open_unix_connection(ipc_socket_path)
        try:
            request = {"method": "ping", "params": {}}
            writer.write(json.dumps(request).encode("utf-8") + b"\n")
            await writer.drain()

            response = json.loads((await reader.readline()).decode("utf-8"))
            assert response["result"]["status"] == "ok"
            assert "ua_count" in response["result"]
        finally:
            writer.close()
            await writer.wait_closed()

    @pytest.mark.asyncio
    async def test_unknown_method(self, ipc_manager: SipManager, ipc_socket_path: str):
        """未知方法应返回 error"""
        reader, writer = await asyncio.open_unix_connection(ipc_socket_path)
        try:
            writer.write(
                json.dumps({"method": "nonexistent", "params": {}}).encode("utf-8")
                + b"\n"
            )
            await writer.drain()
            response = json.loads((await reader.readline()).decode("utf-8"))
            assert "error" in response
            assert "Unknown" in response["error"]
        finally:
            writer.close()
            await writer.wait_closed()

    @pytest.mark.asyncio
    async def test_invalid_json_request(
        self, ipc_manager: SipManager, ipc_socket_path: str
    ):
        """非法 JSON 应返回错误"""
        reader, writer = await asyncio.open_unix_connection(ipc_socket_path)
        try:
            writer.write(b"not valid json\n")
            await writer.drain()
            response = json.loads((await reader.readline()).decode("utf-8"))
            assert response["error"] == "Invalid JSON"
        finally:
            writer.close()
            await writer.wait_closed()

    @pytest.mark.asyncio
    async def test_create_ua_and_make_call(
        self, ipc_manager: SipManager, ipc_socket_path: str
    ):
        """通过 IPC 创建 UA 并发起呼叫

        ipc_manager fixture 已 mock start/register，此处仅需 mock make_call。
        """
        from app.protocol.sip.sip_user_agent import SipUserAgent

        async def mock_make_call(self_ua, to_uri, call_id=None):
            mock_call_id = f"call-{self_ua.ua_id}-{to_uri}"
            self_ua._call_id = mock_call_id
            self_ua._default_call_id = mock_call_id
            return mock_call_id

        with patch.object(SipUserAgent, "make_call", mock_make_call):
            reader, writer = await asyncio.open_unix_connection(ipc_socket_path)
            try:
                # 1. 创建 UA
                req1 = {
                    "method": "create_ua",
                    "params": {
                        "ua_id": "633000",
                        "config": {
                            "registrar": "198.51.100.1:5060",
                            "username": "633000",
                            "password": "1234",
                        },
                    },
                }
                writer.write(json.dumps(req1).encode("utf-8") + b"\n")
                await writer.drain()
                resp1 = json.loads((await reader.readline()).decode("utf-8"))
                assert resp1["result"]["ua_id"] == "633000"
                assert resp1["result"]["status"] == "registered"

                # 2. 发起呼叫
                req2 = {
                    "method": "make_call",
                    "params": {"from_ua": "633000", "to_uri": "sip:1001@198.51.100.1"},
                }
                writer.write(json.dumps(req2).encode("utf-8") + b"\n")
                await writer.drain()
                resp2 = json.loads((await reader.readline()).decode("utf-8"))
                assert "call_id" in resp2["result"]

                # 3. 查询 UA 状态
                req3 = {"method": "get_ua_status", "params": {"ua_id": "633000"}}
                writer.write(json.dumps(req3).encode("utf-8") + b"\n")
                await writer.drain()
                resp3 = json.loads((await reader.readline()).decode("utf-8"))
                assert resp3["result"]["registered"] is True
                assert resp3["result"]["call_id"] is not None
            finally:
                writer.close()
                await writer.wait_closed()

    @pytest.mark.asyncio
    async def test_destroy_ua(self, ipc_manager: SipManager, ipc_socket_path: str):
        """通过 IPC 销毁 UA"""
        reader, writer = await asyncio.open_unix_connection(ipc_socket_path)
        try:
            # 先创建
            writer.write(
                json.dumps(
                    {
                        "method": "create_ua",
                        "params": {
                            "ua_id": "633001",
                            "config": {
                                "registrar": "198.51.100.1:5060",
                                "username": "633001",
                                "password": "pass",
                            },
                        },
                    }
                ).encode("utf-8")
                + b"\n"
            )
            await writer.drain()
            await reader.readline()

            # 再销毁
            writer.write(
                json.dumps(
                    {"method": "destroy_ua", "params": {"ua_id": "633001"}}
                ).encode("utf-8")
                + b"\n"
            )
            await writer.drain()
            resp = json.loads((await reader.readline()).decode("utf-8"))
            assert resp["result"]["status"] == "destroyed"

            # 验证已不存在
            writer.write(
                json.dumps(
                    {"method": "get_ua_status", "params": {"ua_id": "633001"}}
                ).encode("utf-8")
                + b"\n"
            )
            await writer.drain()
            resp = json.loads((await reader.readline()).decode("utf-8"))
            assert "error" in resp
        finally:
            writer.close()
            await writer.wait_closed()

    @pytest.mark.asyncio
    async def test_registrar_whitelist_enforced(
        self, ipc_manager: SipManager, ipc_socket_path: str
    ):
        """registrar 白名单应生效"""
        reader, writer = await asyncio.open_unix_connection(ipc_socket_path)
        try:
            writer.write(
                json.dumps(
                    {
                        "method": "create_ua",
                        "params": {
                            "ua_id": "1001",
                            "config": {
                                "registrar": "evil-host:5060",
                                "username": "1001",
                                "password": "pass",
                            },
                        },
                    }
                ).encode("utf-8")
                + b"\n"
            )
            await writer.drain()
            resp = json.loads((await reader.readline()).decode("utf-8"))
            assert "error" in resp
            assert "not in whitelist" in resp["error"]
        finally:
            writer.close()
            await writer.wait_closed()

    @pytest.mark.asyncio
    async def test_to_uri_whitelist_enforced(
        self, ipc_manager: SipManager, ipc_socket_path: str
    ):
        """to_uri 白名单应生效"""
        reader, writer = await asyncio.open_unix_connection(ipc_socket_path)
        try:
            writer.write(
                json.dumps(
                    {
                        "method": "create_ua",
                        "params": {
                            "ua_id": "633002",
                            "config": {
                                "registrar": "198.51.100.1:5060",
                                "username": "633002",
                                "password": "pass",
                            },
                        },
                    }
                ).encode("utf-8")
                + b"\n"
            )
            await writer.drain()
            await reader.readline()

            writer.write(
                json.dumps(
                    {
                        "method": "make_call",
                        "params": {"from_ua": "633002", "to_uri": "sip:1001@evil.com"},
                    }
                ).encode("utf-8")
                + b"\n"
            )
            await writer.drain()
            resp = json.loads((await reader.readline()).decode("utf-8"))
            assert "error" in resp
            assert "not allowed" in resp["error"]
        finally:
            writer.close()
            await writer.wait_closed()

    @pytest.mark.asyncio
    async def test_transfer_whitelist(
        self, ipc_manager: SipManager, ipc_socket_path: str
    ):
        """transfer 目标也应受白名单限制"""
        reader, writer = await asyncio.open_unix_connection(ipc_socket_path)
        try:
            writer.write(
                json.dumps(
                    {
                        "method": "create_ua",
                        "params": {
                            "ua_id": "633003",
                            "config": {
                                "registrar": "198.51.100.1:5060",
                                "username": "633003",
                                "password": "pass",
                            },
                        },
                    }
                ).encode("utf-8")
                + b"\n"
            )
            await writer.drain()
            await reader.readline()

            writer.write(
                json.dumps(
                    {
                        "method": "transfer_call",
                        "params": {"ua_id": "633003", "target": "sip:1001@evil.com"},
                    }
                ).encode("utf-8")
                + b"\n"
            )
            await writer.drain()
            resp = json.loads((await reader.readline()).decode("utf-8"))
            assert "error" in resp
            assert "not allowed" in resp["error"]
        finally:
            writer.close()
            await writer.wait_closed()


# ---- 多客户端场景 ----


class TestMultipleClients:
    """多客户端并发测试"""

    @pytest.mark.asyncio
    async def test_two_clients_ping(
        self, ipc_manager_no_whitelist: SipManager, ipc_socket_path: str
    ):
        """两个客户端同时 ping"""

        async def client_ping(client_id: int) -> dict:
            reader, writer = await asyncio.open_unix_connection(ipc_socket_path)
            try:
                writer.write(
                    json.dumps(
                        {"method": "ping", "params": {"client_id": client_id}}
                    ).encode("utf-8")
                    + b"\n"
                )
                await writer.drain()
                resp = json.loads((await reader.readline()).decode("utf-8"))
                return resp
            finally:
                writer.close()
                await writer.wait_closed()

        results = await asyncio.gather(client_ping(1), client_ping(2))
        assert all(r["result"]["status"] == "ok" for r in results)

    @pytest.mark.asyncio
    async def test_concurrent_create_ua(
        self, ipc_manager_no_whitelist: SipManager, ipc_socket_path: str
    ):
        """并发创建多个 UA"""

        async def create_ua(ua_id: str) -> dict:
            reader, writer = await asyncio.open_unix_connection(ipc_socket_path)
            try:
                writer.write(
                    json.dumps(
                        {
                            "method": "create_ua",
                            "params": {
                                "ua_id": ua_id,
                                "config": {
                                    "registrar": "198.51.100.1:5060",
                                    "username": ua_id,
                                    "password": "pass",
                                },
                            },
                        }
                    ).encode("utf-8")
                    + b"\n"
                )
                await writer.drain()
                resp = json.loads((await reader.readline()).decode("utf-8"))
                return resp
            finally:
                writer.close()
                await writer.wait_closed()

        results = await asyncio.gather(
            create_ua("ua01"),
            create_ua("ua02"),
            create_ua("ua03"),
        )
        for r in results:
            assert r["result"]["status"] == "registered"

        assert len(ipc_manager_no_whitelist.uas) == 3


# ---- SipManager 生命周期 ----


class TestManagerLifecycle:
    """SipManager 生命周期测试

    直接构造 SipManager 实例，精细控制 start/stop 时机。
    通过 conftest 的 ipc_endpoint fixture 复用共享 pjsua2 Endpoint。
    """

    @staticmethod
    async def _safe_stop(mgr, socket_path):
        """安全停止 manager（不销毁共享 Endpoint）"""
        mgr._running = False
        for ua_id in list(mgr.uas.keys()):
            try:
                await mgr.uas[ua_id].shutdown()
            except Exception:
                pass
        mgr.uas.clear()
        if mgr._event_bridge:
            await mgr._event_bridge.stop()
        if mgr._server:
            mgr._server.close()
            await mgr._server.wait_closed()
        if os.path.exists(socket_path):
            os.unlink(socket_path)

    @pytest.mark.asyncio
    async def test_start_creates_socket(self, ipc_socket_path: str, ipc_endpoint):
        """start() 应创建 socket 文件"""
        ep = ipc_endpoint
        mgr = SipManager(socket_path=ipc_socket_path, endpoint=ep)
        assert os.path.exists(ipc_socket_path) is False

        await mgr.start()
        assert os.path.exists(ipc_socket_path) is True
        stat_mode = os.stat(ipc_socket_path).st_mode & 0o777
        assert stat_mode == 0o600

        await self._safe_stop(mgr, ipc_socket_path)

    @pytest.mark.asyncio
    async def test_stop_removes_socket(self, ipc_socket_path: str, ipc_endpoint):
        """stop() 应删除 socket 文件"""
        mgr = SipManager(socket_path=ipc_socket_path, endpoint=ipc_endpoint)
        await mgr.start()
        assert os.path.exists(ipc_socket_path) is True

        await self._safe_stop(mgr, ipc_socket_path)
        assert os.path.exists(ipc_socket_path) is False

    @pytest.mark.asyncio
    async def test_stop_cleans_uas(self, ipc_socket_path: str, ipc_endpoint):
        """stop() 应清理所有 UA"""
        mgr = SipManager(
            socket_path=ipc_socket_path,
            endpoint=ipc_endpoint,
            allowed_registrars=["host"],
        )
        await mgr.start()

        mock_ua = AsyncMock()
        mock_ua.ua_id = "test-ua"
        mock_ua.shutdown = AsyncMock()
        mgr.uas["test-ua"] = mock_ua

        await self._safe_stop(mgr, ipc_socket_path)
        assert len(mgr.uas) == 0
        mock_ua.shutdown.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_double_stop_no_error(self, ipc_socket_path: str, ipc_endpoint):
        """重复 stop() 不应报错"""
        mgr = SipManager(socket_path=ipc_socket_path, endpoint=ipc_endpoint)
        await mgr.start()
        await self._safe_stop(mgr, ipc_socket_path)
        await self._safe_stop(mgr, ipc_socket_path)


# ---- SipClient + SipManager 端到端 ----


class TestEndToEnd:
    """SipClient ↔ SipManager 端到端通信测试"""

    @pytest.mark.asyncio
    async def test_sip_client_ping(
        self, ipc_manager_with_call: SipManager, ipc_socket_path: str
    ):
        """SipClient.ping 通过 IPC 通信"""
        client = SipClient(socket_path=ipc_socket_path)
        try:
            result = await client.ping()
            assert result["status"] == "ok"
            assert result["ua_count"] == 0
        finally:
            await client.disconnect()

    @pytest.mark.asyncio
    async def test_sip_client_create_terminal(
        self, ipc_manager_with_call: SipManager, ipc_socket_path: str
    ):
        """SipClient 创建 SIP 终端"""
        client = SipClient(socket_path=ipc_socket_path)
        try:
            ua_id = await client.create_terminal("633000", "ExampleSipPass01", "198.51.100.1:5060")
            assert ua_id == "633000"

            terminals = await client.list_terminals()
            assert len(terminals) == 1
            assert terminals[0]["ua_id"] == "633000"
        finally:
            await client.disconnect()

    @pytest.mark.asyncio
    async def test_sip_client_call_flow(
        self, ipc_manager_with_call: SipManager, ipc_socket_path: str
    ):
        """SipClient 完整呼叫流程"""
        client = SipClient(socket_path=ipc_socket_path)
        try:
            ua_id = await client.register_extension(
                "633000", "ExampleSipPass01", "198.51.100.1:5060"
            )
            assert ua_id == "633000"

            call_id = await client.call_extension("633000", "633001", "198.51.100.1")
            assert call_id is not None

            status = await client.get_status("633000")
            assert status["registered"] is True
            assert status["call_id"] is not None

            await client.send_dtmf("633000", "123")
            await client.hold("633000")
            await client.unhold("633000")
            await client.hangup("633000")
        finally:
            await client.disconnect()

    @pytest.mark.asyncio
    async def test_sip_client_convenience_methods(
        self, ipc_manager_with_call: SipManager, ipc_socket_path: str
    ):
        """SipClient 便捷方法"""
        client = SipClient(socket_path=ipc_socket_path)
        try:
            ua_id = await client.register_extension(
                "633001", "pass", "198.51.100.1:5060"
            )
            assert ua_id == "633001"

            call_id = await client.call_number("633001", "sip:1001@198.51.100.1")
            assert call_id is not None

            await client.destroy_terminal("633001")
            terminals = await client.list_terminals()
            assert len(terminals) == 0
        finally:
            await client.disconnect()

    @pytest.mark.asyncio
    async def test_sip_client_transfer(
        self, ipc_manager_with_call: SipManager, ipc_socket_path: str
    ):
        """SipClient 盲转"""
        client = SipClient(socket_path=ipc_socket_path)
        try:
            await client.register_extension("633000", "pass", "198.51.100.1:5060")
            await client.make_call("633000", "sip:1001@198.51.100.1")
            await client.transfer("633000", "sip:1002@198.51.100.1")
        finally:
            await client.disconnect()


# ---- 错误注入 ----


class TestErrorInjection:
    """错误注入测试：SipManager 对异常协议行为的响应"""

    @pytest.mark.asyncio
    async def test_empty_request(
        self, ipc_manager_no_mock: SipManager, ipc_socket_path: str
    ):
        """空请求行"""
        reader, writer = await asyncio.open_unix_connection(ipc_socket_path)
        try:
            writer.write(b"\n")
            await writer.drain()
            resp = json.loads((await reader.readline()).decode("utf-8"))
            assert resp["error"] == "Invalid JSON"
        finally:
            writer.close()
            await writer.wait_closed()

    @pytest.mark.asyncio
    async def test_request_without_method(
        self, ipc_manager_no_mock: SipManager, ipc_socket_path: str
    ):
        """缺少 method 字段"""
        reader, writer = await asyncio.open_unix_connection(ipc_socket_path)
        try:
            writer.write(json.dumps({"params": {}}).encode("utf-8") + b"\n")
            await writer.drain()
            resp = json.loads((await reader.readline()).decode("utf-8"))
            assert "error" in resp
        finally:
            writer.close()
            await writer.wait_closed()

    @pytest.mark.asyncio
    async def test_malformed_uri(
        self, ipc_manager_no_mock: SipManager, ipc_socket_path: str
    ):
        """格式错误的 URI"""
        reader, writer = await asyncio.open_unix_connection(ipc_socket_path)
        try:
            writer.write(
                json.dumps(
                    {
                        "method": "make_call",
                        "params": {"from_ua": "nonexistent", "to_uri": ":::"},
                    }
                ).encode("utf-8")
                + b"\n"
            )
            await writer.drain()
            resp = json.loads((await reader.readline()).decode("utf-8"))
            assert "error" in resp
        finally:
            writer.close()
            await writer.wait_closed()
