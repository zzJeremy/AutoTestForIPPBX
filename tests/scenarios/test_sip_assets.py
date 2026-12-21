"""SIP case-spec 计划、场景模板与 SIPp XML 资产回归。"""

from __future__ import annotations

import copy
import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from app.scenario_templates import CATALOG
from app.services.case_plan_service import build_case_spec, validate_plan
from app.services.case_spec_service import compile_spec

ROOT = Path(__file__).resolve().parents[2]
PLANS_PATH = ROOT / "testcase_template" / "plans_sip_protocol_interop.json"
CASES_PATH = ROOT / "testcase_template" / "cases_sip_protocol_interop.json"
SIPP_DIR = ROOT / "test_scenarios" / "sipp"
EXPECTED_CASE_IDS = [
    "TC-SIP-001",
    "TC-SIP-002",
    "TC-SIP-003",
    "TC-SIP-004",
    "TC-SIP-005",
    "TC-SIP-006",
    "TC-SIP-007",
    "TC-SIP-008",
    "TC-SIP-009",
    "TC-SIP-013",
    "TC-SIP-016",
    "TC-SIP-017",
]
EXPECTED_SCENARIOS = {
    "TC-SIP-001": "sip.register",
    "TC-SIP-002": "sip.register",
    "TC-SIP-003": "sip.register",
    "TC-SIP-004": "sip.register",
    "TC-SIP-005": "sip.register",
    "TC-SIP-006": "call.ip_to_ip",
    "TC-SIP-007": "sip.prack",
    "TC-SIP-008": "sip.session_timer",
    "TC-SIP-009": "sip.call_cancel",
    "TC-SIP-013": "sip.options",
    "TC-SIP-016": "sip.sdp_offer",
    "TC-SIP-017": "sip.dtmf",
}
EXPECTED_SIP_TEMPLATE_IDS = {
    "sip.call_basic",
    "sip.call_cancel",
    "sip.cancel_headers",
    "sip.dtmf",
    "sip.dtmf_info",
    "sip.invite_busy",
    "sip.invite_headers",
    "sip.invite_not_found",
    "sip.options",
    "sip.options_headers",
    "sip.prack",
    "sip.prack_headers",
    "sip.register",
    "sip.register_headers",
    "sip.register_min_expires",
    "sip.register_multi_contact",
    "sip.register_negative",
    "sip.register_reregister",
    "sip.register_unregister",
    "sip.sdp_negotiation",
    "sip.sdp_offer",
    "sip.session_timer",
    "sip.session_timer_headers",
    "sip.timer_minse_retry",
}
XML_REFERENCE_RE = re.compile(r"sipp/[A-Za-z0-9_.-]+\.xml")
SENSITIVE_KEY_PARTS = ("password", "passwd", "secret", "token", "credential", "private_key", "api_key")

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def sip_plans() -> list[dict[str, Any]]:
    data = json.loads(PLANS_PATH.read_text(encoding="utf-8"))
    plans = data.get("plans")
    assert isinstance(plans, list)
    return plans


@pytest.fixture(scope="module")
def sip_cases() -> dict[str, dict[str, Any]]:
    cases = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    return {case["case_id"]: case for case in cases}


@pytest.fixture(scope="module")
def sip_templates() -> list[dict[str, Any]]:
    return [template for template in CATALOG.all() if template["id"].startswith("sip.")]


def _representative_slots(template: dict[str, Any]) -> dict[str, Any]:
    """为每个 SIP 模板生成不触网的编译槽位。"""
    slots: dict[str, Any] = {}
    for slot in template.get("slots") or []:
        name = slot["name"]
        default = slot.get("default")
        if default is not None:
            slots[name] = copy.deepcopy(default)
        elif slot["kind"] == "actor":
            slots[name] = {"number": "489999", "account": "489999"}
        elif slot["kind"] == "peer":
            slots[name] = {
                "ip": "192.0.2.10",
                "port": 5060,
                "number": "489999",
                "account": "489999",
                "password": "<inject-at-apply>",
            }
        elif slot["kind"] == "enum":
            slots[name] = slot["values"][0]
        elif slot["kind"] == "bool":
            slots[name] = False
        elif slot["kind"] in {"duration", "int"}:
            slots[name] = 1
        else:
            slots[name] = "1234"
    return slots


def _xml_references(value: Any) -> set[str]:
    return set(XML_REFERENCE_RE.findall(json.dumps(value, ensure_ascii=False)))


def _assert_xml_assets(references: set[str]) -> None:
    for reference in sorted(references):
        path = SIPP_DIR.parent / reference
        assert path.is_file(), f"缺少 SIPp XML 资产: {reference}"
        ET.parse(path)


def _sensitive_values(value: Any, path: str = "plan") -> Iterator[tuple[str, Any]]:
    if isinstance(value, dict):
        for key, item in value.items():
            child_path = f"{path}.{key}"
            if any(part in key.lower() for part in SENSITIVE_KEY_PARTS):
                yield child_path, item
            yield from _sensitive_values(item, child_path)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _sensitive_values(item, f"{path}[{index}]")


def test_sip_plan_inventory(sip_plans: list[dict[str, Any]]) -> None:
    case_ids = [plan["case_id"] for plan in sip_plans]
    assert len(sip_plans) == 12
    assert case_ids == EXPECTED_CASE_IDS
    assert len(set(case_ids)) == len(case_ids)


def test_sip_plans_validate_and_compile(
    sip_plans: list[dict[str, Any]], sip_cases: dict[str, dict[str, Any]]
) -> None:
    for plan in sip_plans:
        case_id = plan["case_id"]
        case = sip_cases[case_id]
        assert plan["case_kind"] == "functional"
        assert plan["scenario_id"] == EXPECTED_SCENARIOS[case_id]
        assert plan["scenario_version"] == 1
        assert validate_plan(copy.deepcopy(plan), case) == []

        spec = build_case_spec(copy.deepcopy(plan), case)
        direct = compile_spec(
            plan["scenario_id"],
            copy.deepcopy(plan["slots"]),
            scenario_version=plan["scenario_version"],
            assertions=copy.deepcopy(plan["assertions"]),
        )
        assert spec["case_id"] == case_id
        assert spec["scenario_id"] == plan["scenario_id"]
        assert spec["scenario_version"] == plan["scenario_version"]
        assert spec["assertions"] == direct["assertions"]
        assert "${" not in json.dumps(spec["assertions"], ensure_ascii=False)
        for name, value in plan["slots"].items():
            assert spec["slots"][name] == value
        assert spec["compiled"]["steps"] == direct["compiled"]["steps"]
        assert spec["compiled"]["steps"]
        assert "${" not in json.dumps(spec["compiled"]["steps"], ensure_ascii=False)


def test_sip_plan_credentials_are_placeholders(sip_plans: list[dict[str, Any]]) -> None:
    sensitive_values = [item for plan in sip_plans for item in _sensitive_values(plan)]
    assert sensitive_values
    for path, value in sensitive_values:
        assert value in (None, "", "REDACTED", "<inject-at-apply>"), f"敏感值未脱敏: {path}"


def test_all_sip_templates_compile(sip_templates: list[dict[str, Any]]) -> None:
    assert {template["id"] for template in sip_templates} == EXPECTED_SIP_TEMPLATE_IDS
    for template in sip_templates:
        slots = _representative_slots(template)
        spec = compile_spec(template["id"], slots, scenario_version=template["version"])
        assert spec["scenario_id"] == template["id"]
        assert spec["scenario_version"] == template["version"]
        assert spec["compiled"]["steps"]
        assert "${" not in json.dumps(spec["compiled"]["steps"], ensure_ascii=False)


def test_sip_template_xml_assets_exist_and_parse(sip_templates: list[dict[str, Any]]) -> None:
    for template in sip_templates:
        references = _xml_references(template)
        if template["id"] == "sip.dtmf":
            assert references == set()
        else:
            assert references, f"模板未声明 SIPp XML: {template['id']}"
        _assert_xml_assets(references)


def test_sip_plan_xml_assets_exist_and_parse(sip_plans: list[dict[str, Any]]) -> None:
    references = {reference for plan in sip_plans for reference in _xml_references(plan)}
    assert references
    _assert_xml_assets(references)


def test_all_sipp_xml_assets_parse() -> None:
    assets = sorted(SIPP_DIR.glob("*.xml"))
    assert assets
    for path in assets:
        ET.parse(path)
