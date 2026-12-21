"""F-08 typed API envelope pilot contracts.

覆盖：
- OpenAPI 200 响应必须引用泛型 envelope（ApiResponse_<Model>_）且 data 指向具体模型，
  不再是 untyped Any/AdditionalProperties。
- 运行时 JSON 保持 {success, message, data}、message 默认 "ok"、data 缺省 None。
- 泛型 envelope 支持 dict/list/None 以及旧式未参数化 ApiResponse(...) 构造。
"""

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import report_api, test_api
from app.api.deps import get_repos
from app.api.routers import case_dropdowns
from app.api.schemas import (
    ApiResponse,
    CaseDropdownsData,
    ExecutionResultsSummaryData,
)
from app.api.schemas import (
    TestResultResponse as ResultSchema,
)
from app.main import app as main_app
from app.models.test_case import Module
from app.models.test_execution import ExecutionStatus, TriggerType
from app.models.test_result import ResultStatus

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 15, 6, 0, 0, tzinfo=timezone.utc)

PILOT_ENDPOINTS = {
    "/api/case/dropdowns": "CaseDropdownsData",
    "/api/test/results/{execution_id}": "TestResultPageData",
    "/api/test/results/{execution_id}/summary": "ExecutionResultsSummaryData",
    "/api/report/results/{execution_id}": "TestResultPageData",
    "/api/report/results/{execution_id}/summary": "ExecutionResultsSummaryData",
    "/api/report/detail/{execution_id}": "ReportDetail",
    "/api/report/summary/{execution_id}": "ReportSummary",
}


def _execution():
    return SimpleNamespace(
        id=1,
        batch_id="B-1",
        status=ExecutionStatus.FAILED,
        trigger_type=TriggerType.MANUAL,
        triggered_by="tester",
        created_at=NOW,
        plan_id=None,
        total_cases=3,
        passed_count=1,
        failed_count=1,
        error_count=0,
        skipped_count=1,
        duration=1.5,
        start_time=None,
        end_time=None,
    )


def _result():
    return SimpleNamespace(
        id=11,
        execution_id=1,
        test_case_id=21,
        status=ResultStatus.PASSED,
        step_name="step 1",
        duration=0.1,
        error_message=None,
        screenshot_path=None,
        step_index=1,
        actual_result="ok",
        start_time=None,
        end_time=None,
        created_at=NOW,
        test_case=SimpleNamespace(
            case_id="TC-1",
            case_name="case 1",
            module=Module.BASIC_CALL,
            domain=None,
        ),
    )


def _summary_payload():
    return {
        "total": 3,
        "status_counts": {
            "passed": 1,
            "failed": 1,
            "error": 0,
            "skipped": 1,
            "inconclusive": 0,
            "timeout": 0,
        },
        "test_case_count": 2,
        "module_counts": [
            {
                "module": "基本呼叫",
                "total": 3,
                "passed": 1,
                "failed": 1,
                "error": 0,
                "skipped": 1,
                "inconclusive": 0,
                "timeout": 0,
            }
        ],
    }


@pytest.fixture
def pilot_client():
    pilot_app = FastAPI()
    pilot_app.include_router(case_dropdowns.router, prefix="/api/case")
    pilot_app.include_router(test_api.router)
    pilot_app.include_router(report_api.router)

    repos = MagicMock()
    repos.test_execution.get = AsyncMock(return_value=_execution())
    repos.test_result.list_by_execution_with_case = AsyncMock(return_value=[_result()])
    repos.test_result.list_by_execution_paginated_with_case = AsyncMock(
        return_value=([_result()], 1)
    )
    repos.test_result.summary_by_execution = AsyncMock(return_value=_summary_payload())
    pilot_app.dependency_overrides[get_repos] = lambda: repos

    with TestClient(pilot_app) as client:
        yield client


def _ref_name(ref: str) -> str:
    return ref.rsplit("/", 1)[-1]


def test_pilot_openapi_exposes_typed_data_models():
    schema = main_app.openapi()
    components = schema["components"]["schemas"]

    for path, model_name in PILOT_ENDPOINTS.items():
        operation = schema["paths"][path]["get"]
        response_schema = operation["responses"]["200"]["content"]["application/json"]["schema"]
        wrapper_ref = response_schema["$ref"]
        assert _ref_name(wrapper_ref) == f"ApiResponse_{model_name}_", path

        wrapper = components[_ref_name(wrapper_ref)]
        data_schema = wrapper["properties"]["data"]
        data_refs = [item["$ref"] for item in data_schema.get("anyOf", []) if "$ref" in item]
        assert data_refs == [f"#/components/schemas/{model_name}"], path

        data_model = components[model_name]
        assert data_model.get("type") == "object"
        assert data_model.get("properties"), path
        # data 不能再退化为空 Any / 任意对象
        assert data_schema != {}
        assert "additionalProperties" not in data_schema

    dropdown_schema = components["CaseDropdownsData"]
    assert set(dropdown_schema["properties"]) == {"groups"}
    group_ref = dropdown_schema["properties"]["groups"]["items"]["$ref"]
    assert _ref_name(group_ref) == "DropdownGroup"
    assert set(components["DropdownGroup"]["properties"]) == {"key", "label", "options"}

    page_schema = components["TestResultPageData"]
    assert set(page_schema["properties"]) == {"items", "total", "page", "page_size"}
    item_ref = page_schema["properties"]["items"]["items"]["$ref"]
    assert _ref_name(item_ref) == "TestResultResponse"

    summary_schema = components["ExecutionResultsSummaryData"]
    assert set(summary_schema["properties"]) == {
        "execution_id",
        "total",
        "status_counts",
        "test_case_count",
        "module_counts",
    }
    status_ref = summary_schema["properties"]["status_counts"]["$ref"]
    assert _ref_name(status_ref) == "ResultStatusCounts"
    assert set(components["ResultStatusCounts"]["properties"]) >= {
        "passed",
        "failed",
        "error",
        "skipped",
        "inconclusive",
        "timeout",
    }
    module_ref = summary_schema["properties"]["module_counts"]["items"]["$ref"]
    assert _ref_name(module_ref) == "ModuleResultCounts"
    assert set(components["ModuleResultCounts"]["properties"]) >= {
        "module",
        "total",
        "passed",
        "failed",
        "error",
        "skipped",
        "inconclusive",
        "timeout",
    }


def test_generic_envelope_supports_dict_list_none_and_legacy_construction():
    legacy = ApiResponse(success=True, data={"k": 1})
    assert (legacy.success, legacy.message, legacy.data) == (True, "ok", {"k": 1})

    list_envelope = ApiResponse(success=True, data=[1, 2])
    assert list_envelope.data == [1, 2]

    empty = ApiResponse(success=True)
    assert (empty.success, empty.message, empty.data) == (True, "ok", None)

    typed = ApiResponse[CaseDropdownsData](
        success=True,
        data={"groups": [{"key": "priority", "label": "优先级", "options": ["P0"]}]},
    )
    assert isinstance(typed.data, CaseDropdownsData)
    assert typed.data.groups[0].key == "priority"
    assert typed.model_dump()["data"]["groups"][0]["options"] == ["P0"]

    typed_list = ApiResponse[list[str]](success=True, data=["a", "b"])
    assert typed_list.data == ["a", "b"]


def test_summary_models_preserve_extra_fields():
    model = ExecutionResultsSummaryData.model_validate(
        {
            "execution_id": 1,
            "total": 2,
            "status_counts": {"passed": 2, "cancelled": 1},
            "test_case_count": 1,
            "module_counts": [{"module": "基本呼叫", "total": 2, "extra_metric": 9}],
            "future_field": "kept",
        }
    )
    dumped = model.model_dump()
    assert dumped["status_counts"]["cancelled"] == 1
    assert dumped["module_counts"][0]["extra_metric"] == 9
    assert dumped["future_field"] == "kept"


def test_dropdowns_runtime_json_unchanged(pilot_client):
    response = pilot_client.get("/api/case/dropdowns")

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"success", "message", "data"}
    assert body["success"] is True
    assert body["message"] == "ok"
    groups = body["data"]["groups"]
    assert len(groups) == 13
    by_key = {group["key"]: group for group in groups}
    assert set(by_key["verify_method"]) == {"key", "label", "options"}
    assert by_key["verify_method"]["label"] == "验证方式"
    assert len(by_key["verify_method"]["options"]) == 10


def test_test_results_runtime_json_unchanged(pilot_client):
    response = pilot_client.get("/api/test/results/1", params={"page": 2, "page_size": 5})

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"success", "message", "data"}
    assert body["success"] is True
    assert body["message"] == "ok"
    expected_item = json.loads(ResultSchema.from_result(_result()).model_dump_json())
    assert body["data"] == {
        "items": [expected_item],
        "total": 1,
        "page": 2,
        "page_size": 5,
    }


def test_report_results_runtime_json_unchanged(pilot_client):
    response = pilot_client.get("/api/report/results/1", params={"page": 1, "page_size": 20})

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"success", "message", "data"}
    assert body["success"] is True
    assert body["message"] == "ok"
    expected_item = json.loads(ResultSchema.from_result(_result()).model_dump_json())
    assert body["data"] == {
        "items": [expected_item],
        "total": 1,
        "page": 1,
        "page_size": 20,
    }


@pytest.mark.parametrize(
    "path",
    ["/api/test/results/1/summary", "/api/report/results/1/summary"],
)
def test_results_summary_runtime_json_unchanged(pilot_client, path):
    response = pilot_client.get(path)

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"success", "message", "data"}
    assert body["success"] is True
    assert body["message"] == "ok"
    assert body["data"] == {"execution_id": 1, **_summary_payload()}


def test_report_summary_runtime_json_unchanged(pilot_client):
    response = pilot_client.get("/api/report/summary/1")

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"success", "message", "data"}
    assert body["success"] is True
    assert body["message"] == "ok"
    assert body["data"] == {
        "execution_id": 1,
        "batch_id": "B-1",
        "status": "failed",
        "total_cases": 3,
        "passed": 1,
        "failed": 1,
        "errors": 0,
        "skipped": 1,
        "pass_rate": 50.0,
        "duration": None,
        "start_time": None,
        "end_time": None,
    }


def test_report_detail_runtime_json_unchanged(pilot_client):
    response = pilot_client.get("/api/report/detail/1", params={"include_results": "false"})

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"success", "message", "data"}
    assert body["success"] is True
    assert body["message"] == "ok"
    assert body["data"] == {
        "summary": {
            "execution_id": 1,
            "batch_id": "B-1",
            "status": "failed",
            "total_cases": 3,
            "passed": 1,
            "failed": 1,
            "errors": 0,
            "skipped": 1,
            "pass_rate": 50.0,
            "duration": 1.5,
            "start_time": None,
            "end_time": None,
        },
        "results": [],
        "domain_stats": [
            {
                "domain": "基本呼叫",
                "total": 3,
                "passed": 1,
                "failed": 1,
                "errors": 0,
                "skipped": 1,
                "pass_rate": 50.0,
            }
        ],
        "trend": [],
    }

    with_results = pilot_client.get("/api/report/detail/1")
    assert with_results.status_code == 200
    result_items = with_results.json()["data"]["results"]
    assert result_items == [json.loads(ResultSchema.from_result(_result()).model_dump_json())]
