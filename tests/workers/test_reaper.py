"""reap_stale_executions 单元测试（全部 mock，不依赖数据库/Redis）"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.models.test_execution import ExecutionStatus
from app.workers import test_tasks


def _execution(
    exec_id: int,
    status: ExecutionStatus,
    *,
    batch_id: str | None = None,
    notes: str | None = None,
    created_at: datetime | None = None,
    start_time: datetime | None = None,
    checkpoint_at: datetime | None = None,
    **extra,
):
    return SimpleNamespace(
        id=exec_id,
        batch_id=batch_id or f"BATCH-{exec_id}",
        status=status,
        notes=notes,
        created_at=created_at,
        start_time=start_time,
        checkpoint_at=checkpoint_at,
        passed_count=extra.pop("passed_count", 1),
        failed_count=extra.pop("failed_count", 2),
        error_count=extra.pop("error_count", 3),
        skipped_count=extra.pop("skipped_count", 4),
        total_cases=extra.pop("total_cases", 10),
        **extra,
    )


class FakeExecutionRepo:
    def __init__(self, executions):
        self.executions = list(executions)
        self.updated = {}
        self.fail_ids = set()
        self.list_stale_calls = []

    async def list_stale(self, statuses, stale_seconds, now=None):
        self.list_stale_calls.append((list(statuses), dict(stale_seconds)))
        return list(self.executions)

    async def update(self, exec_id, **fields):
        if exec_id in self.fail_ids:
            raise RuntimeError(f"update failed for {exec_id}")
        execution = next(e for e in self.executions if e.id == exec_id)
        for key, value in fields.items():
            setattr(execution, key, value)
        self.updated[exec_id] = fields
        return execution


def _install_worker_mocks(monkeypatch, repo):
    session = MagicMock()
    session.commit = AsyncMock()
    session.rollback = AsyncMock()
    session.close = AsyncMock()

    repos = MagicMock()
    repos.test_execution = repo

    bus = MagicMock()
    bus.publish = AsyncMock()

    monkeypatch.setattr(test_tasks, "_get_db_session", AsyncMock(return_value=session))
    monkeypatch.setattr(test_tasks, "Repositories", MagicMock(return_value=repos))
    monkeypatch.setattr("app.events.event_bus.get_event_bus", lambda: bus)
    return session, bus


async def _reap(pending=600, running=3600):
    return await test_tasks._reap_stale_executions_async(
        pending_stale_seconds=pending,
        running_stale_seconds=running,
    )


@pytest.mark.asyncio
async def test_reaps_pending_and_running_over_threshold(monkeypatch):
    now = datetime.now(timezone.utc)
    pending = _execution(
        1,
        ExecutionStatus.PENDING,
        notes="old pending",
        created_at=now - timedelta(seconds=700),
    )
    running = _execution(
        2,
        ExecutionStatus.RUNNING,
        notes=None,
        created_at=now - timedelta(seconds=10000),
        start_time=now - timedelta(seconds=8000),
        checkpoint_at=now - timedelta(seconds=4000),
    )
    repo = FakeExecutionRepo([pending, running])
    session, bus = _install_worker_mocks(monkeypatch, repo)

    result = await _reap(pending=600, running=3600)

    assert result["count"] == 2
    assert {item["id"] for item in result["reaped"]} == {1, 2}
    assert {item["previous_status"] for item in result["reaped"]} == {"pending", "running"}

    pending_fields = repo.updated[1]
    assert pending_fields["status"] == ExecutionStatus.ERROR
    assert pending_fields["end_time"].tzinfo is not None
    assert pending_fields["duration"] >= 700
    assert pending_fields["notes"] == "old pending [reaper] stale PENDING > 600s"
    assert "passed_count" not in pending_fields
    assert "failed_count" not in pending_fields
    assert "error_count" not in pending_fields
    assert "total_cases" not in pending_fields

    running_fields = repo.updated[2]
    assert running_fields["status"] == ExecutionStatus.ERROR
    assert running_fields["duration"] >= 8000
    assert running_fields["notes"].endswith("[reaper] stale RUNNING > 3600s")

    assert session.commit.await_count == 2
    assert bus.publish.await_count == 2
    channel, payload = bus.publish.await_args_list[0].args
    assert channel == "execution:progress"
    assert payload["type"] == "completed"
    assert payload["execution_id"] == 1
    assert payload["batch_id"] == "BATCH-1"
    assert payload["status"] == "error"
    assert payload["previous_status"] == "pending"


@pytest.mark.asyncio
async def test_fresh_and_terminal_executions_untouched(monkeypatch):
    now = datetime.now(timezone.utc)
    executions = [
        _execution(
            1,
            ExecutionStatus.PENDING,
            created_at=now - timedelta(seconds=60),
        ),
        _execution(
            2,
            ExecutionStatus.RUNNING,
            created_at=now - timedelta(seconds=60),
            start_time=now - timedelta(seconds=60),
            checkpoint_at=now - timedelta(seconds=60),
        ),
        _execution(
            3,
            ExecutionStatus.ERROR,
            created_at=now - timedelta(days=30),
            start_time=now - timedelta(days=30),
            end_time=now - timedelta(days=30),
        ),
        _execution(
            4,
            ExecutionStatus.PASSED,
            created_at=now - timedelta(days=30),
            start_time=now - timedelta(days=30),
            end_time=now - timedelta(days=29),
        ),
        # 略低于阈值也不应处理（必须严格超过阈值）
        _execution(
            5,
            ExecutionStatus.PENDING,
            created_at=now - timedelta(seconds=590),
        ),
    ]
    repo = FakeExecutionRepo(executions)
    session, bus = _install_worker_mocks(monkeypatch, repo)

    result = await _reap(pending=600, running=3600)

    assert result == {"reaped": [], "count": 0}
    assert repo.updated == {}
    session.commit.assert_not_awaited()
    bus.publish.assert_not_awaited()


@pytest.mark.asyncio
async def test_resume_stale_uses_stored_case_plan_when_no_results(monkeypatch):
    """worker 在首个用例写结果前被杀：resume 必须按 execution.test_case_ids 续跑，不能误标 ERROR。"""
    execution = _execution(
        42,
        ExecutionStatus.RUNNING,
        checkpoint_at=datetime.now(timezone.utc),
        test_case_ids=[3, 1, 2],
        device_config={"device_id": 7},
        last_step_index=0,
    )
    session = MagicMock(commit=AsyncMock(), rollback=AsyncMock(), close=AsyncMock())
    repos = MagicMock()
    repos.test_execution.list_stale_running = AsyncMock(return_value=[execution])
    repos.test_execution.get = AsyncMock(return_value=execution)
    repos.test_execution.update_checkpoint = AsyncMock()
    repos.test_execution.update_status = AsyncMock()
    repos.test_result.list_case_ids_by_execution = AsyncMock(return_value=[])
    monkeypatch.setattr(test_tasks, "_get_db_session", AsyncMock(return_value=session))
    monkeypatch.setattr(test_tasks, "Repositories", MagicMock(return_value=repos))
    monkeypatch.setattr(test_tasks, "run_async", lambda coro: coro)
    delay = MagicMock()
    monkeypatch.setattr(test_tasks, "execute_test_suite", SimpleNamespace(delay=delay))

    result = await test_tasks.resume_stale_executions(stale_seconds=0)

    assert result["count"] == 1
    delay.assert_called_once_with(
        execution_id=42, test_case_ids=[3, 1, 2],
        device_config={"device_id": 7},
    )
    repos.test_execution.update_status.assert_not_awaited()
    repos.test_execution.update_checkpoint.assert_awaited_once_with(42, 0)
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_no_case_ids_does_not_raise(monkeypatch):
    now = datetime.now(timezone.utc)
    execution = _execution(
        9,
        ExecutionStatus.PENDING,
        created_at=now - timedelta(seconds=601),
    )
    assert not hasattr(execution, "case_ids")
    repo = FakeExecutionRepo([execution])
    _install_worker_mocks(monkeypatch, repo)

    result = await _reap(pending=600, running=3600)

    assert result["count"] == 1
    assert result["reaped"][0]["id"] == 9


@pytest.mark.asyncio
async def test_single_failure_does_not_block_others(monkeypatch):
    now = datetime.now(timezone.utc)
    executions = [
        _execution(
            i,
            ExecutionStatus.PENDING,
            created_at=now - timedelta(seconds=1000 + i),
        )
        for i in (1, 2, 3)
    ]
    repo = FakeExecutionRepo(executions)
    repo.fail_ids = {1}
    session, bus = _install_worker_mocks(monkeypatch, repo)

    result = await _reap(pending=600, running=3600)

    assert result["count"] == 2
    assert {item["id"] for item in result["reaped"]} == {2, 3}
    assert set(repo.updated) == {2, 3}
    session.rollback.assert_awaited_once()
    assert session.commit.await_count == 2
    assert bus.publish.await_count == 2


@pytest.mark.asyncio
async def test_second_run_is_idempotent(monkeypatch):
    now = datetime.now(timezone.utc)
    executions = [
        _execution(
            i,
            ExecutionStatus.PENDING,
            created_at=now - timedelta(seconds=1000 + i),
        )
        for i in (1, 2)
    ]
    repo = FakeExecutionRepo(executions)
    session, bus = _install_worker_mocks(monkeypatch, repo)

    first = await _reap(pending=600, running=3600)
    second = await _reap(pending=600, running=3600)

    assert first["count"] == 2
    assert second == {"reaped": [], "count": 0}
    assert set(repo.updated) == {1, 2}
    assert session.commit.await_count == 2
    assert bus.publish.await_count == 2


@pytest.mark.asyncio
async def test_publish_failure_does_not_affect_status_convergence(monkeypatch):
    now = datetime.now(timezone.utc)
    execution = _execution(
        7,
        ExecutionStatus.RUNNING,
        created_at=now - timedelta(seconds=7200),
        start_time=now - timedelta(seconds=7000),
        checkpoint_at=now - timedelta(seconds=5000),
    )
    repo = FakeExecutionRepo([execution])
    session, bus = _install_worker_mocks(monkeypatch, repo)
    bus.publish.side_effect = RuntimeError("redis down")

    result = await _reap(pending=600, running=3600)

    assert result["count"] == 1
    assert repo.updated[7]["status"] == ExecutionStatus.ERROR
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_duration_never_negative(monkeypatch):
    now = datetime.now(timezone.utc)
    execution = _execution(
        8,
        ExecutionStatus.RUNNING,
        created_at=now - timedelta(seconds=10000),
        # checkpoint 很旧（判定 stale），但 start_time 在未来（异常数据）
        checkpoint_at=now - timedelta(seconds=5000),
        start_time=now + timedelta(seconds=100),
    )
    repo = FakeExecutionRepo([execution])
    _install_worker_mocks(monkeypatch, repo)

    result = await _reap(pending=600, running=3600)

    assert result["count"] == 1
    assert repo.updated[8]["duration"] == 0
