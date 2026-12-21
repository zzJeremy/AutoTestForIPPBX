"""执行提交服务单元测试（M10）

ExecutionService 来自 app/api/test_api.py 中 run_test / retry_execution 的业务逻辑，
任务投递与批次号生成通过注入替换，不依赖 Celery / 数据库。
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.errors import (
    ConflictError,
    DependencyUnavailableError,
    InvalidInputError,
    NotFoundError,
)
from app.models.test_execution import ExecutionStatus, TriggerType
from app.models.test_result import ResultStatus
from app.services.execution_service import (
    ENQUEUE_FAILED_MESSAGE,
    EnqueueFailedError,
    ExecutionControlResult,
    ExecutionService,
    SubmittedExecution,
)

pytestmark = pytest.mark.unit


def _repos(existing=None, case_ids=None):
    repos = MagicMock()
    repos.test_execution.create = AsyncMock(side_effect=lambda **kw: SimpleNamespace(id=42, **kw))
    repos.test_execution.get_by_batch_id = AsyncMock(return_value=existing)
    repos.test_execution.update_status = AsyncMock()
    repos.test_execution.update_checkpoint = AsyncMock()
    repos.test_result.list_case_ids_by_execution = AsyncMock(return_value=case_ids or [])
    repos.test_result.list_by_execution = AsyncMock(return_value=[])
    repos.device.get = AsyncMock(return_value=None)
    repos.device.list = AsyncMock(return_value=([], 0))
    repos.device.decrypt_credentials = MagicMock(
        return_value={"sip_password": None, "web_password": None}
    )
    repos.session.commit = AsyncMock()
    repos.session.execute = AsyncMock(return_value=SimpleNamespace(rowcount=1))
    return repos


def _service(repos, enqueue=None):
    return ExecutionService(repos, enqueue=enqueue or MagicMock(), new_batch_id=lambda: "EXEC-NEW")


# ---------------------------------------------------------------------------
# submit
# ---------------------------------------------------------------------------

async def test_submit_creates_execution_and_enqueues():
    repos = _repos()
    enqueue = MagicMock()

    result = await _service(repos, enqueue).submit([1, 2, 3], device_config={"a": 1}, triggered_by="bob", notes="n")

    assert result == SubmittedExecution("EXEC-NEW", 42, 3)
    kw = repos.test_execution.create.await_args.kwargs
    assert kw == {
        "batch_id": "EXEC-NEW",
        "status": ExecutionStatus.PENDING,
        "trigger_type": TriggerType.MANUAL,
        "triggered_by": "bob",
        "total_cases": 3,
        "device_config": {"a": 1},
        "notes": "n",
        "test_case_ids": [1, 2, 3],
        "plan_id": None,
    }
    enqueue.assert_called_once_with(execution_id=42, test_case_ids=[1, 2, 3], device_config={"a": 1})
    repos.session.commit.assert_awaited_once()


async def test_submit_commits_before_enqueue():
    repos = _repos()

    def enqueue(**kwargs):
        assert kwargs["execution_id"] == 42
        assert repos.session.commit.await_count == 1

    await _service(repos, enqueue).submit([1], device_config={"a": 1})


async def test_submit_without_device_selection_requires_configured_device():
    repos = _repos()

    with pytest.raises(InvalidInputError, match="未配置被测设备"):
        await _service(repos).submit([1], device_config={}, triggered_by=None)

    repos.device.list.assert_awaited_once_with(page=1, page_size=2)
    repos.test_execution.create.assert_not_awaited()


async def test_submit_without_device_id_uses_only_configured_device():
    repos = _repos()
    device = SimpleNamespace(
        id=7,
        name="PBX-1",
        device_type="ippbx",
        ip_address="192.0.2.10",
        port=5061,
        sip_user="1001",
        sip_extension="1001",
        web_url="https://pbx.example",
        web_user="admin",
    )
    repos.device.list = AsyncMock(return_value=([device], 1))
    repos.device.get = AsyncMock(return_value=device)
    repos.device.decrypt_credentials = MagicMock(
        return_value={"sip_password": "sip-secret", "web_password": "web-secret"}
    )
    enqueue = MagicMock()

    await _service(repos, enqueue).submit([1])

    resolved = repos.test_execution.create.await_args.kwargs["device_config"]
    assert resolved["device_id"] == 7
    assert resolved["sip_registrar"] == "192.0.2.10:5061"
    enqueue.assert_called_once_with(execution_id=42, test_case_ids=[1], device_config=resolved)


async def test_submit_without_device_id_rejects_multiple_devices():
    repos = _repos()
    repos.device.list = AsyncMock(return_value=([SimpleNamespace(id=1), SimpleNamespace(id=2)], 2))

    with pytest.raises(InvalidInputError, match="多台被测设备"):
        await _service(repos).submit([1])

    repos.test_execution.create.assert_not_awaited()


async def test_submit_with_device_id_resolves_db_config_before_enqueue():
    repos = _repos()
    device = SimpleNamespace(
        id=7,
        name="PBX-1",
        device_type="ippbx",
        ip_address="192.0.2.10",
        port=5061,
        sip_user="1001",
        sip_extension="1001",
        web_url="https://pbx.example",
        web_user="admin",
    )
    repos.device.get = AsyncMock(return_value=device)
    repos.device.decrypt_credentials = MagicMock(
        return_value={"sip_password": "sip-secret", "web_password": "web-secret"}
    )
    enqueue = MagicMock()

    result = await _service(repos, enqueue).submit(
        [1, 2],
        device_id=7,
        device_config={"port": 5090, "sip_password": "explicit-secret"},
    )

    assert result == SubmittedExecution("EXEC-NEW", 42, 2)
    repos.device.get.assert_awaited_once_with(7)
    repos.device.decrypt_credentials.assert_called_once_with(
        device,
        include_sip=False,
        include_web=True,
    )
    resolved = repos.test_execution.create.await_args.kwargs["device_config"]
    assert resolved["device_id"] == 7
    assert resolved["ip_address"] == "192.0.2.10"
    assert resolved["port"] == 5090
    assert resolved["sip_registrar"] == "192.0.2.10:5061"
    assert resolved["sip_password"] == "explicit-secret"
    assert resolved["web_password"] == "web-secret"
    enqueue.assert_called_once_with(
        execution_id=42,
        test_case_ids=[1, 2],
        device_config=resolved,
    )


async def test_submit_enqueue_failure_marks_error_and_raises():
    repos = _repos()
    enqueue = MagicMock(side_effect=ConnectionError("redis down"))

    with pytest.raises(EnqueueFailedError) as exc:
        await _service(repos, enqueue).submit([1], device_config={"a": 1})

    assert str(exc.value) == ENQUEUE_FAILED_MESSAGE
    assert exc.value.http_status == 503
    assert isinstance(exc.value, DependencyUnavailableError)
    repos.test_execution.update_status.assert_awaited_once_with(42, ExecutionStatus.ERROR)
    # 首次提交创建记录 + 标记 ERROR 后再提交。
    assert repos.session.commit.await_count == 2


async def test_submit_enqueue_failure_even_if_marking_fails():
    repos = _repos()
    repos.test_execution.update_status.side_effect = RuntimeError("db down")

    with pytest.raises(EnqueueFailedError):
        await _service(repos, MagicMock(side_effect=RuntimeError("x"))).submit(
            [1], device_config={"a": 1}
        )


# ---------------------------------------------------------------------------
# retry
# ---------------------------------------------------------------------------

async def test_retry_not_found():
    with pytest.raises(NotFoundError, match="Execution B-1 not found") as exc:
        await _service(_repos(existing=None)).retry("B-1")
    assert exc.value.http_status == 404


async def test_retry_without_results():
    repos = _repos(existing=SimpleNamespace(id=7, device_config=None), case_ids=[])
    with pytest.raises(InvalidInputError, match="无结果记录") as exc:
        await _service(repos).retry("B-1")
    assert exc.value.http_status == 400


@pytest.mark.parametrize("device_config", [{"registrar": "r"}, None])
async def test_retry_creates_new_batch_with_original_cases(device_config):
    original = SimpleNamespace(id=7, device_config=device_config)
    repos = _repos(existing=original, case_ids=[3, 1])
    enqueue = MagicMock()

    result = await _service(repos, enqueue).retry("B-1")

    assert result == SubmittedExecution("EXEC-NEW", 42, 2)
    kw = repos.test_execution.create.await_args.kwargs
    assert kw["triggered_by"] == "retry"
    assert kw["device_config"] == device_config
    assert kw["test_case_ids"] == [3, 1]
    assert kw["notes"] == "Retry of execution 7 (B-1)"
    enqueue.assert_called_once_with(execution_id=42, test_case_ids=[3, 1], device_config=device_config)
    repos.session.commit.assert_awaited_once()


async def test_retry_single_failed_case_preserves_original_device_config():
    device_config = {"device_id": "pbx-original", "registrar": "192.0.2.10"}
    original = SimpleNamespace(
        id=7,
        device_config=device_config,
        test_case_ids=[3, 1, 2],
    )
    repos = _repos(existing=original, case_ids=[3, 1, 2])
    repos.test_result.list_by_execution = AsyncMock(return_value=[
        SimpleNamespace(test_case_id=3, status=ResultStatus.FAILED),
        SimpleNamespace(test_case_id=1, status=ResultStatus.PASSED),
        SimpleNamespace(test_case_id=2, status=ResultStatus.PASSED),
    ])
    enqueue = MagicMock()

    result = await _service(repos, enqueue).retry("B-1", test_case_id=3)

    assert result == SubmittedExecution("EXEC-NEW", 42, 1)
    kw = repos.test_execution.create.await_args.kwargs
    assert kw["device_config"] is device_config
    assert kw["test_case_ids"] == [3]
    assert "test_case_id=3" in kw["notes"]
    enqueue.assert_called_once_with(
        execution_id=42, test_case_ids=[3], device_config=device_config
    )
    repos.device.get.assert_not_awaited()
    repos.device.decrypt_credentials.assert_not_called()


async def test_retry_only_failed_collects_latest_failed_errors_timeouts():
    original = SimpleNamespace(id=7, device_config={"device_id": 1}, test_case_ids=[3, 1, 2, 4])
    repos = _repos(existing=original, case_ids=[3, 1, 2, 4])
    # 结果按 ID 倒序返回；用例 3 有旧 failed + 新 passed，应判为通过不重试；
    # 用例 1 最新为 failed，用例 2 最新为 error，用例 4 为 skipped 不在失败集合。
    repos.test_result.list_by_execution = AsyncMock(return_value=[
        SimpleNamespace(id=20, test_case_id=3, status=ResultStatus.PASSED),
        SimpleNamespace(id=19, test_case_id=1, status=ResultStatus.FAILED),
        SimpleNamespace(id=18, test_case_id=2, status=ResultStatus.ERROR),
        SimpleNamespace(id=17, test_case_id=4, status=ResultStatus.SKIPPED),
        SimpleNamespace(id=16, test_case_id=3, status=ResultStatus.FAILED),
    ])
    enqueue = MagicMock()

    result = await _service(repos, enqueue).retry("B-1", only_failed=True)

    assert result == SubmittedExecution("EXEC-NEW", 42, 2)
    kw = repos.test_execution.create.await_args.kwargs
    assert kw["test_case_ids"] == [1, 2]
    assert kw["triggered_by"] == "retry"
    assert "Retry failed cases" in kw["notes"]
    enqueue.assert_called_once_with(
        execution_id=42, test_case_ids=[1, 2], device_config={"device_id": 1}
    )


async def test_retry_only_failed_includes_timeout_and_is_order_stable():
    original = SimpleNamespace(id=7, device_config=None, test_case_ids=[5, 6])
    repos = _repos(existing=original, case_ids=[5, 6])
    repos.test_result.list_by_execution = AsyncMock(return_value=[
        SimpleNamespace(id=12, test_case_id=6, status=ResultStatus.TIMEOUT),
        SimpleNamespace(id=11, test_case_id=5, status=ResultStatus.FAILED),
    ])

    result = await _service(repos).retry("B-1", only_failed=True)

    assert result.total_cases == 2
    assert repos.test_execution.create.await_args.kwargs["test_case_ids"] == [5, 6]


async def test_retry_only_failed_without_failures_returns_400():
    original = SimpleNamespace(id=7, device_config=None, test_case_ids=[1, 2])
    repos = _repos(existing=original, case_ids=[1, 2])
    repos.test_result.list_by_execution = AsyncMock(return_value=[
        SimpleNamespace(id=2, test_case_id=2, status=ResultStatus.PASSED),
        SimpleNamespace(id=1, test_case_id=1, status=ResultStatus.PASSED),
    ])

    with pytest.raises(InvalidInputError, match="没有失败/错误/超时用例") as exc:
        await _service(repos).retry("B-1", only_failed=True)
    assert exc.value.http_status == 400
    repos.test_execution.create.assert_not_awaited()


async def test_retry_rejects_conflicting_test_case_and_only_failed():
    original = SimpleNamespace(id=7, device_config=None, test_case_ids=[3, 1])
    repos = _repos(existing=original, case_ids=[3, 1])
    with pytest.raises(InvalidInputError, match="不能同时使用"):
        await _service(repos).retry("B-1", test_case_id=3, only_failed=True)
    repos.test_execution.create.assert_not_awaited()


async def test_retry_rejects_case_not_in_original_batch():
    original = SimpleNamespace(id=7, device_config=None, test_case_ids=[3, 1])
    repos = _repos(existing=original, case_ids=[3, 1])
    enqueue = MagicMock()

    with pytest.raises(InvalidInputError, match="不属于原批次"):
        await _service(repos, enqueue).retry("B-1", test_case_id=99)

    repos.test_execution.create.assert_not_awaited()
    enqueue.assert_not_called()


async def test_retry_rejects_case_that_did_not_fail():
    original = SimpleNamespace(id=7, device_config=None, test_case_ids=[3, 1])
    repos = _repos(existing=original, case_ids=[3, 1])
    repos.test_result.list_by_execution = AsyncMock(return_value=[
        SimpleNamespace(test_case_id=3, status=ResultStatus.PASSED),
        SimpleNamespace(test_case_id=1, status=ResultStatus.FAILED),
    ])

    with pytest.raises(InvalidInputError, match="没有失败结果"):
        await _service(repos).retry("B-1", test_case_id=3)


async def test_retry_enqueue_failure():
    repos = _repos(existing=SimpleNamespace(id=7, device_config=None), case_ids=[1])
    with pytest.raises(EnqueueFailedError):
        await _service(repos, MagicMock(side_effect=RuntimeError("x"))).retry("B-1")
    repos.test_execution.update_status.assert_awaited_once_with(42, ExecutionStatus.ERROR)
    assert repos.session.commit.await_count == 2


# ---------------------------------------------------------------------------
# pause / resume (F011)
# ---------------------------------------------------------------------------

def _active_execution(status=ExecutionStatus.RUNNING, **extra):
    values = dict(
        id=7,
        batch_id="B-1",
        status=status,
        device_config={"device_id": "pbx-1"},
        test_case_ids=[1, 2, 3],
        last_step_index=1,
        total_cases=3,
    )
    values.update(extra)
    return SimpleNamespace(**values)


async def test_pause_transitions_running_to_paused_without_touching_checkpoint():
    execution = _active_execution()
    repos = _repos(existing=execution)
    checkpoint_before = execution.last_step_index

    result = await _service(repos).pause("B-1")

    assert result == ExecutionControlResult("B-1", 7, "paused", checkpoint_before, True)
    repos.session.execute.assert_awaited_once()
    repos.session.commit.assert_awaited_once()
    repos.test_execution.update_checkpoint.assert_not_awaited()
    assert execution.last_step_index == checkpoint_before


async def test_pause_is_idempotent_when_already_paused():
    execution = _active_execution(ExecutionStatus.PAUSED)
    repos = _repos(existing=execution)

    result = await _service(repos).pause("B-1")

    assert result.changed is False
    assert result.status == "paused"
    repos.session.execute.assert_not_awaited()
    repos.session.commit.assert_not_awaited()


async def test_concurrent_pause_loser_returns_current_paused_state():
    execution = _active_execution()
    fresh = _active_execution(ExecutionStatus.PAUSED)
    repos = _repos(existing=execution)
    repos.session.execute.return_value = SimpleNamespace(rowcount=0)
    repos.test_execution.get_by_batch_id = AsyncMock(side_effect=[execution, fresh])

    result = await _service(repos).pause("B-1")

    assert result == ExecutionControlResult("B-1", 7, "paused", 1, False)


async def test_pause_rejects_terminal_execution():
    repos = _repos(existing=_active_execution(ExecutionStatus.PASSED))

    with pytest.raises(ConflictError):
        await _service(repos).pause("B-1")

    repos.session.execute.assert_not_awaited()


async def test_resume_requeues_same_execution_from_checkpoint():
    execution = _active_execution(ExecutionStatus.PAUSED)
    repos = _repos(existing=execution)
    enqueue = MagicMock()

    def enqueue_after_commit(**kwargs):
        assert repos.session.commit.await_count == 1
        assert kwargs["execution_id"] == 7

    enqueue.side_effect = enqueue_after_commit
    result = await _service(repos, enqueue).resume("B-1")

    assert result == ExecutionControlResult("B-1", 7, "running", 1, True)
    enqueue.assert_called_once_with(
        execution_id=7,
        test_case_ids=[1, 2, 3],
        device_config=execution.device_config,
    )
    assert execution.last_step_index == 1


async def test_resume_falls_back_to_result_case_ids_for_legacy_rows():
    execution = _active_execution(ExecutionStatus.PAUSED)
    del execution.test_case_ids
    repos = _repos(existing=execution, case_ids=[1, 2])
    enqueue = MagicMock()

    await _service(repos, enqueue).resume("B-1")

    enqueue.assert_called_once_with(
        execution_id=7,
        test_case_ids=[1, 2],
        device_config=execution.device_config,
    )


async def test_resume_is_idempotent_when_already_running():
    repos = _repos(existing=_active_execution(ExecutionStatus.RUNNING))
    enqueue = MagicMock()

    result = await _service(repos, enqueue).resume("B-1")

    assert result.changed is False
    assert result.status == "running"
    enqueue.assert_not_called()
    repos.session.execute.assert_not_awaited()


async def test_concurrent_resume_loser_does_not_enqueue_twice():
    execution = _active_execution(ExecutionStatus.PAUSED)
    fresh = _active_execution(ExecutionStatus.RUNNING)
    repos = _repos(existing=execution)
    repos.session.execute.return_value = SimpleNamespace(rowcount=0)
    repos.test_execution.get_by_batch_id = AsyncMock(side_effect=[execution, fresh])
    enqueue = MagicMock()

    result = await _service(repos, enqueue).resume("B-1")

    assert result == ExecutionControlResult("B-1", 7, "running", 1, False)
    enqueue.assert_not_called()


async def test_resume_enqueue_failure_restores_paused_and_checkpoint():
    execution = _active_execution(ExecutionStatus.PAUSED)
    repos = _repos(existing=execution)

    with pytest.raises(EnqueueFailedError):
        await _service(repos, MagicMock(side_effect=RuntimeError("redis down"))).resume("B-1")

    repos.test_execution.update_status.assert_awaited_once_with(7, ExecutionStatus.PAUSED)
    assert repos.session.commit.await_count == 2
    assert execution.last_step_index == 1


async def test_resume_without_case_ids_is_rejected():
    execution = _active_execution(ExecutionStatus.PAUSED, test_case_ids=None)
    repos = _repos(existing=execution, case_ids=[])

    with pytest.raises(InvalidInputError, match="无用例"):
        await _service(repos).resume("B-1")

    repos.session.execute.assert_not_awaited()
