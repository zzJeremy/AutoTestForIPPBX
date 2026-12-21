"""标准库 OTLP/HTTP JSON 指标导出器（R-07 follow-up）。

设计要点：
- 与 ``app.core.tracing`` 的 OTLP 导出保持同风格：默认关闭，仅使用标准库
  ``urllib`` 周期 POST，不引入 opentelemetry-sdk 依赖。
- 环境变量：
  - ``IPPBX_OTLP_METRICS_ENABLED`` 默认 ``false``；
  - ``IPPBX_OTLP_METRICS_ENDPOINT`` 可为完整 ``.../v1/metrics`` 或 base URL
    （自动补 ``/v1/metrics``）；``IPPBX_OTLP_PROTOCOL=grpc``（或仅设置
    ``IPPBX_OTLP_GRPC_ENDPOINT``）时改用 OTLP/gRPC（默认
    ``http://127.0.0.1:4317``，``IPPBX_OTLP_GRPC_INSECURE`` 默认 true）；
  - ``IPPBX_OTLP_SERVICE_NAME`` 默认 ``ippbx-api``；
  - ``IPPBX_OTLP_METRICS_INTERVAL`` 默认 15 秒；
  - ``IPPBX_OTLP_EXPORT_TIMEOUT`` 默认 3 秒；
  - ``IPPBX_OTLP_HEADERS`` 同 tracing：JSON 对象或 ``key=value,key2=value2``，
    只随请求发送，绝不写入日志/统计/payload；
  - ``IPPBX_METRICS_SNAPSHOT_DIR`` 可选：配置后每次导出会合并未过期的 worker
    指标快照（只合并 ``ippbx_execution_*`` 业务计数器，跳过本进程快照）。
- 数据模型（``resourceMetrics/resource/scopeMetrics/scope/metrics``）：
  - 计数器（HTTP 请求/用例/批次）映射为 OTLP Sum，``isMonotonic=true``、
    ``aggregationTemporality=1``（CUMULATIVE，自进程启动累计，不做 delta）；
  - 在途请求/进程启动时间/运行时长/应用与 Python 信息映射为 Gauge；
  - HTTP 耗时映射为 Histogram，``aggregationTemporality=1``（CUMULATIVE），
    ``explicitBounds`` 来自采集器桶边界，``bucketCounts`` 为每桶非累计计数
    （长度 = len(explicitBounds) + 1，末尾为 +Inf 溢出桶）；
  - 标签统一为 ``{"key": ..., "value": {"stringValue": ...}}``；
  - ``startTimeUnixNano`` / ``timeUnixNano`` 为十进制整数字符串；
  - resource 属性仅含 ``service.name``。
- 失败安全：后台 daemon 线程周期导出，任何序列化/网络/HTTP 错误只更新统计
  并按 ``log_rate_limit`` 限流记录 warning，绝不向业务路径抛异常。
"""

from __future__ import annotations

import atexit
import decimal
import json
import logging
import math
import os
import platform
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from app.core import otlp_grpc
from app.core.metrics import (
    DEFAULT_SNAPSHOT_MAX_AGE_SECONDS,
    MetricsCollector,
    get_metrics,
    load_snapshots,
    snapshot_execution_counters,
)
from app.core.tracing import parse_otlp_headers, sanitize_text

logger = logging.getLogger(__name__)

DEFAULT_OTLP_METRICS_SERVICE_NAME = "ippbx-api"
DEFAULT_OTLP_METRICS_INTERVAL = 15.0
DEFAULT_OTLP_EXPORT_TIMEOUT = 3.0
DEFAULT_LOG_RATE_LIMIT_SECONDS = 30.0
MIN_OTLP_METRICS_INTERVAL = 0.05
MAX_OTLP_METRICS_INTERVAL = 86400.0
MIN_OTLP_EXPORT_TIMEOUT = 0.05
MAX_OTLP_EXPORT_TIMEOUT = 120.0
OTLP_METRICS_SCOPE_NAME = "ippbx-metrics"
OTLP_METRICS_SCOPE_VERSION = "1.0.0"
OTLP_METRICS_THREAD_NAME = "ippbx-otlp-metrics-exporter"
# OpenTelemetry proto: AGGREGATION_TEMPORALITY_CUMULATIVE = 1。
OTLP_AGGREGATION_TEMPORALITY_CUMULATIVE = 1


def _truthy_env(name: str) -> bool:
    value = os.getenv(name, "").strip().lower()
    return value in {"1", "true", "yes", "on"}


def _parse_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if not text:
        return default
    return text in {"1", "true", "yes", "on"}


def _parse_interval(value: Any, default: float = DEFAULT_OTLP_METRICS_INTERVAL) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed) or parsed <= 0:
        return default
    return max(MIN_OTLP_METRICS_INTERVAL, min(parsed, MAX_OTLP_METRICS_INTERVAL))


def _parse_timeout(value: Any, default: float = DEFAULT_OTLP_EXPORT_TIMEOUT) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed) or parsed <= 0:
        return default
    return max(MIN_OTLP_EXPORT_TIMEOUT, min(parsed, MAX_OTLP_EXPORT_TIMEOUT))


def _parse_log_rate_limit(value: Any, default: float = DEFAULT_LOG_RATE_LIMIT_SECONDS) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed) or parsed < 0:
        return default
    return parsed


def _coerce_headers(raw: Any) -> tuple[tuple[str, str], ...]:
    """规范化请求头为二元组；兼容 tracing.parse_otlp_headers 与二元组序列。"""
    if raw is None:
        return ()
    if isinstance(raw, (list, tuple)):
        if all(isinstance(item, (list, tuple)) and len(item) == 2 for item in raw):
            deduped: dict[str, tuple[str, str]] = {}
            for raw_key, raw_value in raw:
                key = str(raw_key).replace("\r", "").replace("\n", "").strip()
                value = str(raw_value).replace("\r", "").replace("\n", "").strip()
                if key:
                    deduped[key.lower()] = (key, value)
            return tuple(deduped.values())
    return parse_otlp_headers(raw)


def normalize_metrics_endpoint(endpoint: str) -> str:
    """把 base endpoint 归一化为 ``/v1/metrics`` 完整 URL（已带则保持不变）。"""
    value = str(endpoint or "").strip()
    if not value:
        return ""
    parts = urllib.parse.urlsplit(value)
    path = parts.path.rstrip("/")
    if not path.endswith("/v1/metrics"):
        path = f"{path}/v1/metrics"
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))


def _validated_endpoint(endpoint: str) -> str:
    normalized = normalize_metrics_endpoint(endpoint)
    if not normalized:
        return ""
    parts = urllib.parse.urlsplit(normalized)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        return ""
    return normalized


def _safe_endpoint(endpoint: str) -> str:
    normalized = normalize_metrics_endpoint(endpoint)
    if not normalized:
        return ""
    return sanitize_text(normalized, limit=512)


def _validated_grpc_endpoint(endpoint: str) -> str:
    try:
        return otlp_grpc.normalize_grpc_endpoint(
            endpoint or otlp_grpc.DEFAULT_OTLP_GRPC_ENDPOINT
        )
    except (TypeError, ValueError):
        return ""


def _safe_protocol_endpoint(protocol: str, endpoint: str, grpc_endpoint: str) -> str:
    if protocol == "grpc":
        target = _validated_grpc_endpoint(
            grpc_endpoint or otlp_grpc.DEFAULT_OTLP_GRPC_ENDPOINT
        )
        return otlp_grpc.safe_grpc_endpoint(target) if target else ""
    return _safe_endpoint(endpoint)


@dataclass(frozen=True)
class MetricsOtlpConfig:
    """OTLP 指标导出配置（headers 不在 repr 中输出）。"""

    enabled: bool = False
    endpoint: str = ""
    service_name: str = DEFAULT_OTLP_METRICS_SERVICE_NAME
    interval: float = DEFAULT_OTLP_METRICS_INTERVAL
    timeout: float = DEFAULT_OTLP_EXPORT_TIMEOUT
    headers: tuple[tuple[str, str], ...] = field(default_factory=tuple, repr=False)
    snapshot_dir: str = ""
    app_name: str = ""
    app_version: str = ""
    protocol: str = "http"
    grpc_endpoint: str = field(default="", repr=False)
    grpc_insecure: bool = True


_config: MetricsOtlpConfig | None = None


def _env_config() -> MetricsOtlpConfig:
    # core 层只读环境变量（与 app.config.Settings 的 IPPBX_* 环境变量同名），
    # 保持 core 不反向依赖 config/其他业务层；显式配置走 configure_otlp_metrics。
    grpc_endpoint = os.getenv("IPPBX_OTLP_GRPC_ENDPOINT", "").strip()
    return MetricsOtlpConfig(
        enabled=_truthy_env("IPPBX_OTLP_METRICS_ENABLED"),
        endpoint=os.getenv("IPPBX_OTLP_METRICS_ENDPOINT", "").strip(),
        service_name=(
            os.getenv("IPPBX_OTLP_SERVICE_NAME", "").strip()
            or DEFAULT_OTLP_METRICS_SERVICE_NAME
        ),
        interval=_parse_interval(os.getenv("IPPBX_OTLP_METRICS_INTERVAL", "")),
        timeout=_parse_timeout(os.getenv("IPPBX_OTLP_EXPORT_TIMEOUT", "")),
        headers=_coerce_headers(os.getenv("IPPBX_OTLP_HEADERS", "")),
        snapshot_dir=os.getenv("IPPBX_METRICS_SNAPSHOT_DIR", "").strip(),
        app_name=os.getenv("IPPBX_SERVICE_NAME", "").strip(),
        app_version="",
        protocol=otlp_grpc.resolve_otlp_protocol(
            os.getenv("IPPBX_OTLP_PROTOCOL", ""), grpc_endpoint
        ),
        grpc_endpoint=grpc_endpoint,
        grpc_insecure=_parse_bool(os.getenv("IPPBX_OTLP_GRPC_INSECURE", ""), True),
    )


def get_otlp_metrics_config() -> MetricsOtlpConfig:
    """返回当前 OTLP 指标配置；未显式配置时每次从环境变量解析。"""
    if _config is not None:
        return _config
    return _env_config()


def configure_otlp_metrics(
    enabled: bool | None = None,
    endpoint: str | None = None,
    service_name: str | None = None,
    *,
    interval: float | None = None,
    timeout: float | None = None,
    headers: Any = None,
    snapshot_dir: str | None = None,
    app_name: str | None = None,
    app_version: str | None = None,
    protocol: str | None = None,
    grpc_endpoint: str | None = None,
    grpc_insecure: bool | None = None,
) -> MetricsOtlpConfig:
    """配置 OTLP 指标导出；未传字段沿用当前/环境配置。

    仅更新配置并停止旧导出线程，需再调用 ``start_otlp_metrics_exporter()`` 启动。
    """
    global _config
    base = _config if _config is not None else _env_config()
    new_config = MetricsOtlpConfig(
        enabled=base.enabled if enabled is None else bool(enabled),
        endpoint=(
            base.endpoint if endpoint is None else str(endpoint or "").strip()
        ),
        service_name=(
            base.service_name if service_name is None else str(service_name or "").strip()
        )
        or DEFAULT_OTLP_METRICS_SERVICE_NAME,
        interval=(
            base.interval
            if interval is None
            else _parse_interval(interval, base.interval)
        ),
        timeout=(
            base.timeout if timeout is None else _parse_timeout(timeout, base.timeout)
        ),
        headers=base.headers if headers is None else _coerce_headers(headers),
        snapshot_dir=(
            base.snapshot_dir
            if snapshot_dir is None
            else str(snapshot_dir or "").strip()
        ),
        app_name=(base.app_name if app_name is None else str(app_name or "")).strip(),
        app_version=(
            base.app_version if app_version is None else str(app_version or "")
        ).strip(),
        protocol=(
            base.protocol if protocol is None else otlp_grpc.normalize_protocol(protocol)
        ),
        grpc_endpoint=(
            base.grpc_endpoint
            if grpc_endpoint is None
            else str(grpc_endpoint or "").strip()
        ),
        grpc_insecure=(
            base.grpc_insecure if grpc_insecure is None else bool(grpc_insecure)
        ),
    )
    _config = new_config
    _stop_exporter(timeout=0.2)
    return new_config


def _to_unix_nano(seconds: Any) -> str:
    try:
        value = decimal.Decimal(str(seconds))
    except (decimal.InvalidOperation, TypeError, ValueError):
        return "0"
    if not value.is_finite() or value <= 0:
        return "0"
    nanos = (value * decimal.Decimal(1_000_000_000)).to_integral_value(
        rounding=decimal.ROUND_HALF_UP
    )
    return str(int(nanos))


def _metric_attributes(labels: Mapping[str, Any]) -> list[dict[str, Any]]:
    """把字符串标签转为 OTLP KeyValue 列表（按 key 排序，值为 stringValue）。"""
    return [
        {"key": str(key), "value": {"stringValue": str(value)}}
        for key, value in sorted(labels.items(), key=lambda item: str(item[0]))
        if value is not None
    ]


def _data_point(
    labels: Mapping[str, Any],
    start_ns: str,
    time_ns: str,
    *,
    as_int: int | None = None,
    as_double: float | None = None,
) -> dict[str, Any]:
    point: dict[str, Any] = {
        "attributes": _metric_attributes(labels),
        "startTimeUnixNano": start_ns,
        "timeUnixNano": time_ns,
    }
    if as_int is not None:
        point["asInt"] = str(int(as_int))
    else:
        value = 0.0 if as_double is None else float(as_double)
        if not math.isfinite(value):
            value = 0.0
        point["asDouble"] = value
    return point


def _gauge(
    name: str,
    description: str,
    unit: str,
    points: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "unit": unit,
        "gauge": {"dataPoints": points},
    }


def _sum(
    name: str,
    description: str,
    unit: str,
    points: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "unit": unit,
        "sum": {
            "dataPoints": points,
            "aggregationTemporality": OTLP_AGGREGATION_TEMPORALITY_CUMULATIVE,
            "isMonotonic": True,
        },
    }


def _histogram(
    name: str,
    description: str,
    unit: str,
    points: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "unit": unit,
        "histogram": {
            "dataPoints": points,
            "aggregationTemporality": OTLP_AGGREGATION_TEMPORALITY_CUMULATIVE,
        },
    }


def _non_cumulative_bucket_counts(
    cumulative_counts: Iterable[Any],
    bucket_count: int,
    total_count: int,
) -> list[str]:
    """把采集器的 Prometheus 累计桶计数转换为 OTLP 要求的每桶非累计计数。"""
    raw_values = list(cumulative_counts)
    total = max(0, int(total_count))
    previous = 0
    counts: list[str] = []
    for index in range(bucket_count):
        raw = raw_values[index] if index < len(raw_values) else previous
        try:
            parsed = int(raw)
        except (TypeError, ValueError):
            parsed = previous
        current = min(total, max(previous, parsed))
        counts.append(str(current - previous))
        previous = current
    counts.append(str(max(0, total - previous)))
    return counts


def build_otlp_metrics_payload(
    collector: MetricsCollector | None = None,
    *,
    service_name: str = DEFAULT_OTLP_METRICS_SERVICE_NAME,
    now: float | None = None,
    app_name: str = "",
    app_version: str = "",
    snapshots: Iterable[Mapping[str, Any]] = (),
    local_pid: int | None = None,
    local_service: str = "api",
    max_age_seconds: float = DEFAULT_SNAPSHOT_MAX_AGE_SECONDS,
) -> dict[str, Any]:
    """把采集器状态（可选合并 worker 快照）转为 OTLP/HTTP JSON ExportMetricsServiceRequest。"""
    current = time.time() if now is None else float(now)
    extra_cases, extra_executions = snapshot_execution_counters(
        snapshots,
        local_pid=local_pid,
        local_service=local_service,
        now=current,
        max_age_seconds=max_age_seconds,
    )
    state = (
        collector if collector is not None else get_metrics()
    ).export_state(
        extra_execution_cases=extra_cases,
        extra_executions=extra_executions,
        now=current,
    )

    time_ns = _to_unix_nano(current)
    start_ns_metric = _to_unix_nano(state.get("start_time"))
    start_ns = min(int(start_ns_metric), int(time_ns))
    start_ns_text = str(start_ns)
    start_time = float(state.get("start_time") or 0.0)
    uptime = max(0.0, current - start_time) if start_time > 0 else 0.0
    in_flight = int(state.get("in_flight") or 0)

    metrics: list[dict[str, Any]] = [
        _gauge(
            "ippbx_app_info",
            "Application build information.",
            "1",
            [
                _data_point(
                    {"app": app_name, "version": app_version},
                    start_ns_text,
                    time_ns,
                    as_int=1,
                )
            ],
        ),
        _gauge(
            "ippbx_python_info",
            "Python runtime information.",
            "1",
            [
                _data_point(
                    {
                        "version": _python_version(),
                        "implementation": _python_implementation(),
                    },
                    start_ns_text,
                    time_ns,
                    as_int=1,
                )
            ],
        ),
        _gauge(
            "ippbx_process_start_time_seconds",
            "Process start time in unix seconds.",
            "s",
            [
                _data_point(
                    {},
                    start_ns_text,
                    time_ns,
                    as_double=round(start_time, 3),
                )
            ],
        ),
        _gauge(
            "ippbx_process_uptime_seconds",
            "Process uptime in seconds.",
            "s",
            [_data_point({}, start_ns_text, time_ns, as_double=round(uptime, 3))],
        ),
        _gauge(
            "ippbx_http_requests_in_flight",
            "Current number of in-flight HTTP requests.",
            "1",
            [_data_point({}, start_ns_text, time_ns, as_int=in_flight)],
        ),
    ]

    request_points = [
        _data_point(
            {
                "method": item.get("method", "OTHER"),
                "route": item.get("route", "unmatched"),
                "status": item.get("status", "unknown"),
            },
            start_ns_text,
            time_ns,
            as_int=int(item.get("value") or 0),
        )
        for item in state.get("http_requests", [])
    ]
    if request_points:
        metrics.append(
            _sum(
                "ippbx_http_requests_total",
                "Total HTTP requests by method, route and status.",
                "1",
                request_points,
            )
        )

    duration_points: list[dict[str, Any]] = []
    for item in state.get("http_durations", []):
        buckets = list(item.get("buckets") or ())
        count = max(0, int(item.get("count") or 0))
        total_sum = float(item.get("sum") or 0.0)
        if not math.isfinite(total_sum):
            total_sum = 0.0
        duration_points.append(
            {
                "attributes": _metric_attributes(
                    {
                        "method": item.get("method", "OTHER"),
                        "route": item.get("route", "unmatched"),
                    }
                ),
                "startTimeUnixNano": start_ns_text,
                "timeUnixNano": time_ns,
                "count": str(count),
                "sum": round(total_sum, 9),
                "bucketCounts": _non_cumulative_bucket_counts(
                    item.get("bucket_counts") or (),
                    len(buckets),
                    count,
                ),
                "explicitBounds": [float(bound) for bound in buckets],
            }
        )
    if duration_points:
        metrics.append(
            _histogram(
                "ippbx_http_request_duration_seconds",
                "HTTP request duration in seconds by method and route.",
                "s",
                duration_points,
            )
        )

    for name, description, counters in (
        (
            "ippbx_execution_cases_total",
            "Total executed test cases by final status.",
            state.get("execution_cases") or {},
        ),
        (
            "ippbx_executions_total",
            "Total test suite executions by final status.",
            state.get("executions") or {},
        ),
    ):
        points = [
            _data_point(
                {"status": status},
                start_ns_text,
                time_ns,
                as_int=int(value),
            )
            for status, value in sorted(counters.items(), key=lambda item: str(item[0]))
        ]
        if points:
            metrics.append(_sum(name, description, "1", points))

    return {
        "resourceMetrics": [
            {
                "resource": {
                    "attributes": [
                        {
                            "key": "service.name",
                            "value": {
                                "stringValue": str(
                                    service_name or DEFAULT_OTLP_METRICS_SERVICE_NAME
                                )
                            },
                        }
                    ]
                },
                "scopeMetrics": [
                    {
                        "scope": {
                            "name": OTLP_METRICS_SCOPE_NAME,
                            "version": OTLP_METRICS_SCOPE_VERSION,
                        },
                        "metrics": metrics,
                    }
                ],
            }
        ]
    }


def _python_version() -> str:
    return platform.python_version()


def _python_implementation() -> str:
    return platform.python_implementation()


def _fingerprint(
    collector: MetricsCollector,
    endpoint: str,
    service_name: str,
    interval: float,
    timeout: float,
    headers: tuple[tuple[str, str], ...],
    snapshot_dir: str,
    app_name: str,
    app_version: str,
    log_rate_limit: float,
    protocol: str = "http",
    grpc_insecure: bool = True,
) -> tuple[Any, ...]:
    return (
        id(collector),
        endpoint,
        service_name,
        interval,
        timeout,
        headers,
        snapshot_dir,
        app_name,
        app_version,
        log_rate_limit,
        protocol,
        grpc_insecure,
    )


class OtlpMetricsExporter:
    """周期把采集器指标以 OTLP/HTTP JSON 推送到 collector 的后台导出器。"""

    def __init__(
        self,
        collector: MetricsCollector | None = None,
        *,
        config: MetricsOtlpConfig | None = None,
        endpoint: str | None = None,
        service_name: str | None = None,
        interval: float | None = None,
        timeout: float | None = None,
        headers: Any = None,
        snapshot_dir: str | None = None,
        app_name: str | None = None,
        app_version: str | None = None,
        log_rate_limit: Any = DEFAULT_LOG_RATE_LIMIT_SECONDS,
        auto_start: bool = True,
        protocol: str | None = None,
        grpc_endpoint: str | None = None,
        grpc_insecure: bool | None = None,
    ) -> None:
        base = config or MetricsOtlpConfig()
        resolved_protocol = otlp_grpc.normalize_protocol(
            base.protocol if protocol is None else protocol
        )
        if resolved_protocol == "grpc":
            candidate = (
                grpc_endpoint
                if grpc_endpoint is not None
                else (
                    endpoint
                    if endpoint is not None
                    else base.grpc_endpoint
                )
            )
            resolved_endpoint = _validated_grpc_endpoint(
                candidate or otlp_grpc.DEFAULT_OTLP_GRPC_ENDPOINT
            )
            if not resolved_endpoint:
                raise ValueError(
                    "OTLP metrics exporter requires a valid gRPC endpoint"
                )
        else:
            resolved_endpoint = _validated_endpoint(
                base.endpoint if endpoint is None else endpoint
            )
            if not resolved_endpoint:
                raise ValueError(
                    "OTLP metrics exporter requires a valid http(s) endpoint"
                )
        self._collector = collector if collector is not None else get_metrics()
        self._endpoint = resolved_endpoint
        self._protocol = resolved_protocol
        self._grpc_insecure = (
            base.grpc_insecure if grpc_insecure is None else bool(grpc_insecure)
        )
        self._service_name = (
            str(service_name if service_name is not None else base.service_name).strip()
            or DEFAULT_OTLP_METRICS_SERVICE_NAME
        )
        self._interval = _parse_interval(
            base.interval if interval is None else interval
        )
        self._timeout = _parse_timeout(base.timeout if timeout is None else timeout)
        self._log_rate_limit = _parse_log_rate_limit(log_rate_limit)
        self._headers = _coerce_headers(base.headers if headers is None else headers)
        self._snapshot_dir = (
            base.snapshot_dir
            if snapshot_dir is None
            else str(snapshot_dir or "")
        ).strip()
        self._app_name = (
            base.app_name if app_name is None else str(app_name or "")
        ).strip()
        self._app_version = (
            base.app_version if app_version is None else str(app_version or "")
        ).strip()
        self._fingerprint = _fingerprint(
            self._collector,
            self._endpoint,
            self._service_name,
            self._interval,
            self._timeout,
            self._headers,
            self._snapshot_dir,
            self._app_name,
            self._app_version,
            self._log_rate_limit,
            self._protocol,
            self._grpc_insecure,
        )
        self._export_lock = threading.Lock()
        self._stats_lock = threading.Lock()
        self._start_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._cycles = 0
        self._sent = 0
        self._errors = 0
        self._consecutive_failures = 0
        self._last_attempt_time: float | None = None
        self._last_success_time: float | None = None
        self._last_error: str | None = None
        self._last_duration_ms: float | None = None
        self._last_log_monotonic: float | None = None
        if auto_start:
            self.start()

    @property
    def fingerprint(self) -> tuple[Any, ...]:
        return self._fingerprint

    @property
    def is_alive(self) -> bool:
        thread = self._thread
        return bool(
            thread is not None and thread.is_alive() and not self._stop_event.is_set()
        )

    def start(self) -> "OtlpMetricsExporter":
        """启动后台 daemon 线程；重复调用幂等。"""
        with self._start_lock:
            if self.is_alive:
                return self
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run,
                name=OTLP_METRICS_THREAD_NAME,
                daemon=True,
            )
            self._thread.start()
            return self

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.export_once()
            except Exception:  # pragma: no cover - export_once 内部已保护
                logger.debug("otlp metrics: background cycle failed", exc_info=True)
            if self._stop_event.wait(self._interval):
                break

    def _build_payload(self, now: float) -> dict[str, Any]:
        snapshots: list[dict[str, Any]] = []
        if self._snapshot_dir:
            try:
                snapshots = load_snapshots(
                    self._snapshot_dir,
                    max_age_seconds=DEFAULT_SNAPSHOT_MAX_AGE_SECONDS,
                )
            except Exception:
                logger.debug("otlp metrics: snapshot load failed", exc_info=True)
                snapshots = []
        return build_otlp_metrics_payload(
            self._collector,
            service_name=self._service_name,
            now=now,
            app_name=self._app_name,
            app_version=self._app_version,
            snapshots=snapshots,
            local_pid=os.getpid(),
            local_service="api",
            max_age_seconds=DEFAULT_SNAPSHOT_MAX_AGE_SECONDS,
        )

    def _post_payload(self, payload: dict[str, Any], timeout: float) -> None:
        if self._protocol == "grpc":
            otlp_grpc.export_json_payload(
                "metrics",
                payload,
                endpoint=self._endpoint,
                insecure=self._grpc_insecure,
                timeout=timeout,
                headers=self._headers,
            )
            return
        body = json.dumps(
            payload, ensure_ascii=False, separators=(",", ":"), default=str
        ).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": (
                f"{OTLP_METRICS_SCOPE_NAME}/{OTLP_METRICS_SCOPE_VERSION}"
            ),
        }
        for key, value in self._headers:
            if key.lower() == "content-type":
                continue
            headers[key] = value
        request = urllib.request.Request(
            self._endpoint, data=body, headers=headers, method="POST"
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = getattr(response, "status", None)
            if status is None and hasattr(response, "getcode"):
                status = response.getcode()
            try:
                response.read(65536)
            except Exception:
                pass
            if status is not None and int(status) >= 400:
                raise RuntimeError(f"OTLP metrics collector returned HTTP {status}")

    def export_once(self, timeout: float | None = None) -> bool:
        """同步导出一次；任何错误均被吞掉并计入统计，返回是否成功。"""
        with self._export_lock:
            return self._export_once_locked(timeout)

    def _export_once_locked(self, timeout: float | None = None) -> bool:
        post_timeout = self._timeout if timeout is None else _parse_timeout(timeout)
        attempt_time = time.time()
        started = time.perf_counter()
        try:
            payload = self._build_payload(attempt_time)
            self._post_payload(payload, post_timeout)
        except Exception as exc:
            duration_ms = round((time.perf_counter() - started) * 1000.0, 3)
            message = sanitize_text(f"{type(exc).__name__}: {exc}", limit=300)
            should_log = False
            with self._stats_lock:
                self._cycles += 1
                self._errors += 1
                self._consecutive_failures += 1
                self._last_attempt_time = attempt_time
                self._last_error = message
                self._last_duration_ms = duration_ms
                now_mono = time.monotonic()
                if (
                    self._last_log_monotonic is None
                    or now_mono - self._last_log_monotonic >= self._log_rate_limit
                ):
                    self._last_log_monotonic = now_mono
                    should_log = True
            if should_log:
                logger.warning("otlp metrics: export failed: %s", message)
            return False
        duration_ms = round((time.perf_counter() - started) * 1000.0, 3)
        with self._stats_lock:
            self._cycles += 1
            self._sent += 1
            self._consecutive_failures = 0
            self._last_attempt_time = attempt_time
            self._last_success_time = attempt_time
            self._last_error = None
            self._last_duration_ms = duration_ms
            self._last_log_monotonic = None
        return True

    def flush(self, timeout: float = 5.0) -> bool:
        """立即同步导出一次并等待正在进行的导出完成；返回本次是否成功。"""
        try:
            wait_seconds = max(0.0, float(timeout))
        except (TypeError, ValueError):
            wait_seconds = 0.0
        acquired = self._export_lock.acquire(timeout=wait_seconds)
        if not acquired:
            return False
        try:
            post_timeout = min(
                self._timeout,
                wait_seconds if wait_seconds > 0 else self._timeout,
            )
            return self._export_once_locked(max(MIN_OTLP_EXPORT_TIMEOUT, post_timeout))
        finally:
            self._export_lock.release()

    def stop(self, timeout: float = 0.2) -> None:
        """停止后台线程（幂等、不抛异常）。"""
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            try:
                thread.join(timeout=max(0.0, float(timeout)))
            except Exception:
                pass

    def snapshot(self) -> dict[str, Any]:
        """返回不含请求头值/敏感信息的统计快照。"""
        with self._stats_lock:
            return {
                "enabled": True,
                "active": self.is_alive,
                "protocol": self._protocol,
                "endpoint": _safe_protocol_endpoint(
                    self._protocol, self._endpoint, self._endpoint
                ),
                "service_name": self._service_name,
                "interval": self._interval,
                "timeout": self._timeout,
                "header_names": [key for key, _ in self._headers],
                "snapshot_dir": self._snapshot_dir,
                "thread_alive": self.is_alive,
                "cycles": self._cycles,
                "sent": self._sent,
                "errors": self._errors,
                "consecutive_failures": self._consecutive_failures,
                "last_attempt_time": self._last_attempt_time,
                "last_success_time": self._last_success_time,
                "last_error": self._last_error,
                "last_duration_ms": self._last_duration_ms,
            }


_exporter_lock = threading.Lock()
_exporter: OtlpMetricsExporter | None = None


def _stop_exporter(timeout: float = 0.2) -> None:
    global _exporter
    with _exporter_lock:
        exporter = _exporter
        _exporter = None
    if exporter is not None:
        try:
            exporter.stop(timeout=timeout)
        except Exception:
            logger.debug("otlp metrics: exporter stop failed", exc_info=True)


def start_otlp_metrics_exporter(
    collector: MetricsCollector | None = None,
    *,
    enabled: bool | None = None,
    endpoint: str | None = None,
    service_name: str | None = None,
    interval: float | None = None,
    timeout: float | None = None,
    headers: Any = None,
    snapshot_dir: str | None = None,
    app_name: str | None = None,
    app_version: str | None = None,
    log_rate_limit: Any = DEFAULT_LOG_RATE_LIMIT_SECONDS,
    protocol: str | None = None,
    grpc_endpoint: str | None = None,
    grpc_insecure: bool | None = None,
) -> OtlpMetricsExporter | None:
    """按配置启动进程级 OTLP 指标导出线程（幂等）。

    未传参数时从环境变量读取；关闭/endpoint 非法时不启动线程并返回 None，
    同时停止之前可能存在的导出线程。相同配置重复调用返回同一实例。
    """
    global _exporter
    config = get_otlp_metrics_config()
    active = config.enabled if enabled is None else bool(enabled)
    resolved_protocol = otlp_grpc.normalize_protocol(
        config.protocol if protocol is None else protocol
    )
    resolved_grpc_insecure = (
        config.grpc_insecure if grpc_insecure is None else bool(grpc_insecure)
    )
    if resolved_protocol == "grpc":
        raw_grpc_endpoint = (
            grpc_endpoint
            if grpc_endpoint is not None
            else (config.grpc_endpoint or (endpoint if endpoint is not None else ""))
        )
        resolved_endpoint = _validated_grpc_endpoint(
            raw_grpc_endpoint or otlp_grpc.DEFAULT_OTLP_GRPC_ENDPOINT
        )
    else:
        resolved_endpoint = _validated_endpoint(
            config.endpoint if endpoint is None else endpoint
        )
    resolved_service = (
        str(service_name if service_name is not None else config.service_name).strip()
        or DEFAULT_OTLP_METRICS_SERVICE_NAME
    )
    resolved_interval = _parse_interval(
        config.interval if interval is None else interval
    )
    resolved_timeout = _parse_timeout(config.timeout if timeout is None else timeout)
    resolved_headers = _coerce_headers(config.headers if headers is None else headers)
    resolved_snapshot_dir = (
        config.snapshot_dir
        if snapshot_dir is None
        else str(snapshot_dir or "")
    ).strip()
    resolved_app_name = (
        config.app_name if app_name is None else str(app_name or "")
    ).strip()
    resolved_app_version = (
        config.app_version if app_version is None else str(app_version or "")
    ).strip()
    resolved_log_rate_limit = _parse_log_rate_limit(log_rate_limit)
    resolved_collector = collector if collector is not None else get_metrics()

    with _exporter_lock:
        existing = _exporter
        if not active or not resolved_endpoint:
            _exporter = None
            if existing is not None:
                try:
                    existing.stop(timeout=0.2)
                except Exception:
                    logger.debug("otlp metrics: stale exporter stop failed", exc_info=True)
            return None
        fingerprint = _fingerprint(
            resolved_collector,
            resolved_endpoint,
            resolved_service,
            resolved_interval,
            resolved_timeout,
            resolved_headers,
            resolved_snapshot_dir,
            resolved_app_name,
            resolved_app_version,
            resolved_log_rate_limit,
            resolved_protocol,
            resolved_grpc_insecure,
        )
        if existing is not None and existing.is_alive and existing.fingerprint == fingerprint:
            return existing
        if existing is not None:
            _exporter = None
            try:
                existing.stop(timeout=0.2)
            except Exception:
                logger.debug("otlp metrics: stale exporter stop failed", exc_info=True)
        exporter = OtlpMetricsExporter(
            resolved_collector,
            config=config,
            endpoint=resolved_endpoint,
            service_name=resolved_service,
            interval=resolved_interval,
            timeout=resolved_timeout,
            headers=resolved_headers,
            snapshot_dir=resolved_snapshot_dir,
            app_name=resolved_app_name,
            app_version=resolved_app_version,
            log_rate_limit=resolved_log_rate_limit,
            protocol=resolved_protocol,
            grpc_endpoint=resolved_endpoint if resolved_protocol == "grpc" else None,
            grpc_insecure=resolved_grpc_insecure,
        )
        _exporter = exporter
        return exporter


def stop_otlp_metrics_exporter(timeout: float = 0.5) -> None:
    """停止进程级 OTLP 指标导出线程（幂等）。"""
    _stop_exporter(timeout=timeout)


def flush_otlp_metrics(timeout: float = 5.0) -> bool:
    """立即同步导出一次当前指标快照；无导出器时返回 True。"""
    try:
        exporter = _exporter
        if exporter is None:
            return True
        return exporter.flush(timeout=timeout)
    except Exception:
        logger.debug("otlp metrics: flush failed", exc_info=True)
        return False


def otlp_metrics_stats() -> dict[str, Any]:
    """返回 OTLP 指标导出配置与运行统计（不含 header 值/凭据）。"""
    try:
        config = get_otlp_metrics_config()
    except Exception:
        config = MetricsOtlpConfig()
    exporter = _exporter
    config_protocol = otlp_grpc.normalize_protocol(config.protocol)
    stats: dict[str, Any] = {
        "enabled": bool(config.enabled),
        "active": False,
        "protocol": config_protocol,
        "endpoint": _safe_protocol_endpoint(
            config_protocol, config.endpoint, config.grpc_endpoint
        ),
        "service_name": config.service_name,
        "interval": config.interval,
        "timeout": config.timeout,
        "header_names": [key for key, _ in config.headers],
        "snapshot_dir": config.snapshot_dir,
        "thread_alive": False,
        "cycles": 0,
        "sent": 0,
        "errors": 0,
        "consecutive_failures": 0,
        "last_attempt_time": None,
        "last_success_time": None,
        "last_error": None,
        "last_duration_ms": None,
    }
    if exporter is not None:
        try:
            stats.update(exporter.snapshot())
            stats["active"] = exporter.is_alive
        except Exception:
            logger.debug("otlp metrics: stats snapshot failed", exc_info=True)
    return stats


def reset_otlp_metrics() -> None:
    """清除显式配置并停止导出线程（测试/进程重置用）。"""
    global _config
    _config = None
    _stop_exporter(timeout=0.5)


def _shutdown_otlp_metrics() -> None:
    try:
        _stop_exporter(timeout=0.5)
    except Exception:
        pass


atexit.register(_shutdown_otlp_metrics)


__all__ = [
    "DEFAULT_LOG_RATE_LIMIT_SECONDS",
    "DEFAULT_OTLP_EXPORT_TIMEOUT",
    "DEFAULT_OTLP_METRICS_INTERVAL",
    "DEFAULT_OTLP_METRICS_SERVICE_NAME",
    "MetricsOtlpConfig",
    "OTLP_AGGREGATION_TEMPORALITY_CUMULATIVE",
    "OTLP_METRICS_SCOPE_NAME",
    "OTLP_METRICS_SCOPE_VERSION",
    "OTLP_METRICS_THREAD_NAME",
    "OtlpMetricsExporter",
    "build_otlp_metrics_payload",
    "configure_otlp_metrics",
    "flush_otlp_metrics",
    "get_otlp_metrics_config",
    "normalize_metrics_endpoint",
    "otlp_metrics_stats",
    "reset_otlp_metrics",
    "start_otlp_metrics_exporter",
    "stop_otlp_metrics_exporter",
]
