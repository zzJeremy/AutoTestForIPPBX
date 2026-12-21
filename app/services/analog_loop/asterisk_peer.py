"""SIP 中继入局的对端发起（Asterisk trunk peer，AMI Originate）。

SIP 中继入局的前提：**呼入必须来自设备已配置的 SIP 中继对端**。PBX-6U 的
SIP 中继 gw255 `AST_1181_15082` 以 `outbound_proxy=198.51.100.9 ip_port=15082`
识别对端，因此测试主机上监听 `198.51.100.9:15082` 的 Asterisk 就是"中继侧
SIP 终端"：由它发起 INVITE，设备才会把呼叫当作该中继的入局呼叫（CDR `DirIn=255`）
并路由到 FXS。测试主机用随机源端口的裸 UAC 不满足这个前提，会被设备按
`public` 上下文拒答（`183 X-FS-Local-Play:503`）。

本模块只做三件事：

1. 通过 AMI（Asterisk Manager Interface）发起 `PJSIP/<被叫>@<endpoint>`；
2. 在不阻塞主流程的前提下跟踪该通道是否被设备应答（`Newstate` = `Up`）；
3. 需要时挂断该通道。

只依赖标准库（asyncio TCP）。AMI 口令不落库：运行时从本地 `manager.conf`
读取，或用环境变量 `ANALOG_RIG_AMI_SECRET` 注入。
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

DEFAULT_AMI_CONF = "/opt/autotest-trunk-peer/conf/manager.conf"
DEFAULT_AMI_HOST = "127.0.0.1"
DEFAULT_AMI_PORT = 5038
DEFAULT_AMI_USER = "autotest"

_SECRET_RE = re.compile(r"^secret\s*=\s*(.+)$", re.MULTILINE)


def read_ami_secret(path: str = DEFAULT_AMI_CONF) -> str:
    """从本地 Asterisk manager.conf 读 AMI 口令（不入库、不进日志）。"""

    import os

    env = os.environ.get("ANALOG_RIG_AMI_SECRET")
    if env:
        return env
    try:
        text = Path(path).read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""
    match = _SECRET_RE.search(text)
    return match.group(1).strip() if match else ""


@dataclass
class OriginateResult:
    """一次 AMI Originate 的可复核结果。"""

    action_id: str = ""
    accepted: bool = False
    message: str = ""
    channel: str = ""
    unique_id: str = ""
    caller_id: str = ""
    answered: bool = False          # 对端（设备）已 200 OK
    answered_after: float = 0.0
    hangup_cause: str = ""
    dial_status: str = ""
    error: str = ""
    events: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "action_id": self.action_id,
            "accepted": self.accepted,
            "message": self.message,
            "channel": self.channel,
            "unique_id": self.unique_id,
            "caller_id": self.caller_id,
            "answered": self.answered,
            "answered_after": round(self.answered_after, 2),
            "hangup_cause": self.hangup_cause,
            "dial_status": self.dial_status,
            "error": self.error,
            "events": self.events[:20],
        }


class AmiError(RuntimeError):
    """AMI 协议/连接错误。"""


class AmiClient:
    """最小 AMI 客户端（登录 / Originate / 跟踪应答 / Hangup）。"""

    def __init__(
        self,
        *,
        host: str = DEFAULT_AMI_HOST,
        port: int = DEFAULT_AMI_PORT,
        username: str = DEFAULT_AMI_USER,
        secret: str = "",
    ):
        self.host = host
        self.port = int(port)
        self.username = username
        self.secret = secret
        self._reader: Optional[asyncio.StreamReader] = None
        self._writer: Optional[asyncio.StreamWriter] = None

    async def connect(self, timeout: float = 5.0) -> None:
        self._reader, self._writer = await asyncio.wait_for(
            asyncio.open_connection(self.host, self.port), timeout
        )
        banner = await asyncio.wait_for(self._reader.readline(), timeout)
        if b"Call Manager" not in banner:
            raise AmiError(f"unexpected AMI banner: {banner!r}")
        reply = await self.command(
            {
                "Action": "Login",
                "Username": self.username,
                "Secret": self.secret,
            }
        )
        if reply.get("Response") != "Success":
            raise AmiError("AMI login failed: " + reply.get("Message", "unknown"))

    async def close(self) -> None:
        if self._writer is not None:
            try:
                self._writer.write(b"Action: Logoff\r\n\r\n")
                await self._writer.drain()
            except Exception:  # noqa: BLE001 - 关闭阶段忽略
                pass
            self._writer.close()
        self._writer = None
        self._reader = None

    async def __aenter__(self) -> "AmiClient":
        await self.connect()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    async def _read_block(self, timeout: float) -> dict[str, str]:
        if self._reader is None:
            raise AmiError("AMI not connected")
        out: dict[str, str] = {}
        while True:
            line = await asyncio.wait_for(self._reader.readline(), timeout)
            if not line:
                break
            text = line.decode(errors="replace").strip()
            if not text:
                break
            if ":" in text:
                key, value = text.split(":", 1)
                out[key.strip()] = value.strip()
        return out

    async def _write_action(self, action: dict[str, Any]) -> None:
        if self._writer is None:
            raise AmiError("AMI not connected")
        payload = "".join(f"{k}: {v}\r\n" for k, v in action.items()) + "\r\n"
        self._writer.write(payload.encode())
        await self._writer.drain()

    async def command(self, action: dict[str, Any], *, timeout: float = 8.0) -> dict[str, str]:
        """发送一个动作并读取它的回复（事件先暂存丢弃）。"""

        await self._write_action(action)
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AmiError("timeout waiting for AMI response")
            block = await self._read_block(min(remaining, 2.0))
            if block.get("Response"):
                return block

    async def originate(
        self,
        *,
        channel: str,
        caller_id: str,
        timeout_ms: int = 30000,
        capture_timeout: float = 6.0,
    ) -> OriginateResult:
        """发起呼叫，返回"已受理 + 通道名"，不阻塞等待对端应答。

        对端是否应答由 :meth:`wait_up` 跟踪（可在主流程做线路状态校验时并发进行）。
        """

        result = OriginateResult(action_id=f"rig{int(time.time() * 1000) % 1000000}")
        started = time.monotonic()
        await self._write_action(
            {
                "Action": "Originate",
                "ActionID": result.action_id,
                "Channel": channel,
                "Application": "Echo",
                "Async": "true",
                "CallerID": f'"{caller_id}" <{caller_id}>',
                "Timeout": int(timeout_ms),
            }
        )
        deadline = started + max(capture_timeout, 1.0)
        while time.monotonic() < deadline:
            block = await self._read_block(max(0.05, deadline - time.monotonic()))
            name = block.get("Event", "")
            if name:
                result.events.append(name)
            if block.get("Response"):
                result.accepted = block.get("Response") == "Success"
                result.message = block.get("Message", "")
                if not result.accepted:
                    result.error = result.message or "originate rejected"
                    return result
                continue
            if name in ("Newchannel", "DialBegin", "DialState", "Newstate"):
                chan = block.get("Channel", "") or block.get("DestChannel", "")
                if chan and not result.channel:
                    result.channel = chan
                result.unique_id = result.unique_id or block.get("Uniqueid", "") or block.get(
                    "DestUniqueid", ""
                )
                result.caller_id = result.caller_id or block.get("CallerIDNum", "")
                if result.channel:
                    # 已拿到通道名即可返回；应答事件留给 wait_up 消费
                    break
            if name == "Hangup" and (not result.channel or block.get("Channel") == result.channel):
                result.hangup_cause = block.get("Cause", "")
                result.error = f"channel hung up before answer (cause={result.hangup_cause})"
                return result
        if not result.channel:
            # 已受理但没抓到通道事件：用发起参数推断，后续跟踪仍可用
            result.channel = channel
        return result

    async def wait_up(self, channel: str, *, timeout: float = 20.0) -> tuple[bool, float, str]:
        """等待指定通道被应答（``Newstate`` = ``Up``）。

        返回 ``(answered, elapsed, cause)``；挂断/超时 ``answered=False``。
        """

        started = time.monotonic()
        deadline = started + timeout
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            try:
                block = await self._read_block(max(0.1, min(remaining, 2.0)))
            except asyncio.TimeoutError:
                continue
            name = block.get("Event", "")
            if name == "Newstate" and block.get("Channel", "").startswith(channel):
                if block.get("ChannelStateDesc") == "Up":
                    return True, time.monotonic() - started, ""
            elif name == "Hangup" and block.get("Channel", "").startswith(channel):
                return False, time.monotonic() - started, block.get("Cause", "")
            elif name == "DialEnd" and block.get("DialStatus") in ("ANSWER",):
                return True, time.monotonic() - started, ""
        return False, time.monotonic() - started, "timeout"

    async def hangup(self, channel: str, *, timeout: float = 5.0) -> bool:
        if not channel:
            return False
        try:
            reply = await self.command(
                {"Action": "Hangup", "Channel": channel}, timeout=timeout
            )
        except AmiError:
            return False
        message = reply.get("Message", "")
        return reply.get("Response") == "Success" or "not found" in message.lower()
