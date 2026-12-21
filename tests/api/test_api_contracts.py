"""HTTP 契约回归：错误 envelope、鉴权响应与 OpenAPI 声明。"""

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from app.api import device_api, report_api, test_api
from app.api.deps import get_repos
from app.api.exceptions import register_exception_handlers
from app.main import AuthMiddleware, app
from app.models.device import DeviceStatus
from app.models.test_case import Module
from app.models.test_execution import ExecutionStatus, TriggerType
from app.models.test_result import ResultStatus
from app.security import auth

pytestmark = pytest.mark.unit


@pytest.fixture
def contract_client():
    test_app = FastAPI()
    register_exception_handlers(test_app)
    test_app.include_router(device_api.router)
    test_app.include_router(test_api.router)
    test_app.include_router(report_api.router)

    repos = MagicMock()
    repos.device.list = AsyncMock(return_value=([], 0))
    repos.test_execution.search = AsyncMock(return_value=([], 0))
    repos.test_execution.list = AsyncMock(return_value=([], 0))
    repos.test_execution.list_by_date_range = AsyncMock(return_value=([], 0))
    repos.test_execution.get = AsyncMock(
        return_value=SimpleNamespace(
            id=1,
            batch_id="B-1",
            status=ExecutionStatus.FAILED,
            trigger_type=TriggerType.MANUAL,
            triggered_by="tester",
            created_at=datetime.now(timezone.utc),
            plan_id=None,
            total_cases=1,
            passed_count=0,
            failed_count=1,
            error_count=0,
            skipped_count=0,
            duration=1.0,
            start_time=None,
            end_time=None,
        )
    )
    repos.test_result.list_by_execution_with_case = AsyncMock(return_value=[])
    repos.test_result.list_by_execution_paginated_with_case = AsyncMock(return_value=([], 0))
    repos.test_result.summary_by_execution = AsyncMock(
        return_value={
            "total": 0,
            "status_counts": {
                "passed": 0,
                "failed": 0,
                "error": 0,
                "skipped": 0,
                "inconclusive": 0,
                "timeout": 0,
            },
            "test_case_count": 0,
            "module_counts": [],
        }
    )
    test_app.dependency_overrides[get_repos] = lambda: repos

    with TestClient(test_app) as client:
        yield client, repos


@pytest.mark.parametrize(
    "path, valid_values",
    [
        ("/api/device/list", [status.value for status in DeviceStatus]),
        ("/api/test/list", [status.value for status in ExecutionStatus]),
        ("/api/report/history", [status.value for status in ExecutionStatus]),
        ("/api/test/results/1", [status.value for status in ResultStatus]),
        ("/api/report/results/1", [status.value for status in ResultStatus]),
    ],
)
def test_invalid_status_returns_400_envelope_with_valid_values(
    contract_client, path, valid_values
):
    client, _ = contract_client

    response = client.get(path, params={"status": "not-a-status"})

    assert response.status_code == 400
    body = response.json()
    assert set(body) == {"code", "message", "data"}
    assert body["code"] == 400
    assert body["data"] is None
    assert "Invalid status: not-a-status" in body["message"]
    assert "Valid values:" in body["message"]
    for value in valid_values:
        assert value in body["message"]


def test_test_results_endpoint_honors_pagination_and_status(contract_client):
    client, repos = contract_client

    response = client.get(
        "/api/test/results/1", params={"page": 2, "page_size": 5, "status": "passed"}
    )

    assert response.status_code == 200
    assert response.json()["data"] == {
        "items": [],
        "total": 0,
        "page": 2,
        "page_size": 5,
    }
    repos.test_result.list_by_execution_paginated_with_case.assert_awaited_once_with(
        execution_id=1, page=2, page_size=5, status=ResultStatus.PASSED
    )


def _request(auth_header=None):
    headers = []
    if auth_header is not None:
        headers.append((b"authorization", auth_header.encode("ascii")))
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/api/device/list",
            "headers": headers,
            "query_string": b"",
            "scheme": "http",
            "server": ("test", 80),
        }
    )


@pytest.mark.parametrize(
    "auth_header, decode_error, expected_status, expected_message",
    [
        (None, None, 401, "Missing or invalid Authorization header"),
        ("Basic abc", None, 401, "Missing or invalid Authorization header"),
        ("Bearer ", None, 401, "Empty token"),
        (
            "Bearer invalid",
            auth.InvalidTokenError("expired"),
            401,
            "Token invalid or expired",
        ),
        ("Bearer invalid", auth.AuthError("missing secret"), 503, "Authentication service unavailable"),
        ("Bearer invalid", RuntimeError("unexpected"), 401, "Authentication failed"),
    ],
)
async def test_auth_errors_use_unified_envelope(
    monkeypatch, auth_header, decode_error, expected_status, expected_message
):
    monkeypatch.setattr(auth, "is_auth_enabled", lambda: True)
    decode = MagicMock(side_effect=decode_error) if decode_error else MagicMock()
    monkeypatch.setattr(auth, "decode_token", decode)
    middleware = AuthMiddleware(app=MagicMock())

    response = await middleware.dispatch(_request(auth_header), AsyncMock())

    assert response.status_code == expected_status
    assert json.loads(response.body) == {
        "code": expected_status,
        "message": expected_message,
        "data": None,
    }
    if expected_status == 401:
        assert response.headers["WWW-Authenticate"] == "Bearer"


async def test_auth_valid_token_still_passes_through(monkeypatch):
    claims = {"sub": "tester"}
    monkeypatch.setattr(auth, "is_auth_enabled", lambda: True)
    monkeypatch.setattr(auth, "decode_token", MagicMock(return_value=claims))
    sentinel = object()
    call_next = AsyncMock(return_value=sentinel)
    request = _request("Bearer valid")

    response = await AuthMiddleware(app=MagicMock()).dispatch(request, call_next)

    assert response is sentinel
    assert request.state.user == claims
    call_next.assert_awaited_once_with(request)


def test_openapi_declares_bearer_security_scheme():
    schema = app.openapi()

    assert schema["components"]["securitySchemes"]["BearerAuth"] == {
        "type": "http",
        "scheme": "bearer",
        "bearerFormat": "JWT",
    }


def test_openapi_test_results_declares_pagination_and_status_parameters():
    operation = app.openapi()["paths"]["/api/test/results/{execution_id}"]["get"]
    parameters = {parameter["name"]: parameter for parameter in operation["parameters"]}

    assert {"page", "page_size", "status"} <= set(parameters)
    assert parameters["page"]["schema"]["minimum"] == 1
    assert parameters["page_size"]["schema"]["minimum"] == 1
    assert parameters["page_size"]["schema"]["maximum"] == 100


def test_openapi_declares_server_side_result_filters_and_summary():
    paths = app.openapi()["paths"]
    operation = paths["/api/test/results/{execution_id}"]["get"]
    parameters = {parameter["name"] for parameter in operation["parameters"]}
    assert {"page", "page_size", "status", "case_id", "test_case_id", "keyword", "module"} <= parameters

    report_operation = paths["/api/report/results/{execution_id}"]["get"]
    report_parameters = {parameter["name"] for parameter in report_operation["parameters"]}
    assert {"page", "page_size", "status", "domain", "case_id", "test_case_id", "keyword", "module"} <= report_parameters

    assert "/api/test/results/{execution_id}/summary" in paths
    assert "/api/report/results/{execution_id}/summary" in paths

    detail_operation = paths["/api/report/detail/{execution_id}"]["get"]
    detail_parameters = {parameter["name"]: parameter for parameter in detail_operation["parameters"]}
    assert "include_results" in detail_parameters
    assert detail_parameters["include_results"]["schema"]["default"] is True

    test_detail_operation = paths["/api/test/detail/{execution_id}"]["get"]
    test_detail_parameters = {
        parameter["name"]: parameter for parameter in test_detail_operation["parameters"]
    }
    assert test_detail_parameters["include_results"]["schema"]["default"] is True


def test_test_results_endpoint_forwards_server_side_filters(contract_client):
    client, repos = contract_client

    response = client.get(
        "/api/test/results/1",
        params={
            "page": 2,
            "page_size": 10,
            "status": "failed",
            "case_id": "TC-CALL-001",
            "test_case_id": 7,
            "keyword": "call",
            "module": "基本呼叫",
        },
    )

    assert response.status_code == 200
    repos.test_result.list_by_execution_paginated_with_case.assert_awaited_once_with(
        execution_id=1,
        page=2,
        page_size=10,
        status=ResultStatus.FAILED,
        case_id="TC-CALL-001",
        test_case_id=7,
        keyword="call",
        module=Module.BASIC_CALL,
    )


def test_results_summary_endpoints_return_aggregate_shape(contract_client):
    client, repos = contract_client

    for path in ("/api/test/results/1/summary", "/api/report/results/1/summary"):
        response = client.get(path)
        assert response.status_code == 200
        data = response.json()["data"]
        assert set(data) == {
            "execution_id",
            "total",
            "status_counts",
            "test_case_count",
            "module_counts",
        }
        assert data["execution_id"] == 1
        assert data["total"] == 0
        assert data["status_counts"]["inconclusive"] == 0
    assert repos.test_result.summary_by_execution.await_count == 2


def test_report_detail_include_results_false_skips_full_result_list(contract_client):
    client, repos = contract_client

    response = client.get("/api/report/detail/1", params={"include_results": "false"})

    assert response.status_code == 200
    repos.test_result.list_by_execution_with_case.assert_not_awaited()
    repos.test_result.summary_by_execution.assert_awaited_once_with(1)
    assert response.json()["data"]["results"] == []


def test_execution_detail_include_results_false_skips_full_result_list(contract_client):
    client, repos = contract_client

    response = client.get("/api/test/detail/1", params={"include_results": "false"})

    assert response.status_code == 200
    repos.test_result.list_by_execution_with_case.assert_not_awaited()
    assert response.json()["data"]["results"] == []
    assert response.json()["data"]["execution"]["batch_id"] == "B-1"


# ---------------------------------------------------------------------------
# F-08 typed API envelope pilot
# ---------------------------------------------------------------------------

PILOT_OPENAPI_MODELS = {
    "/api/test/results/{execution_id}": "TestResultPageData",
    "/api/test/results/{execution_id}/summary": "ExecutionResultsSummaryData",
    "/api/report/results/{execution_id}": "TestResultPageData",
    "/api/report/results/{execution_id}/summary": "ExecutionResultsSummaryData",
    "/api/report/detail/{execution_id}": "ReportDetail",
    "/api/report/summary/{execution_id}": "ReportSummary",
}


def test_pilot_typed_envelope_openapi_contracts():
    schema = app.openapi()
    components = schema["components"]["schemas"]

    for path, model_name in PILOT_OPENAPI_MODELS.items():
        operation = schema["paths"][path]["get"]
        wrapper_ref = operation["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
        wrapper_name = wrapper_ref.rsplit("/", 1)[-1]
        assert wrapper_name == f"ApiResponse_{model_name}_"
        data_schema = components[wrapper_name]["properties"]["data"]
        refs = [item["$ref"] for item in data_schema.get("anyOf", []) if "$ref" in item]
        assert refs == [f"#/components/schemas/{model_name}"]
        assert components[model_name]["properties"]


def test_pilot_typed_envelopes_keep_runtime_json_shape(contract_client):
    client, _ = contract_client

    for path in (
        "/api/test/results/1",
        "/api/test/results/1/summary",
        "/api/report/results/1",
        "/api/report/results/1/summary",
        "/api/report/detail/1",
        "/api/report/summary/1",
    ):
        response = client.get(path)
        assert response.status_code == 200, path
        body = response.json()
        assert set(body) == {"success", "message", "data"}, path
        assert body["success"] is True, path
        assert body["message"] == "ok", path
