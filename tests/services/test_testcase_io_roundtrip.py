# -*- coding: utf-8 -*-
"""testcase_io Excel/JSON 导入导出与 case-spec-v2 回归。"""

import json

import openpyxl

from app.services import testcase_io
from app.services.case_spec_service import compile_spec


def _spec_case():
    case = dict(testcase_io.SAMPLE_CASES[0])
    case.update({
        "case_id": "TC-CALL-900",
        "case_name": "IP-IP 基本呼叫",
        "caller_interface": "IP用户(SIP)",
        "callee_interface": "IP用户(SIP)",
        "caller_number": "633001",
        "callee_number": "633002",
        "test_steps": "1. 主叫注册并呼叫被叫；2. 被叫应答后通话并挂机。",
        "expected_result": "呼叫接通，双方正常释放。",
        "verify_points": "SIP 序列完整，CDR 生成。",
        "status": "草稿",
    })
    spec = compile_spec("call.ip_to_ip", {
        "caller": {"number": "633001", "account": "7633001"},
        "callee": {"number": "633002", "account": "7633002"},
        "talk_duration": 3,
    })
    case.update({
        "scenario_id": spec["scenario_id"],
        "scenario_version": spec["scenario_version"],
        "spec_review_status": "ai_draft",
        "case_spec": spec,
    })
    return case


def _headers(path):
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        for row in wb["测试用例"].iter_rows(min_row=1, max_row=4, values_only=True):
            if row and row[0] == "用例ID":
                return list(row)
    finally:
        wb.close()
    raise AssertionError("未找到用例表头")


def test_export_then_import_roundtrip(tmp_path):
    """export_excel 导出的表头在第 1 行，必须能被 import_excel 回读。"""
    src = testcase_io.SAMPLE_CASES[:2]
    path = tmp_path / "roundtrip.xlsx"
    testcase_io.export_excel(src, str(path))

    got = testcase_io.import_excel(str(path))
    assert len(got) == len(src)
    assert got[0]["case_id"] == src[0]["case_id"]
    assert got[0]["case_name"] == src[0]["case_name"]
    assert testcase_io.validate_cases(got) == []


def test_template_import_header_row_two_and_legacy_width(tmp_path):
    """原有模板布局（第 1 行说明、第 2 行表头）与 32 列宽度保持兼容。"""
    path = tmp_path / "template.xlsx"
    testcase_io.generate_template(str(path))

    got = testcase_io.import_excel(str(path))
    assert len(got) == len(testcase_io.SAMPLE_CASES)
    assert got[0]["case_id"] == testcase_io.SAMPLE_CASES[0]["case_id"]
    assert len(_headers(path)) == len(testcase_io.FIELDS)


def test_export_spec_columns_are_opt_in_and_appended(tmp_path):
    src = _spec_case()
    legacy_path = tmp_path / "legacy.xlsx"
    spec_path = tmp_path / "spec.xlsx"

    testcase_io.export_excel([src], str(legacy_path))
    testcase_io.export_excel([src], str(spec_path), include_spec=True)

    legacy_headers = _headers(legacy_path)
    spec_headers = _headers(spec_path)
    assert legacy_headers == [field[0] for field in testcase_io.FIELDS]
    legacy_width = len(legacy_headers)
    assert spec_headers[:legacy_width] == legacy_headers
    assert spec_headers[legacy_width:] == [field[0] for field in testcase_io.SPEC_FIELDS]

    imported = testcase_io.import_excel(str(spec_path))
    assert testcase_io.validate_cases(imported) == []
    assert imported[0]["steps"]["format"] == "case-spec-v2"
    assert imported[0]["steps"]["compiled"]["steps"] == src["case_spec"]["compiled"]["steps"]


def test_json_export_default_and_spec_roundtrip(tmp_path):
    src = _spec_case()
    legacy_path = tmp_path / "legacy.json"
    spec_path = tmp_path / "spec.json"

    testcase_io.export_json([src], str(legacy_path))
    testcase_io.export_json([src], str(spec_path), include_spec=True)

    legacy = json.loads(legacy_path.read_text(encoding="utf-8"))
    extended = json.loads(spec_path.read_text(encoding="utf-8"))
    assert list(legacy[0]) == testcase_io.FIELD_KEYS
    assert list(extended[0]) == testcase_io.FIELD_KEYS + testcase_io.SPEC_FIELD_KEYS
    assert extended[0]["case_spec"]["compiled"]["steps"] == src["case_spec"]["compiled"]["steps"]
    assert testcase_io.validate_cases(extended) == []


def test_json_export_accepts_spec_serialized_as_text(tmp_path):
    src = _spec_case()
    src["case_spec"] = json.dumps(src["case_spec"], ensure_ascii=False)
    path = tmp_path / "text-spec.json"

    testcase_io.export_json([src], str(path), include_spec=True)

    rows = json.loads(path.read_text(encoding="utf-8"))
    assert rows[0]["case_spec"]["format"] == "case-spec-v2"
    assert testcase_io.validate_cases(rows) == []


def test_core_spec_payload_is_completed_from_metadata_columns():
    case = _spec_case()
    full = case.pop("case_spec")
    case["case_spec"] = {
        "slots": full["slots"],
        "assertions": full["assertions"],
        "compiled": full["compiled"],
    }

    assert testcase_io.validate_cases([case]) == []
    assert case["steps"]["format"] == "case-spec-v2"
    assert case["steps"]["scenario_id"] == case["scenario_id"]
    assert case["steps"]["scenario_version"] == case["scenario_version"]


def test_legacy_case_without_spec_is_unchanged():
    case = dict(testcase_io.SAMPLE_CASES[0])
    assert testcase_io.validate_cases([case]) == []
    assert "steps" not in case


def test_scenario_metadata_without_spec_is_rejected():
    case = dict(testcase_io.SAMPLE_CASES[0])
    case["scenario_id"] = "call.ip_to_ip"
    errors = testcase_io.validate_cases([case])
    assert any("case_spec_missing" in error for error in errors)
    assert "steps" not in case


def test_partial_or_tampered_spec_is_rejected():
    partial = _spec_case()
    partial["case_spec"] = dict(partial["case_spec"])
    partial["case_spec"].pop("compiled")
    assert any("compiled.steps" in error for error in testcase_io.validate_cases([partial]))

    tampered = _spec_case()
    tampered["case_spec"] = json.loads(json.dumps(tampered["case_spec"]))
    tampered["case_spec"]["compiled"]["steps"][0]["params"]["extension"] = "999999"
    assert any("compiled.steps" in error for error in testcase_io.validate_cases([tampered]))
    assert "steps" not in tampered


def test_historical_template_digest_preserves_compiled_snapshot():
    case = _spec_case()
    spec = case["case_spec"]
    spec["compiled"]["template_digest"] = "historical-template-digest"
    spec["compiled"]["steps"][0]["params"]["extension"] = "historical-account"

    assert testcase_io.validate_cases([case]) == []
    assert case["steps"]["compiled"]["steps"][0]["params"]["extension"] == "historical-account"
    assert case["steps"]["compiled"]["template_digest"] == "historical-template-digest"
    assert case["steps"]["template_drift"] is True


def test_full_spec_is_revalidated_and_compiled():
    case = _spec_case()
    case["case_spec"] = json.loads(json.dumps(case["case_spec"]))
    case["case_spec"]["slots"]["callee"]["number"] = "bad"
    errors = testcase_io.validate_cases([case])
    assert any("slot_invalid" in error for error in errors)
    assert "steps" not in case


def test_unapproved_spec_cannot_be_imported_as_active():
    case = _spec_case()
    case["status"] = "已激活"
    errors = testcase_io.validate_cases([case])
    assert any("spec_not_approved" in error for error in errors)

    case["spec_review_status"] = "approved"
    case["case_spec"]["review_status"] = "approved"
    case["case_spec"]["needs_review"] = False
    assert testcase_io.validate_cases([case]) == []
    assert case["steps"]["review_status"] == "approved"
