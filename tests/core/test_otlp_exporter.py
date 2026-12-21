"""标准库 OTLP/HTTP JSON 导出器测试（本地 http.server，无外网/新依赖）。"""

from __future__ import annotations

import contextlib
import json
import logging
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app.core import tracing
from app.core.tracing import (
    OTLP_KIND_INTERNAL,
    OTLP_SCOPE_NAME,
    OTLP_SCOPE_VERSION,
    OTLP_STATUS_CODE_ERROR,
    OTLP_STATUS_CODE_OK,
    build_otlp_payload,
    configure_tracing,
    flush_tracing,
    get_tracing_config,
    normalize_otlp_endpoint,
    parse_otlp_headers,
    reset_tracing,
    span_record_to_otlp_span,
    trace_span,
    tracing_stats,
)

pytestmark = pytest.mark.unit

_OTLP_ENV_KEYS = (
    "IPPBX_TRACING_ENABLED",
    "IPPBX_TRACE_LOG_PATH",
    "IPPBX_SERVICE_NAME",
    "IPPBX_OTLP_EXPORT_ENABLED",
    "IPPBX_OTLP_TRACES_ENDPOINT",
    "IPPBX_OTLP_SERVICE_NAME",
    "IPPBX_OTLP_EXPORT_TIMEOUT",
    "IPPBX_OTLP_HEADERS",
    "IPPBX_OTLP_QUEUE_SIZE",
)


@pytest.fixture(autouse=True)
def _clean_tracing(monkeypatch):
    for key in _OTLP_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    tracing.reset_tracing()
    yield
    tracing.reset_tracing()


class _Collector:
    """本地 OTLP HTTP collector：记录 POST 请求体/头，可配置状态码与延迟。"""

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
                try:
                    body = b"{}"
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


def _all_spans(collector: _Collector) -> list[dict]:
    spans: list[dict] = []
    for request in collector.requests:
        payload = request["json"] or {}
        for resource_span in payload.get("resourceSpans", []):
            for scope_span in resource_span.get("scopeSpans", []):
                spans.extend(scope_span.get("spans", []))
    return spans


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _exporter_threads() -> list[threading.Thread]:
    return [
        thread
        for thread in threading.enumerate()
        if thread.name == "ippbx-otlp-exporter" and thread.is_alive()
    ]


def _sample_record(**overrides) -> dict:
    record = {
        "trace_id": "0123456789abcdef0123456789abcdef",
        "span_id": "0123456789abcdef",
        "parent_span_id": None,
        "name": "sample-span",
        "service.name": "worker",
        "start_time_unix_nano": 1_700_000_000_000_000_000,
        "end_time_unix_nano": 1_700_000_000_012_345_678,
        "duration_ms": 12.346,
        "status": "ok",
        "attributes": {
            "case": "TC-1",
            "attempt": 42,
            "ratio": 1.5,
            "ok": True,
            "nested": {"a": 1},
            "items": [1, "x"],
            "nothing": None,
            "password": "topsecret",
            "authorization": "Bearer abcdefghijklmnop",
        },
    }
    record.update(overrides)
    return record


def test_build_otlp_payload_maps_fields_types_status_and_redacts():
    root = _sample_record()
    child = _sample_record(
        trace_id=root["trace_id"],
        span_id="fedcba9876543210",
        parent_span_id=root["span_id"],
        name="child-error",
        status="error",
        error_message="ValueError: boom password=hunter2 token=xyz123",
        attributes={"error.message": "boom", "retry": False},
    )

    payload = build_otlp_payload([root, child], service_name="ottl-svc")
    resource_spans = payload["resourceSpans"]
    assert len(resource_spans) == 1
    resource = resource_spans[0]
    assert resource["resource"]["attributes"] == [
        {"key": "service.name", "value": {"stringValue": "ottl-svc"}}
    ]
    scope_span = resource["scopeSpans"][0]
    assert scope_span["scope"] == {
        "name": OTLP_SCOPE_NAME,
        "version": OTLP_SCOPE_VERSION,
    }
    assert scope_span["scope"]["name"] == "ippbx-tracing"
    spans = scope_span["spans"]
    assert len(spans) == 2

    root_span = spans[0]
    assert root_span["traceId"] == root["trace_id"]
    assert root_span["spanId"] == root["span_id"]
    assert "parentSpanId" not in root_span
    assert root_span["name"] == "sample-span"
    assert root_span["kind"] == OTLP_KIND_INTERNAL == 1
    assert root_span["startTimeUnixNano"] == "1700000000000000000"
    assert root_span["endTimeUnixNano"] == "1700000000012345678"
    assert isinstance(root_span["startTimeUnixNano"], str)
    assert isinstance(root_span["endTimeUnixNano"], str)
    assert root_span["status"] == {"code": OTLP_STATUS_CODE_OK == 1}

    attrs = {item["key"]: item["value"] for item in root_span["attributes"]}
    assert attrs["case"] == {"stringValue": "TC-1"}
    assert attrs["attempt"] == {"intValue": "42"}
    assert attrs["ratio"] == {"doubleValue": 1.5}
    assert attrs["ok"] == {"boolValue": True}
    assert json.loads(attrs["nested"]["stringValue"]) == {"a": 1}
    assert json.loads(attrs["items"]["stringValue"]) == [1, "x"]
    assert attrs["nothing"] == {"stringValue": ""}
    assert attrs["password"] == {"stringValue": "***"}
    assert attrs["authorization"] == {"stringValue": "***"}

    child_span = spans[1]
    assert child_span["parentSpanId"] == root["span_id"]
    assert child_span["status"]["code"] == OTLP_STATUS_CODE_ERROR == 2
    assert "password=***" in child_span["status"]["message"]
    assert "hunter2" not in child_span["status"]["message"]
    assert "xyz123" not in child_span["status"]["message"]

    raw = json.dumps(payload, ensure_ascii=False)
    assert "topsecret" not in raw
    assert "hunter2" not in raw
    assert "xyz123" not in raw
    assert "abcdefghijklmnop" not in raw

    # 单条 span 转换与空输入。
    assert span_record_to_otlp_span(root)["spanId"] == root["span_id"]
    assert build_otlp_payload([], service_name="svc") == {"resourceSpans": []}


def test_endpoint_normalization_and_header_parsing():
    assert normalize_otlp_endpoint("") == ""
    assert (
        normalize_otlp_endpoint("http://collector:4318")
        == "http://collector:4318/v1/traces"
    )
    assert (
        normalize_otlp_endpoint("http://collector:4318/")
        == "http://collector:4318/v1/traces"
    )
    assert (
        normalize_otlp_endpoint("http://collector:4318/v1/traces")
        == "http://collector:4318/v1/traces"
    )
    assert (
        normalize_otlp_endpoint("http://collector:4318/v1/traces/")
        == "http://collector:4318/v1/traces"
    )
    assert (
        normalize_otlp_endpoint("https://collector/custom/")
        == "https://collector/custom/v1/traces"
    )

    json_headers = parse_otlp_headers(
        '{"Authorization": "Bearer abc", "X-Custom": "1"}'
    )
    assert json_headers == (("Authorization", "Bearer abc"), ("X-Custom", "1"))
    assert parse_otlp_headers({"X-A": "1", "x-a": "2", "X-B": "3"}) == (
        ("x-a", "2"),
        ("X-B", "3"),
    )
    assert parse_otlp_headers("X-A=1; X-B=2\nX-C=3") == (
        ("X-A", "1"),
        ("X-B", "2"),
        ("X-C", "3"),
    )
    assert parse_otlp_headers("not-json{") == ()
    assert parse_otlp_headers("") == ()


def test_otlp_export_posts_valid_payload_to_local_collector_and_writes_jsonl(
    tmp_path, caplog
):
    caplog.set_level(logging.DEBUG, logger="app.core.tracing")
    trace_file = tmp_path / "traces.jsonl"
    with _collector() as collector:
        configure_tracing(
            enabled=True,
            log_path=str(trace_file),
            service_name="worker",
            otlp_export_enabled=True,
            otlp_traces_endpoint=collector.base_url,
            otlp_service_name="otlp-svc",
            otlp_export_timeout=2.0,
            otlp_headers={
                "Authorization": "Bearer collector-secret",
                "X-Custom": "custom-value",
            },
            otlp_queue_size=16,
        )
        config = get_tracing_config()
        assert config.otlp_export_enabled is True
        assert config.otlp_service_name == "otlp-svc"
        assert config.otlp_headers == (
            ("Authorization", "Bearer collector-secret"),
            ("X-Custom", "custom-value"),
        )

        with trace_span(
            "parent", {"case": "c1", "password": "topsecret-spancase"}
        ) as parent:
            with trace_span("child", {"attempt": 2}):
                pass

        assert flush_tracing(timeout=2.0) is True
        assert _exporter_threads()

        # JSONL 回退仍正常写入（与 OTLP 双写）。
        records = _read_jsonl(trace_file)
        assert len(records) == 2
        assert {record["name"] for record in records} == {"parent", "child"}
        file_raw = trace_file.read_text(encoding="utf-8")
        assert "topsecret-spancase" not in file_raw

        # 本地 collector 收到 POST /v1/traces，Content-Type 正确，body 为合法 OTLP JSON。
        assert len(collector.requests) >= 1
        for request in collector.requests:
            assert request["method"] == "POST"
            assert request["path"] == "/v1/traces"
            assert request["headers"]["content-type"] == "application/json"
            assert request["headers"]["authorization"] == "Bearer collector-secret"
            assert request["headers"]["x-custom"] == "custom-value"
            assert isinstance(request["json"], dict)
            assert "resourceSpans" in request["json"]

        spans = _all_spans(collector)
        assert len(spans) == 2
        by_name = {span["name"]: span for span in spans}
        assert "parentSpanId" not in by_name["parent"]
        assert by_name["child"]["parentSpanId"] == by_name["parent"]["spanId"]
        assert by_name["child"]["traceId"] == by_name["parent"]["traceId"]
        for request in collector.requests:
            resource_attrs = request["json"]["resourceSpans"][0]["resource"]["attributes"]
            assert resource_attrs == [
                {"key": "service.name", "value": {"stringValue": "otlp-svc"}}
            ]
        assert parent.span_id == by_name["parent"]["spanId"]

        bodies = b"".join(request["raw"] for request in collector.requests).decode(
            "utf-8"
        )
        assert "topsecret-spancase" not in bodies
        assert "collector-secret" not in bodies
        assert "collector-secret" not in caplog.text

        stats = tracing_stats()
        assert stats["tracing_enabled"] is True
        assert stats["otlp_enabled"] is True
        assert stats["otlp_endpoint"] == collector.base_url + "/v1/traces"
        assert stats["otlp_service_name"] == "otlp-svc"
        assert stats["otlp_header_names"] == ["Authorization", "X-Custom"]
        assert stats["queue_capacity"] == 16
        assert stats["queue_size"] == 0
        assert stats["in_flight"] == 0
        assert stats["enqueued"] == 2
        assert stats["sent"] == 2
        assert stats["errors"] == 0
        assert stats["dropped"] == 0
        assert stats["worker_alive"] is True
        stats_raw = json.dumps(stats)
        assert "collector-secret" not in stats_raw
        assert "Bearer" not in stats_raw

        reset_tracing()
        assert not _exporter_threads()
        reset_stats = tracing_stats()
        assert reset_stats["worker_alive"] is False
        assert reset_stats["sent"] == 0


def test_env_config_with_empty_log_path_still_exports_and_redacts_headers(
    monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG, logger="app.core.tracing")
    with _collector() as collector:
        monkeypatch.setenv("IPPBX_TRACING_ENABLED", "true")
        monkeypatch.setenv("IPPBX_OTLP_EXPORT_ENABLED", "true")
        monkeypatch.setenv("IPPBX_OTLP_TRACES_ENDPOINT", collector.base_url + "/")
        monkeypatch.setenv("IPPBX_OTLP_SERVICE_NAME", "env-svc")
        monkeypatch.setenv("IPPBX_OTLP_EXPORT_TIMEOUT", "1.5")
        monkeypatch.setenv(
            "IPPBX_OTLP_HEADERS",
            '{"Authorization": "Bearer env-secret-token", "X-Env": "1"}',
        )
        reset_tracing()

        config = get_tracing_config()
        assert config.enabled is True
        assert config.log_path == ""
        assert config.otlp_export_enabled is True
        assert config.otlp_traces_endpoint == collector.base_url + "/"
        assert config.otlp_service_name == "env-svc"
        assert config.otlp_export_timeout == 1.5
        assert config.otlp_headers[0] == ("Authorization", "Bearer env-secret-token")

        with trace_span("env-span", {"ok": True, "token": "span-secret"}):
            pass

        assert flush_tracing(timeout=2.0) is True
        assert len(collector.requests) >= 1
        assert collector.requests[0]["path"] == "/v1/traces"
        assert collector.requests[0]["headers"]["content-type"] == "application/json"
        assert (
            collector.requests[0]["headers"]["authorization"]
            == "Bearer env-secret-token"
        )
        spans = _all_spans(collector)
        assert [span["name"] for span in spans] == ["env-span"]
        assert "env-secret-token" not in json.dumps(tracing_stats())
        assert "env-secret-token" not in caplog.text
        raw = collector.requests[0]["raw"].decode("utf-8")
        assert "env-secret-token" not in raw
        assert "span-secret" not in raw


def test_disabled_config_starts_no_thread_and_posts_nothing(tmp_path):
    with _collector() as collector:
        configure_tracing(
            enabled=False,
            log_path=str(tmp_path / "traces.jsonl"),
            otlp_export_enabled=True,
            otlp_traces_endpoint=collector.base_url,
            otlp_queue_size=4,
        )
        with trace_span("disabled-span", {"a": 1}):
            pass
        assert flush_tracing(timeout=0.2) is True
        assert not _exporter_threads()
        stats = tracing_stats()
        assert stats["tracing_enabled"] is False
        assert stats["otlp_enabled"] is False
        assert stats["enqueued"] == 0
        assert stats["worker_alive"] is False
        assert collector.requests == []

        # 仅配置 endpoint 不会自动启用（必须显式 otlp_export_enabled）。
        reset_tracing()
        configure_tracing(
            enabled=True,
            log_path=str(tmp_path / "traces.jsonl"),
            otlp_traces_endpoint=collector.base_url,
        )
        with trace_span("endpoint-only"):
            pass
        assert flush_tracing(timeout=0.2) is True
        assert not _exporter_threads()
        stats = tracing_stats()
        assert stats["tracing_enabled"] is True
        assert stats["otlp_enabled"] is False
        assert stats["enqueued"] == 0
        assert collector.requests == []


def test_collector_503_does_not_raise_and_increments_error_counter(caplog):
    caplog.set_level(logging.DEBUG, logger="app.core.tracing")
    with _collector(status=503) as collector:
        configure_tracing(
            enabled=True,
            log_path="",
            otlp_export_enabled=True,
            otlp_traces_endpoint=collector.base_url + "/v1/traces",
            otlp_export_timeout=1.0,
            otlp_headers={"Authorization": "Bearer failing-secret"},
        )
        result = None
        with trace_span("failing-export", {"password": "span-secret"}) as span:
            span.set_attribute("outcome", "passed")
            result = "business-ok"
        assert result == "business-ok"
        assert flush_tracing(timeout=2.0) is True

        stats = tracing_stats()
        assert stats["sent"] == 0
        assert stats["errors"] >= 1
        assert stats["dropped"] == 0
        assert stats["last_error"]
        assert "503" in stats["last_error"]
        assert "failing-secret" not in stats["last_error"]
        assert "failing-secret" not in caplog.text
        assert "failing-secret" not in json.dumps(stats)
        assert len(collector.requests) == 1
        raw = collector.requests[0]["raw"].decode("utf-8")
        assert "failing-secret" not in raw
        assert "span-secret" not in raw


def test_collector_timeout_is_non_blocking_and_increments_error_counter():
    with _collector(delay=0.4) as collector:
        configure_tracing(
            enabled=True,
            log_path="",
            otlp_export_enabled=True,
            otlp_traces_endpoint=collector.base_url,
            otlp_export_timeout=0.05,
            otlp_queue_size=8,
        )
        with trace_span("slow-span", {"a": 1}):
            pass
        # trace_span 立即返回；导出仍在进行时 flush(0) 不应等待/阻塞。
        assert flush_tracing(timeout=0.0) is False
        assert flush_tracing(timeout=2.0) is True
        stats = tracing_stats()
        assert stats["sent"] == 0
        assert stats["errors"] >= 1
        assert stats["last_error"]
        assert "Timeout" in stats["last_error"] or "timed out" in stats["last_error"]


class _FakeResponse:
    status = 200

    def read(self):
        return b""

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_bounded_queue_drops_oldest_and_flush_waits_for_in_flight(monkeypatch, tmp_path):
    started = threading.Event()
    release = threading.Event()
    paused = threading.Event()

    def fake_urlopen(request, timeout=None):
        assert request.full_url.endswith("/v1/traces")
        paused.set()
        started.set()
        release.wait(timeout=2.0)
        return _FakeResponse()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    configure_tracing(
        enabled=True,
        log_path=str(tmp_path / "drop-traces.jsonl"),
        otlp_export_enabled=True,
        otlp_traces_endpoint="http://collector.invalid:4318",
        otlp_export_timeout=1.0,
        otlp_queue_size=2,
    )
    try:
        with trace_span("first"):
            pass
        assert started.wait(timeout=1.0), "worker did not start exporting"
        assert paused.is_set()

        for index in range(10):
            with trace_span(f"queued-{index}"):
                pass

        stats = tracing_stats()
        assert stats["queue_capacity"] == 2
        assert stats["queue_size"] == 2
        assert stats["in_flight"] == 1
        assert stats["enqueued"] == 11
        assert stats["dropped"] == 8
        assert stats["sent"] == 0
        assert stats["errors"] == 0

        # flush 在超时内等不到 in-flight 完成应返回 False，而不是提前假装完成。
        assert flush_tracing(timeout=0.05) is False
    finally:
        release.set()

    assert flush_tracing(timeout=2.0) is True
    stats = tracing_stats()
    assert stats["sent"] == 3
    assert stats["dropped"] == 8
    assert stats["errors"] == 0
    assert stats["queue_size"] == 0
    assert stats["in_flight"] == 0
    assert tracing.get_current_span_ids() is None
