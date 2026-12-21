"""case-spec-v2 导入导出 API 回归（内存 repository，不触真机/数据库）。"""

import copy
import io
import json
from unittest.mock import AsyncMock, MagicMock

import openpyxl
import pytest
from fastapi import HTTPException

from app.api.routers import case_import_export
from app.models.test_case import TestCase as CaseModel
from app.services.case_spec_service import compile_spec
from app.services.testcase_io import FIELD_KEYS, SAMPLE_CASES, SPEC_FIELD_KEYS, export_excel

pytestmark = pytest.mark.unit


def _spec_case():
    case = copy.deepcopy(SAMPLE_CASES[0])
    case.update({
        "case_id": "TC-CALL-901",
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


def _repos(items=None):
    repos = MagicMock()
    repos.device = MagicMock()
    repos.device.list = AsyncMock(return_value=([], 0))
    repos.test_case.get_by_case_id_str = AsyncMock(return_value=None)
    repos.test_case.create = AsyncMock()
    repos.test_case.update = AsyncMock()
    repos.test_case.list_with_filters = AsyncMock(return_value=(items or [], len(items or [])))
    repos.session.commit = AsyncMock()
    return repos


def _model(case):
    values = {key: value for key, value in case.items() if key in CaseModel.__table__.columns}
    values["steps"] = case["case_spec"]
    values["id"] = 1
    return CaseModel(**values)


async def _response_bytes(response):
    chunks = []
    async for chunk in response.body_iterator:
        chunks.append(chunk.encode() if isinstance(chunk, str) else chunk)
    return b"".join(chunks)


async def test_json_import_persists_validated_compiled_spec():
    repos = _repos()
    resp = await case_import_export._import_json(
        json.dumps([_spec_case()]).encode(), 0, repos,
    )

    assert resp.success is True
    assert resp.data["success_count"] == 1
    kwargs = repos.test_case.create.await_args.kwargs
    assert kwargs["steps"]["format"] == "case-spec-v2"
    assert kwargs["steps"]["compiled"]["steps"]
    assert kwargs["scenario_id"] == "call.ip_to_ip"
    assert kwargs["spec_review_status"] == "ai_draft"
    assert "case_spec" not in kwargs
    repos.session.commit.assert_awaited_once()


async def test_metadata_only_json_is_rejected_before_write():
    case = copy.deepcopy(SAMPLE_CASES[0])
    case["scenario_id"] = "call.ip_to_ip"
    repos = _repos()

    resp = await case_import_export._import_json(json.dumps([case]).encode(), 0, repos)

    assert resp.success is False
    assert any("case_spec_missing" in error["message"] for error in resp.data["errors"])
    repos.test_case.create.assert_not_awaited()
    repos.test_case.update.assert_not_awaited()
    repos.session.commit.assert_not_awaited()


async def test_excel_metadata_only_is_rejected_before_write(tmp_path):
    case = copy.deepcopy(SAMPLE_CASES[0])
    case["scenario_id"] = "call.ip_to_ip"
    path = tmp_path / "metadata-only.xlsx"
    export_excel([case], path, include_spec=True)
    repos = _repos()

    resp = await case_import_export._import_excel(path.read_bytes(), 0, repos)

    assert resp.success is False
    assert any("case_spec_missing" in error["message"] for error in resp.data["errors"])
    repos.test_case.create.assert_not_awaited()
    repos.session.commit.assert_not_awaited()


async def test_export_json_spec_columns_are_opt_in():
    item = _model(_spec_case())
    repos = _repos([item])

    legacy = await case_import_export.export_cases(
        keyword=None, module=None, priority=None, status=None, case_type=None,
        device_model=None, protocol=None, scenario_id=None, spec_review_status=None,
        include_spec=False, format="json", repos=repos,
    )
    extended = await case_import_export.export_cases(
        keyword=None, module=None, priority=None, status=None, case_type=None,
        device_model=None, protocol=None, scenario_id=None, spec_review_status=None,
        include_spec=True, format="json", repos=repos,
    )

    legacy_rows = json.loads(await _response_bytes(legacy))
    extended_rows = json.loads(await _response_bytes(extended))
    assert list(legacy_rows[0]) == FIELD_KEYS
    assert list(extended_rows[0]) == FIELD_KEYS + SPEC_FIELD_KEYS
    assert extended_rows[0]["case_spec"]["compiled"]["steps"]
    assert extended_rows[0]["scenario_id"] == "call.ip_to_ip"


async def test_export_excel_appends_spec_columns_after_legacy_fields():
    item = _model(_spec_case())
    repos = _repos([item])
    response = await case_import_export.export_cases(
        keyword=None, module=None, priority=None, status=None, case_type=None,
        device_model=None, protocol=None, scenario_id=None, spec_review_status=None,
        include_spec=True, format="excel", repos=repos,
    )

    wb = openpyxl.load_workbook(io.BytesIO(await _response_bytes(response)), read_only=True)
    try:
        headers = list(next(wb["测试用例"].iter_rows(min_row=1, max_row=1, values_only=True)))
    finally:
        wb.close()
    assert headers[-4:] == ["场景ID", "场景版本", "Spec评审状态", "case-spec JSON"]
    assert headers[:-4] == [
        "用例ID", "用例名称", "所属模块", "子功能", "产品需求ID", "测试需求ID", "优先级",
        "用例类型", "被测设备型号", "被测单板", "主叫接口类型", "被叫接口类型", "中继方向",
        "协议类型", "接入方式", "DTMF模式", "主叫号码", "被叫号码", "主叫设备", "被叫设备",
        "前置条件", "测试步骤", "预期结果", "验证点", "验证方式", "超时时间(秒)", "重试次数",
        "是否并发", "关联抓包", "用例状态", "设计者", "创建日期", "最后修改", "备注",
    ]


async def test_export_rejects_unknown_format():
    repos = _repos()
    with pytest.raises(HTTPException) as exc:
        await case_import_export.export_cases(
            keyword=None, module=None, priority=None, status=None, case_type=None,
            device_model=None, protocol=None, scenario_id=None, spec_review_status=None,
            include_spec=False, format="csv", repos=repos,
        )
    assert exc.value.status_code == 400
    repos.test_case.list_with_filters.assert_not_awaited()
