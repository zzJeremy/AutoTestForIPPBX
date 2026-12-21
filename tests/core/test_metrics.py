"""R-07 进程内指标采集器单元测试（无 DB/网络依赖）。"""

from __future__ import annotations

import json
import re
import time
from types import SimpleNamespace

import pytest

from app.core import metrics as metrics_module
from app.core.metrics import (
    MetricsCollector,
    escape_label_value,
    format_labels,
    load_snapshots,
    normalize_execution_case_status,
    normalize_execution_status,
    normalize_method,
    render_merged,
    resolve_route_label,
    snapshot_execution_counters,
    snapshot_path,
)

pytestmark = pytest.mark.unit

_SAMPLE_LINE = re.compile(
    r'^[a-zA-Z_:][a-zA-Z0-9_:]*(\{[a-zA-Z_][a-zA-Z0-9_]*="(?:[^"\\]|\\.)*"(?:,[a-zA-Z_][a-zA-Z0-9_]*="(?:[^"\\]|\\.)*")*\})? '
    r"-?(?:\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|\+Inf|NaN)$"
)


def _sample_value(text: str, metric_prefix: str) -> float:
    for line in text.splitlines():
        if line.startswith(metric_prefix + " "):
            return float(line.rsplit(" ", 1)[1])
    raise AssertionError(f"metric not found: {metric_prefix}")


def test_escape_label_value_and_format_labels():
    assert escape_label_value('a"b\\c\nd') == 'a\\"b\\\\c\\nd'
    labels = format_labels({"route": '/x/"y"\\z\n', "status": "200"})
    assert labels == '{route="/x/\\"y\\"\\\\z\\n",status="200"}'
    assert format_labels({}) == ""


def test_normalize_method_and_route_label():
    assert normalize_method("get") == "GET"
    assert normalize_method("BREW") == "OTHER"
    assert normalize_method(None) == "OTHER"

    request = SimpleNamespace(scope={"route": SimpleNamespace(path="/api/device/list")})
    assert resolve_route_label(request) == "/api/device/list"

    no_route = SimpleNamespace(scope={})
    assert resolve_route_label(no_route) == "unmatched"

    catch_all = SimpleNamespace(scope={"route": SimpleNamespace(path="/{full_path:path}")})
    assert resolve_route_label(catch_all) == "unmatched"


def test_collector_renders_prometheus_text_with_help_type_and_histogram():
    collector = MetricsCollector(
        buckets=(0.1, 1.0),
        start_time=time.time() - 10,
    )
    collector.inc_in_flight()
    collector.observe_request("get", "/api/device/list", 200, 0.05)
    collector.observe_request("get", "/api/device/list", 200, 0.5)
    collector.observe_request("post", "/api/device/list", 500, 2.0)
    collector.dec_in_flight()

    output = collector.render(app_name='Demo "App"', app_version="1.2.3")

    assert output.endswith("\n")
    assert "# HELP ippbx_http_requests_total" in output
    assert "# TYPE ippbx_http_requests_total counter" in output
    assert "# TYPE ippbx_http_request_duration_seconds histogram" in output
    assert "# TYPE ippbx_http_requests_in_flight gauge" in output
    assert 'ippbx_app_info{app="Demo \\"App\\"",version="1.2.3"} 1' in output
    assert 'ippbx_http_requests_total{method="GET",route="/api/device/list",status="200"} 2' in output
    assert 'ippbx_http_requests_total{method="POST",route="/api/device/list",status="500"} 1' in output
    assert 'ippbx_http_request_duration_seconds_bucket{method="GET",route="/api/device/list",le="0.1"} 1' in output
    assert 'ippbx_http_request_duration_seconds_bucket{method="GET",route="/api/device/list",le="1"} 2' in output
    assert 'ippbx_http_request_duration_seconds_bucket{method="GET",route="/api/device/list",le="+Inf"} 2' in output
    assert 'ippbx_http_request_duration_seconds_count{method="GET",route="/api/device/list"} 2' in output
    assert 'ippbx_http_request_duration_seconds_sum{method="GET",route="/api/device/list"} 0.55' in output
    assert _sample_value(output, "ippbx_http_requests_in_flight") == 0
    assert _sample_value(output, "ippbx_process_uptime_seconds") >= 10

    # 所有样本行必须符合 Prometheus 文本格式且不含未转义换行。
    for line in output.splitlines():
        if not line or line.startswith("#"):
            continue
        assert _SAMPLE_LINE.match(line), f"invalid exposition line: {line!r}"

    # 每个 TYPE 家族都应有对应 HELP。
    types = {line.split()[2] for line in output.splitlines() if line.startswith("# TYPE ")}
    helps = {line.split()[2] for line in output.splitlines() if line.startswith("# HELP ")}
    assert types <= helps


def test_route_label_cardinality_is_capped_and_unknown_paths_normalized():
    collector = MetricsCollector(buckets=(0.1,), max_route_labels=3)

    for index in range(20):
        collector.observe_request("GET", f"/random/{index}", 404, 0.001)
    # unmatched 不占用路由上限，始终归一化到同一标签。
    for index in range(20):
        collector.observe_request("GET", "unmatched", 404, 0.001)

    output = collector.render()
    route_labels = set(re.findall(r'route="([^"]+)"', output))
    assert route_labels <= {"/random/0", "/random/1", "/random/2", "other", "unmatched"}
    assert "other" in route_labels
    assert "unmatched" in route_labels
    assert "/random/19" not in output

    unmatched_line = 'ippbx_http_requests_total{method="GET",route="unmatched",status="404"} 20'
    assert unmatched_line in output
    other_count = sum(
        int(value)
        for value in re.findall(
            r'ippbx_http_requests_total\{method="GET",route="other",status="404"\} (\d+)',
            output,
        )
    )
    assert other_count == 17


def test_label_values_are_escaped_and_duration_clamped():
    collector = MetricsCollector(buckets=(0.5,))
    collector.observe_request("get", '/weird"path\\x\ny', 200, -1.0)

    output = collector.render()

    assert 'route="/weird\\"path\\\\x\\ny"' in output
    assert 'ippbx_http_request_duration_seconds_sum{method="GET",route="/weird\\"path\\\\x\\ny"} 0' in output
    assert 'ippbx_http_request_duration_seconds_bucket{method="GET",route="/weird\\"path\\\\x\\ny",le="0.5"} 1' in output
    for line in output.splitlines():
        if line and not line.startswith("#"):
            assert _SAMPLE_LINE.match(line), f"invalid exposition line: {line!r}"


def test_execution_status_normalization_and_bounded_labels():
    assert normalize_execution_case_status("PASSED") == "passed"
    assert normalize_execution_case_status(SimpleNamespace(value="timeout")) == "timeout"
    assert normalize_execution_case_status("mystery") == "other"
    assert normalize_execution_case_status(None) == "other"

    assert normalize_execution_status("CANCELLED") == "cancelled"
    assert normalize_execution_status(SimpleNamespace(value="paused")) == "paused"
    assert normalize_execution_status("running") == "other"
    assert normalize_execution_status(object()) == "other"


def test_execution_business_counters_render_and_keep_cardinality_bounded():
    collector = MetricsCollector(start_time=time.time() - 5)

    for status in (
        "passed", "PASSED", None, "failed", "skipped", "inconclusive",
        "timeout", "error", "weird-status", 123,
    ):
        collector.inc_execution_case(status)
    for status in (
        "passed", "failed", "cancelled", "paused", "error",
        SimpleNamespace(value="cancelled"), "bogus", None,
    ):
        collector.inc_execution(status)

    output = collector.render()

    assert "# HELP ippbx_execution_cases_total" in output
    assert "# TYPE ippbx_execution_cases_total counter" in output
    assert "# HELP ippbx_executions_total" in output
    assert "# TYPE ippbx_executions_total counter" in output
    assert 'ippbx_execution_cases_total{status="passed"} 2' in output
    assert 'ippbx_execution_cases_total{status="failed"} 1' in output
    assert 'ippbx_execution_cases_total{status="skipped"} 1' in output
    assert 'ippbx_execution_cases_total{status="inconclusive"} 1' in output
    assert 'ippbx_execution_cases_total{status="timeout"} 1' in output
    assert 'ippbx_execution_cases_total{status="error"} 1' in output
    assert 'ippbx_execution_cases_total{status="other"} 3' in output
    assert 'ippbx_executions_total{status="passed"} 1' in output
    assert 'ippbx_executions_total{status="failed"} 1' in output
    assert 'ippbx_executions_total{status="error"} 1' in output
    assert 'ippbx_executions_total{status="cancelled"} 2' in output
    assert 'ippbx_executions_total{status="paused"} 1' in output
    assert 'ippbx_executions_total{status="other"} 2' in output

    case_labels = set(re.findall(r'ippbx_execution_cases_total\{status="([^"]+)"\}', output))
    exec_labels = set(re.findall(r'ippbx_executions_total\{status="([^"]+)"\}', output))
    assert case_labels <= {
        "passed", "failed", "error", "skipped", "inconclusive", "timeout", "other",
    }
    assert exec_labels <= {"passed", "failed", "error", "cancelled", "paused", "other"}
    assert "weird-status" not in output and "bogus" not in output

    for line in output.splitlines():
        if line and not line.startswith("#"):
            assert _SAMPLE_LINE.match(line), f"invalid exposition line: {line!r}"
    types = {line.split()[2] for line in output.splitlines() if line.startswith("# TYPE ")}
    helps = {line.split()[2] for line in output.splitlines() if line.startswith("# HELP ")}
    assert types <= helps

    collector.reset()
    reset_output = collector.render()
    assert "ippbx_execution_cases_total{" not in reset_output
    assert "ippbx_executions_total{" not in reset_output


def test_snapshot_write_is_atomic_and_contains_expected_fields(tmp_path):
    collector = MetricsCollector()
    collector.inc_execution_case("passed")
    collector.inc_execution("passed")
    target = snapshot_path(tmp_path, "worker", pid=42)
    assert target.name == "worker-42.json"

    collector.write_snapshot(target, "worker", pid=42, now=1000.0)

    assert target.exists()
    assert list(tmp_path.glob("*.tmp")) == []
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload["schema"] == 1
    assert payload["pid"] == 42
    assert payload["service"] == "worker"
    assert payload["updated_at"] == 1000.0
    assert payload["metrics"] == {
        "execution_cases": {"passed": 1},
        "executions": {"passed": 1},
    }

    # 写入失败时保留旧文件并清理临时文件。
    original = target.read_text(encoding="utf-8")

    def fail_replace(src, dst):
        raise OSError("replace failed")

    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(metrics_module.os, "replace", fail_replace)
        collector.inc_execution_case("failed")
        with pytest.raises(OSError, match="replace failed"):
            collector.write_snapshot(target, "worker", pid=42, now=1001.0)
    finally:
        monkeypatch.undo()

    assert target.read_text(encoding="utf-8") == original
    assert list(tmp_path.glob("*.tmp")) == []


def test_load_snapshots_ignores_corrupt_invalid_and_stale_files(tmp_path):
    good = MetricsCollector()
    good.inc_execution_case("passed")
    good.write_snapshot(tmp_path / "worker-1.json", "worker", pid=1, now=1000.0)
    stale = MetricsCollector()
    stale.inc_execution_case("failed")
    stale.write_snapshot(tmp_path / "worker-2.json", "worker", pid=2, now=1000.0)

    (tmp_path / "corrupt.json").write_text("{not-json", encoding="utf-8")
    (tmp_path / "bad-shape.json").write_text(
        json.dumps({"pid": "x", "service": "worker", "updated_at": "bad", "metrics": []}),
        encoding="utf-8",
    )
    (tmp_path / "not-json.txt").write_text("ignored", encoding="utf-8")

    fresh = load_snapshots(tmp_path, max_age_seconds=120, now=1050.0)
    assert [item["pid"] for item in fresh] == [1, 2]

    only_fresh = load_snapshots(tmp_path, max_age_seconds=120, now=1200.0)
    assert only_fresh == []

    # 缺失目录/非法目录均返回空列表，不抛异常。
    assert load_snapshots(tmp_path / "missing") == []
    file_path = tmp_path / "plain-file"
    file_path.write_text("x", encoding="utf-8")
    assert load_snapshots(file_path) == []


def test_render_merged_sums_worker_snapshots_without_double_counting(tmp_path):
    local = MetricsCollector(start_time=time.time() - 5)
    local.inc_execution_case("passed")
    local.inc_execution_case("failed")
    local.inc_execution("passed")

    worker_a = MetricsCollector()
    worker_a.inc_execution_case("passed")
    worker_a.inc_execution_case("passed")
    worker_a.inc_execution_case("failed")
    worker_a.inc_execution("passed")
    worker_a.write_snapshot(tmp_path / "worker-a.json", "worker", pid=42, now=1000.0)

    worker_b = MetricsCollector()
    worker_b.inc_execution_case("passed")
    worker_b.inc_execution_case("timeout")
    worker_b.inc_execution("failed")
    worker_b.write_snapshot(tmp_path / "worker-b.json", "worker", pid=43, now=1000.0)

    stale = MetricsCollector()
    stale.inc_execution_case("passed")
    stale.write_snapshot(tmp_path / "worker-stale.json", "worker", pid=44, now=500.0)

    # 同 service+pid 的本地 api 快照不应被再次合并。
    local_snapshot = MetricsCollector()
    local_snapshot.inc_execution_case("passed")
    local_snapshot.write_snapshot(tmp_path / "api-self.json", "api", pid=42, now=1000.0)

    # 未知标签/负数/非数值在合并时归一化或忽略。
    (tmp_path / "malformed-values.json").write_text(
        json.dumps(
            {
                "pid": 45,
                "service": "worker",
                "updated_at": 1000.0,
                "metrics": {
                    "execution_cases": {"WEIRD": 2, "bad": "nope", "neg": -5},
                    "executions": {"passed": 0},
                },
            }
        ),
        encoding="utf-8",
    )

    snapshots = load_snapshots(tmp_path, max_age_seconds=120, now=1050.0)
    output = render_merged(
        local,
        snapshots,
        local_pid=42,
        local_service="api",
        now=1050.0,
        max_age_seconds=120,
    )

    assert 'ippbx_execution_cases_total{status="passed"} 4' in output
    assert 'ippbx_execution_cases_total{status="failed"} 2' in output
    assert 'ippbx_execution_cases_total{status="timeout"} 1' in output
    assert 'ippbx_execution_cases_total{status="other"} 2' in output
    assert 'ippbx_execution_cases_total{status="neg"}' not in output
    assert 'ippbx_executions_total{status="passed"} 2' in output
    assert 'ippbx_executions_total{status="failed"} 1' in output
    # 同 status 标签只出现一次（聚合而非重复样本）。
    assert output.count('ippbx_execution_cases_total{status="passed"}') == 1

    # 过期快照即使绕过 load_snapshots 直接传入也会被 render_merged 忽略。
    raw_stale = [
        {
            "pid": 99,
            "service": "worker",
            "updated_at": 100.0,
            "metrics": {"execution_cases": {"passed": 100}},
        }
    ]
    stale_output = local.render_merged(raw_stale, now=1000.0, max_age_seconds=120)
    assert 'ippbx_execution_cases_total{status="passed"} 1' in stale_output

    for line in output.splitlines():
        if line and not line.startswith("#"):
            assert _SAMPLE_LINE.match(line), f"invalid exposition line: {line!r}"


def test_export_state_returns_structured_thread_safe_snapshot():
    collector = MetricsCollector(buckets=(0.1, 1.0), start_time=1000.0)
    collector.inc_in_flight()
    collector.observe_request("get", "/api/x", 200, 0.05)
    collector.observe_request("get", "/api/x", 500, 2.0)
    collector.dec_in_flight()
    collector.inc_execution_case("passed")
    collector.inc_execution_case("passed")
    collector.inc_execution("failed")

    state = collector.export_state(
        extra_execution_cases={"PASSED": 1, "weird": 2},
        extra_executions={"failed": 1},
        now=1010.0,
    )

    assert state["timestamp"] == 1010.0
    assert state["start_time"] == 1000.0
    assert state["in_flight"] == 0
    assert state["http_requests"] == [
        {"method": "GET", "route": "/api/x", "status": "200", "value": 1},
        {"method": "GET", "route": "/api/x", "status": "500", "value": 1},
    ]
    assert state["http_durations"] == [
        {
            "method": "GET",
            "route": "/api/x",
            "buckets": (0.1, 1.0),
            "bucket_counts": (1, 1),
            "count": 2,
            "sum": 2.05,
        }
    ]
    assert state["execution_cases"] == {"other": 2, "passed": 3}
    assert state["executions"] == {"failed": 2}

    # 无额外计数器时只返回本地状态，缺失合法值不产生负计数。
    plain = MetricsCollector(start_time=1.0).export_state(now=2.0)
    assert plain["http_requests"] == []
    assert plain["http_durations"] == []
    assert plain["execution_cases"] == {}
    assert plain["executions"] == {}


def test_snapshot_execution_counters_filters_self_stale_and_normalizes(tmp_path):
    now = 1050.0
    worker = MetricsCollector()
    worker.inc_execution_case("passed")
    worker.write_snapshot(tmp_path / "worker-42.json", "worker", pid=42, now=1000.0)
    local = MetricsCollector()
    local.inc_execution_case("passed")
    local.write_snapshot(tmp_path / "api-7.json", "api", pid=7, now=1000.0)
    stale = MetricsCollector()
    stale.inc_execution_case("failed")
    stale.write_snapshot(tmp_path / "worker-8.json", "worker", pid=8, now=500.0)

    snapshots = load_snapshots(tmp_path, max_age_seconds=120, now=now)
    extra_cases, extra_executions = snapshot_execution_counters(
        snapshots,
        local_pid=7,
        local_service="api",
        now=now,
        max_age_seconds=120,
    )
    assert extra_cases == {"passed": 1}
    assert extra_executions == {}

    # 直接传入过期/畸形/自快照也会被过滤。
    filtered_cases, filtered_executions = snapshot_execution_counters(
        [
            {
                "pid": 42,
                "service": "worker",
                "updated_at": 1000.0,
                "metrics": {
                    "execution_cases": {"passed": 2, "bad": "x", "neg": -1},
                    "executions": {"cancelled": 1},
                },
            },
            {
                "pid": 7,
                "service": "api",
                "updated_at": 1000.0,
                "metrics": {"execution_cases": {"passed": 99}},
            },
            {
                "pid": 8,
                "service": "worker",
                "updated_at": 100.0,
                "metrics": {"execution_cases": {"failed": 9}},
            },
            "not-a-dict",
        ],
        local_pid=7,
        local_service="api",
        now=now,
        max_age_seconds=120,
    )
    assert filtered_cases == {"passed": 2}
    assert filtered_executions == {"cancelled": 1}
