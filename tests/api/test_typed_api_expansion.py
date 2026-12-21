"""F-08 typed API expansion contracts.

覆盖测试方案 / 设备 / 用例工作台 / 通知四个业务模块的 typed envelope：
- OpenAPI 200 响应引用 `ApiResponse_<Model>_` 且 data 指向具体模型；
- HTTP 运行时 JSON 与旧 dict 返回逐字段一致（不新增 null 字段、不丢扩展字段）；
- 设备响应仍只暴露 has_secret，绝不回显凭据列。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.encoders import jsonable_encoder
from fastapi.testclient import TestClient

from app.api import device_api, notification_api, plan_api
from app.api.deps import get_repos
from app.api.routers import case_authoring
from app.main import app as main_app
from app.models.device import DeviceStatus, DeviceType
from app.models.test_case import (
    CaseStatus,
    CaseType,
    InterfaceType,
    Module,
    Priority,
    ProtocolType,
    TestCase,
)
from app.models.test_plan import PlanStatus
from app.security.deps import get_current_user
from app.services import flow_service
from app.services.flow_graph import parse_text

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 15, 6, 0, 0, tzinfo=timezone.utc)

EXPANSION_ENDPOINTS = {
    ("post", "/api/plan/create"): "PlanSummary",
    ("get", "/api/plan/list"): "PlanListData",
    ("get", "/api/plan/detail/{plan_id}"): "PlanDetail",
    ("put", "/api/plan/update/{plan_id}"): "PlanSummary",
    ("put", "/api/plan/cases/{plan_id}"): "PlanCasesUpdatedData",
    ("post", "/api/plan/preview"): "PlanPreviewData",
    ("post", "/api/plan/run"): "PlanRunData",
    ("get", "/api/device/list"): "DevicePageData",
    ("get", "/api/device/detail/{device_id}"): "DeviceResponse",
    ("post", "/api/device/create"): "DeviceCreatedData",
    ("put", "/api/device/update/{device_id}"): "DeviceUpdatedData",
    ("get", "/api/case/authoring/summary"): "AuthoringSummaryData",
    ("post", "/api/case/authoring/derive-assertions"): "AuthoringDeriveData",
    ("post", "/api/case/authoring/machine-check"): "AuthoringMachineCheckData",
    ("post", "/api/case/authoring/approve"): "AuthoringApproveData",
    ("post", "/api/notification/email"): "NotificationEmailResult",
}

TEXT_NO_ASSERT = """1.注册号码489999；
2.注册号码489995；
3.主叫489999摘机；
4.拨号489995；
5.被叫489995应答；
6.双方通话30秒；
7.主叫489999挂机；
8.被叫489995挂机；"""

TEXT_WITH_ASSERT = TEXT_NO_ASSERT + "\n9.断言[cdr][required] 话单显示通话不少于25秒；"


def _ref_name(ref: str) -> str:
    return ref.rsplit("/", 1)[-1]


def test_expansion_openapi_exposes_typed_data_models():
    schema = main_app.openapi()
    components = schema["components"]["schemas"]

    for (method, path), model_name in EXPANSION_ENDPOINTS.items():
        operation = schema["paths"][path][method]
        response_schema = operation["responses"]["200"]["content"]["application/json"]["schema"]
        wrapper_ref = response_schema["$ref"]
        assert _ref_name(wrapper_ref) == f"ApiResponse_{model_name}_", (method, path)

        wrapper = components[_ref_name(wrapper_ref)]
        data_schema = wrapper["properties"]["data"]
        refs = [item["$ref"] for item in data_schema.get("anyOf", []) if "$ref" in item]
        assert refs == [f"#/components/schemas/{model_name}"], (method, path)
        assert data_schema != {}
        assert "additionalProperties" not in data_schema

        data_model = components[model_name]
        assert data_model.get("type") == "object", model_name
        assert data_model.get("properties"), model_name

    assert set(components["PlanSummary"]["properties"]) == {
        "id",
        "plan_id",
        "name",
        "objective",
        "dynamic_filter",
        "device_id",
        "execution_config",
        "status",
        "designer",
        "remark",
        "static_case_count",
        "created_at",
        "updated_at",
    }
    assert set(components["PlanDetail"]["properties"]) == {"plan", "cases", "summary"}
    assert set(components["PlanPreviewData"]["properties"]) == {
        "plan_id",
        "total",
        "static_count",
        "dynamic_count",
        "by_module",
        "by_priority",
        "warnings",
        "case_ids",
    }
    assert set(components["DevicePageData"]["properties"]) == {
        "items",
        "total",
        "page",
        "page_size",
    }
    assert set(components["NotificationEmailResult"]["properties"]) == {"recipients", "subject"}
    assert set(components["AuthoringSummaryData"]["properties"]) == {
        "counts",
        "buckets",
        "limit_per_bucket",
        "bucket",
        "keyword",
        "page",
        "page_size",
        "filtered_count",
    }


# ---------------------------------------------------------------------------
# Plan API runtime compatibility
# ---------------------------------------------------------------------------


def _plan(cases=None):
    return SimpleNamespace(
        id=7,
        plan_id="TP-1",
        name="回归方案",
        objective=None,
        dynamic_filter={"modules": ["基本呼叫"]},
        device_id=None,
        execution_config=None,
        status=PlanStatus.DRAFT,
        designer="tester",
        remark=None,
        cases=cases or [],
        created_at=NOW,
        updated_at=NOW,
    )


def _plan_detail_plan():
    case = SimpleNamespace(
        id=10,
        case_id="TC-1",
        case_name="用例1",
        module=Module.BASIC_CALL,
        priority=Priority.P1,
        status=CaseStatus.DRAFT,
        caller_number="633000",
        callee_number="633001",
    )
    link = SimpleNamespace(id=1, seq=1, note="先打", test_case_id=10, test_case=case)
    return _plan(cases=[link]), link


def test_plan_typed_endpoints_preserve_runtime_json(monkeypatch):
    plan = _plan()
    detail_plan, link = _plan_detail_plan()
    service = MagicMock()
    service.create = AsyncMock(return_value=plan)
    service.list_plans = AsyncMock(return_value=([plan], 1))
    service.get_by_plan_id = AsyncMock(side_effect=[detail_plan, plan])
    service.update = AsyncMock(return_value=plan)
    service.set_cases = AsyncMock(return_value=2)
    service.resolve = AsyncMock(
        return_value=SimpleNamespace(
            case_ids=[10, 11],
            static_ids=[10],
            dynamic_ids=[11],
            by_module={"基本呼叫": 2},
            by_priority={"P1": 1, "P2": 1},
            warnings=["用例未激活"],
        )
    )
    service.run = AsyncMock(
        return_value=SimpleNamespace(batch_id="EXEC-1", execution_id=3, total_cases=2)
    )
    monkeypatch.setattr(plan_api, "_plan_service", lambda _repos: service)

    test_app = FastAPI()
    test_app.include_router(plan_api.router)
    test_app.dependency_overrides[get_repos] = lambda: MagicMock()
    test_app.dependency_overrides[get_current_user] = lambda: {"sub": "tester", "role": "admin"}

    expected_plan = {
        "id": 7,
        "plan_id": "TP-1",
        "name": "回归方案",
        "objective": None,
        "dynamic_filter": {"modules": ["基本呼叫"]},
        "device_id": None,
        "execution_config": None,
        "status": "草稿",
        "designer": "tester",
        "remark": None,
        "static_case_count": 0,
        "created_at": str(NOW),
        "updated_at": str(NOW),
    }

    with TestClient(test_app) as client:
        resp = client.post("/api/plan/create", json={"plan_id": "TP-1", "name": "回归方案"})
        assert resp.status_code == 200
        body = resp.json()
        assert set(body) == {"success", "message", "data"}
        assert body["message"] == "Test plan TP-1 created"
        assert body["data"] == expected_plan

        resp = client.get("/api/plan/list")
        assert resp.status_code == 200
        assert resp.json()["data"] == {
            "items": [expected_plan],
            "total": 1,
            "page": 1,
            "page_size": 20,
        }

        resp = client.get("/api/plan/detail/TP-1")
        assert resp.status_code == 200
        assert resp.json()["data"] == {
            "plan": {**expected_plan, "static_case_count": 1},
            "cases": [
                {
                    "seq": 1,
                    "note": "先打",
                    "test_case_id": 10,
                    "case_id": "TC-1",
                    "case_name": "用例1",
                    "module": "基本呼叫",
                    "priority": "P1",
                    "status": "草稿",
                    "caller_number": "633000",
                    "callee_number": "633001",
                }
            ],
            "summary": {
                "static_count": 1,
                "by_module": {"基本呼叫": 1},
                "by_priority": {"P1": 1},
                "warnings": ["用例 TC-1 状态为 草稿（未激活），执行时将被记为 SKIPPED"],
            },
        }

        resp = client.put("/api/plan/update/TP-1", json={"objective": "新目标"})
        assert resp.status_code == 200
        assert resp.json()["data"] == expected_plan
        assert resp.json()["message"] == "Test plan TP-1 updated"

        resp = client.put(
            "/api/plan/cases/TP-1", json={"case_items": [{"case_id": "TC-1"}]}
        )
        assert resp.status_code == 200
        assert resp.json()["data"] == {"plan_id": "TP-1", "static_case_count": 2}

        resp = client.post("/api/plan/preview", json={"plan_id": "TP-1"})
        assert resp.status_code == 200
        assert resp.json()["data"] == {
            "plan_id": "TP-1",
            "total": 2,
            "static_count": 1,
            "dynamic_count": 1,
            "by_module": {"基本呼叫": 2},
            "by_priority": {"P1": 1, "P2": 1},
            "warnings": ["用例未激活"],
            "case_ids": [10, 11],
        }

        resp = client.post("/api/plan/run", json={"plan_id": "TP-1"})
        assert resp.status_code == 200
        assert resp.json()["data"] == {
            "batch_id": "EXEC-1",
            "execution_id": 3,
            "total_cases": 2,
            "plan_id": "TP-1",
        }


# ---------------------------------------------------------------------------
# Device API runtime compatibility
# ---------------------------------------------------------------------------


def _device():
    return SimpleNamespace(
        id=1,
        name="IPPBX",
        device_type=DeviceType.IPPBX,
        ip_address="192.0.2.10",
        port=5060,
        status=DeviceStatus.ONLINE,
        sip_user=None,
        sip_extension=None,
        web_url="http://192.0.2.10",
        web_user="admin",
        ssh_user=None,
        ssh_port=22,
        db_user=None,
        db_port=3306,
        sip_password="plain-sip",
        sip_password_encrypted="enc:v1:sip-ciphertext",
        password_hash="$2b$hash",
        web_password="plain-web",
        web_password_encrypted="enc:v1:web-ciphertext",
        description=None,
        location="lab",
        created_at=NOW,
        updated_at=NOW,
    )


def test_device_typed_endpoints_preserve_runtime_json(monkeypatch):
    device = _device()
    repos = MagicMock()
    repos.device.list = AsyncMock(return_value=([device], 1))
    repos.device.get = AsyncMock(return_value=device)
    repos.device.create = AsyncMock(return_value=device)
    repos.device.update = AsyncMock(return_value=device)
    repos.session.commit = AsyncMock()
    monkeypatch.setattr(device_api, "_invalidate_preflight_cache", lambda _id: None)

    test_app = FastAPI()
    test_app.include_router(device_api.router)
    test_app.dependency_overrides[get_repos] = lambda: repos
    test_app.dependency_overrides[get_current_user] = lambda: {"sub": "tester", "role": "admin"}

    expected_device = jsonable_encoder(device_api._device_response(device))

    with TestClient(test_app) as client:
        resp = client.get("/api/device/list")
        assert resp.status_code == 200
        body = resp.json()
        assert set(body) == {"success", "message", "data"}
        assert body["data"] == {
            "items": [expected_device],
            "total": 1,
            "page": 1,
            "page_size": 20,
        }
        serialized = json.dumps(body)
        for secret in ("plain-sip", "enc:v1:sip-ciphertext", "$2b$hash", "plain-web", "enc:v1:web-ciphertext"):
            assert secret not in serialized

        resp = client.get("/api/device/detail/1")
        assert resp.status_code == 200
        assert resp.json()["data"] == expected_device
        assert "sip_password" not in resp.json()["data"]
        assert "password_hash" not in resp.json()["data"]

        resp = client.post(
            "/api/device/create",
            json={"name": "IPPBX", "device_type": "ippbx", "ip_address": "192.0.2.10"},
        )
        assert resp.status_code == 200
        assert resp.json()["data"] == {"id": 1, "name": "IPPBX", "has_secret": True}
        assert resp.json()["message"] == "Device created"

        resp = client.put("/api/device/update/1", json={"location": "rack-1"})
        assert resp.status_code == 200
        assert resp.json()["data"] == {"id": 1, "has_secret": True}
        assert resp.json()["message"] == "Device updated"


# ---------------------------------------------------------------------------
# Case authoring API runtime compatibility
# ---------------------------------------------------------------------------


def _case(index: int, **overrides) -> TestCase:
    data = dict(
        id=index,
        case_id=f"TC-WB-{index:03d}",
        case_name=f"工作台用例 {index}",
        module=Module.BASIC_CALL,
        case_type=CaseType.FUNCTION,
        caller_interface=InterfaceType.FXS,
        callee_interface=InterfaceType.FXS,
        protocol=ProtocolType.SIP,
        caller_number="489999",
        callee_number="489995",
        parameters={},
        status=CaseStatus.DRAFT,
        test_steps="1.拨号489995；",
    )
    data.update(overrides)
    return TestCase(**data)


def _flow_case(index: int, verify_method: str, text: str = TEXT_NO_ASSERT) -> TestCase:
    case = _case(index)
    flow_service.save_flow(case, parse_text(text, case=case))
    case.verify_method = verify_method
    return case


def _authoring_repos(cases):
    repos = MagicMock()
    repos.test_case.list_all = AsyncMock(return_value=cases)
    repos.test_case.list_by_ids = AsyncMock(
        side_effect=lambda ids: [case for case in cases if case.id in ids]
    )
    repos.session.commit = AsyncMock()
    return repos


def _authoring_client(repos):
    test_app = FastAPI()
    test_app.include_router(case_authoring.router, prefix="/api/case")
    test_app.dependency_overrides[get_repos] = lambda: repos
    test_app.dependency_overrides[get_current_user] = lambda: {"sub": "tester", "role": "admin"}
    return TestClient(test_app)


async def test_authoring_summary_runtime_json_exact_and_bucket_shapes():
    cases = [
        _case(1, case_id="TC-ALPHA-001", case_name="Alpha 呼叫"),
        _case(2, case_id="TC-BETA-002", case_name="Beta 呼叫"),
        _case(
            3,
            case_id="TC-GAMMA-003",
            parameters={"blocked": True, "blocked_reason": "需要真实硬件插拔"},
        ),
        _case(4, status=CaseStatus.ACTIVE),
        _case(5, status=CaseStatus.DEPRECATED),
    ]

    repos_direct = _authoring_repos(cases)
    raw = await case_authoring.authoring_summary(repos=repos_direct, limit_per_bucket=50)
    for bucket in ("needs_migration", "manual", "needs_assertion", "blocked", "ready", "active", "deprecated"):
        assert set(raw.data["buckets"][bucket]) == {"count", "filtered_count", "items"}

    with _authoring_client(_authoring_repos(cases)) as client:
        resp = client.get("/api/case/authoring/summary", params={"limit_per_bucket": 50})
        assert resp.status_code == 200
        body = resp.json()
        assert set(body) == {"success", "message", "data"}
        assert body["message"] == "ok"
        assert body["data"] == raw.data
        assert set(body["data"]["buckets"]["needs_migration"]) == {
            "count",
            "filtered_count",
            "items",
        }
        assert "page" not in body["data"]["buckets"]["needs_migration"]

    paged_raw = await case_authoring.authoring_summary(
        repos=_authoring_repos(cases),
        limit_per_bucket=50,
        bucket="needs_migration",
        keyword="alpha",
        page=1,
        page_size=20,
    )
    assert set(paged_raw.data["buckets"]["needs_migration"]) == {
        "count",
        "filtered_count",
        "items",
        "page",
        "page_size",
        "total_pages",
    }
    assert set(paged_raw.data["buckets"]["manual"]) == {"count", "filtered_count", "items"}

    with _authoring_client(_authoring_repos(cases)) as client:
        resp = client.get(
            "/api/case/authoring/summary",
            params={
                "limit_per_bucket": 50,
                "bucket": "needs_migration",
                "keyword": "alpha",
                "page": 1,
                "page_size": 20,
            },
        )
        assert resp.status_code == 200
        assert resp.json()["data"] == paged_raw.data
        bucket_data = resp.json()["data"]["buckets"]["needs_migration"]
        assert set(bucket_data) == {
            "count",
            "filtered_count",
            "items",
            "page",
            "page_size",
            "total_pages",
        }


async def test_authoring_derive_assertions_runtime_json_exact():
    def factory():
        flow_case = _flow_case(1, "CDR话单")
        plain_case = _case(2)
        return _authoring_repos([flow_case, plain_case])

    repos_raw = factory()
    raw = await case_authoring.authoring_derive_assertions(
        case_authoring.AuthoringDeriveRequest(case_ids=[1, 2, 999], apply=False),
        repos_raw,
    )
    assert raw.data["applied"] is False
    by_id = {item["id"]: item for item in raw.data["results"]}
    assert set(by_id[1]) == {
        "id",
        "case_id",
        "ok",
        "applied",
        "added",
        "added_count",
        "block_count",
        "warn_count",
        "skipped",
    }
    assert set(by_id[2]) == {"id", "case_id", "ok", "error"}
    assert set(by_id[999]) == {"id", "ok", "error"}

    with _authoring_client(factory()) as client:
        resp = client.post(
            "/api/case/authoring/derive-assertions",
            json={"case_ids": [1, 2, 999], "apply": False},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert set(body) == {"success", "message", "data"}
        assert body["data"] == raw.data
        by_id_http = {item["id"]: item for item in body["data"]["results"]}
        assert set(by_id_http[2]) == {"id", "case_id", "ok", "error"}
        assert set(by_id_http[999]) == {"id", "ok", "error"}


async def test_authoring_machine_check_runtime_json_exact():
    def factory():
        return _authoring_repos([_flow_case(1, "CDR话单", TEXT_WITH_ASSERT), _case(2)])

    repos_raw = factory()
    raw = await case_authoring.authoring_machine_check(
        case_authoring.AuthoringCaseIdsRequest(case_ids=[1, 2, 999]),
        repos_raw,
    )
    by_id = {item["id"]: item for item in raw.data["results"]}
    assert set(by_id[1]) == {
        "id",
        "case_id",
        "ok",
        "format",
        "assertion_count",
        "block_count",
        "warn_count",
        "approvable",
        "reason",
        "block",
        "warn",
    }
    assert set(by_id[2]) == {
        "id",
        "case_id",
        "ok",
        "format",
        "assertion_count",
        "block_count",
        "warn_count",
        "approvable",
        "reason",
        "block",
        "warn",
    }
    assert set(by_id[999]) == {"id", "ok", "error"}

    with _authoring_client(factory()) as client:
        resp = client.post(
            "/api/case/authoring/machine-check", json={"case_ids": [1, 2, 999]}
        )
        assert resp.status_code == 200
        body = resp.json()
        assert set(body) == {"success", "message", "data"}
        assert body["data"] == raw.data


async def test_authoring_approve_runtime_json_exact():
    def factory():
        return _authoring_repos([_flow_case(1, "CDR话单", TEXT_WITH_ASSERT), _case(2)])

    repos_raw = factory()
    raw = await case_authoring.authoring_approve(
        case_authoring.AuthoringCaseIdsRequest(case_ids=[1, 2, 999]),
        repos_raw,
    )
    by_id = {item["id"]: item for item in raw.data["results"]}
    assert set(by_id[1]) == {
        "id",
        "case_id",
        "ok",
        "status",
        "review_status",
        "case_status",
    }
    assert set(by_id[2]) == {"id", "case_id", "ok", "error"}
    assert set(by_id[999]) == {"id", "ok", "error"}

    with _authoring_client(factory()) as client:
        resp = client.post(
            "/api/case/authoring/approve", json={"case_ids": [1, 2, 999]}
        )
        assert resp.status_code == 200
        body = resp.json()
        assert set(body) == {"success", "message", "data"}
        assert body["message"] == "批量批准完成"
        assert body["data"] == raw.data
        by_id_http = {item["id"]: item for item in body["data"]["results"]}
        assert set(by_id_http[999]) == {"id", "ok", "error"}


# ---------------------------------------------------------------------------
# Notification API runtime compatibility
# ---------------------------------------------------------------------------


def test_notification_email_runtime_json_exact(monkeypatch):
    send = AsyncMock(return_value=True)
    monkeypatch.setattr("app.services.email_sender.send_email", send)

    test_app = FastAPI()
    test_app.include_router(notification_api.router)
    test_app.dependency_overrides[get_current_user] = lambda: {"sub": "tester", "role": "admin"}
    with TestClient(test_app) as client:
        resp = client.post(
            "/api/notification/email",
            json={"to": ["ops@example.com"], "subject": "主题", "body": "正文"},
        )

    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"success", "message", "data"}
    assert body["message"] == "Email sent"
    assert body["data"] == {"recipients": 1, "subject": "主题"}
    send.assert_awaited_once()
