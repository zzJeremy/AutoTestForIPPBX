# -*- coding: utf-8 -*-
"""用例判断门禁（atip gate case / atip.case_gate）回归。"""

import json

from app.services import testcase_io
from atip import case_gate, cli

ROOT = case_gate.Path(__file__).resolve().parent.parent


def tmp_path_bad_case():
    import tempfile

    d = tempfile.mkdtemp(prefix="atip-case-gate-")
    p = case_gate.Path(d) / "bad.json"
    p.write_text(
        json.dumps([base_case(expected_result="", verify_points="")], ensure_ascii=False),
        encoding="utf-8",
    )
    return p


def base_case(**kw):
    case = {
        "case_id": "TC-TEST-001",
        "module": "基本呼叫",
        "req_test_id": "F101",
        "priority": "P0",
        "case_type": "功能测试",
        "device_model": "全系列",
        "caller_interface": "FXS模拟用户",
        "callee_interface": "FXS模拟用户",
        "protocol": "SIP",
        "access_mode": "SIP终端注册",
        "precondition": "终端已注册",
        "test_steps": "1. 主叫呼叫被叫；2. 被叫应答。",
        "expected_result": "1. 呼叫建立成功；2. SIP信令INVITE→200OK→ACK完整，CDR生成。",
        "verify_points": "1. SIP信令INVITE→200OK→ACK完整；2. CDR生成且主被叫正确。",
        "verify_method": "SIP信令,CDR话单",
        "status": "草稿",
        "create_date": "2026-11-27",
        "update_date": "2026-11-27",
    }
    case.update(kw)
    return case


def rules(findings):
    return {f["rule"] for f in findings}


def test_verify_methods_parity():
    """门禁允许值与模板唯一实现保持一致，避免漂移。"""
    assert case_gate.VERIFY_METHODS == testcase_io.VERIFY_METHODS


def test_clean_case_passes():
    findings = case_gate.check_cases([base_case()])
    assert findings == []


def test_placeholder_expected_and_points_fail():
    findings = case_gate.check_cases(
        [base_case(expected_result="见测试过程记录", verify_points="正常")]
    )
    assert {"F01", "F02"} <= rules(findings)


def test_invalid_verify_method_fails():
    findings = case_gate.check_cases([base_case(verify_method="SIP信令,随便写")])
    assert "F03" in rules(findings)


def test_duplicate_case_id_fails():
    findings = case_gate.check_cases([base_case(), base_case()])
    assert "F08" in rules(findings)


def test_pbx_structure_alias_and_scenario_fail():
    case = base_case(
        case_id="TC-PBXCALL-001",
        req_test_id="bad-id",
        caller_number="489997",  # PBX 用例必须用代称
        callee_number="489998",
        precondition="终端已注册",
        test_steps="1. 主叫呼叫被叫。",
    )
    findings = case_gate.check_cases([case])
    assert {"F04", "F05", "F06"} <= rules(findings)


def test_pbx_indicator_without_criterion_fails():
    case = base_case(
        case_id="TC-PBXAUX-001",
        req_test_id="PBX-2.3.3.1-01",
        expected_result="验证语音质量",
        verify_points="语音质量好",
    )
    assert "F07" in rules(case_gate.check_cases([case]))


def test_pbx_library_gate_pass(tmp_path):
    """重设计的 PBX 库（JSON 与 Excel）应零 fail。"""
    for name in ("cases_PBX.json", "cases_PBX.xlsx"):
        path = ROOT / "testcase_template" / name
        cases = case_gate.load_cases(path)
        findings = case_gate.check_cases(cases)
        assert not [f for f in findings if f["severity"] == "fail"], (name, findings[:5])


def test_cli_gate_case_pass_and_fail(capsys):
    good = ROOT / "testcase_template/cases_PBX.json"
    assert cli.main(["gate", "case", str(good)]) == 0
    capsys.readouterr()

    bad = tmp_path_bad_case()
    assert cli.main(["gate", "case", str(bad)]) == 1
    capsys.readouterr()
