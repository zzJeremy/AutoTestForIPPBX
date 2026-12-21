"""SIP 协议一致性矩阵：模板/断言/XML 资产覆盖回归。"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.scenario_templates import CATALOG

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
SIPP_DIR = ROOT / "test_scenarios" / "sipp"

HEADER_TEMPLATES = {
    "sip.register_headers",
    "sip.register_unregister",
    "sip.register_reregister",
    "sip.register_multi_contact",
    "sip.options_headers",
    "sip.invite_headers",
    "sip.prack_headers",
    "sip.session_timer_headers",
    "sip.cancel_headers",
    "sip.sdp_negotiation",
    "sip.dtmf_info",
}
NEGATIVE_TEMPLATES = {
    "sip.register_negative",
    "sip.invite_not_found",
    "sip.invite_busy",
}
TIMER_TEMPLATES = {
    "sip.register_unregister",
    "sip.register_reregister",
    "sip.register_min_expires",
    "sip.session_timer_headers",
    "sip.timer_minse_retry",
}
ALL_MATRIX_TEMPLATES = HEADER_TEMPLATES | NEGATIVE_TEMPLATES | TIMER_TEMPLATES


def _assertions(template_id: str) -> list[dict]:
    return list(CATALOG.get(template_id).get("assertions") or [])


def test_sip_conformance_matrix_templates_exist():
    ids = set(CATALOG.ids())
    assert ALL_MATRIX_TEMPLATES <= ids
    for template_id in ALL_MATRIX_TEMPLATES:
        template = CATALOG.get(template_id)
        assert template["category"] == "sip"
        assert template["evidence"]["required"]
        assert template["steps"][0]["action"] == "sipp"
        scenario_files = [
            str((step.get("params") or {}).get("scenario_file") or "")
            for step in template["steps"]
        ]
        assert scenario_files and all(item.startswith("sipp/") for item in scenario_files)
        for item in scenario_files:
            assert (SIPP_DIR.parent / item).is_file(), item


def test_header_matrix_templates_use_header_checks():
    for template_id in HEADER_TEMPLATES:
        require = next(
            (item.get("require") or {} for item in _assertions(template_id)
             if (item.get("require") or {}).get("header_checks")),
            None,
        )
        assert require, f"{template_id} 缺少 header_checks 断言"
        for check in require["header_checks"]:
            assert check.get("header")
            assert set(check) <= {
                "direction", "method", "status_code", "header", "present", "equals", "contains"
            }


def test_negative_matrix_templates_forbid_unexpected_success():
    for template_id in NEGATIVE_TEMPLATES:
        assertions = _assertions(template_id)
        assert any(
            (item.get("require") or {}).get("response_absent")
            or (item.get("require") or {}).get("response")
            for item in assertions
        ), template_id
    not_found = _assertions("sip.invite_not_found")[0]["require"]
    busy = _assertions("sip.invite_busy")[0]["require"]
    register_negative = _assertions("sip.register_negative")[0]["require"]
    assert not_found["final_status"] == "404" and "200" in not_found["response_absent"]
    assert busy["final_status"] == "486" and "200" in busy["response_absent"]
    assert "200" in register_negative["response_absent"]


def test_timer_matrix_templates_assert_timer_headers_or_codes():
    for template_id in TIMER_TEMPLATES:
        text = str(_assertions(template_id))
        assert any(token in text for token in (
            "Session-Expires", "Min-SE", "Expires", "423", "422",
        )), template_id
