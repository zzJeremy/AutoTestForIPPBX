"""R-07 follow-up OTLP/HTTP JSON 日志导出器单元测试（本地 http.server，无外网/新依赖）。"""

from __future__ import annotations

import contextlib
import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.core import tracing
from app.core.otlp_logs import (
    MAX_LOGS_BODY_LENGTH,
    OTLP_LOGS_SCOPE_NAME,
    OTLP_LOGS_SCOPE_VERSION,
    OTLP_LOGS_THREAD_NAME,
    OtlpLogHandler,
    OtlpLogsExporter,
    build_log_record,
    build_otlp_logs_payload,
    configure_otlp_logs,
    emit_log,
    flush_otlp_logs,
    get_otlp_logs_config,
    normalize_logs_endpoint,
    otlp_logs_stats,
    reset_otlp_logs,
    start_otlp_logs_exporter,
    stop_otlp_logs_exporter,
)

pytestmark = pytest.mark.unit

_ENV_KEYS = (
    "IPPBX_OTLP_LOGS_ENABLED",
    "IPPBX_OTLP_LOGS_ENDPOINT",
    "IPPBX_OTLP_SERVICE_NAME",
    "IPPBX_OTLP_EXPORT_TIMEOUT",
    "IPPBX_OTLP_HEADERS",
    "IPPBX_OTLP_LOGS_QUEUE_SIZE",
    "IPPBX_OTLP_LOGS_LEVEL",
)


@pytest.fixture(autouse=True)
def _clean_otlp_logs(monkeypatch):
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    reset_otlp_logs()
    yield
    reset_otlp_logs()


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

    def all_records(self) -> list[dict]:
        records: list[dict] = []
        with self._lock:
            requests = list(self.requests)
        for request in requests:
            payload = request.get("json") or {}
            for resource_logs in payload.get("resourceLogs", []):
                for scope_logs in resource_logs.get("scopeLogs", []):
                    records.extend(scope_logs.get("logRecords", []))
        return records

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
        if thread.name == OTLP_LOGS_THREAD_NAME and thread.is_alive()
    ]


def _wait_until(predicate, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


def _attr_map(record: dict) -> dict[str, dict]:
    return {attribute["key"]: attribute["value"] for attribute in record["attributes"]}


def test_env_config_defaults_and_overrides(monkeypatch):
    config = get_otlp_logs_config()
    assert config.enabled is False
    assert config.endpoint == ""
    assert config.service_name == "ippbx-api"
    assert config.timeout == 3.0
    assert config.headers == ()
    assert config.queue_size == 1024
    assert config.min_level == ""

    monkeypatch.setenv("IPPBX_OTLP_LOGS_ENABLED", "true")
    monkeypatch.setenv("IPPBX_OTLP_LOGS_ENDPOINT", "http://collector:4318/")
    monkeypatch.setenv("IPPBX_OTLP_SERVICE_NAME", "env-logs")
    monkeypatch.setenv("IPPBX_OTLP_EXPORT_TIMEOUT", "1.5")
    monkeypatch.setenv(
        "IPPBX_OTLP_HEADERS",
        '{"Authorization": "Bearer env-secret-token", "X-Env": "1"}',
    )
    monkeypatch.setenv("IPPBX_OTLP_LOGS_QUEUE_SIZE", "7")
    monkeypatch.setenv("IPPBX_OTLP_LOGS_LEVEL", "warning")

    resolved = get_otlp_logs_config()
    assert resolved.enabled is True
    assert resolved.endpoint == "http://collector:4318/"
    assert resolved.service_name == "env-logs"
    assert resolved.timeout == 1.5
    assert resolved.headers == (
        ("Authorization", "Bearer env-secret-token"),
        ("X-Env", "1"),
    )
    assert resolved.queue_size == 7
    assert resolved.min_level == "WARN"
    assert "env-secret-token" not in repr(resolved)
    assert "collector:4318" not in repr(resolved)

    # 非法 timeout/queue size 回落默认值；key=value 头格式与数字级别也支持。
    monkeypatch.setenv("IPPBX_OTLP_EXPORT_TIMEOUT", "-1")
    monkeypatch.setenv("IPPBX_OTLP_LOGS_QUEUE_SIZE", "0")
    monkeypatch.setenv("IPPBX_OTLP_LOGS_LEVEL", "13")
    monkeypatch.setenv("IPPBX_OTLP_HEADERS", "X-A=1; X-B=2")
    fallback = get_otlp_logs_config()
    assert fallback.timeout == 3.0
    assert fallback.queue_size == 1024
    assert fallback.min_level == "WARN"
    assert fallback.headers == (("X-A", "1"), ("X-B", "2"))

    monkeypatch.setenv("IPPBX_OTLP_LOGS_LEVEL", "bogus")
    assert get_otlp_logs_config().min_level == ""


def test_endpoint_normalization_and_configure_headers_redaction():
    assert normalize_logs_endpoint("") == ""
    assert (
        normalize_logs_endpoint("http://collector:4318")
        == "http://collector:4318/v1/logs"
    )
    assert (
        normalize_logs_endpoint("http://collector:4318/")
        == "http://collector:4318/v1/logs"
    )
    assert (
        normalize_logs_endpoint("http://collector:4318/v1/logs")
        == "http://collector:4318/v1/logs"
    )
    assert (
        normalize_logs_endpoint("http://collector:4318/v1/logs/")
        == "http://collector:4318/v1/logs"
    )
    assert (
        normalize_logs_endpoint("https://collector/custom/")
        == "https://collector/custom/v1/logs"
    )

    configured = configure_otlp_logs(
        endpoint="http://collector:4318",
        headers={"Authorization": "Bearer top-secret", "X-Custom": "v"},
        timeout=2.0,
        service_name="configured-logs",
        queue_size=32,
        min_level="debug",
    )
    assert configured.enabled is False
    assert configured.service_name == "configured-logs"
    assert configured.timeout == 2.0
    assert configured.queue_size == 32
    assert configured.min_level == "DEBUG"
    assert configured.headers == (
        ("Authorization", "Bearer top-secret"),
        ("X-Custom", "v"),
    )
    assert "top-secret" not in repr(configured)
    assert get_otlp_logs_config() is configured

    reset_otlp_logs()
    reset_otlp_logs()
    assert get_otlp_logs_config().enabled is False
    assert get_otlp_logs_config().headers == ()


def test_payload_structure_types_int64_severity_trace_and_attributes(monkeypatch):
    monkeypatch.setattr(
        tracing, "get_current_span_ids", lambda: ("a" * 32, "b" * 16)
    )
    record = build_log_record(
        "INFO",
        "hello logs",
        attributes={
            "user_id": 42,
            "ok": True,
            "ratio": 1.5,
            "note": "value",
            "password": "should-be-redacted",
        },
        trace_id="0123456789abcdef0123456789ABCDEF",
        span_id="0123456789ABCDEF",
        timestamp=1_700_000_000.25,
    )
    assert record["severityNumber"] == 9
    assert record["severityText"] == "INFO"
    assert record["timeUnixNano"] == "1700000000250000000"
    assert record["observedTimeUnixNano"].isdigit()
    assert record["body"] == {"stringValue": "hello logs"}
    assert record["traceId"] == "0123456789abcdef0123456789abcdef"
    assert record["spanId"] == "0123456789abcdef"
    attrs = _attr_map(record)
    assert attrs["user_id"] == {"intValue": "42"}
    assert attrs["ok"] == {"boolValue": True}
    assert attrs["ratio"] == {"doubleValue": 1.5}
    assert attrs["note"] == {"stringValue": "value"}
    assert attrs["password"] == {"stringValue": "***"}
    assert attrs["trace_id"] == {"stringValue": "0123456789abcdef0123456789ABCDEF"}
    assert attrs["span_id"] == {"stringValue": "0123456789ABCDEF"}

    # 级别映射与别名。
    assert build_log_record("DEBUG", "d")["severityNumber"] == 5
    assert build_log_record("WARNING", "w")["severityNumber"] == 13
    assert build_log_record("WARNING", "w")["severityText"] == "WARN"
    assert build_log_record("ERROR", "e")["severityNumber"] == 17
    assert build_log_record("CRITICAL", "f")["severityNumber"] == 21

    # 上下文 trace/span id 自动回填，且顶层合法 32/16 hex。
    contextual = build_log_record("INFO", "ctx")
    assert contextual["traceId"] == "a" * 32
    assert contextual["spanId"] == "b" * 16
    ctx_attrs = _attr_map(contextual)
    assert ctx_attrs["trace_id"] == {"stringValue": "a" * 32}
    assert ctx_attrs["span_id"] == {"stringValue": "b" * 16}

    # 非法 hex 只保留属性，不写顶层 traceId/spanId。
    invalid = build_log_record("INFO", "bad", trace_id="not-hex", span_id="zz")
    assert "traceId" not in invalid
    assert "spanId" not in invalid
    invalid_attrs = _attr_map(invalid)
    assert invalid_attrs["trace_id"] == {"stringValue": "not-hex"}
    assert invalid_attrs["span_id"] == {"stringValue": "zz"}

    # body 截断、敏感信息脱敏；敏感属性 key 脱敏。
    long_record = build_log_record(
        "ERROR",
        "x" * (MAX_LOGS_BODY_LENGTH * 3),
        attributes={"token": "attr-secret-token"},
    )
    body = long_record["body"]["stringValue"]
    assert len(body) <= MAX_LOGS_BODY_LENGTH
    assert body.endswith("...[truncated]")
    assert _attr_map(long_record)["token"] == {"stringValue": "***"}

    secret_record = build_log_record(
        "ERROR", "Authorization: Bearer very-secret-bearer password=hunter2value"
    )
    secret_body = secret_record["body"]["stringValue"]
    assert "very-secret-bearer" not in secret_body
    assert "hunter2value" not in secret_body
    assert "***" in secret_body

    payload = build_otlp_logs_payload(
        [record, contextual], service_name="otlp-logs-service"
    )
    resource_logs = payload["resourceLogs"]
    assert len(resource_logs) == 1
    assert resource_logs[0]["resource"]["attributes"] == [
        {"key": "service.name", "value": {"stringValue": "otlp-logs-service"}}
    ]
    scope_logs = resource_logs[0]["scopeLogs"]
    assert len(scope_logs) == 1
    assert scope_logs[0]["scope"] == {
        "name": OTLP_LOGS_SCOPE_NAME,
        "version": OTLP_LOGS_SCOPE_VERSION,
    }
    assert scope_logs[0]["scope"]["name"] == "ippbx-logs"
    assert scope_logs[0]["scope"]["version"] == "1.0.0"
    assert len(scope_logs[0]["logRecords"]) == 2
    for item in scope_logs[0]["logRecords"]:
        assert isinstance(item["timeUnixNano"], str) and item["timeUnixNano"].isdigit()
        assert isinstance(item["observedTimeUnixNano"], str)
        assert item["observedTimeUnixNano"].isdigit()
        assert isinstance(item["severityNumber"], int)
    assert build_otlp_logs_payload([]) == {"resourceLogs": []}

    encoded = json.dumps(payload, ensure_ascii=False)
    assert "very-secret-bearer" not in encoded
    assert "should-be-redacted" not in encoded


def test_exporter_posts_valid_payload_with_headers_and_redacted_stats(caplog):
    caplog.set_level(logging.DEBUG, logger="app.core.otlp_logs")
    with _collector() as collector:
        exporter = start_otlp_logs_exporter(
            enabled=True,
            endpoint=collector.base_url + "/",
            service_name="otlp-logs",
            timeout=2.0,
            headers={
                "Authorization": "Bearer collector-secret",
                "X-Custom": "custom-header-value",
            },
        )
        assert exporter is not None
        assert emit_log(
            "INFO",
            "exporter hello",
            attributes={"component": "api", "count": 3},
            trace_id="f" * 32,
            span_id="1" * 16,
        ) is True

        again = start_otlp_logs_exporter(
            enabled=True,
            endpoint=collector.base_url + "/",
            service_name="otlp-logs",
            timeout=2.0,
            headers={
                "Authorization": "Bearer collector-secret",
                "X-Custom": "custom-header-value",
            },
        )
        assert again is exporter
        assert len(_exporter_threads()) == 1
        assert _wait_until(lambda: collector.count() >= 1)
        assert flush_otlp_logs(timeout=2.0) is True

        request = collector.requests[0]
        assert request["method"] == "POST"
        assert request["path"] == "/v1/logs"
        assert request["headers"]["content-type"] == "application/json"
        assert request["headers"]["authorization"] == "Bearer collector-secret"
        assert request["headers"]["x-custom"] == "custom-header-value"
        payload = request["json"]
        assert isinstance(payload, dict)
        resource_logs = payload["resourceLogs"][0]
        assert resource_logs["resource"]["attributes"] == [
            {"key": "service.name", "value": {"stringValue": "otlp-logs"}}
        ]
        scope_logs = resource_logs["scopeLogs"][0]
        assert scope_logs["scope"] == {
            "name": "ippbx-logs",
            "version": "1.0.0",
        }
        log_record = scope_logs["logRecords"][0]
        assert log_record["body"] == {"stringValue": "exporter hello"}
        assert log_record["severityNumber"] == 9
        assert log_record["severityText"] == "INFO"
        attrs = _attr_map(log_record)
        assert attrs["component"] == {"stringValue": "api"}
        assert attrs["count"] == {"intValue": "3"}
        assert attrs["trace_id"] == {"stringValue": "f" * 32}
        raw = request["raw"].decode("utf-8")
        assert "collector-secret" not in raw
        assert "Authorization" not in raw
        assert "custom-header-value" not in raw

        stats = otlp_logs_stats()
        assert stats["enabled"] is True
        assert stats["active"] is True
        assert stats["thread_alive"] is True
        assert stats["worker_alive"] is True
        assert stats["endpoint"] == collector.base_url + "/v1/logs"
        assert stats["service_name"] == "otlp-logs"
        assert stats["timeout"] == 2.0
        assert stats["header_names"] == ["Authorization", "X-Custom"]
        assert stats["queue_capacity"] == 1024
        assert stats["sent"] >= 1
        assert stats["errors"] == 0
        assert stats["dropped"] == 0
        assert stats["last_error"] is None
        stats_raw = json.dumps(stats)
        assert "collector-secret" not in stats_raw
        assert "custom-header-value" not in stats_raw
        assert "Bearer" not in stats_raw
        assert "collector-secret" not in caplog.text

        stop_otlp_logs_exporter()
        assert not exporter.is_alive
        assert not _exporter_threads()
        stopped = otlp_logs_stats()
        assert stopped["active"] is False
        assert stopped["thread_alive"] is False
        assert "collector-secret" not in json.dumps(stopped)


def test_disabled_or_invalid_endpoint_starts_no_thread_and_posts_nothing(monkeypatch):
    with _collector() as collector:
        assert start_otlp_logs_exporter() is None
        assert emit_log("INFO", "disabled") is False
        assert not _exporter_threads()
        assert collector.requests == []
        stats = otlp_logs_stats()
        assert stats["enabled"] is False
        assert stats["active"] is False
        assert stats["sent"] == 0

        # 仅配置 endpoint 不会自动开启。
        monkeypatch.setenv("IPPBX_OTLP_LOGS_ENDPOINT", collector.base_url)
        assert start_otlp_logs_exporter() is None
        assert emit_log("INFO", "endpoint-only") is False
        assert not _exporter_threads()
        assert collector.requests == []
        assert otlp_logs_stats()["active"] is False

        # enabled=True 但 endpoint 非法/为空：不启动线程。
        assert (
            start_otlp_logs_exporter(
                enabled=True, endpoint="ftp://collector:4318"
            )
            is None
        )
        assert start_otlp_logs_exporter(enabled=True, endpoint="") is None
        assert not _exporter_threads()
        assert collector.requests == []

        # 环境变量显式启用后正常发送。
        monkeypatch.setenv("IPPBX_OTLP_LOGS_ENABLED", "true")
        exporter = start_otlp_logs_exporter(timeout=1.0)
        assert exporter is not None
        assert emit_log("INFO", "env enabled") is True
        assert _wait_until(lambda: collector.count() >= 1)
        assert flush_otlp_logs(timeout=2.0) is True
        assert exporter.snapshot()["sent"] >= 1
        stop_otlp_logs_exporter()
        assert not _exporter_threads()


def test_level_filter_and_bounded_queue_drop_oldest():
    with _collector() as collector:
        filtered = OtlpLogsExporter(
            endpoint=collector.base_url,
            min_level="WARN",
            auto_start=False,
        )
        assert filtered.emit("DEBUG", "filtered-debug") is False
        assert filtered.emit("INFO", "filtered-info") is False
        assert filtered.emit("WARN", "kept-warn") is True
        assert filtered.emit("ERROR", "kept-error") is True
        stats = filtered.snapshot()
        assert stats["filtered"] == 2
        assert stats["enqueued"] == 2
        assert stats["dropped"] == 0
        assert stats["queue_size"] == 2
        filtered.stop()

        exporter = OtlpLogsExporter(
            endpoint=collector.base_url,
            queue_size=2,
            timeout=1.0,
            auto_start=False,
        )
        for index in range(4):
            assert exporter.emit("INFO", f"message-{index}") is True
        queued = exporter.snapshot()
        assert queued["queue_capacity"] == 2
        assert queued["queue_size"] == 2
        assert queued["enqueued"] == 4
        assert queued["dropped"] == 2
        assert queued["in_flight"] == 0
        assert queued["sent"] == 0

        exporter.start()
        assert exporter.flush(timeout=3.0) is True
        bodies = [item["body"]["stringValue"] for item in collector.all_records()]
        assert bodies == ["message-2", "message-3"]
        final_stats = exporter.snapshot()
        assert final_stats["sent"] == 2
        assert final_stats["errors"] == 0
        assert final_stats["dropped"] == 2

        exporter.stop(timeout=1.0)
        assert exporter.emit("INFO", "after-stop") is False
        assert exporter.snapshot()["dropped"] == 3


def test_503_and_timeout_do_not_raise_and_logs_are_rate_limited(caplog):
    caplog.set_level(logging.DEBUG, logger="app.core.otlp_logs")
    with _collector(status=503) as collector:
        exporter = OtlpLogsExporter(
            endpoint=collector.base_url,
            timeout=1.0,
            headers={"Authorization": "Bearer failing-secret"},
            log_rate_limit=60.0,
            auto_start=True,
        )
        for index in range(5):
            assert exporter.emit("ERROR", f"boom {index}") is True
        assert _wait_until(lambda: exporter.snapshot()["dropped"] >= 5, timeout=3.0)
        stats = exporter.snapshot()
        assert stats["sent"] == 0
        assert stats["errors"] == 5
        assert stats["dropped"] == 5
        assert stats["consecutive_failures"] >= 1
        assert stats["last_error"]
        assert "503" in stats["last_error"]
        assert "failing-secret" not in stats["last_error"]
        assert "failing-secret" not in json.dumps(stats)
        assert "failing-secret" not in caplog.text
        warnings = [
            record
            for record in caplog.records
            if record.levelno >= logging.WARNING
            and "otlp logs: export failed" in record.getMessage()
        ]
        assert len(warnings) == 1
        for request in collector.requests:
            raw = request["raw"].decode("utf-8")
            assert "failing-secret" not in raw
            assert "Authorization" not in raw
        exporter.stop(timeout=1.0)

        broken = OtlpLogsExporter(
            endpoint="http://127.0.0.1:1/v1/logs",
            timeout=0.05,
            auto_start=True,
        )
        assert broken.emit("INFO", "connection refused") is True
        assert _wait_until(lambda: broken.snapshot()["errors"] >= 1, timeout=3.0)
        broken_stats = broken.snapshot()
        assert broken_stats["dropped"] >= 1
        assert broken_stats["last_error"]
        broken.stop(timeout=1.0)

    with _collector(delay=0.3) as collector:
        slow = OtlpLogsExporter(
            endpoint=collector.base_url,
            timeout=0.05,
            auto_start=True,
        )
        started = time.monotonic()
        assert slow.emit("ERROR", "timeout message") is True
        assert _wait_until(lambda: slow.snapshot()["errors"] >= 1, timeout=3.0)
        elapsed = time.monotonic() - started
        slow_stats = slow.snapshot()
        assert slow_stats["dropped"] >= 1
        assert slow_stats["last_error"]
        assert elapsed < 2.0
        slow.stop(timeout=1.0)


def test_stats_redacts_header_values_and_endpoint_secrets():
    exporter = OtlpLogsExporter(
        endpoint=(
            "http://user:ExampleUrlsecret008@127.0.0.1:4318/v1/logs"
            "?token=query-secret"
        ),
        headers={"Authorization": "Bearer header-secret"},
        auto_start=False,
    )
    stats = exporter.snapshot()
    raw = json.dumps(stats)
    assert "super-secret-pass" not in raw
    assert "query-secret" not in raw
    assert "header-secret" not in raw
    assert stats["header_names"] == ["Authorization"]
    assert stats["endpoint"].endswith("/v1/logs?token=***")
    assert "user" in stats["endpoint"]
    exporter.stop()


def test_logging_handler_emits_converts_flushes_and_skips_internal_records():
    with _collector() as collector:
        exporter = OtlpLogsExporter(
            endpoint=collector.base_url,
            service_name="handler-svc",
            timeout=2.0,
            auto_start=True,
        )
        handler = OtlpLogHandler(exporter=exporter)
        test_logger = logging.getLogger("tests.core.otlp_logs_handler")
        test_logger.handlers = [handler]
        test_logger.setLevel(logging.DEBUG)
        test_logger.propagate = False
        try:
            test_logger.warning(
                "handler warning",
                extra={
                    "case_id": 123,
                    "trace_id": "c" * 32,
                    "span_id": "d" * 16,
                },
            )
            handler.flush()
            assert _wait_until(lambda: collector.count() >= 1)
            record = collector.all_records()[0]
            assert record["body"] == {"stringValue": "handler warning"}
            assert record["severityNumber"] == 13
            assert record["severityText"] == "WARN"
            assert record["traceId"] == "c" * 32
            assert record["spanId"] == "d" * 16
            attrs = _attr_map(record)
            assert attrs["logger.name"] == {
                "stringValue": "tests.core.otlp_logs_handler"
            }
            assert attrs["case_id"] == {"intValue": "123"}
            assert attrs["trace_id"] == {"stringValue": "c" * 32}
            assert record["timeUnixNano"].isdigit()
            assert len(record["timeUnixNano"]) == 19

            # 导出器自身 logger 的记录被跳过，避免失败告警递归。
            enqueued_before = exporter.snapshot()["enqueued"]
            internal = logging.LogRecord(
                "app.core.otlp_logs",
                logging.WARNING,
                __file__,
                1,
                "otlp logs: export failed: synthetic",
                (),
                None,
            )
            handler.emit(internal)
            assert exporter.snapshot()["enqueued"] == enqueued_before

            # 重入保护：在 handler 线程内再次 emit 直接返回。
            reentrant = logging.LogRecord(
                test_logger.name,
                logging.INFO,
                __file__,
                2,
                "reentrant",
                (),
                None,
            )
            handler._local.busy = True
            handler.emit(reentrant)
            handler._local.busy = False
            assert exporter.snapshot()["enqueued"] == enqueued_before
        finally:
            test_logger.removeHandler(handler)
            handler.close()
            handler.close()
            handler.flush()
            exporter.stop(timeout=1.0)

        # 未启用全局导出器时 handler 安全 no-op/flush/close。
        inactive = OtlpLogHandler()
        assert emit_log("INFO", "still disabled") is False
        inactive.flush()
        inactive.close()
        assert not _exporter_threads()


def test_concurrent_emits_are_thread_safe_and_export_all_records():
    with _collector() as collector:
        exporter = OtlpLogsExporter(
            endpoint=collector.base_url,
            queue_size=1000,
            timeout=2.0,
            auto_start=False,
        )
        results: list[bool] = []
        results_lock = threading.Lock()

        def _worker(worker_id: int) -> None:
            local: list[bool] = []
            for index in range(25):
                local.append(
                    exporter.emit(
                        "INFO",
                        f"worker-{worker_id}-{index}",
                        attributes={"worker": worker_id, "index": index},
                    )
                )
            with results_lock:
                results.extend(local)

        threads = [
            threading.Thread(target=_worker, args=(worker_id,))
            for worker_id in range(8)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5.0)
        assert all(not thread.is_alive() for thread in threads)
        assert len(results) == 200
        assert all(results)
        queued = exporter.snapshot()
        assert queued["enqueued"] == 200
        assert queued["dropped"] == 0
        assert queued["queue_size"] == 200

        exporter.start()
        assert exporter.flush(timeout=10.0) is True
        final_stats = exporter.snapshot()
        assert final_stats["sent"] == 200
        assert final_stats["errors"] == 0
        assert final_stats["dropped"] == 0
        records = collector.all_records()
        assert len(records) == 200
        bodies = {record["body"]["stringValue"] for record in records}
        assert "worker-7-24" in bodies
        assert "worker-0-0" in bodies
        exporter.stop(timeout=1.0)


def test_flush_without_exporter_returns_true_and_stop_is_idempotent():
    assert flush_otlp_logs(timeout=0.1) is True
    stop_otlp_logs_exporter()
    stop_otlp_logs_exporter()
    assert otlp_logs_stats()["active"] is False
