"""最小 SIP UAC（SIP 中继入局真机验证用）。

只实现测试台需要的子集：单次 ``INVITE`` → 1xx/``200`` → ``ACK`` → ``BYE``。
不依赖 SIPp / pjsua / 外部库；用于从测试主机向被测设备的外部 SIP 中继端口发起来话。
纯函数 ``build_invite`` / ``build_sdp`` / ``parse_status`` / ``parse_headers`` 可单测。

注意：本 UAC 只校验信令可达性与呼叫建立/释放，不发送 RTP 音频；
音频判定由设备侧 FXS/FXO 环路录音 + 应答端完成。
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
import time
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)

_STATUS_RE = re.compile(r"^SIP/2\.0\s+(\d{3})")
_HEADER_RE = re.compile(r"^([A-Za-z0-9\-]+):\s*(.*)$")
_TOTAG_RE = re.compile(r";\s*tag=([^;\s]+)", re.IGNORECASE)


def _rand_token() -> str:
    return f"{random.getrandbits(32):08x}"


def build_sdp(local_ip: str, rtp_port: int = 40000) -> str:
    return (
        "v=0\r\n"
        f"o=- {random.getrandbits(32)} 1 IN IP4 {local_ip}\r\n"
        "s=autotest\r\n"
        f"c=IN IP4 {local_ip}\r\n"
        "t=0 0\r\n"
        f"m=audio {rtp_port} RTP/AVP 8 0 101\r\n"
        "a=rtpmap:8 PCMA/8000\r\n"
        "a=rtpmap:0 PCMU/8000\r\n"
        "a=rtpmap:101 telephone-event/8000\r\n"
        "a=fmtp:101 0-16\r\n"
        "a=sendrecv\r\n"
    )


def parse_status(message: str) -> int:
    """返回 SIP 状态码；非响应消息返回 0。"""
    first = message.split("\r\n", 1)[0].split("\n", 1)[0].strip()
    match = _STATUS_RE.match(first)
    return int(match.group(1)) if match else 0


def parse_headers(message: str) -> dict[str, str]:
    """解析头部（小写键），首行忽略；重复头保留首个。"""
    headers: dict[str, str] = {}
    lines = message.replace("\r\n", "\n").split("\n")
    for line in lines[1:]:
        if not line.strip():
            break  # 头部结束
        if line.startswith(" ") or line.startswith("\t"):
            continue  # 续行（不支持折叠展开，跳过）
        match = _HEADER_RE.match(line)
        if match:
            key = match.group(1).lower()
            if key not in headers:
                headers[key] = match.group(2).strip()
    return headers


def extract_tag(header_value: str) -> str:
    match = _TOTAG_RE.search(header_value or "")
    return match.group(1) if match else ""


def _compact_via(headers: dict[str, str]) -> str:
    return headers.get("via", "")


def build_invite(
    *,
    local_ip: str,
    local_port: int,
    remote_host: str,
    remote_port: int,
    callee: str,
    caller: str,
    call_id: str,
    branch: str,
    from_tag: str,
    cseq: int,
    sdp: str,
    remote_domain: Optional[str] = None,
) -> str:
    domain = remote_domain or remote_host
    lines = [
        f"INVITE sip:{callee}@{domain} SIP/2.0",
        f"Via: SIP/2.0/UDP {local_ip}:{local_port};branch={branch};rport",
        f"From: <sip:{caller}@{local_ip}>;tag={from_tag}",
        f"To: <sip:{callee}@{domain}>",
        f"Call-ID: {call_id}",
        f"CSeq: {cseq} INVITE",
        f"Contact: <sip:{caller}@{local_ip}:{local_port}>",
        "Max-Forwards: 70",
        "Content-Type: application/sdp",
        f"Content-Length: {len(sdp.encode())}",
        "",
        sdp,
    ]
    return "\r\n".join(lines)


def _build_dialog_request(
    *,
    method: str,
    uri: str,
    local_ip: str,
    local_port: int,
    from_tag: str,
    to_header: str,
    call_id: str,
    cseq: int,
    caller: str,
    branch: str,
    rport: bool = False,
) -> str:
    """构造 ACK/BYE/CANCEL（除方法名与 branch 外字段完全一致）。"""
    lines = [
        f"{method} {uri} SIP/2.0",
        f"Via: SIP/2.0/UDP {local_ip}:{local_port};branch={branch}"
        + (";rport" if rport else ""),
        f"From: <sip:{caller}@{local_ip}>;tag={from_tag}",
        f"To: {to_header}",
        f"Call-ID: {call_id}",
        f"CSeq: {cseq} {method}",
        "Max-Forwards: 70",
        "Content-Length: 0",
        "",
        "",
    ]
    return "\r\n".join(lines)


def _build_response(request: str, status: int, reason: str, *, contact: Optional[str] = None) -> str:
    headers = parse_headers(request)
    first = request.split("\r\n", 1)[0].split("\n", 1)[0]
    method = first.split(" ", 1)[0] if first else ""
    # CSeq method 保留
    cseq = headers.get("cseq", "1 " + method)
    out = [
        f"SIP/2.0 {status} {reason}",
        f"Via: {_compact_via(headers)}" if _compact_via(headers) else "Via: SIP/2.0/UDP invalid",
        f"From: {headers.get('from', '')}",
        f"To: {headers.get('to', '')}" + ("" if ";tag=" in headers.get("to", "").lower() else f";tag={_rand_token()}"),
        f"Call-ID: {headers.get('call-id', '')}",
        f"CSeq: {cseq}",
    ]
    if contact:
        out.append(f"Contact: {contact}")
    out.append("Content-Length: 0")
    out.append("")
    out.append("")
    return "\r\n".join(out)


@dataclass
class SipCallResult:
    """INVITE 过程的可复核证据。"""

    answered: bool = False
    status: int = 0
    responses: list[int] = field(default_factory=list)
    provisional: list[int] = field(default_factory=list)
    auth_required: bool = False
    failed: bool = False
    remote_bye: bool = False
    call_id: str = ""
    error: str = ""
    raw_final: str = ""
    raw_responses: list[str] = field(default_factory=list)

    @property
    def local_play_codes(self) -> list[int]:
        """设备本地放音的错误码（``X-FS-Local-Play``）；非 0 表示未进入真实呼叫路由。"""
        codes: list[int] = []
        for raw in self.raw_responses:
            for line in raw.replace("\r\n", "\n").split("\n"):
                if line.lower().startswith("x-fs-local-play:"):
                    try:
                        code = int(line.split(":", 1)[1].strip())
                    except ValueError:
                        continue
                    if code not in codes:
                        codes.append(code)
        return codes


class _Datagram(asyncio.DatagramProtocol):
    def __init__(self, sink: asyncio.Queue):
        self.sink = sink
        self.error: Optional[Exception] = None

    def datagram_received(self, data: bytes, addr) -> None:
        self.sink.put_nowait((data, addr))

    def error_received(self, exc: Exception) -> None:
        self.error = exc


class SipUac:
    """单呼叫 SIP UAC。用法：``async with SipUac(local_ip) as uac: await uac.invite(...)``。"""

    def __init__(self, local_ip: str, *, rtp_port: int = 40000, sip_port: int = 0):
        self.local_ip = local_ip
        self.rtp_port = rtp_port
        self.local_port = sip_port
        self._transport: Optional[asyncio.DatagramTransport] = None
        self._sink: asyncio.Queue = asyncio.Queue()
        self._resp: asyncio.Queue = asyncio.Queue()
        self._proto: Optional[_Datagram] = None
        self._serve_task: Optional[asyncio.Task] = None
        self._closed = False
        # 对话状态
        self.call_id = ""
        self.from_tag = ""
        self.to_header = ""
        self.to_tag = ""
        self.cseq = 1
        self.caller = ""
        self.callee = ""
        self.remote_host = ""
        self.remote_port = 5060
        self.invite_uri = ""
        self.remote_uri = ""
        self.remote_contact = ""
        self.remote_bye = False
        self.local_port_actual = 0
        self._invite_branch = ""

    async def open(self) -> None:
        loop = asyncio.get_running_loop()
        self._proto = _Datagram(self._sink)
        self._transport, _ = await loop.create_datagram_endpoint(
            lambda: self._proto, local_addr=(self.local_ip, self.local_port)
        )
        self.local_port_actual = self._transport.get_extra_info("sockname")[1]
        self._serve_task = asyncio.create_task(self._serve())

    async def close(self) -> None:
        self._closed = True
        if self._serve_task:
            self._serve_task.cancel()
            try:
                await self._serve_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        if self._transport:
            self._transport.close()

    async def __aenter__(self) -> "SipUac":
        await self.open()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    async def _serve(self) -> None:
        """后台：SIP 响应入队；OPTIONS→200；BYE→200 并标记远端挂机。"""
        while not self._closed:
            try:
                data, addr = await asyncio.wait_for(self._sink.get(), 0.5)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                raise
            try:
                text = data.decode(errors="replace")
            except Exception:  # noqa: BLE001
                continue
            status = parse_status(text)
            if status:
                self._resp.put_nowait(text)
                continue
            first = text.split("\r\n", 1)[0].split("\n", 1)[0]
            if first.upper().startswith("OPTIONS"):
                self._send_to(_build_response(text, 200, "OK"), addr)
            elif first.upper().startswith("BYE"):
                self.remote_bye = True
                self._send_to(_build_response(text, 200, "OK"), addr)
            # 其它 in-dialog 请求（如 re-INVITE/INFO）不处理

    def _send_to(self, message: str, addr) -> None:
        if self._transport:
            self._transport.sendto(message.encode(), addr)

    def _send_remote(self, message: str) -> None:
        target = self.remote_contact or self.invite_uri
        m = re.match(r"sip:[^@>]+@([^;>\s:]+)(?::(\d+))?", target or "")
        host = m.group(1) if m else self.remote_host
        port = int(m.group(2)) if (m and m.group(2)) else self.remote_port
        self._send_to(message, (host, port))

    async def invite(
        self,
        remote_host: str,
        remote_port: int,
        *,
        callee: str,
        caller: str,
        timeout: float = 15.0,
        retransmit_interval: float = 0.5,
    ) -> SipCallResult:
        result = SipCallResult()
        if self._transport is None:
            await self.open()
        self.caller = caller
        self.callee = callee
        self.remote_host = remote_host
        self.remote_port = remote_port
        self.call_id = f"{_rand_token()}@{self.local_ip}"
        self.from_tag = _rand_token()
        self.cseq = 1
        self.invite_uri = f"sip:{callee}@{remote_host}"
        self.to_header = f"<sip:{callee}@{remote_host}>"
        self.to_tag = ""
        self.remote_contact = ""
        result.call_id = self.call_id

        sdp = build_sdp(self.local_ip, self.rtp_port)
        self._invite_branch = f"z9hG4bK{_rand_token()}"
        invite = build_invite(
            local_ip=self.local_ip,
            local_port=self.local_port_actual or self.local_port,
            remote_host=remote_host,
            remote_port=remote_port,
            callee=callee,
            caller=caller,
            call_id=self.call_id,
            branch=self._invite_branch,
            from_tag=self.from_tag,
            cseq=self.cseq,
            sdp=sdp,
        )
        addr = (remote_host, remote_port)
        self._send_to(invite, addr)

        deadline = time.monotonic() + timeout
        next_retx = time.monotonic() + retransmit_interval
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            wait = max(0.05, min(0.5, remaining))
            try:
                raw = await asyncio.wait_for(self._resp.get(), wait)
            except asyncio.TimeoutError:
                now = time.monotonic()
                if now >= next_retx and not result.answered:
                    self._send_to(invite, addr)  # INVITE 重传
                    next_retx = now + retransmit_interval * 2
                continue
            status = parse_status(raw)
            headers = parse_headers(raw)
            result.responses.append(status)
            result.raw_responses.append(raw if isinstance(raw, str) else raw.decode(errors="replace"))
            result.raw_final = raw
            # 更新对话
            if headers.get("to"):
                self.to_header = headers["to"]
                tag = extract_tag(headers["to"])
                if tag:
                    self.to_tag = tag
            if status and status < 200:
                result.provisional.append(status)
                continue
            # 终态
            result.status = status
            if status == 200:
                result.answered = True
                if headers.get("contact"):
                    self.remote_contact = headers["contact"].strip("<>").split(">")[0].strip("<")
                self._send_ack()
                return result
            if status in (401, 407):
                result.auth_required = True
                result.failed = True
                return result
            if status >= 300:
                result.failed = True
                return result
            # status==0 已在上面处理
        result.error = "timeout waiting for final response"
        result.failed = True
        return result

    def _dialog_fields(self, cseq: int) -> dict:
        """ACK/BYE/CANCEL 共用的对话字段。"""
        return dict(
            local_ip=self.local_ip,
            local_port=self.local_port_actual or self.local_port,
            from_tag=self.from_tag,
            to_header=self.to_header,
            call_id=self.call_id,
            cseq=cseq,
            caller=self.caller,
        )

    def _send_ack(self) -> None:
        ack = _build_dialog_request(
            method="ACK",
            uri=self.invite_uri,
            branch=f"z9hG4bK{_rand_token()}",
            **self._dialog_fields(self.cseq),
        )
        self._send_remote(ack)

    async def _await_final(self, method: str, statuses: set[int], timeout: float) -> bool:
        """等待与 request method 匹配的终态响应（CSeq 以方法名结尾）。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                raw = await asyncio.wait_for(
                    self._resp.get(), max(0.05, deadline - time.monotonic())
                )
            except asyncio.TimeoutError:
                return False
            headers = parse_headers(raw)
            if parse_status(raw) in statuses and headers.get("cseq", "").upper().endswith(method):
                return True
        return False

    async def cancel(self, timeout: float = 5.0) -> bool:
        """未收到终态时发 CANCEL（与 INVITE 同 branch / Call-ID / CSeq，方法改 CANCEL）。"""
        if not self.call_id or not self._invite_branch:
            return False
        cancel = _build_dialog_request(
            method="CANCEL",
            uri=self.invite_uri,
            branch=self._invite_branch,
            rport=True,
            **self._dialog_fields(self.cseq),
        )
        self._send_remote(cancel)
        return await self._await_final("CANCEL", {200, 487}, timeout)

    async def hangup(self, timeout: float = 5.0) -> bool:
        """发送 BYE；返回是否收到 200。"""
        if not self.call_id:
            return False
        bye = _build_dialog_request(
            method="BYE",
            uri=self.invite_uri,
            branch=f"z9hG4bK{_rand_token()}",
            **self._dialog_fields(self.cseq + 1),
        )
        self._send_remote(bye)
        return await self._await_final("BYE", {200}, timeout)
