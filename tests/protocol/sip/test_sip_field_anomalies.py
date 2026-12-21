"""
SIP 字段异常测试

覆盖场景：
1. 头部字段格式异常（缺少必需参数、参数格式错误）
2. 头部字段值异常（无效URI、无效参数值）
3. 头部字段组合异常（不一致的头部、冲突的头部）
4. 头部字段语义异常（错误的语义、不匹配的头部）
5. 头部字段编码异常（特殊字符、转义字符）

依据: RFC 3261, 中国移动PBX测试规范 QB-C-006-2011

用例族（Via/From/To/CSeq/Call-ID 等）原本逐条复制同样的报文与断言，
现改为参数化表驱动；每个参数仍对应原来的一条独立断言检查，未删除或放宽。
"""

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


def build_response(replace=None, extra=(), drop=(), status="200 OK") -> str:
    """Build a SIP response, replacing/removing default headers or appending extra ones.

    ``replace`` maps a header name to a value or a list of values (duplicate headers).
    ``extra`` appends ``(name, value)`` lines; ``drop`` omits default headers.
    """
    replace = replace or {}
    lines = [f"SIP/2.0 {status}"]
    for name, default in DEFAULT_HEADERS:
        if name in drop:
            continue
        value = replace.get(name, default)
        values = value if isinstance(value, (list, tuple)) else [value]
        lines.extend(f"{name}: {item}" for item in values)
    lines.extend(f"{name}: {value}" for name, value in extra)
    return "\r\n".join(lines) + "\r\n\r\n"


# --- Test cases ---


class TestViaFieldAnomalies:
    """Via头部字段异常测试"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "via_value, must_contain, must_not_contain",
        [
            ("SIP/2.0/UDP 198.51.100.1:5060", (), ("branch",)),
            (
                "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-123",
                (),
                ("rport",),
            ),
            (
                "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-123;"
                "received=198.51.100.3",
                ("received=198.51.100.3",),
                (),
            ),
            (
                "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-123;"
                "maddr=239.0.0.1",
                ("maddr=239.0.0.1",),
                (),
            ),
            (
                "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-123;ttl=16",
                ("ttl=16",),
                (),
            ),
            (
                "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-123;rport;"
                "received=198.51.100.3;ttl=16",
                ("branch=z9hG4bK-123", "rport", "received=198.51.100.3", "ttl=16"),
                (),
            ),
            (
                "SIP/3.0/UDP 198.51.100.1:5060;branch=z9hG4bK-123",
                ("SIP/3.0",),
                (),
            ),
            (
                "SIP/2.0/TCP 198.51.100.1:5060;branch=z9hG4bK-123",
                ("TCP",),
                (),
            ),
        ],
        ids=[
            "missing_branch",
            "missing_rport",
            "with_received",
            "with_maddr",
            "with_ttl",
            "with_multiple_params",
            "wrong_protocol",
            "wrong_transport",
        ],
    )
    async def test_via_header(
        self, caller_client, via_value, must_contain, must_not_contain
    ):
        response = build_response(replace={"Via": via_value})

        via = caller_client._get_header(response, "Via")
        assert via == via_value
        for token in must_contain:
            assert token in via
        for token in must_not_contain:
            assert token not in via


class TestFromFieldAnomalies:
    """From头部字段异常测试"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "from_value, must_contain, expected_tag",
        [
            ("<sip:7634999@198.51.100.1>", (), ""),
            (
                '"John Doe" <sip:7634999@198.51.100.1>;tag=caller-tag-001',
                ("John Doe",),
                None,
            ),
            (
                "<sip:7634999@198.51.100.1;transport=udp>;tag=caller-tag-001",
                ("transport=udp",),
                None,
            ),
            (
                "<sip:7634999@198.51.100.1>;tag=caller-tag-001;custom=value",
                ("custom=value",),
                None,
            ),
            ("sip:7634999@198.51.100.1;tag=caller-tag-001", (), None),
            ("<>;tag=caller-tag-001", (), None),
            (
                "<sip:7634999@198.51.100.1>;tag=caller-tag-001!@#$%^&*()",
                (),
                "caller-tag-001!@#$%^&*()",
            ),
        ],
        ids=[
            "missing_tag",
            "with_display_name",
            "with_uri_params",
            "with_header_params",
            "wrong_uri_format",
            "empty_uri",
            "special_chars_in_tag",
        ],
    )
    async def test_from_header(self, caller_client, from_value, must_contain, expected_tag):
        response = build_response(replace={"From": from_value})

        from_hdr = caller_client._get_header(response, "From")
        assert from_hdr == from_value
        for token in must_contain:
            assert token in from_hdr
        if expected_tag is not None:
            assert caller_client._extract_tag(from_hdr) == expected_tag


class TestToFieldAnomalies:
    """To头部字段异常测试"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "to_value, must_contain, expected_tag",
        [
            ("<sip:7634998@198.51.100.1>", (), ""),
            (
                '"Jane Smith" <sip:7634998@198.51.100.1>;tag=callee-tag-001',
                ("Jane Smith",),
                None,
            ),
            (
                "<sip:7634998@198.51.100.1;transport=udp>;tag=callee-tag-001",
                ("transport=udp",),
                None,
            ),
            (
                "<sip:7634998@198.51.100.1>;tag=callee-tag-001;custom=value",
                ("custom=value",),
                None,
            ),
            ("sip:7634998@198.51.100.1;tag=callee-tag-001", (), None),
            ("<>;tag=callee-tag-001", (), None),
        ],
        ids=[
            "missing_tag",
            "with_display_name",
            "with_uri_params",
            "with_header_params",
            "wrong_uri_format",
            "empty_uri",
        ],
    )
    async def test_to_header(self, caller_client, to_value, must_contain, expected_tag):
        response = build_response(replace={"To": to_value})

        to_hdr = caller_client._get_header(response, "To")
        assert to_hdr == to_value
        for token in must_contain:
            assert token in to_hdr
        if expected_tag is not None:
            assert caller_client._extract_tag(to_hdr) == expected_tag


class TestCSeqFieldAnomalies:
    """CSeq头部字段异常测试"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "cseq_value, numeric_check",
        [
            ("1", None),
            ("1 REGISTER", None),
            ("0 INVITE", None),
            ("116845822 INVITE", "int"),
            ("-1 INVITE", None),
            ("ABC INVITE", "value_error"),
        ],
        ids=[
            "missing_method",
            "wrong_method",
            "zero_sequence",
            "large_sequence",
            "negative_sequence",
            "non_numeric_sequence",
        ],
    )
    async def test_cseq_header(self, caller_client, cseq_value, numeric_check):
        response = build_response(replace={"CSeq": cseq_value})

        cseq = caller_client._get_header(response, "CSeq")
        assert cseq == cseq_value

        if numeric_check == "int":
            assert int(cseq.split()[0]) == 116845822
        elif numeric_check == "value_error":
            with pytest.raises(ValueError):
                int(cseq.split()[0])


class TestCallIDFieldAnomalies:
    """Call-ID头部字段异常测试"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "call_id_value",
        [
            "test-call-id-001@198.51.100.1",
            "local-part-123456",
            "",
            'test-call-id-001!@#$%^&*()_+-=[]{}|;:\'",./<>?',
        ],
        ids=["with_host", "with_local_part", "empty", "with_special_chars"],
    )
    async def test_call_id_header(self, caller_client, call_id_value):
        response = build_response(replace={"Call-ID": call_id_value})

        call_id = caller_client._get_header(response, "Call-ID")
        assert call_id == call_id_value


class TestContactFieldAnomalies:
    """Contact头部字段异常测试"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "contact_value, must_contain",
        [
            ("", ()),
            ('"John Doe" <sip:7634998@198.51.100.1:5060>', ("John Doe",)),
            ("<sip:7634998@198.51.100.1:5060;transport=udp>", ("transport=udp",)),
            ("<sip:7634998@198.51.100.1:5060>;expires=3600", ("expires=3600",)),
            ("sip:7634998@198.51.100.1:5060", ()),
            ("*", ()),
        ],
        ids=[
            "missing_uri",
            "with_display_name",
            "with_uri_params",
            "with_header_params",
            "wrong_uri_format",
            "with_wildcard",
        ],
    )
    async def test_contact_header(self, caller_client, contact_value, must_contain):
        response = build_response(extra=(("Contact", contact_value),))

        contact = caller_client._get_header(response, "Contact")
        assert contact == contact_value
        for token in must_contain:
            assert token in contact


class TestContentFieldAnomalies:
    """Content头部字段异常测试"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "header, header_value, expected",
        [
            ("Content-Type", None, None),
            ("Content-Type", "text/html", "text/html"),
            ("Content-Length", "100", "100"),
            ("Content-Length", "0", "0"),
            ("Content-Length", "-1", "-1"),
            ("Content-Length", "ABC", "ABC"),
        ],
        ids=[
            "content_type_missing",
            "content_type_wrong",
            "content_length_mismatch",
            "content_length_zero",
            "content_length_negative",
            "content_length_non_numeric",
        ],
    )
    async def test_content_header(self, caller_client, header, header_value, expected):
        if header_value is None:
            response = build_response()
        elif header == "Content-Length":
            response = build_response(replace={header: header_value})
        else:
            response = build_response(extra=((header, header_value),))

        value = caller_client._get_header(response, header)
        if expected is None:
            assert value is None
        else:
            assert value == expected


class TestMaxForwardsFieldAnomalies:
    """Max-Forwards头部字段异常测试"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "max_forwards_value", ["0", "255", "-1", "ABC"],
        ids=["zero", "large_value", "negative", "non_numeric"],
    )
    async def test_max_forwards_header(self, caller_client, max_forwards_value):
        response = build_response(extra=(("Max-Forwards", max_forwards_value),))

        max_forwards = caller_client._get_header(response, "Max-Forwards")
        assert max_forwards == max_forwards_value


class TestUserAgentFieldAnomalies:
    """User-Agent头部字段异常测试"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "user_agent_value, expected",
        [
            (None, None),
            ("", ""),
            ("A" * 1000, "A" * 1000),
            ("SIPp (1.2.3)", "SIPp (1.2.3)"),
        ],
        ids=["missing", "empty", "long", "with_comments"],
    )
    async def test_user_agent_header(self, caller_client, user_agent_value, expected):
        if user_agent_value is None:
            response = build_response()
        else:
            response = build_response(extra=(("User-Agent", user_agent_value),))

        user_agent = caller_client._get_header(response, "User-Agent")
        if expected is None:
            assert user_agent is None
        else:
            assert user_agent == expected


class TestAllowFieldAnomalies:
    """Allow头部字段异常测试"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "allow_value, expected",
        [
            (None, None),
            ("INVITE", "INVITE"),
            (
                "INVITE, ACK, BYE, CANCEL, OPTIONS, MESSAGE",
                "INVITE, ACK, BYE, CANCEL, OPTIONS, MESSAGE",
            ),
            (
                "INVITE, ACK, BYE, CANCEL, OPTIONS, MESSAGE, UNKNOWN",
                "INVITE, ACK, BYE, CANCEL, OPTIONS, MESSAGE, UNKNOWN",
            ),
        ],
        ids=["missing", "single_method", "multiple_methods", "unknown_method"],
    )
    async def test_allow_header(self, caller_client, allow_value, expected):
        if allow_value is None:
            response = build_response()
        else:
            response = build_response(extra=(("Allow", allow_value),))

        allow = caller_client._get_header(response, "Allow")
        if expected is None:
            assert allow is None
        else:
            assert allow == expected


class TestExpiresFieldAnomalies:
    """Expires头部字段异常测试"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "expires_value, expected",
        [
            (None, None),
            ("0", "0"),
            ("86400", "86400"),
            ("-1", "-1"),
            ("ABC", "ABC"),
        ],
        ids=["missing", "zero", "large_value", "negative", "non_numeric"],
    )
    async def test_expires_header(self, caller_client, expires_value, expected):
        if expires_value is None:
            response = build_response()
        else:
            response = build_response(extra=(("Expires", expires_value),))

        expires = caller_client._get_header(response, "Expires")
        if expected is None:
            assert expires is None
        else:
            assert expires == expected


class TestFieldConsistency:
    """字段一致性测试"""

    @pytest.mark.asyncio
    async def test_call_id_consistency(self, caller_client):
        response1 = build_response()
        response2 = build_response(
            replace={"Via": "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-456",
                     "Call-ID": "test-call-id-002"}
        )

        call_id1 = caller_client._get_header(response1, "Call-ID")
        call_id2 = caller_client._get_header(response2, "Call-ID")

        assert call_id1 == "test-call-id-001"
        assert call_id2 == "test-call-id-002"
        assert call_id1 != call_id2

    @pytest.mark.asyncio
    async def test_cseq_consistency(self, caller_client):
        response1 = build_response()
        response2 = build_response(
            replace={"Via": "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-456",
                     "CSeq": "2 INVITE"}
        )

        cseq1 = caller_client._get_header(response1, "CSeq")
        cseq2 = caller_client._get_header(response2, "CSeq")

        assert cseq1 == "1 INVITE"
        assert cseq2 == "2 INVITE"
        assert cseq1 != cseq2

    @pytest.mark.asyncio
    async def test_tag_consistency(self, caller_client):
        response1 = build_response()
        response2 = build_response(
            replace={"Via": "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-456",
                     "To": "<sip:7634998@198.51.100.1>;tag=callee-tag-002"}
        )

        from_hdr1 = caller_client._get_header(response1, "From")
        from_hdr2 = caller_client._get_header(response2, "From")
        to_hdr1 = caller_client._get_header(response1, "To")
        to_hdr2 = caller_client._get_header(response2, "To")

        # From tags should be the same
        from_tag1 = caller_client._extract_tag(from_hdr1)
        from_tag2 = caller_client._extract_tag(from_hdr2)
        assert from_tag1 == from_tag2 == "caller-tag-001"

        # To tags should be different
        to_tag1 = caller_client._extract_tag(to_hdr1)
        to_tag2 = caller_client._extract_tag(to_hdr2)
        assert to_tag1 == "callee-tag-001"
        assert to_tag2 == "callee-tag-002"
        assert to_tag1 != to_tag2


class TestFieldEncoding:
    """字段编码测试"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "from_value, must_contain",
        [
            ("<sip:user%20name@198.51.100.1>;tag=caller-tag-001", ("user%20name",)),
            ('"用户" <sip:7634999@198.51.100.1>;tag=caller-tag-001', ("用户",)),
            (
                '"User \\"Name\\"" <sip:7634999@198.51.100.1>;tag=caller-tag-001',
                ('\\"Name\\"',),
            ),
        ],
        ids=["special_chars_in_uri", "unicode_in_display_name", "quoted_string_in_header"],
    )
    async def test_from_header_encoding(self, caller_client, from_value, must_contain):
        response = build_response(replace={"From": from_value})

        from_hdr = caller_client._get_header(response, "From")
        assert from_hdr == from_value
        for token in must_contain:
            assert token in from_hdr


class TestFieldCombinationAnomalies:
    """字段组合异常测试"""

    @pytest.mark.asyncio
    async def test_duplicate_headers(self, caller_client):
        response = build_response(
            replace={"Via": [
                "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-123",
                "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-456",
            ]}
        )

        # Should return the first Via
        via = caller_client._get_header(response, "Via")
        assert via == "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-123"

    @pytest.mark.asyncio
    async def test_conflicting_headers(self, caller_client):
        response = build_response(
            replace={"Call-ID": ["test-call-id-001", "test-call-id-002"]}
        )

        # Should return the first Call-ID
        call_id = caller_client._get_header(response, "Call-ID")
        assert call_id == "test-call-id-001"

    @pytest.mark.asyncio
    async def test_headers_with_different_cases(self, caller_client):
        response = build_response(
            drop={"From", "To"},
            extra=(
                ("FROM", "<sip:7634999@198.51.100.1>;tag=caller-tag-001"),
                ("to", "<sip:7634998@198.51.100.1>;tag=callee-tag-001"),
            ),
        )

        # Should be case-insensitive
        from_hdr = caller_client._get_header(response, "From")
        to_hdr = caller_client._get_header(response, "To")

        assert from_hdr == "<sip:7634999@198.51.100.1>;tag=caller-tag-001"
        assert to_hdr == "<sip:7634998@198.51.100.1>;tag=callee-tag-001"


# --- Integration tests ---


class TestFieldAnomalyIntegration:
    """字段异常集成测试"""

    @pytest.mark.asyncio
    async def test_multiple_field_anomalies(self, caller_client):
        # Missing Via branch, From/To tag and CSeq method
        response = build_response(
            replace={
                "Via": "SIP/2.0/UDP 198.51.100.1:5060",
                "From": "<sip:7634999@198.51.100.1>",
                "To": "<sip:7634998@198.51.100.1>",
                "CSeq": "1",
            }
        )

        # Should parse what we can
        status = caller_client._parse_status_code(response)
        assert status == 200

        via = caller_client._get_header(response, "Via")
        assert via == "SIP/2.0/UDP 198.51.100.1:5060"

        from_hdr = caller_client._get_header(response, "From")
        assert from_hdr == "<sip:7634999@198.51.100.1>"

        to_hdr = caller_client._get_header(response, "To")
        assert to_hdr == "<sip:7634998@198.51.100.1>"

        cseq = caller_client._get_header(response, "CSeq")
        assert cseq == "1"

        # Tag extraction should return empty string
        assert caller_client._extract_tag(from_hdr) == ""
        assert caller_client._extract_tag(to_hdr) == ""

    @pytest.mark.asyncio
    async def test_recovery_after_field_anomaly(self, caller_client):
        # First, a response with field anomalies
        malformed_response = build_response(
            replace={
                "Via": "SIP/2.0/UDP 198.51.100.1:5060",
                "From": "<sip:7634999@198.51.100.1>",
                "To": "<sip:7634998@198.51.100.1>",
            }
        )
        assert caller_client._parse_status_code(malformed_response) == 200

        # Then a valid response
        valid_response = build_response(
            status="180 Ringing",
            replace={"Via": "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-456"},
        )

        status2 = caller_client._parse_status_code(valid_response)
        assert status2 == 180

        # All headers should be extractable
        via = caller_client._get_header(valid_response, "Via")
        assert via == "SIP/2.0/UDP 198.51.100.1:5060;branch=z9hG4bK-456"

        from_hdr = caller_client._get_header(valid_response, "From")
        assert from_hdr == "<sip:7634999@198.51.100.1>;tag=caller-tag-001"

        to_hdr = caller_client._get_header(valid_response, "To")
        assert to_hdr == "<sip:7634998@198.51.100.1>;tag=callee-tag-001"

        # Tag extraction should work
        assert caller_client._extract_tag(from_hdr) == "caller-tag-001"
        assert caller_client._extract_tag(to_hdr) == "callee-tag-001"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
