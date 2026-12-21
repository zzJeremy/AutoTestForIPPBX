"""固定场景映射表、用例映射与覆盖报告测试。"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from app.scenario_matrix import MATRIX, build_coverage, map_case, validate_matrix, validate_matrix_selection


@pytest.fixture(scope="module")
def matrix():
    return MATRIX.load()


@pytest.fixture
def ip_call():
    return {
        "case_id": "TC-MATRIX-IP",
        "case_name": "IP用户正常呼叫",
        "module": "基本呼叫",
        "caller_interface": "IP用户(SIP)",
        "callee_interface": "IP用户(SIP)",
        "trunk_direction": "本局",
        "protocol": "SIP",
        "test_steps": "1. 主叫拨打被叫；2. 被叫正常接听；3. 分别主叫挂机、被叫挂机。",
        "expected_result": "正常通话并释放。",
        "verify_points": "振铃、显号、RTP、CDR。",
    }


@pytest.mark.unit
class TestMatrixCatalog:
    def test_matrix_is_valid(self, matrix):
        assert validate_matrix(matrix.to_dict()) == []
        assert matrix.summary() == {
            "version": 1,
            "endpoint_types": 6,
            "observations": 11,
            "call_paths": 17,
            "call_flows": 13,
            "call_cells": 211,
            "signaling_scenarios": 9,
            "routing_scenarios": 9,
        }

    def test_cells_filter_path_specific_observations(self, matrix):
        cells = {(item["path_id"], item["flow_id"]): item for item in matrix.call_cells()}
        local = cells[("local.ip_ip", "normal.caller_hangup")]
        digital = cells[("trunk.fxs_digital.outbound", "abnormal.callee_busy")]
        assert "release_sip" in local["required_observations"]
        assert "release_circuit" not in local["required_observations"]
        assert "release_circuit" in digital["required_observations"]
        assert "release_sip" not in digital["required_observations"]

    def test_invalid_reference_is_rejected(self, matrix):
        data = copy.deepcopy(matrix.to_dict())
        data["call_paths"][0]["required_observations"].append("not_exists")
        errors = validate_matrix(data)
        assert any("required_observations 引用不存在: not_exists" in error for error in errors)


@pytest.mark.unit
class TestCaseMapping:
    def test_maps_ip_normal_call_to_two_atomic_flows(self, matrix, ip_call):
        result = map_case(ip_call, matrix)
        assert result["paths"] == ["local.ip_ip"]
        assert result["flows"] == ["normal.caller_hangup", "normal.callee_hangup"]
        assert result["needs_split"] is True
        assert result["needs_review"] is False
        assert "media" in result["observations"]
        assert "release_sip" in result["observations"]

    def test_ringing_cancel_is_not_misclassified_as_normal(self, matrix):
        case = {
            "case_id": "TC-MATRIX-CANCEL",
            "case_name": "板内FXS振铃取消",
            "caller_interface": "FXS模拟用户",
            "callee_interface": "FXS模拟用户",
            "trunk_direction": "本局",
            "protocol": "不适用",
            "test_steps": "1. 同一块板上FXS用户互拨；2. 被叫振铃时主叫挂机；3. 观察资源释放。",
        }
        result = map_case(case, matrix)
        assert result["paths"] == ["local.fxs_fxs.same_board"]
        assert result["flows"] == ["abnormal.caller_cancel_ringing"]
        assert "release_circuit" not in result["observations"]

    def test_outbound_digital_uses_direction_and_protocol(self, matrix):
        case = {
            "case_id": "TC-MATRIX-ISUP",
            "caller_interface": "FXS模拟用户",
            "callee_interface": "FXS模拟用户",
            "trunk_direction": "出局",
            "protocol": "SS7(ISUP/TUP)",
            "test_steps": "FXS用户经ISUP中继出局，被叫正在通话中，观察电路释放。",
        }
        result = map_case(case, matrix)
        assert result["paths"] == ["trunk.fxs_digital.outbound"]
        assert result["flows"] == ["abnormal.callee_busy"]
        assert result["signaling"] == ["sig.digital.outbound"]
        assert "release_circuit" in result["observations"]

    def test_transit_direction_selects_one_signaling_scenario(self, matrix):
        case = {
            "case_id": "TC-MATRIX-TRANSIT",
            "caller_interface": "SIP中继",
            "callee_interface": "E1数字中继",
            "trunk_direction": "汇接",
            "protocol": "SIP",
            "test_steps": "SIP信令入局汇接DSS1信令出局，被叫久叫不应，观察资源释放。",
        }
        result = map_case(case, matrix)
        assert result["paths"] == ["transit.sip_digital"]
        assert result["signaling"] == ["sig.transit.sip_to_digital"]

    def test_double_grab_is_a_signaling_scenario(self, matrix):
        case = {
            "case_id": "TC-MATRIX-DOUBLE",
            "caller_interface": "E1数字中继",
            "callee_interface": "E1数字中继",
            "trunk_direction": "汇接",
            "protocol": "中国1号",
            "test_steps": "双向电路同时出局和入局，观察同抢处理、双占与资源释放。",
        }
        result = map_case(case, matrix)
        assert result["signaling"] == ["sig.double_grab.bidirectional"]
        assert "release_circuit" in result["observations"]

    def test_routing_number_manipulation_is_mapped(self, matrix):
        case = {
            "case_id": "TC-MATRIX-ROUTE",
            "caller_interface": "FXS模拟用户",
            "callee_interface": "SIP中继",
            "trunk_direction": "出局",
            "protocol": "SIP",
            "test_steps": "设置删除主叫前缀2位，设置被叫后缀添加号码，保存后呼叫并核对路由局向。",
        }
        result = map_case(case, matrix)
        assert result["routing"] == [
            "route.prefix.select",
            "route.number.delete_prefix",
            "route.number.add_suffix",
        ]
        assert result["needs_split"] is True

    def test_selection_must_match_detected_matrix(self, matrix, ip_call):
        assert validate_matrix_selection(
            {"path_id": "local.ip_ip", "flow_ids": ["normal.caller_hangup"]},
            ip_call,
            matrix,
        ) == []
        errors = validate_matrix_selection(
            {"path_id": "trunk.fxs_digital.outbound", "flow_ids": ["normal.caller_hangup"]},
            ip_call,
            matrix,
        )
        assert any("matrix_mismatch" in error for error in errors)


@pytest.mark.unit
class TestCoverage:
    def test_coverage_reports_missing_cells(self, matrix, ip_call):
        report = build_coverage([ip_call], matrix)
        summary = report["summary"]
        assert summary["cases"] == 1
        assert summary["call_cells_expected"] == 211
        assert summary["call_cells_covered"] == 2
        assert summary["call_coverage"] == round(2 / 211, 4)
        assert report["missing_call_cells"]
        assert report["missing_signaling"]
        assert report["missing_routing"]

    def test_atomic_gap_cases_close_signaling_coverage(self, matrix):
        root = Path(__file__).resolve().parents[2]
        pbx = json.loads((root / "testcase_template/cases_PBX.json").read_text(encoding="utf-8"))
        atomic = json.loads((root / "testcase_template/cases_scenario_matrix_atomic.json").read_text(encoding="utf-8"))
        report = build_coverage(pbx + atomic, matrix)
        assert report["summary"]["cases"] == 169
        assert report["summary"]["signaling_covered"] == 9
        assert report["missing_signaling"] == []
        by_id = {item["case_id"]: item for item in report["mappings"]}
        assert by_id["TC-PBXTRK-101"]["signaling"] == ["sig.digital.inbound"]
        assert by_id["TC-PBXTRK-102"]["signaling"] == ["sig.double_grab.bidirectional"]
