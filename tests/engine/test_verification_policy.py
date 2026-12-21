"""
验证策略测试

验证 strict/lenient 策略下各验证器的行为差异。
"""

import pytest

from app.services.verifiers.alarm import AlarmVerifier
from app.services.verifiers.cdr import CdrVerifier
from app.services.verifiers.phone_status import PhoneStatusVerifier
from app.services.verifiers.rtp import RtpVerifier
from app.services.verifiers.sip_signal import SipSignalVerifier
from app.services.verifiers.ssh import SshVerifier
from app.services.verifiers.web import WebVerifier


class TestSipSignalPolicy:
    """SIP 信令验证策略测试"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("policy", ["strict", "lenient"])
    async def test_missing_bye_passed(self, policy):
        """strict/lenient: 缺少 BYE 但 INVITE+200 已见、无负向 CDR 证据时降级通过。"""
        verifier = SipSignalVerifier()
        context = {
            "signaling_traces": [
                {"method": "INVITE"},
                {"method": "200"},
                {"method": "ACK"},
            ],
        }
        result = await verifier.verify(context, policy=policy)
        assert result.status == "passed"

    @pytest.mark.asyncio
    async def test_no_traces_strict_failed(self):
        """strict: 已声明呼叫动作但无信令数据返回 failed"""
        verifier = SipSignalVerifier()
        result = await verifier.verify({"declared_actions": ["call"]}, policy="strict")
        assert result.status == "failed"

    @pytest.mark.asyncio
    async def test_no_traces_without_call_action_neutral_skip(self):
        result = await SipSignalVerifier().verify({}, policy="strict")
        assert result.status == "skipped"
        assert result.details["reason"] == "not_applicable"

    @pytest.mark.asyncio
    async def test_no_traces_lenient_skipped_not_passed(self):
        """lenient: 无信令数据只能显式 skip，不能伪装 passed"""
        verifier = SipSignalVerifier()
        result = await verifier.verify({"declared_actions": ["call"]}, policy="lenient")
        assert result.status == "skipped"
        assert result.passed is False

    @pytest.mark.asyncio
    async def test_collection_failure_is_skipped_not_product_failure(self):
        result = await SipSignalVerifier().verify({
            "declared_actions": ["call"],
            "signaling_collection_error": "tcpdump unavailable",
        }, policy="strict")
        assert result.status == "skipped"
        assert result.details["reason"] == "collection_failed"
        assert "tcpdump unavailable" in result.message

    @pytest.mark.asyncio
    async def test_valid_sequence_strict_passed(self):
        """strict: 完整序列通过"""
        verifier = SipSignalVerifier()
        context = {
            "signaling_traces": [
                {"method": "INVITE"},
                {"method": "100"},
                {"method": "180"},
                {"method": "200"},
                {"method": "ACK"},
                {"method": "BYE"},
            ],
        }
        result = await verifier.verify(context, policy="strict")
        assert result.status == "passed"


class TestCdrPolicy:
    """CDR 验证策略测试"""

    @pytest.mark.asyncio
    async def test_zero_duration_no_end_reason_strict_failed(self):
        """strict: 零时长且无 end_reason 返回 failed"""
        verifier = CdrVerifier()
        context = {
            "cdr_data": {
                "caller": "633001",
                "callee": "633002",
                "duration": 0,
                "end_reason": "",
            },
        }
        result = await verifier.verify(context, policy="strict")
        assert result.status == "failed"
        assert "end_reason 缺失" in result.message

    @pytest.mark.asyncio
    async def test_zero_duration_no_end_reason_lenient_skipped(self):
        """lenient: 零时长且无 end_reason 返回 skipped（兼容旧行为）"""
        verifier = CdrVerifier()
        context = {
            "cdr_data": {
                "caller": "633001",
                "callee": "633002",
                "duration": 0,
                "end_reason": "",
            },
        }
        result = await verifier.verify(context, policy="lenient")
        assert result.status in ("skipped", "inconclusive")

    @pytest.mark.asyncio
    async def test_valid_cdr_strict_passed(self):
        """strict: 有效 CDR 通过"""
        verifier = CdrVerifier()
        context = {
            "cdr_data": {
                "caller": "633001",
                "callee": "633002",
                "duration": 10,
                "end_reason": "NORMAL",
            },
        }
        result = await verifier.verify(context, policy="strict")
        assert result.status == "passed"

    @pytest.mark.asyncio
    async def test_no_cdr_lenient_skipped_not_passed(self):
        """lenient: 无 CDR 只能显式 skip"""
        result = await CdrVerifier().verify(
            {"declared_actions": ["call"]}, policy="lenient"
        )
        assert result.status == "skipped"
        assert result.passed is False

    @pytest.mark.asyncio
    async def test_collection_error_strict_skipped_not_product_failure(self):
        """strict: 采集异常明确 skipped，不能把环境/能力故障当成产品失败。"""
        result = await CdrVerifier().verify(
            {"cdr_collection_error": "mysql unavailable"}, policy="strict"
        )
        assert result.status == "skipped"
        assert result.details["reason"] == "collection_failed"
        assert "mysql unavailable" in result.message

    @pytest.mark.asyncio
    async def test_collection_error_lenient_skipped_not_passed(self):
        """lenient: 采集异常只能显式 skip"""
        result = await CdrVerifier().verify(
            {"cdr_collection_error": "mysql unavailable"}, policy="lenient"
        )
        assert result.status == "skipped"
        assert result.passed is False

    @pytest.mark.asyncio
    async def test_expected_count_shortfall_failed(self):
        """verify_points 要求 CDR N 条时，条数不足必须失败（重复呼叫未真正执行）"""
        context = {
            "cdr_list": [
                {"caller": "489990", "callee": "489989", "duration": 3, "end_reason": "NORMAL_CLEARING"}
            ],
            "caller_number": "489990",
            "callee_number": "489989",
            "verify_points": "5次均INVITE成功；CDR 5条。",
        }
        result = await CdrVerifier().verify(context, policy="strict")
        assert result.status == "failed"
        assert "期望至少 5 条" in result.message

    @pytest.mark.asyncio
    async def test_expected_count_satisfied_passed(self):
        """CDR 条数达到 verify_points 要求时通过"""
        context = {
            "cdr_list": [
                {"caller": "489990", "callee": "489989", "duration": 3, "end_reason": "NORMAL_CLEARING"}
                for _ in range(5)
            ],
            "caller_number": "489990",
            "callee_number": "489989",
            "verify_points": "CDR生成5条记录",
        }
        result = await CdrVerifier().verify(context, policy="strict")
        assert result.status == "passed"


class TestRtpPolicy:
    @pytest.mark.asyncio
    async def test_missing_stats_strict_skipped_not_failed(self):
        result = await RtpVerifier().verify(
            {"declared_actions": ["call", "wait"]}, policy="strict"
        )
        assert result.status == "skipped"
        assert result.details["reason"] == "evidence_unavailable"
        assert result.passed is False

    @pytest.mark.asyncio
    async def test_missing_stats_without_sampling_action_neutral_skip(self):
        result = await RtpVerifier().verify({}, policy="strict")
        assert result.status == "skipped"
        assert result.details["reason"] == "not_applicable"

    @pytest.mark.asyncio
    async def test_missing_stats_lenient_skipped_not_passed(self):
        result = await RtpVerifier().verify(
            {"declared_actions": ["call", "wait"]}, policy="lenient"
        )
        assert result.status == "skipped"
        assert result.passed is False

    @pytest.mark.asyncio
    async def test_valid_stats_strict_passed(self):
        result = await RtpVerifier().verify(
            {"rtp_stats": {"packets_sent": 10, "packets_received": 9}}, policy="strict"
        )
        assert result.status == "passed"


class TestPhoneStatusPolicy:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "policy, expected_status, expect_reason",
        [
            ("strict", "skipped", True),
            ("lenient", "skipped", False),
        ],
    )
    async def test_missing_status_skipped_not_passed(
        self, policy, expected_status, expect_reason
    ):
        result = await PhoneStatusVerifier().verify(
            {"declared_actions": ["register"]}, policy=policy
        )
        assert result.status == expected_status
        if expect_reason:
            assert result.details["reason"] == "evidence_unavailable"
        assert result.passed is False

    @pytest.mark.asyncio
    async def test_missing_status_without_phone_action_neutral_skip(self):
        result = await PhoneStatusVerifier().verify({}, policy="strict")
        assert result.status == "skipped"
        assert result.details["reason"] == "not_applicable"

    @pytest.mark.asyncio
    async def test_required_state_without_state_data_strict_skipped(self):
        result = await PhoneStatusVerifier().verify(
            {
                "phone_status": {"ua_id": "633001", "registered": True},
                "verify_points": "验证振铃",
            },
            policy="strict",
        )
        assert result.status == "skipped"
        assert result.details["reason"] == "evidence_unavailable"
        assert "状态数据缺失" not in result.message

    @pytest.mark.asyncio
    async def test_empty_status_shell_is_not_positive_evidence(self):
        result = await PhoneStatusVerifier().verify({
            "declared_actions": ["call"],
            "step_results": [{
                "action": "call",
                "status": "passed",
                "data": {"ua_id": "633001"},
            }],
        }, policy="strict")
        assert result.status == "skipped"
        assert result.details["reason"] == "evidence_unavailable"

    @pytest.mark.asyncio
    async def test_valid_status_strict_passed(self):
        result = await PhoneStatusVerifier().verify(
            {
                "phone_status": {
                    "ua_id": "633001",
                    "registered": True,
                    "call_state": "ringing",
                },
                "verify_points": "验证振铃",
            },
            policy="strict",
        )
        assert result.status == "passed"

    @pytest.mark.asyncio
    async def test_transferred_is_compatible_with_connected(self):
        result = await PhoneStatusVerifier().verify(
            {
                "phone_status": {
                    "ua_id": "633001",
                    "registered": True,
                    "call_state": "transferred",
                },
                "verify_points": "验证通话",
            },
            policy="strict",
        )
        assert result.status == "passed"

    @pytest.mark.asyncio
    async def test_observed_state_mismatch_still_failed(self):
        result = await PhoneStatusVerifier().verify(
            {
                "phone_status": {
                    "ua_id": "633001",
                    "registered": True,
                    "call_state": "idle",
                },
                "verify_points": "验证振铃",
            },
            policy="strict",
        )
        assert result.status == "failed"
        assert "状态不匹配" in result.message


class TestWebPolicy:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "policy, expected_status",
        [
            ("strict", "failed"),
            ("lenient", "skipped"),
        ],
    )
    async def test_missing_context(self, policy, expected_status):
        result = await WebVerifier().verify(
            {"declared_actions": ["navigate"]}, policy=policy
        )
        assert result.status == expected_status
        assert result.passed is False

    @pytest.mark.asyncio
    async def test_missing_context_without_web_action_neutral_skip(self):
        result = await WebVerifier().verify({}, policy="strict")
        assert result.status == "skipped"
        assert result.details["reason"] == "not_applicable"

    @pytest.mark.asyncio
    async def test_required_text_without_page_text_strict_failed(self):
        result = await WebVerifier().verify(
            {"http_status": 200, "verify_points": "页面显示 告警列表"},
            policy="strict",
        )
        assert result.status == "failed"
        assert "页面文本缺失" in result.message

    @pytest.mark.asyncio
    async def test_valid_context_strict_passed(self):
        result = await WebVerifier().verify(
            {"http_status": 200, "page_text": "告警列表"}, policy="strict"
        )
        assert result.status == "passed"


class TestSshPolicy:
    """SSH 验证策略测试"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("policy", ["strict", "lenient"])
    async def test_no_ssh_step_skipped(self, policy):
        verifier = SshVerifier()
        result = await verifier.verify({}, policy=policy)
        assert result.status == "skipped"
        if policy == "strict":
            assert "无 SSH 步骤" in result.message
            assert result.details["reason"] == "not_applicable"

    @pytest.mark.asyncio
    async def test_ssh_no_output_strict_failed(self):
        """strict: 有 SSH 步骤但无输出返回 failed"""
        verifier = SshVerifier()
        context = {
            "step_results": [
                {"action": "execute", "params": {"command": "show version"}, "data": {"stdout": ""}}
            ],
        }
        result = await verifier.verify(context, policy="strict")
        assert result.status == "failed"

    @pytest.mark.asyncio
    async def test_ssh_matching_strict_passed(self):
        """strict: 匹配模式通过"""
        verifier = SshVerifier()
        context = {
            "ssh_output": "Alarm: LOS detected on E1 port 1",
            "expected_patterns": [r"LOS.*detected"],
        }
        result = await verifier.verify(context, policy="strict")
        assert result.status == "passed"


class TestAlarmPolicy:
    """告警验证策略测试"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("policy", ["strict", "lenient"])
    async def test_no_alarm_step_skipped(self, policy):
        verifier = AlarmVerifier()
        result = await verifier.verify({}, policy=policy)
        assert result.status == "skipped"
        if policy == "strict":
            assert "无实际告警" in result.message

    @pytest.mark.asyncio
    async def test_builtin_alarm_noop_is_not_an_alarm_trigger(self):
        result = await AlarmVerifier().verify({
            "verify_points": "出现 LOS 告警",
            "step_results": [{"action": "alarm", "status": "passed", "data": {}}],
        }, policy="strict")
        assert result.status == "skipped"
        assert result.details["reason"] == "not_applicable"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "policy, expected_status, message_fragment",
        [
            ("strict", "failed", "类型不匹配"),
            ("lenient", "inconclusive", "宽松通过"),
        ],
    )
    async def test_wrong_alarm_type(self, policy, expected_status, message_fragment):
        verifier = AlarmVerifier()
        context = {
            "alarms": [{"type": "RAI", "message": "RAI alarm"}],
            "expected_alarm_type": "LOS",
        }
        result = await verifier.verify(context, policy=policy)
        assert result.status == expected_status
        assert message_fragment in result.message

    @pytest.mark.asyncio
    async def test_alarm_step_no_data_strict_failed(self):
        """strict: 有告警步骤但未采集到数据返回 failed"""
        verifier = AlarmVerifier()
        context = {
            "step_results": [
                {"action": "check_alarm", "params": {"command": "show alarm"}, "data": {}}
            ],
        }
        result = await verifier.verify(context, policy="strict")
        assert result.status == "failed"
        assert "未采集到告警数据" in result.message

    @pytest.mark.asyncio
    @pytest.mark.parametrize("policy", ["strict", "lenient"])
    async def test_expected_alarm_without_action_is_neutral_skip(self, policy):
        """verify_points 提到告警但没有真实触发/查询动作时 neutral skip。"""
        result = await AlarmVerifier().verify(
            {"verify_points": "出现 LOS 告警"}, policy=policy
        )
        assert result.status == "skipped"
        assert result.details["reason"] == "not_applicable"
        assert result.passed is False

    @pytest.mark.asyncio
    async def test_collection_error_without_alarm_action_is_neutral_skip(self):
        result = await AlarmVerifier().verify(
            {"alarm_collection_error": "mysql unavailable", "verify_points": "出现 LOS 告警"},
            policy="strict",
        )
        assert result.status == "skipped"
        assert result.details["reason"] == "not_applicable"

    @pytest.mark.asyncio
    async def test_collection_error_with_alarm_action_is_skipped(self):
        result = await AlarmVerifier().verify(
            {
                "alarm_collection_error": "mysql unavailable",
                "verify_points": "出现 LOS 告警",
                "step_results": [{"action": "check_alarm", "status": "passed", "data": {}}],
            },
            policy="strict",
        )
        assert result.status == "skipped"
        assert result.details["reason"] == "collection_failed"
        assert "mysql unavailable" in result.message

    @pytest.mark.asyncio
    async def test_correct_alarm_type_strict_passed(self):
        """strict: 正确告警类型通过"""
        verifier = AlarmVerifier()
        context = {
            "alarms": [
                {"type": "LOS", "message": "E1 LOS alarm", "active": True}
            ],
            "expected_alarm_type": "LOS",
        }
        result = await verifier.verify(context, policy="strict")
        assert result.status == "passed"

    @pytest.mark.asyncio
    async def test_pbx_query_alarm_rows_are_consumed_as_evidence(self):
        result = await AlarmVerifier().verify({
            "verify_points": "出现 LOS 告警",
            "step_results": [{
                "action": "pbx_query_alarm",
                "status": "passed",
                "data": {"rows": [{"type": "LOS", "message": "LOS active"}], "count": 1},
            }],
        }, policy="strict")
        assert result.status == "passed"
        assert len(result.details["matching_alarms"]) == 1


@pytest.mark.asyncio
async def test_cdr_call_in_progress_without_record_is_skipped_not_product_failure():
    result = await CdrVerifier().verify({
        "call_evidence": True,
        "call_completion_proven": False,
    }, policy="strict")
    assert result.status == "skipped"
    assert result.details["reason"] == "evidence_unavailable"


@pytest.mark.asyncio
async def test_cdr_hangup_only_without_call_evidence_is_not_applicable():
    result = await CdrVerifier().verify({
        "step_results": [{"action": "hangup", "status": "passed", "data": {}}],
    }, policy="strict")
    assert result.status == "skipped"
    assert result.details["reason"] == "not_applicable"


@pytest.mark.asyncio
async def test_cdr_stale_signal_history_alone_is_not_current_call_evidence():
    result = await CdrVerifier().verify({
        "step_results": [{"action": "hangup", "status": "passed", "data": {}}],
        "phone_status_list": [{
            "ua_id": "633001", "registered": True,
            "call_state_history": ["calling", "confirmed", "disconnected"],
        }],
        "ua_signal_events": {"633001": [{"state": "calling"}]},
    }, policy="strict")
    assert result.status == "skipped"
    assert result.details["reason"] == "not_applicable"


@pytest.mark.asyncio
async def test_cdr_last_call_id_proves_call_but_not_completion():
    result = await CdrVerifier().verify({
        "last_call_id": "call-current",
    }, policy="strict")
    assert result.status == "skipped"
    assert result.details["reason"] == "evidence_unavailable"


@pytest.mark.asyncio
async def test_cdr_negative_expectation_without_end_reason_never_passes():
    result = await CdrVerifier().verify({
        "cdr_list": [{
            "caller": "633001", "callee": "633002", "duration": 0,
            "end_reason": "", "end_detail": "",
        }],
        "expected_end_reason": "NOT_FOUND",
        "call_evidence": True,
        "call_completion_proven": True,
    }, policy="strict")
    assert result.status == "skipped"
    assert result.details["reason"] == "evidence_unavailable"


@pytest.mark.asyncio
async def test_rtp_zero_without_call_evidence_is_not_applicable():
    result = await RtpVerifier().verify({
        "rtp_stats": {"packets_sent": 0, "packets_received": 0, "packets_lost": 0},
        "step_results": [{"action": "hangup", "status": "passed", "data": {}}],
    }, policy="strict")
    assert result.status == "skipped"
    assert result.details["reason"] == "not_applicable"


@pytest.mark.asyncio
async def test_rtp_zero_with_real_call_evidence_still_fails():
    result = await RtpVerifier().verify({
        "rtp_stats": {"packets_sent": 0, "packets_received": 0, "packets_lost": 0},
        "call_evidence": True,
    }, policy="strict")
    assert result.status == "failed"
    assert "未检测到 RTP 包" in result.message


@pytest.mark.asyncio
async def test_rtp_zero_with_collection_error_is_skipped_not_zero_packet_failure():
    result = await RtpVerifier().verify({
        "rtp_stats": {"packets_sent": 0, "packets_received": 0, "packets_lost": 0},
        "rtp_collection_error": "media stats unavailable",
        "call_evidence": True,
    }, policy="strict")
    assert result.status == "skipped"
    assert result.details["reason"] == "collection_failed"


@pytest.mark.asyncio
async def test_cdr_numeric_expected_numbers_match_normalized_strings():
    result = await CdrVerifier().verify({
        "cdr_list": [{
            "caller": " 633001 ", "callee": "633002", "duration": 1,
            "end_reason": "NORMAL_CLEARING",
        }],
        "caller_number": 633001,
        "callee_number": 633002,
    }, policy="strict")
    assert result.status == "passed"


@pytest.mark.asyncio
async def test_phone_signal_events_without_status_source_are_not_positive_evidence():
    result = await PhoneStatusVerifier().verify({
        "declared_actions": ["answer"],
        "ua_signal_events": {
            "633001": [{"state": "incoming"}, {"state": "confirmed"}],
        },
        "verify_points": "验证通话",
    }, policy="strict")
    assert result.status == "skipped"
    assert result.details["reason"] == "evidence_unavailable"


class TestVerifyResultCompatibility:
    """VerifyResult 向后兼容性测试"""

    @pytest.mark.asyncio
    async def test_passed_property_works(self):
        """passed 属性仍能正常工作"""
        from app.services.verifiers.base import VerifyResult
        r1 = VerifyResult(passed=True, verifier="test")
        r2 = VerifyResult(passed=False, verifier="test")
        r3 = VerifyResult(status="passed", verifier="test")
        r4 = VerifyResult(status="failed", verifier="test")

        assert r1.passed is True
        assert r2.passed is False
        assert r3.passed is True
        assert r4.passed is False

    @pytest.mark.asyncio
    async def test_status_field_works(self):
        """status 字段正常工作"""
        from app.services.verifiers.base import VerifyResult
        for status in ["passed", "failed", "skipped", "inconclusive"]:
            r = VerifyResult(status=status, verifier="test")
            assert r.status == status
            assert (r.passed) == (status == "passed")