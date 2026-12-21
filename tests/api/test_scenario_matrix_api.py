"""固定场景矩阵 API 契约测试。"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import scenario_matrix_api
from app.main import AuthMiddleware, app

pytestmark = pytest.mark.unit


@pytest.fixture
def client():
    test_app = FastAPI()
    test_app.include_router(scenario_matrix_api.router)
    with TestClient(test_app) as test_client:
        yield test_client


def _case():
    return {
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


def test_route_is_registered_with_auth_middleware():
    assert "/api/scenario/matrix" in app.openapi()["paths"]
    assert any(middleware.cls is AuthMiddleware for middleware in app.user_middleware)


def test_get_matrix_returns_catalog_and_summary(client):
    response = client.get("/api/scenario/matrix")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["summary"]["call_paths"] == 17
    assert data["summary"]["call_cells"] == 211
    assert data["matrix"]["version"] == 1
    assert len(data["digest"]) == 64


def test_map_case_returns_atomic_flows(client):
    response = client.post("/api/scenario/map", json={"case": _case()})
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["paths"] == ["local.ip_ip"]
    assert data["flows"] == ["normal.caller_hangup", "normal.callee_hangup"]
    assert data["needs_split"] is True


def test_coverage_can_omit_mappings(client):
    response = client.post(
        "/api/scenario/coverage",
        json={"cases": [_case()], "include_mappings": False},
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["summary"]["call_cells_covered"] == 2
    assert "mappings" not in data
    assert data["missing_call_cells"]
