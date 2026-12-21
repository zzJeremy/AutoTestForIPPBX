"""PBX 日志验证器：正常、失败、负向预期、证据不足。"""

import pytest

from app.services.verifiers.pbx_log import UgLogVerifier

pytestmark = pytest.mark.unit


def _summary(findings, *, status="finalized", events=10):
    counts = {
        "ok": sum(1 for item in findings if item["verdict"] == "OK"),
        "fail": sum(1 for item in findings if item["verdict"] == "FAIL"),
        "incomplete": sum(1 for item in findings if item["verdict"] == "INCOMPLETE"),
        "suspect": sum(1 for item in findings if item["verdict"] == "SUSPECT"),
    }
    return {
        "session_key": "abc123",
        "status": status,
        "event_count": events,
        "finding_count": len(findings),
        "findings": findings,
        "analysis": counts,
    }


@pytest.mark.asyncio
async def test_normal_ok():
    result = await UgLogVerifier().verify(
        {"pbx_log_summary": _summary([{"rule_id": "SIP_FLOW_OK", "verdict": "OK", "message": "流程完整"}])}
    )
    assert result.status == "passed"


@pytest.mark.asyncio
async def test_explicit_failure_without_expected_fails():
    result = await UgLogVerifier().verify(
        {
            "pbx_log_summary": _summary(
                [{"verdict": "FAIL", "message": "SIP 失败响应码 486"}]
            ),
            "expected_result": "呼叫成功",
        }
    )
    assert result.status == "failed"


@pytest.mark.asyncio
async def test_expected_busy_matches_failure_and_passes():
    result = await UgLogVerifier().verify(
        {
            "pbx_log_summary": _summary(
                [{"verdict": "FAIL", "message": "SIP 失败响应码 486"}]
            ),
            "expected_result": "被叫遇忙，返回 486 Busy Here",
        }
    )
    assert result.status == "passed"


@pytest.mark.asyncio
async def test_incomplete_is_inconclusive_not_failure():
    result = await UgLogVerifier().verify(
        {
            "pbx_log_summary": _summary(
                [{"verdict": "INCOMPLETE", "message": "采集窗口内未见终局"}]
            )
        }
    )
    assert result.status == "inconclusive"


@pytest.mark.asyncio
async def test_no_evidence_is_inconclusive():
    result = await UgLogVerifier().verify(
        {"pbx_log_summary": _summary([], events=0)}
    )
    assert result.status == "inconclusive"


@pytest.mark.asyncio
async def test_module_disabled_is_skipped():
    result = await UgLogVerifier().verify({"pbx_log_enabled": False})
    assert result.status == "skipped"
