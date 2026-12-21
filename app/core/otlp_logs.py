"""标准库 OTLP/HTTP JSON 日志导出器（R-07 follow-up）。

设计要点：
- 与 ``app.core.otlp_metrics`` / ``app.core.tracing`` 保持同风格：默认关闭，
  仅使用标准库 ``urllib`` 批量 POST，不引入 opentelemetry-sdk 依赖。
- 环境变量：
  - ``IPPBX_OTLP_LOGS_ENABLED`` 默认 ``false``；
  - ``IPPBX_OTLP_LOGS_ENDPOINT`` 可为完整 ``.../v1/logs`` 或 base URL
    （自动补 ``/v1/logs``），仅接受 http/https；``IPPBX_OTLP_PROTOCOL=grpc``
    （或仅设置 ``IPPBX_OTLP_GRPC_ENDPOINT``）时改用 OTLP/gRPC（默认
    ``http://127.0.0.1:4317``，``IPPBX_OTLP_GRPC_INSECURE`` 默认 true）；
  - ``IPPBX_OTLP_SERVICE_NAME`` 默认 ``ippbx-api``；
  - ``IPPBX_OTLP_EXPORT_TIMEOUT`` 默认 3 秒；
  - ``IPPBX_OTLP_HEADERS`` 同 tracing：JSON 对象或 ``key=value,key2=value2``，
    只随请求发送，绝不写入日志/统计/payload；
  - ``IPPBX_OTLP_LOGS_QUEUE_SIZE`` 默认 1024；
  - ``IPPBX_OTLP_LOGS_LEVEL`` 可选最低级别（如 ``WARN``），低于该级别的日志被过滤。
- 数据模型（``resourceLogs/scopeLogs/logRecords``）：
  - resource 属性仅含 ``service.name``；
  - scope 固定 ``{name: "ippbx-logs", version: "1.0.0"}``；
  - ``timeUnixNano`` / ``observedTimeUnixNano`` 为十进制整数字符串；
  - ``severityNumber`` / ``severityText``：TRACE=1 / DEBUG=5 / INFO=9 / WARN=13 /
    ERROR=17 / FATAL=21；
  - ``body`` 为 ``{"stringValue": ...}``，经脱敏并截断（上限 4096 字符）；
  - ``attributes`` 为强类型 KeyValue（string/bool/int/double），敏感 key 脱敏为
    ``***``；提供或上下文存在 trace/span id 时写入 ``trace_id``/``span_id`` 属性，
    合法 32/16 hex 同时写入顶层 ``traceId``/``spanId``。
- 失败安全：有界队列 + 后台 daemon 线程批量导出；队列满丢弃最旧记录并计数；
  序列化/网络/HTTP 错误只更新统计并按 ``log_rate_limit`` 限流记录 warning，
  绝不向业务路径抛异常。统计/日志不含 header 值，endpoint userinfo/query 凭据脱敏。
- ``OtlpLogHandler`` 是可选 ``logging.Handler`` 适配器，不会自动全局安装；
  跳过导出器自身 logger，避免失败告警递归。
"""

from __future__ import annotations

import atexit
import decimal
import json
import logging
import math
import os
import queue
import re
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from app.core import otlp_grpc, tracing

logger = logging.getLogger(__name__)

DEFAULT_OTLP_LOGS_SERVICE_NAME = "ippbx-api"
DEFAULT_OTLP_EXPORT_TIMEOUT = 3.0
DEFAULT_OTLP_LOGS_QUEUE_SIZE = 1024
DEFAULT_LOG_RATE_LIMIT_SECONDS = 30.0
MIN_OTLP_EXPORT_TIMEOUT = 0.05
MAX_OTLP_EXPORT_TIMEOUT = 120.0
MAX_OTLP_LOGS_QUEUE_SIZE = 100_000
MAX_LOGS_BODY_LENGTH = 4096
OTLP_MAX_BATCH_SIZE = 64
OTLP_LOGS_SCOPE_NAME = "ippbx-logs"
OTLP_LOGS_SCOPE_VERSION = "1.0.0"
OTLP_LOGS_THREAD_NAME = "ippbx-otlp-logs-exporter"

OTLP_SEVERITY_TRACE = 1
OTLP_SEVERITY_DEBUG = 5
OTLP_SEVERITY_INFO = 9
OTLP_SEVERITY_WARN = 13
OTLP_SEVERITY_ERROR = 17
OTLP_SEVERITY_FATAL = 21

# 输入级别别名 -> (规范化 severityText, OTel severityNumber)。
_SEVERITY_MAP: dict[str, tuple[str, int]] = {
    "TRACE": ("TRACE", OTLP_SEVERITY_TRACE),
    "DEBUG": ("DEBUG", OTLP_SEVERITY_DEBUG),
    "INFO": ("INFO", OTLP_SEVERITY_INFO),
    "INFORMATION": ("INFO", OTLP_SEVERITY_INFO),
    "WARN": ("WARN", OTLP_SEVERITY_WARN),
    "WARNING": ("WARN", OTLP_SEVERITY_WARN),
    "ERROR": ("ERROR", OTLP_SEVERITY_ERROR),
    "ERR": ("ERROR", OTLP_SEVERITY_ERROR),
    "FATAL": ("FATAL", OTLP_SEVERITY_FATAL),
    "CRITICAL": ("FATAL", OTLP_SEVERITY_FATAL),
    "CRIT": ("FATAL", OTLP_SEVERITY_FATAL),
}
_LOGGING_LEVEL_MAP: dict[str, tuple[str, int]] = {
    "TRACE": ("TRACE", OTLP_SEVERITY_TRACE),
    "DEBUG": ("DEBUG", OTLP_SEVERITY_DEBUG),
    "INFO": ("INFO", OTLP_SEVERITY_INFO),
    "WARNING": ("WARN", OTLP_SEVERITY_WARN),
    "WARN": ("WARN", OTLP_SEVERITY_WARN),
    "ERROR": ("ERROR", OTLP_SEVERITY_ERROR),
    "CRITICAL": ("FATAL", OTLP_SEVERITY_FATAL),
    "FATAL": ("FATAL", OTLP_SEVERITY_FATAL),
}
_TRACE_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
_SPAN_ID_PATTERN = re.compile(r"^[0-9a-f]{16}$")
_TRUNCATED_SUFFIX = "...[truncated]"
_STANDARD_LOG_RECORD_ATTRS = set(
    vars(logging.LogRecord("", 0, "", 0, "", (), None))
) | {"message", "asctime"}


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


def _parse_timeout(value: Any, default: float = DEFAULT_OTLP_EXPORT_TIMEOUT) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed) or parsed <= 0:
        return default
    return max(MIN_OTLP_EXPORT_TIMEOUT, min(parsed, MAX_OTLP_EXPORT_TIMEOUT))


def _parse_queue_size(value: Any, default: int = DEFAULT_OTLP_LOGS_QUEUE_SIZE) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    if parsed <= 0:
        return default
    return min(parsed, MAX_OTLP_LOGS_QUEUE_SIZE)


def _parse_log_rate_limit(value: Any, default: float = DEFAULT_LOG_RATE_LIMIT_SECONDS) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed) or parsed < 0:
        return default
    return parsed


def _severity_from_otlp_number(number: int) -> tuple[str, int]:
    if number >= OTLP_SEVERITY_FATAL:
        return ("FATAL", OTLP_SEVERITY_FATAL)
    if number >= OTLP_SEVERITY_ERROR:
        return ("ERROR", OTLP_SEVERITY_ERROR)
    if number >= OTLP_SEVERITY_WARN:
        return ("WARN", OTLP_SEVERITY_WARN)
    if number >= OTLP_SEVERITY_INFO:
        return ("INFO", OTLP_SEVERITY_INFO)
    if number >= OTLP_SEVERITY_DEBUG:
        return ("DEBUG", OTLP_SEVERITY_DEBUG)
    return ("TRACE", OTLP_SEVERITY_TRACE)


def _severity_info(level: Any) -> tuple[str, int]:
    """把字符串/数值日志级别归一化为 (severityText, severityNumber)。"""
    if isinstance(level, bool):
        return ("INFO", OTLP_SEVERITY_INFO)
    if isinstance(level, int):
        if level >= logging.CRITICAL:
            return ("FATAL", OTLP_SEVERITY_FATAL)
        if level >= logging.ERROR:
            return ("ERROR", OTLP_SEVERITY_ERROR)
        if level >= logging.WARNING:
            return ("WARN", OTLP_SEVERITY_WARN)
        if level >= logging.INFO:
            return ("INFO", OTLP_SEVERITY_INFO)
        if level >= logging.DEBUG:
            return ("DEBUG", OTLP_SEVERITY_DEBUG)
        return ("TRACE", OTLP_SEVERITY_TRACE)
    text = str(level or "").strip()
    if not text:
        return ("INFO", OTLP_SEVERITY_INFO)
    if text.isdigit():
        return _severity_from_otlp_number(int(text))
    upper = text.upper()
    if upper in _SEVERITY_MAP:
        return _SEVERITY_MAP[upper]
    if upper in _LOGGING_LEVEL_MAP:
        return _LOGGING_LEVEL_MAP[upper]
    return ("INFO", OTLP_SEVERITY_INFO)


def _parse_min_level(value: Any) -> str:
    """解析最低级别配置为规范 severityText；空/非法返回空字符串（不过滤）。"""
    if value is None:
        return ""
    text = str(value).strip()
    if not text:
        return ""
    text_upper = text.upper()
    if text_upper in _SEVERITY_MAP:
        return _SEVERITY_MAP[text_upper][0]
    if text_upper in _LOGGING_LEVEL_MAP:
        return _LOGGING_LEVEL_MAP[text_upper][0]
    if text.isdigit():
        number = int(text)
        if 1 <= number <= 24:
            return _severity_from_otlp_number(number)[0]
    return ""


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
    return tracing.parse_otlp_headers(raw)


def normalize_logs_endpoint(endpoint: str) -> str:
    """把 base endpoint 归一化为 ``/v1/logs`` 完整 URL（已带则保持不变）。"""
    value = str(endpoint or "").strip()
    if not value:
        return ""
    parts = urllib.parse.urlsplit(value)
    path = parts.path.rstrip("/")
    if not path.endswith("/v1/logs"):
        path = f"{path}/v1/logs"
    return urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, path, parts.query, parts.fragment)
    )


def _validated_endpoint(endpoint: str) -> str:
    normalized = normalize_logs_endpoint(endpoint)
    if not normalized:
        return ""
    parts = urllib.parse.urlsplit(normalized)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        return ""
    return normalized


def _safe_endpoint(endpoint: str) -> str:
    normalized = normalize_logs_endpoint(endpoint)
    if not normalized:
        return ""
    return tracing.sanitize_text(normalized, limit=512)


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
class LogsOtlpConfig:
    """OTLP 日志导出配置（endpoint/headers 不在 repr 中输出凭据）。"""

    enabled: bool = False
    endpoint: str = field(default="", repr=False)
    service_name: str = DEFAULT_OTLP_LOGS_SERVICE_NAME
    timeout: float = DEFAULT_OTLP_EXPORT_TIMEOUT
    headers: tuple[tuple[str, str], ...] = field(default_factory=tuple, repr=False)
    queue_size: int = DEFAULT_OTLP_LOGS_QUEUE_SIZE
    min_level: str = ""
    protocol: str = "http"
    grpc_endpoint: str = field(default="", repr=False)
    grpc_insecure: bool = True


_config: LogsOtlpConfig | None = None


def _env_config() -> LogsOtlpConfig:
    # core 层只读环境变量，保持 core 不反向依赖 config/其他业务层。
    grpc_endpoint = os.getenv("IPPBX_OTLP_GRPC_ENDPOINT", "").strip()
    return LogsOtlpConfig(
        enabled=_truthy_env("IPPBX_OTLP_LOGS_ENABLED"),
        endpoint=os.getenv("IPPBX_OTLP_LOGS_ENDPOINT", "").strip(),
        service_name=(
            os.getenv("IPPBX_OTLP_SERVICE_NAME", "").strip()
            or DEFAULT_OTLP_LOGS_SERVICE_NAME
        ),
        timeout=_parse_timeout(os.getenv("IPPBX_OTLP_EXPORT_TIMEOUT", "")),
        headers=_coerce_headers(os.getenv("IPPBX_OTLP_HEADERS", "")),
        queue_size=_parse_queue_size(os.getenv("IPPBX_OTLP_LOGS_QUEUE_SIZE", "")),
        min_level=_parse_min_level(os.getenv("IPPBX_OTLP_LOGS_LEVEL", "")),
        protocol=otlp_grpc.resolve_otlp_protocol(
            os.getenv("IPPBX_OTLP_PROTOCOL", ""), grpc_endpoint
        ),
        grpc_endpoint=grpc_endpoint,
        grpc_insecure=_parse_bool(os.getenv("IPPBX_OTLP_GRPC_INSECURE", ""), True),
    )


def get_otlp_logs_config() -> LogsOtlpConfig:
    """返回当前 OTLP 日志配置；未显式配置时每次从环境变量解析。"""
    if _config is not None:
        return _config
    return _env_config()


def configure_otlp_logs(
    enabled: bool | None = None,
    endpoint: str | None = None,
    service_name: str | None = None,
    *,
    timeout: float | None = None,
    headers: Any = None,
    queue_size: int | None = None,
    min_level: str | None = None,
    protocol: str | None = None,
    grpc_endpoint: str | None = None,
    grpc_insecure: bool | None = None,
) -> LogsOtlpConfig:
    """配置 OTLP 日志导出；未传字段沿用当前/环境配置。

    仅更新配置并停止旧导出线程，需再调用 ``start_otlp_logs_exporter()`` 启动。
    """
    global _config
    base = _config if _config is not None else _env_config()
    new_config = LogsOtlpConfig(
        enabled=base.enabled if enabled is None else bool(enabled),
        endpoint=(
            base.endpoint if endpoint is None else str(endpoint or "").strip()
        ),
        service_name=(
            base.service_name
            if service_name is None
            else str(service_name or "").strip()
        )
        or DEFAULT_OTLP_LOGS_SERVICE_NAME,
        timeout=(
            base.timeout
            if timeout is None
            else _parse_timeout(timeout, base.timeout)
        ),
        headers=base.headers if headers is None else _coerce_headers(headers),
        queue_size=(
            base.queue_size
            if queue_size is None
            else _parse_queue_size(queue_size, base.queue_size)
        ),
        min_level=(
            base.min_level if min_level is None else _parse_min_level(min_level)
        ),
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


def _to_unix_nano(value: Any = None) -> str:
    """把秒级时间戳或纳秒时间戳转为十进制字符串；无效时使用当前时间。"""
    if value is None:
        return str(time.time_ns())
    try:
        parsed = decimal.Decimal(str(value))
    except (decimal.InvalidOperation, TypeError, ValueError):
        return str(time.time_ns())
    if not parsed.is_finite() or parsed <= 0:
        return str(time.time_ns())
    if parsed >= decimal.Decimal("100000000000000"):
        nanos = parsed
    else:
        nanos = parsed * decimal.Decimal(1_000_000_000)
    nanos = nanos.to_integral_value(rounding=decimal.ROUND_HALF_UP)
    return str(int(nanos))


def _sanitize_body(message: Any, *, limit: int = MAX_LOGS_BODY_LENGTH) -> str:
    try:
        text = message if isinstance(message, str) else str(message)
    except Exception:
        text = "<unprintable>"
    text = tracing.sanitize_text(text, limit=max(limit + 64, 256))
    if len(text) > limit:
        keep = max(0, limit - len(_TRUNCATED_SUFFIX))
        text = text[:keep] + _TRUNCATED_SUFFIX
    return text


def _any_value(value: Any) -> dict[str, Any]:
    if value is None:
        return {"stringValue": ""}
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    if isinstance(value, float):
        if not math.isfinite(value):
            return {"stringValue": str(value)}
        return {"doubleValue": value}
    if isinstance(value, str):
        return {"stringValue": value}
    try:
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    except Exception:
        text = str(value)
    return {"stringValue": text}


def _typed_attributes(attributes: Mapping[str, Any]) -> list[dict[str, Any]]:
    items = sorted(attributes.items(), key=lambda item: str(item[0]))
    return [
        {"key": str(key), "value": _any_value(value)}
        for key, value in items
        if value is not None
    ]


def build_log_record(
    level: Any,
    message: Any,
    attributes: Mapping[str, Any] | None = None,
    trace_id: str | None = None,
    span_id: str | None = None,
    *,
    timestamp: Any = None,
    observed_timestamp: Any = None,
) -> dict[str, Any]:
    """构造单条 OTLP JSON logRecord（已脱敏/截断/类型化）。"""
    severity_text, severity_number = _severity_info(level)
    source_attributes: dict[str, Any] = (
        dict(attributes) if isinstance(attributes, Mapping) else {}
    )
    sanitized = tracing.sanitize_attributes(source_attributes)

    ctx_trace: Any = None
    ctx_span: Any = None
    try:
        current = tracing.get_current_span_ids()
    except Exception:
        current = None
    if current:
        ctx_trace, ctx_span = current[0], current[1]

    attr_trace = source_attributes.get("trace_id") or source_attributes.get("traceId")
    attr_span = source_attributes.get("span_id") or source_attributes.get("spanId")
    effective_trace = trace_id or attr_trace or ctx_trace
    effective_span = span_id or attr_span or ctx_span

    if effective_trace:
        trace_text = tracing.sanitize_text(str(effective_trace), limit=128)
        sanitized["trace_id"] = trace_text
    if effective_span:
        span_text = tracing.sanitize_text(str(effective_span), limit=128)
        sanitized["span_id"] = span_text

    now_ns = time.time_ns()
    time_ns = _to_unix_nano(timestamp) if timestamp is not None else str(now_ns)
    observed_ns = (
        _to_unix_nano(observed_timestamp)
        if observed_timestamp is not None
        else str(now_ns)
    )

    record: dict[str, Any] = {
        "timeUnixNano": time_ns,
        "observedTimeUnixNano": observed_ns,
        "severityNumber": severity_number,
        "severityText": severity_text,
        "body": {"stringValue": _sanitize_body(message)},
        "attributes": _typed_attributes(sanitized),
    }
    trace_hex = str(effective_trace or "").strip().lower()
    if _TRACE_ID_PATTERN.fullmatch(trace_hex):
        record["traceId"] = trace_hex
    span_hex = str(effective_span or "").strip().lower()
    if _SPAN_ID_PATTERN.fullmatch(span_hex):
        record["spanId"] = span_hex
    return record


def build_otlp_logs_payload(
    records: Sequence[Mapping[str, Any]],
    *,
    service_name: str = DEFAULT_OTLP_LOGS_SERVICE_NAME,
) -> dict[str, Any]:
    """把 logRecord 列表组装为 OTLP/HTTP JSON ExportLogsServiceRequest。"""
    log_records = [dict(record) for record in records if isinstance(record, Mapping)]
    if not log_records:
        return {"resourceLogs": []}
    resource_service_name = str(service_name or DEFAULT_OTLP_LOGS_SERVICE_NAME)
    return {
        "resourceLogs": [
            {
                "resource": {
                    "attributes": [
                        {
                            "key": "service.name",
                            "value": {"stringValue": resource_service_name},
                        }
                    ]
                },
                "scopeLogs": [
                    {
                        "scope": {
                            "name": OTLP_LOGS_SCOPE_NAME,
                            "version": OTLP_LOGS_SCOPE_VERSION,
                        },
                        "logRecords": log_records,
                    }
                ],
            }
        ]
    }


def _fingerprint(
    endpoint: str,
    service_name: str,
    timeout: float,
    headers: tuple[tuple[str, str], ...],
    queue_size: int,
    min_level: str,
    log_rate_limit: float,
    protocol: str = "http",
    grpc_insecure: bool = True,
) -> tuple[Any, ...]:
    return (
        endpoint,
        service_name,
        timeout,
        headers,
        queue_size,
        min_level,
        log_rate_limit,
        protocol,
        grpc_insecure,
    )


class OtlpLogsExporter:
    """有界队列 + 后台 daemon 线程的 OTLP/HTTP JSON 日志导出器。"""

    def __init__(
        self,
        config: LogsOtlpConfig | None = None,
        *,
        endpoint: str | None = None,
        service_name: str | None = None,
        timeout: float | None = None,
        headers: Any = None,
        queue_size: int | None = None,
        min_level: str | None = None,
        log_rate_limit: Any = DEFAULT_LOG_RATE_LIMIT_SECONDS,
        auto_start: bool = True,
        protocol: str | None = None,
        grpc_endpoint: str | None = None,
        grpc_insecure: bool | None = None,
    ) -> None:
        base = config or LogsOtlpConfig()
        resolved_protocol = otlp_grpc.normalize_protocol(
            base.protocol if protocol is None else protocol
        )
        if resolved_protocol == "grpc":
            candidate = (
                grpc_endpoint
                if grpc_endpoint is not None
                else (endpoint if endpoint is not None else base.grpc_endpoint)
            )
            resolved_endpoint = _validated_grpc_endpoint(
                candidate or otlp_grpc.DEFAULT_OTLP_GRPC_ENDPOINT
            )
            if not resolved_endpoint:
                raise ValueError("OTLP logs exporter requires a valid gRPC endpoint")
        else:
            resolved_endpoint = _validated_endpoint(
                base.endpoint if endpoint is None else endpoint
            )
            if not resolved_endpoint:
                raise ValueError(
                    "OTLP logs exporter requires a valid http(s) endpoint"
                )
        self._endpoint = resolved_endpoint
        self._protocol = resolved_protocol
        self._grpc_insecure = (
            base.grpc_insecure if grpc_insecure is None else bool(grpc_insecure)
        )
        self._service_name = (
            str(service_name if service_name is not None else base.service_name).strip()
            or DEFAULT_OTLP_LOGS_SERVICE_NAME
        )
        self._timeout = _parse_timeout(base.timeout if timeout is None else timeout)
        self._headers = _coerce_headers(base.headers if headers is None else headers)
        self._queue_size = _parse_queue_size(
            base.queue_size if queue_size is None else queue_size
        )
        self._min_level = (
            base.min_level if min_level is None else _parse_min_level(min_level)
        )
        self._log_rate_limit = _parse_log_rate_limit(log_rate_limit)
        self._fingerprint = _fingerprint(
            self._endpoint,
            self._service_name,
            self._timeout,
            self._headers,
            self._queue_size,
            self._min_level,
            self._log_rate_limit,
            self._protocol,
            self._grpc_insecure,
        )
        self._queue: queue.Queue[dict[str, Any]] = queue.Queue(
            maxsize=max(1, self._queue_size)
        )
        self._stop_event = threading.Event()
        self._state = threading.Lock()
        self._cv = threading.Condition(self._state)
        self._closed = False
        self._enqueued = 0
        self._sent = 0
        self._errors = 0
        self._dropped = 0
        self._filtered = 0
        self._outstanding = 0
        self._consecutive_failures = 0
        self._last_error: str | None = None
        self._last_duration_ms: float | None = None
        self._last_log_monotonic: float | None = None
        self._thread = threading.Thread(
            target=self._run,
            name=OTLP_LOGS_THREAD_NAME,
            daemon=True,
        )
        if auto_start:
            self.start()

    @property
    def fingerprint(self) -> tuple[Any, ...]:
        return self._fingerprint

    @property
    def is_alive(self) -> bool:
        thread = self._thread
        return bool(
            thread is not None
            and thread.is_alive()
            and not self._stop_event.is_set()
            and not self._closed
        )

    def start(self) -> "OtlpLogsExporter":
        """启动后台 daemon 线程；重复调用幂等。"""
        with self._cv:
            if self.is_alive:
                return self
            self._closed = False
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run,
                name=OTLP_LOGS_THREAD_NAME,
                daemon=True,
            )
            self._thread.start()
            return self

    def _min_severity(self) -> int | None:
        if not self._min_level:
            return None
        return _severity_info(self._min_level)[1]

    def emit(
        self,
        level: Any,
        message: Any,
        attributes: Mapping[str, Any] | None = None,
        trace_id: str | None = None,
        span_id: str | None = None,
        *,
        timestamp: Any = None,
        observed_timestamp: Any = None,
    ) -> bool:
        """构造并入队一条日志；过滤/队列满/关闭时返回 False，绝不抛异常。"""
        try:
            _, severity_number = _severity_info(level)
            threshold = self._min_severity()
            if threshold is not None and severity_number < threshold:
                with self._cv:
                    self._filtered += 1
                return False
            record = build_log_record(
                level,
                message,
                attributes,
                trace_id,
                span_id,
                timestamp=timestamp,
                observed_timestamp=observed_timestamp,
            )
        except Exception:  # pragma: no cover - build_log_record 已做保护
            logger.debug("otlp logs: record build failed", exc_info=True)
            with self._cv:
                self._errors += 1
                self._dropped += 1
                self._cv.notify_all()
            return False
        return self._enqueue(record)

    def emit_log(
        self,
        level: Any,
        message: Any,
        attributes: Mapping[str, Any] | None = None,
        trace_id: str | None = None,
        span_id: str | None = None,
    ) -> bool:
        """``emit`` 的别名，方便按模块级 API 名称调用。"""
        return self.emit(
            level,
            message,
            attributes=attributes,
            trace_id=trace_id,
            span_id=span_id,
        )

    def _enqueue(self, record: dict[str, Any]) -> bool:
        with self._cv:
            if self._closed or self._stop_event.is_set():
                self._dropped += 1
                self._cv.notify_all()
                return False
            try:
                self._queue.put_nowait(record)
            except queue.Full:
                try:
                    self._queue.get_nowait()
                    self._dropped += 1
                    self._outstanding = max(0, self._outstanding - 1)
                except queue.Empty:
                    pass
                try:
                    self._queue.put_nowait(record)
                except queue.Full:
                    self._dropped += 1
                    self._cv.notify_all()
                    return False
            self._enqueued += 1
            self._outstanding += 1
            self._cv.notify_all()
            return True

    def flush(self, timeout: float = 5.0) -> bool:
        """等待已入队记录完成导出尝试；超时/无活跃线程返回 False。"""
        try:
            wait_seconds = max(0.0, float(timeout))
        except (TypeError, ValueError):
            wait_seconds = 0.0
        deadline = time.monotonic() + wait_seconds
        with self._cv:
            while self._outstanding > 0 and not self._closed:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cv.wait(timeout=remaining)
            return self._outstanding <= 0

    def stop(self, timeout: float = 0.2) -> None:
        """停止后台线程（幂等、不抛异常）。"""
        with self._cv:
            self._closed = True
            self._stop_event.set()
            self._cv.notify_all()
        try:
            thread = self._thread
            if thread is not None and thread.is_alive():
                thread.join(timeout=max(0.0, float(timeout)))
        except Exception:
            pass

    def _run(self) -> None:
        while True:
            batch: list[dict[str, Any]] = []
            with self._cv:
                while self._queue.empty() and not self._stop_event.is_set() and not self._closed:
                    self._cv.wait(timeout=0.05)
                if self._stop_event.is_set() or self._closed:
                    return
                try:
                    batch.append(self._queue.get_nowait())
                    while len(batch) < OTLP_MAX_BATCH_SIZE and not self._queue.empty():
                        batch.append(self._queue.get_nowait())
                except queue.Empty:
                    continue
            try:
                self._post_batch(batch)
            finally:
                with self._cv:
                    self._outstanding = max(0, self._outstanding - len(batch))
                    self._cv.notify_all()

    def _post_batch(self, batch: list[dict[str, Any]]) -> None:
        started = time.perf_counter()
        try:
            payload = build_otlp_logs_payload(batch, service_name=self._service_name)
            self._post_payload(payload)
        except Exception as exc:
            duration_ms = round((time.perf_counter() - started) * 1000.0, 3)
            message = tracing.sanitize_text(
                f"{type(exc).__name__}: {exc}", limit=300
            )
            should_log = False
            with self._cv:
                self._errors += len(batch)
                self._dropped += len(batch)
                self._consecutive_failures += 1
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
                logger.warning("otlp logs: export failed: %s", message)
            return
        duration_ms = round((time.perf_counter() - started) * 1000.0, 3)
        with self._cv:
            self._sent += len(batch)
            self._consecutive_failures = 0
            self._last_error = None
            self._last_duration_ms = duration_ms
            self._last_log_monotonic = None

    def _post_payload(self, payload: dict[str, Any]) -> None:
        if self._protocol == "grpc":
            otlp_grpc.export_json_payload(
                "logs",
                payload,
                endpoint=self._endpoint,
                insecure=self._grpc_insecure,
                timeout=self._timeout,
                headers=self._headers,
            )
            return
        body = json.dumps(
            payload, ensure_ascii=False, separators=(",", ":"), default=str
        ).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": f"{OTLP_LOGS_SCOPE_NAME}/{OTLP_LOGS_SCOPE_VERSION}",
        }
        for key, value in self._headers:
            if key.lower() == "content-type":
                continue
            headers[key] = value
        request = urllib.request.Request(
            self._endpoint, data=body, headers=headers, method="POST"
        )
        with urllib.request.urlopen(request, timeout=self._timeout) as response:
            status = getattr(response, "status", None)
            if status is None and hasattr(response, "getcode"):
                status = response.getcode()
            try:
                response.read(65536)
            except Exception:
                pass
            if status is not None and int(status) >= 400:
                raise RuntimeError(f"OTLP logs collector returned HTTP {status}")

    def snapshot(self) -> dict[str, Any]:
        """返回不含请求头值/敏感信息的统计快照。"""
        with self._cv:
            queue_size = self._queue.qsize()
            in_flight = max(0, self._outstanding - queue_size)
            alive = self.is_alive
            return {
                "enabled": True,
                "active": alive,
                "protocol": self._protocol,
                "endpoint": _safe_protocol_endpoint(
                    self._protocol, self._endpoint, self._endpoint
                ),
                "service_name": self._service_name,
                "timeout": self._timeout,
                "header_names": [key for key, _ in self._headers],
                "queue_capacity": self._queue_size,
                "min_level": self._min_level,
                "queue_size": queue_size,
                "in_flight": in_flight,
                "enqueued": self._enqueued,
                "sent": self._sent,
                "errors": self._errors,
                "dropped": self._dropped,
                "filtered": self._filtered,
                "consecutive_failures": self._consecutive_failures,
                "last_error": self._last_error,
                "last_duration_ms": self._last_duration_ms,
                "worker_alive": self._thread.is_alive(),
                "thread_alive": alive,
            }


_exporter_lock = threading.Lock()
_exporter: OtlpLogsExporter | None = None


def _stop_exporter(timeout: float = 0.2) -> None:
    global _exporter
    with _exporter_lock:
        exporter = _exporter
        _exporter = None
    if exporter is not None:
        try:
            exporter.stop(timeout=timeout)
        except Exception:
            logger.debug("otlp logs: exporter stop failed", exc_info=True)


def start_otlp_logs_exporter(
    *,
    enabled: bool | None = None,
    endpoint: str | None = None,
    service_name: str | None = None,
    timeout: float | None = None,
    headers: Any = None,
    queue_size: int | None = None,
    min_level: str | None = None,
    log_rate_limit: Any = DEFAULT_LOG_RATE_LIMIT_SECONDS,
    protocol: str | None = None,
    grpc_endpoint: str | None = None,
    grpc_insecure: bool | None = None,
) -> OtlpLogsExporter | None:
    """按配置启动进程级 OTLP 日志导出线程（幂等）。

    未传参数时从环境变量读取；关闭/endpoint 非法时不启动线程并返回 None，
    同时停止之前可能存在的导出线程。相同配置重复调用返回同一实例。
    """
    global _exporter
    config = get_otlp_logs_config()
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
        or DEFAULT_OTLP_LOGS_SERVICE_NAME
    )
    resolved_timeout = _parse_timeout(
        config.timeout if timeout is None else timeout
    )
    resolved_headers = _coerce_headers(
        config.headers if headers is None else headers
    )
    resolved_queue_size = _parse_queue_size(
        config.queue_size if queue_size is None else queue_size
    )
    resolved_min_level = (
        config.min_level if min_level is None else _parse_min_level(min_level)
    )
    resolved_log_rate_limit = _parse_log_rate_limit(log_rate_limit)
    with _exporter_lock:
        existing = _exporter
        if not active or not resolved_endpoint:
            _exporter = None
            if existing is not None:
                try:
                    existing.stop(timeout=0.2)
                except Exception:
                    logger.debug(
                        "otlp logs: stale exporter stop failed", exc_info=True
                    )
            return None
        fingerprint = _fingerprint(
            resolved_endpoint,
            resolved_service,
            resolved_timeout,
            resolved_headers,
            resolved_queue_size,
            resolved_min_level,
            resolved_log_rate_limit,
            resolved_protocol,
            resolved_grpc_insecure,
        )
        if (
            existing is not None
            and existing.is_alive
            and existing.fingerprint == fingerprint
        ):
            return existing
        if existing is not None:
            _exporter = None
            try:
                existing.stop(timeout=0.2)
            except Exception:
                logger.debug("otlp logs: stale exporter stop failed", exc_info=True)
        exporter = OtlpLogsExporter(
            endpoint=resolved_endpoint,
            service_name=resolved_service,
            timeout=resolved_timeout,
            headers=resolved_headers,
            queue_size=resolved_queue_size,
            min_level=resolved_min_level,
            log_rate_limit=resolved_log_rate_limit,
            auto_start=True,
            protocol=resolved_protocol,
            grpc_endpoint=resolved_endpoint if resolved_protocol == "grpc" else None,
            grpc_insecure=resolved_grpc_insecure,
        )
        _exporter = exporter
        return exporter


def stop_otlp_logs_exporter(timeout: float = 0.5) -> None:
    """停止进程级 OTLP 日志导出线程（幂等）。"""
    _stop_exporter(timeout=timeout)


def flush_otlp_logs(timeout: float = 5.0) -> bool:
    """等待已入队日志完成导出；无导出器时返回 True。"""
    try:
        exporter = _exporter
        if exporter is None:
            return True
        return exporter.flush(timeout=timeout)
    except Exception:
        logger.debug("otlp logs: flush failed", exc_info=True)
        return False


def emit_log(
    level: Any,
    message: Any,
    attributes: Mapping[str, Any] | None = None,
    trace_id: str | None = None,
    span_id: str | None = None,
) -> bool:
    """向进程级 OTLP 日志导出器发送一条日志；未启用/失败时安全返回 False。"""
    try:
        exporter = _exporter
        if exporter is None:
            return False
        return exporter.emit(
            level,
            message,
            attributes=attributes,
            trace_id=trace_id,
            span_id=span_id,
        )
    except Exception:
        logger.debug("otlp logs: emit failed", exc_info=True)
        return False


def otlp_logs_stats() -> dict[str, Any]:
    """返回 OTLP 日志导出配置与运行统计（不含 header 值/凭据）。"""
    try:
        config = get_otlp_logs_config()
    except Exception:
        config = LogsOtlpConfig()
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
        "timeout": config.timeout,
        "header_names": [key for key, _ in config.headers],
        "queue_capacity": config.queue_size,
        "min_level": config.min_level,
        "queue_size": 0,
        "in_flight": 0,
        "enqueued": 0,
        "sent": 0,
        "errors": 0,
        "dropped": 0,
        "filtered": 0,
        "consecutive_failures": 0,
        "last_error": None,
        "last_duration_ms": None,
        "worker_alive": False,
        "thread_alive": False,
    }
    if exporter is not None:
        try:
            stats.update(exporter.snapshot())
            stats["active"] = exporter.is_alive
        except Exception:
            logger.debug("otlp logs: stats snapshot failed", exc_info=True)
    return stats


def reset_otlp_logs() -> None:
    """清除显式配置并停止导出线程（测试/进程重置用）。"""
    global _config
    _config = None
    _stop_exporter(timeout=0.5)


class OtlpLogHandler(logging.Handler):
    """可选的 stdlib logging.Handler 适配器；不自动全局安装。

    默认使用进程级导出器（``emit_log``）；也可传入指定 ``OtlpLogsExporter``。
    跳过 ``app.core.otlp_logs`` 自身日志并带重入保护，避免失败告警递归。
    """

    def __init__(
        self,
        exporter: OtlpLogsExporter | None = None,
        level: int = logging.NOTSET,
    ) -> None:
        super().__init__(level)
        self._exporter = exporter
        self._local = threading.local()

    @staticmethod
    def _is_internal(record: logging.LogRecord) -> bool:
        name = record.name or ""
        return name == __name__ or name.startswith(__name__ + ".")

    def emit(self, record: logging.LogRecord) -> None:
        if getattr(self._local, "busy", False):
            return
        if self._is_internal(record):
            return
        self._local.busy = True
        try:
            try:
                message = record.getMessage()
            except Exception:
                message = str(record.msg)
            if record.exc_info:
                try:
                    message = (
                        message
                        + "\n"
                        + logging.Formatter().formatException(record.exc_info)
                    )
                except Exception:
                    pass
            attributes: dict[str, Any] = {
                "logger.name": record.name,
                "code.lineno": record.lineno,
            }
            try:
                for key, value in vars(record).items():
                    if key in _STANDARD_LOG_RECORD_ATTRS or key.startswith("_"):
                        continue
                    attributes[key] = value
            except Exception:
                pass
            level_name = record.levelname or logging.getLevelName(record.levelno)
            if self._exporter is not None:
                self._exporter.emit(
                    level_name,
                    message,
                    attributes=attributes,
                    timestamp=record.created,
                )
            else:
                emit_log(level_name, message, attributes=attributes)
        except Exception:
            pass
        finally:
            self._local.busy = False

    def flush(self) -> None:
        try:
            if self._exporter is not None:
                self._exporter.flush(timeout=2.0)
            else:
                flush_otlp_logs(timeout=2.0)
        except Exception:
            pass
        try:
            super().flush()
        except Exception:
            pass

    def close(self) -> None:
        try:
            self.flush()
        except Exception:
            pass
        try:
            super().close()
        except Exception:
            pass


def _shutdown_otlp_logs() -> None:
    try:
        try:
            timeout = get_otlp_logs_config().timeout + 0.5
        except Exception:
            timeout = 2.5
        flush_otlp_logs(timeout=min(10.0, max(2.0, timeout)))
    except Exception:
        pass
    try:
        _stop_exporter(timeout=0.5)
    except Exception:
        pass


atexit.register(_shutdown_otlp_logs)


__all__ = [
    "DEFAULT_LOG_RATE_LIMIT_SECONDS",
    "DEFAULT_OTLP_EXPORT_TIMEOUT",
    "DEFAULT_OTLP_LOGS_QUEUE_SIZE",
    "DEFAULT_OTLP_LOGS_SERVICE_NAME",
    "LogsOtlpConfig",
    "MAX_LOGS_BODY_LENGTH",
    "OTLP_LOGS_SCOPE_NAME",
    "OTLP_LOGS_SCOPE_VERSION",
    "OTLP_LOGS_THREAD_NAME",
    "OTLP_SEVERITY_DEBUG",
    "OTLP_SEVERITY_ERROR",
    "OTLP_SEVERITY_FATAL",
    "OTLP_SEVERITY_INFO",
    "OTLP_SEVERITY_TRACE",
    "OTLP_SEVERITY_WARN",
    "OtlpLogHandler",
    "OtlpLogsExporter",
    "build_log_record",
    "build_otlp_logs_payload",
    "configure_otlp_logs",
    "emit_log",
    "flush_otlp_logs",
    "get_otlp_logs_config",
    "normalize_logs_endpoint",
    "otlp_logs_stats",
    "reset_otlp_logs",
    "start_otlp_logs_exporter",
    "stop_otlp_logs_exporter",
]
