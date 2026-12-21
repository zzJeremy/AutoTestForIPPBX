"""R-07 OTLP/gRPC 导出：本地真实 gRPC server 转换与 exporter 接线测试。

全部使用 127.0.0.1 临时端口，不访问外网；HTTP 导出行为由既有测试守护。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import socket
import threading
import time
from concurrent import futures

import pytest

from app.core import otlp_grpc, tracing
from app.core.metrics import MetricsCollector
from app.core.otlp_grpc import (
    DEFAULT_OTLP_GRPC_ENDPOINT,
    OtlpGrpcError,
    OtlpGrpcExporter,
    OtlpGrpcUnavailableError,
    build_channel_credentials,
    build_channel_options,
    coerce_headers,
    export_json_payload,
    export_json_payload_async,
    is_otlp_grpc_available,
    last_export_result,
    normalize_grpc_endpoint,
    parse_insecure,
    parse_partial_split_depth,
    parse_retries,
    parse_retry_deadline_seconds,
    parse_retry_jitter,
    parse_tls_mode,
    parse_tls_reload_seconds,
    payload_to_protobuf,
    resolve_otlp_protocol,
)
from app.core.otlp_logs import (
    OtlpLogsExporter,
    build_log_record,
    build_otlp_logs_payload,
    emit_log,
    flush_otlp_logs,
    get_otlp_logs_config,
    otlp_logs_stats,
    reset_otlp_logs,
    start_otlp_logs_exporter,
    stop_otlp_logs_exporter,
)
from app.core.otlp_metrics import (
    OtlpMetricsExporter,
    build_otlp_metrics_payload,
    flush_otlp_metrics,
    get_otlp_metrics_config,
    otlp_metrics_stats,
    reset_otlp_metrics,
    start_otlp_metrics_exporter,
    stop_otlp_metrics_exporter,
)
from app.core.tracing import (
    build_otlp_payload,
    configure_tracing,
    flush_tracing,
    get_tracing_config,
    reset_tracing,
    tracing_stats,
)

pytestmark = pytest.mark.unit

_ENV_KEYS = (
    "IPPBX_TRACING_ENABLED",
    "IPPBX_TRACE_LOG_PATH",
    "IPPBX_SERVICE_NAME",
    "IPPBX_OTLP_EXPORT_ENABLED",
    "IPPBX_OTLP_TRACES_ENDPOINT",
    "IPPBX_OTLP_METRICS_ENABLED",
    "IPPBX_OTLP_METRICS_ENDPOINT",
    "IPPBX_OTLP_METRICS_INTERVAL",
    "IPPBX_OTLP_LOGS_ENABLED",
    "IPPBX_OTLP_LOGS_ENDPOINT",
    "IPPBX_OTLP_LOGS_QUEUE_SIZE",
    "IPPBX_OTLP_LOGS_LEVEL",
    "IPPBX_OTLP_SERVICE_NAME",
    "IPPBX_OTLP_EXPORT_TIMEOUT",
    "IPPBX_OTLP_HEADERS",
    "IPPBX_OTLP_QUEUE_SIZE",
    "IPPBX_OTLP_PROTOCOL",
    "IPPBX_OTLP_GRPC_ENDPOINT",
    "IPPBX_OTLP_GRPC_INSECURE",
    "IPPBX_OTLP_GRPC_COMPRESSION",
    "IPPBX_OTLP_GRPC_TLS",
    "IPPBX_OTLP_GRPC_CA_FILE",
    "IPPBX_OTLP_GRPC_CERT_FILE",
    "IPPBX_OTLP_GRPC_KEY_FILE",
    "IPPBX_OTLP_GRPC_SERVER_NAME_OVERRIDE",
    "IPPBX_OTLP_GRPC_MAX_MESSAGE_BYTES",
    "IPPBX_OTLP_GRPC_KEEPALIVE_SECONDS",
    "IPPBX_OTLP_GRPC_RETRIES",
    "IPPBX_OTLP_GRPC_RETRY_DEADLINE_SECONDS",
    "IPPBX_OTLP_GRPC_RETRY_JITTER",
    "IPPBX_OTLP_GRPC_PARTIAL_SPLIT_DEPTH",
    "IPPBX_OTLP_GRPC_TLS_RELOAD_SECONDS",
    "IPPBX_METRICS_SNAPSHOT_DIR",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    reset_tracing()
    reset_otlp_metrics()
    reset_otlp_logs()
    yield
    reset_tracing()
    reset_otlp_metrics()
    reset_otlp_logs()


def _unused_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_until(predicate, timeout: float = 3.0) -> bool:
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


class _Collector:
    """本地真实 gRPC OTLP collector（Trace/Metrics/Logs 三个 unary Export 服务）。"""

    def __init__(self, *, tls_server_credentials=None, bind_port: int = 0) -> None:
        import grpc
        from opentelemetry.proto.collector.logs.v1 import (
            logs_service_pb2,
            logs_service_pb2_grpc,
        )
        from opentelemetry.proto.collector.metrics.v1 import (
            metrics_service_pb2,
            metrics_service_pb2_grpc,
        )
        from opentelemetry.proto.collector.trace.v1 import (
            trace_service_pb2,
            trace_service_pb2_grpc,
        )

        self._grpc = grpc
        self._closed = False
        self.secure = tls_server_credentials is not None
        self.lock = threading.Lock()
        self.requests: dict[str, list] = {"traces": [], "metrics": [], "logs": []}
        self.metadata: dict[str, list[dict[str, str]]] = {
            "traces": [],
            "metrics": [],
            "logs": [],
        }
        self.metadata_raw: dict[str, list[dict[str, object]]] = {
            "traces": [],
            "metrics": [],
            "logs": [],
        }
        self.attempts: dict[str, int] = {"traces": 0, "metrics": 0, "logs": 0}
        self.fail_unavailable: dict[str, int] = {}
        self.partial_success: dict[str, tuple[int, str]] = {}
        self.reject_if: dict[str, object] = {}
        outer = self
        partial_fields = {
            "traces": "rejected_spans",
            "metrics": "rejected_data_points",
            "logs": "rejected_log_records",
        }

        def _record(signal: str, request, context) -> None:
            metadata = {}
            raw_metadata = {}
            for key, value in context.invocation_metadata():
                raw_metadata[str(key)] = value
                if isinstance(value, bytes):
                    value = value.decode("utf-8", "replace")
                metadata[str(key)] = str(value)
            with outer.lock:
                outer.requests[signal].append(request)
                outer.metadata[signal].append(metadata)
                outer.metadata_raw[signal].append(raw_metadata)

        def _export(signal: str, request, context, response_factory):
            with outer.lock:
                outer.attempts[signal] += 1
                remaining = outer.fail_unavailable.get(signal, 0)
                if remaining > 0:
                    outer.fail_unavailable[signal] = remaining - 1
            if remaining > 0:
                context.abort(grpc.StatusCode.UNAVAILABLE, "simulated unavailable")
            _record(signal, request, context)
            response = response_factory()
            partial = outer.partial_success.get(signal)
            if partial is not None:
                rejected, message = partial
                setattr(response.partial_success, partial_fields[signal], rejected)
                response.partial_success.error_message = message
            predicate = outer.reject_if.get(signal)
            if predicate is not None:
                outcome = predicate(request)
                if outcome:
                    if isinstance(outcome, tuple):
                        rejected, message = outcome
                    else:
                        rejected, message = int(outcome), "simulated partial rejection"
                    if rejected > 0:
                        setattr(
                            response.partial_success,
                            partial_fields[signal],
                            rejected,
                        )
                        response.partial_success.error_message = message
            return response

        class _TraceServicer(trace_service_pb2_grpc.TraceServiceServicer):
            def Export(self, request, context):  # noqa: N802 - proto API
                return _export(
                    "traces",
                    request,
                    context,
                    trace_service_pb2.ExportTraceServiceResponse,
                )

        class _MetricsServicer(metrics_service_pb2_grpc.MetricsServiceServicer):
            def Export(self, request, context):  # noqa: N802 - proto API
                return _export(
                    "metrics",
                    request,
                    context,
                    metrics_service_pb2.ExportMetricsServiceResponse,
                )

        class _LogsServicer(logs_service_pb2_grpc.LogsServiceServicer):
            def Export(self, request, context):  # noqa: N802 - proto API
                return _export(
                    "logs",
                    request,
                    context,
                    logs_service_pb2.ExportLogsServiceResponse,
                )

        self._server = grpc.server(futures.ThreadPoolExecutor(max_workers=4))
        trace_service_pb2_grpc.add_TraceServiceServicer_to_server(
            _TraceServicer(), self._server
        )
        metrics_service_pb2_grpc.add_MetricsServiceServicer_to_server(
            _MetricsServicer(), self._server
        )
        logs_service_pb2_grpc.add_LogsServiceServicer_to_server(
            _LogsServicer(), self._server
        )
        address = f"127.0.0.1:{int(bind_port)}"
        if tls_server_credentials is not None:
            self.port = self._server.add_secure_port(
                address, tls_server_credentials
            )
        else:
            self.port = self._server.add_insecure_port(address)
        if self.port <= 0:
            raise RuntimeError("failed to bind local gRPC test collector")
        self._server.start()

    @property
    def endpoint(self) -> str:
        scheme = "https" if self.secure else "http"
        return f"{scheme}://127.0.0.1:{self.port}"

    @property
    def target(self) -> str:
        return f"127.0.0.1:{self.port}"

    def count(self, signal: str) -> int:
        with self.lock:
            return len(self.requests[signal])

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._server.stop(grace=0).wait(timeout=2.0)


@contextlib.contextmanager
def _collector(**kwargs):
    collector = _Collector(**kwargs)
    try:
        yield collector
    finally:
        collector.close()


def _collector_on_port(port: int, **kwargs):
    """在旧 server 关闭后于同一端口重启本地 collector（短暂重试释放竞态）。"""
    last_error: Exception | None = None
    for _ in range(20):
        try:
            return _Collector(bind_port=port, **kwargs)
        except RuntimeError as exc:
            last_error = exc
            time.sleep(0.05)
    raise RuntimeError("failed to rebind local gRPC test collector") from last_error


def _sample_trace_payload() -> dict:
    records = [
        {
            "trace_id": "0123456789abcdef0123456789abcdef",
            "span_id": "0123456789abcdef",
            "parent_span_id": None,
            "name": "sample-span",
            "service.name": "worker",
            "start_time_unix_nano": 1_700_000_000_000_000_000,
            "end_time_unix_nano": 1_700_000_000_012_345_678,
            "status": "ok",
            "attributes": {
                "case": "TC-1",
                "attempt": 42,
                "ratio": 1.5,
                "ok": True,
                "password": "topsecret",
            },
        },
        {
            "trace_id": "0123456789abcdef0123456789abcdef",
            "span_id": "fedcba9876543210",
            "parent_span_id": "0123456789abcdef",
            "name": "child-error",
            "service.name": "worker",
            "start_time_unix_nano": 1_700_000_000_000_000_000,
            "end_time_unix_nano": 1_700_000_000_002_000_000,
            "status": "error",
            "error_message": "ValueError: boom password=hunter2",
            "attributes": {"retry": False},
        },
    ]
    return build_otlp_payload(records, service_name="grpc-trace-svc")


def _sample_metrics_payload() -> dict:
    collector = MetricsCollector(buckets=(0.1, 1.0), start_time=1_700_000_000.0)
    collector.inc_in_flight()
    collector.observe_request("get", "/api/device/list", 200, 0.05)
    collector.observe_request("get", "/api/device/list", 200, 0.5)
    collector.observe_request("post", "/api/device/list", 500, 2.0)
    collector.dec_in_flight()
    collector.inc_execution_case("passed")
    collector.inc_execution("error")
    return build_otlp_metrics_payload(
        collector,
        service_name="grpc-metrics-svc",
        now=1_700_000_010.5,
        app_name="IPPBX",
        app_version="2.0.0",
    )


def _sample_logs_payload() -> dict:
    record = build_log_record(
        "WARN",
        "grpc hello",
        attributes={"component": "api", "count": 3, "ratio": 1.5, "ok": True},
        trace_id="f" * 32,
        span_id="1" * 16,
        timestamp=1_700_000_000.0,
        observed_timestamp=1_700_000_000.5,
    )
    return build_otlp_logs_payload([record], service_name="grpc-logs-svc")


def _multi_logs_payload(bodies: list[str]) -> dict:
    records = [
        build_log_record(
            "INFO",
            body,
            attributes={"idx": index},
            timestamp=1_700_000_000.0 + index,
            observed_timestamp=1_700_000_000.5 + index,
        )
        for index, body in enumerate(bodies)
    ]
    return build_otlp_logs_payload(records, service_name="grpc-logs-svc")


def _multi_traces_payload(names: list[str]) -> dict:
    records = [
        {
            "trace_id": "0123456789abcdef0123456789abcdef",
            "span_id": f"{index + 1:016x}",
            "parent_span_id": None,
            "name": name,
            "service.name": "worker",
            "start_time_unix_nano": 1_700_000_000_000_000_000 + index,
            "end_time_unix_nano": 1_700_000_001_000_000_000 + index,
            "status": "ok",
            "attributes": {"index": index},
        }
        for index, name in enumerate(names)
    ]
    return build_otlp_payload(records, service_name="grpc-trace-svc")


def _log_request_bodies(request) -> list[str]:
    return [
        record.body.string_value
        for resource in request.resource_logs
        for scope in resource.scope_logs
        for record in scope.log_records
    ]


def _trace_request_names(request) -> list[str]:
    return [
        span.name
        for resource in request.resource_spans
        for scope in resource.scope_spans
        for span in scope.spans
    ]


def _metric_request_points(request) -> list[tuple[str, object]]:
    points: list[tuple[str, object]] = []
    for resource in request.resource_metrics:
        for scope in resource.scope_metrics:
            for metric in scope.metrics:
                data_field = metric.WhichOneof("data")
                if data_field:
                    for point in getattr(metric, data_field).data_points:
                        points.append((metric.name, point))
    return points


def _point_method(point) -> str | None:
    for attr in point.attributes:
        if attr.key == "method":
            return attr.value.string_value
    return None


def _attr_map_proto(attributes) -> dict:
    return {item.key: item.value for item in attributes}


def test_endpoint_normalization_protocol_and_availability():
    assert normalize_grpc_endpoint("") == "127.0.0.1:4317"
    assert normalize_grpc_endpoint("http://collector:4317") == "collector:4317"
    assert normalize_grpc_endpoint("https://collector/") == "collector:4317"
    assert normalize_grpc_endpoint("collector") == "collector:4317"
    assert normalize_grpc_endpoint("collector:4318") == "collector:4318"
    assert normalize_grpc_endpoint("[::1]:4317") == "[::1]:4317"
    assert normalize_grpc_endpoint("http://[::1]") == "[::1]:4317"
    for invalid in (
        "ftp://collector:4317",
        "http://user:ExampleUrlsecret007@collector:4317",
        "collector:notaport",
        "http://collector/path",
        "http://collector?x=1",
        "collector:70000",
    ):
        with pytest.raises(ValueError):
            normalize_grpc_endpoint(invalid)

    assert resolve_otlp_protocol("", "") == "http"
    assert resolve_otlp_protocol("", "http://127.0.0.1:4317") == "grpc"
    assert resolve_otlp_protocol("grpc", "") == "grpc"
    assert resolve_otlp_protocol("http", "http://127.0.0.1:4317") == "http"
    assert resolve_otlp_protocol("invalid", "") == "http"
    assert parse_insecure(None) is True
    assert parse_insecure("false") is False
    assert parse_insecure("1") is True
    assert is_otlp_grpc_available() is True
    assert DEFAULT_OTLP_GRPC_ENDPOINT == "http://127.0.0.1:4317"


def test_json_to_protobuf_and_local_grpc_export_traces_metrics_logs():
    trace_payload = _sample_trace_payload()
    metrics_payload = _sample_metrics_payload()
    logs_payload = _sample_logs_payload()

    # 独立转换验证（不依赖网络）。
    trace_request = payload_to_protobuf("traces", trace_payload)
    assert trace_request.resource_spans[0].scope_spans[0].spans[0].name == "sample-span"
    proto = payload_to_protobuf("metrics", metrics_payload)
    assert proto.resource_metrics[0].scope_metrics[0].metrics
    proto = payload_to_protobuf("logs", logs_payload)
    assert proto.resource_logs[0].scope_logs[0].log_records[0].severity_number == 13

    with _collector() as server:
        trace_response = export_json_payload(
            "traces",
            trace_payload,
            endpoint=server.endpoint,
            timeout=2.0,
            headers={"X-Trace-Test": "trace-value"},
        )
        assert trace_response is not None
        assert server.count("traces") == 1
        assert server.metadata["traces"][0].get("x-trace-test") == "trace-value"
        request = server.requests["traces"][0]
        resource_spans = request.resource_spans[0]
        resource_attrs = _attr_map_proto(resource_spans.resource.attributes)
        assert resource_attrs["service.name"].string_value == "grpc-trace-svc"
        scope_span = resource_spans.scope_spans[0]
        assert scope_span.scope.name == "ippbx-tracing"
        assert scope_span.scope.version == "1.0.0"
        root, child = list(scope_span.spans)
        assert root.trace_id == bytes.fromhex("0123456789abcdef0123456789abcdef")
        assert root.span_id == bytes.fromhex("0123456789abcdef")
        assert root.parent_span_id == b""
        assert root.name == "sample-span"
        assert root.kind == 1
        assert root.start_time_unix_nano == 1_700_000_000_000_000_000
        assert root.end_time_unix_nano == 1_700_000_000_012_345_678
        attrs = _attr_map_proto(root.attributes)
        assert attrs["case"].string_value == "TC-1"
        assert attrs["attempt"].int_value == 42
        assert attrs["ratio"].double_value == 1.5
        assert attrs["ok"].bool_value is True
        assert attrs["password"].string_value == "***"
        assert root.status.code == 1
        assert child.parent_span_id == bytes.fromhex("0123456789abcdef")
        assert child.status.code == 2
        assert "password=***" in child.status.message
        assert "hunter2" not in child.status.message

        metrics_response = export_json_payload(
            "metrics",
            metrics_payload,
            endpoint=server.target,
            timeout=2.0,
        )
        assert metrics_response is not None
        request = server.requests["metrics"][0]
        resource_metrics = request.resource_metrics[0]
        resource_attrs = _attr_map_proto(resource_metrics.resource.attributes)
        assert resource_attrs["service.name"].string_value == "grpc-metrics-svc"
        scope_metrics = resource_metrics.scope_metrics[0]
        assert scope_metrics.scope.name == "ippbx-metrics"
        metrics = {metric.name: metric for metric in scope_metrics.metrics}
        requests_total = metrics["ippbx_http_requests_total"]
        assert requests_total.sum.is_monotonic is True
        assert requests_total.sum.aggregation_temporality == 1
        request_points = {
            tuple(
                sorted(
                    (item.key, item.value.string_value)
                    for item in point.attributes
                )
            ): point
            for point in requests_total.sum.data_points
        }
        get_point = request_points[
            (("method", "GET"), ("route", "/api/device/list"), ("status", "200"))
        ]
        assert get_point.as_int == 2
        duration = metrics["ippbx_http_request_duration_seconds"]
        assert duration.histogram.aggregation_temporality == 1
        hist_by_method = {
            _attr_map_proto(item.attributes)["method"].string_value: item
            for item in duration.histogram.data_points
        }
        get_hist = hist_by_method["GET"]
        assert get_hist.count == 2
        assert get_hist.sum == pytest.approx(0.55)
        assert list(get_hist.bucket_counts) == [1, 1, 0]
        assert list(get_hist.explicit_bounds) == [0.1, 1.0]
        post_hist = hist_by_method["POST"]
        assert post_hist.count == 1
        assert post_hist.sum == pytest.approx(2.0)
        assert list(post_hist.bucket_counts) == [0, 0, 1]
        assert metrics["ippbx_app_info"].gauge.data_points[0].as_int == 1
        assert metrics["ippbx_execution_cases_total"].sum.data_points[0].as_int == 1
        # 转换在深拷贝上进行，不修改调用方 payload（保持 OTLP JSON hex 表示）。
        assert (
            trace_payload["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["traceId"]
            == "0123456789abcdef0123456789abcdef"
        )

        logs_response = asyncio.run(
            export_json_payload_async(
                "logs",
                logs_payload,
                endpoint=server.endpoint,
                timeout=2.0,
                headers={"Authorization": "Bearer header-secret", "X-Log-Test": "1"},
            )
        )
        assert logs_response is not None
        assert "header-secret" not in str(logs_response)
        metadata = server.metadata["logs"][0]
        assert metadata.get("authorization") == "Bearer header-secret"
        assert metadata.get("x-log-test") == "1"
        request = server.requests["logs"][0]
        resource_logs = request.resource_logs[0]
        resource_attrs = _attr_map_proto(resource_logs.resource.attributes)
        assert resource_attrs["service.name"].string_value == "grpc-logs-svc"
        scope_logs = resource_logs.scope_logs[0]
        assert scope_logs.scope.name == "ippbx-logs"
        record = scope_logs.log_records[0]
        assert record.body.string_value == "grpc hello"
        assert record.severity_number == 13
        assert record.severity_text == "WARN"
        assert record.time_unix_nano == 1_700_000_000_000_000_000
        assert record.observed_time_unix_nano == 1_700_000_000_500_000_000
        assert record.trace_id == bytes.fromhex("f" * 32)
        assert record.span_id == bytes.fromhex("1" * 16)
        attrs = _attr_map_proto(record.attributes)
        assert attrs["component"].string_value == "api"
        assert attrs["count"].int_value == 3
        assert attrs["ratio"].double_value == 1.5
        assert attrs["ok"].bool_value is True


def test_reusable_exporter_invalid_inputs_and_channel_close():
    with _collector() as server:
        with OtlpGrpcExporter(
            server.endpoint,
            timeout=2.0,
            headers={"X-Reuse": "v"},
        ) as exporter:
            assert exporter.endpoint == server.target
            assert exporter.insecure is True
            assert exporter.header_names == ["x-reuse"]
            for _ in range(2):
                exporter.export_json_payload("traces", _sample_trace_payload())
        exporter.close()
        exporter.close()
        assert server.count("traces") == 2
        assert server.metadata["traces"][0].get("x-reuse") == "v"

    with pytest.raises(OtlpGrpcError):
        OtlpGrpcExporter("ftp://bad:4317")
    exporter = OtlpGrpcExporter("127.0.0.1:4317")
    try:
        with pytest.raises(OtlpGrpcError):
            exporter.export_payload("unknown", {})
        with pytest.raises(OtlpGrpcError):
            exporter.export_payload("traces", [])
        with pytest.raises(OtlpGrpcError):
            exporter.export_payload("traces", {"resourceSpans": "not-a-list"})
        with pytest.raises(OtlpGrpcError):
            exporter.export_payload("logs", {"resourceLogs": [{"scopeLogs": "bad"}]})
    finally:
        exporter.close()


def test_invalid_payload_and_unreachable_endpoint_are_safe(monkeypatch):
    with _collector() as server:
        before = server.count("traces")
        with pytest.raises(OtlpGrpcError) as excinfo:
            export_json_payload(
                "traces",
                {"resourceSpans": "not-a-list"},
                endpoint=server.endpoint,
                timeout=2.0,
            )
        message = str(excinfo.value)
        assert "invalid OTLP traces JSON payload" in message
        assert server.count("traces") == before

    port = _unused_port()
    with pytest.raises(OtlpGrpcError) as excinfo:
        export_json_payload(
            "traces",
            _sample_trace_payload(),
            endpoint=f"127.0.0.1:{port}",
            timeout=0.3,
            headers={"Authorization": "Bearer header-secret-xyz"},
        )
    message = str(excinfo.value)
    assert "OTLP gRPC traces export failed" in message
    assert "header-secret-xyz" not in message
    assert "Bearer" not in message

    # 缺依赖时优雅报错，不影响调用方进程，也不尝试网络。
    real_import = otlp_grpc._import_module

    def fake_import(name: str):
        if name == "grpc" or name.startswith(("google.protobuf", "opentelemetry.proto")):
            raise ModuleNotFoundError(name)
        return real_import(name)

    monkeypatch.setattr(otlp_grpc, "_import_module", fake_import)
    assert is_otlp_grpc_available() is False
    with pytest.raises(OtlpGrpcUnavailableError) as excinfo:
        export_json_payload(
            "traces",
            {"resourceSpans": []},
            endpoint="127.0.0.1:4317",
            timeout=0.1,
        )
    message = str(excinfo.value)
    assert "grpcio" in message
    assert "protobuf" in message
    assert "opentelemetry-proto" in message

    metrics_exporter = OtlpMetricsExporter(
        MetricsCollector(),
        protocol="grpc",
        endpoint="127.0.0.1:4317",
        timeout=0.2,
        auto_start=False,
    )
    assert metrics_exporter.export_once() is False
    metrics_snapshot = metrics_exporter.snapshot()
    assert metrics_snapshot["errors"] == 1
    assert metrics_snapshot["sent"] == 0
    assert metrics_snapshot["last_error"]
    assert "grpcio" in metrics_snapshot["last_error"]


def test_tracing_grpc_env_export_and_http_default(tmp_path, monkeypatch):
    # 默认（无协议/无 gRPC endpoint）保持 HTTP JSON 语义。
    default_tracing = get_tracing_config()
    assert default_tracing.otlp_protocol == "http"
    assert get_otlp_metrics_config().protocol == "http"
    assert get_otlp_logs_config().protocol == "http"
    configure_tracing(
        enabled=True,
        log_path=str(tmp_path / "http-traces.jsonl"),
        otlp_export_enabled=True,
        otlp_traces_endpoint="http://127.0.0.1:4318",
    )
    assert get_tracing_config().otlp_protocol == "http"
    assert tracing_stats()["otlp_protocol"] == "http"
    assert tracing_stats()["otlp_endpoint"] == "http://127.0.0.1:4318/v1/traces"
    reset_tracing()

    with _collector() as server:
        trace_file = tmp_path / "grpc-traces.jsonl"
        monkeypatch.setenv("IPPBX_TRACING_ENABLED", "true")
        monkeypatch.setenv("IPPBX_TRACE_LOG_PATH", str(trace_file))
        monkeypatch.setenv("IPPBX_OTLP_EXPORT_ENABLED", "true")
        monkeypatch.setenv("IPPBX_OTLP_PROTOCOL", "grpc")
        monkeypatch.setenv("IPPBX_OTLP_GRPC_ENDPOINT", server.endpoint)
        monkeypatch.setenv("IPPBX_OTLP_EXPORT_TIMEOUT", "2")
        monkeypatch.setenv("IPPBX_OTLP_HEADERS", '{"X-Trace": "grpc-header"}')

        with tracing.trace_span(
            "grpc-span",
            {"case": "TC-G", "attempt": 7, "password": "topsecret"},
        ) as span:
            span.set_attribute("outcome", "passed")
        assert flush_tracing(timeout=3.0) is True
        assert _wait_until(lambda: server.count("traces") >= 1)
        assert trace_file.exists()

        request = server.requests["traces"][0]
        proto_span = request.resource_spans[0].scope_spans[0].spans[0]
        assert proto_span.name == "grpc-span"
        attrs = _attr_map_proto(proto_span.attributes)
        assert attrs["case"].string_value == "TC-G"
        assert attrs["attempt"].int_value == 7
        assert attrs["outcome"].string_value == "passed"
        assert attrs["password"].string_value == "***"
        assert server.metadata["traces"][0].get("x-trace") == "grpc-header"

        stats = tracing_stats()
        assert stats["otlp_protocol"] == "grpc"
        assert stats["otlp_enabled"] is True
        assert stats["otlp_endpoint"] == server.target
        assert stats["otlp_grpc_insecure"] is True
        assert stats["otlp_header_names"] == ["X-Trace"]
        assert stats["sent"] >= 1
        assert stats["errors"] == 0
        assert stats["last_error"] is None
        assert "grpc-header" not in json.dumps(stats)


def test_metrics_and_logs_grpc_env_export():
    with _collector() as server:
        bline = MetricsCollector(buckets=(0.1, 1.0), start_time=1_700_000_000.0)
        bline.observe_request("get", "/api/health", 200, 0.02)
        bline.inc_execution_case("passed")
        import os

        os.environ["IPPBX_OTLP_METRICS_ENABLED"] = "true"
        os.environ["IPPBX_OTLP_PROTOCOL"] = "grpc"
        os.environ["IPPBX_OTLP_GRPC_ENDPOINT"] = server.endpoint
        os.environ["IPPBX_OTLP_METRICS_INTERVAL"] = "60"
        os.environ["IPPBX_OTLP_EXPORT_TIMEOUT"] = "2"
        try:
            exporter = start_otlp_metrics_exporter(
                bline, service_name="grpc-api", headers={"X-Metric": "1"}
            )
            assert exporter is not None
            assert _wait_until(lambda: server.count("metrics") >= 1)
            assert flush_otlp_metrics(timeout=2.0) is True
            assert server.metadata["metrics"][0].get("x-metric") == "1"
            request = server.requests["metrics"][0]
            scope_metrics = request.resource_metrics[0].scope_metrics[0]
            names = {metric.name for metric in scope_metrics.metrics}
            assert "ippbx_http_requests_total" in names
            assert "ippbx_execution_cases_total" in names
            stats = otlp_metrics_stats()
            assert stats["protocol"] == "grpc"
            assert stats["endpoint"] == server.target
            assert stats["sent"] >= 1
            assert stats["errors"] == 0
            assert stats["last_error"] is None

            os.environ["IPPBX_OTLP_LOGS_ENABLED"] = "true"
            logs_exporter = start_otlp_logs_exporter(
                service_name="grpc-logs", headers={"X-Log": "2"}
            )
            assert logs_exporter is not None
            assert emit_log(
                "ERROR",
                "grpc env log",
                attributes={"case_id": 9, "flag": True},
                trace_id="a" * 32,
                span_id="b" * 16,
            ) is True
            assert flush_otlp_logs(timeout=3.0) is True
            assert _wait_until(lambda: server.count("logs") >= 1)
            assert server.metadata["logs"][0].get("x-log") == "2"
            log_request = server.requests["logs"][0]
            record = log_request.resource_logs[0].scope_logs[0].log_records[0]
            assert record.body.string_value == "grpc env log"
            assert record.severity_number == 17
            assert record.trace_id == bytes.fromhex("a" * 32)
            log_stats = otlp_logs_stats()
            assert log_stats["protocol"] == "grpc"
            assert log_stats["endpoint"] == server.target
            assert log_stats["sent"] >= 1
            assert log_stats["errors"] == 0
            assert log_stats["dropped"] == 0
            assert log_stats["last_error"] is None
        finally:
            for key in (
                "IPPBX_OTLP_METRICS_ENABLED",
                "IPPBX_OTLP_LOGS_ENABLED",
                "IPPBX_OTLP_PROTOCOL",
                "IPPBX_OTLP_GRPC_ENDPOINT",
                "IPPBX_OTLP_METRICS_INTERVAL",
                "IPPBX_OTLP_EXPORT_TIMEOUT",
            ):
                os.environ.pop(key, None)
            stop_otlp_logs_exporter()
            stop_otlp_metrics_exporter()


def test_grpc_env_only_endpoint_switches_protocol():
    with _collector() as server:
        import os

        os.environ["IPPBX_OTLP_GRPC_ENDPOINT"] = server.endpoint
        os.environ["IPPBX_OTLP_METRICS_ENABLED"] = "true"
        os.environ["IPPBX_OTLP_METRICS_INTERVAL"] = "60"
        try:
            assert get_otlp_metrics_config().protocol == "grpc"
            exporter = start_otlp_metrics_exporter(
                MetricsCollector(), interval=60.0
            )
            assert exporter is not None
            assert _wait_until(lambda: server.count("metrics") >= 1)
            assert otlp_metrics_stats()["protocol"] == "grpc"
        finally:
            for key in (
                "IPPBX_OTLP_GRPC_ENDPOINT",
                "IPPBX_OTLP_METRICS_ENABLED",
                "IPPBX_OTLP_METRICS_INTERVAL",
            ):
                os.environ.pop(key, None)
            stop_otlp_metrics_exporter()


def test_grpc_export_failures_increment_errors_without_raising(monkeypatch):
    port = _unused_port()
    monkeypatch.setenv("IPPBX_TRACING_ENABLED", "true")
    monkeypatch.setenv("IPPBX_OTLP_EXPORT_ENABLED", "true")
    monkeypatch.setenv("IPPBX_OTLP_PROTOCOL", "grpc")
    monkeypatch.setenv("IPPBX_OTLP_GRPC_ENDPOINT", f"127.0.0.1:{port}")
    monkeypatch.setenv("IPPBX_OTLP_EXPORT_TIMEOUT", "0.2")
    with tracing.trace_span("unreachable-span"):
        pass
    assert _wait_until(lambda: tracing_stats()["errors"] >= 1)
    stats = tracing_stats()
    assert stats["errors"] >= 1
    assert stats["sent"] == 0
    assert stats["last_error"]
    reset_tracing()

    metrics_exporter = OtlpMetricsExporter(
        MetricsCollector(),
        protocol="grpc",
        endpoint=f"127.0.0.1:{port}",
        timeout=0.2,
        auto_start=False,
    )
    assert metrics_exporter.export_once() is False
    snapshot = metrics_exporter.snapshot()
    assert snapshot["protocol"] == "grpc"
    assert snapshot["errors"] == 1
    assert snapshot["sent"] == 0
    assert snapshot["last_error"]

    logs_exporter = OtlpLogsExporter(
        protocol="grpc",
        endpoint=f"127.0.0.1:{port}",
        timeout=0.2,
        auto_start=True,
    )
    try:
        assert logs_exporter.emit("INFO", "will fail") is True
        assert logs_exporter.flush(timeout=3.0) is True
        log_snapshot = logs_exporter.snapshot()
        assert log_snapshot["protocol"] == "grpc"
        assert log_snapshot["errors"] >= 1
        assert log_snapshot["dropped"] >= 1
        assert log_snapshot["sent"] == 0
        assert log_snapshot["last_error"]
    finally:
        logs_exporter.stop()


def _generate_tls_material(tmp_path):
    pytest.importorskip("cryptography")
    import ipaddress
    from datetime import datetime, timedelta, timezone

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    now = datetime.now(timezone.utc)

    def _key():
        return rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def _key_pem(key):
        return key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )

    def _cert_pem(cert):
        return cert.public_bytes(serialization.Encoding.PEM)

    ca_key = _key()
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "IPPBX Test CA")])
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=7))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )

    def _issue(common_name, san=None, eku=None):
        key = _key()
        builder = (
            x509.CertificateBuilder()
            .subject_name(
                x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
            )
            .issuer_name(ca_name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=7))
            .add_extension(
                x509.BasicConstraints(ca=False, path_length=None), critical=True
            )
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=False,
                    key_encipherment=True,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=False,
                    crl_sign=False,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
                critical=False,
            )
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(
                    ca_key.public_key()
                ),
                critical=False,
            )
        )
        if san is not None:
            builder = builder.add_extension(
                x509.SubjectAlternativeName(san), critical=False
            )
        if eku:
            builder = builder.add_extension(
                x509.ExtendedKeyUsage(eku), critical=False
            )
        cert = builder.sign(ca_key, hashes.SHA256())
        return _key_pem(key), _cert_pem(cert)

    server_key, server_cert = _issue(
        "localhost",
        san=[
            x509.DNSName("localhost"),
            x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
        ],
        eku=[ExtendedKeyUsageOID.SERVER_AUTH],
    )
    client_key, client_cert = _issue(
        "ippbx-client", eku=[ExtendedKeyUsageOID.CLIENT_AUTH]
    )
    material = {
        "ca_cert": _cert_pem(ca_cert),
        "server_key": server_key,
        "server_cert": server_cert,
        "client_key": client_key,
        "client_cert": client_cert,
    }
    for name, field in (
        ("ca.pem", "ca_cert"),
        ("server.key", "server_key"),
        ("server.pem", "server_cert"),
        ("client.key", "client_key"),
        ("client.pem", "client_cert"),
    ):
        path = tmp_path / name
        path.write_bytes(material[field])
        material[field + "_path"] = path
    return material


def test_tls_credentials_options_and_channel_wiring(tmp_path, monkeypatch):
    assert parse_tls_mode(None) == "auto"
    assert parse_tls_mode("") == "auto"
    assert parse_tls_mode("true") == "on"
    assert parse_tls_mode("false") == "off"
    assert parse_tls_mode("bogus") == "auto"
    assert parse_retries("3") == 3
    assert parse_retries("99") == 3
    assert parse_retries("-2") == 0
    assert parse_retries("not-int") == 0

    ca = tmp_path / "secret-ca-name.pem"
    cert = tmp_path / "secret-cert-name.pem"
    key = tmp_path / "secret-key-name.pem"
    ca.write_bytes(b"ca-pem-bytes")
    cert.write_bytes(b"cert-pem-bytes")
    key.write_bytes(b"key-pem-bytes")

    class _FakeChannel:
        def __init__(self) -> None:
            self.closed = False

        def close(self) -> None:
            self.closed = True

    class _FakeGrpc:
        class Compression:
            Gzip = "gzip"

        class StatusCode:
            UNAVAILABLE = "UNAVAILABLE"

        def __init__(self) -> None:
            self.ssl_calls: list[dict] = []
            self.secure_calls: list[tuple] = []
            self.insecure_calls: list[tuple] = []

        def ssl_channel_credentials(self, **kwargs):
            self.ssl_calls.append(kwargs)
            return ("fake-creds", kwargs)

        def secure_channel(self, target, credentials, options=None):
            self.secure_calls.append((target, credentials, options))
            return _FakeChannel()

        def insecure_channel(self, target, options=None):
            self.insecure_calls.append((target, options))
            return _FakeChannel()

    fake = _FakeGrpc()
    ca_only = build_channel_credentials(fake, ca_file=ca)
    assert ca_only[1] == {"root_certificates": b"ca-pem-bytes"}
    mtls = build_channel_credentials(
        fake, ca_file=ca, cert_file=cert, key_file=key
    )
    assert mtls[1] == {
        "root_certificates": b"ca-pem-bytes",
        "private_key": b"key-pem-bytes",
        "certificate_chain": b"cert-pem-bytes",
    }
    assert fake.ssl_calls[0] == {"root_certificates": b"ca-pem-bytes"}

    with pytest.raises(OtlpGrpcError) as excinfo:
        build_channel_credentials(fake, cert_file=cert)
    assert "certificate and key" in str(excinfo.value)
    with pytest.raises(OtlpGrpcError) as excinfo:
        build_channel_credentials(fake, key_file=key)
    assert "certificate and key" in str(excinfo.value)

    missing = tmp_path / "missing-secret-path.pem"
    with pytest.raises(OtlpGrpcError) as excinfo:
        build_channel_credentials(fake, ca_file=missing)
    message = str(excinfo.value)
    assert "CA file is not readable" in message
    assert "missing-secret-path" not in message

    class _BrokenGrpc(_FakeGrpc):
        def ssl_channel_credentials(self, **kwargs):
            raise ValueError("PRIVATE KEY leaked-content")

    with pytest.raises(OtlpGrpcError) as excinfo:
        build_channel_credentials(_BrokenGrpc(), ca_file=ca)
    message = str(excinfo.value)
    assert "invalid OTLP gRPC TLS credentials" in message
    assert "leaked-content" not in message

    options = dict(
        build_channel_options(
            server_name_override="collector.internal",
            max_message_bytes=2 * 1024 * 1024,
            keepalive_seconds=30,
        )
    )
    assert options["grpc.max_receive_message_length"] == 2 * 1024 * 1024
    assert options["grpc.max_send_message_length"] == 2 * 1024 * 1024
    assert options["grpc.ssl_target_name_override"] == "collector.internal"
    assert options["grpc.keepalive_time_ms"] == 30000
    assert options["grpc.keepalive_timeout_ms"] == 10000
    assert options["grpc.keepalive_permit_without_calls"] == 1
    assert "grpc.ssl_target_name_override" not in dict(build_channel_options())

    # tls_mode 解析：auto 有材料即 TLS；on/off 强制覆盖 insecure。
    assert OtlpGrpcExporter("collector:4317", tls_mode="auto", ca_file=ca).insecure is False
    assert OtlpGrpcExporter("collector:4317", tls_mode="off", ca_file=ca).insecure is True
    assert OtlpGrpcExporter("collector:4317", tls_mode="on", insecure=True).insecure is False
    assert OtlpGrpcExporter("collector:4317", tls_mode="auto", insecure=True).insecure is True
    assert OtlpGrpcExporter("collector:4317", tls_mode="auto", insecure=False).insecure is False

    with pytest.raises(OtlpGrpcError) as excinfo:
        OtlpGrpcExporter("collector:4317", tls_mode="on", cert_file=cert)
    assert "certificate and key" in str(excinfo.value)

    secure_exporter = OtlpGrpcExporter(
        "collector:4317",
        tls_mode="on",
        ca_file=ca,
        cert_file=cert,
        key_file=key,
        server_name_override="collector.internal",
        max_message_bytes=1048576,
        keepalive_seconds=15,
    )
    channel = secure_exporter._ensure_channel(fake)
    assert secure_exporter._ensure_channel(fake) is channel
    assert fake.insecure_calls == []
    target, creds, channel_options = fake.secure_calls[0]
    assert target == "collector:4317"
    assert creds[1]["private_key"] == b"key-pem-bytes"
    assert creds[1]["certificate_chain"] == b"cert-pem-bytes"
    opts = dict(channel_options)
    assert opts["grpc.ssl_target_name_override"] == "collector.internal"
    assert opts["grpc.max_receive_message_length"] == 1048576
    assert opts["grpc.max_send_message_length"] == 1048576
    assert opts["grpc.keepalive_time_ms"] == 15000
    secure_exporter.close()
    assert channel.closed is True
    secure_exporter.close()

    insecure_fake = _FakeGrpc()
    insecure_exporter = OtlpGrpcExporter(
        "collector:4317", insecure=True, max_message_bytes=2048
    )
    insecure_exporter._ensure_channel(insecure_fake)
    assert insecure_fake.secure_calls == []
    target, raw_options = insecure_fake.insecure_calls[0]
    assert target == "collector:4317"
    assert dict(raw_options) == {
        "grpc.max_receive_message_length": 2048,
        "grpc.max_send_message_length": 2048,
    }
    insecure_exporter.close()

    # 构造器读取环境变量。
    monkeypatch.setenv("IPPBX_OTLP_GRPC_TLS", "on")
    monkeypatch.setenv("IPPBX_OTLP_GRPC_CA_FILE", str(ca))
    monkeypatch.setenv("IPPBX_OTLP_GRPC_MAX_MESSAGE_BYTES", "8192")
    monkeypatch.setenv("IPPBX_OTLP_GRPC_KEEPALIVE_SECONDS", "20")
    monkeypatch.setenv("IPPBX_OTLP_GRPC_RETRIES", "2")
    env_exporter = OtlpGrpcExporter("collector:4317")
    assert env_exporter.insecure is False
    assert env_exporter.retries == 2
    assert env_exporter._max_message_bytes == 8192
    assert env_exporter._keepalive_seconds == 20.0


def test_binary_metadata_base64_bytes_and_invalid_error_no_leak():
    assert coerce_headers({"Trace-Bin": "AQID", "X-Text": "ok"}) == (
        ("trace-bin", b"\x01\x02\x03"),
        ("x-text", "ok"),
    )
    assert coerce_headers([("X-Raw-BIN", b"\x00\xff")]) == (
        ("x-raw-bin", b"\x00\xff"),
    )
    assert coerce_headers("X-Bin=AQID,X-Text=1") == (
        ("x-bin", b"\x01\x02\x03"),
        ("x-text", "1"),
    )

    with _collector() as server:
        with OtlpGrpcExporter(
            server.endpoint,
            timeout=2.0,
            headers={"Trace-Bin": "AQID", "X-Text": "ok"},
        ) as exporter:
            assert exporter.header_names == ["trace-bin", "x-text"]
            assert exporter.export_json_payload("traces", _sample_trace_payload()) is not None
            raw_meta = server.metadata_raw["traces"][0]
            assert raw_meta.get("trace-bin") == b"\x01\x02\x03"
            assert server.metadata["traces"][0].get("x-text") == "ok"

        assert (
            export_json_payload(
                "logs",
                _sample_logs_payload(),
                endpoint=server.endpoint,
                timeout=2.0,
                headers=[("X-Raw-BIN", b"\x00\xff")],
            )
            is not None
        )
        assert server.metadata_raw["logs"][0].get("x-raw-bin") == b"\x00\xff"

        before = server.count("traces")
        secret_value = "SECRET-NOT-VALID-BASE64!!!"
        with pytest.raises(OtlpGrpcError) as excinfo:
            export_json_payload(
                "traces",
                _sample_trace_payload(),
                endpoint=server.endpoint,
                timeout=1.0,
                headers={"Auth-Bin": secret_value},
            )
        message = str(excinfo.value)
        assert "auth-bin" in message
        assert "invalid base64" in message
        assert secret_value not in message
        assert server.count("traces") == before


def test_partial_success_diagnostics_sanitized_and_rate_limited(caplog):
    with _collector() as server:
        server.partial_success["traces"] = (2, "dropped spans password=hunter2")
        server.partial_success["metrics"] = (3, "bad data points")
        server.partial_success["logs"] = (1, "bad log records")
        caplog.set_level(logging.WARNING, logger="app.core.otlp_grpc")
        with OtlpGrpcExporter(server.endpoint, timeout=2.0) as exporter:
            response = exporter.export_json_payload("traces", _sample_trace_payload())
            assert response is not None
            assert response.partial_success.rejected_spans == 2
            result = exporter.last_result
            assert result["ok"] is True
            assert result["signal"] == "traces"
            assert result["partial_success"] is True
            assert result["rejected_count"] == 2
            assert result["partial_error"] == "dropped spans password=***"
            assert "hunter2" not in json.dumps(result)
            stats = exporter.stats
            assert stats["partial_successes"] == 1
            assert stats["partial_success"] is True
            assert stats["rejected_count"] == 2
            assert stats["partial_error"] == "dropped spans password=***"
            assert exporter.partial_success is True
            assert exporter.rejected_count == 2
            assert exporter.partial_error == "dropped spans password=***"

            exporter.export_json_payload("traces", _sample_trace_payload())
            assert exporter.stats["partial_successes"] == 2
            warnings = [
                record
                for record in caplog.records
                if "partial success" in record.getMessage()
            ]
            assert len(warnings) == 1
            assert "hunter2" not in warnings[0].getMessage()
            assert "password=***" in warnings[0].getMessage()

            server.partial_success.pop("traces")
            exporter.export_json_payload("traces", _sample_trace_payload())
            result = exporter.last_result
            assert result["partial_success"] is False
            assert result["rejected_count"] == 0
            assert result["partial_error"] is None

        export_json_payload(
            "metrics",
            _sample_metrics_payload(),
            endpoint=server.endpoint,
            timeout=2.0,
        )
        metrics_result = last_export_result()
        assert metrics_result["signal"] == "metrics"
        assert metrics_result["partial_success"] is True
        assert metrics_result["rejected_count"] == 3
        assert metrics_result["partial_error"] == "bad data points"

        export_json_payload(
            "logs",
            _sample_logs_payload(),
            endpoint=server.endpoint,
            timeout=2.0,
        )
        logs_result = last_export_result()
        assert logs_result["signal"] == "logs"
        assert logs_result["partial_success"] is True
        assert logs_result["rejected_count"] == 1
        assert logs_result["partial_error"] == "bad log records"


def test_retries_unavailable_then_success_and_default_zero(monkeypatch):
    with _collector() as server:
        server.fail_unavailable["traces"] = 1
        with pytest.raises(OtlpGrpcError) as excinfo:
            export_json_payload(
                "traces",
                _sample_trace_payload(),
                endpoint=server.endpoint,
                timeout=1.0,
                retries=0,
            )
        assert "OTLP gRPC traces export failed" in str(excinfo.value)
        assert server.attempts["traces"] == 1
        assert last_export_result()["ok"] is False

        server.fail_unavailable["traces"] = 2
        before_attempts = server.attempts["traces"]
        response = export_json_payload(
            "traces",
            _sample_trace_payload(),
            endpoint=server.endpoint,
            timeout=1.5,
            retries=2,
        )
        assert response is not None
        assert server.attempts["traces"] - before_attempts == 3
        assert server.count("traces") == 1
        result = last_export_result()
        assert result["ok"] is True
        assert result["attempts"] == 3
        assert result["partial_success"] is False

        monkeypatch.setenv("IPPBX_OTLP_GRPC_RETRIES", "2")
        server.fail_unavailable["traces"] = 1
        before_attempts = server.attempts["traces"]
        response = export_json_payload(
            "traces",
            _sample_trace_payload(),
            endpoint=server.endpoint,
            timeout=1.5,
        )
        assert response is not None
        assert server.attempts["traces"] - before_attempts == 2
        assert last_export_result()["attempts"] == 2


def test_real_local_tls_and_mtls_roundtrip(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    material = _generate_tls_material(tmp_path)
    import grpc

    mtls_server_creds = grpc.ssl_server_credentials(
        [(material["server_key"], material["server_cert"])],
        root_certificates=material["ca_cert"],
        require_client_auth=True,
    )
    with _collector(tls_server_credentials=mtls_server_creds) as server:
        with pytest.raises(OtlpGrpcError) as excinfo:
            export_json_payload(
                "traces",
                _sample_trace_payload(),
                endpoint=server.target,
                timeout=2.0,
                tls_mode="on",
                ca_file=str(material["ca_cert_path"]),
                server_name_override="localhost",
            )
        message = str(excinfo.value)
        assert "OTLP gRPC traces export failed" in message
        assert "PRIVATE KEY" not in message

        monkeypatch.setenv("IPPBX_OTLP_GRPC_TLS", "on")
        monkeypatch.setenv("IPPBX_OTLP_GRPC_CA_FILE", str(material["ca_cert_path"]))
        monkeypatch.setenv(
            "IPPBX_OTLP_GRPC_CERT_FILE", str(material["client_cert_path"])
        )
        monkeypatch.setenv(
            "IPPBX_OTLP_GRPC_KEY_FILE", str(material["client_key_path"])
        )
        monkeypatch.setenv("IPPBX_OTLP_GRPC_SERVER_NAME_OVERRIDE", "localhost")
        response = export_json_payload(
            "traces",
            _sample_trace_payload(),
            endpoint=server.target,
            timeout=3.0,
            insecure=True,
        )
        assert response is not None
        assert server.count("traces") == 1

    tls_server_creds = grpc.ssl_server_credentials(
        [(material["server_key"], material["server_cert"])]
    )
    with _collector(tls_server_credentials=tls_server_creds) as server:
        monkeypatch.delenv("IPPBX_OTLP_GRPC_CERT_FILE", raising=False)
        monkeypatch.delenv("IPPBX_OTLP_GRPC_KEY_FILE", raising=False)
        response = export_json_payload(
            "metrics",
            _sample_metrics_payload(),
            endpoint=server.target,
            timeout=3.0,
            insecure=True,
        )
        assert response is not None
        assert server.count("metrics") == 1

        monkeypatch.setenv("IPPBX_OTLP_GRPC_CA_FILE", str(tmp_path / "wrong-ca.pem"))
        (tmp_path / "wrong-ca.pem").write_bytes(b"not-a-cert")
        with pytest.raises(OtlpGrpcError) as excinfo:
            export_json_payload(
                "metrics",
                _sample_metrics_payload(),
                endpoint=server.target,
                timeout=1.0,
                insecure=True,
            )
        message = str(excinfo.value)
        assert "OTLP gRPC" in message
        assert "not-a-cert" not in message
        assert "wrong-ca" not in message


def _tls_rotation_material(tmp_path, name: str) -> dict:
    directory = tmp_path / name
    directory.mkdir()
    return _generate_tls_material(directory)


def _replace_tls_file(path, data: bytes) -> None:
    """原子替换证书文件，并确保 stat 指纹变化（模拟真实热更新）。"""
    before = os.stat(path)
    tmp = path.with_name(path.name + ".next")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    after = os.stat(path)
    if (after.st_mtime_ns, after.st_size) == (before.st_mtime_ns, before.st_size):
        # 少数文件系统 mtime 粒度较粗；显式推进 mtime 避免测试假阴性。
        os.utime(path, ns=(after.st_atime_ns, after.st_mtime_ns + 1_000_000_000))


def test_real_local_tls_ca_file_hot_reload_rotation(tmp_path):
    pytest.importorskip("cryptography")
    import grpc

    old_set = _tls_rotation_material(tmp_path, "ca1")
    new_set = _tls_rotation_material(tmp_path, "ca2")
    ca_path = tmp_path / "active-ca.pem"
    ca_path.write_bytes(old_set["ca_cert"])
    old_server_creds = grpc.ssl_server_credentials(
        [(old_set["server_key"], old_set["server_cert"])]
    )
    new_server_creds = grpc.ssl_server_credentials(
        [(new_set["server_key"], new_set["server_cert"])]
    )

    with contextlib.ExitStack() as stack:
        server = stack.enter_context(
            _collector(tls_server_credentials=old_server_creds)
        )
        port = server.port
        exporter = OtlpGrpcExporter(
            server.target,
            tls_mode="on",
            ca_file=str(ca_path),
            server_name_override="localhost",
            tls_reload_seconds=0,
            timeout=3.0,
        )
        stack.callback(exporter.close)
        assert exporter.insecure is False

        response = exporter.export_json_payload("traces", _sample_trace_payload())
        assert response is not None
        assert server.count("traces") == 1
        first_channel = exporter._channel
        assert first_channel is not None
        assert exporter.stats["tls_reloads"] == 0
        assert exporter.stats["tls_reload_failures"] == 0

        # 服务端换到新 CA 签发的新证书并复用同一端口，客户端只替换 CA 文件。
        server.close()
        server = _collector_on_port(port, tls_server_credentials=new_server_creds)
        stack.callback(server.close)
        _replace_tls_file(ca_path, new_set["ca_cert"])

        response = exporter.export_json_payload("traces", _sample_trace_payload())
        assert response is not None
        assert server.count("traces") == 1
        assert exporter._channel is not first_channel
        stats = exporter.stats
        assert stats["tls_reloads"] == 1
        assert stats["tls_reload_failures"] == 0
        assert stats["exports"] == 2
        assert stats["last_result"]["ok"] is True


def test_real_local_mtls_cert_key_and_ca_hot_reload_rotation(tmp_path):
    pytest.importorskip("cryptography")
    import grpc

    old_set = _tls_rotation_material(tmp_path, "mtls1")
    new_set = _tls_rotation_material(tmp_path, "mtls2")
    ca_path = tmp_path / "mtls-ca.pem"
    cert_path = tmp_path / "mtls-client.pem"
    key_path = tmp_path / "mtls-client.key"
    ca_path.write_bytes(old_set["ca_cert"])
    cert_path.write_bytes(old_set["client_cert"])
    key_path.write_bytes(old_set["client_key"])
    old_server_creds = grpc.ssl_server_credentials(
        [(old_set["server_key"], old_set["server_cert"])],
        root_certificates=old_set["ca_cert"],
        require_client_auth=True,
    )
    new_server_creds = grpc.ssl_server_credentials(
        [(new_set["server_key"], new_set["server_cert"])],
        root_certificates=new_set["ca_cert"],
        require_client_auth=True,
    )

    with contextlib.ExitStack() as stack:
        server = stack.enter_context(
            _collector(tls_server_credentials=old_server_creds)
        )
        port = server.port
        exporter = OtlpGrpcExporter(
            server.target,
            tls_mode="on",
            ca_file=str(ca_path),
            cert_file=str(cert_path),
            key_file=str(key_path),
            server_name_override="localhost",
            tls_reload_seconds=0,
            timeout=3.0,
        )
        stack.callback(exporter.close)
        assert exporter.insecure is False

        response = exporter.export_json_payload("traces", _sample_trace_payload())
        assert response is not None
        assert server.count("traces") == 1
        first_channel = exporter._channel
        assert first_channel is not None
        assert exporter.stats["tls_reloads"] == 0
        assert exporter.stats["tls_reload_failures"] == 0

        # 服务端切换为 CA2 签发并校验 CA2 客户端证书；客户端更新 CA+证书+私钥。
        server.close()
        server = _collector_on_port(port, tls_server_credentials=new_server_creds)
        stack.callback(server.close)
        _replace_tls_file(ca_path, new_set["ca_cert"])
        _replace_tls_file(cert_path, new_set["client_cert"])
        _replace_tls_file(key_path, new_set["client_key"])

        response = exporter.export_json_payload("traces", _sample_trace_payload())
        assert response is not None
        assert server.count("traces") == 1
        assert exporter._channel is not first_channel
        stats = exporter.stats
        assert stats["tls_reloads"] == 1
        assert stats["tls_reload_failures"] == 0
        assert stats["exports"] == 2
        assert stats["last_result"]["ok"] is True


def test_parse_retry_split_tls_reload_options_and_env(monkeypatch):
    assert parse_retry_deadline_seconds("") == 10.0
    assert parse_retry_deadline_seconds("0.01") == 0.05
    assert parse_retry_deadline_seconds("999") == 120.0
    assert parse_retry_deadline_seconds("bad") == 10.0
    assert parse_retry_jitter(None) is True
    assert parse_retry_jitter("false") is False
    assert parse_retry_jitter("0") is False
    assert parse_partial_split_depth("") == 0
    assert parse_partial_split_depth("9") == 4
    assert parse_partial_split_depth("-1") == 0
    assert parse_partial_split_depth("bad") == 0
    assert parse_tls_reload_seconds("") == 300.0
    assert parse_tls_reload_seconds("0") == 0.0
    assert parse_tls_reload_seconds("-5") == 300.0
    assert parse_tls_reload_seconds("999999") == 86400.0

    monkeypatch.setenv("IPPBX_OTLP_GRPC_RETRY_DEADLINE_SECONDS", "2.5")
    monkeypatch.setenv("IPPBX_OTLP_GRPC_RETRY_JITTER", "false")
    monkeypatch.setenv("IPPBX_OTLP_GRPC_PARTIAL_SPLIT_DEPTH", "3")
    monkeypatch.setenv("IPPBX_OTLP_GRPC_TLS_RELOAD_SECONDS", "0")
    exporter = OtlpGrpcExporter("collector:4317")
    try:
        assert exporter.retry_deadline_seconds == 2.5
        assert exporter.retry_jitter is False
        assert exporter.partial_split_depth == 3
        assert exporter.tls_reload_seconds == 0.0
    finally:
        exporter.close()


def test_tls_material_hot_reload_success_failure_and_rate_limited_warning(
    tmp_path, caplog
):
    ca = tmp_path / "private-ca-name.pem"
    cert = tmp_path / "private-cert-name.pem"
    key = tmp_path / "private-key-name.pem"
    ca.write_bytes(b"ca-v1")
    cert.write_bytes(b"cert-v1")
    key.write_bytes(b"key-v1")

    class _HotReloadChannel:
        def __init__(self) -> None:
            self.closed = False

        def close(self) -> None:
            self.closed = True

    class _HotReloadGrpc:
        class Compression:
            Gzip = "gzip"

        class StatusCode:
            UNAVAILABLE = "UNAVAILABLE"

        def __init__(self) -> None:
            self.fail_ssl = False
            self.ssl_calls: list[dict] = []
            self.secure_calls: list[tuple] = []

        def ssl_channel_credentials(self, **kwargs):
            if self.fail_ssl:
                raise ValueError("PRIVATE KEY secret-should-not-appear")
            self.ssl_calls.append(kwargs)
            return ("fake-creds", kwargs)

        def secure_channel(self, target, credentials, options=None):
            channel = _HotReloadChannel()
            self.secure_calls.append((target, credentials, options, channel))
            return channel

    fake = _HotReloadGrpc()
    exporter = OtlpGrpcExporter(
        "collector:4317",
        tls_mode="on",
        ca_file=ca,
        cert_file=cert,
        key_file=key,
        tls_reload_seconds=0,
    )
    try:
        channel1 = exporter._ensure_channel(fake)
        assert exporter._ensure_channel(fake) is channel1
        assert len(fake.secure_calls) == 1
        assert fake.ssl_calls[0]["root_certificates"] == b"ca-v1"
        assert fake.ssl_calls[0]["certificate_chain"] == b"cert-v1"
        assert fake.ssl_calls[0]["private_key"] == b"key-v1"
        assert exporter.stats["tls_reloads"] == 0
        assert exporter.stats["tls_reload_failures"] == 0

        ca.write_bytes(b"ca-v2-rotated")
        channel2 = exporter._ensure_channel(fake)
        assert channel2 is not channel1
        assert channel1.closed is True
        assert channel2.closed is False
        assert len(fake.secure_calls) == 2
        assert fake.ssl_calls[-1]["root_certificates"] == b"ca-v2-rotated"
        assert exporter.stats["tls_reloads"] == 1
        assert exporter.stats["tls_reload_failures"] == 0

        caplog.set_level(logging.WARNING, logger="app.core.otlp_grpc")
        fake.fail_ssl = True
        ca.write_bytes(b"ca-v3-bad-credentials-material")
        assert exporter._ensure_channel(fake) is channel2
        assert channel2.closed is False
        assert len(fake.secure_calls) == 2
        assert exporter.stats["tls_reloads"] == 1
        assert exporter.stats["tls_reload_failures"] == 1

        # 失败后保留旧 channel，继续尝试（文件缺失也是瞬态失败），warning 30s 限流。
        ca.unlink()
        assert exporter._ensure_channel(fake) is channel2
        assert channel2.closed is False
        assert exporter.stats["tls_reload_failures"] == 2
        warnings = [
            record
            for record in caplog.records
            if "TLS credentials reload failed" in record.getMessage()
        ]
        assert len(warnings) == 1
        message = warnings[0].getMessage()
        assert "keeping existing channel" in message
        assert "PRIVATE KEY" not in message
        assert "secret-should-not-appear" not in message
        assert "private-ca-name" not in message

        fake.fail_ssl = False
        ca.write_bytes(b"ca-v4-restored-and-longer")
        channel3 = exporter._ensure_channel(fake)
        assert channel3 is not channel2
        assert channel2.closed is True
        assert fake.ssl_calls[-1]["root_certificates"] == b"ca-v4-restored-and-longer"
        assert exporter.stats["tls_reloads"] == 2
        assert exporter.stats["tls_reload_failures"] == 2
    finally:
        exporter.close()


def test_tls_reload_interval_skips_unchanged_checks(tmp_path, monkeypatch):
    ca = tmp_path / "ca.pem"
    ca.write_bytes(b"ca-one")

    class _FakeChannel:
        def close(self) -> None:
            pass

    class _FakeGrpc:
        class Compression:
            Gzip = "gzip"

        class StatusCode:
            UNAVAILABLE = "UNAVAILABLE"

        def __init__(self) -> None:
            self.ssl_calls = 0

        def ssl_channel_credentials(self, **kwargs):
            self.ssl_calls += 1
            return ("fake-creds", kwargs)

        def secure_channel(self, target, credentials, options=None):
            return _FakeChannel()

    clock = {"now": 1000.0}
    monkeypatch.setattr(otlp_grpc, "_monotonic", lambda: clock["now"])
    fake = _FakeGrpc()
    exporter = OtlpGrpcExporter(
        "collector:4317",
        tls_mode="on",
        ca_file=ca,
        tls_reload_seconds=300,
    )
    try:
        exporter._ensure_channel(fake)
        assert fake.ssl_calls == 1
        ca.write_bytes(b"ca-two-rotated")
        clock["now"] += 299
        exporter._ensure_channel(fake)
        assert fake.ssl_calls == 1
        clock["now"] += 2
        exporter._ensure_channel(fake)
        assert fake.ssl_calls == 2
        assert exporter.stats["tls_reloads"] == 1
    finally:
        exporter.close()


def test_retry_deadline_budget_and_jitter_with_fake_clock(monkeypatch):
    clock = {"now": 500.0}
    sleeps: list[float] = []
    monkeypatch.setattr(otlp_grpc, "_monotonic", lambda: clock["now"])

    def fake_sleep(delay: float) -> None:
        sleeps.append(delay)
        clock["now"] += delay

    monkeypatch.setattr(otlp_grpc, "_sleep", fake_sleep)
    uniform_calls: list[tuple[float, float]] = []

    def fake_uniform(low: float, high: float) -> float:
        uniform_calls.append((low, high))
        return 0.6

    monkeypatch.setattr(otlp_grpc, "_random_uniform", fake_uniform)

    with _collector() as server:
        # deadline 0.08：第一次退避 0.05 后仅剩 0.03，第二次退避 0.10 超预算不等待。
        server.fail_unavailable["traces"] = 10
        with pytest.raises(OtlpGrpcError):
            export_json_payload(
                "traces",
                _sample_trace_payload(),
                endpoint=server.endpoint,
                timeout=1.0,
                retries=3,
                retry_jitter=False,
                retry_deadline_seconds=0.08,
            )
        assert sleeps == [pytest.approx(0.05)]
        assert server.attempts["traces"] == 2
        result = last_export_result()
        assert result["ok"] is False
        assert result["attempts"] == 2
        assert uniform_calls == []

        # retries=0 行为不变：不重试也不受 deadline 影响。
        clock["now"] = 600.0
        sleeps.clear()
        before_attempts = server.attempts["traces"]
        server.fail_unavailable["traces"] = 1
        with pytest.raises(OtlpGrpcError):
            export_json_payload(
                "traces",
                _sample_trace_payload(),
                endpoint=server.endpoint,
                timeout=1.0,
                retries=0,
                retry_deadline_seconds=0.05,
            )
        assert sleeps == []
        assert server.attempts["traces"] - before_attempts == 1
        assert last_export_result()["attempts"] == 1

        # jitter=true：0.05 * uniform(0.5, 1.0)=0.6 -> 0.03。
        clock["now"] = 700.0
        sleeps.clear()
        server.fail_unavailable["traces"] = 1
        response = export_json_payload(
            "traces",
            _sample_trace_payload(),
            endpoint=server.endpoint,
            timeout=1.0,
            retries=1,
            retry_jitter=True,
            retry_deadline_seconds=10.0,
        )
        assert response is not None
        assert sleeps == [pytest.approx(0.03)]
        assert uniform_calls == [(0.5, 1.0)]
        assert last_export_result()["attempts"] == 2

        # jitter=false：保持确定退避 0.05。
        clock["now"] = 800.0
        sleeps.clear()
        uniform_calls.clear()
        server.fail_unavailable["traces"] = 1
        response = export_json_payload(
            "traces",
            _sample_trace_payload(),
            endpoint=server.endpoint,
            timeout=1.0,
            retries=1,
            retry_jitter=False,
            retry_deadline_seconds=10.0,
        )
        assert response is not None
        assert sleeps == [pytest.approx(0.05)]
        assert uniform_calls == []


def test_partial_success_split_depth_logs_residual_and_depth_zero_unchanged(caplog):
    payload = _multi_logs_payload(["ok-1", "bad-record", "ok-3", "ok-4"])

    def reject_bad(request):
        bodies = _log_request_bodies(request)
        if "bad-record" in bodies:
            return (len(bodies), "rejected batch containing bad record password=hunter2")
        return None

    with _collector() as server:
        server.reject_if["logs"] = reject_bad
        with OtlpGrpcExporter(
            server.endpoint, timeout=2.0, partial_split_depth=0
        ) as exporter:
            response = exporter.export_payload("logs", payload)
            assert response.partial_success.rejected_log_records == 4
            assert server.count("logs") == 1
            result = exporter.last_result
            assert result["rejected_count"] == 4
            assert result["partial_success"] is True
            assert "split_requests" not in result
            assert exporter.stats["partial_successes"] == 1

    for depth, expected_rejected, expected_requests, expected_split, expected_accepted in (
        (1, 2, 3, 2, ["ok-3", "ok-4"]),
        (2, 1, 5, 4, ["ok-1", "ok-3", "ok-4"]),
    ):
        with _collector() as server:
            server.reject_if["logs"] = reject_bad
            caplog.set_level(logging.WARNING, logger="app.core.otlp_grpc")
            with OtlpGrpcExporter(
                server.endpoint, timeout=2.0, partial_split_depth=depth
            ) as exporter:
                response = exporter.export_payload("logs", payload)
                assert response.partial_success.rejected_log_records == expected_rejected
                assert server.count("logs") == expected_requests
                result = exporter.last_result
                assert result["ok"] is True
                assert result["partial_success"] is True
                assert result["rejected_count"] == expected_rejected
                assert result["split_requests"] == expected_split
                assert result["split_recovered"] is False
                assert "hunter2" not in json.dumps(result)
                assert "password=***" in (result["partial_error"] or "")
                stats = exporter.stats
                assert stats["rejected_count"] == expected_rejected
                assert stats["split_requests"] == expected_split
                assert stats["partial_successes"] == 1
                accepted = [
                    body
                    for request in server.requests["logs"]
                    if reject_bad(request) is None
                    for body in _log_request_bodies(request)
                ]
                assert sorted(accepted) == expected_accepted


def test_partial_success_split_recovers_all_and_resets_partial_state():
    payload = _multi_logs_payload(["left", "right"])

    def reject_oversize(request):
        bodies = _log_request_bodies(request)
        if len(bodies) > 1:
            return (len(bodies), "batch too large")
        return None

    with _collector() as server:
        server.reject_if["logs"] = reject_oversize
        with OtlpGrpcExporter(
            server.endpoint, timeout=2.0, partial_split_depth=1
        ) as exporter:
            response = exporter.export_payload("logs", payload)
            assert response.partial_success.rejected_log_records == 0
            assert response.partial_success.error_message == ""
            result = exporter.last_result
            assert result["partial_success"] is False
            assert result["rejected_count"] == 0
            assert result["partial_error"] is None
            assert result["split_requests"] == 2
            assert result["split_recovered"] is True
            stats = exporter.stats
            assert stats["partial_success"] is False
            assert stats["partial_successes"] == 0
            assert stats["split_recovered"] is True
            assert server.count("logs") == 3
            accepted = sorted(
                body
                for request in server.requests["logs"]
                if reject_oversize(request) is None
                for body in _log_request_bodies(request)
            )
            assert accepted == ["left", "right"]


def test_partial_success_split_traces_and_metrics_metadata_preserved():
    trace_payload = _multi_traces_payload(["ok-span", "bad-span"])

    def reject_bad_span(request):
        names = _trace_request_names(request)
        if "bad-span" in names:
            return (len(names), "rejected batch containing bad span")
        return None

    with _collector() as server:
        server.reject_if["traces"] = reject_bad_span
        with OtlpGrpcExporter(
            server.endpoint, timeout=2.0, partial_split_depth=1
        ) as exporter:
            response = exporter.export_payload("traces", trace_payload)
            assert response.partial_success.rejected_spans == 1
            result = exporter.last_result
            assert result["rejected_count"] == 1
            assert result["split_requests"] == 2
            assert result["split_recovered"] is False
            accepted = [
                name
                for request in server.requests["traces"]
                if reject_bad_span(request) is None
                for name in _trace_request_names(request)
            ]
            assert accepted == ["ok-span"]

    metrics_payload = _sample_metrics_payload()

    def reject_post(request):
        points = _metric_request_points(request)
        if any(_point_method(point) == "POST" for _name, point in points):
            # 模拟接收端拒绝整批（rejected_count=批次总数），拆分后逐半重试。
            return (len(points), "rejected batch containing POST data points")
        return None

    total_points = len(
        _metric_request_points(payload_to_protobuf("metrics", metrics_payload))
    )
    with _collector() as server:
        server.reject_if["metrics"] = reject_post
        with OtlpGrpcExporter(
            server.endpoint, timeout=2.0, partial_split_depth=0
        ) as exporter:
            response = exporter.export_payload("metrics", metrics_payload)
            assert response.partial_success.rejected_data_points == total_points
            assert server.count("metrics") == 1
            result = exporter.last_result
            assert result["rejected_count"] == total_points
            assert "split_requests" not in result

    with _collector() as server:
        server.reject_if["metrics"] = reject_post
        with OtlpGrpcExporter(
            server.endpoint, timeout=2.0, partial_split_depth=4
        ) as exporter:
            response = exporter.export_payload("metrics", metrics_payload)
            assert response.partial_success.rejected_data_points == 2
            assert server.count("metrics") > 1
            result = exporter.last_result
            assert result["rejected_count"] == 2
            assert result["partial_success"] is True
            assert result["split_requests"] > 0
            assert result["split_recovered"] is False
            accepted_requests = [
                request
                for request in server.requests["metrics"]
                if reject_post(request) is None
            ]
            assert accepted_requests
            accepted_points = [
                (name, point)
                for request in accepted_requests
                for name, point in _metric_request_points(request)
            ]
            assert len(accepted_points) == total_points - 2
            get_hist = []
            get_sum = []
            for request in accepted_requests:
                resource = request.resource_metrics[0]
                attrs = _attr_map_proto(resource.resource.attributes)
                assert attrs["service.name"].string_value == "grpc-metrics-svc"
                for metric in resource.scope_metrics[0].metrics:
                    data_field = metric.WhichOneof("data")
                    assert data_field is not None
                    assert len(getattr(metric, data_field).data_points) > 0
                    if data_field == "histogram":
                        assert metric.histogram.aggregation_temporality == 1
                        for point in metric.histogram.data_points:
                            assert list(point.explicit_bounds) == [0.1, 1.0]
                            assert len(point.bucket_counts) == 3
            for name, point in accepted_points:
                if name == "ippbx_http_request_duration_seconds" and _point_method(
                    point
                ) == "GET":
                    get_hist.append(point)
                if name == "ippbx_http_requests_total" and _point_method(
                    point
                ) == "GET":
                    get_sum.append(point)
            assert len(get_hist) == 1
            assert get_hist[0].count == 2
            assert get_hist[0].sum == pytest.approx(0.55)
            assert list(get_hist[0].bucket_counts) == [1, 1, 0]
            assert list(get_hist[0].explicit_bounds) == [0.1, 1.0]
            assert len(get_sum) == 1
            assert get_sum[0].as_int == 2
