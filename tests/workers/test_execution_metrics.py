"""R-07 执行业务指标集成测试（worker 用例/批次计数，无 DB/网络依赖）。"""

from __future__ import annotations

import os
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core import metrics as metrics_module
from app.core.metrics import MetricsCollector, load_snapshots, snapshot_path
from app.models.test_case import CaseStatus, YesNo
from app.models.test_execution import ExecutionStatus
from app.models.test_result import ResultStatus
from app.workers import test_tasks
from app.workers.test_tasks import _Checkpoint, _SuiteCounts

pytestmark = pytest.mark.unit


@pytest.fixture
def collector(monkeypatch):
    fresh = MetricsCollector(start_time=time.time() - 2)
    monkeypatch.setattr(metrics_module, "_default_collector", fresh)
    return fresh


def _case(pk):
    return SimpleNamespace(
        id=pk,
        case_id=f"TC-{pk}",
        status=CaseStatus.ACTIVE,
        is_concurrent=YesNo.NO,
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
        total_cases=8,
    )


def _repos(execution):
    session = MagicMock(commit=AsyncMock(), rollback=AsyncMock(), close=AsyncMock())
    repos = SimpleNamespace(
        session=session,
        test_execution=SimpleNamespace(
            get=AsyncMock(return_value=execution),
            update_checkpoint=AsyncMock(),
        ),
    )
    return repos, session


async def test_sequential_execution_counts_each_case_status(collector):
    execution = _execution()
    repos, session = _repos(execution)
    counts = _SuiteCounts()
    checkpoint = _Checkpoint(repos, session, 1, start=0)
    context = SimpleNamespace(add_result=AsyncMock())

    async def execute(test_case, case_context, device_config=None):
        if test_case.id == 5:
            raise RuntimeError("boom")
        return {
            1: SimpleNamespace(status=ResultStatus.PASSED),
            2: SimpleNamespace(status="failed"),
            3: SimpleNamespace(status="timeout"),
            4: SimpleNamespace(status="inconclusive"),
            6: SimpleNamespace(status="skipped"),
            7: SimpleNamespace(status="mystery"),
            8: SimpleNamespace(),  # 无 status 视为未知 -> other
        }[test_case.id]

    executor = SimpleNamespace(execute_test_case=execute)
    cases = [_case(pk) for pk in range(1, 9)]

    control = await test_tasks._run_sequential(
        cases, executor, context, None, counts, checkpoint, repos, 1
    )

    assert control is None
    assert counts.passed == 1 and counts.failed == 1
    assert counts.errors == 4  # exception + timeout + mystery + missing status
    assert counts.skipped == 1 and counts.inconclusive == 1
    output = collector.render()
    assert 'ippbx_execution_cases_total{status="passed"} 1' in output
    assert 'ippbx_execution_cases_total{status="failed"} 1' in output
    assert 'ippbx_execution_cases_total{status="timeout"} 1' in output
    assert 'ippbx_execution_cases_total{status="inconclusive"} 1' in output
    assert 'ippbx_execution_cases_total{status="error"} 1' in output
    assert 'ippbx_execution_cases_total{status="skipped"} 1' in output
    assert 'ippbx_execution_cases_total{status="other"} 2' in output
    assert 'ippbx_execution_cases_total{status="mystery"}' not in output


async def test_concurrent_execution_counts_each_case_status(collector, monkeypatch):
    from app.engine.executor import TestContext

    execution = _execution()
    main_session = MagicMock(commit=AsyncMock(), rollback=AsyncMock(), close=AsyncMock())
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
    case_sessions = []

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
        session = MagicMock(commit=AsyncMock(), rollback=AsyncMock(), close=AsyncMock())
        case_sessions.append(session)
        return session

    monkeypatch.setattr(
        test_tasks, "_get_case_db_session", AsyncMock(side_effect=_get_case_session)
    )
    monkeypatch.setattr(
        test_tasks, "Repositories", MagicMock(side_effect=_repos_factory)
    )

    async def execute(test_case, case_context, device_config=None):
        if test_case.id == 3:
            raise RuntimeError("concurrent boom")
        return {
            1: SimpleNamespace(status=ResultStatus.PASSED),
            2: SimpleNamespace(status="failed"),
            4: SimpleNamespace(status="timeout"),
            5: SimpleNamespace(status="skipped"),
            6: SimpleNamespace(status="inconclusive"),
            7: SimpleNamespace(status="unexpected"),
        }[test_case.id]

    executor = SimpleNamespace(execute_test_case=execute)
    cases = [_case(pk) for pk in range(1, 8)]
    counts = _SuiteCounts()
    checkpoint = _Checkpoint(
        main_repos, main_session, 1, start=0, execution=execution, counts=counts
    )
    context = TestContext(execution, main_repos, {})

    control = await test_tasks._run_concurrent(
        cases, executor, context, 4, counts, checkpoint, main_repos, 1
    )

    assert control is None
    assert len(case_sessions) == 7
    assert counts.passed == 1 and counts.failed == 1 and counts.errors == 3
    assert counts.skipped == 1 and counts.inconclusive == 1
    output = collector.render()
    assert 'ippbx_execution_cases_total{status="passed"} 1' in output
    assert 'ippbx_execution_cases_total{status="failed"} 1' in output
    assert 'ippbx_execution_cases_total{status="error"} 1' in output
    assert 'ippbx_execution_cases_total{status="timeout"} 1' in output
    assert 'ippbx_execution_cases_total{status="skipped"} 1' in output
    assert 'ippbx_execution_cases_total{status="inconclusive"} 1' in output
    assert 'ippbx_execution_cases_total{status="other"} 1' in output
    assert 'ippbx_execution_cases_total{status="unexpected"}' not in output


async def test_finalize_execution_increments_terminal_execution_metrics(collector, monkeypatch):
    publish = AsyncMock()
    monkeypatch.setattr(
        "app.events.event_bus.get_event_bus", lambda: SimpleNamespace(publish=publish)
    )
    repos = MagicMock()
    repos.test_execution.mark_completed = AsyncMock()
    session = MagicMock(commit=AsyncMock())
    execution = SimpleNamespace(batch_id="B-1")
    counts = _SuiteCounts(passed=1)

    for status in (
        ExecutionStatus.PASSED,
        ExecutionStatus.FAILED,
        ExecutionStatus.CANCELLED,
    ):
        await test_tasks._finalize_execution(
            repos, session, execution, 1, status, counts, 1
        )

    assert repos.test_execution.mark_completed.await_count == 3
    assert session.commit.await_count == 3
    assert publish.await_count == 3
    output = collector.render()
    assert 'ippbx_executions_total{status="passed"} 1' in output
    assert 'ippbx_executions_total{status="failed"} 1' in output
    assert 'ippbx_executions_total{status="cancelled"} 1' in output


async def test_finalize_skips_metric_when_execution_already_terminal(collector, monkeypatch):
    publish = AsyncMock()
    monkeypatch.setattr(
        "app.events.event_bus.get_event_bus", lambda: SimpleNamespace(publish=publish)
    )
    repos = MagicMock()
    repos.test_execution.mark_completed = AsyncMock()
    session = MagicMock(commit=AsyncMock())
    execution = SimpleNamespace(batch_id="B-1", status=ExecutionStatus.PASSED)

    await test_tasks._finalize_execution(
        repos, session, execution, 1, ExecutionStatus.PASSED, _SuiteCounts(passed=1), 1
    )

    output = collector.render()
    assert 'ippbx_executions_total{status="passed"}' not in output


async def test_finalize_does_not_count_execution_when_commit_fails(collector):
    repos = MagicMock()
    repos.test_execution.mark_completed = AsyncMock()
    session = MagicMock(commit=AsyncMock(side_effect=RuntimeError("db down")))

    with pytest.raises(RuntimeError, match="db down"):
        await test_tasks._finalize_execution(
            repos, session, SimpleNamespace(batch_id="B-1"), 1,
            ExecutionStatus.PASSED, _SuiteCounts(passed=1), 1,
        )

    output = collector.render()
    assert 'ippbx_executions_total{status="passed"}' not in output


async def test_broken_collector_never_breaks_case_execution_or_finalize(
    collector, monkeypatch
):
    class _BrokenCollector:
        def inc_execution_case(self, status):
            raise RuntimeError("metrics down")

        def inc_execution(self, status):
            raise RuntimeError("metrics down")

    monkeypatch.setattr(metrics_module, "get_metrics", lambda: _BrokenCollector())

    execution = _execution()
    repos, session = _repos(execution)
    counts = _SuiteCounts()
    checkpoint = _Checkpoint(repos, session, 1, start=0)
    context = SimpleNamespace(add_result=AsyncMock())

    async def execute(test_case, case_context, device_config=None):
        if test_case.id == 2:
            raise RuntimeError("boom")
        return SimpleNamespace(status=ResultStatus.PASSED)

    control = await test_tasks._run_sequential(
        [_case(1), _case(2)],
        SimpleNamespace(execute_test_case=execute),
        context,
        None,
        counts,
        checkpoint,
        repos,
        1,
    )
    assert control is None
    assert counts.passed == 1 and counts.errors == 1
    assert context.add_result.await_count == 1

    publish = AsyncMock()
    monkeypatch.setattr(
        "app.events.event_bus.get_event_bus", lambda: SimpleNamespace(publish=publish)
    )
    repos2 = MagicMock()
    repos2.test_execution.mark_completed = AsyncMock()
    session2 = MagicMock(commit=AsyncMock())
    await test_tasks._finalize_execution(
        repos2, session2, SimpleNamespace(batch_id="B-1"), 1,
        ExecutionStatus.PASSED, _SuiteCounts(passed=1), 1,
    )
    repos2.test_execution.mark_completed.assert_awaited_once()
    session2.commit.assert_awaited_once()
    publish.assert_awaited_once()


async def test_broken_metrics_getter_never_breaks_execution(collector, monkeypatch):
    def _raise():
        raise RuntimeError("metrics unavailable")

    monkeypatch.setattr(metrics_module, "get_metrics", _raise)
    repos, session = _repos(_execution())
    counts = _SuiteCounts()
    checkpoint = _Checkpoint(repos, session, 1, start=0)
    context = SimpleNamespace(add_result=AsyncMock())

    async def execute(test_case, case_context, device_config=None):
        return SimpleNamespace(status=ResultStatus.PASSED)

    control = await test_tasks._run_sequential(
        [_case(1)],
        SimpleNamespace(execute_test_case=execute),
        context,
        None,
        counts,
        checkpoint,
        repos,
        1,
    )
    assert control is None
    assert counts.passed == 1


async def test_worker_writes_snapshot_for_execution_counters(collector, monkeypatch, tmp_path):
    settings = SimpleNamespace(
        metrics_snapshot_dir=str(tmp_path),
        tracing_enabled=False,
        trace_log_path="",
        data_dir=str(tmp_path),
    )
    monkeypatch.setattr("app.config.get_settings", lambda: settings)
    monkeypatch.setattr(test_tasks, "_last_snapshot_monotonic", 0.0)

    execution = _execution()
    repos, session = _repos(execution)
    counts = _SuiteCounts()
    checkpoint = _Checkpoint(repos, session, 1, start=0)
    context = SimpleNamespace(add_result=AsyncMock())

    async def execute(test_case, case_context, device_config=None):
        return SimpleNamespace(status=ResultStatus.PASSED if test_case.id == 1 else "failed")

    control = await test_tasks._run_sequential(
        [_case(1), _case(2)],
        SimpleNamespace(execute_test_case=execute),
        context,
        None,
        counts,
        checkpoint,
        repos,
        1,
    )
    assert control is None

    expected_path = snapshot_path(tmp_path, "worker")
    assert expected_path.exists()
    snapshots = load_snapshots(tmp_path, max_age_seconds=120)
    assert len(snapshots) == 1
    snapshot = snapshots[0]
    assert snapshot["pid"] == os.getpid()
    assert snapshot["service"] == "worker"
    assert snapshot["metrics"]["execution_cases"] == {"failed": 1, "passed": 1}

    publish = AsyncMock()
    monkeypatch.setattr(
        "app.events.event_bus.get_event_bus", lambda: SimpleNamespace(publish=publish)
    )
    repos2 = MagicMock()
    repos2.test_execution.mark_completed = AsyncMock()
    session2 = MagicMock(commit=AsyncMock())
    await test_tasks._finalize_execution(
        repos2, session2, SimpleNamespace(batch_id="B-1"), 1,
        ExecutionStatus.FAILED, counts, 2,
    )
    snapshots = load_snapshots(tmp_path, max_age_seconds=120)
    assert snapshots[0]["metrics"]["executions"] == {"failed": 1}
    assert snapshots[0]["metrics"]["execution_cases"] == {"failed": 1, "passed": 1}


async def test_worker_snapshot_failure_or_disabled_never_breaks(
    collector, monkeypatch, tmp_path
):
    monkeypatch.setattr(test_tasks, "_last_snapshot_monotonic", 0.0)

    # 未配置（空目录）时禁用，不写文件也不抛错。
    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: SimpleNamespace(metrics_snapshot_dir="", data_dir=str(tmp_path)),
    )
    test_tasks._inc_case_metric("passed")
    assert collector.snapshot()["metrics"]["execution_cases"] == {"passed": 1}
    assert list(tmp_path.glob("*.json")) == []

    # 配置读取异常时静默降级。
    def broken_settings():
        raise RuntimeError("settings unavailable")

    monkeypatch.setattr("app.config.get_settings", broken_settings)
    test_tasks._inc_case_metric("failed")
    assert collector.snapshot()["metrics"]["execution_cases"] == {
        "passed": 1,
        "failed": 1,
    }

    # 快照目录不可写（父路径是普通文件）时，写入失败但不影响计数与执行。
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: SimpleNamespace(metrics_snapshot_dir=str(blocker), data_dir=str(tmp_path)),
    )
    assert test_tasks._write_metrics_snapshot(force=True) is None
    test_tasks._inc_case_metric("passed")
    assert collector.snapshot()["metrics"]["execution_cases"]["passed"] == 2

    # 执行路径在快照写失败时仍正常完成。
    execution = _execution()
    repos, session = _repos(execution)
    counts = _SuiteCounts()
    checkpoint = _Checkpoint(repos, session, 1, start=0)
    context = SimpleNamespace(add_result=AsyncMock())

    async def execute(test_case, case_context, device_config=None):
        return SimpleNamespace(status=ResultStatus.PASSED)

    control = await test_tasks._run_sequential(
        [_case(1)],
        SimpleNamespace(execute_test_case=execute),
        context,
        None,
        counts,
        checkpoint,
        repos,
        1,
    )
    assert control is None
    assert counts.passed == 1
