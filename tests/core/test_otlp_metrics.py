"""R-07 OTLP/HTTP JSON 指标导出器单元测试（本地 http.server，无外网/新依赖）。"""

from __future__ import annotations

import contextlib
import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.core.metrics import MetricsCollector
from app.core.otlp_metrics import (
    OTLP_AGGREGATION_TEMPORALITY_CUMULATIVE,
    OTLP_METRICS_SCOPE_NAME,
    OTLP_METRICS_SCOPE_VERSION,
    OTLP_METRICS_THREAD_NAME,
    OtlpMetricsExporter,
    build_otlp_metrics_payload,
    configure_otlp_metrics,
    flush_otlp_metrics,
    get_otlp_metrics_config,
    normalize_metrics_endpoint,
    otlp_metrics_stats,
    reset_otlp_metrics,
    start_otlp_metrics_exporter,
    stop_otlp_metrics_exporter,
)

pytestmark = pytest.mark.unit

_ENV_KEYS = (
    "IPPBX_OTLP_METRICS_ENABLED",
    "IPPBX_OTLP_METRICS_ENDPOINT",
    "IPPBX_OTLP_SERVICE_NAME",
    "IPPBX_OTLP_METRICS_INTERVAL",
    "IPPBX_OTLP_EXPORT_TIMEOUT",
    "IPPBX_OTLP_HEADERS",
    "IPPBX_METRICS_SNAPSHOT_DIR",
    "IPPBX_SERVICE_NAME",
)


@pytest.fixture(autouse=True)
def _clean_otlp_metrics(monkeypatch):
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    reset_otlp_metrics()
    yield
    reset_otlp_metrics()


class _Collector:
    """本地 OTLP HTTP collector：记录 POST 路径/请求头/JSON，可配置状态码与延迟。"""

    def __init__(self, *, status: int = 200, delay: float = 0.0):
        self.status = status
        self.delay = delay
        self.requests: list[dict] = []
        self._lock = threading.Lock()
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler API
                length = int(self.headers.get("Content-Length", "0") or 0)
                raw = self.rfile.read(length) if length > 0 else b""
                parsed = None
                if raw:
                    try:
                        parsed = json.loads(raw.decode("utf-8"))
                    except Exception:
                        parsed = None
                if outer.delay:
                    time.sleep(outer.delay)
                with outer._lock:
                    outer.requests.append(
                        {
                            "method": self.command,
                            "path": self.path,
                            "headers": {
                                key.lower(): value for key, value in self.headers.items()
                            },
                            "raw": raw,
                            "json": parsed,
                        }
                    )
                body = b"{}"
                try:
                    self.send_response(outer.status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def log_message(self, format, *args):  # noqa: A002 - 基类签名
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self._server.block_on_close = False
        self.port = self._server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        )
        self._thread.start()

    def count(self) -> int:
        with self._lock:
            return len(self.requests)

    def last(self) -> dict:
        with self._lock:
            return self.requests[-1]

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


@contextlib.contextmanager
def _collector(*, status: int = 200, delay: float = 0.0):
    collector = _Collector(status=status, delay=delay)
    try:
        yield collector
    finally:
        collector.close()


def _exporter_threads() -> list[threading.Thread]:
    return [
        thread
        for thread in threading.enumerate()
        if thread.name == OTLP_METRICS_THREAD_NAME and thread.is_alive()
    ]


def _wait_until(predicate, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


def _metric_map(payload: dict) -> dict[str, dict]:
    scope_metrics = payload["resourceMetrics"][0]["scopeMetrics"][0]
    return {metric["name"]: metric for metric in scope_metrics["metrics"]}


def _attrs(point: dict) -> dict[str, str]:
    result = {}
    for attribute in point["attributes"]:
        assert set(attribute["value"]) == {"stringValue"}
        result[attribute["key"]] = attribute["value"]["stringValue"]
    return result


def _sample_collector() -> MetricsCollector:
    collector = MetricsCollector(buckets=(0.1, 1.0), start_time=1_700_000_000.0)
    collector.inc_in_flight()
    collector.inc_in_flight()
    collector.observe_request("get", "/api/device/list", 200, 0.05)
    collector.observe_request("get", "/api/device/list", 200, 0.5)
    collector.observe_request("post", "/api/device/list", 500, 2.0)
    collector.dec_in_flight()
    collector.inc_execution_case("passed")
    collector.inc_execution_case("failed")
    collector.inc_execution("passed")
    collector.inc_execution("error")
    return collector


def test_env_config_defaults_and_overrides(monkeypatch):
    config = get_otlp_metrics_config()
    assert config.enabled is False
    assert config.endpoint == ""
    assert config.service_name == "ippbx-api"
    assert config.interval == 15.0
    assert config.timeout == 3.0
    assert config.headers == ()
    assert config.snapshot_dir == ""

    monkeypatch.setenv("IPPBX_OTLP_METRICS_ENABLED", "true")
    monkeypatch.setenv("IPPBX_OTLP_METRICS_ENDPOINT", "http://collector:4318/")
    monkeypatch.setenv("IPPBX_OTLP_SERVICE_NAME", "env-api")
    monkeypatch.setenv("IPPBX_OTLP_METRICS_INTERVAL", "0.25")
    monkeypatch.setenv("IPPBX_OTLP_EXPORT_TIMEOUT", "1.5")
    monkeypatch.setenv(
        "IPPBX_OTLP_HEADERS",
        '{"Authorization": "Bearer env-secret-token", "X-Env": "1"}',
    )
    monkeypatch.setenv("IPPBX_METRICS_SNAPSHOT_DIR", "/tmp/metrics-snap")
    monkeypatch.setenv("IPPBX_SERVICE_NAME", "demo-app")

    resolved = get_otlp_metrics_config()
    assert resolved.enabled is True
    assert resolved.endpoint == "http://collector:4318/"
    assert resolved.service_name == "env-api"
    assert resolved.interval == 0.25
    assert resolved.timeout == 1.5
    assert resolved.headers == (
        ("Authorization", "Bearer env-secret-token"),
        ("X-Env", "1"),
    )
    assert resolved.snapshot_dir == "/tmp/metrics-snap"
    assert resolved.app_name == "demo-app"
    assert "env-secret-token" not in repr(resolved)

    # 非法 interval/timeout 回落默认值，key=value 头格式也支持。
    monkeypatch.setenv("IPPBX_OTLP_METRICS_INTERVAL", "0")
    monkeypatch.setenv("IPPBX_OTLP_EXPORT_TIMEOUT", "-1")
    monkeypatch.setenv("IPPBX_OTLP_HEADERS", "X-A=1; X-B=2")
    fallback = get_otlp_metrics_config()
    assert fallback.interval == 15.0
    assert fallback.timeout == 3.0
    assert fallback.headers == (("X-A", "1"), ("X-B", "2"))


def test_endpoint_normalization_and_configure_headers_redaction():
    assert normalize_metrics_endpoint("") == ""
    assert (
        normalize_metrics_endpoint("http://collector:4318")
        == "http://collector:4318/v1/metrics"
    )
    assert (
        normalize_metrics_endpoint("http://collector:4318/")
        == "http://collector:4318/v1/metrics"
    )
    assert (
        normalize_metrics_endpoint("http://collector:4318/v1/metrics")
        == "http://collector:4318/v1/metrics"
    )
    assert (
        normalize_metrics_endpoint("http://collector:4318/v1/metrics/")
        == "http://collector:4318/v1/metrics"
    )
    assert (
        normalize_metrics_endpoint("https://collector/custom/")
        == "https://collector/custom/v1/metrics"
    )

    configured = configure_otlp_metrics(
        endpoint="http://collector:4318",
        headers={"Authorization": "Bearer top-secret", "X-Custom": "v"},
        interval=0.5,
        timeout=2.0,
        service_name="configured-api",
    )
    assert configured.enabled is False
    assert configured.service_name == "configured-api"
    assert configured.interval == 0.5
    assert configured.timeout == 2.0
    assert configured.headers == (
        ("Authorization", "Bearer top-secret"),
        ("X-Custom", "v"),
    )
    assert "top-secret" not in repr(configured)
    assert get_otlp_metrics_config() is configured


def test_build_otlp_metrics_payload_maps_all_metric_types():
    collector = _sample_collector()
    now = 1_700_000_010.5
    payload = build_otlp_metrics_payload(
        collector,
        service_name="otlp-api",
        now=now,
        app_name="IPPBX AutoTest Platform",
        app_version="2.0.0",
    )

    resource_metrics = payload["resourceMetrics"]
    assert len(resource_metrics) == 1
    resource = resource_metrics[0]
    assert resource["resource"]["attributes"] == [
        {"key": "service.name", "value": {"stringValue": "otlp-api"}}
    ]
    scope_metrics = resource["scopeMetrics"]
    assert len(scope_metrics) == 1
    assert scope_metrics[0]["scope"] == {
        "name": OTLP_METRICS_SCOPE_NAME,
        "version": OTLP_METRICS_SCOPE_VERSION,
    }

    metrics = _metric_map(payload)
    expected_names = {
        "ippbx_app_info",
        "ippbx_python_info",
        "ippbx_process_start_time_seconds",
        "ippbx_process_uptime_seconds",
        "ippbx_http_requests_in_flight",
        "ippbx_http_requests_total",
        "ippbx_http_request_duration_seconds",
        "ippbx_execution_cases_total",
        "ippbx_executions_total",
    }
    assert expected_names <= set(metrics)

    start_ns = "1700000000000000000"
    time_ns = "1700000010500000000"
    # 所有 dataPoint 时间戳必须是十进制整数字符串。
    for metric in metrics.values():
        for section in ("gauge", "sum", "histogram"):
            if section not in metric:
                continue
            for point in metric[section]["dataPoints"]:
                assert isinstance(point["startTimeUnixNano"], str)
                assert isinstance(point["timeUnixNano"], str)
                assert point["startTimeUnixNano"].isdigit()
                assert point["timeUnixNano"].isdigit()
                assert point["startTimeUnixNano"] == start_ns
                assert point["timeUnixNano"] == time_ns

    app_point = metrics["ippbx_app_info"]["gauge"]["dataPoints"][0]
    assert _attrs(app_point) == {
        "app": "IPPBX AutoTest Platform",
        "version": "2.0.0",
    }
    assert app_point["asInt"] == "1"

    python_point = metrics["ippbx_python_info"]["gauge"]["dataPoints"][0]
    assert set(_attrs(python_point)) == {"version", "implementation"}

    start_point = metrics["ippbx_process_start_time_seconds"]["gauge"]["dataPoints"][0]
    assert start_point["asDouble"] == 1_700_000_000.0
    uptime_point = metrics["ippbx_process_uptime_seconds"]["gauge"]["dataPoints"][0]
    assert uptime_point["asDouble"] == 10.5
    in_flight = metrics["ippbx_http_requests_in_flight"]["gauge"]["dataPoints"][0]
    assert in_flight["asInt"] == "1"

    requests = metrics["ippbx_http_requests_total"]["sum"]
    assert requests["isMonotonic"] is True
    assert requests["aggregationTemporality"] == OTLP_AGGREGATION_TEMPORALITY_CUMULATIVE == 1
    request_points = {
        (
            _attrs(point)["method"],
            _attrs(point)["route"],
            _attrs(point)["status"],
        ): point["asInt"]
        for point in requests["dataPoints"]
    }
    assert request_points == {
        ("GET", "/api/device/list", "200"): "2",
        ("POST", "/api/device/list", "500"): "1",
    }

    histogram = metrics["ippbx_http_request_duration_seconds"]["histogram"]
    assert histogram["aggregationTemporality"] == 1
    by_route = {
        (_attrs(point)["method"], _attrs(point)["route"]): point
        for point in histogram["dataPoints"]
    }
    get_hist = by_route[("GET", "/api/device/list")]
    assert get_hist["explicitBounds"] == [0.1, 1.0]
    assert get_hist["bucketCounts"] == ["1", "1", "0"]
    assert get_hist["count"] == "2"
    assert get_hist["sum"] == 0.55
    post_hist = by_route[("POST", "/api/device/list")]
    assert post_hist["bucketCounts"] == ["0", "0", "1"]
    assert post_hist["count"] == "1"
    assert post_hist["sum"] == 2.0

    cases = metrics["ippbx_execution_cases_total"]["sum"]
    assert cases["isMonotonic"] is True
    assert cases["aggregationTemporality"] == 1
    assert {
        _attrs(point)["status"]: point["asInt"] for point in cases["dataPoints"]
    } == {"failed": "1", "passed": "1"}
    executions = metrics["ippbx_executions_total"]["sum"]
    assert executions["isMonotonic"] is True
    assert executions["aggregationTemporality"] == 1
    assert {
        _attrs(point)["status"]: point["asInt"] for point in executions["dataPoints"]
    } == {"error": "1", "passed": "1"}

    # 序列化后为合法 JSON 且不含内部采集器私密状态。
    encoded = json.dumps(payload, ensure_ascii=False)
    assert "http_requests_total" in encoded
    assert "asInt" in encoded
    assert all(isinstance(point.get("asInt", "0"), str) for point in requests["dataPoints"])


def test_build_payload_merges_snapshots_without_double_counting_stale_or_self():
    local = MetricsCollector(start_time=1_700_000_000.0)
    local.inc_execution_case("passed")
    now = 1_700_000_010.0
    snapshots = [
        {
            "pid": 42,
            "service": "worker",
            "updated_at": now - 5,
            "metrics": {
                "execution_cases": {"passed": 2, "failed": 1, "WEIRD": 1},
                "executions": {"passed": 1},
            },
        },
        {
            # 与 local_pid + local_service 相同：跳过避免重复计数。
            "pid": 999,
            "service": "api",
            "updated_at": now - 1,
            "metrics": {"execution_cases": {"passed": 100}, "executions": {}},
        },
        {
            "pid": 43,
            "service": "worker",
            "updated_at": now - 500,
            "metrics": {"execution_cases": {"passed": 50}, "executions": {}},
        },
        {"pid": "bad", "service": "worker", "updated_at": "nope"},
        "not-a-dict",
    ]
    payload = build_otlp_metrics_payload(
        local,
        service_name="merged-api",
        now=now,
        snapshots=snapshots,
        local_pid=999,
        local_service="api",
        max_age_seconds=120,
    )
    metrics = _metric_map(payload)
    cases = {
        _attrs(point)["status"]: point["asInt"]
        for point in metrics["ippbx_execution_cases_total"]["sum"]["dataPoints"]
    }
    executions = {
        _attrs(point)["status"]: point["asInt"]
        for point in metrics["ippbx_executions_total"]["sum"]["dataPoints"]
    }
    assert cases == {"failed": "1", "other": "1", "passed": "3"}
    assert executions == {"passed": "1"}

    # 空采集器没有 HTTP 计数器/直方图数据点，不输出空指标；基础 gauge 仍在。
    empty_payload = build_otlp_metrics_payload(
        MetricsCollector(start_time=now), service_name="empty", now=now
    )
    empty_names = set(_metric_map(empty_payload))
    assert "ippbx_http_requests_total" not in empty_names
    assert "ippbx_http_request_duration_seconds" not in empty_names
    assert "ippbx_process_uptime_seconds" in empty_names


def test_exporter_posts_valid_payload_with_headers_and_redacted_stats(caplog):
    caplog.set_level(logging.DEBUG, logger="app.core.otlp_metrics")
    collector_source = _sample_collector()
    with _collector() as collector:
        exporter = start_otlp_metrics_exporter(
            collector_source,
            enabled=True,
            endpoint=collector.base_url + "/",
            service_name="otlp-api",
            interval=60.0,
            timeout=2.0,
            headers={
                "Authorization": "Bearer collector-secret",
                "X-Custom": "custom-value",
            },
            app_name="IPPBX AutoTest Platform",
            app_version="2.0.0",
        )
        assert exporter is not None
        assert _wait_until(
            lambda: collector.count() >= 1 and otlp_metrics_stats()["sent"] >= 1
        )

        # 相同配置重复调用幂等：同一实例、线程数仍为 1。
        again = start_otlp_metrics_exporter(
            collector_source,
            enabled=True,
            endpoint=collector.base_url + "/",
            service_name="otlp-api",
            interval=60.0,
            timeout=2.0,
            headers={
                "Authorization": "Bearer collector-secret",
                "X-Custom": "custom-value",
            },
            app_name="IPPBX AutoTest Platform",
            app_version="2.0.0",
        )
        assert again is exporter
        assert len(_exporter_threads()) == 1

        for request in collector.requests:
            assert request["method"] == "POST"
            assert request["path"] == "/v1/metrics"
            assert request["headers"]["content-type"] == "application/json"
            assert request["headers"]["authorization"] == "Bearer collector-secret"
            assert request["headers"]["x-custom"] == "custom-value"
            assert isinstance(request["json"], dict)
            assert "resourceMetrics" in request["json"]
            assert (
                request["json"]["resourceMetrics"][0]["resource"]["attributes"][0][
                    "value"
                ]["stringValue"]
                == "otlp-api"
            )
            assert "collector-secret" not in request["raw"].decode("utf-8")
            assert "Authorization" not in request["raw"].decode("utf-8")

        first_payload = collector.last()["json"]
        names = set(_metric_map(first_payload))
        assert "ippbx_http_requests_total" in names
        assert "ippbx_http_request_duration_seconds" in names
        assert "ippbx_execution_cases_total" in names

        stats = otlp_metrics_stats()
        assert stats["enabled"] is True
        assert stats["active"] is True
        assert stats["thread_alive"] is True
        assert stats["endpoint"] == collector.base_url + "/v1/metrics"
        assert stats["service_name"] == "otlp-api"
        assert stats["interval"] == 60.0
        assert stats["timeout"] == 2.0
        assert stats["header_names"] == ["Authorization", "X-Custom"]
        assert stats["sent"] >= 1
        assert stats["errors"] == 0
        assert stats["last_error"] is None
        stats_raw = json.dumps(stats)
        assert "collector-secret" not in stats_raw
        assert "Bearer" not in stats_raw

        before_flush = collector.count()
        assert flush_otlp_metrics(timeout=2.0) is True
        assert collector.count() == before_flush + 1
        stats_after_flush = otlp_metrics_stats()
        assert stats_after_flush["sent"] >= 2
        assert "collector-secret" not in caplog.text
        assert "collector-secret" not in json.dumps(stats_after_flush)

        stop_otlp_metrics_exporter()
        assert not exporter.is_alive
        assert not _exporter_threads()
        stopped = otlp_metrics_stats()
        assert stopped["active"] is False
        assert stopped["thread_alive"] is False
        assert "collector-secret" not in json.dumps(stopped)


def test_disabled_or_invalid_endpoint_starts_no_thread_and_posts_nothing(monkeypatch):
    with _collector() as collector:
        # 默认关闭：没有任何线程/请求。
        assert start_otlp_metrics_exporter() is None
        assert not _exporter_threads()
        assert collector.requests == []
        stats = otlp_metrics_stats()
        assert stats["enabled"] is False
        assert stats["active"] is False
        assert stats["sent"] == 0

        # 仅配置 endpoint 不会自动启用，必须显式打开开关。
        monkeypatch.setenv("IPPBX_OTLP_METRICS_ENDPOINT", collector.base_url)
        assert start_otlp_metrics_exporter() is None
        assert not _exporter_threads()
        assert collector.requests == []
        assert otlp_metrics_stats()["active"] is False

        # enabled=True 但 endpoint 非法：不启动线程。
        assert (
            start_otlp_metrics_exporter(
                enabled=True, endpoint="ftp://collector:4318", interval=0.05
            )
            is None
        )
        assert start_otlp_metrics_exporter(enabled=True, endpoint="") is None
        assert not _exporter_threads()
        assert collector.requests == []

        # 环境变量显式启用后按周期导出。
        monkeypatch.setenv("IPPBX_OTLP_METRICS_ENABLED", "true")
        exporter = start_otlp_metrics_exporter(interval=0.05, timeout=1.0)
        assert exporter is not None
        assert _wait_until(lambda: collector.count() >= 4, timeout=3.0)
        stop_otlp_metrics_exporter()
        assert not _exporter_threads()
        assert exporter.snapshot()["sent"] >= 4


def test_collector_503_does_not_raise_and_logs_are_rate_limited(caplog):
    caplog.set_level(logging.DEBUG, logger="app.core.otlp_metrics")
    with _collector(status=503) as collector:
        exporter = OtlpMetricsExporter(
            MetricsCollector(),
            endpoint=collector.base_url,
            interval=60.0,
            timeout=1.0,
            headers={"Authorization": "Bearer failing-secret"},
            log_rate_limit=60.0,
            auto_start=False,
        )
        for _ in range(5):
            assert exporter.export_once() is False

        stats = exporter.snapshot()
        assert stats["cycles"] == 5
        assert stats["sent"] == 0
        assert stats["errors"] == 5
        assert stats["consecutive_failures"] == 5
        assert stats["last_error"]
        assert "503" in stats["last_error"]
        assert "failing-secret" not in stats["last_error"]
        assert "failing-secret" not in json.dumps(stats)
        assert "failing-secret" not in caplog.text
        assert "failing-secret" not in repr(collector.requests[0]["raw"])
        # 60s 限流窗口内 5 次失败只产生 1 条 warning。
        warnings = [
            record
            for record in caplog.records
            if record.levelno >= logging.WARNING
            and "otlp metrics: export failed" in record.getMessage()
        ]
        assert len(warnings) == 1
        assert len(collector.requests) == 5

        # 网络失败（连接被拒绝/超时等）同样不抛出。
        broken = OtlpMetricsExporter(
            MetricsCollector(),
            endpoint="http://127.0.0.1:1/v1/metrics",
            timeout=0.05,
            auto_start=False,
        )
        assert broken.export_once() is False
        assert broken.snapshot()["errors"] == 1
        assert broken.snapshot()["last_error"]


def test_stats_redacts_header_values_and_endpoint_secrets():
    exporter = OtlpMetricsExporter(
        MetricsCollector(),
        endpoint="http://user:ExampleUrlsecret008@127.0.0.1:4318/v1/metrics?token=query-secret",
        headers={"Authorization": "Bearer header-secret"},
        auto_start=False,
    )
    stats = exporter.snapshot()
    raw = json.dumps(stats)
    assert "super-secret-pass" not in raw
    assert "query-secret" not in raw
    assert "header-secret" not in raw
    assert stats["header_names"] == ["Authorization"]
    assert stats["endpoint"].endswith("/v1/metrics?token=***")
    assert "user" in stats["endpoint"]


def test_exporter_merges_snapshot_dir_and_handles_missing_dir(tmp_path, monkeypatch):
    snapshot_collector = MetricsCollector()
    snapshot_collector.inc_execution_case("passed")
    snapshot_collector.write_snapshot(
        tmp_path / "worker-77.json", "worker", pid=77, now=time.time()
    )
    local = MetricsCollector()
    local.inc_execution_case("passed")
    local.inc_execution_case("failed")

    with _collector() as collector:
        exporter = OtlpMetricsExporter(
            local,
            endpoint=collector.base_url,
            snapshot_dir=str(tmp_path),
            timeout=1.0,
            auto_start=False,
        )
        assert exporter.export_once() is True
        payload = collector.last()["json"]
        metrics = _metric_map(payload)
        cases = {
            _attrs(point)["status"]: point["asInt"]
            for point in metrics["ippbx_execution_cases_total"]["sum"]["dataPoints"]
        }
        assert cases == {"failed": "1", "passed": "2"}

        # 目录不存在时仍按本地指标正常导出。
        missing = OtlpMetricsExporter(
            local,
            endpoint=collector.base_url,
            snapshot_dir=str(tmp_path / "missing"),
            timeout=1.0,
            auto_start=False,
        )
        assert missing.export_once() is True
        missing_cases = {
            _attrs(point)["status"]: point["asInt"]
            for point in _metric_map(collector.last()["json"])[
                "ippbx_execution_cases_total"
            ]["sum"]["dataPoints"]
        }
        assert missing_cases == {"failed": "1", "passed": "1"}


def test_flush_without_exporter_returns_true_and_reset_is_idempotent():
    assert flush_otlp_metrics(timeout=0.1) is True
    stop_otlp_metrics_exporter()
    reset_otlp_metrics()
    reset_otlp_metrics()
    assert otlp_metrics_stats()["active"] is False
    assert normalize_metrics_endpoint("ftp://bad") == "ftp://bad/v1/metrics"
