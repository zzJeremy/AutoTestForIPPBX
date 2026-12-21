"""R-07 指标端点与中间件 HTTP 行为测试。"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.api import metrics_api
from app.core import metrics as metrics_module
from app.core.metrics import MetricsCollector, MetricsMiddleware
from app.security import auth as auth_module

pytestmark = pytest.mark.unit


@pytest.fixture
def collector(monkeypatch):
    fresh = MetricsCollector(start_time=time.time() - 5)
    monkeypatch.setattr(metrics_module, "_default_collector", fresh)
    return fresh


@pytest.fixture
def settings_factory(monkeypatch):
    def install(**overrides):
        values = {
            "app_name": "IPPBX AutoTest Platform",
            "app_version": "2.0.0",
            "metrics_enabled": True,
            "metrics_public": True,
            **overrides,
        }
        monkeypatch.setattr(metrics_api, "get_settings", lambda: SimpleNamespace(**values))
        return values

    return install


def test_health_then_metrics_returns_prometheus_text(collector, settings_factory):
    from app.main import app

    settings_factory(metrics_enabled=True, metrics_public=True)
    client = TestClient(app)

    health = client.get("/health")
    assert health.status_code == 200

    response = client.get("/metrics")
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/plain; version=0.0.4; charset=utf-8"
    body = response.text
    assert "# TYPE ippbx_http_requests_total counter" in body
    assert 'ippbx_http_requests_total{method="GET",route="/health",status="200"}' in body
    assert "ippbx_process_uptime_seconds" in body
    assert 'ippbx_app_info{app="IPPBX AutoTest Platform",version="2.0.0"} 1' in body
    # /metrics 自身不记录，避免抓取自噪声
    assert 'route="/metrics"' not in body


def test_metrics_can_disable_endpoint(collector, settings_factory):
    from app.main import app

    settings_factory(metrics_enabled=False)
    client = TestClient(app)

    response = client.get("/metrics")
    assert response.status_code == 404


def test_metrics_public_default_allows_scrape_with_auth_enabled(collector, settings_factory, monkeypatch):
    from app.main import app

    settings_factory(metrics_public=True)
    monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: True)
    client = TestClient(app)

    response = client.get("/metrics")
    assert response.status_code == 200
    assert "ippbx_http_requests_in_flight" in response.text


def test_metrics_non_public_requires_admin_token_when_auth_enabled(collector, settings_factory, monkeypatch):
    from app.main import app

    settings_factory(metrics_public=False)
    monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: True)
    monkeypatch.setattr(
        auth_module,
        "decode_token",
        lambda token: {"sub": "admin", "role": "admin"}
        if token == "admin-token"
        else {"sub": "operator", "role": "operator"},
    )
    client = TestClient(app)

    missing = client.get("/metrics")
    assert missing.status_code == 401
    assert missing.headers.get("WWW-Authenticate") == "Bearer"

    operator = client.get("/metrics", headers={"Authorization": "Bearer operator-token"})
    assert operator.status_code == 403

    admin = client.get("/metrics", headers={"Authorization": "Bearer admin-token"})
    assert admin.status_code == 200
    assert "ippbx_http_requests_total" in admin.text

    def raise_invalid(token):
        raise auth_module.InvalidTokenError("expired")

    monkeypatch.setattr(auth_module, "decode_token", raise_invalid)
    invalid = client.get("/metrics", headers={"Authorization": "Bearer bad-token"})
    assert invalid.status_code == 401


def test_metrics_non_public_allows_when_auth_disabled(collector, settings_factory, monkeypatch):
    from app.main import app

    settings_factory(metrics_public=False)
    monkeypatch.setattr(auth_module, "is_auth_enabled", lambda: False)
    client = TestClient(app)

    response = client.get("/metrics")
    assert response.status_code == 200


def _middleware_app(collector, *, failing_route: bool = True) -> FastAPI:
    test_app = FastAPI()
    test_app.add_middleware(
        MetricsMiddleware,
        collector_getter=lambda: collector,
        is_enabled=lambda: True,
    )

    @test_app.get("/ok")
    async def ok():
        return {"status": "ok"}

    @test_app.get("/missing")
    async def missing():
        raise HTTPException(status_code=404, detail="not found")

    if failing_route:

        @test_app.get("/boom")
        async def boom():
            raise RuntimeError("boom")

    return test_app


def test_middleware_records_status_route_and_exception_path(collector):
    test_app = _middleware_app(collector)
    client = TestClient(test_app, raise_server_exceptions=False)

    assert client.get("/ok").status_code == 200
    assert client.get("/missing").status_code == 404
    assert client.get("/boom").status_code == 500
    assert client.get("/totally/unknown/path").status_code == 404

    output = collector.render()
    assert 'ippbx_http_requests_total{method="GET",route="/ok",status="200"} 1' in output
    assert 'ippbx_http_requests_total{method="GET",route="/missing",status="404"} 1' in output
    assert 'ippbx_http_requests_total{method="GET",route="/boom",status="500"} 1' in output
    assert 'ippbx_http_requests_total{method="GET",route="unmatched",status="404"} 1' in output
    assert "ippbx_http_requests_in_flight 0" in output


def test_middleware_never_breaks_request_when_collector_fails():
    class BrokenCollector:
        def inc_in_flight(self):
            raise RuntimeError("metrics down")

        def dec_in_flight(self):
            raise RuntimeError("metrics down")

        def observe_request(self, *args, **kwargs):
            raise RuntimeError("metrics down")

    test_app = FastAPI()
    test_app.add_middleware(
        MetricsMiddleware,
        collector_getter=lambda: BrokenCollector(),
        is_enabled=lambda: True,
    )

    @test_app.get("/ok")
    async def ok():
        return {"status": "ok"}

    client = TestClient(test_app)
    response = client.get("/ok")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_metrics_endpoint_exposes_execution_business_metrics(collector, settings_factory):
    from app.main import app

    settings_factory(metrics_enabled=True, metrics_public=True)
    metrics_module.get_metrics().inc_execution_case("passed")
    metrics_module.get_metrics().inc_execution_case("passed")
    metrics_module.get_metrics().inc_execution_case("failed")
    metrics_module.get_metrics().inc_execution("passed")
    metrics_module.get_metrics().inc_execution("cancelled")
    client = TestClient(app)

    response = client.get("/metrics")
    assert response.status_code == 200
    body = response.text
    assert "# TYPE ippbx_execution_cases_total counter" in body
    assert "# TYPE ippbx_executions_total counter" in body
    assert 'ippbx_execution_cases_total{status="passed"} 2' in body
    assert 'ippbx_execution_cases_total{status="failed"} 1' in body
    assert 'ippbx_executions_total{status="passed"} 1' in body
    assert 'ippbx_executions_total{status="cancelled"} 1' in body
    assert 'ippbx_http_requests_total{method="GET",route="/health"' not in body


def test_middleware_skips_metrics_path(collector, monkeypatch):
    test_app = _middleware_app(collector, failing_route=False)
    test_app.include_router(metrics_api.router)
    monkeypatch.setattr(
        metrics_api,
        "get_settings",
        lambda: SimpleNamespace(
            app_name="test",
            app_version="1",
            metrics_enabled=True,
            metrics_public=True,
        ),
    )
    client = TestClient(test_app)

    assert client.get("/metrics").status_code == 200
    assert "route=\"/metrics\"" not in collector.render()


def test_metrics_endpoint_merges_worker_snapshots(collector, settings_factory, tmp_path):
    from app.main import app

    now = time.time()
    worker = MetricsCollector()
    worker.inc_execution_case("passed")
    worker.inc_execution_case("passed")
    worker.inc_execution_case("failed")
    worker.inc_execution("passed")
    worker.write_snapshot(tmp_path / "worker-101.json", "worker", pid=101, now=now)

    stale = MetricsCollector()
    stale.inc_execution_case("passed")
    stale.write_snapshot(
        tmp_path / "worker-stale.json", "worker", pid=102, now=now - 999
    )

    # 本地 api 快照（同 service 且同 pid）不应重复累加。
    local_snapshot = MetricsCollector()
    local_snapshot.inc_execution_case("passed")
    local_snapshot.write_snapshot(
        tmp_path / "api-self.json", "api", pid=metrics_api.os.getpid(), now=now
    )

    (tmp_path / "corrupt.json").write_text("{broken", encoding="utf-8")

    collector.inc_execution_case("passed")
    collector.inc_execution("failed")
    settings_factory(
        metrics_enabled=True,
        metrics_public=True,
        metrics_snapshot_dir=str(tmp_path),
    )
    client = TestClient(app)

    response = client.get("/metrics")
    assert response.status_code == 200
    body = response.text
    assert 'ippbx_execution_cases_total{status="passed"} 3' in body
    assert 'ippbx_execution_cases_total{status="failed"} 1' in body
    assert 'ippbx_executions_total{status="passed"} 1' in body
    assert 'ippbx_executions_total{status="failed"} 1' in body
    assert "# TYPE ippbx_execution_cases_total counter" in body


def test_metrics_endpoint_falls_back_to_local_when_snapshot_load_fails(
    collector, settings_factory, monkeypatch
):
    from app.main import app

    settings_factory(
        metrics_enabled=True,
        metrics_public=True,
        metrics_snapshot_dir="/tmp/does-not-matter",
    )

    def explode(*args, **kwargs):
        raise RuntimeError("snapshot load failed")

    monkeypatch.setattr(metrics_api, "load_snapshots", explode)
    collector.inc_execution_case("passed")
    client = TestClient(app)

    response = client.get("/metrics")
    assert response.status_code == 200
    assert 'ippbx_execution_cases_total{status="passed"} 1' in response.text
