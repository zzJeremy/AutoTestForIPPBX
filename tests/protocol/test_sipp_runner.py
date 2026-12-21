"""SIPp command construction and structured message evidence regression tests."""

import asyncio
import logging
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.capabilities.sipp_plugin import SippPlugin
from app.protocol.sipp_runner import SippResult, SippRunner, SippScenario


def _scenario(tmp_path, parameters):
    scenario_dir = tmp_path / "scenarios"
    scenario_dir.mkdir()
    scenario_file = scenario_dir / "uac.xml"
    scenario_file.write_text("<scenario/>", encoding="utf-8")
    return SippScenario(
        scenario_id="command-test",
        name="command test",
        scenario_file=str(scenario_file),
        parameters=parameters,
    )


def _build(tmp_path, parameters):
    runner = SippRunner()
    runner.settings.data_dir = str(tmp_path)
    command = runner._build_command(
        scenario=_scenario(tmp_path, parameters),
        target_ip="192.0.2.10",
        target_port=5060,
        local_ip="192.0.2.20",
        local_port=0,
        timeout=5,
        max_calls=1,
        call_rate=1,
        rate_period=1000,
        log_dir=str(tmp_path),
    )
    return command


def _message_section(direction, message, *, unexpected=False):
    payload = message.rstrip("\n")
    if unexpected:
        marker = f"Unexpected UDP message {direction}:"
    else:
        marker = f"UDP message {direction} [{len(payload.encode('utf-8'))}] bytes:"
    return (
        "----------------------------------------------- 2026-11-30T00:00:00Z\n"
        f"{marker}\n\n{payload}\n\n"
    )


def _options_section(sequence):
    return _message_section(
        "sent",
        "OPTIONS sip:192.0.2.10 SIP/2.0\n"
        f"Call-ID: options-{sequence}\n"
        f"CSeq: {sequence} OPTIONS\n"
        "Content-Length: 0",
    )


def test_generic_parameters_use_sipp_key_option(tmp_path):
    command = _build(tmp_path, {"custom_key": "custom-value"})

    assert command[-3:] == ["-key", "custom_key", "custom-value"]


def test_field_parameters_use_injection_file(tmp_path):
    command = _build(tmp_path, {"field1": "callee", "field0": "caller"})

    index = command.index("-inf")
    injection_file = command[index + 1]
    content = (tmp_path / injection_file.split("/")[-1]).read_text(encoding="utf-8")
    assert content.splitlines() == ["SEQUENTIAL;field0;field1", "caller;callee"]
    assert "-key" not in command


def test_parse_statistics_uses_named_cumulative_columns(tmp_path):
    stats = tmp_path / "stats_run_stats.csv"
    stats.write_text(
        "StartTime;OutgoingCall(C);SuccessfulCall(C);FailedCall(C);"
        "FailedTimeoutOnRecv(C);FailedTimeoutOnSend(C)\n"
        "2026-11-24;3;2;1;1;0\n",
        encoding="utf-8",
    )

    assert SippRunner()._parse_statistics("stats", str(tmp_path)) == (3, 2, 1, 1)


def test_parse_response_codes_from_messages_log(tmp_path):
    messages = tmp_path / "sip_register_run_messages.log"
    messages.write_text(
        "UDP message received [100] bytes:\n\n"
        "SIP/2.0 401 Unauthorized\n"
        "Via: SIP/2.0/UDP 192.0.2.20\n\n"
        "UDP message received [100] bytes:\n\n"
        "SIP/2.0 403 Forbidden\n"
        "Via: SIP/2.0/UDP 192.0.2.20\n\n"
        "UDP message received [100] bytes:\n\n"
        "SIP/2.0 403 Forbidden\n",
        encoding="utf-8",
    )

    assert SippRunner._parse_response_codes(str(messages)) == ["401", "403"]


def test_parse_response_codes_missing_log_is_empty(tmp_path):
    assert SippRunner._parse_response_codes(str(tmp_path / "missing.log")) == []


def test_parse_result_uses_latest_message_log_for_response_codes(tmp_path):
    old = tmp_path / "status_old_messages.log"
    new = tmp_path / "status_new_messages.log"
    old.write_text("SIP/2.0 200 OK\n", encoding="utf-8")
    new.write_text("SIP/2.0 403 Forbidden\n", encoding="utf-8")
    os.utime(old, (1, 1))
    os.utime(new, (2, 2))

    result = SippRunner()._parse_result(
        "status", return_code=1, stdout="", stderr="", duration=0.1, log_dir=str(tmp_path)
    )

    assert result.success is False
    assert result.response_codes == ["403"]


def test_parse_result_extracts_ordered_sip_tokens_and_final_status(tmp_path):
    messages = tmp_path / "status_run_messages.log"
    messages.write_text(
        "REGISTER sip:192.0.2.10 SIP/2.0\n"
        "SIP/2.0 401 Unauthorized\n"
        "REGISTER sip:192.0.2.10 SIP/2.0\n"
        "SIP/2.0 403 Forbidden\n",
        encoding="utf-8",
    )

    result = SippRunner()._parse_result(
        "status", return_code=1, stdout="", stderr="", duration=0.1, log_dir=str(tmp_path)
    )

    assert result.sip_tokens == ["REGISTER", "401", "REGISTER", "403"]
    assert result.final_status == "403"


def test_parse_sip_messages_register_401_then_403(tmp_path):
    messages = tmp_path / "register_structured_messages.log"
    messages.write_text(
        _message_section(
            "sent",
            "REGISTER sip:192.0.2.10:5060 SIP/2.0\n"
            "Via: SIP/2.0/UDP 192.0.2.20\n"
            "Call-ID: register-dialog-1\n"
            "CSeq: 1 REGISTER\n"
            "Content-Length: 0",
        )
        + _message_section(
            "received",
            "SIP/2.0 401 Unauthorized\n"
            "Via: SIP/2.0/UDP 192.0.2.20\n"
            "call-id: register-dialog-1\n"
            "cseq: 1 REGISTER\n"
            'WWW-Authenticate: Digest realm="192.0.2.10", nonce="abc"\n'
            "Content-Length: 0",
        )
        + _message_section(
            "sent",
            "REGISTER sip:192.0.2.10:5060 SIP/2.0\n"
            "Call-ID: register-dialog-1\n"
            "CSeq: 2 REGISTER\n"
            "Content-Length: 0",
        )
        + _message_section(
            "received",
            "SIP/2.0 403 Forbidden\n"
            "Call-ID: register-dialog-1\n"
            "CSeq: 2 REGISTER\n"
            "Content-Length: 0",
        ),
        encoding="utf-8",
    )

    parsed, truncated = SippRunner._parse_sip_messages(str(messages))

    assert truncated is False
    assert [item["direction"] for item in parsed] == ["sent", "received", "sent", "received"]
    assert [item["method"] or item["status_code"] for item in parsed] == [
        "REGISTER",
        401,
        "REGISTER",
        403,
    ]
    assert [item["call_id"] for item in parsed] == ["register-dialog-1"] * 4
    assert [item["cseq"] for item in parsed] == ["1 REGISTER", "1 REGISTER", "2 REGISTER", "2 REGISTER"]
    assert [item["request_uri"] for item in parsed] == [
        "sip:192.0.2.10:5060",
        "",
        "sip:192.0.2.10:5060",
        "",
    ]
    assert parsed[1]["headers"]["WWW-Authenticate"] == 'Digest realm="192.0.2.10", nonce="abc"'
    assert all(item["body"] == "" for item in parsed)
    assert all(
        {"direction", "method", "status_code", "call_id", "cseq", "request_uri", "headers", "body"}
        <= item.keys()
        for item in parsed
    )


def test_parse_sip_messages_invite_headers_body_and_legacy_result_fields(tmp_path):
    invite_body = (
        "v=0\n"
        "o=- 1 1 IN IP4 192.0.2.20\n"
        "s=-\n"
        "c=IN IP4 192.0.2.20\n"
        "t=0 0\n"
        "m=audio 6000 RTP/AVP 8"
    )
    answer_body = "v=0\no=- 2 2 IN IP4 192.0.2.10\ns=-\nt=0 0"
    messages = tmp_path / "call_structured_messages.log"
    messages.write_text(
        _message_section(
            "sent",
            "INVITE sip:633002@192.0.2.10 SIP/2.0\n"
            "Via: SIP/2.0/UDP 192.0.2.20\n"
            " ;branch=z9hG4bK-1\n"
            "Call-ID: dialog-1\n"
            "CSeq: 1 INVITE\n"
            "Content-Type: application/sdp\n"
            f"Content-Length: {len(invite_body.encode('utf-8'))}\n\n"
            f"{invite_body}",
        )
        + _message_section(
            "received",
            "SIP/2.0 183 Session Progress\n"
            "Call-ID: dialog-1\n"
            "CSeq: 1 INVITE\n"
            "Content-Type: application/sdp\n"
            f"Content-Length: {len(answer_body.encode('utf-8'))}\n\n"
            f"{answer_body}",
        )
        + _message_section(
            "received",
            "SIP/2.0 200 OK\n"
            "Call-ID: dialog-1\n"
            "CSeq: 1 INVITE\n"
            "Content-Type: application/sdp\n"
            f"Content-Length: {len(answer_body.encode('utf-8'))}\n\n"
            f"{answer_body}",
        )
        + _message_section(
            "sent",
            "BYE sip:633002@192.0.2.10 SIP/2.0\n"
            "Call-ID: dialog-1\n"
            "CSeq: 2 BYE\n"
            "Content-Length: 0",
        ),
        encoding="utf-8",
    )

    parsed, truncated = SippRunner._parse_sip_messages(str(messages))
    result = SippRunner()._parse_result(
        "call", return_code=0, stdout="", stderr="", duration=0.1, log_dir=str(tmp_path)
    )

    assert truncated is False
    assert [item["method"] or item["status_code"] for item in parsed] == ["INVITE", 183, 200, "BYE"]
    assert parsed[0]["headers"]["Via"] == "SIP/2.0/UDP 192.0.2.20 ;branch=z9hG4bK-1"
    assert parsed[0]["headers"]["Content-Type"] == "application/sdp"
    assert parsed[0]["body"] == invite_body
    assert parsed[1]["body"] == answer_body
    assert parsed[2]["body"] == answer_body
    assert result.sip_messages == parsed
    assert result.sip_messages_truncated is False
    assert result.response_codes == ["183", "200"]
    assert result.sip_tokens == ["INVITE", "183", "200", "BYE"]
    assert result.final_status == "200"


def test_parse_sip_messages_skips_invalid_sections_and_logs_debug(tmp_path, caplog):
    messages = tmp_path / "mixed_messages.log"
    messages.write_text(
        _options_section(1)
        + _message_section("received", "this is not a SIP start line\nCall-ID: invalid")
        + _message_section(
            "received",
            "SIP/2.0 200 OK\nCall-ID: options-2\nCSeq: 1 OPTIONS\nContent-Length: 0",
            unexpected=True,
        ),
        encoding="utf-8",
    )
    caplog.set_level(logging.DEBUG, logger="app.protocol.sipp_runner")

    parsed, truncated = SippRunner._parse_sip_messages(str(messages))

    assert truncated is False
    assert [item["method"] or item["status_code"] for item in parsed] == ["OPTIONS", 200]
    assert parsed[1]["direction"] == "received"
    assert "Skipping unparsable SIPp message section" in caplog.text


def test_parse_sip_messages_respects_limit_and_marks_result_truncated(tmp_path):
    messages = tmp_path / "limit_run_messages.log"
    messages.write_text(
        "".join(_options_section(sequence) for sequence in range(1, 4)),
        encoding="utf-8",
    )

    parsed, truncated = SippRunner._parse_sip_messages(str(messages), max_messages=2)
    result = SippRunner(sip_message_limit=2)._parse_result(
        "limit", return_code=0, stdout="", stderr="", duration=0.1, log_dir=str(tmp_path)
    )

    assert [item["cseq"] for item in parsed] == ["1 OPTIONS", "2 OPTIONS"]
    assert truncated is True
    assert result.sip_messages == parsed
    assert result.sip_messages_truncated is True
    # 结构化证据截断不得改变既有 token/response/final_status 解析口径。
    assert result.sip_tokens == ["OPTIONS", "OPTIONS", "OPTIONS"]
    assert result.response_codes == []
    assert result.final_status is None


def test_parse_sip_messages_default_limit_is_2000(tmp_path):
    messages = tmp_path / "default_limit_messages.log"
    messages.write_text(
        "".join(_options_section(sequence) for sequence in range(1, 2002)),
        encoding="utf-8",
    )

    parsed, truncated = SippRunner._parse_sip_messages(str(messages))

    assert len(parsed) == 2000
    assert parsed[0]["cseq"] == "1 OPTIONS"
    assert parsed[-1]["cseq"] == "2000 OPTIONS"
    assert truncated is True


def test_parse_sip_messages_missing_log_is_empty(tmp_path):
    assert SippRunner._parse_sip_messages(None) == ([], False)
    assert SippRunner._parse_sip_messages(str(tmp_path / "missing.log")) == ([], False)


async def test_sipp_plugin_passes_structured_messages_and_truncation():
    message = {
        "direction": "received",
        "method": None,
        "status_code": 403,
        "call_id": "register-dialog-1",
        "cseq": "2 REGISTER",
        "request_uri": "",
        "headers": {"Call-ID": "register-dialog-1", "CSeq": "2 REGISTER"},
        "body": "",
    }
    result = SippResult(
        scenario_id="register",
        success=False,
        duration=0.1,
        response_codes=["403"],
        sip_tokens=["REGISTER", "403"],
        final_status="403",
        sip_messages=[message],
        sip_messages_truncated=True,
    )
    plugin = SippPlugin()
    plugin._runner = SimpleNamespace(run_scenario=AsyncMock(return_value=result))

    data = await plugin._run_scenario(
        scenario_id="register",
        scenario_file="register.xml",
        target_ip="192.0.2.10",
    )

    assert data["sip_messages"] == [message]
    assert data["sip_messages_truncated"] is True
    assert data["response_codes"] == ["403"]
    assert data["sip_tokens"] == ["REGISTER", "403"]
    assert data["final_status"] == "403"


def test_parse_statistics_uses_latest_file(tmp_path, monkeypatch):
    header = "OutgoingCall(C);SuccessfulCall(C);FailedCall(C);FailedTimeoutOnRecv(C);FailedTimeoutOnSend(C)\n"
    old = tmp_path / "stats_old_stats.csv"
    new = tmp_path / "stats_new_stats.csv"
    old.write_text(header + "1;1;0;0;0\n", encoding="utf-8")
    new.write_text(header + "2;2;0;0;0\n", encoding="utf-8")
    os.utime(old, (1, 1))
    os.utime(new, (2, 2))
    original_glob = Path.glob

    def fake_glob(self, pattern):
        if pattern == "stats_*_stats.csv":
            return iter([old, new])
        return original_glob(self, pattern)

    monkeypatch.setattr(Path, "glob", fake_glob)
    assert SippRunner()._parse_statistics("stats", str(tmp_path)) == (2, 2, 0, 0)


async def test_completed_process_is_removed_from_active_registry(tmp_path, monkeypatch):
    process = AsyncMock()
    process.returncode = 0
    process.communicate.return_value = (b"", b"")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=process))

    runner = SippRunner()
    runner.settings.data_dir = str(tmp_path)
    result = await runner.run_scenario(
        _scenario(tmp_path, {}),
        target_ip="192.0.2.10",
        target_port=5060,
        timeout=5,
        max_calls=1,
    )

    assert result.success is True
    assert runner.list_active_scenarios() == []
