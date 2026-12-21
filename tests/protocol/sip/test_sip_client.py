"""
SipClient 单元测试
测试 Unix Socket 通信协议和异常处理
"""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.protocol.sip.sip_client import SipClient


class MockStreamWriter:
    """模拟 asyncio.StreamWriter — write 是同步的，drain 是异步的"""

    def __init__(self):
        self.written_data = []
        self.closed = False
        self.write = MagicMock(side_effect=lambda d: self.written_data.append(d))
        self.drain = AsyncMock()
        self.close = MagicMock(side_effect=lambda: setattr(self, "closed", True))
        self.wait_closed = AsyncMock()


def make_response(result: dict, req_id: int = None, error: str = None) -> bytes:
    """构造带 request_id 的响应"""
    if error:
        resp = {"error": error}
    else:
        resp = {"result": result}
    if req_id is not None:
        resp["request_id"] = req_id
    return json.dumps(resp).encode("utf-8") + b"\n"


@pytest.fixture
def client():
    """SipClient 实例"""
    return SipClient(socket_path="/tmp/test-sip.sock")


class TestSipClientConfig:
    """SipClient 配置测试"""

    def test_default_socket_path(self):
        """默认 socket 路径（SEC-007：不再使用 /tmp）"""
        c = SipClient()
        assert c.socket_path == "/run/sipp/manager.sock"

    def test_custom_socket_path(self):
        """自定义 socket 路径"""
        c = SipClient(socket_path="/var/run/test.sock")
        assert c.socket_path == "/var/run/test.sock"

    def test_initial_state(self, client: SipClient):
        """初始状态"""
        assert client._connected is False
        assert client._reader is None
        assert client._writer is None


class TestSipClientSend:
    """SipClient._send 方法测试"""

    @pytest.mark.asyncio
    async def test_send_success(self):
        """_send 正常流程（request_id 多路复用）"""
        client = SipClient(socket_path="/tmp/test-sip.sock")
        mock_writer = MockStreamWriter()

        # 使用队列让 reader_loop 等待 future 注册后再返回响应
        response_queue = asyncio.Queue()

        async def fake_readline():
            resp = await response_queue.get()
            return resp

        mock_reader = AsyncMock()
        mock_reader.readline = fake_readline

        async def fake_connect():
            client._connected = True
            client._reader = mock_reader
            client._writer = mock_writer
            client._reader_task = asyncio.create_task(client._reader_loop())

        with patch.object(client, "connect", fake_connect):
            client._connected = False

            # 启动 _send，然后注入响应
            async def send_and_respond():
                send_task = asyncio.create_task(
                    client._send({"method": "create_ua", "params": {}})
                )
                await asyncio.sleep(0)  # 让 _send 注册 future
                # 注入带 request_id 的响应
                await response_queue.put(make_response({"ua_id": "1001"}, req_id=1))
                return await send_task

            result = await send_and_respond()

            assert result == {"ua_id": "1001"}
            mock_writer.write.assert_called_once()
            await client.disconnect()

    @pytest.mark.asyncio
    async def test_send_error_response(self):
        """_send 处理错误响应"""
        client = SipClient(socket_path="/tmp/test-sip.sock")
        mock_writer = MockStreamWriter()
        response_queue = asyncio.Queue()

        async def fake_readline():
            return await response_queue.get()

        mock_reader = AsyncMock()
        mock_reader.readline = fake_readline

        async def fake_connect():
            client._connected = True
            client._reader = mock_reader
            client._writer = mock_writer
            client._reader_task = asyncio.create_task(client._reader_loop())

        with patch.object(client, "connect", fake_connect):
            client._connected = False

            # 启动 _send 任务
            send_task = asyncio.create_task(
                client._send({"method": "get_status", "params": {}})
            )
            # 等待足够的时间让 _send 获取锁并注册 future
            await asyncio.sleep(0.01)
            # 注入错误响应
            await response_queue.put(make_response({}, req_id=1, error="UA not found"))
            # 等待响应处理
            await asyncio.sleep(0.01)

            with pytest.raises(RuntimeError, match="UA not found"):
                await send_task
            await client.disconnect()

    @pytest.mark.asyncio
    async def test_send_timeout(self):
        """_send 超时"""
        client = SipClient(socket_path="/tmp/test-sip.sock")
        mock_writer = MockStreamWriter()

        # 模拟永不返回的 reader
        async def never_readline():
            await asyncio.sleep(999)

        mock_reader = AsyncMock()
        mock_reader.readline = never_readline

        async def fake_connect():
            client._connected = True
            client._reader = mock_reader
            client._writer = mock_writer
            client._reader_task = asyncio.create_task(client._reader_loop())

        with patch.object(client, "connect", fake_connect):
            client._connected = False

            with patch(
                "app.protocol.sip.sip_client.asyncio.wait_for",
                side_effect=asyncio.TimeoutError,
            ):
                with pytest.raises(TimeoutError, match="SipManager request timeout"):
                    await client._send({"method": "ping", "params": {}})
            await client.disconnect()

    @pytest.mark.asyncio
    async def test_send_broken_pipe(self):
        """_send 处理 BrokenPipeError（对端关闭）"""
        client = SipClient(socket_path="/tmp/test-sip.sock")
        mock_writer = MockStreamWriter()
        mock_writer.write.side_effect = BrokenPipeError("Broken pipe")

        async def fake_connect():
            client._connected = True
            client._reader = AsyncMock()
            client._writer = mock_writer
            client._reader_task = asyncio.create_task(client._reader_loop())

        with patch.object(client, "connect", fake_connect):
            client._connected = False

            with pytest.raises(BrokenPipeError):
                await client._send({"method": "ping", "params": {}})
            assert client._connected is False

    @pytest.mark.asyncio
    async def test_send_auto_reconnect(self):
        """_send 自动重连（_connected=False）"""
        client = SipClient(socket_path="/tmp/test-sip.sock")
        mock_writer = MockStreamWriter()
        response_queue = asyncio.Queue()

        async def fake_readline():
            return await response_queue.get()

        mock_reader = AsyncMock()
        mock_reader.readline = fake_readline

        async def fake_connect():
            client._connected = True
            client._reader = mock_reader
            client._writer = mock_writer
            client._reader_task = asyncio.create_task(client._reader_loop())

        with patch.object(client, "connect", fake_connect):
            client._connected = False

            async def send_and_respond():
                send_task = asyncio.create_task(
                    client._send({"method": "ping", "params": {}})
                )
                await asyncio.sleep(0)
                await response_queue.put(make_response({"status": "ok"}, req_id=1))
                return await send_task

            result = await send_and_respond()
            assert result == {"status": "ok"}
            await client.disconnect()

    @pytest.mark.asyncio
    async def test_concurrent_requests(self):
        """并发请求不串行化"""
        client = SipClient(socket_path="/tmp/test-sip.sock")
        mock_writer = MockStreamWriter()
        response_queue = asyncio.Queue()

        async def fake_readline():
            return await response_queue.get()

        mock_reader = AsyncMock()
        mock_reader.readline = fake_readline

        async def fake_connect():
            client._connected = True
            client._reader = mock_reader
            client._writer = mock_writer
            client._reader_task = asyncio.create_task(client._reader_loop())

        with patch.object(client, "connect", fake_connect):
            client._connected = False

            # 并发发送 5 个请求
            tasks = [
                asyncio.create_task(
                    client._send({"method": "ping", "params": {"i": i}})
                )
                for i in range(5)
            ]
            await asyncio.sleep(0)  # 让所有 _send 注册 future

            # 注入 5 个响应
            for i in range(1, 6):
                await response_queue.put(make_response({"req_num": i}, req_id=i))

            results = await asyncio.gather(*tasks)

            # 所有请求都应成功返回
            assert len(results) == 5
            # write 被调用 5 次（非串行）
            assert mock_writer.write.call_count == 5
            await client.disconnect()


class TestSipClientMethods:
    """SipClient 业务方法测试"""

    @pytest.mark.asyncio
    async def test_clear_signal_events(self, client):
        """跨用例隔离：clear_signal_events 必须带 ua_id 发到 manager。"""

        client._send = AsyncMock(return_value={"ua_id": "633000", "cleared": 4})
        result = await client.clear_signal_events("633000")
        assert result["cleared"] == 4
        client._send.assert_awaited_once_with(
            {"method": "clear_signal_events", "params": {"ua_id": "633000"}}
        )

    async def test_create_terminal(self):
        """create_terminal 方法"""
        client = SipClient()
        with patch.object(client, "_send", AsyncMock(return_value={"ua_id": "633000"})):
            result = await client.create_terminal(
                "633000", "ExampleSipPass01", "198.51.100.1:5060"
            )
            assert result == "633000"

    @pytest.mark.asyncio
    async def test_add_allowed_registrars(self):
        """设备级 registrar 白名单同步 RPC 的报文格式"""
        client = SipClient()
        mock_send = AsyncMock(return_value={"added": ["198.51.100.21:5060"]})
        with patch.object(client, "_send", mock_send):
            result = await client.add_allowed_registrars(["198.51.100.21:5060"])
        assert result["added"] == ["198.51.100.21:5060"]
        mock_send.assert_called_once_with({
            "method": "add_allowed_registrars",
            "params": {"registrars": ["198.51.100.21:5060"]},
        })

    @pytest.mark.asyncio
    async def test_make_call(self):
        """make_call 方法"""
        client = SipClient()
        with patch.object(
            client, "_send", AsyncMock(return_value={"call_id": "call-001"})
        ):
            result = await client.make_call("633000", "sip:1001@host")
            assert result == "call-001"

    @pytest.mark.asyncio
    async def test_destroy_terminal(self):
        """destroy_terminal 方法"""
        client = SipClient()
        mock_send = AsyncMock(return_value={})
        with patch.object(client, "_send", mock_send):
            await client.destroy_terminal("633000")
            mock_send.assert_called_once_with(
                {"method": "destroy_ua", "params": {"ua_id": "633000"}}
            )

    @pytest.mark.asyncio
    async def test_ping(self):
        """ping 方法"""
        client = SipClient()
        with patch.object(client, "_send", AsyncMock(return_value={"status": "ok"})):
            result = await client.ping()
            assert result["status"] == "ok"

    @pytest.mark.asyncio
    async def test_list_terminals(self):
        """list_terminals 方法"""
        client = SipClient()
        with patch.object(
            client, "_send", AsyncMock(return_value={"uas": [{"ua_id": "1001"}]})
        ):
            result = await client.list_terminals()
            assert len(result) == 1

    @pytest.mark.asyncio
    async def test_convenience_methods(self):
        """便捷方法测试"""
        client = SipClient()

        with patch.object(client, "_send", AsyncMock(return_value={"ua_id": "1001"})):
            result = await client.register_extension("1001", "pass", "host")
            assert result == "1001"

        with patch.object(client, "_send", AsyncMock(return_value={"call_id": "c1"})):
            result = await client.call_extension("1001", "1002", "host")
            assert result == "c1"

        with patch.object(client, "_send", AsyncMock(return_value={"call_id": "c2"})):
            result = await client.call_number("1001", "1002")
            assert result == "c2"


class TestSipClientLifecycle:
    """SipClient 生命周期测试"""

    @pytest.mark.asyncio
    async def test_disconnect_cleanup(self):
        """disconnect 应清理状态"""
        client = SipClient()
        mock_writer = MockStreamWriter()
        client._writer = mock_writer
        client._reader = MagicMock()
        client._connected = True

        await client.disconnect()

        assert client._connected is False
        assert client._reader is None
        assert client._writer is None
        assert mock_writer.closed is True

    @pytest.mark.asyncio
    async def test_double_disconnect_no_error(self):
        """重复 disconnect 不应报错"""
        client = SipClient()
        await client.disconnect()
        await client.disconnect()
