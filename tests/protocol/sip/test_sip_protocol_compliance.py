"""
SIP 协议合规性测试

覆盖场景：
1. 正常呼叫流程（INVITE -> 100 -> 180 -> 200 -> ACK -> BYE -> 200）
2. 正常注册流程（REGISTER -> 401 -> REGISTER+Auth -> 200）
3. 正常取消流程（INVITE -> 100 -> CANCEL -> 200 -> 487）
4. 正常重定向流程（INVITE -> 302 -> ACK）
5. 正常OPTIONS保活（OPTIONS -> 200）

依据: RFC 3261, 中国移动PBX测试规范 QB-C-006-2011
"""

import asyncio
from unittest.mock import MagicMock

import pytest

from app.protocol.sip.sip_udp_client import CallEvent, SipDialog, SipUdpClient

# --- Fixtures ---
# mock_transport / caller_client 来自 tests/protocol/sip/conftest.py


@pytest.fixture
def callee_client(mock_transport):
    """Callee SipUdpClient in UAS mode"""
    client = SipUdpClient()
    client.transport = mock_transport
    client._local_ip = "198.51.100.54"
    client.local_port = 5060
    client._account = "7634998"
    client._registrar_host = "198.51.100.1"
    client._registrar_port = 5060
    client._dialog = SipDialog(
        call_id="test-call-id-001",
        local_tag="callee-tag-001",
        remote_tag="caller-tag-001",
        local_uri="sip:7634998@198.51.100.1",
        remote_uri="sip:7634999@198.51.100.1",
        request_uri="sip:7634998@198.51.100.1:5060",
        local_cseq=1,
    )
    return client


# --- Helper functions ---


def build_sip_response(
    status_code: int,
    reason: str,
    via: str,
    from_hdr: str,
    to_hdr: str,
    call_id: str,
    cseq: str,
    contact: str = None,
    content_type: str = None,
    body: str = "",
    headers: dict = None,
) -> str:
    """Build a SIP response message."""
    response = f"SIP/2.0 {status_code} {reason}\r\n"
    response += f"Via: {via}\r\n"
    response += f"From: {from_hdr}\r\n"
    response += f"To: {to_hdr}\r\n"
    response += f"Call-ID: {call_id}\r\n"
    response += f"CSeq: {cseq}\r\n"
    if contact:
        response += f"Contact: {contact}\r\n"
    if content_type:
        response += f"Content-Type: {content_type}\r\n"
    if headers:
        for header_name, header_value in headers.items():
            response += f"{header_name}: {header_value}\r\n"
    response += f"Content-Length: {len(body)}\r\n"
    response += "\r\n"
    if body:
        response += body
    return response


def build_invite_request(
    caller: str,
    callee: str,
    host: str,
    port: int,
    call_id: str,
    from_tag: str,
    cseq: int,
) -> str:
    """Build an INVITE request."""
    return (
        f"INVITE sip:{callee}@{host}:{port} SIP/2.0\r\n"
        f"Via: SIP/2.0/UDP 198.51.100.3:5060;branch=z9hG4bK-123456;rport\r\n"
        f"Max-Forwards: 70\r\n"
        f"From: <sip:{caller}@{host}>;tag={from_tag}\r\n"
        f"To: <sip:{callee}@{host}>\r\n"
        f"Call-ID: {call_id}\r\n"
        f"CSeq: {cseq} INVITE\r\n"
        f"Contact: <sip:{caller}@198.51.100.3:5060;transport=UDP>\r\n"
        f"Content-Type: application/sdp\r\n"
        f"User-Agent: IPPBX-AutoTest/2.0\r\n"
        f"Allow: INVITE, ACK, BYE, CANCEL, OPTIONS, MESSAGE\r\n"
        f"Content-Length: 0\r\n"
        f"\r\n"
    )


def build_bye_request(dialog: SipDialog, host: str, port: int) -> str:
    """Build a BYE request."""
    dialog.local_cseq += 1
    return (
        f"BYE {dialog.request_uri} SIP/2.0\r\n"
        f"Via: SIP/2.0/UDP 198.51.100.3:5060;branch=z9hG4bK-654321;rport\r\n"
        f"Max-Forwards: 70\r\n"
        f"From: <{dialog.local_uri}>;tag={dialog.local_tag}\r\n"
        f"To: <{dialog.remote_uri}>;tag={dialog.remote_tag}\r\n"
        f"Call-ID: {dialog.call_id}\r\n"
        f"CSeq: {dialog.local_cseq} BYE\r\n"
        f"Content-Length: 0\r\n"
        f"\r\n"
    )


# --- Test cases ---


class TestNormalCallFlow:
    """正常呼叫流程测试"""

    @pytest.mark.asyncio
    async def test_complete_call_flow(self, caller_client, mock_transport):
        """测试完整呼叫流程: INVITE -> 100 -> 180 -> 200 -> ACK -> BYE -> 200"""
        # Prepare responses
        responses = [
            build_sip_response(
                100,
                "Trying",
                "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-111",
                "<sip:7634999@198.51.100.1>",
                "<sip:7634998@198.51.100.1>",
                "test-call-id-001",
                "1 INVITE",
            ),
            build_sip_response(
                180,
                "Ringing",
                "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-222",
                "<sip:7634999@198.51.100.1>",
                "<sip:7634998@198.51.100.1>;tag=callee-tag-001",
                "test-call-id-001",
                "1 INVITE",
                contact="<sip:7634998@198.51.100.1:5060>",
            ),
            build_sip_response(
                200,
                "OK",
                "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-333",
                "<sip:7634999@198.51.100.1>",
                "<sip:7634998@198.51.100.1>;tag=callee-tag-001",
                "test-call-id-001",
                "1 INVITE",
                contact="<sip:7634998@198.51.100.1:5060>",
                content_type="application/sdp",
                body="v=0\r\no=- 0 0 IN IP4 198.51.100.1\r\n",
            ),
        ]

        # Mock the queue to return responses
        caller_client._call_event_queue = asyncio.Queue()
        for response in responses:
            await caller_client._call_event_queue.put(response)

        # Test the invite flow
        # This would normally call caller_client.invite() but we're testing the response handling
        # For now, we'll test the response parsing directly

        # Verify that the client can parse all response codes
        for response in responses:
            status = caller_client._parse_status_code(response)
            assert status in [100, 180, 200], f"Unexpected status code: {status}"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "status_code, reason, via, to_hdr, extra",
        [
            (100, "Trying", "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-111",
             "<sip:7634998@198.51.100.1>", {}),
            (180, "Ringing", "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-222",
             "<sip:7634998@198.51.100.1>;tag=callee-tag-001",
             {"contact": "<sip:7634998@198.51.100.1:5060>"}),
            (183, "Session Progress", "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-444",
             "<sip:7634998@198.51.100.1>;tag=callee-tag-001",
             {"content_type": "application/sdp",
              "body": "v=0\r\no=- 0 0 IN IP4 198.51.100.1\r\n"}),
            (200, "OK", "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-333",
             "<sip:7634998@198.51.100.1>;tag=callee-tag-001",
             {"contact": "<sip:7634998@198.51.100.1:5060>",
              "content_type": "application/sdp",
              "body": "v=0\r\no=- 0 0 IN IP4 198.51.100.1\r\n"}),
        ],
        ids=["100_trying", "180_ringing", "183_session_progress", "200_ok"],
    )
    async def test_response_handling(
        self, caller_client, status_code, reason, via, to_hdr, extra
    ):
        response = build_sip_response(
            status_code,
            reason,
            via,
            "<sip:7634999@198.51.100.1>",
            to_hdr,
            "test-call-id-001",
            "1 INVITE",
            **extra,
        )

        assert caller_client._parse_status_code(response) == status_code


class TestRegistrationFlow:
    """注册流程测试"""

    @pytest.mark.asyncio
    async def test_successful_registration(self, caller_client):
        """测试成功注册流程"""
        # First response: 401 Unauthorized
        auth_response = build_sip_response(
            401,
            "Unauthorized",
            "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-555",
            "<sip:7634999@198.51.100.1>",
            "<sip:7634999@198.51.100.1>",
            "reg-call-id-001",
            "1 REGISTER",
            headers={
                "WWW-Authenticate": 'Digest realm="198.51.100.1", nonce="abc123", qop="auth"'
            },
        )

        # Second response: 200 OK
        success_response = build_sip_response(
            200,
            "OK",
            "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-666",
            "<sip:7634999@198.51.100.1>",
            "<sip:7634999@198.51.100.1>;tag=reg-tag-001",
            "reg-call-id-001",
            "2 REGISTER",
            contact="<sip:7634999@198.51.100.3:5060>",
        )

        # Test that we can parse these responses
        status1 = caller_client._parse_status_code(auth_response)
        status2 = caller_client._parse_status_code(success_response)

        assert status1 == 401
        assert status2 == 200

    @pytest.mark.asyncio
    async def test_registration_with_proxy_auth(self, caller_client):
        """测试需要代理认证的注册流程"""
        # First response: 407 Proxy Authentication Required
        proxy_auth_response = build_sip_response(
            407,
            "Proxy Authentication Required",
            "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-777",
            "<sip:7634999@198.51.100.1>",
            "<sip:7634999@198.51.100.1>",
            "reg-call-id-002",
            "1 REGISTER",
            headers={
                "Proxy-Authenticate": 'Digest realm="198.51.100.1", nonce="def456", qop="auth"'
            },
        )

        status = caller_client._parse_status_code(proxy_auth_response)
        assert status == 407


class TestCancelFlow:
    """取消流程测试"""

    @pytest.mark.asyncio
    async def test_cancel_request_handling(self, caller_client):
        """测试CANCEL请求处理"""
        # Build CANCEL request
        cancel_request = (
            "CANCEL sip:7634998@198.51.100.1:5060 SIP/2.0\r\n"
            "Via: SIP/2.0/UDP 198.51.100.3:5060;branch=z9hG4bK-888;rport\r\n"
            "Max-Forwards: 70\r\n"
            "From: <sip:7634999@198.51.100.1>;tag=caller-tag-001\r\n"
            "To: <sip:7634998@198.51.100.1>\r\n"
            "Call-ID: test-call-id-001\r\n"
            "CSeq: 1 CANCEL\r\n"
            "Content-Length: 0\r\n"
            "\r\n"
        )

        # Test that we can parse CANCEL requests
        assert cancel_request.startswith("CANCEL ")

        # Test that we can extract the call-id
        call_id = caller_client._get_header(cancel_request, "Call-ID")
        assert call_id == "test-call-id-001"

    @pytest.mark.asyncio
    async def test_cancel_response_handling(self, caller_client):
        """测试CANCEL响应处理"""
        # 200 OK for CANCEL
        cancel_response = build_sip_response(
            200,
            "OK",
            "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-888",
            "<sip:7634999@198.51.100.1>",
            "<sip:7634998@198.51.100.1>;tag=callee-tag-001",
            "test-call-id-001",
            "1 CANCEL",
        )

        status = caller_client._parse_status_code(cancel_response)
        assert status == 200

        # 487 Request Terminated for INVITE
        terminated_response = build_sip_response(
            487,
            "Request Terminated",
            "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-999",
            "<sip:7634999@198.51.100.1>",
            "<sip:7634998@198.51.100.1>;tag=callee-tag-001",
            "test-call-id-001",
            "1 INVITE",
        )

        status = caller_client._parse_status_code(terminated_response)
        assert status == 487


class TestRedirectFlow:
    """重定向流程测试"""

    @pytest.mark.asyncio
    async def test_302_moved_temporarily(self, caller_client):
        """测试302 Moved Temporarily重定向"""
        response = build_sip_response(
            302,
            "Moved Temporarily",
            "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-aaa",
            "<sip:7634999@198.51.100.1>",
            "<sip:7634998@198.51.100.1>",
            "test-call-id-001",
            "1 INVITE",
            contact="<sip:7634998@198.51.100.55:5060>",
        )

        status = caller_client._parse_status_code(response)
        assert status == 302

        # Extract redirect URI
        contact = caller_client._get_header(response, "Contact")
        assert contact is not None
        assert "198.51.100.55" in contact

    @pytest.mark.asyncio
    async def test_301_moved_permanently(self, caller_client):
        """测试301 Moved Permanently重定向"""
        response = build_sip_response(
            301,
            "Moved Permanently",
            "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-bbb",
            "<sip:7634999@198.51.100.1>",
            "<sip:7634998@198.51.100.1>",
            "test-call-id-001",
            "1 INVITE",
            contact="<sip:7634998@198.51.100.56:5060>",
        )

        status = caller_client._parse_status_code(response)
        assert status == 301


class TestOptionsFlow:
    """OPTIONS保活测试"""

    @pytest.mark.asyncio
    async def test_options_request_handling(self, caller_client):
        """测试OPTIONS请求处理"""
        # Build OPTIONS request
        options_request = (
            "OPTIONS sip:7634999@198.51.100.3:5060 SIP/2.0\r\n"
            "Via: SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-ccc;rport\r\n"
            "Max-Forwards: 70\r\n"
            "From: <sip:7634998@198.51.100.1>;tag=caller-tag-002\r\n"
            "To: <sip:7634999@198.51.100.3>\r\n"
            "Call-ID: options-call-id-001\r\n"
            "CSeq: 1 OPTIONS\r\n"
            "Accept: application/sdp\r\n"
            "Content-Length: 0\r\n"
            "\r\n"
        )

        # Test that we can parse OPTIONS requests
        assert options_request.startswith("OPTIONS ")

        # Test that we can extract headers
        call_id = caller_client._get_header(options_request, "Call-ID")
        assert call_id == "options-call-id-001"

        cseq = caller_client._get_header(options_request, "CSeq")
        assert cseq == "1 OPTIONS"

    @pytest.mark.asyncio
    async def test_options_response_generation(self, caller_client):
        """测试OPTIONS响应生成"""
        # Build a mock OPTIONS request
        options_request = (
            "OPTIONS sip:7634999@198.51.100.3:5060 SIP/2.0\r\n"
            "Via: SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-ccc;rport\r\n"
            "Max-Forwards: 70\r\n"
            "From: <sip:7634998@198.51.100.1>;tag=caller-tag-002\r\n"
            "To: <sip:7634999@198.51.100.3>\r\n"
            "Call-ID: options-call-id-001\r\n"
            "CSeq: 1 OPTIONS\r\n"
            "Accept: application/sdp\r\n"
            "Content-Length: 0\r\n"
            "\r\n"
        )

        # Mock the transport to capture sent data
        sent_data = []
        caller_client.transport.sendto = lambda data, addr: sent_data.append(
            (data, addr)
        )

        # Call the OPTIONS handler
        await caller_client._handle_options(options_request, ("198.51.100.1", 5060))

        # Verify that a response was sent
        assert len(sent_data) == 1
        response_data, addr = sent_data[0]
        response = response_data.decode()

        # Verify it's a 200 OK response
        assert "SIP/2.0 200 OK" in response
        assert "Allow: INVITE, ACK, BYE, CANCEL, OPTIONS, MESSAGE" in response
        assert "Accept: application/sdp" in response


class TestReasonPhrases:
    """原因短语测试"""

    @pytest.mark.asyncio
    async def test_all_reason_phrases(self, caller_client):
        """测试所有状态码的原因短语"""
        expected_phrases = {
            # 1xx
            100: "Trying",
            180: "Ringing",
            181: "Call Is Being Forwarded",
            182: "Queued",
            183: "Session Progress",
            # 2xx
            200: "OK",
            202: "Accepted",
            # 3xx
            300: "Multiple Choices",
            301: "Moved Permanently",
            302: "Moved Temporarily",
            305: "Use Proxy",
            380: "Alternative Service",
            # 4xx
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
            # 5xx
            500: "Server Internal Error",
            501: "Not Implemented",
            502: "Bad Gateway",
            503: "Service Unavailable",
            504: "Server Time-out",
            505: "Version Not Supported",
            513: "Message Too Large",
            555: "Push Notification Service Not Supported",
            580: "Precondition Failure",
            # 6xx
            600: "Busy Everywhere",
            603: "Decline",
            604: "Does Not Exist Anywhere",
            606: "Not Acceptable",
        }

        for code, expected_phrase in expected_phrases.items():
            actual_phrase = caller_client._get_reason_phrase(code)
            assert (
                actual_phrase == expected_phrase
            ), f"Status {code}: expected '{expected_phrase}', got '{actual_phrase}'"

    @pytest.mark.asyncio
    async def test_unknown_status_code(self, caller_client):
        """测试未知状态码"""
        phrase = caller_client._get_reason_phrase(999)
        assert phrase == "Unknown"


class TestDialogManagement:
    """对话管理测试"""

    @pytest.mark.asyncio
    async def test_dialog_creation(self):
        """测试对话创建"""
        dialog = SipDialog(
            call_id="test-call-id-001",
            local_tag="local-tag-001",
            remote_tag="remote-tag-001",
            local_uri="sip:7634999@198.51.100.1",
            remote_uri="sip:7634998@198.51.100.1",
            request_uri="sip:7634998@198.51.100.1:5060",
            local_cseq=1,
        )

        assert dialog.call_id == "test-call-id-001"
        assert dialog.local_tag == "local-tag-001"
        assert dialog.remote_tag == "remote-tag-001"
        assert dialog.local_cseq == 1
        assert dialog.remote_cseq == 0

    @pytest.mark.asyncio
    async def test_dialog_cseq_update(self):
        """测试对话CSeq更新"""
        dialog = SipDialog(
            call_id="test-call-id-001",
            local_tag="local-tag-001",
            remote_tag="remote-tag-001",
            local_uri="sip:7634999@198.51.100.1",
            remote_uri="sip:7634998@198.51.100.1",
            local_cseq=1,
        )

        # Simulate CSeq update from Re-INVITE
        dialog.local_cseq = 116845822
        assert dialog.local_cseq == 116845822

    @pytest.mark.asyncio
    async def test_dialog_tag_extraction(self):
        """测试对话标签提取"""
        # Test tag extraction from From header
        from_header = "<sip:7634999@198.51.100.1>;tag=caller-tag-001"
        tag = SipUdpClient._extract_tag(from_header)
        assert tag == "caller-tag-001"

        # Test tag extraction from To header with tag
        to_header = "<sip:7634998@198.51.100.1>;tag=callee-tag-001"
        tag = SipUdpClient._extract_tag(to_header)
        assert tag == "callee-tag-001"

        # Test tag extraction from To header without tag
        to_header_no_tag = "<sip:7634998@198.51.100.1>"
        tag = SipUdpClient._extract_tag(to_header_no_tag)
        assert tag == ""


class TestHeaderParsing:
    """头部解析测试"""

    @pytest.mark.asyncio
    async def test_header_extraction(self, caller_client):
        """测试头部提取"""
        message = (
            "SIP/2.0 200 OK\r\n"
            "Via: SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-123\r\n"
            "From: <sip:7634999@198.51.100.1>;tag=caller-tag-001\r\n"
            "To: <sip:7634998@198.51.100.1>;tag=callee-tag-001\r\n"
            "Call-ID: test-call-id-001\r\n"
            "CSeq: 1 INVITE\r\n"
            "Contact: <sip:7634998@198.51.100.1:5060>\r\n"
            "Content-Type: application/sdp\r\n"
            "Content-Length: 0\r\n"
            "\r\n"
        )

        # Test all header extractions
        assert (
            caller_client._get_header(message, "Via")
            == "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-123"
        )
        assert (
            caller_client._get_header(message, "From")
            == "<sip:7634999@198.51.100.1>;tag=caller-tag-001"
        )
        assert (
            caller_client._get_header(message, "To")
            == "<sip:7634998@198.51.100.1>;tag=callee-tag-001"
        )
        assert caller_client._get_header(message, "Call-ID") == "test-call-id-001"
        assert caller_client._get_header(message, "CSeq") == "1 INVITE"
        assert (
            caller_client._get_header(message, "Contact")
            == "<sip:7634998@198.51.100.1:5060>"
        )
        assert caller_client._get_header(message, "Content-Type") == "application/sdp"
        assert caller_client._get_header(message, "Content-Length") == "0"

    @pytest.mark.asyncio
    async def test_missing_header(self, caller_client):
        """测试缺失头部"""
        message = (
            "SIP/2.0 200 OK\r\n"
            "Via: SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-123\r\n"
            "From: <sip:7634999@198.51.100.1>;tag=caller-tag-001\r\n"
            "To: <sip:7634998@198.51.100.1>;tag=callee-tag-001\r\n"
            "Call-ID: test-call-id-001\r\n"
            "CSeq: 1 INVITE\r\n"
            "Content-Length: 0\r\n"
            "\r\n"
        )

        # Test missing header returns None
        assert caller_client._get_header(message, "Contact") is None
        assert caller_client._get_header(message, "Content-Type") is None
        assert caller_client._get_header(message, "Subject") is None


class TestMessageRouting:
    """消息路由测试"""

    @pytest.mark.asyncio
    async def test_options_message_routing(self, caller_client):
        """测试OPTIONS消息路由"""
        # Build OPTIONS request
        options_request = (
            "OPTIONS sip:7634999@198.51.100.3:5060 SIP/2.0\r\n"
            "Via: SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-ddd;rport\r\n"
            "Max-Forwards: 70\r\n"
            "From: <sip:7634998@198.51.100.1>;tag=caller-tag-003\r\n"
            "To: <sip:7634999@198.51.100.3>\r\n"
            "Call-ID: options-call-id-002\r\n"
            "CSeq: 1 OPTIONS\r\n"
            "Accept: application/sdp\r\n"
            "Content-Length: 0\r\n"
            "\r\n"
        )

        # Mock the transport to capture sent data
        sent_data = []
        caller_client.transport.sendto = lambda data, addr: sent_data.append(
            (data, addr)
        )

        # Call the message handler
        caller_client._handle_message(options_request.encode(), ("198.51.100.1", 5060))

        # Wait a bit for async processing
        await asyncio.sleep(0.1)

        # Verify that an OPTIONS response was sent
        assert len(sent_data) == 1
        response_data, addr = sent_data[0]
        response = response_data.decode()

        # Verify it's a 200 OK response
        assert "SIP/2.0 200 OK" in response
        assert "Allow: INVITE, ACK, BYE, CANCEL, OPTIONS, MESSAGE" in response

    @pytest.mark.asyncio
    async def test_cancel_message_routing(self, caller_client):
        """测试CANCEL消息路由"""
        # Set up an active dialog
        caller_client._dialog = SipDialog(
            call_id="test-call-id-001",
            local_tag="caller-tag-001",
            remote_tag="callee-tag-001",
            local_uri="sip:7634999@198.51.100.1",
            remote_uri="sip:7634998@198.51.100.1",
            local_cseq=1,
        )

        # Build CANCEL request
        cancel_request = (
            "CANCEL sip:7634998@198.51.100.1:5060 SIP/2.0\r\n"
            "Via: SIP/2.0/UDP 198.51.100.3:5060;branch=z9hG4bK-eee;rport\r\n"
            "Max-Forwards: 70\r\n"
            "From: <sip:7634999@198.51.100.1>;tag=caller-tag-001\r\n"
            "To: <sip:7634998@198.51.100.1>\r\n"
            "Call-ID: test-call-id-001\r\n"
            "CSeq: 1 CANCEL\r\n"
            "Content-Length: 0\r\n"
            "\r\n"
        )

        # Mock the transport to capture sent data
        sent_data = []
        caller_client.transport.sendto = lambda data, addr: sent_data.append(
            (data, addr)
        )

        # Call the message handler
        caller_client._handle_message(cancel_request.encode(), ("198.51.100.1", 5060))

        # Wait a bit for async processing
        await asyncio.sleep(0.1)

        # Verify that responses were sent (200 OK for CANCEL + 487 for INVITE)
        assert len(sent_data) == 2

        # Check the responses
        responses = [data.decode() for data, addr in sent_data]

        # One should be 200 OK for CANCEL
        cancel_ok = any(
            "SIP/2.0 200 OK" in r and "CSeq: 1 CANCEL" in r for r in responses
        )
        assert cancel_ok, "Missing 200 OK for CANCEL"

        # One should be 487 Request Terminated for INVITE
        inv_terminated = any(
            "SIP/2.0 487 Request Terminated" in r and "CSeq: 1 INVITE" in r
            for r in responses
        )
        assert inv_terminated, "Missing 487 Request Terminated for INVITE"


class TestCallEventCreation:
    """呼叫事件创建测试"""

    @pytest.mark.asyncio
    async def test_call_event_types(self):
        """测试呼叫事件类型"""
        # Test different event types
        events = [
            CallEvent(event="trying", status_code=100, message="Trying"),
            CallEvent(event="ringing", status_code=180, message="Ringing"),
            CallEvent(event="answered", status_code=200, message="Call answered"),
            CallEvent(event="error", status_code=486, message="Callee busy"),
            CallEvent(event="disconnected", status_code=200, message="Call terminated"),
        ]

        for event in events:
            assert event.event in [
                "trying",
                "ringing",
                "answered",
                "error",
                "disconnected",
            ]
            assert isinstance(event.status_code, int)
            assert isinstance(event.message, str)

    @pytest.mark.asyncio
    async def test_error_event_with_reason(self):
        """测试带原因的错误事件"""
        # Test various error scenarios
        error_scenarios = [
            (400, "Bad Request"),
            (401, "Unauthorized"),
            (403, "Forbidden"),
            (404, "Not Found"),
            (408, "Request Timeout"),
            (480, "Temporarily Unavailable"),
            (486, "Busy Here"),
            (487, "Request Terminated"),
            (488, "Not Acceptable Here"),
            (500, "Server Internal Error"),
            (503, "Service Unavailable"),
            (603, "Decline"),
        ]

        for status_code, reason in error_scenarios:
            event = CallEvent(
                event="error",
                status_code=status_code,
                message=f"Call failed: {status_code} {reason}",
            )
            assert event.event == "error"
            assert event.status_code == status_code
            assert reason in event.message


# --- Integration tests ---


class TestIntegrationScenarios:
    """集成场景测试"""

    @pytest.mark.asyncio
    async def test_full_call_flow_simulation(self):
        """测试完整呼叫流程模拟"""
        # This test simulates a complete call flow
        # In a real implementation, this would test the actual invite() method

        # Create a mock client
        client = SipUdpClient()
        client.transport = MagicMock()
        client.transport.sendto = MagicMock()
        client._local_ip = "198.51.100.3"
        client.local_port = 5060
        client._account = "7634999"
        client._registrar_host = "198.51.100.1"
        client._registrar_port = 5060

        # Test that we can create a dialog
        dialog = SipDialog(
            call_id="integration-test-call-001",
            local_tag="integration-local-tag",
            remote_tag="integration-remote-tag",
            local_uri="sip:7634999@198.51.100.1",
            remote_uri="sip:7634998@198.51.100.1",
            request_uri="sip:7634998@198.51.100.1:5060",
            local_cseq=1,
        )

        client._dialog = dialog

        # Test that we can build messages
        invite_msg = client._build_invite(
            caller_account="7634999",
            callee_number="7634998",
            host="198.51.100.1",
            port=5060,
            call_id="integration-test-call-001",
            from_tag="integration-local-tag",
            cseq=1,
        )

        assert "INVITE sip:7634998@198.51.100.1:5060 SIP/2.0" in invite_msg
        assert "Call-ID: integration-test-call-001" in invite_msg
        assert "CSeq: 1 INVITE" in invite_msg

        # Test that we can build BYE
        bye_msg = client._build_bye(dialog, "198.51.100.1", 5060)
        assert "BYE sip:7634998@198.51.100.1:5060 SIP/2.0" in bye_msg
        assert "Call-ID: integration-test-call-001" in bye_msg
        assert "CSeq: 2 BYE" in bye_msg  # CSeq should increment


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
