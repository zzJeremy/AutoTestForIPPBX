"""FreeSWITCH ESL 客户端（经 SSH direct-tcpip 通道）。

设备的 sshd 配了 ``MaxSessions 1``，且 8021 只对本机开放（LAN 直连被 ACL 拒绝），
因此统一走：**一条 SSH 连接 + 一个 direct-tcpip 通道到 127.0.0.1:8021**。

只实现本测试台需要的子集：``api`` / ``bgapi`` / ``events plain``。
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Optional

import asyncssh

logger = logging.getLogger(__name__)

_HEADER_RE = re.compile(rb"Content-Length:\s*(\d+)", re.IGNORECASE)


class EslError(RuntimeError):
    pass


class EslClient:
    """最小 ESL 客户端。

    事件和命令回复共用一条流：读消息时按 Content-Type 区分，事件进 ``self.events``，
    回复返回给调用方。所有命令串行执行（加锁），避免回复错位。
    """

    def __init__(
        self,
        ssh: asyncssh.SSHClientConnection,
        *,
        password: str,
        host: str = "127.0.0.1",
        port: int = 8021,
        event_buffer: int = 5000,
    ):
        self._ssh = ssh
        self._password = password
        self._host = host
        self._port = port
        self._event_buffer = event_buffer
        self.events: list[dict[str, str]] = []
        self._reader: Optional[asyncio.StreamReader] = None
        self._writer: Optional[asyncio.StreamWriter] = None
        self._lock = asyncio.Lock()
        self._connected = False

    @property
    def connected(self) -> bool:
        return self._connected

    async def connect(self, timeout: float = 10.0) -> None:
        self._reader, self._writer = await asyncio.wait_for(
            self._ssh.open_connection(self._host, self._port), timeout
        )
        first = await self._read_message(timeout)
        if first is None or "auth/request" not in first["head"]:
            raise EslError(f"unexpected ESL banner: {first}")
        await self._send(f"auth {self._password}")
        reply = await self._read_auth_reply(timeout)
        if "+OK" not in (reply or ""):
            raise EslError("ESL auth failed")
        self._connected = True

    async def _read_auth_reply(self, timeout: float) -> str:
        """auth 的 +OK 在 command/reply 头部，不在 body，需整条消息判断。"""

        return await self._read_reply(timeout, with_head=True) or ""

    async def close(self) -> None:
        self._connected = False
        try:
            if self._writer is not None:
                self._writer.close()
        except Exception:  # noqa: BLE001 - 关闭失败不影响后续清理
            pass
        self._reader = None
        self._writer = None

    # ---- 底层读写 ----

    async def _send(self, line: str) -> None:
        if self._writer is None:
            raise EslError("ESL not connected")
        self._writer.write(line.encode() + b"\n\n")
        try:
            await self._writer.drain()
        except (ConnectionResetError, BrokenPipeError) as exc:
            raise EslError("ESL connection lost") from exc

    async def _read_message(self, timeout: float) -> Optional[dict[str, str]]:
        if self._reader is None:
            raise EslError("ESL not connected")
        try:
            header = await asyncio.wait_for(self._reader.readuntil(b"\n\n"), timeout)
        except asyncio.TimeoutError:
            return None
        except asyncio.IncompleteReadError as exc:
            raise EslError("ESL connection closed") from exc
        match = _HEADER_RE.search(header)
        length = int(match.group(1)) if match else 0
        body = b""
        if length:
            body = await asyncio.wait_for(self._reader.readexactly(length), timeout)
        return {
            "head": header.decode(errors="ignore").strip(),
            "body": body.decode(errors="ignore"),
        }

    @staticmethod
    def _parse_event(body: str) -> dict[str, str]:
        event: dict[str, str] = {}
        for line in body.splitlines():
            if ":" in line:
                key, value = line.split(":", 1)
                event[key.strip()] = value.strip()
        return event

    def _push_if_event(self, message: dict[str, str]) -> bool:
        """事件消息入缓冲并返回 True；非事件返回 False。"""
        if "text/event-plain" in message["head"]:
            self._push_event(self._parse_event(message["body"]))
            return True
        return False

    async def _read_reply(self, timeout: float, *, with_head: bool = False) -> Optional[str]:
        """读到命令回复为止；期间收到的事件入缓冲。

        ``with_head=True`` 时连同头部一起返回（auth 的 +OK 在头部）。
        """
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            remaining = max(0.01, deadline - asyncio.get_running_loop().time())
            message = await self._read_message(remaining)
            if message is None:
                return None
            head = message["head"]
            if self._push_if_event(message):
                continue
            if "api/response" in head or "command/reply" in head:
                return head + "\n" + message["body"] if with_head else message["body"]
            if "text/disconnect" in head and not with_head:
                self._connected = False
                return message["body"]
            logger.debug("ESL ignore message: %s", head[:120])

    def _push_event(self, event: dict[str, str]) -> None:
        self.events.append(event)
        if len(self.events) > self._event_buffer:
            del self.events[: len(self.events) - self._event_buffer]

    # ---- 公共 API ----

    async def api(self, command: str, timeout: float = 8.0) -> str:
        async with self._lock:
            await self._send(f"api {command}")
            return await self._read_reply(timeout) or ""

    async def bgapi(self, command: str, timeout: float = 8.0) -> str:
        async with self._lock:
            await self._send(f"bgapi {command}")
            return await self._read_reply(timeout) or ""

    async def subscribe(self, names: str, timeout: float = 5.0) -> None:
        async with self._lock:
            await self._send(f"events plain {names}")
            await self._read_reply(timeout)

    async def drain(self, seconds: float = 0.2) -> list[dict[str, str]]:
        """后台把已到达事件读进缓冲（不阻塞命令回复）。

        共享 rig 下多端口并发调用 ``drain`` 与 ``api``/``bgapi`` 共用同一条
        ESL 流；所有读取必须串行在 ``_lock`` 内，否则 drain 会抢走另一端口
        命令的回复消息。drain 持有锁的时间上界为 ``seconds``（调用方均传
        0.1–0.15s），命令队列最多等待该时长。
        """
        async with self._lock:
            deadline = asyncio.get_running_loop().time() + seconds
            while asyncio.get_running_loop().time() < deadline:
                remaining = max(0.01, deadline - asyncio.get_running_loop().time())
                message = await self._read_message(min(remaining, 0.2))
                if message is None:
                    continue
                if self._push_if_event(message):
                    continue
        return list(self.events)


async def read_esl_password(ssh: asyncssh.SSHClientConnection, path: str) -> str:
    """从设备 event_socket 配置读口令（避免把口令写进仓库）。"""

    result = await ssh.run(
        f"grep -o 'name=\"password\" value=\"[^\"]*\"' {path} | head -1", check=False
    )
    text = (result.stdout or "").strip()
    match = re.search(r'value="([^"]*)"', text)
    if not match:
        raise EslError(f"cannot read ESL password from {path}")
    return match.group(1)
