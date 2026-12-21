"""进程内可观测性指标（R-07，仅使用标准库）。

设计要点：
- 不依赖任何 app 内部包（core 位于分层最底层），不访问数据库/网络。
- 采集器使用 ``threading.Lock`` 保证多线程安全；异步请求协程只做短临界区更新。
- 标签基数受控：方法归一化为已知 HTTP 方法或 ``OTHER``，路由使用 FastAPI 路由模板
  （而非原始 URL），兜底为 ``unmatched``；路由标签数量超过上限时折叠为 ``other``。
  执行业务计数器（用例结果/批次状态）只接受固定状态枚举，未知值统一折叠为 ``other``。
- 标签值按 Prometheus 文本格式转义，且不包含凭据/用户输入/查询串。
- ``/metrics`` 自身请求不记录，避免抓取自噪声。
"""

from __future__ import annotations

import json
import logging
import math
import os
import platform
import re
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

logger = logging.getLogger(__name__)

SNAPSHOT_SCHEMA_VERSION = 1
DEFAULT_SNAPSHOT_MAX_AGE_SECONDS = 120.0
_SNAPSHOT_FILENAME_SAFE = re.compile(r"[^a-zA-Z0-9_.-]+")

DEFAULT_DURATION_BUCKETS = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
)

MAX_ROUTE_LABELS = 256

_KNOWN_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})

# 执行业务指标：标签为固定枚举，未知/空值统一折叠为 other，保证基数有界。
_EXECUTION_CASE_STATUSES = frozenset(
    {"passed", "failed", "error", "skipped", "inconclusive", "timeout", "other"}
)
_EXECUTION_STATUSES = frozenset(
    {"passed", "failed", "error", "cancelled", "paused", "other"}
)

# SPA catch-all 路由模板：不能作为标签，否则所有未知路径聚合到同一模板且掩盖 404。
_CATCH_ALL_ROUTES = frozenset({"/{full_path:path}", "/{path:path}"})

SKIP_PATHS = frozenset({"/metrics"})


def escape_label_value(value: Any) -> str:
    """按 Prometheus 文本格式转义标签值：反斜杠、双引号、换行。"""
    text = str(value)
    return text.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def format_labels(labels: dict[str, Any]) -> str:
    """格式化标签集合；无标签返回空字符串，标签值统一转义。"""
    if not labels:
        return ""
    parts = [f'{name}="{escape_label_value(value)}"' for name, value in labels.items()]
    return "{" + ",".join(parts) + "}"


def _format_number(value: float | int) -> str:
    if isinstance(value, int):
        return str(value)
    if value != value or value in (float("inf"), float("-inf")):
        # Prometheus 接受 +Inf/-Inf/NaN，但当前指标不应产生非法值，做保护性归零。
        return "0"
    if float(value).is_integer() and abs(value) < 1e15:
        return str(int(value))
    return format(float(value), ".12g")


def normalize_method(method: str | None) -> str:
    upper = (method or "").strip().upper()
    return upper if upper in _KNOWN_METHODS else "OTHER"


def _normalize_bounded_status(status: Any, allowed: frozenset[str]) -> str:
    value = getattr(status, "value", status)
    if isinstance(value, str):
        normalized = value.strip().lower()
    else:
        normalized = ""
    return normalized if normalized in allowed else "other"


def normalize_execution_case_status(status: Any) -> str:
    """归一化用例结果标签；未知值统一折叠为 ``other``。"""
    return _normalize_bounded_status(status, _EXECUTION_CASE_STATUSES)


def normalize_execution_status(status: Any) -> str:
    """归一化执行状态标签；未知值统一折叠为 ``other``。"""
    return _normalize_bounded_status(status, _EXECUTION_STATUSES)


def resolve_route_label(request: Any) -> str:
    """从请求 scope 的路由对象提取路由模板；未知/兜底路由归一化为 unmatched。"""
    try:
        scope = request.scope
        route = scope.get("route")
    except Exception:
        return "unmatched"
    route_path = getattr(route, "path", None)
    if not isinstance(route_path, str) or not route_path:
        return "unmatched"
    if route_path in _CATCH_ALL_ROUTES:
        return "unmatched"
    return route_path


def _sum_counter_maps(
    local: Mapping[str, int],
    extra: Mapping[str, Any] | None,
    normalizer: Callable[[Any], str],
) -> list[tuple[str, int]]:
    """合并本地计数器与快照计数器；标签重新归一化，非法值忽略。"""
    totals: dict[str, int] = {}
    for source in (local, extra or {}):
        if not isinstance(source, Mapping):
            continue
        for raw_status, raw_value in source.items():
            if isinstance(raw_value, bool):
                continue
            try:
                value = int(raw_value)
            except (TypeError, ValueError):
                continue
            if value < 0:
                continue
            label = normalizer(raw_status)
            totals[label] = totals.get(label, 0) + value
    return sorted(totals.items())


def resolve_snapshot_dir(configured: Any) -> str:
    """解析快照目录配置；空字符串/非法值表示禁用。"""
    if not isinstance(configured, str):
        return ""
    value = configured.strip()
    return value


def snapshot_path(
    directory: str | os.PathLike[str],
    service_name: str,
    pid: int | None = None,
) -> Path:
    """生成服务+pid 维度的快照文件路径（每个进程一个文件）。"""
    service = _SNAPSHOT_FILENAME_SAFE.sub("_", str(service_name or "service")).strip("._") or "service"
    process_id = int(os.getpid() if pid is None else pid)
    return Path(directory) / f"{service}-{process_id}.json"


def _valid_snapshot(entry: Any) -> dict[str, Any] | None:
    if not isinstance(entry, dict):
        return None
    updated_at = entry.get("updated_at")
    if isinstance(updated_at, bool) or not isinstance(updated_at, (int, float)):
        return None
    if not math.isfinite(float(updated_at)):
        return None
    metrics = entry.get("metrics")
    if metrics is not None and not isinstance(metrics, dict):
        return None
    pid = entry.get("pid")
    if pid is not None and (isinstance(pid, bool) or not isinstance(pid, int)):
        return None
    service = entry.get("service")
    if service is not None and not isinstance(service, str):
        return None
    return entry


def load_snapshots(
    directory: str | os.PathLike[str],
    max_age_seconds: float = DEFAULT_SNAPSHOT_MAX_AGE_SECONDS,
    *,
    now: float | None = None,
) -> list[dict[str, Any]]:
    """读取目录内有效且未过期的快照；损坏/非法/过期文件静默忽略。"""
    try:
        root = Path(directory)
        if not root.is_dir():
            return []
        files = sorted(root.glob("*.json"))
    except Exception:
        return []

    current = time.time() if now is None else float(now)
    try:
        ttl = float(max_age_seconds)
    except (TypeError, ValueError):
        ttl = DEFAULT_SNAPSHOT_MAX_AGE_SECONDS
        current = time.time() if now is None else float(now)

    snapshots: list[dict[str, Any]] = []
    for file_path in files:
        try:
            with file_path.open("r", encoding="utf-8") as handle:
                entry = json.load(handle)
        except Exception:
            continue
        valid = _valid_snapshot(entry)
        if valid is None:
            continue
        try:
            age = current - float(valid["updated_at"])
        except Exception:
            continue
        if ttl >= 0 and age > ttl:
            continue
        snapshots.append(valid)
    return snapshots


def _snapshot_execution_maps(
    snapshot: Mapping[str, Any],
) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    metrics = snapshot.get("metrics")
    if not isinstance(metrics, Mapping):
        metrics = snapshot
    cases = metrics.get("execution_cases")
    executions = metrics.get("executions")
    return (
        cases if isinstance(cases, Mapping) else {},
        executions if isinstance(executions, Mapping) else {},
    )


def snapshot_execution_counters(
    snapshots: Iterable[Mapping[str, Any]] = (),
    *,
    local_pid: int | None = None,
    local_service: str = "api",
    now: float | None = None,
    max_age_seconds: float = DEFAULT_SNAPSHOT_MAX_AGE_SECONDS,
) -> tuple[dict[str, int], dict[str, int]]:
    """汇总其它服务/进程快照中的执行业务计数器。

    返回 ``(execution_cases, executions)`` 两个按标签聚合的计数字典：
    - 跳过与本地服务+pid 相同的快照，避免重复计数；
    - 忽略 ``updated_at`` 超过 TTL 的快照；畸形条目静默忽略；
    - 标签经统一归一化/白名单收敛，非法数值忽略。
    """
    current = time.time() if now is None else float(now)
    try:
        ttl = float(max_age_seconds)
    except (TypeError, ValueError):
        ttl = DEFAULT_SNAPSHOT_MAX_AGE_SECONDS
        current = time.time() if now is None else float(now)
    process_id = os.getpid() if local_pid is None else local_pid

    extra_cases: dict[str, int] = {}
    extra_executions: dict[str, int] = {}
    for snapshot in snapshots or ():
        if not isinstance(snapshot, Mapping):
            continue
        updated_at = snapshot.get("updated_at")
        if updated_at is not None:
            if isinstance(updated_at, bool) or not isinstance(updated_at, (int, float)):
                continue
            if not math.isfinite(float(updated_at)):
                continue
            age = current - float(updated_at)
            if ttl >= 0 and age > ttl:
                continue
        source_pid = snapshot.get("pid")
        source_service = snapshot.get("service")
        if isinstance(source_pid, int) and not isinstance(source_pid, bool):
            same_pid = source_pid == process_id
        else:
            same_pid = False
        same_service = bool(local_service) and source_service == local_service
        if same_pid and (same_service or not local_service):
            continue
        cases, executions = _snapshot_execution_maps(snapshot)
        for label, value in _sum_counter_maps({}, cases, normalize_execution_case_status):
            extra_cases[label] = extra_cases.get(label, 0) + value
        for label, value in _sum_counter_maps({}, executions, normalize_execution_status):
            extra_executions[label] = extra_executions.get(label, 0) + value
    return extra_cases, extra_executions


def render_merged(
    local_collector: MetricsCollector,
    snapshots: Iterable[Mapping[str, Any]] = (),
    *,
    app_name: str = "",
    app_version: str = "",
    local_pid: int | None = None,
    local_service: str = "api",
    now: float | None = None,
    max_age_seconds: float = DEFAULT_SNAPSHOT_MAX_AGE_SECONDS,
) -> str:
    """合并本进程指标与其它服务/进程快照的 ``ippbx_execution_*`` 计数器。

    - 只合并执行业务计数器（HTTP/进程指标保持本进程口径）；
    - 跳过与本地服务+pid 相同的快照，避免重复计数；
    - 忽略 ``updated_at`` 超过 TTL 的快照；畸形条目静默忽略。
    """
    extra_cases, extra_executions = snapshot_execution_counters(
        snapshots,
        local_pid=local_pid,
        local_service=local_service,
        now=now,
        max_age_seconds=max_age_seconds,
    )
    return local_collector.render(
        app_name=app_name,
        app_version=app_version,
        extra_execution_cases=extra_cases,
        extra_executions=extra_executions,
    )


@dataclass
class _Histogram:
    buckets: tuple[float, ...]
    counts: list[int]
    total_count: int = 0
    total_sum: float = 0.0

    def observe(self, value: float) -> None:
        self.total_count += 1
        self.total_sum += value
        for index, bound in enumerate(self.buckets):
            if value <= bound:
                self.counts[index] += 1


class MetricsCollector:
    """线程安全的进程内指标采集器。"""

    def __init__(
        self,
        *,
        buckets: Iterable[float] = DEFAULT_DURATION_BUCKETS,
        max_route_labels: int = MAX_ROUTE_LABELS,
        start_time: float | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._buckets = tuple(sorted(float(b) for b in buckets))
        self._max_route_labels = max(1, int(max_route_labels))
        self._start_time = time.time() if start_time is None else float(start_time)
        self._requests: dict[tuple[str, str, str], int] = {}
        self._durations: dict[tuple[str, str], _Histogram] = {}
        self._routes: set[str] = set()
        self._in_flight = 0
        self._execution_cases: dict[str, int] = {}
        self._executions: dict[str, int] = {}

    def reset(self) -> None:
        """清空计数器/直方图/在途数（保留启动时间），主要用于测试。"""
        with self._lock:
            self._requests.clear()
            self._durations.clear()
            self._routes.clear()
            self._in_flight = 0
            self._execution_cases.clear()
            self._executions.clear()

    def inc_execution_case(self, status: Any = None) -> None:
        """用例执行完成计数（按最终结果状态，标签值有界）。"""
        label = normalize_execution_case_status(status)
        with self._lock:
            self._execution_cases[label] = self._execution_cases.get(label, 0) + 1

    def inc_execution(self, status: Any = None) -> None:
        """批次执行收敛计数（按最终执行状态，标签值有界）。"""
        label = normalize_execution_status(status)
        with self._lock:
            self._executions[label] = self._executions.get(label, 0) + 1

    def inc_in_flight(self) -> None:
        with self._lock:
            self._in_flight += 1

    def dec_in_flight(self) -> None:
        with self._lock:
            if self._in_flight > 0:
                self._in_flight -= 1

    def _bounded_route(self, route: str | None) -> str:
        label = route if isinstance(route, str) and route else "unmatched"
        if label in ("unmatched", "other") or label in self._routes:
            return label
        if len(self._routes) >= self._max_route_labels:
            return "other"
        self._routes.add(label)
        return label

    def observe_request(
        self,
        method: str | None,
        route: str | None,
        status_code: int,
        duration_seconds: float,
    ) -> None:
        method_label = normalize_method(method)
        try:
            status_label = str(int(status_code))
        except (TypeError, ValueError):
            status_label = "unknown"
        duration = max(0.0, float(duration_seconds)) if duration_seconds is not None else 0.0

        with self._lock:
            route_label = self._bounded_route(route)
            request_key = (method_label, route_label, status_label)
            self._requests[request_key] = self._requests.get(request_key, 0) + 1

            histogram_key = (method_label, route_label)
            histogram = self._durations.get(histogram_key)
            if histogram is None:
                histogram = _Histogram(self._buckets, [0] * len(self._buckets))
                self._durations[histogram_key] = histogram
            histogram.observe(duration)

    def snapshot(
        self,
        *,
        service_name: str = "",
        pid: int | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """返回可序列化的进程指标快照（仅执行业务计数器跨进程聚合）。"""
        with self._lock:
            execution_cases = dict(sorted(self._execution_cases.items()))
            executions = dict(sorted(self._executions.items()))
        return {
            "schema": SNAPSHOT_SCHEMA_VERSION,
            "pid": int(os.getpid() if pid is None else pid),
            "service": str(service_name or ""),
            "updated_at": round(float(time.time() if now is None else now), 6),
            "metrics": {
                "execution_cases": execution_cases,
                "executions": executions,
            },
        }

    def write_snapshot(
        self,
        path: str | os.PathLike[str],
        service_name: str = "",
        *,
        pid: int | None = None,
        now: float | None = None,
    ) -> Path:
        """原子写入 JSON 快照（同目录临时文件 + ``os.replace``）。"""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = self.snapshot(service_name=service_name, pid=pid, now=now)
        temp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(target.parent),
                prefix=f".{target.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temp_path = handle.name
                json.dump(payload, handle, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, target)
        except Exception:
            if temp_path:
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass
            raise
        return target

    def export_state(
        self,
        *,
        extra_execution_cases: Mapping[str, Any] | None = None,
        extra_executions: Mapping[str, Any] | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """返回线程安全的结构化指标快照，供 OTLP 等导出器转换为其它协议。

        - HTTP 计数器/直方图/在途数与进程启动时间均来自本进程；
        - 执行计数器可叠加 ``extra_execution_cases`` / ``extra_executions``
          （例如来自 worker 快照），与 ``render`` 的合并口径一致。
        """
        timestamp = time.time() if now is None else float(now)
        with self._lock:
            start_time = self._start_time
            in_flight = self._in_flight
            requests = [
                {
                    "method": key[0],
                    "route": key[1],
                    "status": key[2],
                    "value": int(value),
                }
                for key, value in sorted(self._requests.items(), key=lambda item: item[0])
            ]
            durations = [
                {
                    "method": key[0],
                    "route": key[1],
                    "buckets": tuple(self._buckets),
                    "bucket_counts": tuple(hist.counts),
                    "count": int(hist.total_count),
                    "sum": float(hist.total_sum),
                }
                for key, hist in sorted(self._durations.items(), key=lambda item: item[0])
            ]
            execution_cases = dict(
                _sum_counter_maps(
                    self._execution_cases,
                    extra_execution_cases,
                    normalize_execution_case_status,
                )
            )
            executions = dict(
                _sum_counter_maps(
                    self._executions, extra_executions, normalize_execution_status
                )
            )
        return {
            "timestamp": timestamp,
            "start_time": start_time,
            "in_flight": int(in_flight),
            "http_requests": requests,
            "http_durations": durations,
            "execution_cases": execution_cases,
            "executions": executions,
        }

    def render(
        self,
        *,
        app_name: str = "",
        app_version: str = "",
        extra_execution_cases: Mapping[str, Any] | None = None,
        extra_executions: Mapping[str, Any] | None = None,
    ) -> str:
        """渲染 Prometheus text exposition format（version=0.0.4）。

        ``extra_execution_cases`` / ``extra_executions`` 用于传入其他进程快照的
        同类计数器，与本地计数器求和后以同一指标名导出。
        """
        now = time.time()
        with self._lock:
            start_time = self._start_time
            in_flight = self._in_flight
            requests = sorted(self._requests.items(), key=lambda item: item[0])
            durations = sorted(self._durations.items(), key=lambda item: item[0])
            duration_snapshot = [
                (key, list(hist.counts), hist.total_count, hist.total_sum)
                for key, hist in durations
            ]
            execution_cases = _sum_counter_maps(
                self._execution_cases, extra_execution_cases, normalize_execution_case_status
            )
            executions = _sum_counter_maps(
                self._executions, extra_executions, normalize_execution_status
            )

        lines: list[str] = []

        lines.append("# HELP ippbx_app_info Application build information.")
        lines.append("# TYPE ippbx_app_info gauge")
        lines.append(
            "ippbx_app_info"
            + format_labels({"app": app_name, "version": app_version})
            + " 1"
        )

        lines.append("# HELP ippbx_python_info Python runtime information.")
        lines.append("# TYPE ippbx_python_info gauge")
        lines.append(
            "ippbx_python_info"
            + format_labels(
                {"version": platform.python_version(), "implementation": platform.python_implementation()}
            )
            + " 1"
        )

        lines.append("# HELP ippbx_process_start_time_seconds Process start time in unix seconds.")
        lines.append("# TYPE ippbx_process_start_time_seconds gauge")
        lines.append(f"ippbx_process_start_time_seconds {_format_number(round(start_time, 3))}")

        lines.append("# HELP ippbx_process_uptime_seconds Process uptime in seconds.")
        lines.append("# TYPE ippbx_process_uptime_seconds gauge")
        lines.append(
            f"ippbx_process_uptime_seconds {_format_number(round(max(0.0, now - start_time), 3))}"
        )

        lines.append("# HELP ippbx_http_requests_in_flight Current number of in-flight HTTP requests.")
        lines.append("# TYPE ippbx_http_requests_in_flight gauge")
        lines.append(f"ippbx_http_requests_in_flight {in_flight}")

        lines.append("# HELP ippbx_http_requests_total Total HTTP requests by method, route and status.")
        lines.append("# TYPE ippbx_http_requests_total counter")
        for (method, route, status), value in requests:
            labels = format_labels({"method": method, "route": route, "status": status})
            lines.append(f"ippbx_http_requests_total{labels} {value}")

        lines.append(
            "# HELP ippbx_http_request_duration_seconds HTTP request duration in seconds by method and route."
        )
        lines.append("# TYPE ippbx_http_request_duration_seconds histogram")
        for (method, route), counts, total_count, total_sum in duration_snapshot:
            for bound, count in zip(self._buckets, counts):
                labels = format_labels({"method": method, "route": route, "le": format(bound, "g")})
                lines.append(
                    f"ippbx_http_request_duration_seconds_bucket{labels} {count}"
                )
            inf_labels = format_labels({"method": method, "route": route, "le": "+Inf"})
            lines.append(
                f"ippbx_http_request_duration_seconds_bucket{inf_labels} {total_count}"
            )
            sum_labels = format_labels({"method": method, "route": route})
            lines.append(
                f"ippbx_http_request_duration_seconds_sum{sum_labels} {_format_number(round(total_sum, 9))}"
            )
            lines.append(
                f"ippbx_http_request_duration_seconds_count{sum_labels} {total_count}"
            )

        lines.append(
            "# HELP ippbx_execution_cases_total Total executed test cases by final status."
        )
        lines.append("# TYPE ippbx_execution_cases_total counter")
        for status, value in execution_cases:
            labels = format_labels({"status": status})
            lines.append(f"ippbx_execution_cases_total{labels} {value}")

        lines.append(
            "# HELP ippbx_executions_total Total test suite executions by final status."
        )
        lines.append("# TYPE ippbx_executions_total counter")
        for status, value in executions:
            labels = format_labels({"status": status})
            lines.append(f"ippbx_executions_total{labels} {value}")

        return "\n".join(lines) + "\n"

    def render_merged(
        self,
        snapshots: Iterable[Mapping[str, Any]] = (),
        *,
        app_name: str = "",
        app_version: str = "",
        local_pid: int | None = None,
        local_service: str = "api",
        now: float | None = None,
        max_age_seconds: float = DEFAULT_SNAPSHOT_MAX_AGE_SECONDS,
    ) -> str:
        """合并本采集器与快照的便捷方法（等价于模块函数 ``render_merged``）。"""
        return render_merged(
            self,
            snapshots,
            app_name=app_name,
            app_version=app_version,
            local_pid=local_pid,
            local_service=local_service,
            now=now,
            max_age_seconds=max_age_seconds,
        )


_default_collector = MetricsCollector()


def get_metrics() -> MetricsCollector:
    """返回进程级默认采集器。"""
    return _default_collector


def reset_metrics() -> MetricsCollector:
    """替换为全新的默认采集器（测试/进程重置用）。"""
    global _default_collector
    _default_collector = MetricsCollector()
    return _default_collector


try:  # pragma: no cover - 仅在 FastAPI/Starlette 可用时定义中间件
    from starlette.middleware.base import BaseHTTPMiddleware

    class MetricsMiddleware(BaseHTTPMiddleware):
        """记录每个 HTTP 请求的指标；绝不影响正常响应或掩盖原始异常。

        说明：
        - 跳过 ``/metrics`` 自身请求；
        - 通过 ``collector_getter`` / ``is_enabled`` 注入，便于测试与按配置关闭；
        - 指标记录过程的任何异常仅记 debug 日志，不向调用方抛出。
        """

        def __init__(
            self,
            app: Any,
            *,
            collector_getter: Callable[[], MetricsCollector] | None = None,
            is_enabled: Callable[[], bool] | None = None,
        ) -> None:
            super().__init__(app)
            self._collector_getter = collector_getter or get_metrics
            self._is_enabled = is_enabled or (lambda: True)

        def _enabled(self) -> bool:
            try:
                return bool(self._is_enabled())
            except Exception:
                return False

        async def dispatch(self, request: Any, call_next: Callable[..., Any]) -> Any:
            if request.url.path in SKIP_PATHS or not self._enabled():
                return await call_next(request)

            try:
                collector = self._collector_getter()
            except Exception:
                return await call_next(request)

            counted = False
            try:
                collector.inc_in_flight()
                counted = True
            except Exception:
                logger.debug("metrics: inc_in_flight failed", exc_info=True)

            start = time.perf_counter()
            status_code = 500
            try:
                response = await call_next(request)
                status_code = getattr(response, "status_code", 500)
                return response
            finally:
                try:
                    duration = time.perf_counter() - start
                    route_label = resolve_route_label(request)
                    collector.observe_request(
                        getattr(request, "method", None),
                        route_label,
                        status_code,
                        duration,
                    )
                except Exception:
                    logger.debug("metrics: observe_request failed", exc_info=True)
                finally:
                    if counted:
                        try:
                            collector.dec_in_flight()
                        except Exception:
                            logger.debug("metrics: dec_in_flight failed", exc_info=True)

except Exception:  # pragma: no cover - 无 Starlette 时采集器仍可单独使用
    MetricsMiddleware = None  # type: ignore[assignment,misc]


__all__ = [
    "DEFAULT_DURATION_BUCKETS",
    "DEFAULT_SNAPSHOT_MAX_AGE_SECONDS",
    "MAX_ROUTE_LABELS",
    "SKIP_PATHS",
    "SNAPSHOT_SCHEMA_VERSION",
    "MetricsCollector",
    "MetricsMiddleware",
    "escape_label_value",
    "format_labels",
    "get_metrics",
    "load_snapshots",
    "normalize_execution_case_status",
    "normalize_execution_status",
    "normalize_method",
    "render_merged",
    "reset_metrics",
    "resolve_route_label",
    "resolve_snapshot_dir",
    "snapshot_execution_counters",
    "snapshot_path",
]
