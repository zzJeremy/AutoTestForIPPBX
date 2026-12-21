"""路由快照：防止 API-03 双前缀/重复路由回归。"""

import pytest

from app.main import app

pytestmark = pytest.mark.unit


def _paths() -> set[str]:
    return set(app.openapi()["paths"])


def test_case_routes_have_single_prefix():
    paths = _paths()
    expected = [
        "/api/case/list",
        "/api/case/dropdowns",
        "/api/case/import",
        "/api/case/template",
    ]

    for path in expected:
        assert path in paths

    assert not any(path.startswith("/api/case/api/case/") for path in paths)


def test_core_routes_present():
    paths = _paths()
    expected = [
        "/api/device/health-check",
        "/api/test/run",
        "/api/test/results/{execution_id}",
        "/api/report/results/{execution_id}",
        "/api/auth/login",
        "/health",
    ]

    for path in expected:
        assert path in paths
