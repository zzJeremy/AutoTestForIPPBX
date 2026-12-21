"""case-spec-v2 AssertionEngine 单元测试。"""

import pytest

from app.services.assertion_engine import AssertionEngine, evaluate_assertions
from app.services.case_spec_service import compile_spec

pytestmark = pytest.mark.unit


def _spec(assertions, *, required=(), optional=(), slots=None):
    return {
        "format": "case-spec-v2",
        "slots": slots or {},
        "assertions": assertions,
        "evidence": {"required": list(required), "optional": list(optional)},
    }


def _evaluate(assertion, context, *, required=True, optional=()):
    assertion = {"id": "judge", **assertion}
    spec = _spec([assertion], required=["judge"] if required else [], optional=optional)
    return AssertionEngine().evaluate(spec, context)[0]


def _traces(*tokens):
    return [{"method": token} for token in tokens]


def test_sip_require_sequence_is_ordered_subsequence():
    result = _evaluate(
        {"type": "sip_signal", "require_sequence": ["INVITE", "180", "200", "ACK", "BYE"]},
        {"signaling_traces": _traces("INVITE", "100", "180", "200", "ACK", "BYE")},
    )
    assert result.status == "passed"


def test_sip_require_sequence_rejects_wrong_order():
    result = _evaluate(
        {"type": "sip_signal", "require_sequence": ["INVITE", "180", "200", "ACK", "BYE"]},
        {"signaling_traces": _traces("INVITE", "200", "180", "ACK", "BYE")},
    )
    assert result.status == "failed"
    assert "200" in result.message


def test_sip_response_and_final_status():
    assertion = {"type": "sip_signal", "require": {"response": "401", "final_status": "200"}}
    passed = _evaluate(assertion, {"response_codes": ["401", "200"]})
    assert passed.status == "passed"

    failed = _evaluate(
        {"type": "sip_signal", "require": {"response": "403", "final_status": "200"}},
        {"response_codes": ["401", "200"]},
    )
    assert failed.status == "failed"


def test_sip_response_codes_are_consumed_from_step_results():
    result = _evaluate(
        {"type": "sip_signal", "require": {"final_status": "486"}},
        {"step_results": [{"action": "run_scenario", "data": {"response_codes": ["180", "486"]}}]},
    )
    assert result.status == "passed"


def test_sip_tokens_support_ordered_sequence_and_final_status():
    result = _evaluate(
        {
            "type": "sip_signal",
            "require_sequence": ["REGISTER", "401", "REGISTER", "403"],
            "require": {"final_status": "403"},
        },
        {"sip_tokens": ["REGISTER", "401", "REGISTER", "403"]},
    )
    assert result.status == "passed"


def test_sip_messages_support_sequence_without_duplicate_tokens():
    messages = [
        {"direction": "sent", "method": "REGISTER", "status_code": None, "call_id": "d1", "cseq": "1 REGISTER"},
        {"direction": "received", "method": None, "status_code": 401, "call_id": "d1", "cseq": "1 REGISTER"},
        {"direction": "sent", "method": "REGISTER", "status_code": None, "call_id": "d1", "cseq": "2 REGISTER"},
        {"direction": "received", "method": None, "status_code": 403, "call_id": "d1", "cseq": "2 REGISTER"},
    ]
    result = _evaluate(
        {"type": "sip_signal", "require_sequence": ["REGISTER", "401", "REGISTER", "403"]},
        {"step_results": [{
            "action": "run_scenario",
            "data": {
                "sip_messages": messages,
                "sip_tokens": ["REGISTER", "401", "REGISTER", "403"],
                "response_codes": ["401", "403"],
            },
        }]},
    )
    assert result.status == "passed"
    detected = result.details["checks"][0]["detected_tokens"]
    assert detected == ["REGISTER", "401", "REGISTER", "403"]


def test_sip_transaction_filters_call_id_and_cseq():
    messages = [
        {"direction": "sent", "method": "REGISTER", "status_code": None, "call_id": "a", "cseq": "1 REGISTER"},
        {"direction": "received", "method": None, "status_code": 401, "call_id": "a", "cseq": "1 REGISTER"},
        {"direction": "sent", "method": "REGISTER", "status_code": None, "call_id": "a", "cseq": "2 REGISTER"},
        {"direction": "received", "method": None, "status_code": 200, "call_id": "a", "cseq": "2 REGISTER"},
        {"direction": "sent", "method": "REGISTER", "status_code": None, "call_id": "b", "cseq": "1 REGISTER"},
        {"direction": "received", "method": None, "status_code": 401, "call_id": "b", "cseq": "1 REGISTER"},
        {"direction": "sent", "method": "REGISTER", "status_code": None, "call_id": "b", "cseq": "2 REGISTER"},
        {"direction": "received", "method": None, "status_code": 403, "call_id": "b", "cseq": "2 REGISTER"},
    ]
    context = {"step_results": [{"action": "run_scenario", "data": {"sip_messages": messages}}]}
    passed = _evaluate(
        {
            "type": "sip_signal",
            "transaction": {"call_id": "b", "cseq": "2"},
            "require_sequence": ["REGISTER", "403"],
            "require": {"final_status": "403"},
        },
        context,
    )
    assert passed.status == "passed"

    missing = _evaluate(
        {
            "type": "sip_signal",
            "transaction": {"call_id": "missing"},
            "require_sequence": ["REGISTER", "200"],
        },
        context,
    )
    assert missing.status == "inconclusive"


def test_truncated_sip_messages_are_conservative():
    context = {"step_results": [{
        "action": "run_scenario",
        "data": {
            "sip_messages": [
                {"direction": "sent", "method": "INVITE", "status_code": None, "request_uri": "sip:633002@192.0.2.10"},
                {"direction": "received", "method": None, "status_code": 183},
            ],
            "sip_messages_truncated": True,
        },
    }]}
    sequence = _evaluate(
        {"type": "sip_signal", "require_sequence": ["INVITE", "200"]}, context
    )
    final = _evaluate({"type": "sip_signal", "require": {"final_status": "200"}}, context)
    present = _evaluate({"type": "sip_signal", "require": {"response": "183"}}, context)
    absent = _evaluate({"type": "sip_signal", "require": {"response": "200"}}, context)
    assert sequence.status == "inconclusive"
    assert final.status == "inconclusive"
    assert present.status == "passed"
    assert absent.status == "inconclusive"


def test_sip_sdp_contains_and_codecs():
    context = {"step_results": [{
        "action": "run_scenario",
        "data": {"sip_messages": [
            {
                "direction": "sent", "method": "INVITE", "status_code": None,
                "body": "v=0\nm=audio 6000 RTP/AVP 8\na=rtpmap:8 PCMA/8000",
            },
            {
                "direction": "received", "method": None, "status_code": 200,
                "body": "v=0\nm=audio 6000 RTP/AVP 0\na=rtpmap:0 PCMU/8000",
            },
        ]},
    }]}
    passed = _evaluate(
        {"type": "sip_signal", "require": {
            "sdp_contains": ["m=audio", "PCMA"],
            "sdp_codecs": ["PCMA", "PCMU"],
        }},
        context,
    )
    assert passed.status == "passed"
    failed = _evaluate(
        {"type": "sip_signal", "require": {"sdp_codecs": ["G729"]}}, context
    )
    assert failed.status == "failed"


def test_sip_sequence_without_ordered_method_evidence_is_inconclusive():
    result = _evaluate(
        {"type": "sip_signal", "require_sequence": ["INVITE", "200"]},
        {"response_codes": ["200"]},
    )
    assert result.status == "inconclusive"
    assert result.details["reason"] == "evidence_unavailable"


def test_sip_raw_trace_supports_sequence_and_request_uri():
    result = _evaluate(
        {
            "type": "sip_signal",
            "require_sequence": ["INVITE", "183", "PRACK", "200"],
            "require": {"invite_request_uri_equals": "633002"},
        },
        {"raw_traces": "INVITE sip:633002@192.0.2.10 SIP/2.0\nSIP/2.0 183\nPRACK sip:633002@192.0.2.10 SIP/2.0\nSIP/2.0 200"},
    )
    assert result.status == "passed"


def test_cdr_caller_callee_and_min_records():
    assertion = {
        "type": "cdr",
        "require": {"caller": "633001", "callee": "633002", "min_records": 2},
    }
    records = [
        {"caller": "633001", "callee": "633002"},
        {"calling_number": "633001", "called_number": "633002"},
        {"caller": "633009", "callee": "633002"},
    ]
    assert _evaluate(assertion, {"cdr_list": records}).status == "passed"

    too_few = _evaluate(
        {**assertion, "require": {**assertion["require"], "min_records": 3}},
        {"cdr_list": records},
    )
    assert too_few.status == "failed"


def test_cdr_caller_or_callee_mismatch_fails():
    result = _evaluate(
        {"type": "cdr", "require": {"caller": "633001", "callee": "633002", "min_records": 1}},
        {"cdr_list": [{"caller": "633001", "callee": "633009"}]},
    )
    assert result.status == "failed"


def test_cdr_empty_collected_evidence_fails_but_absent_evidence_is_inconclusive():
    assertion = {"type": "cdr", "require": {"min_records": 1}}
    assert _evaluate(assertion, {"cdr_list": []}).status == "failed"
    assert _evaluate(assertion, {}).status == "inconclusive"
    assert _evaluate(assertion, {"cdr_collection_error": "mysql down"}).status == "inconclusive"


def test_phone_registered_true_false_and_missing():
    assertion = {"type": "phone_status", "require": {"registered": True}}
    assert _evaluate(
        assertion,
        {"phone_status_list": [{"ua_id": "633001", "registered": True}]},
    ).status == "passed"
    assert _evaluate(
        assertion,
        {"phone_status_list": [{"ua_id": "633001", "registered": False}]},
    ).status == "failed"
    assert _evaluate(assertion, {}).status == "inconclusive"


def test_dtmf_complete_and_incomplete():
    assertion = {"type": "phone_status", "require": {"dtmf_sent": "1234"}}
    assert _evaluate(assertion, {"dtmf_digits": ["1", "2", "3", "4"]}).status == "passed"
    incomplete = _evaluate(assertion, {"dtmf_digits": ["1", "2"]})
    assert incomplete.status == "failed"
    assert "1234" in incomplete.message


def test_dtmf_uses_expected_digits_and_successful_step_params():
    assertion = {"type": "phone_status", "require": {"dtmf_sent": True}}
    assert _evaluate(
        assertion,
        {"expected_digits": "987#", "dtmf_digits": ["9", "8", "7", "#"]},
    ).status == "passed"
    assert _evaluate(
        {"type": "phone_status", "require": {"dtmf_sent": "1234"}},
        {"step_results": [{"action": "dtmf", "status": "passed", "params": {"digits": "1234"}}]},
    ).status == "passed"


def test_dtmf_missing_evidence_is_inconclusive():
    result = _evaluate(
        {"type": "phone_status", "require": {"dtmf_sent": "1234"}},
        {},
    )
    assert result.status == "inconclusive"


def test_rtp_counters_thresholds_and_bidirectional_pass():
    assertion = {
        "type": "rtp",
        "require": {
            "packets_sent": 100,
            "packets_received": 98,
            "packets_lost": 2,
            "bytes_sent": 16000,
            "bytes_received": 15680,
            "min_packets_sent": 100,
            "min_packets_received": 90,
            "max_loss_ratio": 0.02,
            "bidirectional": True,
        },
    }
    context = {"rtp_stats": {
        "packets_sent": 100,
        "packets_received": 98,
        "packets_lost": 2,
        "bytes_sent": 16000,
        "bytes_received": 15680,
    }}
    assert _evaluate(assertion, context).status == "passed"

    mismatch = _evaluate(
        {**assertion, "require": {**assertion["require"], "bytes_sent": 16001}},
        context,
    )
    assert mismatch.status == "failed"


def test_rtp_supports_ua_dict_and_list_with_executor_max_merge_semantics():
    assertion = {
        "type": "rtp",
        "require": {
            "packets_sent": 20,
            "packets_received": 20,
            "packets_lost": 2,
            "bytes_sent": 3200,
            "bytes_received": 3200,
            "min_packets_sent": 18,
            "min_packets_received": 18,
            "max_loss_ratio": 0.10,
            "bidirectional": True,
        },
    }
    by_ua = {
        "633001": {
            "packets_sent": 20, "packets_received": 18, "packets_lost": 2,
            "bytes_sent": 3200, "bytes_received": 2880,
        },
        "633002": {
            "packets_sent": 18, "packets_received": 20, "packets_lost": 1,
            "bytes_sent": 2880, "bytes_received": 3200,
        },
    }
    assert _evaluate(assertion, {"rtp_stats": by_ua}).status == "passed"
    assert _evaluate(assertion, {"rtp_stats": list(by_ua.values())}).status == "passed"


@pytest.mark.parametrize(
    ("require", "stats"),
    [
        ({"bidirectional": True}, {"packets_sent": 10, "packets_received": 0}),
        ({"min_packets_sent": 5}, {"packets_sent": 4, "packets_received": 4}),
        ({"min_packets_received": 5}, {"packets_sent": 4, "packets_received": 4}),
    ],
)
def test_rtp_single_direction_or_too_few_packets_fails(require, stats):
    result = _evaluate({"type": "rtp", "require": require}, {"rtp_stats": stats})
    assert result.status == "failed"


def test_rtp_loss_ratio_threshold_is_inclusive_and_uses_sent_denominator():
    assertion = {"type": "rtp", "require": {"max_loss_ratio": 0.02}}
    assert _evaluate(assertion, {"rtp_stats": {
        "packets_sent": 100, "packets_received": 98, "packets_lost": 2,
    }}).status == "passed"
    assert _evaluate(assertion, {"rtp_stats": {
        "packets_sent": 100, "packets_received": 97, "packets_lost": 3,
    }}).status == "failed"


def test_rtp_missing_evidence_or_required_counter_is_inconclusive():
    assertion = {"type": "rtp", "require": {"min_packets_received": 1}}
    assert _evaluate(assertion, {}).status == "inconclusive"
    assert _evaluate(assertion, {"rtp_stats": {"packets_sent": 10}}).status == "inconclusive"
    assert _evaluate(assertion, {
        "rtp_stats": [
            {"packets_sent": 10, "packets_received": 10},
            {"packets_sent": 5},
        ],
    }).status == "inconclusive"
    collection_failed = _evaluate(assertion, {"rtp_collection_error": "SipTerminal unavailable"})
    assert collection_failed.status == "inconclusive"
    assert collection_failed.details["reason"] == "collection_failed"


def test_rtp_zero_sent_cannot_prove_loss_ratio():
    result = _evaluate(
        {"type": "rtp", "require": {"max_loss_ratio": 0.05}},
        {"rtp_stats": {"packets_sent": 0, "packets_received": 0, "packets_lost": 0}},
    )
    assert result.status == "inconclusive"
    assert result.details["reason"] == "evidence_unavailable"


def test_rtp_optional_missing_evidence_or_counter_is_skipped():
    assertion = {"type": "rtp", "require": {"bytes_received": 100}}
    absent = _evaluate(assertion, {}, required=False, optional=["judge"])
    missing_field = _evaluate(
        assertion,
        {"rtp_stats": {"packets_sent": 10}},
        required=False,
        optional=["judge"],
    )
    assert absent.status == "skipped"
    assert absent.details["required"] is False
    assert missing_field.status == "skipped"
    assert missing_field.details["checks"][0]["missing_fields"] == ["bytes_received"]


def test_rtp_rejects_invalid_requirements_and_unknown_fields():
    invalid_ratio = _evaluate(
        {"type": "rtp", "require": {"max_loss_ratio": 5}},
        {"rtp_stats": {"packets_sent": 10, "packets_lost": 0}},
    )
    unknown = _evaluate(
        {"type": "rtp", "require": {"jitter": 1}},
        {"rtp_stats": {"packets_sent": 10}},
    )
    assert invalid_ratio.status == "inconclusive"
    assert invalid_ratio.details["reason"] == "unsupported_assertion"
    assert unknown.status == "inconclusive"
    assert unknown.details["reason"] == "unsupported_assertion"


def test_device_config_consumes_verifier_checks():
    result = _evaluate(
        {"type": "device_config", "require": {"number": "633001", "registered": True}},
        {
            "device_config_checks": [
                {"judge": "number_registration", "number": "633001", "found": True}
            ]
        },
    )
    assert result.status == "passed"


def test_device_config_consumes_device_config_evidence():
    result = _evaluate(
        {"type": "device_config", "require": {"number": "633001", "registered": True}},
        {"device_config": {"number_registrations": {"633001": {"registered": True}}}},
    )
    assert result.status == "passed"
    assert _evaluate(
        {"type": "device_config", "require": {"number": "633001", "registered": True}},
        {},
    ).status == "inconclusive"


def test_alarm_validates_evidence_and_missing_is_not_green():
    assertion = {"type": "alarm", "require": {"type": "LOS", "min_records": 1}}
    assert _evaluate(assertion, {"alarms": [{"type": "LOS", "active": True}]}).status == "passed"
    assert _evaluate(assertion, {"alarms": [{"type": "AIS", "active": True}]}).status == "failed"
    assert _evaluate(assertion, {}).status == "inconclusive"


def test_web_validates_evidence_and_missing_is_not_green():
    assertion = {"type": "web", "require": {"http_status": 200, "contains": "号码配置"}}
    context = {"http_status": 200, "page_text": "号码配置已保存"}
    assert _evaluate(assertion, context).status == "passed"
    assert _evaluate(assertion, {"http_status": 500, "page_text": "号码配置已保存"}).status == "failed"
    assert _evaluate(assertion, {}).status == "inconclusive"


def test_ssh_validates_evidence_and_missing_is_not_green():
    assertion = {"type": "ssh", "require": {"contains": "registered", "exit_code": 0}}
    assert _evaluate(assertion, {"ssh_output": "account registered", "ssh_exit_code": 0}).status == "passed"
    assert _evaluate(assertion, {"ssh_output": "account failed", "ssh_exit_code": 1}).status == "failed"
    assert _evaluate(assertion, {}).status == "inconclusive"


def test_optional_missing_is_skipped_and_does_not_fail():
    spec = _spec(
        [{"id": "required_ok", "type": "phone_status", "require": {"registered": True}}],
        required=["required_ok"],
        optional=["optional_cdr"],
    )
    spec["assertions"].append({"id": "optional_cdr", "type": "cdr", "require": {"min_records": 1}})
    results = {result.details["assertion_id"]: result for result in evaluate_assertions(spec, {
        "phone_status_list": [{"ua_id": "633001", "registered": True}],
    })}
    assert results["required_ok"].status == "passed"
    assert results["optional_cdr"].status == "skipped"
    assert results["optional_cdr"].details["required"] is False


def test_unsupported_assertion_is_explicit():
    required = _evaluate({"type": "capacity", "require": {"calls": 1}}, {})
    optional = _evaluate({"type": "capacity", "require": {"calls": 1}}, {}, required=False, optional=["judge"])
    assert required.status == "inconclusive"
    assert required.details["reason"] == "unsupported_assertion"
    assert optional.status == "skipped"


def test_missing_required_assertion_reference_is_inconclusive():
    spec = _spec([], required=["not_found"])
    result = AssertionEngine().evaluate(spec, {})[0]
    assert result.status == "inconclusive"
    assert result.details["reason"] == "assertion_missing"


def test_assertion_slot_variables_are_resolved():
    # 直接引擎调用也兼容尚未编译的手写 spec。
    spec = _spec(
        [{"id": "judge", "type": "cdr", "require": {"caller": "${slots.caller}", "min_records": 1}}],
        required=["judge"],
        slots={"caller": "633001"},
    )
    resolved = AssertionEngine().evaluate(spec, {"cdr_list": [{"caller": "633001"}]})[0]
    assert resolved.status == "passed"


def test_compile_spec_materializes_assertion_slot_values():
    spec = compile_spec(
        "call.ip_to_ip",
        {
            "caller": {"number": "633001", "account": "7633001"},
            "callee": {"number": "633002", "account": "7633002"},
        },
    )
    cdr = next(item for item in spec["assertions"] if item["id"] == "cdr_exists")
    assert cdr["require"]["caller"] == "633001"
    assert cdr["require"]["callee"] == "633002"


def test_step_result_matches_fields_and_bool_normalization():
    assertion = {
        "type": "step_result",
        "step": "add_20",
        "require": {"fields": {"added": True, "phone": "12345678901234567890"}},
    }
    context = {
        "step_results": [
            {
                "step": "add_20",
                "action": "web_sub",
                "status": "passed",
                "data": {"phone": "12345678901234567890", "added": True},
            }
        ]
    }
    assert _evaluate(assertion, context).status == "passed"

    context["step_results"][0]["data"]["added"] = False
    failed = _evaluate(assertion, context)
    assert failed.status == "failed"
    assert "added" in failed.message


def test_step_result_missing_step_is_inconclusive():
    assertion = {"type": "step_result", "step": "add_20", "require": {"fields": {"added": True}}}
    result = _evaluate(assertion, {"step_results": []})
    assert result.status == "inconclusive"
    assert "未找到匹配的步骤结果" in result.message


def test_step_result_status_contains_and_min():
    assertion = {
        "type": "step_result",
        "action": "web_sub",
        "require": {
            "status": "passed",
            "contains": {"message": "成功"},
            "min": {"count": 2},
        },
    }
    context = {
        "step_results": [
            {
                "step": "query",
                "action": "web_sub",
                "status": "passed",
                "data": {"message": "保存成功", "count": 3},
            }
        ]
    }
    assert _evaluate(assertion, context).status == "passed"

    context["step_results"][0]["status"] = "failed"
    assert _evaluate(assertion, context).status == "failed"


def test_step_result_rejects_unknown_require_field():
    assertion = {"type": "step_result", "require": {"bogus": 1}}
    result = _evaluate(assertion, {"step_results": [{"step": "x", "status": "passed"}]})
    assert result.status == "inconclusive"
    assert "不支持的 step_result.require 字段" in result.message


def _capacity_step(metrics):
    return {"step": "load", "action": "run_capacity_load", "status": "passed", "data": {"metrics": metrics}}


def test_capacity_assertion_passes_with_clean_metrics():
    assertion = {
        "type": "capacity",
        "require": {"min_completed": 100, "max_failed": 0, "min_success_rate": 1.0, "verdict": "PASS"},
    }
    context = {"step_results": [_capacity_step({
        "attempted": 100, "completed": 100, "failed": 0,
        "success_rate": 1.0, "verdict": "PASS",
    })]}
    result = _evaluate(assertion, context)
    assert result.status == "passed"
    assert result.details["assertion_type"] == "capacity"


def test_capacity_assertion_fails_when_calls_drop():
    assertion = {
        "type": "capacity",
        "require": {"min_completed": 100, "max_failed": 0},
    }
    context = {"step_results": [_capacity_step({
        "attempted": 100, "completed": 99, "failed": 1,
        "success_rate": 0.99, "verdict": "FAIL",
    })]}
    result = _evaluate(assertion, context)
    assert result.status == "failed"
    assert "min_completed" in result.message or "max_failed" in result.message


def test_capacity_assertion_accepts_pass_with_warn_for_pass_verdict():
    assertion = {"type": "capacity", "require": {"verdict": "PASS"}}
    context = {"step_results": [_capacity_step({
        "attempted": 10, "completed": 10, "failed": 0,
        "success_rate": 1.0, "verdict": "PASS_WITH_WARN",
    })]}
    assert _evaluate(assertion, context).status == "passed"


def test_capacity_assertion_missing_metrics_is_inconclusive():
    result = _evaluate(
        {"type": "capacity", "require": {"min_completed": 1}},
        {"step_results": [{"action": "run_capacity_load", "status": "passed", "data": {}}]},
    )
    assert result.status == "inconclusive"
    assert "未采集到容量负载 metrics" in result.message


def test_capacity_assertion_rejects_unknown_require_field():
    result = _evaluate(
        {"type": "capacity", "require": {"bogus": 1}},
        {"step_results": [_capacity_step({"attempted": 1, "completed": 1, "failed": 0})]},
    )
    assert result.status == "inconclusive"
    assert "不支持的 capacity.require 字段" in result.message


def test_sip_header_checks_present_equals_contains_and_header_alias():
    messages = [
        {
            "direction": "sent",
            "method": "REGISTER",
            "status_code": None,
            "cseq": "1 REGISTER",
            "headers": {
                "Via": "SIP/2.0/UDP 192.0.2.20",
                "Max-Forwards": "70",
                "Expires": "3600",
                "Content-Length": "0",
                "Proxy-Authorization": 'Digest username="489501"',
            },
        },
        {
            "direction": "received",
            "method": None,
            "status_code": 401,
            "cseq": "1 REGISTER",
            "headers": {"CSeq": "1 REGISTER", "Via": "SIP/2.0/UDP 192.0.2.20"},
        },
    ]
    assertion = {
        "type": "sip_signal",
        "require": {
            "header_checks": [
                {"direction": "sent", "method": "REGISTER", "header": "Via", "present": True},
                {"direction": "sent", "method": "REGISTER", "header": "Max-Forwards", "equals": "70"},
                {"direction": "sent", "method": "REGISTER", "header": "CSeq", "contains": "REGISTER"},
                {"direction": "sent", "method": "REGISTER", "header": ["Authorization", "Proxy-Authorization"], "present": True},
                {"direction": "received", "status_code": "401", "method": "REGISTER", "header": "CSeq", "contains": "REGISTER"},
                {"direction": "sent", "method": "REGISTER", "header": "Contact", "present": False},
            ]
        },
    }
    result = _evaluate(assertion, {"step_results": [{"action": "run_scenario", "data": {"sip_messages": messages}}]})
    assert result.status == "passed"

    failed = _evaluate(
        {"type": "sip_signal", "require": {"header_checks": [
            {"direction": "sent", "method": "REGISTER", "header": "Expires", "equals": "0"}
        ]}},
        {"step_results": [{"action": "run_scenario", "data": {"sip_messages": messages}}]},
    )
    assert failed.status == "failed"


def test_sip_header_checks_missing_or_truncated_evidence_is_conservative():
    missing = _evaluate(
        {"type": "sip_signal", "require": {"header_checks": [{"header": "Via", "present": True}]}},
        {},
    )
    assert missing.status == "inconclusive"
    truncated = _evaluate(
        {"type": "sip_signal", "require": {"header_checks": [
            {"direction": "sent", "method": "REGISTER", "header": "Contact", "present": True}
        ]}},
        {"step_results": [{"action": "run_scenario", "data": {
            "sip_messages": [{
                "direction": "sent", "method": "REGISTER", "status_code": None,
                "headers": {"Via": "SIP/2.0/UDP 192.0.2.20"},
            }],
            "sip_messages_truncated": True,
        }}]},
    )
    assert truncated.status == "inconclusive"
    unsupported = _evaluate(
        {"type": "sip_signal", "require": {"header_checks": [{"header": "Via", "bogus": 1}]}},
        {"step_results": [{"action": "run_scenario", "data": {"sip_messages": []}}]},
    )
    assert unsupported.status == "inconclusive"
    assert unsupported.details["reason"] == "unsupported_assertion"


def test_sip_response_absent_passes_and_rejects_forbidden_code():
    context = {"step_results": [{"action": "run_scenario", "data": {"response_codes": ["401", "200"], "sip_tokens": ["REGISTER", "401", "REGISTER", "200"]}}]}
    passed = _evaluate(
        {"type": "sip_signal", "require": {"response_absent": ["403", "500"]}},
        context,
    )
    assert passed.status == "passed"
    failed = _evaluate(
        {"type": "sip_signal", "require": {"response_absent": ["200"]}},
        context,
    )
    assert failed.status == "failed"
    truncated = _evaluate(
        {"type": "sip_signal", "require": {"response_absent": ["500"]}},
        {"step_results": [{"action": "run_scenario", "data": {
            "sip_messages": [{"direction": "received", "status_code": 200}],
            "sip_messages_truncated": True,
        }}]},
    )
    assert truncated.status == "inconclusive"
