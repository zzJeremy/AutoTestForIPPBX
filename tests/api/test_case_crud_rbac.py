"""R-08: case_crud 5 个写端点迁移到 case:write 细粒度 scope 的运行期 RBAC 测试。"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from app.api.deps import get_repos
from app.api.routers import case_crud
from app.security import auth as auth_module
from app.security import deps as deps_module
from app.security.deps import get_current_user
from app.services import case_number_autofill

pytestmark = pytest.mark.unit

ADMIN = {"sub": "admin", "role": "admin"}
OPERATOR = {"sub": "operator", "role": "operator"}


def _operator_with(*scopes: str) -> dict:
    return {"sub": "operator", "role": "operator", "scopes": list(scopes)}


ENDPOINTS = [
    (
        "create",
        "post",
        "/api/case/create",
        {
            "json": {
                "case_id": "TC-RBAC-001",
                "case_name": "RBAC 用例",
                "module": "basic_call",
                "status": "草稿",
            }
        },
    ),
    (
        "update",
        "put",
        "/api/case/update/1",
        {"json": {"case_name": "更新后的用例"}},
    ),
    ("delete", "delete", "/api/case/delete/1", {}),
    (
        "batch_status",
        "post",
        "/api/case/batch-status?status=草稿",
        {"json": [1, 2]},
    ),
    (
        "auto_fill",
        "post",
        "/api/case/auto-fill-numbers",
        {"json": {"case_ids": [1], "device_id": 1}},
    ),
]


def _set_auth_enabled(monkeypatch, enabled: bool) -> None:
    monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: enabled)
    monkeypatch.setattr(deps_module, "is_auth_enabled", lambda: enabled)


def _build_app(monkeypatch, *, auth_enabled: bool, user: dict | None, repos) -> FastAPI:
    _set_auth_enabled(monkeypatch, auth_enabled)
    app = FastAPI()
    case_router = APIRouter(prefix="/api/case")
    case_router.include_router(case_crud.router)
    app.include_router(case_router)
    app.dependency_overrides[get_repos] = lambda: repos
    if user is not None:
        app.dependency_overrides[get_current_user] = lambda: dict(user)
    return app


@pytest.fixture
def mocked_backend(monkeypatch):
    repos = MagicMock()
    repos.session.commit = AsyncMock()
    existing = SimpleNamespace(
        id=1,
        case_id="TC-RBAC-001",
        steps=None,
        steps_structured=None,
        test_steps="",
        status="草稿",
        caller_number=None,
        callee_number=None,
        parameters=None,
    )
    repos.test_case.get = AsyncMock(return_value=existing)
    repos.test_case.get_by_case_id_str = AsyncMock(return_value=None)
    repos.test_case.create = AsyncMock(
        return_value=SimpleNamespace(id=101, case_id="TC-RBAC-001")
    )
    repos.test_case.update = AsyncMock()
    repos.test_case.delete = AsyncMock(return_value=True)
    repos.test_case.batch_update_status = AsyncMock(return_value=2)
    repos.device.get = AsyncMock(return_value=SimpleNamespace(id=1))
    repos.device.decrypt_credentials = lambda _device, **_kwargs: {
        "host": "192.0.2.1",
        "user": "root",
        "password": "secret",
    }

    monkeypatch.setattr(case_crud, "_validate_case_fields", lambda _data: [])
    monkeypatch.setattr(case_crud, "_validate_steps_structured", lambda _steps: [])
    monkeypatch.setattr(
        case_crud, "_validate_device_bindings", AsyncMock(return_value=[])
    )
    monkeypatch.setattr(case_crud, "_prepare_create_data", lambda data: data)
    monkeypatch.setattr(case_crud, "step_warnings_payload", lambda *_a, **_k: None)
    monkeypatch.setattr(
        case_number_autofill,
        "auto_fill_case_numbers",
        AsyncMock(
            return_value={
                "device_id": 1,
                "filled": [
                    {
                        "case_id": 1,
                        "case_id_str": "TC-RBAC-001",
                        "caller_number": "633001",
                        "callee_number": "633002",
                        "prefix": "",
                        "changes": {},
                    }
                ],
                "skipped": [],
            }
        ),
    )
    return repos


@pytest.mark.parametrize("label,method,path,kwargs", ENDPOINTS)
def test_case_write_endpoints_reject_operator_without_scope(
    monkeypatch, mocked_backend, label, method, path, kwargs
):
    app = _build_app(
        monkeypatch, auth_enabled=True, user=OPERATOR, repos=mocked_backend
    )
    with TestClient(app) as client:
        response = getattr(client, method)(path, **kwargs)
    assert response.status_code == 403, f"{label}: {response.status_code} {response.text}"


@pytest.mark.parametrize("label,method,path,kwargs", ENDPOINTS)
def test_case_write_endpoints_reject_unrelated_scope(
    monkeypatch, mocked_backend, label, method, path, kwargs
):
    app = _build_app(
        monkeypatch,
        auth_enabled=True,
        user=_operator_with("plan:write", "evidence:write"),
        repos=mocked_backend,
    )
    with TestClient(app) as client:
        response = getattr(client, method)(path, **kwargs)
    assert response.status_code == 403, f"{label}: {response.status_code} {response.text}"


@pytest.mark.parametrize("label,method,path,kwargs", ENDPOINTS)
def test_case_write_endpoints_allow_admin(
    monkeypatch, mocked_backend, label, method, path, kwargs
):
    app = _build_app(
        monkeypatch, auth_enabled=True, user=ADMIN, repos=mocked_backend
    )
    with TestClient(app) as client:
        response = getattr(client, method)(path, **kwargs)
    assert response.status_code == 200, f"{label}: {response.status_code} {response.text}"
    assert response.json()["success"] is True


@pytest.mark.parametrize("label,method,path,kwargs", ENDPOINTS)
def test_case_write_endpoints_allow_scoped_operator_token(
    monkeypatch, mocked_backend, label, method, path, kwargs
):
    app = _build_app(
        monkeypatch,
        auth_enabled=True,
        user=_operator_with("case:write"),
        repos=mocked_backend,
    )
    with TestClient(app) as client:
        response = getattr(client, method)(path, **kwargs)
    assert response.status_code == 200, f"{label}: {response.status_code} {response.text}"
    assert response.json()["success"] is True


@pytest.mark.parametrize("label,method,path,kwargs", ENDPOINTS)
def test_case_write_endpoints_allow_when_auth_disabled(
    monkeypatch, mocked_backend, label, method, path, kwargs
):
    app = _build_app(
        monkeypatch, auth_enabled=False, user=OPERATOR, repos=mocked_backend
    )
    with TestClient(app) as client:
        response = getattr(client, method)(path, **kwargs)
    assert response.status_code == 200, f"{label}: {response.status_code} {response.text}"


def test_case_write_endpoint_unauthenticated_returns_401(monkeypatch, mocked_backend):
    app = _build_app(
        monkeypatch, auth_enabled=True, user=None, repos=mocked_backend
    )
    with TestClient(app) as client:
        response = client.put("/api/case/update/1", json={"case_name": "x"})
    assert response.status_code == 401


def _iter_dependency_calls(dependant):
    yield dependant.call
    for sub in dependant.dependencies:
        yield from _iter_dependency_calls(sub)


def test_all_case_crud_write_routes_require_case_write_scope():
    expected = {
        ("POST", "/create"),
        ("PUT", "/update/{case_id}"),
        ("DELETE", "/delete/{case_id}"),
        ("POST", "/batch-status"),
        ("POST", "/auto-fill-numbers"),
    }
    found: set[tuple[str, str]] = set()
    for route in case_crud.router.routes:
        methods = (route.methods or set()) & {"POST", "PUT", "DELETE", "PATCH"}
        if not methods:
            continue
        guards = [
            call
            for call in _iter_dependency_calls(route.dependant)
            if getattr(call, "__name__", None) == "require_scope_when_enabled"
        ]
        assert guards, f"route {route.path} missing scope guard"
        assert {getattr(g, "required_scope", None) for g in guards} == {"case:write"}
        for method in methods:
            found.add((method, route.path))
    assert found == expected
