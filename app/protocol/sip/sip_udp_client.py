"""
Pure Python SIP UDP Client
Zero dependencies - uses only asyncio + sockets for SIP operations.

DEPRECATED (方案 B): 本模块仅作为信令探针保留，不支持 DTMF/媒体/补充业务。
新功能请勿在此添加，统一走 pjsua2 路径 (M1-M8)。退场条件见 ADR-003。

Supports:
- REGISTER with digest authentication
- INVITE / 200 OK / ACK / BYE call flow
- Incoming call detection (UAS mode)
- Proper SIP dialog management

Usage:
    client = SipUdpClient()
    await client.register("7634999", "ExampleSipPass01", "198.51.100.1:5060")
    await client.invite("634999", "634998", "198.51.100.1:5060")
    await client.hangup()
"""

import asyncio
import hashlib
import inspect
import logging
import random
import re
import secrets
import socket
from dataclasses import dataclass, field
from typing import Callable, Optional

logger = logging.getLogger(__name__)

# 报文热路径使用的正则：模块级预编译，避免每条报文重复 compile。
_STATUS_CODE_RE = re.compile(r"SIP/2.0 (\d+)")
_FOLDED_LINE_RE = re.compile(r"\r\n[\t ]")
_TAG_RE = re.compile(r"tag=([^;\s]+)")
_VIA_BRANCH_RE = re.compile(r"branch=([^;]+)")
_CONTACT_TRANSPORT_RE = re.compile(r";transport=\w+")
_DIGEST_PARAM_RE = re.compile(r'(realm|nonce|qop|opaque|algorithm)="([^"]*)"')
_DIGEST_PARAM_ORDER = ("realm", "nonce", "qop", "opaque", "algorithm")


class _SipProtocol(asyncio.DatagramProtocol):
    """asyncio UDP protocol for SIP."""

    def __init__(self, callback: Callable[[bytes, tuple], None]):
        self.callback = callback
        self.transport: Optional[asyncio.DatagramTransport] = None

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data: bytes, addr):
        if self.callback:
            self.callback(data, addr)

    def error_received(self, exc):
        logger.warning(f"SIP protocol error: {exc}")

    def connection_lost(self, exc):
        pass


def generate_branch() -> str:
    return f"z9hG4bK-{random.randint(100000, 999999)}"


def generate_tag() -> str:
    return str(random.randint(100000, 999999))


def generate_call_id(local_ip: str) -> str:
    return f"{random.randint(100000, 999999)}-{random.randint(100000, 999999)}@{local_ip}"


def get_local_ip(target: str) -> str:
    """Get the local IP address that would route to the target."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((target, 5060))
        ip = s.getsockname()[0]
    except Exception:
        ip = "127.0.0.1"
    finally:
        s.close()
    return ip


def parse_digest_challenge(header_value: str) -> dict:
    """Parse WWW-Authenticate or Proxy-Authenticate header into a dict."""
    values: dict = {}
    for match in _DIGEST_PARAM_RE.finditer(header_value):
        values.setdefault(match.group(1), match.group(2))
    return {key: values[key] for key in _DIGEST_PARAM_ORDER if key in values}


def _sanitize_sip_value(value: str) -> str:
    """OCR-SIP-H5 修复：剥离 CR/LF 防止 SIP 头部注入 (OWASP A03)"""
    return value.replace("\r", "").replace("\n", "").replace("\x00", "")


def _build_sdp(local_ip: str, port: int = 40000) -> str:
    """OCR-SIP-L1 修复：提取公共 SDP 构造，消除 5 处重复"""
    return (
        f"v=0\r\n"
        f"o=- 0 0 IN IP4 {local_ip}\r\n"
        f"s=-\r\n"
        f"c=IN IP4 {local_ip}\r\n"
        f"t=0 0\r\n"
        f"m=audio {port} RTP/AVP 0 8 101\r\n"
        f"a=rtpmap:0 PCMU/8000\r\n"
        f"a=rtpmap:8 PCMA/8000\r\n"
        f"a=rtpmap:101 telephone-event/8000\r\n"
    )


def compute_digest_response(username: str, password: str, realm: str,
                             nonce: str, method: str, uri: str,
                             qop: Optional[str] = None,
                             nc: str = "00000001",
                             cnonce: Optional[str] = None) -> tuple:
    """Compute SIP digest authentication response."""
    ha1 = hashlib.md5(f"{username}:{realm}:{password}".encode()).hexdigest()
    ha2 = hashlib.md5(f"{method}:{uri}".encode()).hexdigest()

    if qop:
        if cnonce is None:
            # SEC-009 修复：使用 secrets.token_hex 替代 random.random()，提供 CSPRNG
            cnonce = secrets.token_hex(8)
        response = hashlib.md5(f"{ha1}:{nonce}:{nc}:{cnonce}:{qop}:{ha2}".encode()).hexdigest()
        return response, cnonce
    else:
        response = hashlib.md5(f"{ha1}:{nonce}:{ha2}".encode()).hexdigest()
        return response, None


def build_auth_header(auth_params: dict, username: str, password: str,
                       method: str, uri: str, header_name: str = "Authorization") -> str:
    """Build an Authorization/Proxy-Authorization header."""
    # BUG-A9 修复：对 username 也做消毒，防止 SIP 头部注入
    username = _sanitize_sip_value(username)
    realm = auth_params.get("realm", "")
    nonce = auth_params.get("nonce", "")
    qop = auth_params.get("qop")
    nc = "00000001"
    # SEC-009 修复：使用 secrets.token_hex 替代 random.random()，提供 CSPRNG
    cnonce = secrets.token_hex(8)

    response, cnonce = compute_digest_response(
        username, password, realm, nonce, method, uri, qop, nc, cnonce
    )

    header = (
        f'{header_name}: Digest username="{username}", realm="{realm}", '
        f'nonce="{nonce}", uri="{uri}", response="{response}"'
    )
    if qop:
        header += f', qop={qop}, nc={nc}, cnonce="{cnonce}"'
    if auth_params.get("algorithm"):
        header += f', algorithm={auth_params["algorithm"]}'
    if auth_params.get("opaque"):
        header += f', opaque="{auth_params["opaque"]}"'

    return header


@dataclass
class SipDialog:
    """Represents a SIP dialog state."""
    call_id: str
    local_tag: str
    remote_tag: str = ""
    local_cseq: int = 1
    remote_cseq: int = 0
    local_uri: str = ""
    remote_uri: str = ""
    request_uri: str = ""
    route_set: list = field(default_factory=list)


@dataclass
class CallEvent:
    """Call state change event."""
    event: str  # "trying", "ringing", "answered", "bye", "error", "disconnected"
    status_code: int = 0
    message: str = ""
    data: dict = field(default_factory=dict)


# SIP 原因短语（RFC 3261 等）。M11：原先在 _get_reason_phrase 内每次调用现建
_REASON_PHRASES: dict[int, str] = {
    # 1xx Provisional
    100: "Trying",
    180: "Ringing",
    181: "Call Is Being Forwarded",
    182: "Queued",
    183: "Session Progress",

    # 2xx Success
    200: "OK",
    202: "Accepted",

    # 3xx Redirection
    300: "Multiple Choices",
    301: "Moved Permanently",
    302: "Moved Temporarily",
    305: "Use Proxy",
    380: "Alternative Service",

    # 4xx Client Errors
    400: "Bad Request",
    401: "Unauthorized",
    402: "Payment Required",
    403: "Forbidden",
    404: "Not Found",
    405: "Method Not Allowed",
    406: "Not Acceptable",
    407: "Proxy Authentication Required",
    408: "Request Timeout",
    409: "Conflict",
    410: "Gone",
    413: "Request Entity Too Large",
    414: "Request-URI Too Long",
    415: "Unsupported Media Type",
    416: "Unsupported URI Scheme",
    420: "Bad Extension",
    421: "Extension Required",
    423: "Interval Too Brief",
    424: "Bad Location Information",
    428: "Use Identity Header",
    429: "Provide Referrer Identity",
    430: "Flow Failed",
    433: "Anonymity Disallowed",
    436: "Bad Identity-Info",
    437: "Unsupported Certificate",
    438: "Invalid Identity Header",
    439: "First Hop Lacks Outbound Support",
    440: "Max-Breadth Exceeded",
    469: "Bad Info Package",
    470: "Consent Needed",
    477: "Unable to Use Proxy",
    478: "Unresolvable Destination",
    480: "Temporarily Unavailable",
    481: "Dialog Does Not Exist",
    482: "Loop Detected",
    483: "Too Many Hops",
    484: "Address Incomplete",
    485: "Ambiguous",
    486: "Busy Here",
    487: "Request Terminated",
    488: "Not Acceptable Here",
    489: "Bad Event",
    491: "Request Pending",
    493: "Undecipherable",
    494: "Security Agreement Required",

    # 5xx Server Errors
    500: "Server Internal Error",
    501: "Not Implemented",
    502: "Bad Gateway",
    503: "Service Unavailable",
    504: "Server Time-out",
    505: "Version Not Supported",
    513: "Message Too Large",
    555: "Push Notification Service Not Supported",
    580: "Precondition Failure",

    # 6xx Global Failures
    600: "Busy Everywhere",
    603: "Decline",
    604: "Does Not Exist Anywhere",
    606: "Not Acceptable",
}


# INVITE 收到 1xx 临时响应时的日志（继续等待最终响应）
_PROVISIONAL_LOGS = {100: "  100 Trying", 180: "  180 Ringing", 183: "  183 Session Progress"}

# INVITE 的 4xx 失败消息前缀，其他 4xx 为 "INVITE failed"
_INVITE_4XX_MESSAGES = {
    408: "INVITE timeout",
    480: "Callee temporarily unavailable",
    486: "Callee busy",
    487: "Request terminated",
    488: "Not acceptable",
    491: "Request pending",
}


class SipUdpClient:
    """
    Pure Python async SIP UDP client.
    Handles registration and call flow without external dependencies.
    """

    def __init__(self, local_port: int = 0, message_handler: Optional[Callable] = None):
        self.local_port = local_port
        self.transport: Optional[asyncio.DatagramTransport] = None
        self.protocol: Optional['_SipProtocol'] = None
        self._registered = False
        self._dialog: Optional[SipDialog] = None
        self._call_event_queue: asyncio.Queue = asyncio.Queue()
        self._stop_listener: asyncio.Event = asyncio.Event()
        self._listener_task: Optional[asyncio.Task] = None
        self._auth_cache: dict[str, dict] = {}  # (method, realm) -> auth_params
        self._account: str = ""
        self._password: str = ""
        self._registrar_host: str = ""
        self._registrar_port: int = 5060
        self._local_ip: str = ""
        self._uas_mode: bool = False
        self._message_handler: Optional[Callable] = message_handler
        self._ua_socket: Optional[socket.socket] = None

    @property
    def is_registered(self) -> bool:
        return self._registered

    @property
    def dialog(self) -> Optional[SipDialog]:
        return self._dialog

    @property
    def account(self) -> str:
        return self._account

    async def _ensure_transport(self):
        """Ensure UDP transport is created."""
        if self.transport is not None:
            return

        loop = asyncio.get_running_loop()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", self.local_port))

        self._local_ip = get_local_ip(self._registrar_host or "198.51.100.1")

        self.transport, self.protocol = await loop.create_datagram_endpoint(
            lambda: _SipProtocol(self._handle_message),
            sock=sock,
        )
        # Get actual bound port
        self.local_port = sock.getsockname()[1]

        logger.info(f"SipUdpClient bound to {self._local_ip}:{self.local_port}")

    def _set_registrar(self, registrar: str) -> None:
        """解析 "host[:port]" 写入 _registrar_host / _registrar_port（端口缺省 5060）"""
        if ":" in registrar:
            host, port = registrar.rsplit(":", 1)
            self._registrar_host = host
            self._registrar_port = int(port)
        else:
            self._registrar_host = registrar
            self._registrar_port = 5060

    def _build_register(self, registrar_uri: str, call_id: str, branch: str, tag: str,
                         cseq: int, expires: int, auth_header: str = "",
                         include_capabilities: bool = True) -> str:
        """构造 REGISTER。BUG-A3 修复：使用 self._account（已消毒）而非原始 account 参数。

        auth_header 为完整的一行（含结尾 CRLF），首次注册不带；
        include_capabilities=False 时不带 User-Agent/Allow（注销报文保持原格式）。
        """
        capabilities = (
            "User-Agent: IPPBX-AutoTest/2.0\r\n"
            "Allow: INVITE, ACK, BYE, CANCEL, OPTIONS, MESSAGE\r\n"
            if include_capabilities else ""
        )
        return (
            f"REGISTER {registrar_uri} SIP/2.0\r\n"
            f"Via: SIP/2.0/UDP {self._local_ip}:{self.local_port};branch={branch};rport\r\n"
            f"Max-Forwards: 70\r\n"
            f"From: <sip:{self._account}@{self._registrar_host}>;tag={tag}\r\n"
            f"To: <sip:{self._account}@{self._registrar_host}>\r\n"
            f"Call-ID: {call_id}\r\n"
            f"CSeq: {cseq} REGISTER\r\n"
            f"Contact: <sip:{self._account}@{self._local_ip}:{self.local_port};transport=UDP>\r\n"
            f"Expires: {expires}\r\n"
            f"{capabilities}"
            f"{auth_header}"
            f"Content-Length: 0\r\n"
            f"\r\n"
        )

    async def register(self, account: str, password: str, registrar: str,
                        expires: int = 3600) -> bool:
        """
        Register a SIP account with the registrar.

        Args:
            account: SIP account/username (e.g., "7634999")
            password: SIP password
            registrar: Registrar address (e.g., "198.51.100.1:5060")
            expires: Registration expiry in seconds

        Returns:
            True if registration succeeded
        """
        self._account = _sanitize_sip_value(account)
        self._password = password
        self._set_registrar(registrar)

        await self._ensure_transport()

        registrar_uri = f"sip:{self._registrar_host}:{self._registrar_port}"
        call_id = generate_call_id(self._local_ip)
        branch = generate_branch()
        tag = generate_tag()
        addr = (self._registrar_host, self._registrar_port)

        # 首次 REGISTER（不带鉴权）
        response = await self._send_and_wait(
            self._build_register(registrar_uri, call_id, branch, tag, 1, expires), addr
        )
        if response is None:
            logger.error(f"REGISTER: no response from {registrar}")
            return False

        self._log_sip_response("REGISTER", response)

        status_code = self._parse_status_code(response)
        if status_code == 200:
            self._registered = True
            logger.info(f"Registration of {account} SUCCESS (no auth)")
            return True

        if status_code == 401 or status_code == 407:
            return await self._register_with_auth(
                response, status_code, account, password, registrar_uri, call_id, tag, expires, addr
            )

        logger.error(f"Registration of {account} FAILED: unexpected status {status_code}")
        return False

    async def _register_with_auth(self, response: str, status_code: int, account: str, password: str,
                                   registrar_uri: str, call_id: str, tag: str, expires: int,
                                   addr: tuple) -> bool:
        """回应 401/407 质询：同一 Call-ID 与 From tag、CSeq 2、新 Via branch 带鉴权重发 REGISTER"""
        www_auth = self._get_header(response,
            "WWW-Authenticate" if status_code == 401 else "Proxy-Authenticate"
        )
        if not www_auth:
            logger.error("REGISTER: 401/407 without auth challenge header")
            return False

        auth_params = parse_digest_challenge(www_auth)
        cache_key = ("REGISTER", auth_params.get("realm", ""))
        self._auth_cache[cache_key] = auth_params

        # 使用已消毒的 self._account
        auth_header = build_auth_header(
            auth_params, self._account, password, "REGISTER",
            registrar_uri, "Authorization"
        )
        branch2 = generate_branch()
        register_msg_auth = self._build_register(
            registrar_uri, call_id, branch2, tag, 2, expires, auth_header=f"{auth_header}\r\n"
        )

        response_auth = await self._send_and_wait(register_msg_auth, addr)
        if response_auth is None:
            logger.error("REGISTER auth: no response")
            return False

        self._log_sip_response("REGISTER(auth)", response_auth)
        auth_status = self._parse_status_code(response_auth)

        if auth_status == 200:
            self._registered = True
            logger.info(f"Registration of {account} SUCCESS")
            return True
        logger.error(f"Registration of {account} FAILED: {auth_status}")
        return False

    async def unregister(self) -> bool:
        """Unregister from the SIP registrar."""
        if not self._registered:
            return True

        self._registered = False
        addr = (self._registrar_host, self._registrar_port)
        call_id = generate_call_id(self._local_ip)
        branch = generate_branch()
        tag = generate_tag()
        registrar_uri = f"sip:{self._registrar_host}:{self._registrar_port}"

        msg = self._build_register(
            registrar_uri, call_id, branch, tag, 99, 0, include_capabilities=False
        )

        await self._send_and_wait(msg, addr, timeout=3.0)
        logger.info(f"Unregistered {self._account}")
        return True

    async def invite(self, caller_account: str, callee_number: str,
                      registrar: str, p2p_target: str = None) -> CallEvent:
        """
        Send an INVITE to initiate a call.

        Args:
            caller_account: Caller's SIP account (used for From header and auth, e.g. "7634999")
            callee_number: Callee's phone number (used for Request-URI, e.g. "634998")
            registrar: SIP registrar address (for PBX-routed calls)
            p2p_target: If set, send INVITE directly to IP:port (P2P mode)

        Returns:
            CallEvent with the final call state

        Note:
            SIP has two distinct concepts:
            - account: used for REGISTER auth and From header
            - number: used for INVITE Request-URI (the dialed number)
            These may be the same or different depending on PBX configuration.
            This method explicitly separates them.

        M11：拆为 目标解析（_invite_route）→ 发送 → 响应循环；鉴权重发、200 应答、
        最终失败分别在 _resend_invite_with_auth / _complete_invite / _invite_failure。
        """
        # FIX: 解析 registrar 并写入 self._registrar_host/_registrar_port，
        # 然后 _ensure_transport() 才能计算出正确的本地 IP。
        # 此前 invite() 直接使用 self.transport.sendto() 而不确保 transport 已初始化，
        # 导致 TC-SUP-026 报错 'NoneType' object has no attribute 'sendto'
        if not p2p_target and registrar:
            self._set_registrar(registrar)
        await self._ensure_transport()

        host, port, addr, request_uri, local_uri, to_uri = self._invite_route(
            caller_account, callee_number, registrar, p2p_target
        )

        call_id = generate_call_id(self._local_ip)
        from_tag = generate_tag()

        dialog = SipDialog(
            call_id=call_id,
            local_tag=from_tag,
            local_uri=local_uri,
            remote_uri=to_uri,
            request_uri=request_uri,
            local_cseq=1,
        )
        self._dialog = dialog

        # Start listening for responses
        self._call_event_queue = asyncio.Queue()

        # Build and send initial INVITE
        invite_msg = self._build_invite(
            caller_account, callee_number, host, port,
            call_id, from_tag, 1, p2p=p2p_target is not None,
            request_uri=request_uri,
        )
        self.transport.sendto(invite_msg.encode(), addr)
        logger.info(f"INVITE: Caller {caller_account} -> Callee {callee_number} {'(P2P)' if p2p_target else ''}")

        # Process responses in a while loop (not limited by attempts)
        auth_retried = False
        server_error_retried = False
        current_cseq = 1

        while True:
            response_text = await self._wait_response(timeout=45.0)
            if response_text is None:
                return CallEvent(event="error", message="No response to INVITE")

            status = self._parse_status_code(response_text)
            self._log_sip_response("INVITE", response_text)

            # 100 / 180 / 183：继续等待最终响应
            if status in _PROVISIONAL_LOGS:
                logger.info(_PROVISIONAL_LOGS[status])
                continue

            # 鉴权只用于经 PBX 路由的呼叫（P2P 的 401/407 按 4xx 失败处理）
            if not p2p_target and (status == 407 or status == 401):
                if auth_retried:
                    return CallEvent(event="error", status_code=status,
                                      message=f"INVITE auth failed after retry: {status}")
                auth_retried = True
                current_cseq = self._resend_invite_with_auth(
                    response_text, status, caller_account, callee_number,
                    host, port, call_id, from_tag, current_cseq, addr,
                )
                continue

            if status == 200:
                return self._complete_invite(
                    response_text, dialog, callee_number, host, port, call_id, from_tag, current_cseq, addr
                )

            # 5xx：500 通常是 PBX 瞬时故障（SipManager 重启/数据库抖动），
            # 重试一次提高成功率，避免单次 500 直接判负
            if 500 <= status < 600 and not server_error_retried:
                server_error_retried = True
                logger.error(f"  {status} {self._get_reason_phrase(status)} - Server Error")
                logger.info(f"Retrying INVITE after {status} Server Error (transient)")
                current_cseq += 1
                invite_msg = self._build_invite(
                    caller_account, callee_number, host, port,
                    call_id, from_tag, current_cseq, p2p=p2p_target is not None,
                    request_uri=request_uri,
                )
                self.transport.sendto(invite_msg.encode(), addr)
                continue

            return self._invite_failure(status)

    def _invite_route(self, caller_account: str, callee_number: str, registrar: str,
                       p2p_target: Optional[str]) -> tuple:
        """计算 INVITE 的发送地址与 URI。

        Returns:
            (host, port, addr, request_uri, local_uri, to_uri)。host/port 保留 registrar 上下文
            供 INVITE/ACK 的 From/To 使用，addr 才是实际发送地址；Request-URI 由 request_uri 给出。
        """
        host = self._registrar_host
        port = self._registrar_port

        if p2p_target:
            # P2P mode: send INVITE directly to callee
            if ":" in p2p_target:
                p2p_host, p2p_port = p2p_target.rsplit(":", 1)
                p2p_port = int(p2p_port)
            else:
                p2p_host = p2p_target
                p2p_port = 5060
            addr = (p2p_host, p2p_port)
            request_uri = f"sip:{p2p_host}:{p2p_port}"
            local_uri = f"sip:{caller_account}@{self._local_ip}"
            to_uri = f"sip:{p2p_host}:{p2p_port}"
            return host, port, addr, request_uri, local_uri, to_uri

        # PBX-routed mode
        if ":" in registrar:
            host, port = registrar.rsplit(":", 1)
            port = int(port)
        addr = (host, port)
        request_uri = f"sip:{callee_number}@{host}:{port}"
        local_uri = f"sip:{caller_account}@{host}"
        to_uri = f"sip:{callee_number}@{host}"
        return host, port, addr, request_uri, local_uri, to_uri

    def _resend_invite_with_auth(self, response_text: str, status: int, caller_account: str,
                                  callee_number: str, host: str, port: int, call_id: str,
                                  from_tag: str, cseq: int, addr: tuple) -> int:
        """回应 401/407 质询：先对质询响应发 ACK（逐跳，沿用响应 Via 的 branch），再带鉴权重发 INVITE
        （新 Via branch、CSeq+1；RFC 3261 8.1.1.2：对话内 From tag 不变）。

        Returns:
            新的 CSeq；响应缺少质询头时不 ACK、不重发，CSeq 不变（与原实现一致）。
        """
        www_auth = self._get_header(response_text,
            "Proxy-Authenticate" if status == 407 else "WWW-Authenticate"
        )
        if not www_auth:
            return cseq

        auth_params = parse_digest_challenge(www_auth)

        via = self._get_header(response_text, "Via") or ""
        via_branch_match = _VIA_BRANCH_RE.search(via)
        via_branch = via_branch_match.group(1) if via_branch_match else None

        to_hdr = self._get_header(response_text, "To")
        ack_msg = self._build_ack(callee_number, host, port,
                                  call_id, cseq, from_tag,
                                  to_hdr, via_branch=via_branch)
        self.transport.sendto(ack_msg.encode(), addr)

        cseq += 1
        invite_msg = self._build_invite(
            caller_account, callee_number, host, port,
            call_id, from_tag, cseq,
            auth_params, account=self._account, password=self._password,
            p2p=False  # auth only for PBX-routed
        )
        self.transport.sendto(invite_msg.encode(), addr)
        logger.info("Resent INVITE with auth")
        return cseq

    def _complete_invite(self, response_text: str, dialog: SipDialog, callee_number: str,
                          host: str, port: int, call_id: str, from_tag: str, cseq: int,
                          addr: tuple) -> CallEvent:
        """200 OK：记录对端 tag 与 Contact（供 BYE 路由），发送 ACK"""
        dialog.remote_tag = self._extract_tag(
            self._get_header(response_text, "To") or ""
        )
        dialog.local_cseq = cseq

        # ACK 沿用初始 INVITE 的 Request-URI；Contact 仅用于更新后续 BYE 路由。
        ack_request_uri = dialog.request_uri
        contact_200 = self._get_header(response_text, "Contact")
        if contact_200:
            # 去掉尖括号和 transport 参数
            dialog.request_uri = _CONTACT_TRANSPORT_RE.sub("", contact_200.strip("<>"))

        to_header = self._get_header(response_text, "To")
        ack_msg = self._build_ack(callee_number, host, port,
                                  call_id, cseq,
                                  from_tag, to_header, request_uri=ack_request_uri)
        self.transport.sendto(ack_msg.encode(), addr)
        logger.info("  Sent ACK - Call established!")
        return CallEvent(event="answered", status_code=200,
                          message="Call answered", data={"dialog": dialog})

    def _invite_failure(self, status: int) -> CallEvent:
        """INVITE 的最终失败响应（3xx/4xx/5xx/6xx/其他）→ CallEvent，并按类别记日志（RFC 3261 §21）"""
        if 300 <= status < 400:
            reason = self._get_reason_phrase(status)
            logger.warning(f"  {status} {reason} - Redirection")
            # 暂不处理重定向，按失败返回
            return CallEvent(event="error", status_code=status,
                              message=f"INVITE redirected: {status} {reason}")

        if 400 <= status < 500:
            reason = self._get_reason_phrase(status)
            logger.error(f"  {status} {reason} - Client Error")
            prefix = _INVITE_4XX_MESSAGES.get(status, "INVITE failed")
            return CallEvent(event="error", status_code=status,
                              message=f"{prefix}: {status} {reason}")

        if 500 <= status < 600:
            reason = self._get_reason_phrase(status)
            logger.error(f"  {status} {reason} - Server Error")
            return CallEvent(event="error", status_code=status,
                              message=f"Server error: {status} {reason}")

        if 600 <= status < 700:
            reason = self._get_reason_phrase(status)
            logger.error(f"  {status} {reason} - Global Failure")
            return CallEvent(event="error", status_code=status,
                              message=f"Global failure: {status} {reason}")

        logger.warning(f"  Unknown status code: {status}")
        return CallEvent(event="error", status_code=status,
                          message=f"Unknown status: {status}")

    async def hangup(self) -> CallEvent:
        """Send BYE to terminate the call."""
        if not self._dialog:
            return CallEvent(event="error", message="No active dialog")

        dialog = self._dialog
        host = self._registrar_host
        port = self._registrar_port
        addr = (host, port)

        bye_msg = self._build_bye(dialog, host, port)
        self.transport.sendto(bye_msg.encode(), addr)
        logger.info(f"BYE: call_id={dialog.call_id}")

        # Try to receive BYE response (may be 200 or 481)
        response = await self._wait_response(timeout=5.0)
        if response:
            status = self._parse_status_code(response)
            self._log_sip_response("BYE", response)
            if status == 200:
                logger.info("  Call terminated (200 OK)")
            elif status == 481:
                # PBX B2BUA mode: dialog may be already torn down on PBX side
                logger.info("  Call already torn down on PBX (481)")
            else:
                logger.warning(f"  Unexpected BYE response: {status}")

        # Drain any remaining Re-INVITE or stale messages from PBX
        try:
            while not self._call_event_queue.empty():
                stale = self._call_event_queue.get_nowait()
                if stale.startswith("INVITE "):
                    # Respond to stale Re-INVITE with 481 Dialog Does Not Exist
                    via, from_hdr, to_hdr, call_id, cseq = self._dialog_headers(stale)
                    error_resp = self._build_response(
                        "481 Dialog Does Not Exist", via, from_hdr, to_hdr, call_id, cseq
                    )
                    self.transport.sendto(error_resp.encode(), addr)
                    logger.info("  Responded to stale Re-INVITE with 481")
        except Exception as e:
            # M11：原先静默忽略；清理失败不影响挂机结果，但要留下记录
            logger.warning(f"  Draining stale messages after BYE failed: {e}")

        self._dialog = None
        return CallEvent(event="disconnected", status_code=200)

    async def answer(self, incoming_response: str) -> bool:
        """
        Answer an incoming call (UAS role).
        Sends 100 Trying, 180 Ringing, 200 OK.

        Returns True if successfully answered.
        """
        addr = (self._registrar_host, self._registrar_port)
        _, _, _, call_id, _, _ = await self._send_trying_ringing_ok(incoming_response, addr)

        logger.info(f"Answered call: {call_id}")
        return True

    async def start_uas_listener(self, incoming_cb: Optional[Callable] = None) -> None:
        """
        Start listening for incoming calls (UAS mode).
        Runs in the background until stop_uas_listener is called.
        """
        self._stop_listener.clear()

        async def listen():
            while not self._stop_listener.is_set():
                try:
                    response = await asyncio.wait_for(
                        self._call_event_queue.get(), timeout=1.0
                    )
                    if response and response.startswith("INVITE "):
                        logger.info("UAS: Received incoming INVITE")
                        await self.answer(response)
                        if incoming_cb:
                            callback_result = incoming_cb(response)
                            if inspect.isawaitable(callback_result):
                                await callback_result
                except asyncio.TimeoutError:
                    continue

        self._listener_task = asyncio.create_task(listen())

    async def stop_uas_listener(self):
        """Stop the UAS listener."""
        self._stop_listener.set()
        if self._listener_task:
            self._listener_task.cancel()
            try:
                await self._listener_task
            except asyncio.CancelledError:
                pass
            self._listener_task = None

    async def close(self):
        """Close the SIP client and release resources."""
        if self._registered:
            await self.unregister()
        if self.transport:
            self.transport.close()
            self.transport = None
        self.protocol = None

    async def enable_uas_mode(self) -> None:
        """Enable UAS mode - automatically answer incoming INVITEs."""
        self._uas_mode = True
        logger.info(f"UAS mode enabled for {self._account}")

    async def disable_uas_mode(self) -> None:
        """Disable UAS mode."""
        self._uas_mode = False
        logger.info(f"UAS mode disabled for {self._account}")

    # ---- Internal methods ----

    async def _send_and_wait(self, data: str, addr: tuple,
                              timeout: float = 5.0) -> Optional[str]:
        """Send data and wait for a matching response."""
        self.transport.sendto(data.encode(), addr)
        return await self._wait_response(timeout)

    async def _wait_response(self, timeout: float = 15.0) -> Optional[str]:
        """Wait for any response message."""
        try:
            response = await asyncio.wait_for(
                self._call_event_queue.get(), timeout=timeout
            )
            return response
        except asyncio.TimeoutError:
            return None

    def _handle_message(self, data: bytes, addr: tuple):
        """Callback from the UDP protocol when data is received."""
        try:
            message = data.decode("utf-8", errors="replace")

            # If we have a custom message handler, call it first
            if self._message_handler:
                self._message_handler(message, addr)

            # Handle OPTIONS requests (keep-alive)
            if message.startswith("OPTIONS "):
                asyncio.ensure_future(self._handle_options(message, addr))
                return

            # UAS mode: auto-answer incoming INVITEs
            if self._uas_mode and message.startswith("INVITE "):
                asyncio.ensure_future(self._uas_handle_invite(message, addr))
                return

            # If we have an active dialog, check for Re-INVITE (session refresh)
            if self._dialog and message.startswith("INVITE "):
                # This is a Re-INVITE during an active call
                asyncio.ensure_future(self._handle_reinvite(message, addr))
                return

            # Handle CANCEL requests
            if message.startswith("CANCEL "):
                asyncio.ensure_future(self._handle_cancel(message, addr))
                return

            # Handle BYE requests (if we have an active dialog)
            if self._dialog and message.startswith("BYE "):
                asyncio.ensure_future(self._handle_bye(message, addr))
                return
            
            # Handle BYE responses (200 OK for BYE)
            if message.startswith("SIP/2.0 200") and "CSeq:" in message and "BYE" in message.split("CSeq:")[1].split("\r\n")[0]:
                # This is a 200 OK response for our BYE request
                self._call_event_queue.put_nowait(message)
                return

            # Put in queue for blocking waits
            self._call_event_queue.put_nowait(message)
        except Exception:
            # M11：原先静默忽略，收包解析/分发出错完全不可见。这里在 UDP 回调中，仍不向外抛
            logger.warning("SipUdpClient: failed to handle incoming SIP message from %s", addr, exc_info=True)

    async def _uas_handle_invite(self, message: str, addr: tuple):
        """Handle incoming INVITE in UAS mode - auto-answer.

        100 Trying →（0.1s）→ 180 Ringing →（0.3s）→ 200 OK + SDP，记录对话后进入
        _uas_dialog_loop 处理 ACK / Re-INVITE / BYE。
        """
        host = self._registrar_host
        _, from_hdr, _, call_id, _, to_tag = await self._send_trying_ringing_ok(
            message, addr, delays=(0.0, 0.1, 0.3), log_prefix="UAS"
        )
        logger.info(f"  UAS: Sent 200 OK for call {call_id}")

        # Track the dialog
        self._dialog = SipDialog(
            call_id=call_id,
            local_tag=to_tag,
            remote_tag=self._extract_tag(from_hdr or ""),
            local_uri=f"sip:{self._account}@{host}",
            remote_uri=from_hdr.split(";")[0].strip("<>") if from_hdr else "",
        )

        await self._uas_dialog_loop(addr)

    async def _uas_dialog_loop(self, addr: tuple) -> None:
        """UAS 通话中：处理 ACK、Re-INVITE、BYE；收到 BYE 或 30 秒无消息时结束。其他消息忽略。"""
        while True:
            try:
                response = await asyncio.wait_for(
                    self._call_event_queue.get(), timeout=30.0
                )
            except asyncio.TimeoutError:
                logger.debug("  UAS: No message received for 30s")
                break

            if response.startswith("ACK "):
                logger.info("  UAS: Received ACK - call established")
                # Notify the caller via the queue (for INVITE response)
                self._call_event_queue.put_nowait("SIP/2.0 200 OK\r\n\r\n")
            elif response.startswith("INVITE "):
                self._uas_reply_reinvite(response, addr)
            elif response.startswith("BYE "):
                self._uas_reply_bye(response, addr)
                break

    def _uas_reply_reinvite(self, response: str, addr: tuple) -> None:
        """Re-INVITE（PBX 会话刷新）：把对话 CSeq 同步到 PBX 的 CSeq 空间，回 200 OK + SDP"""
        logger.info("  UAS: Received Re-INVITE (session refresh)")
        via, from_hdr, to_hdr, call_id, cseq = self._dialog_headers(response)

        if cseq:
            try:
                new_cseq = int(cseq.split()[0])
                self._dialog.local_cseq = new_cseq
                logger.info(f"  UAS: Updated dialog CSeq to {new_cseq}")
            except (ValueError, IndexError):
                pass

        ok_reinvite = self._build_response(
            "200 OK", via, from_hdr, to_hdr, call_id, cseq,
            contact=True, sdp=_build_sdp(self._local_ip),
        )
        self.transport.sendto(ok_reinvite.encode(), addr)
        logger.info("  UAS: Sent 200 OK for Re-INVITE")

    def _uas_reply_bye(self, response: str, addr: tuple) -> None:
        """BYE：经 PBX 原路（同一 addr）回 200 OK"""
        logger.info("  UAS: Received BYE")
        via, from_hdr, to_hdr, call_id, cseq = self._dialog_headers(response)
        self.transport.sendto(
            self._build_response("200 OK", via, from_hdr, to_hdr, call_id, cseq).encode(), addr
        )
        logger.info("  UAS: Sent 200 OK for BYE")

    async def _send_trying_ringing_ok(
        self,
        message: str,
        addr: tuple,
        delays: tuple = (0.0, 0.0, 0.0),
        log_prefix: Optional[str] = None,
    ) -> tuple:
        """发送 100 Trying → 180 Ringing → 200 OK（+SDP），返回响应所需头部与 to_tag。"""
        via, from_hdr, to_hdr, call_id, cseq = self._dialog_headers(message)
        to_tag = generate_tag()
        tagged_to = f"{to_hdr};tag={to_tag}"
        sdp = _build_sdp(self._local_ip)
        for (status, contact, body), delay in zip(
            (("100 Trying", False, None), ("180 Ringing", True, None), ("200 OK", True, sdp)),
            delays,
        ):
            if delay:
                await asyncio.sleep(delay)
            response = self._build_response(
                status, via, from_hdr, tagged_to, call_id, cseq, contact=contact, sdp=body
            )
            self.transport.sendto(response.encode(), addr)
            if log_prefix:
                logger.info(f"  {log_prefix}: Sent {status}")
        return via, from_hdr, to_hdr, call_id, cseq, to_tag

    @staticmethod
    def _ensure_to_tag(to_hdr: Optional[str]) -> str:
        """To 头已带 tag 时原样返回，否则追加新生成的 tag。"""
        if SipUdpClient._extract_tag(to_hdr or ""):
            return to_hdr
        return f"{to_hdr};tag={generate_tag()}"

    def _dialog_headers(self, message: str) -> tuple:
        """取请求中回响应需要的 Via、From、To、Call-ID、CSeq（缺失为 None）"""
        headers = self._get_headers(message, ("Via", "From", "To", "Call-ID", "CSeq"))
        return (
            headers["Via"],
            headers["From"],
            headers["To"],
            headers["Call-ID"],
            headers["CSeq"],
        )

    def _build_response(self, status_line: str, via, from_hdr, to_hdr, call_id, cseq,
                         contact: bool = False, sdp: Optional[str] = None,
                         extra_headers: Optional[list] = None) -> str:
        """构造 SIP 响应（M11：原先在 answer / _uas_handle_invite 中手写 6 份）。

        contact=True 时带本端 Contact；extra_headers 为附加头部行；给 sdp 时带 SDP
        正文，否则 Content-Length: 0。
        """
        msg = (
            f"SIP/2.0 {status_line}\r\n"
            f"Via: {via}\r\n"
            f"From: {from_hdr}\r\n"
            f"To: {to_hdr}\r\n"
            f"Call-ID: {call_id}\r\n"
            f"CSeq: {cseq}\r\n"
        )
        if contact:
            msg += f"Contact: <sip:{self._account}@{self._local_ip}:{self.local_port};transport=UDP>\r\n"
        for header in extra_headers or ():
            msg += f"{header}\r\n"
        if sdp is None:
            return msg + "Content-Length: 0\r\n\r\n"
        return msg + (
            f"Content-Type: application/sdp\r\n"
            f"Content-Length: {len(sdp)}\r\n"
            f"\r\n"
            f"{sdp}"
        )

    def _build_invite(self, caller_account: str, callee_number: str,
                       host: str, port: int, call_id: str, from_tag: str,
                       cseq: int, auth_params: Optional[dict] = None,
                       account: str = "", password: str = "",
                       p2p: bool = False, request_uri: Optional[str] = None) -> str:
        """Build a SIP INVITE message."""
        # OCR-SIP-H5 修复：消毒用户输入
        caller_account = _sanitize_sip_value(caller_account)
        callee_number = _sanitize_sip_value(callee_number)
        host = _sanitize_sip_value(host)
        if p2p:
            from_uri = f"sip:{caller_account}@{self._local_ip}"
        else:
            from_uri = f"sip:{caller_account}@{host}"
        if request_uri is None:
            request_uri = f"sip:{host}:{port}" if p2p else f"sip:{callee_number}@{host}:{port}"
        request_uri = _sanitize_sip_value(request_uri)
        branch = generate_branch()

        auth_header = ""
        if auth_params and account:
            auth_header = build_auth_header(
                auth_params, account, password, "INVITE",
                request_uri, "Proxy-Authorization"
            ) + "\r\n"

        sdp = _build_sdp(self._local_ip)

        return (
            f"INVITE {request_uri} SIP/2.0\r\n"
            f"Via: SIP/2.0/UDP {self._local_ip}:{self.local_port};branch={branch};rport\r\n"
            f"Max-Forwards: 70\r\n"
            f"From: <{from_uri}>;tag={from_tag}\r\n"
            f"To: <sip:{callee_number}@{host}>\r\n"
            f"Call-ID: {call_id}\r\n"
            f"CSeq: {cseq} INVITE\r\n"
            f"Contact: <sip:{caller_account}@{self._local_ip}:{self.local_port};transport=UDP>\r\n"
            f"Content-Type: application/sdp\r\n"
            f"User-Agent: IPPBX-AutoTest/2.0\r\n"
            f"Allow: INVITE, ACK, BYE, CANCEL, OPTIONS, MESSAGE\r\n"
            f"{auth_header}"
            f"Content-Length: {len(sdp)}\r\n"
            f"\r\n"
            f"{sdp}"
        )

    def _build_ack(self, callee_number: str, host: str, port: int,
                    call_id: str, cseq: int, from_tag: str,
                    to_header: str, via_branch: str = None,
                    request_uri: Optional[str] = None) -> str:
        """Build a SIP ACK message. Use via_branch from 407 response for hop-by-hop ACK."""
        if via_branch is None:
            via_branch = generate_branch()
        if request_uri is None:
            request_uri = f"sip:{callee_number}@{host}:{port}"
        request_uri = _sanitize_sip_value(request_uri)
        from_uri = f"sip:{self._account}@{host}" if self._account else ""

        return (
            f"ACK {request_uri} SIP/2.0\r\n"
            f"Via: SIP/2.0/UDP {self._local_ip}:{self.local_port};branch={via_branch};rport\r\n"
            f"Max-Forwards: 70\r\n"
            f"From: {from_uri};tag={from_tag}\r\n"
            f"To: {to_header}\r\n"
            f"Call-ID: {call_id}\r\n"
            f"CSeq: {cseq} ACK\r\n"
            f"Content-Length: 0\r\n"
            f"\r\n"
        )

    def _build_bye(self, dialog: SipDialog, host: str, port: int) -> str:
        """Build a SIP BYE message. Uses correct From/To with angle brackets."""
        branch = generate_branch()
        dialog.local_cseq += 1

        # Ensure From/To have angle brackets
        from_str = dialog.local_uri
        if not from_str.startswith("<"):
            from_str = f"<{from_str}>"
        from_str = f"{from_str};tag={dialog.local_tag}"

        to_str = dialog.remote_uri
        if not to_str.startswith("<"):
            to_str = f"<{to_str}>"
        if dialog.remote_tag:
            to_str = f"{to_str};tag={dialog.remote_tag}"

        return (
            f"BYE {dialog.request_uri} SIP/2.0\r\n"
            f"Via: SIP/2.0/UDP {self._local_ip}:{self.local_port};branch={branch};rport\r\n"
            f"Max-Forwards: 70\r\n"
            f"From: {from_str}\r\n"
            f"To: {to_str}\r\n"
            f"Call-ID: {dialog.call_id}\r\n"
            f"CSeq: {dialog.local_cseq} BYE\r\n"
            f"Content-Length: 0\r\n"
            f"\r\n"
        )

    @staticmethod
    def _parse_status_code(response: str) -> int:
        """Extract SIP status code from response line."""
        m = _STATUS_CODE_RE.match(response)
        return int(m.group(1)) if m else 0

    @staticmethod
    def _unfold_headers(message: str) -> str:
        """展开 RFC 3261 §7.3.1 折叠行（以 SP/HT 开头的行是前一行的延续）。"""
        return _FOLDED_LINE_RE.sub(" ", message)

    @staticmethod
    def _get_header(message: str, header_name: str) -> Optional[str]:
        """Extract a header value from a SIP message."""
        prefix = header_name.lower() + ":"
        for line in SipUdpClient._unfold_headers(message).split("\r\n"):
            if line.lower().startswith(prefix):
                return line.split(":", 1)[1].strip()
        return None

    @staticmethod
    def _get_headers(message: str, header_names: tuple) -> dict:
        """一次展开/扫描取多个头部（首个匹配；缺失值为 None）。"""
        prefixes = [(name, name.lower() + ":") for name in header_names]
        found: dict = {}
        for line in SipUdpClient._unfold_headers(message).split("\r\n"):
            lowered = line.lower()
            for name, prefix in prefixes:
                if name not in found and lowered.startswith(prefix):
                    found[name] = line.split(":", 1)[1].strip()
        return {name: found.get(name) for name in header_names}

    @staticmethod
    def _extract_tag(header_value: str) -> str:
        """Extract tag parameter from a To/From header."""
        m = _TAG_RE.search(header_value)
        return m.group(1) if m else ""

    @staticmethod
    def _get_reason_phrase(status_code: int) -> str:
        """Get standard SIP reason phrase for status code (RFC 3261)."""
        return _REASON_PHRASES.get(status_code, "Unknown")

    @staticmethod
    def _log_sip_response(prefix: str, response: str):
        """Log SIP response details."""
        status_line = response.split("\r\n")[0]
        logger.info(f"  {prefix} -> {status_line}")

    async def _handle_reinvite(self, message: str, addr: tuple):
        """Handle Re-INVITE during an active call (session refresh from PBX)."""
        logger.info("  Caller: Received Re-INVITE (session refresh)")
        via, from_hdr, to_hdr, call_id, cseq = self._dialog_headers(message)

        # Update dialog CSeq to match PBX's CSeq space
        if cseq and self._dialog:
            try:
                new_cseq = int(cseq.split()[0])
                self._dialog.local_cseq = new_cseq
                logger.info(f"  Caller: Updated dialog CSeq to {new_cseq}")
            except (ValueError, IndexError):
                pass

        # Send 200 OK for Re-INVITE
        ok_reinvite = self._build_response(
            "200 OK", via, from_hdr, to_hdr, call_id, cseq,
            contact=True, sdp=_build_sdp(self._local_ip),
        )
        self.transport.sendto(ok_reinvite.encode(), addr)
        logger.info("  Caller: Sent 200 OK for Re-INVITE")

    async def _handle_options(self, message: str, addr: tuple):
        """Handle OPTIONS request (keep-alive)."""
        logger.info("  Received OPTIONS request")
        via, from_hdr, to_hdr, call_id, cseq = self._dialog_headers(message)
        to_hdr = self._ensure_to_tag(to_hdr)

        response = self._build_response(
            "200 OK", via, from_hdr, to_hdr, call_id, cseq,
            contact=True,
            extra_headers=[
                "Allow: INVITE, ACK, BYE, CANCEL, OPTIONS, MESSAGE",
                "Accept: application/sdp",
            ],
        )
        self.transport.sendto(response.encode(), addr)
        logger.info("  Sent 200 OK for OPTIONS")

    async def _handle_cancel(self, message: str, addr: tuple):
        """Handle CANCEL request."""
        logger.info("  Received CANCEL request")
        via, from_hdr, to_hdr, call_id, cseq = self._dialog_headers(message)
        to_hdr = self._ensure_to_tag(to_hdr)

        # Build 200 OK response for CANCEL (RFC 3261 Section 9.2)
        response = self._build_response("200 OK", via, from_hdr, to_hdr, call_id, cseq)
        self.transport.sendto(response.encode(), addr)
        logger.info("  Sent 200 OK for CANCEL")

        # If we have an active dialog, send 487 Request Terminated for the original INVITE
        if self._dialog and self._dialog.call_id == call_id:
            terminated_response = self._build_response(
                "487 Request Terminated", via, from_hdr, to_hdr, call_id,
                cseq.replace("CANCEL", "INVITE"),  # Change CANCEL to INVITE
            )
            self.transport.sendto(terminated_response.encode(), addr)
            logger.info("  Sent 487 Request Terminated for INVITE")
            
            # Clear the dialog
            self._dialog = None

    async def _handle_bye(self, message: str, addr: tuple):
        """Handle BYE request (remote hangup)."""
        logger.info("  Received BYE request")
        via, from_hdr, to_hdr, call_id, cseq = self._dialog_headers(message)

        # Build 200 OK response for BYE
        response = self._build_response("200 OK", via, from_hdr, to_hdr, call_id, cseq)
        self.transport.sendto(response.encode(), addr)
        logger.info("  Sent 200 OK for BYE")
        
        # Clear the dialog
        self._dialog = None
        
        # Notify about the call termination
        self._call_event_queue.put_nowait("SIP/2.0 200 OK BYE\r\n\r\n")
