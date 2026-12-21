"""
SIP 客户端
FastAPI 进程中使用，通过 Unix Socket 与 SipManager 通信
"""

import asyncio
import json
import logging
from typing import Optional

logger = logging.getLogger(__name__)


class SipClient:
    """
    FastAPI 进程中的 SIP 客户端。
    通过 Unix Socket 与 SipManager 通信。

    使用 request_id 多路复用，支持并发请求不串行化。

    使用方式:
        client = SipClient()
        await client.connect()
        ua_id = await client.create_terminal("633000", "ExampleSipPass01", "198.51.100.1:5060")
        call_id = await client.make_call("633000", "sip:633001@198.51.100.1")
    """

    def __init__(self, socket_path: str = "/run/sipp/manager.sock"):
        self.socket_path = socket_path
        self._reader: Optional[asyncio.StreamReader] = None
        self._writer: Optional[asyncio.StreamWriter] = None
        self._connected = False
        self._write_lock = asyncio.Lock()
        self._id_lock = asyncio.Lock()
        self._request_id = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._reader_task: Optional[asyncio.Task] = None

    async def connect(self):
        """连接到 SipManager"""
        try:
            self._reader, self._writer = await asyncio.open_unix_connection(
                self.socket_path
            )
            self._connected = True
            self._reader_task = asyncio.create_task(self._reader_loop())
            logger.info(f"Connected to SipManager at {self.socket_path}")
        except Exception as e:
            self._connected = False
            logger.warning(f"Failed to connect to SipManager: {e}")
            # Don't raise — let callers handle None client gracefully

    async def disconnect(self):
        """断开连接"""
        self._connected = False
        if self._reader_task:
            self._reader_task.cancel()
            try:
                await self._reader_task
            except asyncio.CancelledError:
                pass
            self._reader_task = None
        # 取消所有等待中的请求
        for req_id, future in self._pending.items():
            if not future.done():
                future.set_exception(ConnectionError("Disconnected"))
        self._pending.clear()
        if self._writer:
            try:
                self._writer.close()
                await self._writer.wait_closed()
            except Exception:
                pass
        self._reader = None
        self._writer = None

    async def _reader_loop(self):
        """后台读取循环 — 分发响应到等待中的 Future"""
        try:
            while self._connected:
                response_data = await self._reader.readline()
                if not response_data:
                    # 连接关闭
                    break
                try:
                    response = json.loads(response_data.decode("utf-8"))
                except json.JSONDecodeError:
                    logger.warning("Invalid JSON from SipManager, skipping")
                    continue

                # OCR-SIP-M6 修复：验证响应结构
                if not isinstance(response, dict):
                    logger.warning(f"Non-dict response from SipManager: {type(response)}")
                    continue

                req_id = response.get("request_id")
                if req_id is not None and req_id in self._pending:
                    future = self._pending.pop(req_id)
                    if not future.done():
                        future.set_result(response)
                else:
                    logger.debug(f"Response for unknown request_id: {req_id}")
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error(f"Reader loop error: {e}")
        finally:
            # 连接关闭时，取消所有等待中的请求
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(ConnectionError("Connection lost"))
            self._pending.clear()
            self._connected = False

    async def _send(self, request: dict, _max_retries: int = 3) -> dict:
        """发送请求并等待响应（request_id 多路复用，支持并发）

        自动重连：连接断开时尝试重连（最多 _max_retries 次，指数退避）。
        """
        last_error = None
        for attempt in range(_max_retries + 1):
            # 检查连接状态，必要时重连
            if not self._connected:
                await self.connect()
            if not self._connected:
                raise RuntimeError("SipManager not available")

            # 原子分配 request_id
            # OCR-SIP-M2 修复：不修改调用者的 request 字典
            request_copy = dict(request)
            async with self._id_lock:
                self._request_id += 1
                req_id = self._request_id
                request_copy["request_id"] = req_id

            loop = asyncio.get_running_loop()
            future: asyncio.Future = loop.create_future()
            self._pending[req_id] = future

            try:
                data = json.dumps(request_copy).encode("utf-8") + b"\n"
                async with self._write_lock:
                    self._writer.write(data)
                    await self._writer.drain()

                response = await asyncio.wait_for(future, timeout=30.0)

                # 检查响应中的错误
                if "error" in response:
                    raise RuntimeError(f"SipManager error: {response['error']}")

                return response.get("result", response)

            except asyncio.TimeoutError:
                self._pending.pop(req_id, None)
                raise TimeoutError("SipManager request timeout")
            except (ConnectionError, BrokenPipeError, OSError) as e:
                self._connected = False
                self._pending.pop(req_id, None)
                last_error = e
                if attempt < _max_retries:
                    # 指数退避: 100ms, 500ms, 1000ms
                    delay = min(0.1 * (5 ** attempt), 1.0)
                    logger.warning(f"Connection lost (attempt {attempt + 1}/{_max_retries + 1}), "
                                   f"reconnecting in {delay:.1f}s: {e}")
                    await asyncio.sleep(delay)
                    continue
                raise
            except RuntimeError:
                self._pending.pop(req_id, None)
                raise
            except Exception:
                self._pending.pop(req_id, None)
                raise

        # Should not reach here, but just in case
        raise RuntimeError(f"SipManager not available after {_max_retries + 1} attempts: {last_error}")

    # ---- SIP 操作方法 ----

    @staticmethod
    def _params(ua_id: str, call_id: str | None = None, **extra) -> dict:
        """构造 RPC params：ua_id 必带，call_id 仅在非 None 时附带。"""
        params = {"ua_id": ua_id, **extra}
        if call_id is not None:
            params["call_id"] = call_id
        return params

    async def add_allowed_registrars(self, registrars: list[str]) -> dict:
        """执行前把设备级 registrar 同步到 SipManager 服务白名单。

        与 SipTerminalPlugin.setup() 中本地白名单扩充成对，避免本地放行后
        create_ua 仍被服务端拒绝。
        """
        return await self._send({
            "method": "add_allowed_registrars",
            "params": {"registrars": list(registrars)},
        })

    async def create_terminal(self, extension: str, password: str,
                               registrar: str, **kwargs) -> str:
        """创建 SIP 终端并注册"""
        request = {
            "method": "create_ua",
            "params": {
                "ua_id": extension,
                "config": {
                    "registrar": registrar,
                    "username": extension,
                    "password": password,
                    **kwargs
                }
            }
        }
        result = await self._send(request)
        return result.get("ua_id", extension)

    async def create_terminal_batch(self, terminals: list[dict], concurrency: int = 50) -> dict:
        """批量创建 SIP 终端并注册

        Args:
            terminals: 终端配置列表，每个元素包含 extension, password, registrar 等
            concurrency: 最大并发数

        Returns:
            {"ua_ids": [...], "success_count": int, "fail_count": int}
        """
        configs = []
        for t in terminals:
            extension = t.get("extension", "")
            configs.append({
                "ua_id": extension,
                "config": {
                    "registrar": t.get("registrar", ""),
                    "username": extension,
                    "password": t.get("password", ""),
                    "local_port": t.get("local_port", 0),
                    "use_tls": t.get("use_tls", False),
                    "display_name": t.get("display_name", ""),
                }
            })

        request = {
            "method": "create_ua_batch",
            "params": {
                "configs": configs,
                "concurrency": concurrency,
            }
        }
        result = await self._send(request)
        return result

    async def destroy_terminal_batch(self, ua_ids: list[str], concurrency: int = 50) -> dict:
        """批量销毁 SIP 终端

        Args:
            ua_ids: UA ID 列表
            concurrency: 最大并发数

        Returns:
            {"success_count": int, "fail_count": int}
        """
        request = {
            "method": "destroy_ua_batch",
            "params": {
                "ua_ids": ua_ids,
                "concurrency": concurrency,
            }
        }
        result = await self._send(request)
        return result

    async def destroy_terminal(self, ua_id: str) -> None:
        """销毁 SIP 终端"""
        await self._send({
            "method": "destroy_ua",
            "params": {"ua_id": ua_id}
        })

    async def make_call(self, from_ua: str, to_uri: str) -> str:
        """发起呼叫"""
        request = {
            "method": "make_call",
            "params": {
                "from_ua": from_ua,
                "to_uri": to_uri
            }
        }
        result = await self._send(request)
        return result.get("call_id")

    async def hangup(self, ua_id: str, call_id: str | None = None) -> None:
        """挂断呼叫"""
        await self._send({"method": "hangup_call", "params": self._params(ua_id, call_id)})

    async def answer(self, ua_id: str, call_id: str | None = None) -> None:
        """接听呼叫"""
        await self._send({"method": "answer_call", "params": self._params(ua_id, call_id)})

    async def send_dtmf(self, ua_id: str, digits: str, call_id: str | None = None) -> None:
        """发送 DTMF"""
        await self._send({
            "method": "send_dtmf",
            "params": self._params(ua_id, call_id, digits=digits),
        })

    async def hold(self, ua_id: str, call_id: str | None = None) -> None:
        """保持呼叫"""
        await self._send({"method": "hold_call", "params": self._params(ua_id, call_id)})

    async def unhold(self, ua_id: str, call_id: str | None = None) -> None:
        """取消保持"""
        await self._send({"method": "unhold_call", "params": self._params(ua_id, call_id)})

    async def transfer(self, ua_id: str, target: str, call_id: str | None = None) -> None:
        """盲转"""
        await self._send({
            "method": "transfer_call",
            "params": self._params(ua_id, call_id, target=target),
        })

    async def get_signal_events(self, ua_id: str) -> dict:
        """获取指定 UA 的 SIP 信令事件与本次呼叫 DTMF 收号。"""
        result = await self._send({"method": "get_signal_events", "params": {"ua_id": ua_id}})
        if isinstance(result, dict):
            return {
                "events": result.get("events", []) or [],
                "dtmf_digits": result.get("dtmf_digits", []) or [],
            }
        return {"events": result or [], "dtmf_digits": []}

    async def clear_signal_events(self, ua_id: str) -> dict:
        """清除指定 UA 留存的信令事件（跨用例隔离）。"""

        result = await self._send(
            {"method": "clear_signal_events", "params": {"ua_id": ua_id}}
        )
        return result if isinstance(result, dict) else {}

    async def get_media_stats(self, ua_id: str) -> dict:
        """获取指定 UA 的 RTP 媒体统计（F017）

        Returns:
            {"audio_tx_packets": int, "audio_rx_packets": int,
             "audio_tx_bytes": int, "audio_rx_bytes": int,
             "audio_loss_rate": float, "media_active": bool}
        """
        return await self._send({
            "method": "get_media_stats",
            "params": {"ua_id": ua_id}
        })

    async def list_terminals(self) -> list:
        """列出所有终端"""
        result = await self._send({"method": "list_uas", "params": {}})
        return result.get("uas", [])

    async def get_status(self, ua_id: str) -> dict:
        """获取终端状态"""
        return await self._send({
            "method": "get_ua_status",
            "params": {"ua_id": ua_id}
        })

    async def ping(self) -> dict:
        """心跳检测"""
        return await self._send({"method": "ping", "params": {}})

    async def get_keepalive_stats(self) -> dict:
        """R-01-A：读取 SipManager 的 pjsua2 keepalive/RSS/回收状态快照。"""
        return await self._send({"method": "get_keepalive_stats", "params": {}})

    async def set_busy(self, busy: bool = True) -> dict:
        """R-01-A：批次占用信号（busy=True 置位，False 释放）。"""
        method = "set_busy" if busy else "release_busy"
        return await self._send({"method": method, "params": {}})

    # ---- 便捷方法 ----

    async def register_extension(self, extension: str, password: str,
                                  registrar: str) -> str:
        """注册分机"""
        return await self.create_terminal(extension, password, registrar)

    async def call_extension(self, from_ext: str, to_ext: str,
                              registrar: str) -> str:
        """呼叫分机"""
        to_uri = f"sip:{to_ext}@{registrar}"
        return await self.make_call(from_ext, to_uri)

    async def call_number(self, from_ext: str, number: str) -> str:
        """呼叫号码"""
        # 如果 number 已经包含 sip: 前缀则不再添加
        if not number.startswith("sip:"):
            to_uri = f"sip:{number}"
        else:
            to_uri = number
        return await self.make_call(from_ext, to_uri)


class SipClientPool:
    """SIP 客户端连接池

    管理多个 SipClient 实例，支持并发请求。
    使用轮询策略分配请求到不同连接。
    支持健康检查和自动补充死连接（自愈）。

    使用方式:
        pool = SipClientPool(pool_size=10)
        await pool.connect()
        client = await pool.get_client()
        result = await client.create_terminal(...)
    """

    def __init__(self, pool_size: int = 10, socket_path: str = "/run/sipp/manager.sock"):
        """初始化连接池

        Args:
            pool_size: 连接池大小
            socket_path: Unix Socket 路径
        """
        self._pool_size = pool_size
        self._socket_path = socket_path
        self._clients: list[SipClient] = []
        self._semaphore = asyncio.Semaphore(pool_size)
        self._round_robin = 0
        self._connected = False

    async def connect(self) -> None:
        """初始化所有连接"""
        if self._connected:
            return

        logger.info(f"Connecting SipClientPool with {self._pool_size} connections")
        for i in range(self._pool_size):
            client = SipClient(socket_path=self._socket_path)
            await client.connect()
            if client._connected:
                self._clients.append(client)
            else:
                logger.warning(f"Failed to connect client {i} in pool")

        if not self._clients:
            raise RuntimeError("No clients connected in pool")

        self._connected = True
        logger.info(f"SipClientPool connected with {len(self._clients)} clients")

    async def disconnect(self) -> None:
        """断开所有连接"""
        self._connected = False
        for client in self._clients:
            try:
                await client.disconnect()
            except Exception as e:
                logger.warning(f"Error disconnecting client: {e}")
        self._clients.clear()
        logger.info("SipClientPool disconnected")

    async def _prune_dead(self) -> int:
        """剔除并断开死连接，返回剔除数量。"""
        alive = []
        for c in self._clients:
            if c._connected:
                alive.append(c)
            else:
                try:
                    await c.disconnect()
                except Exception:
                    pass
        dead_count = len(self._clients) - len(alive)
        if dead_count > 0:
            logger.info(f"Removing {dead_count} dead connections from pool")
        self._clients = alive
        return dead_count

    async def _fill_pool(self) -> int:
        """补足到目标池大小，返回新增连接数。"""
        deficit = self._pool_size - len(self._clients)
        if deficit <= 0:
            return 0
        logger.info(f"Replenishing {deficit} connections to pool")
        added = 0
        for _ in range(deficit):
            client = SipClient(socket_path=self._socket_path)
            await client.connect()
            if client._connected:
                self._clients.append(client)
                added += 1
        return added

    async def _replenish(self) -> None:
        """补充死连接（自愈机制）

        剔除已断开的连接，补充新连接到目标池大小。
        """
        if not self._connected:
            return
        await self._prune_dead()
        await self._fill_pool()

    async def health_check(self) -> dict:
        """健康检查：ping 所有连接，剔除死连接并补充

        Returns:
            {"alive": int, "dead": int, "replenished": int}
        """
        if not self._connected:
            return {"alive": 0, "dead": 0, "replenished": 0}

        dead_count = await self._prune_dead()
        replenished = await self._fill_pool()
        result = {"alive": len(self._clients), "dead": dead_count, "replenished": replenished}
        logger.info(f"Health check: {result}")
        return result

    async def get_client(self) -> SipClient:
        """获取可用客户端（轮询策略 + 自愈）

        跳过已断开的连接，必要时触发补充。

        Returns:
            SipClient 实例

        Raises:
            RuntimeError: 连接池未初始化或无可用连接
        """
        if not self._connected or not self._clients:
            raise RuntimeError("SipClientPool not connected")

        async with self._semaphore:
            # 跳过已断开的连接
            for _ in range(len(self._clients)):
                client = self._clients[self._round_robin % len(self._clients)]
                self._round_robin += 1
                if client._connected:
                    return client

            # 所有连接都断开了，尝试自愈
            logger.warning("All connections in pool are dead, attempting replenish")
            await self._replenish()

            if not self._clients:
                raise RuntimeError("SipClientPool: no healthy connections after replenish")

            client = self._clients[0]
            self._round_robin += 1
            return client

    async def create_terminal_batch(self, terminals: list[dict], concurrency: int = 50) -> dict:
        """批量创建终端（使用连接池）

        Args:
            terminals: 终端配置列表
            concurrency: 最大并发数

        Returns:
            {"ua_ids": [...], "success_count": int, "fail_count": int}
        """
        if not self._connected:
            raise RuntimeError("SipClientPool not connected")

        # 使用单个客户端发送批量请求（服务端会并行处理）
        client = await self.get_client()
        return await client.create_terminal_batch(terminals, concurrency=concurrency)

    async def destroy_terminal_batch(self, ua_ids: list[str], concurrency: int = 50) -> dict:
        """批量销毁终端（使用连接池）

        Args:
            ua_ids: UA ID 列表
            concurrency: 最大并发数

        Returns:
            {"success_count": int, "fail_count": int}
        """
        if not self._connected:
            raise RuntimeError("SipClientPool not connected")

        client = await self.get_client()
        return await client.destroy_terminal_batch(ua_ids, concurrency=concurrency)

    @property
    def pool_size(self) -> int:
        """当前连接池大小"""
        return len(self._clients)

    @property
    def is_connected(self) -> bool:
        """是否已连接"""
        return self._connected
