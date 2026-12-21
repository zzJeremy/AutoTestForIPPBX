"""worker 执行边界的追踪 span 集成测试（无 DB/网络依赖）。"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core import metrics as metrics_module
from app.core import tracing
from app.core.metrics import MetricsCollector
from app.models.test_case import CaseStatus, YesNo
from app.models.test_execution import ExecutionStatus
from app.models.test_result import ResultStatus
from app.workers import test_tasks
from app.workers.test_tasks import _Checkpoint, _SuiteCounts

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _fresh_metrics_and_tracing(monkeypatch):
    fresh = MetricsCollector(start_time=time.time() - 2)
    monkeypatch.setattr(metrics_module, "_default_collector", fresh)
    monkeypatch.setattr(test_tasks, "_last_snapshot_monotonic", 0.0)
    tracing.reset_tracing()
    yield
    tracing.reset_tracing()


def _case(pk, concurrent=False):
    return SimpleNamespace(
        id=pk,
        case_id=f"TC-{pk}",
        status=CaseStatus.ACTIVE,
        is_concurrent=YesNo.YES if concurrent else YesNo.NO,
        caller_number=None,
        callee_number=None,
    )


def _execution():
    return SimpleNamespace(
        id=1,
        batch_id="B-1",
        status=ExecutionStatus.RUNNING,
        last_step_index=0,
        passed_count=0,
        failed_count=0,
        error_count=0,
        skipped_count=0,
        total_cases=3,
    )


def _read_records(path):
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


async def test_suite_and_sequential_case_spans_share_trace_and_parent(
    monkeypatch, tmp_path
):
    trace_file = tmp_path / "traces.jsonl"
    settings = SimpleNamespace(
        tracing_enabled=True,
        trace_log_path=str(trace_file),
        data_dir=str(tmp_path),
        metrics_snapshot_dir="",
    )
    monkeypatch.setattr("app.config.get_settings", lambda: settings)

    async def fake_impl(execution_id, test_case_ids, device_config=None):
        execution = _execution()
        session = MagicMock(commit=AsyncMock(), rollback=AsyncMock(), close=AsyncMock())
        repos = SimpleNamespace(
            session=session,
            test_execution=SimpleNamespace(
                get=AsyncMock(return_value=execution),
                update_checkpoint=AsyncMock(),
            ),
        )
        counts = _SuiteCounts()
        checkpoint = _Checkpoint(repos, session, execution_id, start=0)
        context = SimpleNamespace(add_result=AsyncMock())

        async def execute(test_case, case_context, device_config=None):
            if test_case.id == 2:
                raise RuntimeError("boom password=hunter2")
            return SimpleNamespace(status=ResultStatus.PASSED)

        await test_tasks._run_sequential(
            [_case(1), _case(2)],
            SimpleNamespace(execute_test_case=execute),
            context,
            None,
            counts,
            checkpoint,
            repos,
            execution_id,
        )
        return {"execution_id": execution_id, "status": "failed"}

    monkeypatch.setattr(test_tasks, "_execute_test_suite_async_impl", fake_impl)

    result = await test_tasks._execute_test_suite_async(7, [1, 2])

    assert result["status"] == "failed"
    records = _read_records(trace_file)
    assert len(records) == 3
    suite = next(item for item in records if item["name"] == "test_suite")
    cases = [item for item in records if item["name"] == "test_case"]
    assert len(cases) == 2

    assert suite["parent_span_id"] is None
    assert suite["service.name"] == "worker"
    assert suite["status"] == "error"
    assert suite["attributes"]["execution_id"] == 7
    assert suite["attributes"]["case_count"] == 2
    assert suite["attributes"]["outcome"] == "failed"

    by_case = {item["attributes"]["case_id"]: item for item in cases}
    assert set(by_case) == {"TC-1", "TC-2"}
    passed = by_case["TC-1"]
    failed = by_case["TC-2"]
    assert passed["attributes"]["test_case_id"] == 1
    assert passed["attributes"]["outcome"] == "passed"
    assert passed["status"] == "ok"
    assert failed["attributes"]["outcome"] == "error"
    assert failed["status"] == "error"
    assert "hunter2" not in json.dumps(failed)
    assert "password=***" in failed["error_message"]

    for case_record in cases:
        assert case_record["trace_id"] == suite["trace_id"]
        assert case_record["parent_span_id"] == suite["span_id"]
        assert case_record["attributes"]["duration_ms"] >= 0
        assert case_record["service.name"] == "worker"


async def test_concurrent_case_spans_emit_with_parent_and_error_outcome(
    monkeypatch, tmp_path
):
    trace_file = tmp_path / "concurrent-traces.jsonl"
    tracing.configure_tracing(
        enabled=True, log_path=str(trace_file), service_name="worker"
    )
    execution = _execution()
    main_session = MagicMock(commit=AsyncMock(), rollback=AsyncMock(), close=AsyncMock())

    def _repos_factory(db_session):
        return SimpleNamespace(
            session=db_session,
            test_result=SimpleNamespace(
                create=AsyncMock(side_effect=lambda **kw: SimpleNamespace(**kw))
            ),
            test_execution=SimpleNamespace(
                get=AsyncMock(return_value=execution),
                update_checkpoint=AsyncMock(),
            ),
        )

    async def _get_case_session():
        return MagicMock(commit=AsyncMock(), rollback=AsyncMock(), close=AsyncMock())

    monkeypatch.setattr(
        test_tasks, "_get_case_db_session", AsyncMock(side_effect=_get_case_session)
    )
    monkeypatch.setattr(
        test_tasks, "Repositories", MagicMock(side_effect=_repos_factory)
    )
    main_repos = SimpleNamespace(
        session=main_session,
        test_result=SimpleNamespace(
            create=AsyncMock(side_effect=lambda **kw: SimpleNamespace(**kw))
        ),
        test_execution=SimpleNamespace(
            get=AsyncMock(return_value=execution),
            update_checkpoint=AsyncMock(),
        ),
    )

    async def execute(test_case, case_context, device_config=None):
        if test_case.id == 2:
            raise RuntimeError("concurrent boom")
        return SimpleNamespace(status=ResultStatus.PASSED)

    from app.engine.executor import TestContext

    counts = _SuiteCounts()
    checkpoint = _Checkpoint(
        main_repos, main_session, 1, start=0, execution=execution, counts=counts
    )
    context = TestContext(execution, main_repos, {})

    with tracing.trace_span("suite-parent") as parent:
        control = await test_tasks._run_concurrent(
            [_case(1, concurrent=True), _case(2, concurrent=True)],
            SimpleNamespace(execute_test_case=execute),
            context,
            2,
            counts,
            checkpoint,
            main_repos,
            1,
        )

    assert control is None
    assert counts.passed == 1 and counts.errors == 1
    records = _read_records(trace_file)
    root = next(item for item in records if item["name"] == "suite-parent")
    cases = [item for item in records if item["name"] == "test_case"]
    assert len(cases) == 2
    assert root["parent_span_id"] is None
    by_case = {item["attributes"]["case_id"]: item for item in cases}
    assert by_case["TC-1"]["attributes"]["outcome"] == "passed"
    assert by_case["TC-2"]["attributes"]["outcome"] == "error"
    assert by_case["TC-2"]["status"] == "error"
    assert "concurrent boom" in by_case["TC-2"]["error_message"]
    for case_record in cases:
        assert case_record["parent_span_id"] == parent.span_id
        assert case_record["trace_id"] == root["trace_id"]
        assert case_record["trace_id"] == parent.trace_id


async def test_tracing_disabled_missing_dir_and_default_path_never_break(
    monkeypatch, tmp_path
):
    impl = AsyncMock(return_value={"execution_id": 1, "status": "passed"})
    monkeypatch.setattr(test_tasks, "_execute_test_suite_async_impl", impl)

    # 默认关闭：不创建文件、不报错。
    trace_file = tmp_path / "traces.jsonl"
    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: SimpleNamespace(
            tracing_enabled=False,
            trace_log_path=str(trace_file),
            data_dir=str(tmp_path),
            metrics_snapshot_dir="",
        ),
    )
    result = await test_tasks._execute_test_suite_async(1, [1, 2])
    assert result["status"] == "passed"
    assert not trace_file.exists()

    # 输出路径不可写：追踪静默失败，执行结果不受影响。
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: SimpleNamespace(
            tracing_enabled=True,
            trace_log_path=str(blocker / "traces.jsonl"),
            data_dir=str(tmp_path),
            metrics_snapshot_dir="",
        ),
    )
    result = await test_tasks._execute_test_suite_async(2, [1])
    assert result["status"] == "passed"

    # trace_log_path 为空时落到 data_dir/logs/traces.jsonl。
    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: SimpleNamespace(
            tracing_enabled=True,
            trace_log_path="",
            data_dir=str(tmp_path),
            metrics_snapshot_dir="",
        ),
    )
    result = await test_tasks._execute_test_suite_async(3, [1])
    assert result["status"] == "passed"
    default_path = tmp_path / "logs" / "traces.jsonl"
    assert default_path.exists()
    records = _read_records(default_path)
    assert [item["name"] for item in records] == ["test_suite"]
    assert records[0]["status"] == "ok"
    assert records[0]["attributes"]["outcome"] == "passed"

    # 业务异常仍原样抛出（追踪不吞异常），且 span 记录 error。
    async def failing_impl(*args, **kwargs):
        raise RuntimeError("suite exploded")

    monkeypatch.setattr(test_tasks, "_execute_test_suite_async_impl", failing_impl)
    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: SimpleNamespace(
            tracing_enabled=True,
            trace_log_path=str(tmp_path / "error-traces.jsonl"),
            data_dir=str(tmp_path),
            metrics_snapshot_dir="",
        ),
    )
    with pytest.raises(RuntimeError, match="suite exploded"):
        await test_tasks._execute_test_suite_async(4, [1])
    error_records = _read_records(tmp_path / "error-traces.jsonl")
    assert error_records[0]["status"] == "error"
    assert error_records[0]["attributes"]["outcome"] == "error"
