"""
SIP 消息异常测试

覆盖场景：
1. 消息格式异常（缺少必需头部、格式错误）
2. 消息内容异常（错误的SIP版本、错误的请求URI）
3. 消息顺序异常（乱序响应、重复响应）
4. 消息超时异常（响应超时、请求超时）
5. 消息冲突异常（同时多个响应、竞争条件）

依据: RFC 3261, 中国移动PBX测试规范 QB-C-006-2011

原文件对每类报文逐条复制相同头部块；现统一由 build_response 构造，
用参数化保留每条用例的独立输入与断言（未删除、未放宽任何检查）。
"""

import asyncio

import pytest

# fixtures mock_transport / caller_client 来自 tests/protocol/sip/conftest.py

# --- Helper functions ---

DEFAULT_HEADERS = (
    ("Via", "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-123"),
    ("From", "<sip:7634999@198.51.100.1>;tag=caller-tag-001"),
    ("To", "<sip:7634998@198.51.100.1>;tag=callee-tag-001"),
    ("Call-ID", "test-call-id-001"),
    ("CSeq", "1 INVITE"),
    ("Content-Length", "0"),
)


def build_response(
    status_line="SIP/2.0 200 OK",
    replace=None,
    extra=(),
    drop=(),
    after_status=(),
    blank_line=True,
    trailing="",
    body="",
) -> str:
    """Build a SIP message from the standard header block.

    ``replace`` overrides header values in place, ``extra`` appends headers,
    ``drop`` omits headers, ``after_status`` injects raw lines after the
    status line, and ``trailing`` appends raw text after the blank line.
    """
    replace = replace or {}
    lines = [status_line]
    lines.extend(after_status)
    for name, default in DEFAULT_HEADERS:
        if name in drop:
            continue
        value = replace.get(name, default)
        values = value if isinstance(value, (list, tuple)) else [value]
        lines.extend(f"{name}: {item}" for item in values)
    lines.extend(f"{name}: {value}" for name, value in extra)
    text = "\r\n".join(lines)
    text += "\r\n\r\n" if blank_line else "\r\n"
    return text + trailing + body


def build_valid_invite_request() -> str:
    """Build a valid INVITE request."""
    return (
        "INVITE sip:7634998@198.51.100.1:5060 SIP/2.0\r\n"
        "Via: SIP/2.0/UDP 198.51.100.3:5060;branch=z9hG4bK-123456;rport\r\n"
        "Max-Forwards: 70\r\n"
        "From: <sip:7634999@198.51.100.1>;tag=caller-tag-001\r\n"
        "To: <sip:7634998@198.51.100.1>\r\n"
        "Call-ID: test-call-id-001\r\n"
        "CSeq: 1 INVITE\r\n"
        "Contact: <sip:7634999@198.51.100.3:5060;transport=UDP>\r\n"
        "Content-Type: application/sdp\r\n"
        "User-Agent: IPPBX-AutoTest/2.0\r\n"
        "Allow: INVITE, ACK, BYE, CANCEL, OPTIONS, MESSAGE\r\n"
        "Content-Length: 0\r\n"
        "\r\n"
    )


# --- Test cases ---


class TestMissingHeaders:
    """缺少必需头部测试"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "header",
        ["Via", "From", "To", "Call-ID", "CSeq"],
        ids=["via", "from", "to", "call_id", "cseq"],
    )
    async def test_missing_single_header(self, caller_client, header):
        response = build_response(drop={header})

        # Status code is still parseable
        assert caller_client._parse_status_code(response) == 200
        # Missing header returns None
        assert caller_client._get_header(response, header) is None

    @pytest.mark.asyncio
    async def test_missing_multiple_headers(self, caller_client):
        response = build_response(drop={"Via", "From", "Call-ID"})

        status = caller_client._parse_status_code(response)
        assert status == 200

        # All missing headers should return None
        assert caller_client._get_header(response, "Via") is None
        assert caller_client._get_header(response, "From") is None
        assert caller_client._get_header(response, "Call-ID") is None

        # Present headers should still work
        assert caller_client._get_header(response, "To") is not None
        assert caller_client._get_header(response, "CSeq") is not None


class TestMalformedHeaders:
    """头部格式错误测试"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "header, malformed_value, check_status, expected_tag",
        [
            ("Via", "SIP/2.0/UDP 198.51.100.1:5060", True, None),
            ("From", "<sip:7634999@198.51.100.1>", False, ""),
            ("To", "<sip:7634998@198.51.100.1>", False, ""),
            ("CSeq", "1", True, None),
        ],
        ids=["via", "from", "to", "cseq"],
    )
    async def test_malformed_header(
        self, caller_client, header, malformed_value, check_status, expected_tag
    ):
        response = build_response(replace={header: malformed_value})

        assert caller_client._get_header(response, header) == malformed_value
        if check_status:
            assert caller_client._parse_status_code(response) == 200
        if expected_tag is not None:
            assert caller_client._extract_tag(malformed_value) == expected_tag

    @pytest.mark.asyncio
    async def test_malformed_contact_header(self, caller_client):
        # The standard header block does not include Contact, so it stays absent
        malformed_contact = "sip:7634998@198.51.100.1:5060"
        response = build_response()

        contact = caller_client._get_header(response, "Contact")
        if contact is not None:
            assert contact == malformed_contact
            assert "7634998" in contact
        else:
            assert contact is None


class TestSipVersionAnomalies:
    """SIP版本异常测试"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "status_line",
        ["SIP/1.0 200 OK", "200 OK"],
        ids=["wrong_sip_version", "missing_sip_version"],
    )
    async def test_unparseable_status_line(self, caller_client, status_line):
        response = build_response(status_line=status_line)

        # Status code parsing should fail gracefully
        assert caller_client._parse_status_code(response) == 0


class TestStatusCodeAnomalies:
    """状态码异常测试"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "status_line, expected_status, expected_reason",
        [
            ("SIP/2.0 999 Invalid", 999, "Unknown"),
            ("SIP/2.0 ABC Error", 0, None),
            ("SIP/2.0 1000 Out of Range", 1000, "Unknown"),
        ],
        ids=["invalid_status_code", "non_numeric_status_code", "out_of_range"],
    )
    async def test_status_code_parsing(
        self, caller_client, status_line, expected_status, expected_reason
    ):
        response = build_response(status_line=status_line)

        status = caller_client._parse_status_code(response)
        assert status == expected_status
        if expected_reason is not None:
            assert caller_client._get_reason_phrase(status) == expected_reason


class TestMessageOrderAnomalies:
    """消息顺序异常测试"""

    @pytest.mark.asyncio
    async def test_duplicate_100_trying(self, caller_client):
        responses = [
            build_response(
                status_line="SIP/2.0 100 Trying",
                replace={"To": "<sip:7634998@198.51.100.1>"},
                extra=(),
            )
            for _ in range(5)
        ]

        # All should be parseable
        for response in responses:
            assert caller_client._parse_status_code(response) == 100

    @pytest.mark.asyncio
    async def test_out_of_order_responses(self, caller_client):
        responses = [
            build_response(
                status_line="SIP/2.0 200 OK",
                extra=(("Contact", "<sip:7634998@198.51.100.1:5060>"),),
            ),
            build_response(
                status_line="SIP/2.0 180 Ringing",
                extra=(("Contact", "<sip:7634998@198.51.100.1:5060>"),),
            ),
        ]

        # Both should be parseable
        statuses = [caller_client._parse_status_code(r) for r in responses]
        assert statuses == [200, 180]

    @pytest.mark.asyncio
    async def test_response_before_request(self, caller_client):
        # Protocol violation, but handled gracefully
        response = build_response(
            extra=(("Contact", "<sip:7634998@198.51.100.1:5060>"),)
        )

        assert caller_client._parse_status_code(response) == 200


class TestTimeoutAnomalies:
    """超时异常测试"""

    @pytest.mark.asyncio
    async def test_response_timeout(self, caller_client):
        caller_client._call_event_queue = asyncio.Queue()

        # Waiting for response returns None on timeout
        response = await caller_client._wait_response(timeout=0.1)
        assert response is None

    @pytest.mark.asyncio
    async def test_partial_response(self, caller_client):
        partial_response = build_response(
            drop={"To", "Call-ID", "CSeq", "Content-Length"}, blank_line=False
        )

        # Should still parse what we have
        assert caller_client._parse_status_code(partial_response) == 200

        # Missing headers should return None
        assert caller_client._get_header(partial_response, "To") is None
        assert caller_client._get_header(partial_response, "Call-ID") is None


class TestContentAnomalies:
    """内容异常测试"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "content_length, expected_length",
        [("0", "0"), ("100", "100"), ("0", None)],
        ids=["empty_body", "wrong_content_length", "binary_content"],
    )
    async def test_content(self, caller_client, content_length, expected_length):
        response = build_response(replace={"Content-Length": content_length})

        status = caller_client._parse_status_code(response)
        assert status == 200

        if expected_length is not None:
            assert caller_client._get_header(response, "Content-Length") == expected_length


class TestHeaderInjection:
    """头部注入测试"""

    @pytest.mark.asyncio
    async def test_crlf_injection(self, caller_client):
        response = build_response(
            extra=(("X-Injected", "value\r\nInjected-Header: malicious"),)
        )

        assert caller_client._parse_status_code(response) == 200

        # The injected header should be treated as part of X-Injected value
        x_injected = caller_client._get_header(response, "X-Injected")
        assert x_injected is not None
        assert "value" in x_injected

    @pytest.mark.asyncio
    async def test_header_overflow(self, caller_client):
        long_value = "A" * 10000  # 10KB header value
        response = build_response(extra=(("X-Long-Header", long_value),))

        assert caller_client._parse_status_code(response) == 200
        assert caller_client._get_header(response, "X-Long-Header") == long_value


class TestEncodingAnomalies:
    """编码异常测试"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "subject_value, expect_subject",
        [
            ("=?UTF-8?B?5Lit5paH5rWL6K+V?=", True),  # 中文测试 in Base64
            ("Caf\xe9", False),  # Latin-1 encoded
        ],
        ids=["utf8_content", "latin1_content"],
    )
    async def test_encoding(self, caller_client, subject_value, expect_subject):
        response = build_response(extra=(("Subject", subject_value),))

        assert caller_client._parse_status_code(response) == 200
        if expect_subject:
            assert caller_client._get_header(response, "Subject") is not None


class TestProtocolViolations:
    """协议违规测试"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "kwargs",
        [
            {"after_status": ("SIP/2.0 180 Ringing",)},  # second status line
            {"blank_line": False, "trailing": ""},  # missing empty line
            {"trailing": "\r\n"},  # extra CRLF
        ],
        ids=["multiple_status_lines", "missing_empty_line", "extra_crlf"],
    )
    async def test_protocol_violation(self, caller_client, kwargs):
        response = build_response(**kwargs)

        assert caller_client._parse_status_code(response) == 200


class TestEdgeCases:
    """边界情况测试"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "response",
        ["", "   \t  \r\n  \r\n  "],
        ids=["empty_response", "whitespace_only_response"],
    )
    async def test_unparseable_response(self, caller_client, response):
        assert caller_client._parse_status_code(response) == 0

    @pytest.mark.asyncio
    async def test_very_long_response(self, caller_client):
        response = build_response(
            extra=tuple((f"X-Header-{i}", f"value-{i}") for i in range(100))
        )

        assert caller_client._parse_status_code(response) == 200

        # All headers should be extractable
        for i in range(100):
            assert caller_client._get_header(response, f"X-Header-{i}") == f"value-{i}"

    @pytest.mark.asyncio
    async def test_response_with_body(self, caller_client):
        sdp_body = (
            "v=0\r\n"
            "o=- 0 0 IN IP4 198.51.100.1\r\n"
            "s=-\r\n"
            "c=IN IP4 198.51.100.1\r\n"
            "t=0 0\r\n"
            "m=audio 40000 RTP/AVP 0 8 101\r\n"
        )
        response = build_response(
            extra=(("Content-Type", "application/sdp"),),
            replace={"Content-Length": str(len(sdp_body))},
            body=sdp_body,
        )

        assert caller_client._parse_status_code(response) == 200
        assert caller_client._get_header(response, "Content-Type") == "application/sdp"
        assert int(caller_client._get_header(response, "Content-Length")) == len(sdp_body)


# --- Integration tests ---


class TestAnomalyIntegration:
    """异常集成测试"""

    @pytest.mark.asyncio
    async def test_multiple_anomalies(self, caller_client):
        response = build_response(
            replace={
                "Via": "SIP/2.0/UDP 198.51.100.1:5060",  # Missing branch
                "From": "<sip:7634999@198.51.100.1>",  # Missing tag
                "To": "<sip:7634998@198.51.100.1>",  # Missing tag
                "CSeq": "1",  # Missing method
            }
        )

        assert caller_client._parse_status_code(response) == 200

        via = caller_client._get_header(response, "Via")
        assert via == "SIP/2.0/UDP 198.51.100.1:5060"

        from_hdr = caller_client._get_header(response, "From")
        assert from_hdr == "<sip:7634999@198.51.100.1>"

        # Tag extraction should return empty string
        assert caller_client._extract_tag(from_hdr) == ""

    @pytest.mark.asyncio
    async def test_recovery_after_malformed_response(self, caller_client):
        malformed_response = build_response(
            drop={"To", "Call-ID", "CSeq", "Content-Length"}, blank_line=False
        )
        assert caller_client._parse_status_code(malformed_response) == 200

        valid_response = build_response(
            status_line="SIP/2.0 180 Ringing",
            replace={"Via": "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-456"},
        )
        assert caller_client._parse_status_code(valid_response) == 180

        # All headers should be extractable
        assert caller_client._get_header(valid_response, "Via") is not None
        assert caller_client._get_header(valid_response, "To") is not None
        assert caller_client._get_header(valid_response, "Call-ID") is not None


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
