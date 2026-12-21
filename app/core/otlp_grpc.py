"""OTLP/gRPC 导出转换与客户端（R-07 残留，标准库 import-safe）。

设计要点：
- 模块顶层只依赖标准库（不导入 grpc/protobuf/opentelemetry-proto）；真正导出时
  才懒加载 ``grpcio``、``protobuf``、``opentelemetry-proto``，缺失时抛出
  ``OtlpGrpcUnavailableError``，调用方可安全降级/计数。
- 输入复用既有 OTLP JSON payload（``resourceSpans``/``resourceMetrics``/
  ``resourceLogs``，lowerCamel 字段，int64 十进制字符串），通过
  ``google.protobuf.json_format.ParseDict`` 转为标准 OTLP protobuf 请求并调用
  TraceService / MetricsService / LogsService 的 unary ``Export``。
- 环境变量：
  - ``IPPBX_OTLP_GRPC_ENDPOINT`` 默认 ``http://127.0.0.1:4317``；接受
    ``http://host:port`` / ``https://host:port`` / ``host:port`` / ``host``（补 4317）；
  - ``IPPBX_OTLP_GRPC_INSECURE`` 默认 ``true``（实验室/本机明文 gRPC）；为 ``false``
    时使用 TLS channel credentials（系统 CA）；
  - ``IPPBX_OTLP_GRPC_TLS`` 可选 ``auto``（默认）/``on``/``off``：``on`` 强制 TLS，
    ``off`` 强制明文，``auto`` 在配置了 CA/客户端证书时启用 TLS，否则沿用
    ``IPPBX_OTLP_GRPC_INSECURE``；
  - ``IPPBX_OTLP_GRPC_CA_FILE`` / ``IPPBX_OTLP_GRPC_CERT_FILE`` /
    ``IPPBX_OTLP_GRPC_KEY_FILE`` 自定义 CA 与 mTLS 客户端证书/私钥文件（cert/key 必须成对）；
  - ``IPPBX_OTLP_GRPC_SERVER_NAME_OVERRIDE`` 校验服务端证书的主机名覆盖（channel option
    ``grpc.ssl_target_name_override``）；
  - ``IPPBX_OTLP_GRPC_MAX_MESSAGE_BYTES`` 收发消息上限（默认 4 MiB，范围 1 KiB–256 MiB）；
  - ``IPPBX_OTLP_GRPC_KEEPALIVE_SECONDS`` 可选 keepalive 间隔（<=0/未设置禁用）；
  - ``IPPBX_OTLP_GRPC_RETRIES`` 仅对 ``UNAVAILABLE`` 的重试次数（默认 0，最大 3，指数小退避）；
  - ``IPPBX_OTLP_GRPC_RETRY_DEADLINE_SECONDS`` 重试总时间预算秒（默认 10；仅
    ``RETRIES>0`` 时生效，每次调用 deadline 不超过剩余预算）；
  - ``IPPBX_OTLP_GRPC_RETRY_JITTER`` 重试退避抖动开关（默认 true，幅度 0.5–1.0）；
  - ``IPPBX_OTLP_GRPC_PARTIAL_SPLIT_DEPTH`` partial success 批次二分重发深度
    （默认 0 保持原行为，范围 0–4）；
  - ``IPPBX_OTLP_GRPC_TLS_RELOAD_SECONDS`` TLS/mTLS 文件变更检查间隔秒
    （默认 300；``0`` 表示每次导出前检查；仅配置了 CA/cert/key 文件时生效）；
  - ``IPPBX_OTLP_EXPORT_TIMEOUT`` 默认 3 秒；
  - ``IPPBX_OTLP_HEADERS`` 复用 tracing 的 JSON/``key=value`` 解析，只作为 gRPC
    metadata 发送，不写入日志/统计/错误；key 以 ``-bin`` 结尾时值按 base64 解码为
    bytes（也接受原始 bytes），非法 base64 抛错且不泄露值；
  - ``IPPBX_OTLP_GRPC_COMPRESSION`` 可选 ``gzip``（默认不压缩）。
- 错误统一包装为 ``OtlpGrpcError``（消息经脱敏并截断，不含 header value/payload）；
  支持同步调用、``asyncio.to_thread`` 异步包装、以及可复用 channel 的
  ``OtlpGrpcExporter`` 上下文管理器（``close`` 幂等）。
- Export 响应的 ``partial_success`` 不视为失败：响应原样返回，并在
  ``OtlpGrpcExporter.last_result``（及模块级 ``last_export_result()``）记录脱敏后的
  ``partial_success``/``rejected_count``/``partial_error``，同时按 30 秒限流记录 warning。
  配置 split depth > 0 时对 partial success 批次做二分重发（见 §11 文档），最终
  ``rejected_count``/``partial_success`` 为拆分后的残留汇总。
"""

from __future__ import annotations

import asyncio
import base64
import copy
import importlib
import json
import logging
import math
import os
import random
import re
import threading
import time
import urllib.parse
from dataclasses import dataclass
from typing import Any, Mapping

DEFAULT_OTLP_GRPC_ENDPOINT = "http://127.0.0.1:4317"
DEFAULT_OTLP_GRPC_PORT = 4317
DEFAULT_OTLP_GRPC_TIMEOUT = 3.0
MIN_OTLP_GRPC_TIMEOUT = 0.05
MAX_OTLP_GRPC_TIMEOUT = 120.0
DEFAULT_OTLP_GRPC_INSECURE = True
DEFAULT_OTLP_GRPC_TLS_MODE = "auto"
DEFAULT_OTLP_GRPC_MAX_MESSAGE_BYTES = 4 * 1024 * 1024
MIN_OTLP_GRPC_MAX_MESSAGE_BYTES = 1024
MAX_OTLP_GRPC_MAX_MESSAGE_BYTES = 256 * 1024 * 1024
MAX_OTLP_GRPC_KEEPALIVE_SECONDS = 3600.0
DEFAULT_OTLP_GRPC_RETRIES = 0
MAX_OTLP_GRPC_RETRIES = 3
DEFAULT_OTLP_GRPC_RETRY_BACKOFF_SECONDS = 0.05
MAX_OTLP_GRPC_RETRY_BACKOFF_SECONDS = 0.5
DEFAULT_OTLP_GRPC_RETRY_DEADLINE_SECONDS = 10.0
MIN_OTLP_GRPC_RETRY_DEADLINE_SECONDS = 0.05
MAX_OTLP_GRPC_RETRY_DEADLINE_SECONDS = 120.0
DEFAULT_OTLP_GRPC_RETRY_JITTER = True
DEFAULT_OTLP_GRPC_PARTIAL_SPLIT_DEPTH = 0
MAX_OTLP_GRPC_PARTIAL_SPLIT_DEPTH = 4
DEFAULT_OTLP_GRPC_TLS_RELOAD_SECONDS = 300.0
MAX_OTLP_GRPC_TLS_RELOAD_SECONDS = 86400.0
DEFAULT_PARTIAL_SUCCESS_WARN_INTERVAL = 30.0
_TLS_RELOAD_WARN_INTERVAL = 30.0
_SIGNAL_PARTIAL_FIELDS = {
    "traces": "rejected_spans",
    "metrics": "rejected_data_points",
    "logs": "rejected_log_records",
}
_HEX_ID_LENGTHS = {"traceId": 32, "spanId": 16, "parentSpanId": 16}
_HEX_PATTERN = re.compile(r"^[0-9a-fA-F]+$")
# 本地脱敏规则（与 tracing.sanitize_text 同口径；避免 core 模块间导入环）。
_SECRET_ASSIGN_PATTERN = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key)(\s*[=:]\s*)([^\s,;'\"]+)"
)
_BEARER_PATTERN = re.compile(r"(?i)\b(bearer\s+)([A-Za-z0-9._~+/=-]{8,})")
_URL_USERINFO_PATTERN = re.compile(r"(://[^/\s:@]+:)([^/\s@]+)(@)")
_JWT_PATTERN = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b")
_QUERY_SECRET_PATTERN = re.compile(
    r"(?i)([?&](?:password|passwd|pwd|secret|token|api[_-]?key|access_token)=)([^&\s]+)"
)

logger = logging.getLogger(__name__)
_LAST_RESULT_LOCK = threading.Lock()
_LAST_RESULT: dict[str, Any] | None = None
# 可在测试中替换的时钟/休眠/随机源（保持重试/热加载测试确定性）。
_monotonic = time.monotonic
_sleep = time.sleep
_random_uniform = random.uniform


class OtlpGrpcError(RuntimeError):
    """OTLP/gRPC 导出失败（已脱敏，不携带请求头/凭据）。"""


class OtlpGrpcUnavailableError(OtlpGrpcError):
    """缺少可选 gRPC/OTLP proto 依赖。"""


@dataclass(frozen=True)
class _SignalSpec:
    label: str
    request_module: str
    request_class: str
    stub_module: str
    stub_class: str
    method: str = "Export"


_SIGNAL_SPECS: dict[str, _SignalSpec] = {
    "traces": _SignalSpec(
        label="traces",
        request_module="opentelemetry.proto.collector.trace.v1.trace_service_pb2",
        request_class="ExportTraceServiceRequest",
        stub_module="opentelemetry.proto.collector.trace.v1.trace_service_pb2_grpc",
        stub_class="TraceServiceStub",
    ),
    "metrics": _SignalSpec(
        label="metrics",
        request_module="opentelemetry.proto.collector.metrics.v1.metrics_service_pb2",
        request_class="ExportMetricsServiceRequest",
        stub_module="opentelemetry.proto.collector.metrics.v1.metrics_service_pb2_grpc",
        stub_class="MetricsServiceStub",
    ),
    "logs": _SignalSpec(
        label="logs",
        request_module="opentelemetry.proto.collector.logs.v1.logs_service_pb2",
        request_class="ExportLogsServiceRequest",
        stub_module="opentelemetry.proto.collector.logs.v1.logs_service_pb2_grpc",
        stub_class="LogsServiceStub",
    ),
}
_SIGNAL_ALIASES = {
    "trace": "traces",
    "traces": "traces",
    "metric": "metrics",
    "metrics": "metrics",
    "log": "logs",
    "logs": "logs",
}


def _sanitize_text(value: Any, *, limit: int = 300) -> str:
    try:
        text = value if isinstance(value, str) else str(value)
    except Exception:
        text = "<unprintable>"
    text = _URL_USERINFO_PATTERN.sub(r"\1***\3", text)
    text = _BEARER_PATTERN.sub(r"\1***", text)
    text = _JWT_PATTERN.sub("***", text)
    text = _QUERY_SECRET_PATTERN.sub(r"\1***", text)
    text = _SECRET_ASSIGN_PATTERN.sub(r"\1\2***", text)
    if len(text) > limit:
        return text[:limit] + "...[truncated]"
    return text


def _truthy(value: Any, default: bool = False) -> bool:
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


def parse_insecure(value: Any = None, default: bool = DEFAULT_OTLP_GRPC_INSECURE) -> bool:
    """解析 insecure 开关（默认 true，适合本机/实验室明文 collector）。"""
    return _truthy(value, default)


def parse_timeout(value: Any, default: float = DEFAULT_OTLP_GRPC_TIMEOUT) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed) or parsed <= 0:
        return default
    return max(MIN_OTLP_GRPC_TIMEOUT, min(parsed, MAX_OTLP_GRPC_TIMEOUT))


def parse_tls_mode(value: Any, default: str = DEFAULT_OTLP_GRPC_TLS_MODE) -> str:
    """解析 TLS 模式：``auto``/``on``/``off``（兼容 true/false/1/0 等写法）。"""
    if value is None:
        return default
    text = str(value).strip().lower()
    if not text:
        return default
    if text in {"on", "true", "1", "yes", "require", "tls"}:
        return "on"
    if text in {"off", "false", "0", "no", "insecure", "plaintext"}:
        return "off"
    if text == "auto":
        return "auto"
    return default


def parse_max_message_bytes(
    value: Any, default: int = DEFAULT_OTLP_GRPC_MAX_MESSAGE_BYTES
) -> int:
    try:
        parsed = int(float(str(value).strip()))
    except (TypeError, ValueError):
        return default
    if parsed <= 0:
        return default
    return max(
        MIN_OTLP_GRPC_MAX_MESSAGE_BYTES,
        min(parsed, MAX_OTLP_GRPC_MAX_MESSAGE_BYTES),
    )


def parse_keepalive_seconds(value: Any, default: float = 0.0) -> float:
    try:
        text = str(value).strip() if value is not None else ""
        if not text:
            return default
        parsed = float(text)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed) or parsed <= 0:
        return 0.0
    return min(parsed, MAX_OTLP_GRPC_KEEPALIVE_SECONDS)


def parse_retries(value: Any, default: int = DEFAULT_OTLP_GRPC_RETRIES) -> int:
    try:
        text = str(value).strip() if value is not None else ""
        if not text:
            return default
        parsed = int(text)
    except (TypeError, ValueError):
        return default
    if parsed < 0:
        return 0
    return min(parsed, MAX_OTLP_GRPC_RETRIES)


def parse_retry_deadline_seconds(
    value: Any, default: float = DEFAULT_OTLP_GRPC_RETRY_DEADLINE_SECONDS
) -> float:
    try:
        text = str(value).strip() if value is not None else ""
        if not text:
            return default
        parsed = float(text)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed) or parsed <= 0:
        return default
    return max(
        MIN_OTLP_GRPC_RETRY_DEADLINE_SECONDS,
        min(parsed, MAX_OTLP_GRPC_RETRY_DEADLINE_SECONDS),
    )


def parse_retry_jitter(
    value: Any, default: bool = DEFAULT_OTLP_GRPC_RETRY_JITTER
) -> bool:
    return _truthy(value, default)


def parse_partial_split_depth(
    value: Any, default: int = DEFAULT_OTLP_GRPC_PARTIAL_SPLIT_DEPTH
) -> int:
    try:
        text = str(value).strip() if value is not None else ""
        if not text:
            return default
        parsed = int(text)
    except (TypeError, ValueError):
        return default
    if parsed <= 0:
        return 0
    return min(parsed, MAX_OTLP_GRPC_PARTIAL_SPLIT_DEPTH)


def parse_tls_reload_seconds(
    value: Any, default: float = DEFAULT_OTLP_GRPC_TLS_RELOAD_SECONDS
) -> float:
    try:
        text = str(value).strip() if value is not None else ""
        if not text:
            return default
        parsed = float(text)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed) or parsed < 0:
        return default
    return min(parsed, MAX_OTLP_GRPC_TLS_RELOAD_SECONDS)


def _validate_server_name_override(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if any(ord(char) < 32 or ord(char) == 127 for char in text):
        raise OtlpGrpcError("invalid OTLP gRPC server name override")
    return text


def build_channel_options(
    *,
    server_name_override: Any = "",
    max_message_bytes: int = DEFAULT_OTLP_GRPC_MAX_MESSAGE_BYTES,
    keepalive_seconds: float = 0.0,
) -> tuple[tuple[str, Any], ...]:
    """构造 gRPC channel options（消息上限/服务名覆盖/keepalive）。"""
    max_bytes = parse_max_message_bytes(max_message_bytes)
    options: list[tuple[str, Any]] = [
        ("grpc.max_receive_message_length", max_bytes),
        ("grpc.max_send_message_length", max_bytes),
    ]
    override = _validate_server_name_override(server_name_override)
    if override:
        options.append(("grpc.ssl_target_name_override", override))
    keepalive = parse_keepalive_seconds(keepalive_seconds)
    if keepalive > 0:
        keepalive_ms = max(1000, int(keepalive * 1000))
        options.extend(
            [
                ("grpc.keepalive_time_ms", keepalive_ms),
                ("grpc.keepalive_timeout_ms", min(10000, keepalive_ms)),
                ("grpc.keepalive_permit_without_calls", 1),
            ]
        )
    return tuple(options)


def _read_tls_file(path: Any, label: str) -> bytes | None:
    if path is None:
        return None
    text = str(path).strip()
    if not text:
        return None
    try:
        with open(text, "rb") as handle:
            data = handle.read()
    except OSError as exc:
        raise OtlpGrpcError(
            f"OTLP gRPC {label} file is not readable ({type(exc).__name__})"
        ) from exc
    if not data:
        raise OtlpGrpcError(f"OTLP gRPC {label} file is empty")
    return data


def build_channel_credentials(
    grpc_module: Any,
    *,
    ca_file: Any = None,
    cert_file: Any = None,
    key_file: Any = None,
) -> Any:
    """构造 TLS/mTLS channel credentials（不泄露文件内容/路径）。

    - 无自定义材料：``grpc.ssl_channel_credentials()``（系统 CA）；
    - 仅 CA：``root_certificates=ca``；
    - mTLS：cert/key 必须成对，映射为 ``certificate_chain``/``private_key``。
    """
    ca_path = str(ca_file or "").strip()
    cert_path = str(cert_file or "").strip()
    key_path = str(key_file or "").strip()
    if bool(cert_path) != bool(key_path):
        raise OtlpGrpcError(
            "OTLP gRPC client certificate and key must be configured together"
        )
    ca_bytes = _read_tls_file(ca_path, "CA")
    cert_bytes = _read_tls_file(cert_path, "client certificate")
    key_bytes = _read_tls_file(key_path, "client key")
    kwargs: dict[str, Any] = {}
    if ca_bytes is not None:
        kwargs["root_certificates"] = ca_bytes
    if cert_bytes is not None and key_bytes is not None:
        kwargs["private_key"] = key_bytes
        kwargs["certificate_chain"] = cert_bytes
    try:
        if kwargs:
            return grpc_module.ssl_channel_credentials(**kwargs)
        return grpc_module.ssl_channel_credentials()
    except OtlpGrpcError:
        raise
    except Exception as exc:
        raise OtlpGrpcError(
            "invalid OTLP gRPC TLS credentials "
            f"({_sanitize_text(type(exc).__name__, limit=80)})"
        ) from exc


def normalize_protocol(value: Any) -> str:
    """规范化 OTLP 传输协议：仅 ``grpc`` 或 ``http``（默认 http）。"""
    text = str(value or "").strip().lower()
    if text in {"grpc", "grpcs"}:
        return "grpc"
    return "http"


def resolve_otlp_protocol(raw_protocol: Any, grpc_endpoint: Any = "") -> str:
    """根据环境变量值解析协议；未显式设置协议但设置了 gRPC endpoint 时选 grpc。"""
    text = str(raw_protocol or "").strip().lower()
    if text in {"grpc", "grpcs"}:
        return "grpc"
    if text in {"http", "https"}:
        return "http"
    if text:
        return "http"
    return "grpc" if str(grpc_endpoint or "").strip() else "http"


def normalize_grpc_endpoint(endpoint: str) -> str:
    """把 gRPC endpoint 归一化为 ``host:port`` target（默认端口 4317）。

    接受 ``http://host:port`` / ``https://host:port`` / ``host:port`` / ``host``；
    拒绝 userinfo、路径、query、fragment、非法端口或不支持 scheme。
    """
    raw = str(endpoint or "").strip()
    if not raw:
        raw = DEFAULT_OTLP_GRPC_ENDPOINT
    if "://" in raw:
        parts = urllib.parse.urlsplit(raw)
        if parts.scheme.lower() not in {"http", "https"}:
            raise ValueError("unsupported OTLP gRPC endpoint scheme")
        if parts.username is not None or parts.password is not None:
            raise ValueError("OTLP gRPC endpoint must not include credentials")
        if parts.path not in {"", "/"} or parts.query or parts.fragment:
            raise ValueError("OTLP gRPC endpoint must not include path/query/fragment")
        host = parts.hostname
        try:
            port = parts.port
        except ValueError as exc:
            raise ValueError("invalid OTLP gRPC endpoint port") from exc
    else:
        if any(char in raw for char in "/?#"):
            raise ValueError("OTLP gRPC endpoint must not include path/query/fragment")
        parsed = urllib.parse.urlsplit("//" + raw)
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("OTLP gRPC endpoint must not include credentials")
        host = parsed.hostname
        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("invalid OTLP gRPC endpoint port") from exc
    if not host:
        raise ValueError("OTLP gRPC endpoint missing host")
    if port is None:
        port = DEFAULT_OTLP_GRPC_PORT
    if not (1 <= int(port) <= 65535):
        raise ValueError("invalid OTLP gRPC endpoint port")
    host = str(host).strip()
    if not host:
        raise ValueError("OTLP gRPC endpoint missing host")
    if ":" in host:
        return f"[{host}]:{int(port)}"
    return f"{host}:{int(port)}"


def is_valid_grpc_endpoint(endpoint: str) -> bool:
    try:
        normalize_grpc_endpoint(endpoint)
        return True
    except (TypeError, ValueError):
        return False


def safe_grpc_endpoint(endpoint: str) -> str:
    """返回可写入统计/日志的脱敏 endpoint（非法时返回空字符串）。"""
    try:
        normalized = normalize_grpc_endpoint(endpoint)
    except (TypeError, ValueError):
        return ""
    return _sanitize_text(normalized, limit=512)


def _coerce_binary_metadata_value(key: str, raw_value: Any) -> bytes:
    if isinstance(raw_value, bytes):
        return raw_value
    if isinstance(raw_value, (bytearray, memoryview)):
        return bytes(raw_value)
    text = str(raw_value).replace("\r", "").replace("\n", "").strip()
    compact = "".join(text.split())
    try:
        return base64.b64decode(compact, validate=True)
    except Exception as exc:
        raise OtlpGrpcError(
            f"invalid base64 value for binary gRPC metadata key: {_sanitize_text(key, limit=64)}"
        ) from exc


def coerce_headers(raw: Any) -> tuple[tuple[str, str | bytes], ...]:
    """规范化 gRPC metadata：支持 dict/JSON/key=value 字符串或 (key, value) 序列。

    key 以 ``-bin`` 结尾时值为原始 bytes：bytes 原样保留，字符串按 base64 严格解码；
    非法 base64 抛 ``OtlpGrpcError``（仅含 key，不含值）。其余 key 值保持字符串。
    """
    if raw is None:
        return ()
    if isinstance(raw, (list, tuple)) and all(
        isinstance(item, (list, tuple)) and len(item) == 2 for item in raw
    ):
        deduped: dict[str, tuple[str, str | bytes]] = {}
        for raw_key, raw_value in raw:
            key = str(raw_key).replace("\r", "").replace("\n", "").strip().lower()
            if not key:
                continue
            if key.endswith("-bin"):
                value: str | bytes = _coerce_binary_metadata_value(key, raw_value)
            elif isinstance(raw_value, bytes):
                value = raw_value.decode("utf-8", "replace").replace("\r", "").replace("\n", "").strip()
            else:
                value = str(raw_value).replace("\r", "").replace("\n", "").strip()
            deduped[key] = (key, value)
        return tuple(deduped.values())
    try:
        deduped = {}
        if isinstance(raw, dict):
            items = list(raw.items())
        else:
            text = str(raw).strip()
            if not text:
                return ()
            if text.startswith("{"):
                parsed = json.loads(text)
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
            # gRPC metadata keys 必须为小写 ASCII；值仅去除换行。
            key = str(raw_key).replace("\r", "").replace("\n", "").strip().lower()
            if not key:
                continue
            if key.endswith("-bin"):
                value = _coerce_binary_metadata_value(key, raw_value)
            else:
                value = str(raw_value).replace("\r", "").replace("\n", "").strip()
            deduped[key] = (key, value)
        return tuple(deduped.values())
    except OtlpGrpcError:
        raise
    except Exception:
        return ()


def last_export_result() -> dict[str, Any] | None:
    """返回模块级最近一次导出结果副本（含 partial_success 诊断，不含 header 值）。"""
    with _LAST_RESULT_LOCK:
        return dict(_LAST_RESULT) if _LAST_RESULT is not None else None


def inspect_export_response(signal: Any, response: Any) -> dict[str, Any]:
    """提取 Export*ServiceResponse 的 partial_success 诊断并脱敏。"""
    key = str(signal or "").strip().lower()
    normalized = _SIGNAL_ALIASES.get(key, key)
    partial = getattr(response, "partial_success", None)
    rejected_count = 0
    partial_error: str | None = None
    if partial is not None:
        field_name = _SIGNAL_PARTIAL_FIELDS.get(normalized, "rejected_spans")
        try:
            rejected_count = max(0, int(getattr(partial, field_name, 0) or 0))
        except (TypeError, ValueError):
            rejected_count = 0
        raw_error = getattr(partial, "error_message", "") or ""
        if raw_error:
            partial_error = _sanitize_text(raw_error, limit=300)
    return {
        "partial_success": bool(rejected_count > 0 or partial_error),
        "rejected_count": rejected_count,
        "partial_error": partial_error,
    }


def _normalize_compression(value: Any) -> str:
    text = str(value or "").strip().lower()
    return "gzip" if text == "gzip" else ""


def _import_module(name: str) -> Any:
    return importlib.import_module(name)


def _load_signal_backend(signal: Any) -> tuple[Any, Any, Any, Any, _SignalSpec]:
    key = str(signal or "").strip().lower()
    normalized = _SIGNAL_ALIASES.get(key)
    if normalized is None:
        raise OtlpGrpcError(f"unsupported OTLP signal: {_sanitize_text(key, limit=64)}")
    spec = _SIGNAL_SPECS[normalized]
    try:
        grpc_module = _import_module("grpc")
        json_format = _import_module("google.protobuf.json_format")
        request_module = _import_module(spec.request_module)
        stub_module = _import_module(spec.stub_module)
        request_cls = getattr(request_module, spec.request_class)
        stub_cls = getattr(stub_module, spec.stub_class)
    except (ImportError, ModuleNotFoundError) as exc:
        raise OtlpGrpcUnavailableError(
            "OTLP gRPC export requires optional packages: grpcio, protobuf, opentelemetry-proto"
        ) from exc
    except AttributeError as exc:
        raise OtlpGrpcUnavailableError(
            "OTLP gRPC proto modules are incomplete (missing request/stub class)"
        ) from exc
    return grpc_module, json_format, request_cls, stub_cls, spec


def is_otlp_grpc_available() -> bool:
    """检查可选 gRPC/OTLP proto 依赖是否可导入（不泄露底层错误）。"""
    try:
        for signal in ("traces", "metrics", "logs"):
            _load_signal_backend(signal)
        return True
    except Exception:
        return False


def _hex_id_to_base64(value: Any, expected_length: int) -> Any:
    """OTLP JSON 的 trace/span id 为 hex；protobuf ParseDict 的 bytes 字段要 base64。"""
    if not isinstance(value, str):
        return value
    text = value.strip()
    if len(text) != expected_length or not _HEX_PATTERN.fullmatch(text):
        return value
    return base64.b64encode(bytes.fromhex(text)).decode("ascii")


def _rewrite_hex_ids(node: Any) -> Any:
    if isinstance(node, dict):
        for key, value in node.items():
            expected = _HEX_ID_LENGTHS.get(key)
            if expected is not None and isinstance(value, str):
                node[key] = _hex_id_to_base64(value, expected)
            elif isinstance(value, (dict, list)):
                _rewrite_hex_ids(value)
    elif isinstance(node, list):
        for item in node:
            if isinstance(item, (dict, list)):
                _rewrite_hex_ids(item)
    return node


def payload_to_protobuf(signal: Any, payload: Any) -> Any:
    """把 OTLP JSON payload dict 转为对应 Export*ServiceRequest protobuf。"""
    _grpc_module, json_format, request_cls, _stub_cls, spec = _load_signal_backend(
        signal
    )
    if not isinstance(payload, Mapping):
        raise OtlpGrpcError(f"invalid OTLP {spec.label} JSON payload: expected object")
    try:
        request = request_cls()
        # OTLP/JSON 规范 traceId/spanId 为 hex，而 protobuf JSON bytes 是 base64；
        # ParseDict 前在深拷贝上转换，绝不修改调用方 payload。
        converted = _rewrite_hex_ids(copy.deepcopy(dict(payload)))
        return json_format.ParseDict(converted, request)
    except Exception as exc:
        detail = _sanitize_text(f"{type(exc).__name__}: {exc}", limit=240)
        raise OtlpGrpcError(f"invalid OTLP {spec.label} JSON payload: {detail}") from exc


def _is_unavailable_error(grpc_module: Any, exc: Exception) -> bool:
    try:
        code_method = getattr(exc, "code", None)
        code = code_method() if callable(code_method) else None
        return code == grpc_module.StatusCode.UNAVAILABLE
    except Exception:
        return False


class _GrpcCallFailure(Exception):
    """内部异常：保留脱敏后的失败详情与原始异常（不直接暴露给调用方）。"""

    def __init__(self, cause: Exception, detail: str) -> None:
        super().__init__(detail)
        self.cause = cause
        self.detail = detail


@dataclass
class _ExportContext:
    attempts: int = 0
    split_requests: int = 0


def _iter_signal_item_lists(signal: str, request: Any):
    """按 traversal 顺序产出请求中的叶子记录列表（spans/log_records/data_points）。"""
    if signal == "traces":
        for resource in request.resource_spans:
            for scope in resource.scope_spans:
                yield scope.spans
    elif signal == "logs":
        for resource in request.resource_logs:
            for scope in resource.scope_logs:
                yield scope.log_records
    elif signal == "metrics":
        for resource in request.resource_metrics:
            for scope in resource.scope_metrics:
                for metric in scope.metrics:
                    data_field = metric.WhichOneof("data")
                    if data_field:
                        yield getattr(metric, data_field).data_points
    else:
        raise OtlpGrpcError(f"unsupported OTLP signal: {_sanitize_text(signal, limit=64)}")


def _count_signal_items(signal: str, request: Any) -> int:
    return sum(len(items) for items in _iter_signal_item_lists(signal, request))


def _prune_signal_request(signal: str, request: Any) -> None:
    """移除拆分后变空的 metrics/scopes/resources，保留所有有效元数据。"""
    if signal == "traces":
        for resource in request.resource_spans:
            scopes = resource.scope_spans
            for idx in range(len(scopes) - 1, -1, -1):
                if not len(scopes[idx].spans):
                    del scopes[idx]
        resources = request.resource_spans
        for idx in range(len(resources) - 1, -1, -1):
            if not len(resources[idx].scope_spans):
                del resources[idx]
        return
    if signal == "logs":
        for resource in request.resource_logs:
            scopes = resource.scope_logs
            for idx in range(len(scopes) - 1, -1, -1):
                if not len(scopes[idx].log_records):
                    del scopes[idx]
        resources = request.resource_logs
        for idx in range(len(resources) - 1, -1, -1):
            if not len(resources[idx].scope_logs):
                del resources[idx]
        return
    # metrics: metric descriptor / aggregation metadata 保留，仅裁剪空 data_points。
    for resource in request.resource_metrics:
        scopes = resource.scope_metrics
        for scope_idx in range(len(scopes) - 1, -1, -1):
            scope = scopes[scope_idx]
            metrics = scope.metrics
            for metric_idx in range(len(metrics) - 1, -1, -1):
                metric = metrics[metric_idx]
                data_field = metric.WhichOneof("data")
                if not data_field or not len(getattr(metric, data_field).data_points):
                    del metrics[metric_idx]
            if not len(metrics):
                del scopes[scope_idx]
    resources = request.resource_metrics
    for idx in range(len(resources) - 1, -1, -1):
        if not len(resources[idx].scope_metrics):
            del resources[idx]


def _split_signal_request(
    signal: str, request: Any
) -> tuple[Any, Any, int, int] | None:
    """把请求按叶子记录（span/log/dataPoint）均分为两个 protobuf 请求。

    只对叶子记录列表做前后半分配；资源/scope/metric 描述符与直方图 dataPoint
    自带的 count/sum/bucketCounts/explicitBounds 原样保留，不修改/合并数据点。
    """
    first = type(request)()
    first.CopyFrom(request)
    second = type(request)()
    second.CopyFrom(request)
    first_lists = list(_iter_signal_item_lists(signal, first))
    second_lists = list(_iter_signal_item_lists(signal, second))
    total = sum(len(items) for items in first_lists)
    if total < 2:
        return None
    first_count = (total + 1) // 2
    seen = 0
    for items_first, items_second in zip(first_lists, second_lists):
        count = len(items_first)
        keep_first = max(0, min(count, first_count - seen))
        if keep_first == 0:
            del items_first[:]
        elif keep_first < count:
            del items_first[keep_first:]
            del items_second[:keep_first]
        else:
            del items_second[:count]
        seen += count
    _prune_signal_request(signal, first)
    _prune_signal_request(signal, second)
    return first, second, first_count, total - first_count


class OtlpGrpcExporter:
    """可复用同步 gRPC channel 的 OTLP 导出器（线程安全，缺依赖时懒报错）。"""

    def __init__(
        self,
        endpoint: str = DEFAULT_OTLP_GRPC_ENDPOINT,
        *,
        insecure: bool | None = None,
        timeout: float = DEFAULT_OTLP_GRPC_TIMEOUT,
        headers: Any = None,
        compression: Any = None,
        tls_mode: Any = None,
        ca_file: Any = None,
        cert_file: Any = None,
        key_file: Any = None,
        server_name_override: Any = None,
        max_message_bytes: Any = None,
        keepalive_seconds: Any = None,
        retries: Any = None,
        retry_deadline_seconds: Any = None,
        retry_jitter: Any = None,
        partial_split_depth: Any = None,
        tls_reload_seconds: Any = None,
    ) -> None:
        try:
            self._endpoint = normalize_grpc_endpoint(endpoint)
        except (TypeError, ValueError) as exc:
            raise OtlpGrpcError("invalid OTLP gRPC endpoint") from exc
        if insecure is None:
            insecure = parse_insecure(
                os.getenv("IPPBX_OTLP_GRPC_INSECURE", ""),
                DEFAULT_OTLP_GRPC_INSECURE,
            )
        if tls_mode is None:
            tls_mode = os.getenv(
                "IPPBX_OTLP_GRPC_TLS", ""
            ) or DEFAULT_OTLP_GRPC_TLS_MODE
        if ca_file is None:
            ca_file = os.getenv("IPPBX_OTLP_GRPC_CA_FILE", "")
        if cert_file is None:
            cert_file = os.getenv("IPPBX_OTLP_GRPC_CERT_FILE", "")
        if key_file is None:
            key_file = os.getenv("IPPBX_OTLP_GRPC_KEY_FILE", "")
        if server_name_override is None:
            server_name_override = os.getenv(
                "IPPBX_OTLP_GRPC_SERVER_NAME_OVERRIDE", ""
            )
        if max_message_bytes is None:
            max_message_bytes = os.getenv(
                "IPPBX_OTLP_GRPC_MAX_MESSAGE_BYTES", ""
            )
        if keepalive_seconds is None:
            keepalive_seconds = os.getenv(
                "IPPBX_OTLP_GRPC_KEEPALIVE_SECONDS", ""
            )
        if retries is None:
            retries = os.getenv("IPPBX_OTLP_GRPC_RETRIES", "")
        if retry_deadline_seconds is None:
            retry_deadline_seconds = os.getenv(
                "IPPBX_OTLP_GRPC_RETRY_DEADLINE_SECONDS", ""
            )
        if retry_jitter is None:
            retry_jitter = os.getenv("IPPBX_OTLP_GRPC_RETRY_JITTER", "")
        if partial_split_depth is None:
            partial_split_depth = os.getenv(
                "IPPBX_OTLP_GRPC_PARTIAL_SPLIT_DEPTH", ""
            )
        if tls_reload_seconds is None:
            tls_reload_seconds = os.getenv(
                "IPPBX_OTLP_GRPC_TLS_RELOAD_SECONDS", ""
            )
        self._tls_mode = parse_tls_mode(tls_mode)
        self._ca_file = str(ca_file or "").strip()
        self._cert_file = str(cert_file or "").strip()
        self._key_file = str(key_file or "").strip()
        if bool(self._cert_file) != bool(self._key_file):
            raise OtlpGrpcError(
                "OTLP gRPC client certificate and key must be configured together"
            )
        has_tls_material = bool(
            self._ca_file or self._cert_file or self._key_file
        )
        if self._tls_mode == "on":
            self._insecure = False
        elif self._tls_mode == "off":
            self._insecure = True
        else:
            self._insecure = False if has_tls_material else bool(insecure)
        self._timeout = parse_timeout(timeout)
        self._headers = coerce_headers(headers)
        self._compression = _normalize_compression(compression)
        self._server_name_override = _validate_server_name_override(
            server_name_override
        )
        self._max_message_bytes = parse_max_message_bytes(max_message_bytes)
        self._keepalive_seconds = parse_keepalive_seconds(keepalive_seconds)
        self._retries = parse_retries(retries)
        self._retry_deadline_seconds = parse_retry_deadline_seconds(
            retry_deadline_seconds
        )
        self._retry_jitter = parse_retry_jitter(retry_jitter)
        self._partial_split_depth = parse_partial_split_depth(partial_split_depth)
        self._tls_reload_seconds = parse_tls_reload_seconds(tls_reload_seconds)
        self._tls_paths = tuple(
            (role, path)
            for role, path in (
                ("ca", self._ca_file),
                ("cert", self._cert_file),
                ("key", self._key_file),
            )
            if path
        )
        self._channel: Any = None
        self._channel_fingerprint: tuple[Any, ...] | None = None
        self._last_tls_check_monotonic: float | None = None
        self._lock = threading.Lock()
        self._result_lock = threading.Lock()
        self._last_result: dict[str, Any] | None = None
        self._exports = 0
        self._partial_successes = 0
        self._last_partial_warn_monotonic: float | None = None
        self._tls_reloads = 0
        self._tls_reload_failures = 0
        self._last_tls_reload_warn_monotonic: float | None = None

    @property
    def endpoint(self) -> str:
        return self._endpoint

    @property
    def insecure(self) -> bool:
        return self._insecure

    @property
    def tls_mode(self) -> str:
        return self._tls_mode

    @property
    def timeout(self) -> float:
        return self._timeout

    @property
    def retries(self) -> int:
        return self._retries

    @property
    def retry_deadline_seconds(self) -> float:
        return self._retry_deadline_seconds

    @property
    def retry_jitter(self) -> bool:
        return self._retry_jitter

    @property
    def partial_split_depth(self) -> int:
        return self._partial_split_depth

    @property
    def tls_reload_seconds(self) -> float:
        return self._tls_reload_seconds

    @property
    def header_names(self) -> list[str]:
        return [key for key, _ in self._headers]

    @property
    def last_result(self) -> dict[str, Any] | None:
        with self._result_lock:
            return dict(self._last_result) if self._last_result is not None else None

    @property
    def stats(self) -> dict[str, Any]:
        with self._result_lock:
            result = dict(self._last_result) if self._last_result is not None else {}
            return {
                "exports": self._exports,
                "partial_successes": self._partial_successes,
                "partial_success": bool(result.get("partial_success", False)),
                "rejected_count": int(result.get("rejected_count", 0)),
                "partial_error": result.get("partial_error"),
                "attempts": int(result.get("attempts", 0)),
                "signal": result.get("signal"),
                "split_requests": int(result.get("split_requests", 0)),
                "split_recovered": bool(result.get("split_recovered", False)),
                "tls_reloads": self._tls_reloads,
                "tls_reload_failures": self._tls_reload_failures,
                "last_result": dict(self._last_result)
                if self._last_result is not None
                else None,
            }

    @property
    def partial_success(self) -> bool:
        return bool(self.stats["partial_success"])

    @property
    def rejected_count(self) -> int:
        return int(self.stats["rejected_count"])

    @property
    def partial_error(self) -> str | None:
        return self.stats["partial_error"]

    def _set_last_result(self, result: dict[str, Any]) -> None:
        with self._result_lock:
            self._last_result = dict(result)
            if result.get("ok"):
                self._exports += 1

    def _handle_partial_success(self, signal: str, info: dict[str, Any]) -> None:
        if not info.get("partial_success"):
            return
        now = _monotonic()
        should_log = False
        with self._result_lock:
            self._partial_successes += 1
            if (
                self._last_partial_warn_monotonic is None
                or now - self._last_partial_warn_monotonic
                >= DEFAULT_PARTIAL_SUCCESS_WARN_INTERVAL
            ):
                self._last_partial_warn_monotonic = now
                should_log = True
        if should_log:
            logger.warning(
                "OTLP gRPC %s partial success: rejected=%s error=%s",
                signal,
                info.get("rejected_count", 0),
                info.get("partial_error") or "none",
            )

    def _tls_hot_reload_enabled(self) -> bool:
        return (not self._insecure) and bool(self._tls_paths)

    def _tls_fingerprint(self) -> tuple[Any, ...]:
        entries: list[tuple[Any, ...]] = []
        for role, path in self._tls_paths:
            try:
                stat_result = os.stat(path)
            except OSError:
                entries.append((role, path, None, None))
            else:
                entries.append(
                    (role, path, stat_result.st_mtime_ns, stat_result.st_size)
                )
        return tuple(entries)

    def _record_tls_reload_failure(self, exc: Exception) -> None:
        if isinstance(exc, OtlpGrpcError):
            detail = _sanitize_text(str(exc), limit=200)
        else:
            detail = type(exc).__name__
        now = _monotonic()
        should_log = False
        with self._result_lock:
            self._tls_reload_failures += 1
            if (
                self._last_tls_reload_warn_monotonic is None
                or now - self._last_tls_reload_warn_monotonic
                >= _TLS_RELOAD_WARN_INTERVAL
            ):
                self._last_tls_reload_warn_monotonic = now
                should_log = True
        if should_log:
            logger.warning(
                "OTLP gRPC TLS credentials reload failed; keeping existing channel: %s",
                detail,
            )

    def _create_channel(self, grpc_module: Any) -> Any:
        options = build_channel_options(
            server_name_override=self._server_name_override,
            max_message_bytes=self._max_message_bytes,
            keepalive_seconds=self._keepalive_seconds,
        )
        if self._insecure:
            return grpc_module.insecure_channel(self._endpoint, options=options)
        credentials = build_channel_credentials(
            grpc_module,
            ca_file=self._ca_file,
            cert_file=self._cert_file,
            key_file=self._key_file,
        )
        return grpc_module.secure_channel(self._endpoint, credentials, options=options)

    def _ensure_channel(self, grpc_module: Any) -> Any:
        old_to_close: Any = None
        with self._lock:
            if self._channel is None:
                candidate_fp = (
                    self._tls_fingerprint() if self._tls_hot_reload_enabled() else None
                )
                channel = self._create_channel(grpc_module)
                self._channel = channel
                self._channel_fingerprint = candidate_fp
                self._last_tls_check_monotonic = _monotonic()
                return channel
            if self._tls_hot_reload_enabled():
                now = _monotonic()
                last = self._last_tls_check_monotonic
                due = last is None or now < last or (
                    now - last
                ) >= self._tls_reload_seconds
                if due:
                    self._last_tls_check_monotonic = now
                    candidate_fp = self._tls_fingerprint()
                    if candidate_fp != self._channel_fingerprint:
                        try:
                            new_channel = self._create_channel(grpc_module)
                        except Exception as exc:
                            self._record_tls_reload_failure(exc)
                        else:
                            old_to_close = self._channel
                            self._channel = new_channel
                            self._channel_fingerprint = candidate_fp
                            with self._result_lock:
                                self._tls_reloads += 1
            channel = self._channel
        if old_to_close is not None:
            try:
                old_to_close.close()
            except Exception:
                pass
        return channel

    def _retry_delay(self, retry_number: int) -> float:
        base = min(
            MAX_OTLP_GRPC_RETRY_BACKOFF_SECONDS,
            DEFAULT_OTLP_GRPC_RETRY_BACKOFF_SECONDS * (2 ** (retry_number - 1)),
        )
        if self._retry_jitter:
            base *= _random_uniform(0.5, 1.0)
        return max(0.0, min(base, MAX_OTLP_GRPC_RETRY_BACKOFF_SECONDS))

    def _send_call(
        self,
        stub: Any,
        spec: _SignalSpec,
        grpc_module: Any,
        request: Any,
        ctx: _ExportContext,
        deadline_at: float | None,
    ) -> Any:
        call = getattr(stub, spec.method)
        base_kwargs: dict[str, Any] = {}
        if self._headers:
            base_kwargs["metadata"] = self._headers
        if self._compression == "gzip":
            base_kwargs["compression"] = grpc_module.Compression.Gzip
        local_attempts = 0
        while True:
            local_attempts += 1
            ctx.attempts += 1
            call_timeout = self._timeout
            if deadline_at is not None:
                remaining = deadline_at - _monotonic()
                if remaining <= 0:
                    cause = TimeoutError("OTLP gRPC retry deadline exceeded")
                    raise _GrpcCallFailure(cause, str(cause))
                call_timeout = max(0.001, min(call_timeout, remaining))
            call_kwargs = dict(base_kwargs)
            call_kwargs["timeout"] = call_timeout
            try:
                return call(request, **call_kwargs)
            except Exception as exc:
                if local_attempts <= self._retries and _is_unavailable_error(
                    grpc_module, exc
                ):
                    delay = self._retry_delay(local_attempts)
                    if deadline_at is not None:
                        remaining = deadline_at - _monotonic()
                        if remaining <= 0 or delay >= remaining:
                            detail = _sanitize_text(
                                f"{type(exc).__name__}: {exc}", limit=240
                            )
                            raise _GrpcCallFailure(exc, detail) from exc
                    if delay > 0:
                        _sleep(delay)
                    if deadline_at is not None and deadline_at - _monotonic() <= 0:
                        detail = _sanitize_text(
                            f"{type(exc).__name__}: {exc}", limit=240
                        )
                        raise _GrpcCallFailure(exc, detail) from exc
                    continue
                detail = _sanitize_text(f"{type(exc).__name__}: {exc}", limit=240)
                raise _GrpcCallFailure(exc, detail) from exc

    def _write_partial_response(
        self,
        signal: str,
        response: Any,
        rejected_count: int,
        error_message: str,
    ) -> None:
        partial = getattr(response, "partial_success", None)
        if partial is None:
            return
        field_name = _SIGNAL_PARTIAL_FIELDS.get(signal, "rejected_spans")
        try:
            setattr(partial, field_name, max(0, int(rejected_count)))
            partial.error_message = error_message
        except Exception:
            pass

    def _recurse_partial_export(
        self,
        signal: str,
        stub: Any,
        spec: _SignalSpec,
        grpc_module: Any,
        request: Any,
        item_count: int,
        depth_left: int,
        ctx: _ExportContext,
        deadline_at: float | None,
    ) -> tuple[int, list[str]]:
        response = self._send_call(
            stub, spec, grpc_module, request, ctx, deadline_at
        )
        info = inspect_export_response(spec.label, response)
        rejected = int(info["rejected_count"])
        if rejected <= 0:
            return 0, []
        if depth_left <= 0 or item_count <= 1:
            residual = max(1, min(rejected, max(1, item_count)))
            errors = [info["partial_error"]] if info["partial_error"] else []
            return residual, errors
        split = _split_signal_request(signal, request)
        if split is None:
            residual = max(1, min(rejected, max(1, item_count)))
            errors = [info["partial_error"]] if info["partial_error"] else []
            return residual, errors
        first, second, first_count, second_count = split
        total_rejected = 0
        errors: list[str] = []
        for child, count in ((first, first_count), (second, second_count)):
            ctx.split_requests += 1
            child_rejected, child_errors = self._recurse_partial_export(
                signal,
                stub,
                spec,
                grpc_module,
                child,
                count,
                depth_left - 1,
                ctx,
                deadline_at,
            )
            total_rejected += child_rejected
            errors.extend(child_errors)
        if total_rejected <= 0:
            return 0, []
        if not errors and info["partial_error"]:
            errors.append(info["partial_error"])
        return total_rejected, errors

    def export_payload(self, signal: Any, payload: Any) -> Any:
        """转换并发送一次 OTLP payload；成功返回 Export*ServiceResponse。"""
        grpc_module, _json_format, _request_cls, stub_cls, spec = _load_signal_backend(
            signal
        )
        request = payload_to_protobuf(signal, payload)
        try:
            channel = self._ensure_channel(grpc_module)
        except OtlpGrpcError as exc:
            self._set_last_result(
                {
                    "signal": spec.label,
                    "ok": False,
                    "attempts": 0,
                    "partial_success": False,
                    "rejected_count": 0,
                    "partial_error": None,
                    "error": _sanitize_text(str(exc), limit=240),
                }
            )
            raise
        stub = stub_cls(channel)
        ctx = _ExportContext()
        deadline_at = (
            _monotonic() + self._retry_deadline_seconds
            if self._retries > 0
            else None
        )
        try:
            response = self._send_call(
                stub, spec, grpc_module, request, ctx, deadline_at
            )
            info = inspect_export_response(spec.label, response)
            split_recovered = False
            if self._partial_split_depth > 0 and info["rejected_count"] > 0:
                item_count = _count_signal_items(spec.label, request)
                split = (
                    _split_signal_request(spec.label, request)
                    if item_count > 1
                    else None
                )
                if split is not None:
                    first, second, first_count, second_count = split
                    total_rejected = 0
                    errors: list[str] = []
                    for child, count in (
                        (first, first_count),
                        (second, second_count),
                    ):
                        ctx.split_requests += 1
                        child_rejected, child_errors = self._recurse_partial_export(
                            spec.label,
                            stub,
                            spec,
                            grpc_module,
                            child,
                            count,
                            self._partial_split_depth - 1,
                            ctx,
                            deadline_at,
                        )
                        total_rejected += child_rejected
                        errors.extend(child_errors)
                    combined_error = ""
                    if total_rejected > 0:
                        unique: list[str] = []
                        for item in errors:
                            if item and item not in unique:
                                unique.append(item)
                        if unique:
                            combined_error = _sanitize_text(
                                "; ".join(unique), limit=300
                            )
                        elif info["partial_error"]:
                            combined_error = info["partial_error"]
                    self._write_partial_response(
                        spec.label, response, total_rejected, combined_error
                    )
                    info = inspect_export_response(spec.label, response)
                    split_recovered = bool(
                        ctx.split_requests > 0 and info["rejected_count"] == 0
                    )
            result: dict[str, Any] = {
                "signal": spec.label,
                "ok": True,
                "attempts": ctx.attempts,
                "partial_success": info["partial_success"],
                "rejected_count": info["rejected_count"],
                "partial_error": info["partial_error"],
            }
            if ctx.split_requests > 0:
                result["split_requests"] = ctx.split_requests
                result["split_recovered"] = split_recovered
            self._set_last_result(result)
            self._handle_partial_success(spec.label, info)
            return response
        except _GrpcCallFailure as failure:
            result = {
                "signal": spec.label,
                "ok": False,
                "attempts": ctx.attempts,
                "partial_success": False,
                "rejected_count": 0,
                "partial_error": None,
                "error": failure.detail,
            }
            if ctx.split_requests > 0:
                result["split_requests"] = ctx.split_requests
            self._set_last_result(result)
            raise OtlpGrpcError(
                f"OTLP gRPC {spec.label} export failed: {failure.detail}"
            ) from failure.cause

    def export_json_payload(self, signal: Any, payload: Any) -> Any:
        """``export_payload`` 的别名，语义与模块级函数一致。"""
        return self.export_payload(signal, payload)

    def close(self) -> None:
        with self._lock:
            channel = self._channel
            self._channel = None
        if channel is not None:
            try:
                channel.close()
            except Exception:
                pass

    def __enter__(self) -> "OtlpGrpcExporter":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


def export_json_payload(
    signal: Any,
    payload: Any,
    *,
    endpoint: str | None = None,
    insecure: bool | None = None,
    timeout: float | None = None,
    headers: Any = None,
    compression: Any = None,
    tls_mode: Any = None,
    ca_file: Any = None,
    cert_file: Any = None,
    key_file: Any = None,
    server_name_override: Any = None,
    max_message_bytes: Any = None,
    keepalive_seconds: Any = None,
    retries: Any = None,
    retry_deadline_seconds: Any = None,
    retry_jitter: Any = None,
    partial_split_depth: Any = None,
    tls_reload_seconds: Any = None,
) -> Any:
    """单次导出 OTLP JSON payload（同步；按调用创建并关闭 gRPC channel）。

    未传参数时从环境变量读取 endpoint/insecure/timeout/headers/compression 及
    TLS/mTLS/消息上限/keepalive/retries 配置；缺依赖抛出
    ``OtlpGrpcUnavailableError``，其它错误抛出 ``OtlpGrpcError``。
    """
    if endpoint is None:
        endpoint = (
            os.getenv("IPPBX_OTLP_GRPC_ENDPOINT", "").strip()
            or DEFAULT_OTLP_GRPC_ENDPOINT
        )
    if insecure is None:
        insecure = parse_insecure(
            os.getenv("IPPBX_OTLP_GRPC_INSECURE", ""), DEFAULT_OTLP_GRPC_INSECURE
        )
    if timeout is None:
        timeout = parse_timeout(
            os.getenv("IPPBX_OTLP_EXPORT_TIMEOUT", ""), DEFAULT_OTLP_GRPC_TIMEOUT
        )
    else:
        timeout = parse_timeout(timeout)
    if headers is None:
        headers = os.getenv("IPPBX_OTLP_HEADERS", "")
    if compression is None:
        compression = os.getenv("IPPBX_OTLP_GRPC_COMPRESSION", "")
    if tls_mode is None:
        tls_mode = (
            os.getenv("IPPBX_OTLP_GRPC_TLS", "").strip()
            or DEFAULT_OTLP_GRPC_TLS_MODE
        )
    if ca_file is None:
        ca_file = os.getenv("IPPBX_OTLP_GRPC_CA_FILE", "").strip()
    if cert_file is None:
        cert_file = os.getenv("IPPBX_OTLP_GRPC_CERT_FILE", "").strip()
    if key_file is None:
        key_file = os.getenv("IPPBX_OTLP_GRPC_KEY_FILE", "").strip()
    if server_name_override is None:
        server_name_override = os.getenv(
            "IPPBX_OTLP_GRPC_SERVER_NAME_OVERRIDE", ""
        ).strip()
    if max_message_bytes is None:
        max_message_bytes = os.getenv("IPPBX_OTLP_GRPC_MAX_MESSAGE_BYTES", "")
    if keepalive_seconds is None:
        keepalive_seconds = os.getenv("IPPBX_OTLP_GRPC_KEEPALIVE_SECONDS", "")
    if retries is None:
        retries = os.getenv("IPPBX_OTLP_GRPC_RETRIES", "")
    if retry_deadline_seconds is None:
        retry_deadline_seconds = os.getenv(
            "IPPBX_OTLP_GRPC_RETRY_DEADLINE_SECONDS", ""
        )
    if retry_jitter is None:
        retry_jitter = os.getenv("IPPBX_OTLP_GRPC_RETRY_JITTER", "")
    if partial_split_depth is None:
        partial_split_depth = os.getenv(
            "IPPBX_OTLP_GRPC_PARTIAL_SPLIT_DEPTH", ""
        )
    if tls_reload_seconds is None:
        tls_reload_seconds = os.getenv(
            "IPPBX_OTLP_GRPC_TLS_RELOAD_SECONDS", ""
        )
    global _LAST_RESULT
    exporter = OtlpGrpcExporter(
        endpoint,
        insecure=bool(insecure),
        timeout=timeout,
        headers=headers,
        compression=compression,
        tls_mode=tls_mode,
        ca_file=ca_file,
        cert_file=cert_file,
        key_file=key_file,
        server_name_override=server_name_override,
        max_message_bytes=max_message_bytes,
        keepalive_seconds=keepalive_seconds,
        retries=retries,
        retry_deadline_seconds=retry_deadline_seconds,
        retry_jitter=retry_jitter,
        partial_split_depth=partial_split_depth,
        tls_reload_seconds=tls_reload_seconds,
    )
    try:
        with exporter:
            return exporter.export_payload(signal, payload)
    finally:
        result = exporter.last_result
        if result is not None:
            with _LAST_RESULT_LOCK:
                _LAST_RESULT = result


async def export_json_payload_async(signal: Any, payload: Any, **kwargs: Any) -> Any:
    """异步包装：在线程池中执行同步 gRPC 导出，避免阻塞事件循环。"""
    return await asyncio.to_thread(export_json_payload, signal, payload, **kwargs)


__all__ = [
    "DEFAULT_OTLP_GRPC_ENDPOINT",
    "DEFAULT_OTLP_GRPC_INSECURE",
    "DEFAULT_OTLP_GRPC_MAX_MESSAGE_BYTES",
    "DEFAULT_OTLP_GRPC_PARTIAL_SPLIT_DEPTH",
    "DEFAULT_OTLP_GRPC_PORT",
    "DEFAULT_OTLP_GRPC_RETRIES",
    "DEFAULT_OTLP_GRPC_RETRY_DEADLINE_SECONDS",
    "DEFAULT_OTLP_GRPC_RETRY_JITTER",
    "DEFAULT_OTLP_GRPC_TLS_MODE",
    "DEFAULT_OTLP_GRPC_TLS_RELOAD_SECONDS",
    "DEFAULT_OTLP_GRPC_TIMEOUT",
    "MAX_OTLP_GRPC_PARTIAL_SPLIT_DEPTH",
    "OtlpGrpcError",
    "OtlpGrpcExporter",
    "OtlpGrpcUnavailableError",
    "build_channel_credentials",
    "build_channel_options",
    "coerce_headers",
    "export_json_payload",
    "export_json_payload_async",
    "inspect_export_response",
    "is_otlp_grpc_available",
    "is_valid_grpc_endpoint",
    "last_export_result",
    "normalize_grpc_endpoint",
    "normalize_protocol",
    "parse_insecure",
    "parse_keepalive_seconds",
    "parse_max_message_bytes",
    "parse_partial_split_depth",
    "parse_retries",
    "parse_retry_deadline_seconds",
    "parse_retry_jitter",
    "parse_timeout",
    "parse_tls_mode",
    "parse_tls_reload_seconds",
    "payload_to_protobuf",
    "resolve_otlp_protocol",
    "safe_grpc_endpoint",
]
