"""F-07 写接口 RBAC 回归：鉴权开启时业务写接口要求 admin。

覆盖范围：plan / case flow / case spec / case import / case authoring /
pbx-log / notification / device 八个 owned 路由模块的代表性写端点，以及
全部 owned 变更路由的静态依赖契约守卫。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import (
    device_api,
    notification_api,
    plan_api,
    scenario_matrix_api,
    pbx_log_api,
)
from app.api.deps import get_repos
from app.api.routers import (
    case_authoring,
    case_crud,
    case_flow,
    case_import_export,
    case_spec,
)
from app.api.routers import router as case_router
from app.security import auth as auth_module
from app.security import deps as deps_module
from app.security.deps import get_current_user
from app.services import case_authoring_service, email_sender

pytestmark = pytest.mark.unit

ADMIN = {"sub": "admin", "role": "admin"}
OPERATOR = {"sub": "operator", "role": "operator"}


def _operator_with(*scopes: str) -> dict:
    return {"sub": "operator", "role": "operator", "scopes": list(scopes)}


# 每个代表性写端点要求的细粒度 scope（R-08）。
WRITE_SCOPES = {
    "plan_create": "plan:write",
    "flow_revert": "flow:write",
    "spec_apply": "case:write",
    "import_validate": "case:write",
    "authoring_machine_check": "case:write",
    "pbx_log_finalize": "pbx_log:write",
    "notification_email": "notification:write",
    "device_health_check": "device:write",
}

# 只读/干跑类 POST 端点的显式白名单：不修改数据库/设备，保持登录可读。
READ_ONLY_MUTATION_EXEMPTIONS = {
    ("plan_api", "POST", "/api/plan/preview"),
    ("case_flow", "POST", "/{case_id}/flow/validate"),
    ("case_flow", "POST", "/{case_id}/flow/preview"),
    ("case_flow", "POST", "/{case_id}/flow/render"),
    ("case_spec", "POST", "/{case_id}/plan"),
    ("case_spec", "POST", "/{case_id}/spec/preview"),
    ("scenario_matrix_api", "POST", "/api/scenario/map"),
    ("scenario_matrix_api", "POST", "/api/scenario/coverage"),
}

# 每个 owned 路由模块至少一个代表性写端点（method, path, request kwargs）。
REPRESENTATIVE_WRITES = [
    ("plan_create", "post", "/api/plan/create", {"json": {"name": "RBAC 方案"}}),
    ("flow_revert", "post", "/api/case/1/flow/revert", {"json": {"index": 0}}),
    ("spec_apply", "post", "/api/case/1/plan/apply", {"json": {"plan": {}}}),
    (
        "import_validate",
        "post",
        "/api/case/validate",
        {"json": {"test_steps": "1.拨号489995；"}},
    ),
    (
        "authoring_machine_check",
        "post",
        "/api/case/authoring/machine-check",
        {"json": {"case_ids": [1]}},
    ),
    ("pbx_log_finalize", "post", "/api/pbx-log/sessions/s1/finalize", {}),
    (
        "notification_email",
        "post",
        "/api/notification/email",
        {"json": {"to": ["ops@example.com"], "subject": "s", "body": "b"}},
    ),
    ("device_health_check", "post", "/api/device/health-check", {"json": []}),
]


def _set_auth_enabled(monkeypatch, enabled: bool) -> None:
    monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: enabled)
    # deps.get_current_user 在模块顶部绑定了 is_auth_enabled，需同步替换。
    monkeypatch.setattr(deps_module, "is_auth_enabled", lambda: enabled)


def _build_app(
    monkeypatch,
    *,
    auth_enabled: bool,
    user: dict | None,
    repos,
) -> FastAPI:
    _set_auth_enabled(monkeypatch, auth_enabled)
    app = FastAPI()
    for router in (
        plan_api.router,
        case_router,
        pbx_log_api.router,
        notification_api.router,
        device_api.router,
    ):
        app.include_router(router)
    app.dependency_overrides[get_repos] = lambda: repos
    if user is not None:
        app.dependency_overrides[get_current_user] = lambda: dict(user)
    return app


@pytest.fixture
def mocked_backend(monkeypatch):
    """隔离 DB/设备/外部服务，仅验证 RBAC 依赖层与可成功返回的管理员路径。"""
    repos = MagicMock()
    repos.session.commit = AsyncMock()
    repos.device.list = AsyncMock(return_value=([], 0))

    fake_plan = MagicMock()
    fake_plan.create = AsyncMock(
        return_value=SimpleNamespace(
            id=1,
            plan_id="TP-RBAC-001",
            name="RBAC 方案",
            objective=None,
            dynamic_filter=None,
            device_id=None,
            execution_config=None,
            status=SimpleNamespace(value="draft"),
            designer=None,
            remark=None,
            cases=[],
            created_at=None,
            updated_at=None,
        )
    )
    monkeypatch.setattr(plan_api, "_plan_service", lambda _repos: fake_plan)

    case = SimpleNamespace(id=1, test_steps="", steps={})
    monkeypatch.setattr(case_flow, "require_case", AsyncMock(return_value=case))
    monkeypatch.setattr(case_flow.flow_service, "revert_to", lambda _case, _index: {})
    monkeypatch.setattr(
        case_flow.flow_service,
        "flow_payload",
        lambda _case, _flow, **_kwargs: {"flow": {}},
    )

    monkeypatch.setattr(case_spec, "require_case", AsyncMock(return_value=case))
    monkeypatch.setattr(
        case_spec,
        "apply_plan_to_case",
        lambda _case, _plan: ({"scenario_id": "call.ip_to_ip", "assertions": []}, []),
    )

    monkeypatch.setattr(
        case_authoring_service,
        "bulk_machine_check",
        AsyncMock(return_value={"results": [], "summary": {}}),
    )

    manager = MagicMock()
    manager.finalize_session = AsyncMock(return_value={"closed": True})
    manager.aclose = AsyncMock()
    monkeypatch.setattr(pbx_log_api, "_manager", lambda _repos: manager)

    monkeypatch.setattr(email_sender, "send_email", AsyncMock(return_value=True))
    return repos


@pytest.mark.parametrize("label,method,path,kwargs", REPRESENTATIVE_WRITES)
def test_representative_write_endpoints_reject_operator(
    monkeypatch, mocked_backend, label, method, path, kwargs
):
    app = _build_app(
        monkeypatch,
        auth_enabled=True,
        user=OPERATOR,
        repos=mocked_backend,
    )
    with TestClient(app) as client:
        response = getattr(client, method)(path, **kwargs)

    assert response.status_code == 403, f"{label}: {response.status_code} {response.text}"


@pytest.mark.parametrize("label,method,path,kwargs", REPRESENTATIVE_WRITES)
def test_representative_write_endpoints_allow_admin(
    monkeypatch, mocked_backend, label, method, path, kwargs
):
    app = _build_app(
        monkeypatch,
        auth_enabled=True,
        user=ADMIN,
        repos=mocked_backend,
    )
    with TestClient(app) as client:
        response = getattr(client, method)(path, **kwargs)

    assert response.status_code == 200, f"{label}: {response.status_code} {response.text}"
    if label == "pbx_log_finalize":
        assert response.json() == {"closed": True}
    else:
        assert response.json()["success"] is True


@pytest.mark.parametrize("label,method,path,kwargs", REPRESENTATIVE_WRITES)
def test_representative_write_endpoints_allow_operator_with_matching_scope(
    monkeypatch, mocked_backend, label, method, path, kwargs
):
    app = _build_app(
        monkeypatch,
        auth_enabled=True,
        user=_operator_with(WRITE_SCOPES[label]),
        repos=mocked_backend,
    )
    with TestClient(app) as client:
        response = getattr(client, method)(path, **kwargs)

    assert response.status_code == 200, f"{label}: {response.status_code} {response.text}"


@pytest.mark.parametrize("label,method,path,kwargs", REPRESENTATIVE_WRITES)
def test_representative_write_endpoints_reject_operator_with_unrelated_scope(
    monkeypatch, mocked_backend, label, method, path, kwargs
):
    app = _build_app(
        monkeypatch,
        auth_enabled=True,
        user=_operator_with("evidence:write"),
        repos=mocked_backend,
    )
    with TestClient(app) as client:
        response = getattr(client, method)(path, **kwargs)

    assert response.status_code == 403, f"{label}: {response.status_code} {response.text}"


@pytest.mark.parametrize("label,method,path,kwargs", REPRESENTATIVE_WRITES)
def test_representative_write_endpoints_allow_when_auth_disabled(
    monkeypatch, mocked_backend, label, method, path, kwargs
):
    app = _build_app(
        monkeypatch,
        auth_enabled=False,
        user=OPERATOR,
        repos=mocked_backend,
    )
    with TestClient(app) as client:
        response = getattr(client, method)(path, **kwargs)

    assert response.status_code == 200, f"{label}: {response.status_code} {response.text}"
    if label == "pbx_log_finalize":
        assert response.json() == {"closed": True}
    else:
        assert response.json()["success"] is True


@pytest.mark.parametrize(
    "path,kwargs",
    [
        ("/api/device/check/db/1", {}),
        ("/api/device/check/ssh/1", {"json": {}}),
        ("/api/device/db/verify-business/1", {"json": {"number": "100"}}),
        ("/api/device/health-check", {"json": []}),
    ],
)
def test_device_check_endpoints_reject_operator(monkeypatch, mocked_backend, path, kwargs):
    app = _build_app(
        monkeypatch,
        auth_enabled=True,
        user=OPERATOR,
        repos=mocked_backend,
    )
    with TestClient(app) as client:
        response = client.post(path, **kwargs)

    assert response.status_code == 403


def test_unauthenticated_write_request_returns_401_when_auth_enabled(monkeypatch, mocked_backend):
    """不覆盖 get_current_user，验证真实依赖对缺失 token 的 401 行为。"""
    app = _build_app(
        monkeypatch,
        auth_enabled=True,
        user=None,
        repos=mocked_backend,
    )
    with TestClient(app) as client:
        response = client.post("/api/plan/create", json={"name": "no token"})

    assert response.status_code == 401


def test_auth_disabled_without_override_uses_anonymous_user(monkeypatch, mocked_backend):
    app = _build_app(
        monkeypatch,
        auth_enabled=False,
        user=None,
        repos=mocked_backend,
    )
    with TestClient(app) as client:
        response = client.post("/api/plan/create", json={"name": "anonymous"})

    assert response.status_code == 200


def _iter_dependency_calls(dependant):
    yield dependant.call
    for sub in dependant.dependencies:
        yield from _iter_dependency_calls(sub)


WRITE_GUARD_NAMES = {"require_admin_when_enabled", "require_scope_when_enabled"}


def _route_requires_write_guard(route) -> bool:
    return any(
        getattr(call, "__name__", None) in WRITE_GUARD_NAMES
        for call in _iter_dependency_calls(route.dependant)
    )


def test_all_owned_mutating_routes_require_write_guard_except_documented_read_only():
    modules = [
        plan_api,
        case_crud,
        case_flow,
        case_spec,
        case_import_export,
        case_authoring,
        pbx_log_api,
        notification_api,
        device_api,
        scenario_matrix_api,
    ]
    mutation_methods = {"POST", "PUT", "DELETE", "PATCH"}
    unguarded: set[tuple[str, str, str]] = set()
    for module in modules:
        module_name = module.__name__.rsplit(".", 1)[-1]
        for route in module.router.routes:
            methods = (route.methods or set()) & mutation_methods
            if not methods:
                continue
            if _route_requires_write_guard(route):
                continue
            for method in methods:
                unguarded.add((module_name, method, route.path))

    assert unguarded == READ_ONLY_MUTATION_EXEMPTIONS
