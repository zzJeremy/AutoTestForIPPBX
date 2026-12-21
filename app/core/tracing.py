"""轻量 OTel 风格 span 追踪（仅标准库，无新增依赖）。

设计要点：
- 每条 span 以一行 JSON 写入可配置文件（或 logger），字段兼容 OpenTelemetry：
  ``trace_id``（32 hex）、``span_id``（16 hex）、``parent_span_id``、``name``、
  ``service.name``、``start_time_unix_nano``、``end_time_unix_nano``、
  ``duration_ms``、``status``、``attributes``。
- 可选 OTLP 导出（默认 OTLP/HTTP JSON，标准库 urllib 实现，无 opentelemetry-sdk
  依赖）：
  ``IPPBX_OTLP_EXPORT_ENABLED=true`` 且 ``IPPBX_OTLP_TRACES_ENDPOINT`` 非空且追踪
  总开关 ``IPPBX_TRACING_ENABLED=true`` 时启用；仅配置 endpoint 不会自动开启，
  必须显式打开开关。endpoint 可为完整 ``.../v1/traces`` 或 base URL（自动补
  ``/v1/traces``）。``IPPBX_OTLP_PROTOCOL=grpc``（或仅设置
  ``IPPBX_OTLP_GRPC_ENDPOINT`` 时）改用 OTLP/gRPC（默认
  ``http://127.0.0.1:4317``，``IPPBX_OTLP_GRPC_INSECURE`` 默认 true，经
  ``app.core.otlp_grpc`` 懒加载 grpc/protobuf/opentelemetry-proto）。
  ``IPPBX_OTLP_SERVICE_NAME`` 默认 ``ippbx-worker``，
  ``IPPBX_OTLP_EXPORT_TIMEOUT`` 默认 3 秒，``IPPBX_OTLP_HEADERS`` 支持 JSON 对象
  或 ``key=value,key2=value2``（仅随请求发送，绝不写入日志/统计/span payload）。
- 使用 ``contextvars`` 维护当前 span；嵌套/并发 asyncio 任务自动继承父 span，
  同一 trace 内共享 trace_id。
- 默认关闭（或环境变量 ``IPPBX_TRACING_ENABLED`` / ``IPPBX_TRACE_LOG_PATH``）；
  关闭/目录不可写/序列化失败/导出失败时只记 debug 日志，绝不影响调用方，也绝不
  吞掉调用方自身抛出的业务异常。OTLP 导出使用有界队列 + 后台 daemon 线程异步
  发送，队列满时丢弃最旧 span 并计数，不阻塞业务路径。
- 异常会标记 ``status=error`` 并记录经脱敏的异常信息和属性；密码、token、
  Authorization、连接串口令等敏感值统一替换为 ``***``。
"""

from __future__ import annotations

import atexit
import contextlib
import contextvars
import json
import logging
import os
import queue
import re
import secrets
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

from app.core import otlp_grpc

logger = logging.getLogger(__name__)

DEFAULT_SERVICE_NAME = "ippbx"
DEFAULT_TRACE_FILENAME = "data/logs/traces.jsonl"
DEFAULT_OTLP_SERVICE_NAME = "ippbx-worker"
DEFAULT_OTLP_EXPORT_TIMEOUT = 3.0
DEFAULT_OTLP_QUEUE_SIZE = 1024
OTLP_SCOPE_NAME = "ippbx-tracing"
OTLP_SCOPE_VERSION = "1.0.0"
OTLP_KIND_INTERNAL = 1
OTLP_STATUS_CODE_OK = 1
OTLP_STATUS_CODE_ERROR = 2
OTLP_MAX_BATCH_SIZE = 64
MAX_TEXT_LENGTH = 1000
MAX_ATTRIBUTE_DEPTH = 4

_SECRET_KEY_PATTERN = re.compile(
    r"(?:password|passwd|pwd|secret|token|api[_-]?key|authorization|cookie|"
    r"credential|private[_-]?key|jwt)",
    re.IGNORECASE,
)
_SECRET_ASSIGN_PATTERN = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key)(\s*[=:]\s*)([^\s,;'\"]+)"
)
_BEARER_PATTERN = re.compile(r"(?i)\b(bearer\s+)([A-Za-z0-9._~+/=-]{8,})")
_URL_USERINFO_PATTERN = re.compile(r"(://[^/\s:@]+:)([^/\s@]+)(@)")
_JWT_PATTERN = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b")
_QUERY_SECRET_PATTERN = re.compile(
    r"(?i)([?&](?:password|passwd|pwd|secret|token|api[_-]?key|access_token)=)([^&\s]+)"
)

_current_span: contextvars.ContextVar[tuple[str, str] | None] = contextvars.ContextVar(
    "ippbx_current_span", default=None
)
_emit_lock = threading.Lock()


def _truthy_env(name: str) -> bool:
    value = os.getenv(name, "").strip().lower()
    return value in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class TracingConfig:
    """追踪运行配置（文件路径为空时输出到 logger）。"""

    enabled: bool = False
    log_path: str = ""
    service_name: str = DEFAULT_SERVICE_NAME
    logger: logging.Logger | None = None
    otlp_export_enabled: bool = False
    otlp_traces_endpoint: str = ""
    otlp_service_name: str = DEFAULT_OTLP_SERVICE_NAME
    otlp_export_timeout: float = DEFAULT_OTLP_EXPORT_TIMEOUT
    otlp_headers: tuple[tuple[str, str], ...] = field(default_factory=tuple, repr=False)
    otlp_queue_size: int = DEFAULT_OTLP_QUEUE_SIZE
    otlp_protocol: str = "http"
    otlp_grpc_endpoint: str = field(default="", repr=False)
    otlp_grpc_insecure: bool = True


_config: TracingConfig | None = None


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
    if parsed != parsed or parsed in (float("inf"), float("-inf")) or parsed <= 0:
        return default
    return max(0.05, parsed)


def _parse_queue_size(value: Any, default: int = DEFAULT_OTLP_QUEUE_SIZE) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    if parsed <= 0:
        return default
    return min(parsed, 100_000)


def parse_otlp_headers(raw: Any) -> tuple[tuple[str, str], ...]:
    """解析 OTLP 请求头：支持 JSON 对象字符串、dict 或 ``key=value,key2=value2``。

    仅返回 (key, value) 元组供 HTTP 请求使用；调用方（日志/统计/配置 repr）
    不得输出 value，避免凭据泄露。
    """
    pairs: list[tuple[str, str]] = []
    try:
        if raw is None:
            return ()
        if isinstance(raw, dict):
            items = list(raw.items())
        else:
            text = str(raw).strip()
            if not text:
                return ()
            if text.startswith("{"):
                try:
                    parsed = json.loads(text)
                except (TypeError, ValueError):
                    return ()
                if not isinstance(parsed, dict):
                    return ()
                items = list(parsed.items())
            else:
                items = []
                for part in re.split(r"[\n;,]", text):
                    if "=" not in part:
                        continue
                    key, value = part.split("=", 1)
                    items.append((key, value))
        for raw_key, raw_value in items:
            key = str(raw_key).replace("\r", "").replace("\n", "").strip()
            value = str(raw_value).replace("\r", "").replace("\n", "").strip()
            if not key:
                continue
            pairs.append((key, value))
    except Exception:
        return ()
    # 后出现的同名 header（大小写不敏感）覆盖先前值，保持插入顺序。
    deduped: dict[str, tuple[str, str]] = {}
    for key, value in pairs:
        deduped[key.lower()] = (key, value)
    return tuple(deduped.values())


def normalize_otlp_endpoint(endpoint: str) -> str:
    """把 base endpoint 归一化为 ``/v1/traces`` 完整 URL（已带则保持不变）。"""
    value = str(endpoint or "").strip()
    if not value:
        return ""
    parts = urllib.parse.urlsplit(value)
    path = parts.path.rstrip("/")
    if not path.endswith("/v1/traces"):
        path = f"{path}/v1/traces"
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))


def _validated_otlp_endpoint(config: TracingConfig) -> str:
    normalized = normalize_otlp_endpoint(config.otlp_traces_endpoint)
    if not normalized:
        return ""
    parts = urllib.parse.urlsplit(normalized)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        return ""
    return normalized


def _resolved_protocol(config: TracingConfig) -> str:
    return otlp_grpc.normalize_protocol(config.otlp_protocol)


def _validated_grpc_endpoint(config: TracingConfig) -> str:
    raw = config.otlp_grpc_endpoint.strip() or otlp_grpc.DEFAULT_OTLP_GRPC_ENDPOINT
    try:
        return otlp_grpc.normalize_grpc_endpoint(raw)
    except (TypeError, ValueError):
        return ""


def _exporter_endpoint(config: TracingConfig) -> str:
    if _resolved_protocol(config) == "grpc":
        return _validated_grpc_endpoint(config)
    return _validated_otlp_endpoint(config)


def _otlp_active(config: TracingConfig) -> bool:
    return bool(
        config.enabled
        and config.otlp_export_enabled
        and _exporter_endpoint(config)
    )


def _safe_endpoint(config: TracingConfig) -> str:
    if _resolved_protocol(config) == "grpc":
        endpoint = _validated_grpc_endpoint(config)
    else:
        endpoint = normalize_otlp_endpoint(config.otlp_traces_endpoint)
    if not endpoint:
        return ""
    return sanitize_text(endpoint, limit=512)


def _env_config() -> TracingConfig:
    # core 层只读环境变量（与 app.config.Settings 的 IPPBX_* 环境变量同名），
    # 保持 core 不反向依赖 config/其他业务层；显式配置走 configure_tracing(...)。
    enabled = _truthy_env("IPPBX_TRACING_ENABLED")
    log_path = os.getenv("IPPBX_TRACE_LOG_PATH", "").strip()
    service_name = os.getenv("IPPBX_SERVICE_NAME", "").strip() or DEFAULT_SERVICE_NAME
    endpoint = os.getenv("IPPBX_OTLP_TRACES_ENDPOINT", "").strip()
    otlp_enabled = _parse_bool(os.getenv("IPPBX_OTLP_EXPORT_ENABLED", ""), False)
    otlp_service_name = (
        os.getenv("IPPBX_OTLP_SERVICE_NAME", "").strip() or DEFAULT_OTLP_SERVICE_NAME
    )
    otlp_timeout = _parse_timeout(os.getenv("IPPBX_OTLP_EXPORT_TIMEOUT", ""))
    otlp_headers = parse_otlp_headers(os.getenv("IPPBX_OTLP_HEADERS", ""))
    otlp_queue_size = _parse_queue_size(os.getenv("IPPBX_OTLP_QUEUE_SIZE", ""))
    grpc_endpoint = os.getenv("IPPBX_OTLP_GRPC_ENDPOINT", "").strip()
    protocol = otlp_grpc.resolve_otlp_protocol(
        os.getenv("IPPBX_OTLP_PROTOCOL", ""), grpc_endpoint
    )
    grpc_insecure = _parse_bool(os.getenv("IPPBX_OTLP_GRPC_INSECURE", ""), True)
    return TracingConfig(
        enabled=enabled,
        log_path=log_path,
        service_name=service_name,
        otlp_export_enabled=otlp_enabled,
        otlp_traces_endpoint=endpoint,
        otlp_service_name=otlp_service_name,
        otlp_export_timeout=otlp_timeout,
        otlp_headers=otlp_headers,
        otlp_queue_size=otlp_queue_size,
        otlp_protocol=protocol,
        otlp_grpc_endpoint=grpc_endpoint,
        otlp_grpc_insecure=grpc_insecure,
    )


def get_tracing_config() -> TracingConfig:
    """返回当前追踪配置；未显式配置时每次从环境变量解析。"""
    global _config
    if _config is not None:
        return _config
    return _env_config()


def configure_tracing(
    enabled: bool | None = None,
    log_path: str | None = None,
    service_name: str | None = None,
    *,
    logger: logging.Logger | None = None,
    otlp_export_enabled: bool | None = None,
    otlp_traces_endpoint: str | None = None,
    otlp_service_name: str | None = None,
    otlp_export_timeout: float | None = None,
    otlp_headers: Any = None,
    otlp_queue_size: int | None = None,
    otlp_protocol: str | None = None,
    otlp_grpc_endpoint: str | None = None,
    otlp_grpc_insecure: bool | None = None,
) -> TracingConfig:
    """配置追踪输出；未传字段沿用当前（或环境变量）配置。"""
    global _config
    base = _config if _config is not None else _env_config()
    new_config = TracingConfig(
        enabled=base.enabled if enabled is None else bool(enabled),
        log_path=(base.log_path if log_path is None else str(log_path or "")).strip(),
        service_name=(base.service_name if service_name is None else str(service_name or "")).strip()
        or DEFAULT_SERVICE_NAME,
        logger=base.logger if logger is None else logger,
        otlp_export_enabled=(
            base.otlp_export_enabled
            if otlp_export_enabled is None
            else bool(otlp_export_enabled)
        ),
        otlp_traces_endpoint=(
            base.otlp_traces_endpoint
            if otlp_traces_endpoint is None
            else str(otlp_traces_endpoint or "").strip()
        ),
        otlp_service_name=(
            (base.otlp_service_name if otlp_service_name is None else str(otlp_service_name or "")).strip()
            or DEFAULT_OTLP_SERVICE_NAME
        ),
        otlp_export_timeout=(
            base.otlp_export_timeout
            if otlp_export_timeout is None
            else _parse_timeout(otlp_export_timeout, base.otlp_export_timeout)
        ),
        otlp_headers=(
            base.otlp_headers if otlp_headers is None else parse_otlp_headers(otlp_headers)
        ),
        otlp_queue_size=(
            base.otlp_queue_size
            if otlp_queue_size is None
            else _parse_queue_size(otlp_queue_size, base.otlp_queue_size)
        ),
        otlp_protocol=(
            base.otlp_protocol
            if otlp_protocol is None
            else otlp_grpc.normalize_protocol(otlp_protocol)
        ),
        otlp_grpc_endpoint=(
            base.otlp_grpc_endpoint
            if otlp_grpc_endpoint is None
            else str(otlp_grpc_endpoint or "").strip()
        ),
        otlp_grpc_insecure=(
            base.otlp_grpc_insecure
            if otlp_grpc_insecure is None
            else bool(otlp_grpc_insecure)
        ),
    )
    _config = new_config
    _reconfigure_exporter(new_config)
    return new_config


def reset_tracing() -> None:
    """清除显式配置（恢复按环境变量解析/默认关闭），主要用于测试。"""
    global _config
    _config = None
    _stop_exporter()


def is_tracing_enabled() -> bool:
    return bool(get_tracing_config().enabled)


def new_trace_id() -> str:
    return secrets.token_hex(16)


def new_span_id() -> str:
    return secrets.token_hex(8)


def _truncate(text: str, limit: int = MAX_TEXT_LENGTH) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "...[truncated]"


def sanitize_text(value: Any, *, limit: int = MAX_TEXT_LENGTH) -> str:
    """脱敏文本：替换凭据赋值、Bearer、URL 口令、JWT 等敏感模式。"""
    try:
        text = value if isinstance(value, str) else str(value)
    except Exception:
        text = "<unprintable>"
    text = _URL_USERINFO_PATTERN.sub(r"\1***\3", text)
    text = _BEARER_PATTERN.sub(r"\1***", text)
    text = _JWT_PATTERN.sub("***", text)
    text = _QUERY_SECRET_PATTERN.sub(r"\1***", text)
    text = _SECRET_ASSIGN_PATTERN.sub(r"\1\2***", text)
    return _truncate(text, limit)


def sanitize_attributes(
    attributes: Any,
    *,
    depth: int = 0,
    seen: set[int] | None = None,
) -> dict[str, Any]:
    """深拷贝并脱敏 span 属性；敏感 key 一律改为 ***，保证可 JSON 序列化。"""
    if not isinstance(attributes, dict):
        return {}
    if depth > MAX_ATTRIBUTE_DEPTH:
        return {}
    if seen is None:
        seen = set()
    container_id = id(attributes)
    if container_id in seen:
        return {}
    seen.add(container_id)
    sanitized: dict[str, Any] = {}
    try:
        for raw_key, raw_value in attributes.items():
            key = str(raw_key)
            if _SECRET_KEY_PATTERN.search(key):
                sanitized[key] = "***"
            else:
                sanitized[key] = _sanitize_value(raw_value, depth=depth + 1, seen=seen)
    except Exception:
        return {}
    finally:
        seen.discard(container_id)
    return sanitized


def _sanitize_value(value: Any, *, depth: int, seen: set[int]) -> Any:
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if value == value and value not in (float("inf"), float("-inf")) else str(value)
    if isinstance(value, str):
        return sanitize_text(value)
    if isinstance(value, dict):
        return sanitize_attributes(value, depth=depth, seen=seen)
    if isinstance(value, (list, tuple, set, frozenset)):
        if depth > MAX_ATTRIBUTE_DEPTH:
            return []
        container_id = id(value)
        if container_id in seen:
            return []
        seen.add(container_id)
        try:
            items = []
            for item in list(value)[:50]:
                items.append(_sanitize_value(item, depth=depth + 1, seen=seen))
            return items
        finally:
            seen.discard(container_id)
    try:
        return sanitize_text(value)
    except Exception:
        return "<unserializable>"


def _format_error(exc: BaseException) -> tuple[str, str]:
    error_type = type(exc).__name__
    message = sanitize_text(f"{error_type}: {exc}")
    return error_type, message


def _otlp_any_value(value: Any) -> dict[str, Any]:
    if value is None:
        return {"stringValue": ""}
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return {"stringValue": str(value)}
        return {"doubleValue": value}
    if isinstance(value, str):
        return {"stringValue": value}
    try:
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    except Exception:
        text = str(value)
    return {"stringValue": text}


def _otlp_attributes(attributes: Any) -> list[dict[str, Any]]:
    if not isinstance(attributes, Mapping):
        return []
    sanitized = sanitize_attributes(dict(attributes))
    return [
        {"key": str(key), "value": _otlp_any_value(value)}
        for key, value in sorted(sanitized.items(), key=lambda item: str(item[0]))
    ]


def span_record_to_otlp_span(record: Mapping[str, Any]) -> dict[str, Any]:
    """把一条 JSONL span 记录映射为 OTLP JSON span 对象。"""
    attributes = record.get("attributes")
    if not isinstance(attributes, Mapping):
        attributes = {}
    start = int(record.get("start_time_unix_nano") or 0)
    end = int(record.get("end_time_unix_nano") or 0)
    if end < start:
        end = start
    status_text = str(record.get("status") or "ok").strip().lower()
    is_error = status_text in {"error", "failed", "failure"}
    status: dict[str, Any] = {
        "code": OTLP_STATUS_CODE_ERROR if is_error else OTLP_STATUS_CODE_OK
    }
    error_message = record.get("error_message")
    if error_message is None and is_error:
        candidate = attributes.get("error.message")
        if isinstance(candidate, str):
            error_message = candidate
    if is_error and error_message:
        status["message"] = sanitize_text(error_message)
    span: dict[str, Any] = {
        "traceId": str(record.get("trace_id") or "").strip().lower(),
        "spanId": str(record.get("span_id") or "").strip().lower(),
        "name": str(record.get("name") or ""),
        "kind": OTLP_KIND_INTERNAL,
        "startTimeUnixNano": str(start),
        "endTimeUnixNano": str(end),
        "attributes": _otlp_attributes(attributes),
        "status": status,
    }
    parent_span_id = str(record.get("parent_span_id") or "").strip().lower()
    if parent_span_id:
        span["parentSpanId"] = parent_span_id
    return span


def build_otlp_payload(
    records: Sequence[Mapping[str, Any]],
    *,
    service_name: str = DEFAULT_OTLP_SERVICE_NAME,
) -> dict[str, Any]:
    """把若干 span 记录组装为 OTLP/HTTP JSON ExportTraceServiceRequest。"""
    spans = [
        span_record_to_otlp_span(record)
        for record in records
        if isinstance(record, Mapping)
    ]
    if not spans:
        return {"resourceSpans": []}
    resource_service_name = str(service_name or DEFAULT_OTLP_SERVICE_NAME)
    return {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        {
                            "key": "service.name",
                            "value": {"stringValue": resource_service_name},
                        }
                    ]
                },
                "scopeSpans": [
                    {
                        "scope": {"name": OTLP_SCOPE_NAME, "version": OTLP_SCOPE_VERSION},
                        "spans": spans,
                    }
                ],
            }
        ]
    }


def _exporter_fingerprint(config: TracingConfig) -> tuple[Any, ...]:
    return (
        _resolved_protocol(config),
        _exporter_endpoint(config),
        config.otlp_grpc_insecure,
        config.otlp_service_name,
        config.otlp_export_timeout,
        config.otlp_headers,
        config.otlp_queue_size,
    )


class _OtlpExporter:
    """有界队列 + 后台 daemon 线程的 OTLP/HTTP JSON 导出器。"""

    def __init__(self, config: TracingConfig, endpoint: str, fingerprint: tuple[Any, ...]):
        self._endpoint = endpoint
        self._protocol = _resolved_protocol(config)
        self._grpc_insecure = bool(config.otlp_grpc_insecure)
        self._service_name = config.otlp_service_name
        self._timeout = config.otlp_export_timeout
        self._headers = config.otlp_headers
        self._fingerprint = fingerprint
        self._queue: queue.Queue[dict[str, Any]] = queue.Queue(
            maxsize=max(1, config.otlp_queue_size)
        )
        self._stop_event = threading.Event()
        self._state = threading.Lock()
        self._cv = threading.Condition(self._state)
        self._closed = False
        self._enqueued = 0
        self._sent = 0
        self._errors = 0
        self._dropped = 0
        self._outstanding = 0
        self._last_error: str | None = None
        self._thread = threading.Thread(
            target=self._run,
            name="ippbx-otlp-exporter",
            daemon=True,
        )
        self._thread.start()

    @property
    def fingerprint(self) -> tuple[Any, ...]:
        return self._fingerprint

    @property
    def is_alive(self) -> bool:
        return self._thread.is_alive() and not self._stop_event.is_set()

    def enqueue(self, record: dict[str, Any]) -> bool:
        with self._cv:
            if self._closed or self._stop_event.is_set():
                self._dropped += 1
                self._cv.notify_all()
                return False
            dropped_oldest = False
            try:
                self._queue.put_nowait(record)
            except queue.Full:
                try:
                    self._queue.get_nowait()
                    dropped_oldest = True
                    self._dropped += 1
                except queue.Empty:
                    pass
                try:
                    self._queue.put_nowait(record)
                except queue.Full:
                    self._dropped += 1
                    self._cv.notify_all()
                    return False
            self._enqueued += 1
            if not dropped_oldest:
                self._outstanding += 1
            self._cv.notify_all()
            return True

    def flush(self, timeout: float = 5.0) -> bool:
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
        with self._cv:
            if self._closed:
                return
            self._closed = True
            self._stop_event.set()
            self._cv.notify_all()
        try:
            self._thread.join(timeout=max(0.0, float(timeout)))
        except Exception:
            pass

    def snapshot(self) -> dict[str, Any]:
        with self._cv:
            queue_size = self._queue.qsize()
            in_flight = max(0, self._outstanding - queue_size)
            return {
                "queue_size": queue_size,
                "in_flight": in_flight,
                "enqueued": self._enqueued,
                "sent": self._sent,
                "errors": self._errors,
                "dropped": self._dropped,
                "worker_alive": self._thread.is_alive(),
                "last_error": self._last_error,
            }

    def _run(self) -> None:
        while True:
            batch: list[dict[str, Any]] = []
            with self._cv:
                while self._queue.empty() and not self._stop_event.is_set():
                    self._cv.wait(timeout=0.05)
                if self._stop_event.is_set():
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
        try:
            payload = build_otlp_payload(batch, service_name=self._service_name)
            self._post_payload(payload)
        except Exception as exc:
            message = sanitize_text(f"{type(exc).__name__}: {exc}", limit=300)
            with self._cv:
                self._errors += len(batch)
                self._last_error = message
            logger.debug("tracing: OTLP export failed: %s", message)
            return
        with self._cv:
            self._sent += len(batch)

    def _post_payload(self, payload: dict[str, Any]) -> None:
        if self._protocol == "grpc":
            otlp_grpc.export_json_payload(
                "traces",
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
            "User-Agent": f"{OTLP_SCOPE_NAME}/{OTLP_SCOPE_VERSION}",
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
            response.read()
            if status is not None and int(status) >= 400:
                raise RuntimeError(f"OTLP collector returned HTTP {status}")


_exporter_lock = threading.Lock()
_exporter: _OtlpExporter | None = None


def _stop_exporter(timeout: float = 0.2) -> None:
    global _exporter
    with _exporter_lock:
        exporter = _exporter
        _exporter = None
    if exporter is not None:
        try:
            exporter.stop(timeout=timeout)
        except Exception:
            logger.debug("tracing: OTLP exporter stop failed", exc_info=True)


def _reconfigure_exporter(config: TracingConfig) -> None:
    if not _otlp_active(config):
        _stop_exporter()
        return
    fingerprint = _exporter_fingerprint(config)
    with _exporter_lock:
        exporter = _exporter
    if exporter is not None and exporter.fingerprint != fingerprint:
        _stop_exporter()


def _get_exporter(config: TracingConfig) -> _OtlpExporter | None:
    global _exporter
    if not _otlp_active(config):
        return None
    endpoint = _exporter_endpoint(config)
    fingerprint = _exporter_fingerprint(config)
    with _exporter_lock:
        existing = _exporter
        if existing is not None and existing.is_alive and existing.fingerprint == fingerprint:
            return existing
        if existing is not None:
            _exporter = None
            try:
                existing.stop(timeout=0.2)
            except Exception:
                logger.debug("tracing: stale OTLP exporter stop failed", exc_info=True)
        exporter = _OtlpExporter(config, endpoint, fingerprint)
        _exporter = exporter
        return exporter


def _enqueue_otlp_export(record: dict[str, Any], config: TracingConfig) -> None:
    try:
        exporter = _get_exporter(config)
        if exporter is not None:
            exporter.enqueue(record)
    except Exception:
        logger.debug("tracing: OTLP enqueue failed", exc_info=True)


def flush_tracing(timeout: float = 5.0) -> bool:
    """等待已入队的 span 全部完成导出尝试；无导出器/已清空返回 True。"""
    try:
        exporter = _exporter
        if exporter is None:
            return True
        return exporter.flush(timeout=timeout)
    except Exception:
        logger.debug("tracing: OTLP flush failed", exc_info=True)
        return False


def tracing_stats() -> dict[str, Any]:
    """返回追踪/OTLP 导出统计快照（不含 header 值/调用方属性）。"""
    try:
        config = get_tracing_config()
    except Exception:
        config = TracingConfig()
    exporter = _exporter
    stats: dict[str, Any] = {
        "tracing_enabled": bool(config.enabled),
        "otlp_enabled": _otlp_active(config),
        "otlp_protocol": _resolved_protocol(config),
        "otlp_endpoint": _safe_endpoint(config),
        "otlp_grpc_insecure": bool(config.otlp_grpc_insecure),
        "otlp_service_name": config.otlp_service_name,
        "otlp_header_names": [key for key, _ in config.otlp_headers],
        "otlp_timeout": config.otlp_export_timeout,
        "queue_capacity": config.otlp_queue_size,
        "queue_size": 0,
        "in_flight": 0,
        "enqueued": 0,
        "sent": 0,
        "errors": 0,
        "dropped": 0,
        "worker_alive": False,
        "last_error": None,
    }
    if exporter is not None:
        try:
            stats.update(exporter.snapshot())
        except Exception:
            logger.debug("tracing: stats snapshot failed", exc_info=True)
    return stats


def _shutdown_tracing() -> None:
    try:
        try:
            timeout = get_tracing_config().otlp_export_timeout + 0.5
        except Exception:
            timeout = 2.5
        flush_tracing(timeout=min(10.0, max(2.0, timeout)))
    except Exception:
        pass
    _stop_exporter(timeout=0.5)


atexit.register(_shutdown_tracing)


@dataclass
class Span:
    """一次操作的 span 句柄；记录字段兼容 OTel 导出结构。"""

    name: str
    service_name: str
    trace_id: str
    span_id: str
    parent_span_id: str | None
    start_time_unix_nano: int
    attributes: dict[str, Any] = field(default_factory=dict)
    status: str = "ok"
    error_message: str | None = None
    enabled: bool = True
    _ended: bool = False

    def set_attribute(self, key: str, value: Any) -> None:
        if not self.enabled or self._ended:
            return
        try:
            name = str(key)
            if _SECRET_KEY_PATTERN.search(name):
                self.attributes[name] = "***"
            else:
                self.attributes[name] = _sanitize_value(value, depth=1, seen=set())
        except Exception:
            logger.debug("tracing: set_attribute failed", exc_info=True)

    def set_status(self, status: str) -> None:
        if not self.enabled or self._ended:
            return
        self.status = "error" if str(status).lower() in {"error", "failed", "failure"} else "ok"

    def record_exception(self, exc: BaseException) -> None:
        if not self.enabled or self._ended:
            return
        try:
            error_type, message = _format_error(exc)
            self.status = "error"
            self.error_message = message
            self.attributes["error.type"] = error_type
            self.attributes["error.message"] = message
        except Exception:
            logger.debug("tracing: record_exception failed", exc_info=True)

    def to_record(self, end_time_unix_nano: int) -> dict[str, Any]:
        start = int(self.start_time_unix_nano)
        end = max(start, int(end_time_unix_nano))
        duration_ms = round((end - start) / 1_000_000.0, 3)
        record: dict[str, Any] = {
            "trace_id": self.trace_id,
            "span_id": self.span_id,
            "parent_span_id": self.parent_span_id,
            "name": self.name,
            "service.name": self.service_name,
            "start_time_unix_nano": start,
            "end_time_unix_nano": end,
            "duration_ms": duration_ms,
            "status": self.status,
            "attributes": sanitize_attributes(self.attributes),
        }
        if self.error_message is not None:
            record["error_message"] = self.error_message
        return record


def _emit_record(record: dict[str, Any], config: TracingConfig) -> None:
    try:
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":"), default=str)
    except Exception:
        logger.debug("tracing: json encode failed", exc_info=True)
        return
    target_logger = config.logger or logger
    emitted_to_file = False
    if config.log_path:
        try:
            path = Path(config.log_path)
            with _emit_lock:
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
            emitted_to_file = True
        except Exception:
            logger.debug("tracing: file emit failed; falling back to logger", exc_info=True)
    if not emitted_to_file:
        try:
            target_logger.info(line)
        except Exception:
            logger.debug("tracing: logger emit failed", exc_info=True)
    _enqueue_otlp_export(record, config)


@contextlib.contextmanager
def trace_span(
    name: str,
    attributes: dict[str, Any] | None = None,
    *,
    service_name: str | None = None,
) -> Iterator[Span]:
    """记录一个 span 的上下文管理器；追踪内部异常绝不影响业务路径。

    嵌套调用自动继承父 span（parent_span_id 指向父 span，trace_id 共享）。
    业务异常会标记 span error 并脱敏记录后继续向上抛出。
    """
    try:
        config = get_tracing_config()
        enabled = bool(config.enabled)
    except Exception:
        logger.debug("tracing: config resolution failed", exc_info=True)
        config = TracingConfig(enabled=False)
        enabled = False
    span: Span | None = None
    token: contextvars.Token[tuple[str, str] | None] | None = None
    try:
        parent = _current_span.get() if enabled else None
        trace_id = parent[0] if parent else new_trace_id()
        parent_span_id = parent[1] if parent else None
        span = Span(
            name=str(name),
            service_name=service_name or config.service_name,
            trace_id=trace_id,
            span_id=new_span_id(),
            parent_span_id=parent_span_id,
            start_time_unix_nano=time.time_ns(),
            attributes=sanitize_attributes(attributes or {}),
            enabled=enabled,
        )
        if enabled:
            token = _current_span.set((trace_id, span.span_id))
    except Exception:
        logger.debug("tracing: span start failed", exc_info=True)
        span = None
        token = None

    caught: BaseException | None = None
    try:
        if span is not None:
            yield span
        else:
            yield Span(
                name=str(name), service_name="", trace_id="", span_id="",
                parent_span_id=None, start_time_unix_nano=0, enabled=False,
            )
    except BaseException as exc:  # noqa: BLE001 - 记录异常后原样抛回
        caught = exc
        if span is not None:
            span.record_exception(exc)
        raise
    finally:
        if token is not None:
            try:
                _current_span.reset(token)
            except Exception:
                logger.debug("tracing: context reset failed", exc_info=True)
        if span is not None and enabled and not span._ended:
            span._ended = True
            try:
                if caught is not None and span.error_message is None:
                    span.record_exception(caught)
                record = span.to_record(time.time_ns())
                _emit_record(record, config)
            except Exception:
                logger.debug("tracing: span emit failed", exc_info=True)


def get_current_span_ids() -> tuple[str, str] | None:
    """返回当前上下文中的 (trace_id, span_id)，无活动 span 时为 None。"""
    return _current_span.get()


__all__ = [
    "DEFAULT_OTLP_EXPORT_TIMEOUT",
    "DEFAULT_OTLP_QUEUE_SIZE",
    "DEFAULT_OTLP_SERVICE_NAME",
    "DEFAULT_SERVICE_NAME",
    "DEFAULT_TRACE_FILENAME",
    "MAX_TEXT_LENGTH",
    "OTLP_KIND_INTERNAL",
    "OTLP_SCOPE_NAME",
    "OTLP_SCOPE_VERSION",
    "OTLP_STATUS_CODE_ERROR",
    "OTLP_STATUS_CODE_OK",
    "Span",
    "TracingConfig",
    "build_otlp_payload",
    "configure_tracing",
    "flush_tracing",
    "get_current_span_ids",
    "get_tracing_config",
    "is_tracing_enabled",
    "new_span_id",
    "new_trace_id",
    "normalize_otlp_endpoint",
    "parse_otlp_headers",
    "reset_tracing",
    "sanitize_attributes",
    "sanitize_text",
    "span_record_to_otlp_span",
    "trace_span",
    "tracing_stats",
]
