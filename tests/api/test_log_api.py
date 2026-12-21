"""FB02 日志查看 API：固定文件、过滤、限制、鉴权与安全错误响应。"""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import log_api
from app.api.exceptions import register_exception_handlers
from app.main import AuthMiddleware, app
from app.security import auth

pytestmark = pytest.mark.unit


@pytest.fixture
def log_file(tmp_path, monkeypatch):
    runtime_settings = SimpleNamespace(data_dir=str(tmp_path))
    monkeypatch.setattr(log_api, "get_settings", lambda: runtime_settings)
    path = tmp_path / "logs" / "app.log"
    path.parent.mkdir(parents=True)
    path.write_text("", encoding="utf-8")
    return path


@pytest.fixture
def client_factory(monkeypatch):
    monkeypatch.setattr(auth, "is_auth_enabled", lambda: True)
    monkeypatch.setattr(auth, "decode_token", lambda token: {"sub": "log-tester"})
    clients = []

    def create():
        test_app = FastAPI()
        register_exception_handlers(test_app)
        test_app.add_middleware(AuthMiddleware)
        test_app.include_router(log_api.router)
        client = TestClient(test_app)
        clients.append(client)
        return client

    yield create

    for client in clients:
        client.close()


def _line(index, level="INFO", message="event"):
    return f"2026-11-24 20:11:{index:02d},123 [app.test] {level}: {message}"


def _write_lines(path, lines):
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_logs_are_newest_first_and_limit_keeps_filtered_total(log_file, client_factory):
    lines = [_line(index, message=f"event-{index}") for index in range(4)]
    _write_lines(log_file, lines)
    client = client_factory()

    response = client.get("/api/logs", params={"limit": 2}, headers={"Authorization": "Bearer valid"})

    assert response.status_code == 200
    assert response.json() == {"lines": list(reversed(lines))[:2], "total": 4}


@pytest.mark.parametrize(
    "requested_level, stored_level",
    [("DEBUG", "DEBUG"), ("INFO", "INFO"), ("WARN", "WARNING"), ("ERROR", "ERROR")],
)
def test_level_filter_accepts_required_enum_and_warn_alias(
    log_file, client_factory, requested_level, stored_level
):
    lines = [
        _line(1, "DEBUG", "debug-event"),
        _line(2, "INFO", "info-event"),
        _line(3, "WARNING", "warn-event"),
        _line(4, "ERROR", "error-event"),
    ]
    _write_lines(log_file, lines)
    client = client_factory()

    response = client.get(
        "/api/logs",
        params={"level": requested_level},
        headers={"Authorization": "Bearer valid"},
    )

    assert response.status_code == 200
    assert response.json() == {"lines": [lines[["DEBUG", "INFO", "WARNING", "ERROR"].index(stored_level)]], "total": 1}


def test_keyword_filter_is_case_insensitive_and_combines_with_level(log_file, client_factory):
    matching = _line(2, "ERROR", "SIP Registration FAILED")
    lines = [
        _line(1, "INFO", "sip registration started"),
        matching,
        _line(3, "INFO", "unrelated event"),
    ]
    _write_lines(log_file, lines)
    client = client_factory()

    response = client.get(
        "/api/logs",
        params={"level": "ERROR", "keyword": "registration failed"},
        headers={"Authorization": "Bearer valid"},
    )

    assert response.status_code == 200
    assert response.json() == {"lines": [matching], "total": 1}


def test_default_limit_is_100_and_reports_all_matching_lines(log_file, client_factory):
    lines = [_line(index % 60, message=f"event-{index}") for index in range(105)]
    _write_lines(log_file, lines)
    client = client_factory()

    response = client.get("/api/logs", headers={"Authorization": "Bearer valid"})

    assert response.status_code == 200
    assert response.json() == {"lines": list(reversed(lines))[:100], "total": 105}


@pytest.mark.parametrize("limit", [1, 1000])
def test_limit_accepts_inclusive_boundaries(log_file, client_factory, limit):
    lines = [_line(index % 60) for index in range(limit)]
    _write_lines(log_file, lines)
    client = client_factory()

    response = client.get(
        "/api/logs", params={"limit": limit}, headers={"Authorization": "Bearer valid"}
    )

    assert response.status_code == 200
    assert len(response.json()["lines"]) == limit
    assert response.json()["total"] == limit


@pytest.mark.parametrize(
    "params",
    [
        {"level": "WARNING"},
        {"level": "TRACE"},
        {"limit": 0},
        {"limit": 1001},
        {"limit": "not-an-integer"},
    ],
)
def test_invalid_filters_return_validation_error(log_file, client_factory, params):
    client = client_factory()

    response = client.get("/api/logs", params=params, headers={"Authorization": "Bearer valid"})

    assert response.status_code == 422
    assert response.json()["code"] == 422


def test_request_cannot_choose_log_path(log_file, client_factory):
    fixed_line = _line(1, "INFO", "fixed-file-only")
    _write_lines(log_file, [fixed_line])
    client = client_factory()

    response = client.get(
        "/api/logs",
        params={"path": "/etc/passwd", "file": "../../secret", "filename": "other.log"},
        headers={"Authorization": "Bearer valid"},
    )

    assert response.status_code == 200
    assert response.json() == {"lines": [fixed_line], "total": 1}
    assert "/etc/passwd" not in response.text


def test_missing_log_file_returns_explicit_empty_result(tmp_path, monkeypatch, client_factory):
    monkeypatch.setattr(log_api, "get_settings", lambda: SimpleNamespace(data_dir=str(tmp_path)))
    client = client_factory()

    response = client.get("/api/logs", headers={"Authorization": "Bearer valid"})

    assert response.status_code == 200
    assert response.json() == {"lines": [], "total": 0}


def test_read_failure_returns_generic_5xx_without_path(log_file, client_factory):
    log_file.unlink()
    log_file.mkdir()
    client = client_factory()

    response = client.get("/api/logs", headers={"Authorization": "Bearer valid"})

    assert response.status_code == 500
    assert response.json()["code"] == 500
    assert response.json()["message"] == "Unable to read application logs"
    assert str(log_file) not in response.text
    assert str(log_file.parent) not in response.text
    assert "app.log" not in response.text


def test_logs_endpoint_requires_authentication(log_file, client_factory):
    _write_lines(log_file, [_line(1)])
    client = client_factory()

    response = client.get("/api/logs")

    assert response.status_code == 401
    assert response.json() == {
        "code": 401,
        "message": "Missing or invalid Authorization header",
        "data": None,
    }


def test_logs_route_is_registered_on_main_app_under_auth_middleware():
    schema = app.openapi()
    operation = schema["paths"]["/api/logs"]["get"]
    parameters = {parameter["name"]: parameter for parameter in operation["parameters"]}
    level_schema = parameters["level"]["schema"]
    level_refs = [option["$ref"] for option in level_schema.get("anyOf", []) if "$ref" in option]
    if "$ref" in level_schema:
        level_refs.append(level_schema["$ref"])
    assert len(level_refs) == 1
    level_schema = schema["components"]["schemas"][level_refs[0].rsplit("/", 1)[-1]]

    assert set(parameters) == {"level", "keyword", "limit"}
    assert level_schema["enum"] == ["DEBUG", "INFO", "WARN", "ERROR"]
    assert parameters["limit"]["schema"]["minimum"] == 1
    assert parameters["limit"]["schema"]["maximum"] == 1000
    assert parameters["limit"]["schema"]["default"] == 100
    assert any(middleware.cls is AuthMiddleware for middleware in app.user_middleware)
