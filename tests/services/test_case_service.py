"""用例数据服务单元测试（M10）

case_service 中的函数由 case_crud.py 原函数逐字迁移（仅把 ValidationError 换成 FieldError），
case_import_export.py 中的同名副本已删除。这里覆盖迁移后的行为与路由侧的适配。
"""

from datetime import datetime
from types import SimpleNamespace

import pytest

from app.models.test_case import CaseStatus, Module, Priority, YesNo
from app.services.case_service import (
    ENUM_FIELDS,
    FieldError,
    case_to_dict,
    convert_update_enums,
    prepare_case_data,
    validate_case_fields,
)

pytestmark = pytest.mark.unit

VALID = {
    "case_id": "TC-CALL-001",
    "case_name": "n",
    "module": "基本呼叫",
    "priority": "P1",
    "case_type": "功能测试",
    "device_model": "全系列",
    "caller_interface": "FXS模拟用户",
    "callee_interface": "FXS模拟用户",
    "protocol": "SIP",
    "access_mode": "SIP终端注册",
    "status": "草稿",
}


def test_enum_fields_cover_14_fields():
    assert len(ENUM_FIELDS) == 14
    assert ENUM_FIELDS["status"] is CaseStatus


def test_valid_case_has_no_errors():
    assert validate_case_fields(dict(VALID)) == []


@pytest.mark.parametrize(
    "patch, field, fragment",
    [
        ({"case_id": "CALL-1"}, "case_id", "格式错误"),
        ({"case_name": ""}, "case_name", "必填字段"),
        ({"module": "不存在"}, "module", "无效值"),
        ({"create_date": "2026/01/01"}, "create_date", "日期格式错误"),
        ({"timeout_sec": "abc"}, "timeout_sec", "必须为数字"),
        ({"retry_count": "x"}, "retry_count", "必须为数字"),
        ({"exception_scenarios": "x"}, "exception_scenarios", "必须为数组"),
        ({"exception_scenarios": ["x"]}, "exception_scenarios", "必须为对象"),
        ({"exception_scenarios": [{"scenario": "a"}]}, "exception_scenarios", "缺少 'expected_result'"),
    ],
)
def test_validation_errors(patch, field, fragment):
    errors = validate_case_fields({**VALID, **patch})
    assert all(isinstance(e, FieldError) for e in errors)
    assert any(e.field == field and fragment in e.message for e in errors), errors


def test_prepare_case_data_converts_and_filters():
    data = prepare_case_data({
        **VALID,
        "board_type": "",
        "is_concurrent": "否",
        "dtmf_mode": "不存在",
        "timeout_sec": "30",
        "retry_count": "",
        "created_at": "2026-11-23",
        "updated_at": "2026-11-23 10:00:00",
        "creator": "模板扩展字段",
    })
    assert data["module"] is Module.BASIC_CALL
    assert data["priority"] is Priority.P1
    assert data["is_concurrent"] is YesNo.NO
    assert data["board_type"] is None
    assert data["dtmf_mode"] is None  # 无效枚举置 None
    assert data["timeout_sec"] == 30
    assert data["retry_count"] is None
    assert data["created_at"] == datetime(2026, 11, 23)
    assert data["updated_at"] == datetime(2026, 11, 23, 10, 0, 0)
    assert "creator" not in data


def test_convert_update_enums_keeps_invalid_values():
    data = {"module": "基本呼叫", "status": "不存在", "case_name": "x", "priority": None}
    convert_update_enums(data)
    assert data == {"module": Module.BASIC_CALL, "status": "不存在", "case_name": "x", "priority": None}


def test_case_to_dict_serializes_enums():
    case = SimpleNamespace(
        **{k: None for k in [
            "id", "case_id", "case_name", "sub_function", "req_product_id", "req_test_id", "case_type",
            "device_model", "board_type", "caller_interface", "callee_interface", "trunk_direction",
            "protocol", "access_mode", "dtmf_mode", "caller_number", "callee_number",
            "caller_device_id", "callee_device_id", "precondition",
            "test_steps", "expected_result", "verify_points", "verify_method", "timeout_sec", "retry_count",
            "need_capture", "designer", "create_date", "update_date", "remark", "exception_scenarios",
            "scenario_id", "scenario_version", "spec_review_status",
            "created_at", "updated_at",
        ]},
        module=Module.BASIC_CALL,
        priority=Priority.P1,
        status="草稿",
        is_concurrent=YesNo.YES,
    )
    d = case_to_dict(case)
    assert d["module"] == "基本呼叫" and d["priority"] == "P1"
    assert d["status"] == "草稿" and d["is_concurrent"] == "是"


def test_routers_use_service():
    from app.api.routers import case_crud, case_import_export

    assert case_crud._prepare_create_data is prepare_case_data
    assert case_crud._case_to_response is case_to_dict
    assert case_import_export._prepare_create_data is prepare_case_data
    assert not hasattr(case_import_export, "_validate_case_fields")  # 死代码已删除

    errors = case_crud._validate_case_fields({**VALID, "case_id": "bad"})
    assert errors[0].model_dump() == {"row": None, "field": "case_id", "message": errors[0].message}


def test_prepare_case_data_turns_empty_numeric_columns_into_none():
    """导出模板的空数值列（scenario_version=''）不能原样绑定到 INTEGER。"""
    data = prepare_case_data({"case_id": "TC-X-001", "scenario_version": "", "timeout": ""})
    assert data["scenario_version"] is None
    assert data["timeout"] is None
    data = prepare_case_data({"case_id": "TC-X-001", "scenario_version": "3"})
    assert data["scenario_version"] == 3
