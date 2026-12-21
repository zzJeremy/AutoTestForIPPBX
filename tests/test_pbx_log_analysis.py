"""ES 聚合会话分析 + 与原始事件合并的抑制规则。"""

import pytest

from app.services.pbx_log.analysis import analyze_es_sessions, combine_analysis
from app.services.pbx_log.flow import AnalysisResult, Finding

pytestmark = pytest.mark.unit


def _session(**kwargs):
    base = {
        "call_uuid": "A1",
        "caller_num": "1001",
        "callee_num": "1002",
        "board": "csu_master",
        "log_count": 10,
        "has_invite": 0,
        "has_200": 0,
        "has_bye": 0,
        "has_fail": 0,
        "has_cdr": False,
        "end_reason": None,
    }
    base.update(kwargs)
    return base


def test_es_session_ok_with_200_and_bye():
    result = analyze_es_sessions([_session(has_invite=1, has_200=1, has_bye=1)])
    assert any(item.rule_id == "ES_SESSION_OK" and item.verdict == "OK" for item in result.findings)


def test_es_session_cdr_normal_is_ok():
    result = analyze_es_sessions([_session(has_cdr=True, end_reason="1")])
    assert any(item.rule_id == "ES_SESSION_CDR_OK" and item.verdict == "OK" for item in result.findings)


def test_es_session_abnormal_end_is_fail():
    result = analyze_es_sessions([_session(has_cdr=True, end_reason="3")])
    assert any(item.rule_id == "ES_SESSION_ABNORMAL_END" and item.verdict == "FAIL" for item in result.findings)


def test_generic_has_fail_is_suspect_only():
    result = analyze_es_sessions([_session(has_fail=2)])
    assert any(item.rule_id == "ES_SESSION_HAS_FAIL_TEXT" and item.verdict == "SUSPECT" for item in result.findings)
    assert not any(item.verdict == "FAIL" for item in result.findings)


def test_es_weak_finding_dropped_when_raw_flow_ok():
    es = analyze_es_sessions([_session(has_fail=1)])
    raw = AnalysisResult(
        findings=[
            Finding(
                rule_id="SIP_FLOW_OK",
                severity="info",
                verdict="OK",
                message="完整",
                call_key="uuid:A1",
            )
        ],
        summary={"calls": 1},
    )
    combined = combine_analysis(es, raw)
    assert not any(item.rule_id == "ES_SESSION_HAS_FAIL_TEXT" for item in combined.findings)
    assert any(item.rule_id == "SIP_FLOW_OK" for item in combined.findings)
