"""F-08 typed API 收尾契约：全量 OpenAPI typed 断言 + 关键端点运行时 JSON 兼容。"""

from __future__ import annotations

import copy
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.encoders import jsonable_encoder
from fastapi.testclient import TestClient

from app.api import device_api, report_api, scenario_matrix_api, test_api
from app.api.deps import get_repos
from app.api.routers import case_crud, case_flow, case_import_export, case_spec
from app.main import app as main_app
from app.models.device import DeviceStatus, DeviceType
from app.models.test_case import (
    CaseStatus,
    CaseType,
    InterfaceType,
    Module,
    ProtocolType,
    TestCase,
)
from app.models.test_execution import ExecutionStatus, TriggerType
from app.models.test_result import ResultStatus
from app.security.deps import get_current_user
from app.services import device_access, flow_service
from app.services.case_service import case_to_dict
from app.services.execution_service import (
    ExecutionControlResult,
    SubmittedExecution,
)
from app.services.flow_graph import parse_text
from app.services.testcase_io import SAMPLE_CASES

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 15, 6, 0, 0, tzinfo=timezone.utc)

MIGRATED_ENDPOINTS = {
    # test_api (10)
    ("post", "/api/test/run"),
    ("get", "/api/test/list"),
    ("get", "/api/test/detail/{execution_id}"),
    ("post", "/api/test/stop/{batch_id}"),
    ("post", "/api/test/pause/{batch_id}"),
    ("post", "/api/test/resume/{batch_id}"),
    ("post", "/api/test/retry/{batch_id}"),
    ("delete", "/api/test/delete/{batch_id}"),
    ("post", "/api/test/sipp/run"),
    ("post", "/api/test/sipp/stop/{scenario_id}"),
    # case_crud (8)
    ("get", "/api/case/list"),
    ("get", "/api/case/detail/{case_id}"),
    ("get", "/api/case/by-case-id/{case_id}"),
    ("post", "/api/case/create"),
    ("put", "/api/case/update/{case_id}"),
    ("delete", "/api/case/delete/{case_id}"),
    ("post", "/api/case/batch-status"),
    ("post", "/api/case/auto-fill-numbers"),
    # case_import_export (2)
    ("post", "/api/case/import"),
    ("post", "/api/case/validate"),
    # case_spec (7)
    ("get", "/api/case/plan/templates"),
    ("post", "/api/case/{case_id}/plan"),
    ("post", "/api/case/{case_id}/plan/apply"),
    ("post", "/api/case/{case_id}/plan/approve"),
    ("post", "/api/case/{case_id}/spec/apply"),
    ("get", "/api/case/{case_id}/spec"),
    ("post", "/api/case/{case_id}/spec/preview"),
    # case_flow (13)
    ("get", "/api/case/{case_id}/flow"),
    ("put", "/api/case/{case_id}/flow"),
    ("post", "/api/case/{case_id}/flow/derive"),
    ("post", "/api/case/{case_id}/flow/derive-assertions"),
    ("post", "/api/case/{case_id}/flow/validate"),
    ("post", "/api/case/{case_id}/flow/preview"),
    ("post", "/api/case/{case_id}/flow/sync-text"),
    ("post", "/api/case/{case_id}/flow/apply-sync"),
    ("post", "/api/case/{case_id}/flow/apply-rules"),
    ("post", "/api/case/{case_id}/flow/revert"),
    ("post", "/api/case/{case_id}/flow/review"),
    ("post", "/api/case/{case_id}/flow/render"),
    ("get", "/api/case/{case_id}/flow/results"),
    # plan_api (1)
    ("delete", "/api/plan/delete/{plan_id}"),
    # scenario_matrix_api (3)
    ("get", "/api/scenario/matrix"),
    ("post", "/api/scenario/map"),
    ("post", "/api/scenario/coverage"),
    # device_api (8)
    ("delete", "/api/device/delete/{device_id}"),
    ("post", "/api/device/check/db/{device_id}"),
    ("post", "/api/device/check/ssh/{device_id}"),
    ("get", "/api/device/db/numbers/{device_id}"),
    ("get", "/api/device/db/prefixes/{device_id}"),
    ("post", "/api/device/db/verify-business/{device_id}"),
    ("post", "/api/device/health-check"),
    ("post", "/api/device/testbed/create"),
    # report_api (5)
    ("get", "/api/report/evidence/{execution_id}"),
    ("get", "/api/report/trend"),
    ("get", "/api/report/domain-stats"),
    ("get", "/api/report/history"),
    ("get", "/api/report/compare"),
}

BARE_ALLOWLIST: set[str] = set()


def _app(router, *, prefix: str = "", repos=None, admin: bool = True) -> FastAPI:
    test_app = FastAPI()
    test_app.include_router(router, prefix=prefix)
    if repos is not None:
        test_app.dependency_overrides[get_repos] = lambda: repos
    if admin:
        test_app.dependency_overrides[get_current_user] = lambda: {"sub": "tester", "role": "admin"}
    return test_app


def _case() -> TestCase:
    return TestCase(
        id=1,
        case_id="TC-FULL-001",
        case_name="全量 typed 用例",
        module=Module.BASIC_CALL,
        case_type=CaseType.FUNCTION,
        caller_interface=InterfaceType.FXS,
        callee_interface=InterfaceType.FXS,
        protocol=ProtocolType.SIP,
        caller_number="633000",
        callee_number="633001",
        test_steps="1.拨号633001；",
        expected_result="ok",
        verify_points="CDR",
        verify_method="CDR话单",
        status=CaseStatus.DRAFT,
        parameters={},
    )


def _flow_case() -> TestCase:
    case = _case()
    flow_service.save_flow(case, parse_text(_flow_text(), case=case))
    return case


def _flow_text() -> str:
    return """1.注册号码489999；
2.注册号码489995；
3.主叫489999摘机；
4.拨号489995；
5.被叫489995应答；
6.双方通话30秒；
7.主叫489999挂机；
8.被叫489995挂机；
9.断言[cdr][required] 话单显示通话不少于25秒；"""


# ---------------------------------------------------------------------------
# OpenAPI typed contracts
# ---------------------------------------------------------------------------


def _assert_concrete_data_schema(data_schema: dict, components: dict) -> None:
    if "$ref" in data_schema:
        assert data_schema["$ref"].rsplit("/", 1)[-1] in components
        return
    if data_schema.get("type") == "null":
        return
    if "anyOf" in data_schema:
        assert data_schema["anyOf"]
        saw_concrete = False
        for item in data_schema["anyOf"]:
            if "$ref" in item:
                assert item["$ref"].rsplit("/", 1)[-1] in components
                saw_concrete = True
            elif item.get("type") == "null":
                continue
            elif item.get("type") == "array":
                items = item.get("items", {})
                if "$ref" in items:
                    assert items["$ref"].rsplit("/", 1)[-1] in components
                    saw_concrete = True
                else:
                    assert items.get("type") in {"string", "integer", "number", "boolean"}
                    saw_concrete = True
            else:
                pytest.fail(f"non-concrete union member: {item!r}")
        assert saw_concrete, data_schema
        return
    if data_schema.get("type") == "array":
        items = data_schema.get("items", {})
        if "$ref" in items:
            assert items["$ref"].rsplit("/", 1)[-1] in components
            return
    pytest.fail(f"data schema is not a concrete typed model: {data_schema!r}")


def test_all_migrated_endpoints_declare_concrete_typed_envelopes():
    schema = main_app.openapi()
    components = schema["components"]["schemas"]
    paths = schema["paths"]

    assert len(MIGRATED_ENDPOINTS) == 57
    for method, path in sorted(MIGRATED_ENDPOINTS, key=lambda item: (item[1], item[0])):
        operation = paths[path][method]
        response_schema = operation["responses"]["200"]["content"]["application/json"]["schema"]
        wrapper_ref = response_schema.get("$ref", "")
        assert wrapper_ref.startswith("#/components/schemas/ApiResponse_"), (method, path, wrapper_ref)
        wrapper_name = wrapper_ref.rsplit("/", 1)[-1]
        assert wrapper_name != "ApiResponse", (method, path)
        wrapper = components[wrapper_name]
        _assert_concrete_data_schema(wrapper["properties"]["data"], components)


def test_no_bare_api_response_outside_documented_allowlist():
    schema = main_app.openapi()
    bare: set[str] = set()
    for path, operations in schema["paths"].items():
        for method in ("get", "post", "put", "patch", "delete"):
            operation = operations.get(method)
            if not isinstance(operation, dict):
                continue
            response_schema = (
                operation.get("responses", {})
                .get("200", {})
                .get("content", {})
                .get("application/json", {})
                .get("schema", {})
            )
            if response_schema.get("$ref") == "#/components/schemas/ApiResponse":
                bare.add(f"{method.upper()} {path}")
    assert bare == BARE_ALLOWLIST


def test_representative_typed_model_schemas():
    components = main_app.openapi()["components"]["schemas"]
    assert set(components["CasePageData"]["properties"]) == {"items", "total", "page", "page_size"}
    assert "steps_format" in components["CaseItem"]["properties"]
    assert {"flow", "text", "issues", "rules", "stats", "read_only", "flow_created"} <= set(
        components["FlowGetData"]["properties"]
    )
    assert {"flow", "text", "issues", "rules", "stats", "read_only", "saved"} <= set(
        components["FlowSaveData"]["properties"]
    )
    assert {"scenario_id", "success", "message"} == set(components["SippStopData"]["properties"])
    db_success = components["DeviceDbCheckSuccessData"]["properties"]
    assert {"ok", "host", "num_list_count", "route_list_count", "num_business_count", "latency_ms"} <= set(
        db_success
    )
    assert not any("password" in key for key in db_success)
    assert "mappings" in components["ScenarioCoverageWithMappingsData"]["properties"]
    assert "mappings" not in components["ScenarioCoverageData"]["properties"]


# ---------------------------------------------------------------------------
# Case CRUD / import / spec runtime compatibility
# ---------------------------------------------------------------------------


def test_case_crud_http_runtime_json_compatible():
    case = _case()
    repos = MagicMock()
    repos.test_case.list_with_filters = AsyncMock(return_value=([case], 1))
    repos.test_case.get = AsyncMock(return_value=case)
    repos.test_case.get_by_case_id_str = AsyncMock(
        side_effect=lambda value: case if value == "TC-FULL-001" else None
    )
    repos.test_case.create = AsyncMock(return_value=SimpleNamespace(id=12))
    repos.test_case.update = AsyncMock()
    repos.test_case.delete = AsyncMock(return_value=True)
    repos.test_case.batch_update_status = AsyncMock(return_value=2)
    repos.test_case.list_by_ids = AsyncMock(return_value=[case])
    repos.device.get = AsyncMock(return_value=None)
    repos.session.commit = AsyncMock()

    test_app = _app(case_crud.router, prefix="/api/case", repos=repos)
    expected_case = jsonable_encoder(case_to_dict(case))
    valid_payload = {
        "case_id": "TC-CALL-991",
        "case_name": "新建用例",
        "module": "基本呼叫",
        "priority": "P2",
        "case_type": "功能测试",
        "device_model": "全系列",
        "caller_interface": "FXS模拟用户",
        "callee_interface": "FXS模拟用户",
        "protocol": "SIP",
        "access_mode": "SIP终端注册",
        "status": "草稿",
    }

    with TestClient(test_app) as client:
        resp = client.get("/api/case/list")
        assert resp.status_code == 200
        body = resp.json()
        assert set(body) == {"success", "message", "data"}
        assert set(body["data"]) == {"items", "total", "page", "page_size"}
        assert body["data"]["items"] == [expected_case]

        assert client.get("/api/case/detail/1").json()["data"] == expected_case
        assert client.get("/api/case/by-case-id/TC-FULL-001").json()["data"] == expected_case

        created = client.post("/api/case/create", json=valid_payload)
        assert created.status_code == 200
        assert created.json()["data"] == {"case_id": "TC-CALL-991", "id": 12}
        assert created.json()["message"] == "Test case created"

        warned_payload = dict(valid_payload, test_steps="1.主叫摘机;2.拨号;3.被叫应答")
        warned = client.post("/api/case/create", json=warned_payload)
        assert warned.status_code == 200
        warned_data = warned.json()["data"]
        assert set(warned_data) == {"case_id", "id", "step_warnings"}
        assert warned_data["step_warnings"]["warnings"]
        assert "summary" in warned_data["step_warnings"]

        updated = client.put("/api/case/update/1", json={"case_name": "新名字"})
        assert updated.status_code == 200
        assert updated.json()["data"] is None
        assert updated.json()["message"] == "Test case updated"

        invalid_update = client.put("/api/case/update/1", json={"caller_device_id": 99})
        assert invalid_update.status_code == 200
        invalid_body = invalid_update.json()
        assert invalid_body["success"] is False
        error = invalid_body["data"]["errors"][0]
        assert set(error) == {"row", "field", "message"}
        assert error["field"] == "caller_device_id"

        batch = client.post("/api/case/batch-status", params={"status": "草稿"}, json=[1, 2])
        assert batch.status_code == 200
        assert batch.json()["data"] == {"updated": 2}

        case.steps = {"format": "case-spec-v2"}
        case.spec_review_status = "ai_draft"
        blocked = client.post("/api/case/batch-status", params={"status": "已激活"}, json=[1])
        assert blocked.status_code == 200
        assert blocked.json()["success"] is False
        assert blocked.json()["data"] == {"blocked_case_ids": ["TC-FULL-001"]}
        case.steps = None

        deleted = client.delete("/api/case/delete/1")
        assert deleted.status_code == 200
        assert deleted.json()["data"] is None
        assert deleted.json()["message"] == "Test case deleted"


def test_case_import_and_validate_http_runtime_json():
    repos = MagicMock()
    repos.test_case.get_by_case_id_str = AsyncMock(return_value=None)
    repos.test_case.create = AsyncMock()
    repos.test_case.update = AsyncMock()
    repos.session.commit = AsyncMock()
    repos.device = MagicMock()

    test_app = _app(case_import_export.router, prefix="/api/case", repos=repos)
    case = copy.deepcopy(SAMPLE_CASES[0])
    case["case_id"] = "TC-CALL-992"

    with TestClient(test_app) as client:
        preview = client.post(
            "/api/case/validate",
            json={"test_steps": "1.主叫摘机;2.拨号633001;3.被叫应答", "callee_number": "633001"},
        )
        assert preview.status_code == 200
        preview_data = preview.json()["data"]
        assert preview_data["mode"] == "step_preview"
        assert {"steps", "summary", "warnings"} <= set(preview_data)

        file_validate = client.post(
            "/api/case/validate",
            files={"file": ("case.json", json.dumps([case]).encode(), "application/json")},
        )
        assert file_validate.status_code == 200
        assert file_validate.json()["data"] == {
            "valid_count": 1,
            "invalid_count": 0,
            "errors": [],
        }

        dry_run = client.post(
            "/api/case/import",
            params={"dry_run": 1},
            files={"file": ("case.json", json.dumps([case]).encode(), "application/json")},
        )
        assert dry_run.status_code == 200
        assert dry_run.json()["data"] == {"valid": 1}

        invalid = client.post(
            "/api/case/validate",
            files={"file": ("bad.json", json.dumps([{"case_id": "TC-X"}]).encode(), "application/json")},
        )
        assert invalid.status_code == 200
        invalid_data = invalid.json()["data"]
        assert invalid.json()["success"] is False
        assert invalid_data["invalid_count"] > 0
        assert set(invalid_data["errors"][0]) == {"row", "field", "message"}


def test_case_spec_http_runtime_json():
    case = _case()
    case.case_id = "TC-SPEC-001"
    case.caller_interface = InterfaceType.IP_SIP
    case.callee_interface = InterfaceType.IP_SIP
    plan = {
        "case_id": "TC-SPEC-001",
        "case_kind": "functional",
        "scenario_id": "call.ip_to_ip",
        "scenario_version": 1,
        "slots": {
            "caller": {"number": "633001", "account": "633001"},
            "callee": {"number": "633002", "account": "633002"},
            "talk_duration": 3,
        },
        "coverage": [
            {"sentence": "1. 主叫注册并呼叫被叫", "covered_by": "step:dial"},
            {"sentence": "2. 被叫应答后通话并挂机", "covered_by": "step:answer"},
        ],
        "uncovered": [],
        "confidence": 0.9,
        "needs_review": False,
    }
    case.test_steps = "1. 主叫注册并呼叫被叫；2. 被叫应答后通话并挂机。"
    repos = MagicMock()
    repos.test_case.get = AsyncMock(return_value=case)
    repos.session.commit = AsyncMock()

    test_app = _app(case_spec.router, prefix="/api/case", repos=repos)
    with TestClient(test_app) as client:
        templates = client.get("/api/case/plan/templates")
        assert templates.status_code == 200
        template = templates.json()["data"][0]
        assert {"id", "version", "category", "display_name", "applicability", "slots"} <= set(template)

        preview = client.post("/api/case/1/plan", json={"plan": plan})
        assert preview.status_code == 200
        preview_data = preview.json()["data"]
        assert preview_data["valid"] is True
        assert {"spec", "verify_method", "valid", "errors"} <= set(preview_data)

        applied = client.post("/api/case/1/plan/apply", json={"plan": plan})
        assert applied.status_code == 200
        assert applied.json()["success"] is True
        assert applied.json()["data"]["valid"] is True
        assert applied.json()["data"]["spec"]["format"] == "case-spec-v2"

        read = client.get("/api/case/1/spec")
        assert read.status_code == 200
        read_data = read.json()["data"]
        assert {
            "spec",
            "verify_method",
            "template",
            "scenario_id",
            "scenario_version",
            "spec_review_status",
            "status",
        } == set(read_data)
        assert read_data["scenario_id"] == "call.ip_to_ip"

        bad_preview = client.post(
            "/api/case/1/spec/preview",
            json={"slots": {**case.steps["slots"], "caller": None}},
        )
        assert bad_preview.status_code == 200
        bad_data = bad_preview.json()["data"]
        assert bad_data["valid"] is False
        assert bad_data["errors"]
        assert "spec" not in bad_data

        approved = client.post("/api/case/1/plan/approve", json={"note": "ok"})
        assert approved.status_code == 200
        approve_data = approved.json()["data"]
        assert {
            "spec_review_status",
            "status",
            "note",
            "spec",
            "verify_method",
        } <= set(approve_data)
        assert approve_data["spec_review_status"] == "approved"


# ---------------------------------------------------------------------------
# flow-v1 runtime compatibility
# ---------------------------------------------------------------------------


def test_flow_http_runtime_json_and_results():
    case = _flow_case()
    repos = MagicMock()
    repos.test_case.get = AsyncMock(return_value=case)
    repos.session.commit = AsyncMock()
    result = SimpleNamespace(
        step_name="call_1",
        status=SimpleNamespace(value="passed"),
        duration=0.5,
        error_message=None,
        execution_id=7,
    )
    repos.test_result.latest_for_case = AsyncMock(return_value=[result])

    test_app = _app(case_flow.router, prefix="/api/case", repos=repos)
    with TestClient(test_app) as client:
        got = client.get("/api/case/1/flow")
        assert got.status_code == 200
        got_data = got.json()["data"]
        assert {
            "flow",
            "text",
            "issues",
            "rules",
            "stats",
            "read_only",
            "spec_review_status",
            "status",
            "case_id",
            "flow_created",
        } == set(got_data)

        saved = client.put("/api/case/1/flow", json={"flow": got_data["flow"]})
        assert saved.status_code == 200
        saved_data = saved.json()["data"]
        assert saved_data["saved"] is True
        assert saved.json()["message"] == "流程图已保存（草稿，待评审激活）"

        rendered = client.post("/api/case/1/flow/render", json={"flow": saved_data["flow"]})
        assert rendered.status_code == 200
        assert set(rendered.json()["data"]) == {"text"}
        assert "489995" in rendered.json()["data"]["text"]

        results = client.get("/api/case/1/flow/results")
        assert results.status_code == 200
        results_data = results.json()["data"]
        assert set(results_data) == {"execution_id", "steps"}
        assert results_data["execution_id"] == 7
        assert results_data["steps"][0]["node_id"] == "call_1"


# ---------------------------------------------------------------------------
# Device / test / report / scenario matrix runtime compatibility
# ---------------------------------------------------------------------------


def _device():
    return SimpleNamespace(
        id=7,
        name="PBX",
        device_type=DeviceType.IPPBX,
        ip_address="192.0.2.10",
        port=5060,
        status=DeviceStatus.ONLINE,
        sip_user=None,
        sip_extension=None,
        web_url=None,
        web_user="admin",
        ssh_user="root",
        ssh_port=22,
        db_user="voxera",
        db_port=3306,
        sip_password="secret-sip",
        sip_password_encrypted="enc:sip",
        password_hash="hash",
        web_password="secret-web",
        web_password_encrypted="enc:web",
        ssh_password="secret-ssh",
        ssh_password_encrypted="enc:ssh",
        db_password="secret-db",
        db_password_encrypted="enc:db",
        description=None,
        location="lab",
        created_at=NOW,
        updated_at=NOW,
    )


def test_device_http_runtime_json_and_no_credentials(monkeypatch):
    device = _device()
    repos = MagicMock()
    repos.device.get = AsyncMock(return_value=device)
    repos.device.delete = AsyncMock(return_value=True)
    repos.device.decrypt_credentials = MagicMock(
        return_value={
            "sip_password": None,
            "web_password": None,
            "ssh_password": "secret-ssh",
            "db_password": "secret-db",
        }
    )
    repos.session.commit = AsyncMock()

    test_app = _app(device_api.router, repos=repos)
    with TestClient(test_app) as client:
        with patch.object(
            device_access,
            "check_device_db",
            AsyncMock(
                return_value={
                    "ok": True,
                    "host": "192.0.2.10",
                    "num_list_count": 5,
                    "route_list_count": 3,
                    "num_business_count": 2,
                    "latency_ms": 1.2,
                    "db_password": "must-not-leak",
                }
            ),
        ):
            db = client.post("/api/device/check/db/7")
        assert db.status_code == 200
        assert db.json()["success"] is True
        db_data = db.json()["data"]
        assert set(db_data) == {
            "ok",
            "host",
            "num_list_count",
            "route_list_count",
            "num_business_count",
            "latency_ms",
        }
        assert "secret" not in json.dumps(db.json())

        with patch.object(
            device_access,
            "check_device_db",
            AsyncMock(
                return_value={
                    "ok": False,
                    "host": "192.0.2.10",
                    "error": "connect failed",
                    "latency_ms": 2.0,
                }
            ),
        ):
            db_fail = client.post("/api/device/check/db/7")
        assert db_fail.status_code == 200
        assert db_fail.json()["success"] is False
        assert set(db_fail.json()["data"]) == {"ok", "host", "error", "latency_ms"}

        with patch.object(
            device_access,
            "check_device_ssh",
            AsyncMock(
                return_value={
                    "ok": True,
                    "host": "192.0.2.10",
                    "command": "echo ok",
                    "exit_code": 0,
                    "output": "ok",
                    "stderr": "warn",
                    "latency_ms": 1.0,
                    "ssh_password": "must-not-leak",
                }
            ),
        ):
            ssh = client.post("/api/device/check/ssh/7", json={"command": "echo ok"})
        assert ssh.status_code == 200
        ssh_data = ssh.json()["data"]
        assert {"ok", "host", "command", "exit_code", "output", "latency_ms"} <= set(ssh_data)
        assert ssh_data["stderr"] == "warn"
        assert "ssh_password" not in ssh_data
        assert "must-not-leak" not in json.dumps(ssh.json())

        with patch.object(
            device_access,
            "list_device_numbers",
            AsyncMock(return_value=["489995", "489994"]),
        ):
            numbers = client.get("/api/device/db/numbers/7")
        assert numbers.status_code == 200
        assert numbers.json()["data"] == {"items": ["489995", "489994"], "total": 2}

        with patch.object(
            device_access,
            "list_device_prefixes",
            AsyncMock(
                return_value=[
                    {"route_id": 1, "route_name": "出局", "dial_rule": "9xxxxxx", "prefix": "9"}
                ]
            ),
        ):
            prefixes = client.get("/api/device/db/prefixes/7")
        assert prefixes.status_code == 200
        assert prefixes.json()["data"] == {
            "items": [{"route_id": 1, "route_name": "出局", "dial_rule": "9xxxxxx", "prefix": "9"}],
            "total": 1,
        }

        with patch.object(
            device_access,
            "verify_device_business",
            AsyncMock(
                return_value={
                    "ok": True,
                    "number": "633000",
                    "business_id": 15,
                    "actual_enable": True,
                    "actual_value": "633001",
                    "expected_enable": True,
                    "expected_value": "633001",
                    "db_password": "must-not-leak",
                }
            ),
        ):
            verified = client.post(
                "/api/device/db/verify-business/7",
                json={"number": "633000", "forward_type": "unconditional"},
            )
        assert verified.status_code == 200
        verify_data = verified.json()["data"]
        assert verify_data["ok"] is True
        assert "db_password" not in verify_data

        with patch.object(
            device_api,
            "_probe_device",
            AsyncMock(
                return_value={
                    "device_id": 7,
                    "name": "PBX",
                    "ip_address": "192.0.2.10",
                    "sip_status": "ok",
                    "web_status": "ok",
                    "ping_status": "reachable",
                    "sip_code": 200,
                    "web_code": 200,
                    "response_time": 0.1,
                }
            ),
        ):
            health = client.post("/api/device/health-check", json=[7])
        assert health.status_code == 200
        assert health.json()["data"][0]["device_id"] == 7
        assert health.json()["data"][0]["sip_status"] == "ok"

        testbed = client.post(
            "/api/device/testbed/create",
            params={"name": "回归床"},
            json=[7],
        )
        assert testbed.status_code == 200
        assert testbed.json()["data"] == {
            "name": "回归床",
            "devices": [{"id": 7, "name": "PBX", "type": "ippbx"}],
        }

        deleted = client.delete("/api/device/delete/7")
        assert deleted.status_code == 200
        assert deleted.json()["data"] is None


def _execution():
    return SimpleNamespace(
        id=1,
        batch_id="B-1",
        status=ExecutionStatus.FAILED,
        trigger_type=TriggerType.MANUAL,
        triggered_by="tester",
        created_at=NOW,
        plan_id=None,
        total_cases=1,
        passed_count=0,
        failed_count=1,
        error_count=0,
        skipped_count=0,
        duration=1.0,
        start_time=None,
        end_time=None,
        notes=None,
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


def test_test_api_http_runtime_json(monkeypatch):
    repos = MagicMock()
    repos.test_execution.search = AsyncMock(return_value=([_execution()], 1))
    repos.test_execution.get = AsyncMock(return_value=_execution())
    repos.test_execution.get_by_batch_id = AsyncMock(return_value=_execution())
    repos.test_execution.update_status = AsyncMock()
    repos.test_result.list_by_execution_with_case = AsyncMock(return_value=[_result()])
    repos.session.commit = AsyncMock()

    service = MagicMock()
    service.submit = AsyncMock(return_value=SubmittedExecution("B-1", 9, 1))
    service.pause = AsyncMock(
        return_value=ExecutionControlResult("B-1", 1, "paused", 2, True)
    )
    monkeypatch.setattr(test_api, "_execution_service", lambda _repos: service)

    test_app = _app(test_api.router, repos=repos)
    with TestClient(test_app) as client:
        run = client.post("/api/test/run", json={"test_case_ids": [1]})
        assert run.status_code == 200
        assert run.json()["data"] == {
            "batch_id": "B-1",
            "execution_id": 9,
            "total_cases": 1,
            "status": "pending",
        }

        listed = client.get("/api/test/list")
        assert listed.status_code == 200
        listed_data = listed.json()["data"]
        assert set(listed_data) == {"items", "total", "page", "page_size"}
        assert listed_data["items"][0]["batch_id"] == "B-1"

        detail = client.get("/api/test/detail/1")
        assert detail.status_code == 200
        detail_data = detail.json()["data"]
        assert set(detail_data) == {"execution", "results"}
        assert detail_data["execution"]["batch_id"] == "B-1"
        assert detail_data["results"][0]["case_id"] == "TC-1"

        paused = client.post("/api/test/pause/B-1")
        assert paused.status_code == 200
        assert paused.json()["data"] == {
            "batch_id": "B-1",
            "execution_id": 1,
            "status": "paused",
            "last_step_index": 2,
            "changed": True,
        }

        stopped = client.post("/api/test/stop/B-1")
        assert stopped.status_code == 200
        assert stopped.json()["data"] is None
        assert stopped.json()["message"] == "Execution B-1 cancelled"


def test_report_http_runtime_json():
    execution = _execution()
    execution.created_at = NOW
    execution.status = ExecutionStatus.FAILED
    result = _result()
    evidence = SimpleNamespace(
        id=7,
        result_id=10,
        execution_id=1,
        test_case_id=2,
        assertion_id="cdr_exists",
        assertion_type="cdr",
        status="pass",
        source="verifier",
        payload={"records": 1},
        digest="abc",
        step_index=1,
        created_at=NOW,
    )
    repos = MagicMock()
    repos.test_execution.get = AsyncMock(side_effect=lambda eid: execution if eid == 1 else None)
    repos.test_execution.list = AsyncMock(return_value=([execution], 1))
    repos.test_execution.list_by_date_range = AsyncMock(return_value=([execution], 1))
    repos.test_result.list_by_execution_with_case = AsyncMock(return_value=[result])
    repos.test_result.list_by_execution = AsyncMock(return_value=[result])
    repos.test_result.list_by_executions_with_case = AsyncMock(return_value=[result])
    repos.result_evidence.list_by_execution = AsyncMock(return_value=[evidence])

    test_app = _app(report_api.router, repos=repos)
    with TestClient(test_app) as client:
        evidence_resp = client.get("/api/report/evidence/1")
        assert evidence_resp.status_code == 200
        assert evidence_resp.json()["data"][0]["assertion_id"] == "cdr_exists"

        trend = client.get("/api/report/trend", params={"days": 3})
        assert trend.status_code == 200
        trend_data = trend.json()["data"]
        assert len(trend_data) == 3
        assert set(trend_data[-1]) == {"date", "total", "passed", "failed", "skipped", "pass_rate"}

        domain = client.get("/api/report/domain-stats")
        assert domain.status_code == 200
        domain_data = domain.json()["data"]
        assert set(domain_data) == {"items", "total", "page", "page_size"}
        assert domain_data["items"][0]["domain"] == "基本呼叫"

        history = client.get("/api/report/history")
        assert history.status_code == 200
        history_data = history.json()["data"]
        assert set(history_data) == {"items", "total", "page", "page_size"}
        assert history_data["items"][0]["batch_id"] == "B-1"

        compare = client.get("/api/report/compare", params={"execution_ids": "1,1"})
        assert compare.status_code == 200
        compare_data = compare.json()["data"]
        assert set(compare_data) == {"executions", "count"}
        assert compare_data["count"] == 2
        assert compare_data["executions"][0]["results_count"] == 1


def test_scenario_matrix_http_runtime_json():
    test_app = FastAPI()
    test_app.include_router(scenario_matrix_api.router)
    case = {
        "case_id": "TC-API-MATRIX",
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
    with TestClient(test_app) as client:
        matrix = client.get("/api/scenario/matrix")
        assert matrix.status_code == 200
        matrix_data = matrix.json()["data"]
        assert set(matrix_data) == {"matrix", "summary", "digest"}
        assert matrix_data["summary"]["call_cells"] == 211

        mapped = client.post("/api/scenario/map", json={"case": case})
        assert mapped.status_code == 200
        map_data = mapped.json()["data"]
        assert set(map_data) == {
            "matrix_version",
            "matrix_digest",
            "case_id",
            "family",
            "paths",
            "flows",
            "cells",
            "observations",
            "signaling",
            "routing",
            "needs_review",
            "needs_split",
            "reasons",
        }
        assert map_data["paths"] == ["local.ip_ip"]

        coverage = client.post(
            "/api/scenario/coverage",
            json={"cases": [case], "include_mappings": False},
        )
        assert coverage.status_code == 200
        coverage_data = coverage.json()["data"]
        assert "mappings" not in coverage_data
        assert coverage_data["missing_call_cells"]

        coverage_mapped = client.post(
            "/api/scenario/coverage",
            json={"cases": [case], "include_mappings": True},
        )
        assert coverage_mapped.status_code == 200
        assert len(coverage_mapped.json()["data"]["mappings"]) == 1
