"""OTel 风格轻量追踪单元测试（标准库 JSONL span，无 DB/网络依赖）。"""

from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path

import pytest

from app.core import tracing
from app.core.tracing import (
    configure_tracing,
    get_tracing_config,
    is_tracing_enabled,
    reset_tracing,
    sanitize_attributes,
    sanitize_text,
    trace_span,
)

pytestmark = pytest.mark.unit

_TRACE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_SPAN_ID_RE = re.compile(r"^[0-9a-f]{16}$")


@pytest.fixture(autouse=True)
def _clean_tracing(monkeypatch):
    for key in (
        "IPPBX_TRACING_ENABLED",
        "IPPBX_TRACE_LOG_PATH",
        "IPPBX_SERVICE_NAME",
        "IPPBX_OTLP_EXPORT_ENABLED",
        "IPPBX_OTLP_TRACES_ENDPOINT",
        "IPPBX_OTLP_SERVICE_NAME",
        "IPPBX_OTLP_EXPORT_TIMEOUT",
        "IPPBX_OTLP_HEADERS",
        "IPPBX_OTLP_QUEUE_SIZE",
    ):
        monkeypatch.delenv(key, raising=False)
    reset_tracing()
    yield
    reset_tracing()


def _read_records(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def test_tracing_disabled_is_noop_and_does_not_create_file(tmp_path):
    trace_file = tmp_path / "traces.jsonl"
    configure_tracing(enabled=False, log_path=str(trace_file), service_name="test")
    assert not is_tracing_enabled()

    with trace_span("disabled-span", {"k": "v"}) as span:
        span.set_attribute("outcome", "passed")

    assert not trace_file.exists()
    assert get_tracing_config().enabled is False


def test_trace_span_writes_otel_friendly_jsonl_with_parent_relationship(tmp_path):
    trace_file = tmp_path / "nested" / "traces.jsonl"
    configure_tracing(enabled=True, log_path=str(trace_file), service_name="worker-test")

    with trace_span("parent", {"case": "parent", "password": "topsecret"}) as parent:
        assert parent.name == "parent"
        assert get_tracing_config().service_name == "worker-test"
        with trace_span("child", {"attempt": 1, "token": "abc123"}):
            assert tracing.get_current_span_ids() is not None

    records = _read_records(trace_file)
    assert len(records) == 2
    child, root = records  # 子 span 先结束先写出

    required = {
        "trace_id",
        "span_id",
        "parent_span_id",
        "name",
        "service.name",
        "start_time_unix_nano",
        "end_time_unix_nano",
        "duration_ms",
        "status",
        "attributes",
    }
    for record in records:
        assert required <= record.keys()
        assert _TRACE_ID_RE.match(record["trace_id"])
        assert _SPAN_ID_RE.match(record["span_id"])
        assert record["service.name"] == "worker-test"
        assert isinstance(record["start_time_unix_nano"], int)
        assert isinstance(record["end_time_unix_nano"], int)
        assert record["end_time_unix_nano"] >= record["start_time_unix_nano"]
        assert record["duration_ms"] >= 0
        assert record["status"] == "ok"

    assert root["name"] == "parent"
    assert root["parent_span_id"] is None
    assert root["attributes"]["case"] == "parent"
    assert root["attributes"]["password"] == "***"

    assert child["name"] == "child"
    assert child["parent_span_id"] == root["span_id"]
    assert child["trace_id"] == root["trace_id"]
    assert child["attributes"]["attempt"] == 1
    assert child["attributes"]["token"] == "***"
    raw = trace_file.read_text(encoding="utf-8")
    assert "topsecret" not in raw
    assert "abc123" not in raw


def test_trace_span_records_exception_with_sanitized_error_message(tmp_path):
    trace_file = tmp_path / "traces.jsonl"
    configure_tracing(enabled=True, log_path=str(trace_file), service_name="worker")

    with pytest.raises(ValueError, match="login failed"), trace_span(
        "boom",
        {
            "authorization": "Bearer abcdefghijklmnop",
            "dsn": "postgres://user:ExampleUrlsecret009@db.local:5432/ippbx",
        },
    ):
        raise ValueError("login failed password=hunter2 token=xyz123")

    records = _read_records(trace_file)
    assert len(records) == 1
    record = records[0]
    assert record["status"] == "error"
    assert record["attributes"]["error.type"] == "ValueError"
    message = record["attributes"]["error.message"]
    assert "login failed" in message
    assert "password=***" in message
    assert "token=***" in message
    assert "hunter2" not in message and "xyz123" not in message
    assert record["attributes"]["authorization"] == "***"
    assert "hunter2" not in record["attributes"]["dsn"]
    assert "***@db.local" in record["attributes"]["dsn"]
    assert record["error_message"] == message
    raw = trace_file.read_text(encoding="utf-8")
    assert "hunter2" not in raw and "xyz123" not in raw and "abcdefghijklmnop" not in raw


def test_trace_span_never_raises_on_broken_output_directory(tmp_path):
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("file", encoding="utf-8")
    configure_tracing(
        enabled=True, log_path=str(blocker / "traces.jsonl"), service_name="worker"
    )

    with trace_span("safe", {"value": 1}) as span:
        span.set_attribute("outcome", "passed")
        result = "ok"
    assert result == "ok"

    # 采集输出异常也不应吞掉业务异常。
    with pytest.raises(RuntimeError, match="business failure"):
        with trace_span("still-broken"):
            raise RuntimeError("business failure")


def test_trace_span_env_configuration_and_context_isolation_between_tasks(tmp_path):
    trace_file = tmp_path / "env-traces.jsonl"
    os.environ["IPPBX_TRACING_ENABLED"] = "true"
    os.environ["IPPBX_TRACE_LOG_PATH"] = str(trace_file)
    os.environ["IPPBX_SERVICE_NAME"] = "env-worker"
    try:
        assert is_tracing_enabled()

        async def _run():
            with trace_span("root"):
                async def child(name):
                    with trace_span(name):
                        await asyncio.sleep(0)

                await asyncio.gather(child("a"), child("b"))

        asyncio.run(_run())
    finally:
        for key in (
            "IPPBX_TRACING_ENABLED",
            "IPPBX_TRACE_LOG_PATH",
            "IPPBX_SERVICE_NAME",
        ):
            os.environ.pop(key, None)
        reset_tracing()

    records = _read_records(trace_file)
    assert len(records) == 3
    root = next(item for item in records if item["name"] == "root")
    children = [item for item in records if item["name"] in {"a", "b"}]
    assert len(children) == 2
    assert root["service.name"] == "env-worker"
    assert root["parent_span_id"] is None
    for child_record in children:
        assert child_record["parent_span_id"] == root["span_id"]
        assert child_record["trace_id"] == root["trace_id"]
        assert child_record["span_id"] != root["span_id"]


def test_sanitize_helpers_redact_common_credentials():
    text = sanitize_text(
        "Authorization: Bearer abcdefghijklmnop password=abc "
        "https://user:ExampleUrlsecret010@host/path?token=querysecret"
    )
    assert "abcdefghijklmnop" not in text
    assert "password=abc" not in text
    assert "password=***" in text
    assert "token=***" in text
    assert "user:***@host" in text

    attrs = sanitize_attributes(
        {
            "password": "p",
            "nested": {"api_key": "k", "ok": "value"},
            "items": [{"secret": "s"}, "plain"],
        }
    )
    assert attrs["password"] == "***"
    assert attrs["nested"]["api_key"] == "***"
    assert attrs["nested"]["ok"] == "value"
    assert attrs["items"][0]["secret"] == "***"
    assert attrs["items"][1] == "plain"
