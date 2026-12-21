"""「仅已激活用例参与执行」单元测试（全部 mock，不依赖数据库/Redis/SIP）

覆盖 app.workers.test_tasks._execute_test_suite_async 中的过滤逻辑：
- 非「已激活」用例写 SKIPPED 结果，不进入执行器
- skipped 计数写入 mark_completed / 完成事件 / 返回值
- 全部被跳过时批次不判为 PASSED
- 开关 execute_only_active_cases=False 时全部执行
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.models.test_case import CaseStatus, YesNo
from app.models.test_execution import ExecutionStatus
from app.models.test_result import ResultStatus
from app.workers import test_tasks

pytestmark = pytest.mark.unit


def _case(case_pk: int, status: CaseStatus, concurrent: bool = False):
    return SimpleNamespace(
        id=case_pk,
        case_id=f"TC-T-{case_pk:03d}",
        status=status,
        is_concurrent=YesNo.YES if concurrent else YesNo.NO,
    )


class FakeContext:
    instances: list["FakeContext"] = []

    def __init__(self, execution, repos, device_config=None):
        self.execution = execution
        self.add_result = AsyncMock()
        FakeContext.instances.append(self)


def _install(monkeypatch, cases: dict, *, only_active: bool = True, results=None):
    """安装 worker 依赖的全部 mock，返回 (repos, executor, bus, ctx_holder)。"""
    session = MagicMock()
    session.commit = AsyncMock()
    session.rollback = AsyncMock()
    session.close = AsyncMock()

    execution = SimpleNamespace(
        id=1, batch_id="BATCH-1", last_step_index=0,
        status=ExecutionStatus.RUNNING,
    )
    repos = MagicMock()
    repos.session = session
    repos.test_execution.get = AsyncMock(return_value=execution)
    repos.test_execution.mark_running = AsyncMock()
    repos.test_execution.update_checkpoint = AsyncMock()
    repos.test_execution.mark_completed = AsyncMock()
    repos.test_case.get = AsyncMock(side_effect=lambda pk: cases.get(pk))
    # 用例级设备解析：环境提供恰好一台设备（未绑定用例走唯一设备自动解析）
    device = SimpleNamespace(
        id=7, name="PBX-1", device_type="ippbx", ip_address="192.0.2.10",
        port=5060, sip_user="1001", sip_extension="1001",
        web_url="http://pbx", web_user="admin",
    )
    repos.device.get = AsyncMock(return_value=device)
    repos.device.list = AsyncMock(return_value=([device], 1))
    repos.device.decrypt_credentials = MagicMock(
        return_value={"sip_password": None, "web_password": None}
    )
    repos.resource_lease.acquire = AsyncMock(
        side_effect=lambda *args: SimpleNamespace(token=f"lease-{args[1]}")
    )
    repos.resource_lease.release = AsyncMock(return_value=True)

    registry = MagicMock()
    registry.setup_all = AsyncMock()
    registry.teardown_all = AsyncMock()
    registry.get = MagicMock(return_value=None)  # 无 SipTerminal，跳过 teardown_case

    executor = MagicMock()
    results = results or {}
    executor.execute_test_case = AsyncMock(
        side_effect=lambda tc, ctx, device_config=None: SimpleNamespace(
            status=results.get(tc.id, "passed")
        )
    )

    bus = MagicMock()
    bus.publish = AsyncMock()
    bus._redis = None

    settings = SimpleNamespace(execute_only_active_cases=only_active, max_concurrent_tests=4)

    FakeContext.instances = []
    monkeypatch.setattr(test_tasks, "_get_db_session", AsyncMock(return_value=session))
    monkeypatch.setattr(test_tasks, "Repositories", MagicMock(return_value=repos))
    monkeypatch.setattr("app.engine.plugin_registry.get_plugin_registry", lambda: registry)
    monkeypatch.setattr("app.engine.executor.TestExecutor", MagicMock(return_value=executor))
    monkeypatch.setattr("app.engine.executor.TestContext", FakeContext)
    monkeypatch.setattr("app.config.get_settings", lambda: settings)
    monkeypatch.setattr("app.events.event_bus.get_event_bus", lambda: bus)
    return repos, executor, bus


def _completed_kwargs(repos):
    call = repos.test_execution.mark_completed.await_args
    return call.args, call.kwargs


async def test_only_active_cases_are_executed(monkeypatch):
    cases = {
        1: _case(1, CaseStatus.ACTIVE),
        2: _case(2, CaseStatus.DRAFT),
        3: _case(3, CaseStatus.DEPRECATED),
        4: _case(4, CaseStatus.ACTIVE),
    }
    repos, executor, bus = _install(monkeypatch, cases)

    result = await test_tasks._execute_test_suite_async(1, [1, 2, 3, 4])

    executed = [c.args[0].id for c in executor.execute_test_case.await_args_list]
    assert executed == [1, 4]

    ctx = FakeContext.instances[0]
    skipped_calls = ctx.add_result.await_args_list
    assert [c.kwargs["test_case_id"] for c in skipped_calls] == [2, 3]
    for c in skipped_calls:
        assert c.kwargs["status"] == ResultStatus.SKIPPED
        assert c.kwargs["step_name"] == "case_not_active"
    assert "草稿" in skipped_calls[0].kwargs["error_message"]
    assert "已废弃" in skipped_calls[1].kwargs["error_message"]

    args, kwargs = _completed_kwargs(repos)
    assert args == (1, ExecutionStatus.PASSED)
    assert kwargs == {"passed": 2, "failed": 0, "error_count": 0, "skipped": 2}

    assert result["skipped"] == 2
    assert result["passed"] == 2
    payload = bus.publish.await_args.args[1]
    assert payload["skipped"] == 2 and payload["total"] == 4


async def test_checkpoint_counts_skipped_cases(monkeypatch):
    cases = {
        1: _case(1, CaseStatus.DRAFT),
        2: _case(2, CaseStatus.ACTIVE),
        3: _case(3, CaseStatus.ACTIVE),
    }
    repos, _, _ = _install(monkeypatch, cases)

    await test_tasks._execute_test_suite_async(1, [1, 2, 3])

    steps = [c.args[1] for c in repos.test_execution.update_checkpoint.await_args_list]
    # 1 个被跳过的用例先计入进度，随后两个已执行用例推进到 2、3
    assert steps == [2, 3]


async def test_all_cases_inactive_is_not_passed(monkeypatch):
    cases = {
        1: _case(1, CaseStatus.DRAFT),
        2: _case(2, CaseStatus.REVIEW),
    }
    repos, executor, _ = _install(monkeypatch, cases)

    result = await test_tasks._execute_test_suite_async(1, [1, 2])

    executor.execute_test_case.assert_not_awaited()
    args, kwargs = _completed_kwargs(repos)
    assert args == (1, ExecutionStatus.FAILED)
    assert kwargs == {"passed": 0, "failed": 0, "error_count": 0, "skipped": 2}
    assert result["status"] == ExecutionStatus.FAILED.value


async def test_missing_case_counts_as_error_not_skipped(monkeypatch):
    cases = {2: _case(2, CaseStatus.DRAFT)}  # case 1 不存在
    repos, _, _ = _install(monkeypatch, cases)

    await test_tasks._execute_test_suite_async(1, [1, 2])

    _, kwargs = _completed_kwargs(repos)
    assert kwargs == {"passed": 0, "failed": 0, "error_count": 1, "skipped": 1}


async def test_failed_active_case_marks_batch_failed(monkeypatch):
    cases = {
        1: _case(1, CaseStatus.ACTIVE),
        2: _case(2, CaseStatus.ACTIVE),
        3: _case(3, CaseStatus.DRAFT),
    }
    repos, _, _ = _install(monkeypatch, cases, results={2: "failed"})

    await test_tasks._execute_test_suite_async(1, [1, 2, 3])

    args, kwargs = _completed_kwargs(repos)
    assert args == (1, ExecutionStatus.FAILED)
    assert kwargs == {"passed": 1, "failed": 1, "error_count": 0, "skipped": 1}


async def test_concurrent_inactive_case_is_also_skipped(monkeypatch):
    cases = {
        1: _case(1, CaseStatus.ACTIVE, concurrent=True),
        2: _case(2, CaseStatus.DRAFT, concurrent=True),
    }
    repos, executor, _ = _install(monkeypatch, cases)

    await test_tasks._execute_test_suite_async(1, [1, 2])

    executed = [c.args[0].id for c in executor.execute_test_case.await_args_list]
    assert executed == [1]
    _, kwargs = _completed_kwargs(repos)
    assert kwargs["skipped"] == 1 and kwargs["passed"] == 1


async def test_switch_off_executes_all_cases(monkeypatch):
    cases = {
        1: _case(1, CaseStatus.ACTIVE),
        2: _case(2, CaseStatus.DRAFT),
    }
    repos, executor, _ = _install(monkeypatch, cases, only_active=False)

    await test_tasks._execute_test_suite_async(1, [1, 2])

    executed = [c.args[0].id for c in executor.execute_test_case.await_args_list]
    assert executed == [1, 2]
    FakeContext.instances[0].add_result.assert_not_awaited()
    args, kwargs = _completed_kwargs(repos)
    assert args == (1, ExecutionStatus.PASSED)
    assert kwargs["skipped"] == 0


def test_setting_defaults_to_enabled():
    from app.config import Settings

    assert Settings.model_fields["execute_only_active_cases"].default is True
