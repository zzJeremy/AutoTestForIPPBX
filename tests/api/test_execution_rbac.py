"""F-07：执行 API 写接口 RBAC 契约测试（/api/test）。"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import test_api
from app.api.deps import get_repos
from app.security import auth as auth_module
from app.security import deps as deps_module
from app.security.deps import get_current_user

pytestmark = pytest.mark.unit

ADMIN = {"sub": "admin", "role": "admin"}
OPERATOR = {"sub": "operator", "role": "operator"}
OPERATOR_EXECUTION = {
    "sub": "operator",
    "role": "operator",
    "scopes": ["execution:write"],
}


def _set_auth_enabled(monkeypatch, enabled: bool) -> None:
    monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: enabled)
    monkeypatch.setattr(deps_module, "is_auth_enabled", lambda: enabled)


def _build_app(monkeypatch, *, auth_enabled: bool, user: dict | None, repos) -> FastAPI:
    _set_auth_enabled(monkeypatch, auth_enabled)
    app = FastAPI()
    app.include_router(test_api.router)
    app.dependency_overrides[get_repos] = lambda: repos
    if user is not None:
        app.dependency_overrides[get_current_user] = lambda: dict(user)
    return app


def _fake_service():
    service = MagicMock()
    service.submit = AsyncMock(
        return_value=SimpleNamespace(batch_id="B-1", execution_id=9, total_cases=1)
    )
    return service


@pytest.fixture
def fake_backend(monkeypatch):
    repos = MagicMock()
    repos.session.commit = AsyncMock()
    monkeypatch.setattr(test_api, "_execution_service", lambda _repos: _fake_service())
    return repos


MUTATING_CALLS = [
    ("run", "post", "/api/test/run", {"json": {"test_case_ids": [1]}}),
    ("stop", "post", "/api/test/stop/B-1", {}),
    ("pause", "post", "/api/test/pause/B-1", {}),
    ("resume", "post", "/api/test/resume/B-1", {}),
    ("retry", "post", "/api/test/retry/B-1", {}),
    ("delete", "delete", "/api/test/delete/B-1", {}),
    (
        "sipp_run",
        "post",
        "/api/test/sipp/run",
        {
            "json": {
                "scenario_id": "s1",
                "scenario_file": "uac.xml",
                "target_ip": "192.0.2.10",
            }
        },
    ),
    ("sipp_stop", "post", "/api/test/sipp/stop/s1", {}),
]


@pytest.mark.parametrize("label,method,path,kwargs", MUTATING_CALLS)
def test_execution_write_endpoints_reject_operator(
    monkeypatch, fake_backend, label, method, path, kwargs
):
    app = _build_app(monkeypatch, auth_enabled=True, user=OPERATOR, repos=fake_backend)
    with TestClient(app) as client:
        response = getattr(client, method)(path, **kwargs)

    assert response.status_code == 403, f"{label}: {response.status_code} {response.text}"


def test_execution_run_allows_operator_with_execution_scope(monkeypatch, fake_backend):
    app = _build_app(monkeypatch, auth_enabled=True, user=OPERATOR_EXECUTION, repos=fake_backend)
    with TestClient(app) as client:
        response = client.post("/api/test/run", json={"test_case_ids": [1]})

    assert response.status_code == 200
    assert response.json()["success"] is True


def test_execution_run_rejects_operator_with_unrelated_scope(monkeypatch, fake_backend):
    user = {"sub": "operator", "role": "operator", "scopes": ["plan:write"]}
    app = _build_app(monkeypatch, auth_enabled=True, user=user, repos=fake_backend)
    with TestClient(app) as client:
        response = client.post("/api/test/run", json={"test_case_ids": [1]})

    assert response.status_code == 403


def test_execution_run_allows_admin(monkeypatch, fake_backend):
    app = _build_app(monkeypatch, auth_enabled=True, user=ADMIN, repos=fake_backend)
    with TestClient(app) as client:
        response = client.post("/api/test/run", json={"test_case_ids": [1]})

    assert response.status_code == 200
    assert response.json()["success"] is True


def test_execution_run_allows_when_auth_disabled(monkeypatch, fake_backend):
    app = _build_app(monkeypatch, auth_enabled=False, user=None, repos=fake_backend)
    with TestClient(app) as client:
        response = client.post("/api/test/run", json={"test_case_ids": [1]})

    assert response.status_code == 200
    assert response.json()["success"] is True


def test_execution_write_unauthenticated_returns_401(monkeypatch, fake_backend):
    app = _build_app(monkeypatch, auth_enabled=True, user=None, repos=fake_backend)
    with TestClient(app) as client:
        response = client.post("/api/test/run", json={"test_case_ids": [1]})

    assert response.status_code == 401


def _iter_dependency_calls(dependant):
    yield dependant.call
    for sub in dependant.dependencies:
        yield from _iter_dependency_calls(sub)


WRITE_GUARD_NAMES = {"require_admin_when_enabled", "require_scope_when_enabled"}


def test_all_execution_mutating_routes_require_write_guard():
    mutation_methods = {"POST", "PUT", "DELETE", "PATCH"}
    unguarded: list[tuple[str, str]] = []
    for route in test_api.router.routes:
        methods = (route.methods or set()) & mutation_methods
        if not methods:
            continue
        requires_guard = any(
            getattr(call, "__name__", None) in WRITE_GUARD_NAMES
            for call in _iter_dependency_calls(route.dependant)
        )
        if not requires_guard:
            for method in methods:
                unguarded.append((method, route.path))
    assert unguarded == []
