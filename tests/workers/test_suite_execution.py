"""worker 批量执行拆分后的单元测试（M9）

拆分前后已用 4000 组随机场景对比：除下面这处修复外行为一致（见测试说明 M9 节）。
修复：部分用例 ID 找不到、但仍有可执行用例时，原实现把找不到的用例静默丢弃，
批次 total 与提交的用例数对不上，断点进度也少算。现在计为 error 并推进断点。
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from sqlalchemy.exc import InvalidRequestError

from app.core.errors import ResourceBusyError
from app.engine.executor import TestContext as _TestContext
from app.models.test_case import CaseStatus, YesNo
from app.models.test_execution import ExecutionStatus
from app.models.test_result import ResultStatus
from app.workers import test_tasks
from app.workers.test_tasks import _Checkpoint, _resume_point, _SuiteCounts

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# _SuiteCounts
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "result, field",
    [
        (SimpleNamespace(status="passed"), "passed"),
        (SimpleNamespace(status="failed"), "failed"),
        (SimpleNamespace(status="skipped"), "skipped"),
        (SimpleNamespace(status="error"), "errors"),
        (SimpleNamespace(status="timeout"), "errors"),
        (object(), "errors"),              # 没有 status
        (RuntimeError("boom"), "errors"),  # gather(return_exceptions=True) 返回的异常
    ],
)
def test_counts_add(result, field):
    counts = _SuiteCounts()
    counts.add(result)
    assert getattr(counts, field) == 1


@pytest.mark.parametrize(
    "counts, ok",
    [
        (_SuiteCounts(passed=1), True),
        (_SuiteCounts(passed=1, skipped=3), True),
        (_SuiteCounts(), False),                  # 全部跳过 / 没有执行
        (_SuiteCounts(passed=2, failed=1), False),
        (_SuiteCounts(passed=2, errors=1), False),
    ],
)
def test_counts_all_ok(counts, ok):
    assert counts.all_ok is ok


# ---------------------------------------------------------------------------
# _Checkpoint
# ---------------------------------------------------------------------------

async def test_checkpoint_advances_and_commits():
    repos = MagicMock()
    repos.test_execution.update_checkpoint = AsyncMock()
    session = MagicMock(commit=AsyncMock(), rollback=AsyncMock())
    cp = _Checkpoint(repos, session, 7, start=3)

    await cp.advance()
    await cp.advance()

    assert cp.index == 5
    assert [c.args for c in repos.test_execution.update_checkpoint.await_args_list] == [(7, 4), (7, 5)]
    assert session.commit.await_count == 2


async def test_checkpoint_failure_rolls_back_and_continues():
    repos = MagicMock()
    repos.test_execution.update_checkpoint = AsyncMock(side_effect=RuntimeError("db"))
    session = MagicMock(commit=AsyncMock(), rollback=AsyncMock())
    cp = _Checkpoint(repos, session, 1, start=0)

    await cp.advance()

    assert cp.index == 1
    session.rollback.assert_awaited_once()


async def test_recover_case_transaction_refreshes_expired_orm_objects():
    """rollback 后刷新 execution 与所有后续用例，避免 async 懒加载污染下一例。"""
    from sqlalchemy.ext.asyncio import AsyncSession

    session = MagicMock(spec=AsyncSession)
    session.rollback = AsyncMock()
    session.refresh = AsyncMock()
    repos = SimpleNamespace(session=session)
    execution = object()
    later_cases = [object(), object()]

    await test_tasks._recover_case_transaction(repos, execution, later_cases)

    session.rollback.assert_awaited_once()
    assert session.refresh.await_args_list == [
        call(execution), call(later_cases[0]), call(later_cases[1]),
    ]


# ---------------------------------------------------------------------------
# _resume_point
# ---------------------------------------------------------------------------

def test_resume_point_fresh_execution():
    ids, start, done = _resume_point(SimpleNamespace(last_step_index=0), 1, [1, 2, 3])
    assert (ids, start, done) == ([1, 2, 3], 0, None)


def test_resume_point_partial():
    ids, start, done = _resume_point(SimpleNamespace(last_step_index=2), 1, [1, 2, 3])
    assert (ids, start, done) == ([3], 2, None)


def test_resume_point_already_completed():
    ids, start, done = _resume_point(SimpleNamespace(last_step_index=5), 9, [1, 2, 3])
    assert done == {
        "execution_id": 9,
        "status": "skipped",
        "passed": 0, "failed": 0, "errors": 0,
        "total": 3,
        "resumed_from": 5,
    }


def test_resume_point_missing_attribute():
    ids, start, done = _resume_point(SimpleNamespace(), 1, [1])
    assert (ids, start, done) == ([1], 0, None)


# ---------------------------------------------------------------------------
# 端到端（全部 mock）
# ---------------------------------------------------------------------------

def _case(pk, status=CaseStatus.ACTIVE, concurrent=False, caller=None, callee=None):
    return SimpleNamespace(
        id=pk, case_id=f"TC-{pk}", status=status,
        is_concurrent=YesNo.YES if concurrent else YesNo.NO,
        caller_number=caller, callee_number=callee,
    )


class _Ctx:
    def __init__(self, execution, repos, device_config=None):
        self.execution = execution
        self.repos = repos
        self.device_config = device_config or {}
        self.add_result = AsyncMock()


def _install(monkeypatch, cases, results=None, last_step_index=0):
    session = MagicMock(commit=AsyncMock(), rollback=AsyncMock(), close=AsyncMock())
    case_sessions = []
    case_repos = []
    execution = SimpleNamespace(
        id=1,
        batch_id="B-1",
        last_step_index=last_step_index,
        status=ExecutionStatus.RUNNING,
        test_case_ids=None,
        device_config=None,
        passed_count=last_step_index,
        failed_count=0,
        error_count=0,
        skipped_count=0,
        total_cases=len(cases),
    )
    repos = MagicMock()
    repos.session = session
    repos.test_execution.get = AsyncMock(return_value=execution)
    repos.test_execution.mark_running = AsyncMock()
    repos.test_execution.update_checkpoint = AsyncMock()
    repos.test_execution.mark_completed = AsyncMock()
    repos.test_case.get = AsyncMock(side_effect=lambda pk: cases.get(pk))
    # 用例级设备解析（engine.case_devices → services.device_config）：
    # 环境提供恰好一台设备，未绑定用例在无执行级配置时走"唯一设备自动解析"。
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

    acquired = []

    def _acquire(resource_type, resource_id, exec_id, ttl):
        token = f"lease-{len(acquired) + 1}"
        acquired.append((resource_type, resource_id, exec_id, ttl, token))
        return SimpleNamespace(token=token)

    repos.resource_lease.acquire = AsyncMock(side_effect=_acquire)
    repos.resource_lease.release = AsyncMock(return_value=True)

    sip = MagicMock(begin_case=MagicMock(), teardown_case=AsyncMock())
    registry = MagicMock(setup_all=AsyncMock(), teardown_all=AsyncMock())
    registry.get = MagicMock(return_value=sip)

    results = results or {}
    executor = MagicMock()
    executor.execute_test_case = AsyncMock(
        side_effect=lambda tc, ctx, device_config=None: SimpleNamespace(
            status=results.get(tc.id, "passed")
        )
    )
    bus = MagicMock(publish=AsyncMock(), _redis=None)
    settings = SimpleNamespace(execute_only_active_cases=True, max_concurrent_tests=2)

    contexts = []

    def _context_factory(*args, **kwargs):
        ctx = _Ctx(*args, **kwargs)
        contexts.append(ctx)
        return ctx

    async def _get_session():
        case_session = MagicMock(
            commit=AsyncMock(), rollback=AsyncMock(), close=AsyncMock()
        )
        case_sessions.append(case_session)
        return case_session

    def _repositories(db_session):
        if db_session is session:
            return repos
        child_repos = MagicMock()
        child_repos.session = db_session
        child_repos.test_execution.get = AsyncMock(return_value=execution)
        case_repos.append(child_repos)
        return child_repos

    monkeypatch.setattr(test_tasks, "_get_db_session", AsyncMock(return_value=session))
    monkeypatch.setattr(test_tasks, "_get_case_db_session", AsyncMock(side_effect=_get_session))
    monkeypatch.setattr(test_tasks, "Repositories", MagicMock(side_effect=_repositories))
    monkeypatch.setattr("app.engine.plugin_registry.get_plugin_registry", lambda: registry)
    monkeypatch.setattr("app.engine.executor.TestExecutor", MagicMock(return_value=executor))
    monkeypatch.setattr("app.engine.executor.TestContext", _context_factory)
    monkeypatch.setattr("app.config.get_settings", lambda: settings)
    monkeypatch.setattr("app.events.event_bus.get_event_bus", lambda: bus)
    return SimpleNamespace(
        repos=repos, executor=executor, sip=sip, bus=bus,
        acquired=acquired, contexts=contexts, registry=registry,
        case_sessions=case_sessions, case_repos=case_repos,
    )


def _completed(env):
    call = env.repos.test_execution.mark_completed.await_args
    return call.args[1], call.kwargs


async def test_missing_cases_counted_even_when_others_run(monkeypatch):
    """回归（M9 修复）：3 个 ID 中 1 个找不到，原实现 total=2，现在 total=3"""
    env = _install(monkeypatch, {1: _case(1), 3: _case(3)})

    result = await test_tasks._execute_test_suite_async(1, [1, 2, 3])

    status, kwargs = _completed(env)
    assert status == ExecutionStatus.FAILED  # 有 error，不判通过
    assert kwargs == {"passed": 2, "failed": 0, "error_count": 1, "skipped": 0}
    assert result["errors"] == 1 and result["total"] == 3
    steps = [c.args[1] for c in env.repos.test_execution.update_checkpoint.await_args_list]
    assert steps == [2, 3]  # 找不到的用例先计入进度


async def test_sequential_then_concurrent_and_teardown_per_sequential_case(monkeypatch):
    env = _install(
        monkeypatch,
        {1: _case(1, concurrent=True), 2: _case(2), 3: _case(3)},
        results={3: "failed"},
    )

    await test_tasks._execute_test_suite_async(1, [1, 2, 3])

    order = [c.args[0].id for c in env.executor.execute_test_case.await_args_list]
    assert order == [2, 3, 1]  # 先顺序用例，再并发用例
    assert env.sip.teardown_case.await_count == 3  # 顺序与并发用例都逐例清理
    status, kwargs = _completed(env)
    assert kwargs == {"passed": 2, "failed": 1, "error_count": 0, "skipped": 0}


async def test_executor_exception_counts_as_error(monkeypatch):
    env = _install(monkeypatch, {1: _case(1), 2: _case(2, concurrent=True)})
    env.executor.execute_test_case.side_effect = RuntimeError("boom")

    await test_tasks._execute_test_suite_async(1, [1, 2])

    _, kwargs = _completed(env)
    assert kwargs["error_count"] == 2
    assert env.sip.teardown_case.await_count == 2  # 顺序/并发异常时也逐例清理


async def test_executor_exception_records_case_error_and_continues(monkeypatch):
    """单个用例异常落 ERROR 明细并继续，批次按既有结果正常收敛为 FAILED。"""
    env = _install(monkeypatch, {1: _case(1), 2: _case(2), 3: _case(3)})

    async def execute(tc, ctx, device_config=None):
        if tc.id == 1:
            raise TypeError("plugin method signature mismatch")
        return SimpleNamespace(status="passed")

    env.executor.execute_test_case.side_effect = execute

    result = await test_tasks._execute_test_suite_async(1, [1, 2, 3])

    assert [call.args[0].id for call in env.executor.execute_test_case.await_args_list] == [1, 2, 3]
    assert env.repos.session.rollback.await_count == 1
    error_calls = [
        call for call in env.contexts[0].add_result.await_args_list
        if call.kwargs.get("status") == ResultStatus.ERROR
    ]
    assert len(error_calls) == 1
    assert error_calls[0].kwargs["test_case_id"] == 1
    assert error_calls[0].kwargs["step_name"] == "case_error"
    assert "TypeError" in error_calls[0].kwargs["error_message"]
    status, kwargs = _completed(env)
    assert status == ExecutionStatus.FAILED
    assert kwargs == {"passed": 2, "failed": 0, "error_count": 1, "skipped": 0}
    assert result["status"] == "failed"
    assert result["errors"] == 1 and result["passed"] == 2


async def test_result_write_failure_rolls_back_before_recording_case_error(monkeypatch):
    """回归 EXEC-227：写结果失败后先 rollback，再用短 step_name 落错误并继续。"""
    env = _install(monkeypatch, {1: _case(1), 2: _case(2), 3: _case(3)})
    session = env.repos.session

    async def execute(tc, ctx, device_config=None):
        if tc.id == 1:
            calls = 0

            async def flaky_add_result(**kwargs):
                nonlocal calls
                calls += 1
                if calls == 1:
                    assert kwargs["step_name"] == "x" * 101
                    raise RuntimeError("value too long for type character varying(100)")
                # 错误结果必须在 rollback 后写入，且不能复用超长 step_name。
                assert session.rollback.await_count == 1
                assert kwargs["step_name"] == "case_error"
                assert kwargs["status"] == ResultStatus.ERROR
                return SimpleNamespace(**kwargs)

            ctx.add_result.side_effect = flaky_add_result
            await ctx.add_result(
                test_case_id=1,
                status=ResultStatus.PASSED,
                step_name="x" * 101,
            )
        return SimpleNamespace(status="passed")

    env.executor.execute_test_case.side_effect = execute

    result = await test_tasks._execute_test_suite_async(1, [1, 2, 3])

    assert [call.args[0].id for call in env.executor.execute_test_case.await_args_list] == [1, 2, 3]
    assert session.rollback.await_count == 1
    assert env.contexts[0].add_result.await_count == 2
    status, kwargs = _completed(env)
    assert status == ExecutionStatus.FAILED
    assert kwargs == {"passed": 2, "failed": 0, "error_count": 1, "skipped": 0}
    assert result["errors"] == 1


async def test_concurrent_case_exception_records_error_and_finishes_batch(monkeypatch):
    env = _install(
        monkeypatch,
        {1: _case(1, concurrent=True), 2: _case(2, concurrent=True)},
    )
    env.executor.execute_test_case.side_effect = [
        TypeError("concurrent plugin bug"),
        SimpleNamespace(status="passed"),
    ]

    result = await test_tasks._execute_test_suite_async(1, [1, 2])

    assert env.executor.execute_test_case.await_count == 2
    assert len(env.case_sessions) == 2
    assert env.case_sessions[0] is not env.case_sessions[1]
    assert env.case_sessions[0].rollback.await_count == 1
    assert env.case_sessions[0].close.await_count == 1
    assert env.case_sessions[1].commit.await_count == 1
    assert env.case_sessions[1].close.await_count == 1
    env.repos.session.rollback.assert_not_awaited()
    error_calls = [
        call for call in env.contexts[0].add_result.await_args_list
        if call.kwargs.get("status") == ResultStatus.ERROR
    ]
    assert len(error_calls) == 1
    assert error_calls[0].kwargs["test_case_id"] == 1
    assert error_calls[0].kwargs["step_name"] == "concurrent_error"
    status, kwargs = _completed(env)
    assert status == ExecutionStatus.FAILED
    assert kwargs == {"passed": 1, "failed": 0, "error_count": 1, "skipped": 0}
    assert result["passed"] == 1 and result["errors"] == 1


async def test_concurrent_sip_cases_overlap_and_teardown_each_case(monkeypatch):
    """F-15：并发 SIP 用例真正重叠，且成功/异常都按各自作用域逐例清理。"""
    from contextvars import ContextVar

    env = _install(
        monkeypatch,
        {1: _case(1, concurrent=True), 2: _case(2, concurrent=True)},
    )
    events = []
    active = 0
    max_active = 0
    task_case = ContextVar("task_case", default=None)
    both_started = asyncio.Event()
    started = set()

    async def execute(test_case, case_context, device_config=None):
        nonlocal active, max_active
        task_case.set(test_case.id)
        started.add(test_case.id)
        if len(started) == 2:
            both_started.set()
        events.append(("start", test_case.id))
        active += 1
        max_active = max(max_active, active)
        # 两例必须同时进入执行体（旧实现会在此处超时死锁）
        await asyncio.wait_for(both_started.wait(), timeout=1.0)
        active -= 1
        events.append(("end", test_case.id))
        if test_case.id == 1:
            raise RuntimeError("first SIP case failed")
        return SimpleNamespace(status="passed")

    async def teardown():
        events.append(("teardown", task_case.get()))

    env.executor.execute_test_case.side_effect = execute
    env.sip.teardown_case.side_effect = teardown

    result = await test_tasks._execute_test_suite_async(1, [1, 2])

    assert max_active == 2
    starts = [e for e in events if e[0] == "start"]
    first_end = next(i for i, e in enumerate(events) if e[0] == "end")
    assert sorted(starts) == [("start", 1), ("start", 2)]
    assert all(events.index(("start", case)) < first_end for case in (1, 2))
    for case in (1, 2):
        assert events.index(("end", case)) < events.index(("teardown", case))
    assert env.sip.begin_case.call_count == 2
    assert env.sip.teardown_case.await_count == 2
    assert result["passed"] == 1 and result["errors"] == 1


async def test_concurrent_result_flushes_are_isolated_per_case_session(monkeypatch):
    """回归 R2：两个用例同时写结果时，不能复用同一个 AsyncSession。"""
    execution = SimpleNamespace(
        id=1, batch_id="B-1", status=ExecutionStatus.RUNNING,
        last_step_index=0, passed_count=0, failed_count=0,
        error_count=0, skipped_count=0, total_cases=2,
    )

    def _session():
        db_session = MagicMock(
            commit=AsyncMock(), rollback=AsyncMock(), close=AsyncMock()
        )
        db_session._flushing = False
        db_session.flush_calls = 0

        async def flush():
            if db_session._flushing:
                raise InvalidRequestError("Session is already flushing")
            db_session._flushing = True
            db_session.flush_calls += 1
            try:
                # 让两个用例的 flush 真正重叠；共享 session 时第二例会报错。
                await asyncio.sleep(0)
            finally:
                db_session._flushing = False

        db_session.flush = flush
        return db_session

    def _repos(db_session):
        async def create(**kwargs):
            await db_session.flush()
            return SimpleNamespace(**kwargs)

        return SimpleNamespace(
            session=db_session,
            test_result=SimpleNamespace(create=create),
            test_execution=SimpleNamespace(
                get=AsyncMock(return_value=execution),
                update_checkpoint=AsyncMock(),
            ),
        )

    main_session = _session()
    main_repos = _repos(main_session)
    case_sessions = []

    async def _get_session():
        db_session = _session()
        case_sessions.append(db_session)
        return db_session

    monkeypatch.setattr(test_tasks, "_get_case_db_session", AsyncMock(side_effect=_get_session))
    monkeypatch.setattr(test_tasks, "Repositories", MagicMock(side_effect=_repos))

    started = 0
    both_started = asyncio.Event()
    used_contexts = []

    async def execute(test_case, case_context, device_config=None):
        nonlocal started
        used_contexts.append(case_context)
        started += 1
        if started == 2:
            both_started.set()
        await both_started.wait()
        await case_context.add_result(
            test_case_id=test_case.id,
            status=ResultStatus.PASSED,
            step_name="step",
        )
        case_context.device_config["expected_status"] = test_case.id
        return SimpleNamespace(status=ResultStatus.PASSED)

    cases = [_case(1, concurrent=True), _case(2, concurrent=True)]
    counts = _SuiteCounts()
    checkpoint = _Checkpoint(
        main_repos, main_session, 1, start=0, execution=execution, counts=counts
    )
    context = _TestContext(execution, main_repos, {"device_id": "pbx-1"})
    executor = SimpleNamespace(execute_test_case=execute)

    control = await test_tasks._run_concurrent(
        cases, executor, context, 2, counts, checkpoint, main_repos, 1
    )

    assert control is None
    assert counts.passed == 2 and counts.errors == 0
    assert checkpoint.index == 2
    assert len(case_sessions) == 2
    assert case_sessions[0] is not case_sessions[1]
    assert [ctx.repos.session for ctx in used_contexts] == case_sessions
    assert used_contexts[0] is not used_contexts[1]
    assert used_contexts[0].device_config is not used_contexts[1].device_config
    assert all(ctx.device_config is not context.device_config for ctx in used_contexts)
    for db_session in case_sessions:
        assert db_session.flush_calls == 1
        db_session.commit.assert_awaited_once()
        db_session.rollback.assert_not_awaited()
        db_session.close.assert_awaited_once()
    assert main_session.flush_calls == 0
    main_session.rollback.assert_not_awaited()
    assert main_repos.test_execution.update_checkpoint.await_args_list == [
        call(1, 1), call(1, 2),
    ]


async def test_batch_infrastructure_failure_still_marks_all_cases_error(monkeypatch):
    """错误结果也无法落库时属于批次级基础设施故障，保留整批 ERROR 兜底。"""
    env = _install(monkeypatch, {1: _case(1), 2: _case(2)})
    main_session = env.repos.session

    async def execute(tc, ctx, device_config=None):
        ctx.add_result.side_effect = RuntimeError("database unavailable")
        raise TypeError("case plugin bug")

    env.executor.execute_test_case.side_effect = execute

    err_execution = SimpleNamespace(
        id=1, batch_id="B-1", status=ExecutionStatus.RUNNING,
    )
    err_session = MagicMock(commit=AsyncMock(), rollback=AsyncMock())
    err_session.__aenter__ = AsyncMock(return_value=err_session)
    err_session.__aexit__ = AsyncMock(return_value=False)
    err_repos = MagicMock()
    err_repos.test_execution.get = AsyncMock(return_value=err_execution)
    err_repos.test_execution.mark_completed = AsyncMock()
    factory = MagicMock(return_value=err_session)

    monkeypatch.setattr(
        test_tasks,
        "Repositories",
        MagicMock(side_effect=lambda session: env.repos if session is main_session else err_repos),
    )
    monkeypatch.setattr(test_tasks, "_ensure_worker_engine", AsyncMock(return_value=factory))

    with pytest.raises(RuntimeError, match="database unavailable"):
        await test_tasks._execute_test_suite_async(1, [1, 2])

    env.repos.test_execution.mark_completed.assert_not_awaited()
    err_repos.test_execution.mark_completed.assert_awaited_once_with(
        1,
        ExecutionStatus.ERROR,
        passed=0,
        failed=0,
        error_count=2,
    )
    assert err_session.commit.await_count == 1


async def test_resume_skips_completed_cases(monkeypatch):
    env = _install(monkeypatch, {1: _case(1), 2: _case(2), 3: _case(3)}, last_step_index=2)

    await test_tasks._execute_test_suite_async(1, [1, 2, 3])

    assert [c.args[0].id for c in env.executor.execute_test_case.await_args_list] == [3]
    assert [c.args[1] for c in env.repos.test_execution.update_checkpoint.await_args_list] == [3]


async def test_completion_event_published(monkeypatch):
    env = _install(monkeypatch, {1: _case(1)})

    await test_tasks._execute_test_suite_async(1, [1])

    channel, payload = env.bus.publish.await_args.args
    assert channel == "execution:progress"
    assert payload["type"] == "completed" and payload["status"] == "passed"
    assert payload["batch_id"] == "B-1" and payload["total"] == 1


async def test_cancelled_execution_skips_remaining_and_preserves_status(monkeypatch):
    env = _install(monkeypatch, {1: _case(1), 2: _case(2)})
    running = env.repos.test_execution.get.return_value
    cancelled = SimpleNamespace(
        id=1, batch_id="B-1", last_step_index=0,
        status=ExecutionStatus.CANCELLED,
    )
    # 启动时 RUNNING；第一次用例前发现 CANCELLED；收尾再确认一次。
    env.repos.test_execution.get = AsyncMock(
        side_effect=[running, cancelled, cancelled]
    )

    result = await test_tasks._execute_test_suite_async(1, [1, 2])

    env.executor.execute_test_case.assert_not_awaited()
    status, kwargs = _completed(env)
    assert status == ExecutionStatus.CANCELLED
    assert kwargs["skipped"] == 2
    assert result["status"] == "cancelled"
    assert result["skipped"] == 2
    assert env.repos.test_execution.update_checkpoint.await_count == 2


# ---------------------------------------------------------------------------
# Pause / resume (F011)
# ---------------------------------------------------------------------------

def test_execution_status_has_paused_value():
    assert ExecutionStatus.PAUSED.value == "paused"


async def test_pause_at_case_boundary_preserves_checkpoint_and_counts(monkeypatch):
    """暂停请求在当前用例完成后生效：不执行下一用例，不写终态。"""
    env = _install(monkeypatch, {1: _case(1), 2: _case(2), 3: _case(3)})
    running = env.repos.test_execution.get.return_value
    paused = SimpleNamespace(**{**vars(running), "status": ExecutionStatus.PAUSED})
    env.repos.test_execution.get = AsyncMock(
        side_effect=[running, running, paused, paused]
    )

    result = await test_tasks._execute_test_suite_async(1, [1, 2, 3])

    assert [c.args[0].id for c in env.executor.execute_test_case.await_args_list] == [1]
    assert [c.args[1] for c in env.repos.test_execution.update_checkpoint.await_args_list] == [1]
    env.repos.test_execution.mark_completed.assert_not_awaited()
    assert result["status"] == "paused"
    assert result["passed"] == 1 and result["total"] == 3
    assert running.last_step_index == 1
    assert running.passed_count == 1
    assert env.bus.publish.await_args.args[1]["type"] == "paused"


async def test_pause_before_first_case_keeps_existing_checkpoint(monkeypatch):
    env = _install(
        monkeypatch, {1: _case(1), 2: _case(2)}, last_step_index=1
    )
    running = env.repos.test_execution.get.return_value
    paused = SimpleNamespace(**{**vars(running), "status": ExecutionStatus.PAUSED})
    env.repos.test_execution.get = AsyncMock(side_effect=[running, paused, paused])

    result = await test_tasks._execute_test_suite_async(1, [1, 2])

    env.executor.execute_test_case.assert_not_awaited()
    env.repos.test_execution.mark_completed.assert_not_awaited()
    assert result["status"] == "paused"
    assert running.last_step_index == 1


async def test_resume_uses_checkpoint_and_restores_previous_counts(monkeypatch):
    env = _install(
        monkeypatch,
        {1: _case(1), 2: _case(2), 3: _case(3)},
        results={3: "failed"},
        last_step_index=1,
    )

    result = await test_tasks._execute_test_suite_async(1, [1, 2, 3])

    assert [c.args[0].id for c in env.executor.execute_test_case.await_args_list] == [2, 3]
    assert [c.args[1] for c in env.repos.test_execution.update_checkpoint.await_args_list] == [2, 3]
    status, kwargs = _completed(env)
    assert status == ExecutionStatus.FAILED
    assert kwargs == {"passed": 2, "failed": 1, "error_count": 0, "skipped": 0}
    assert result["passed"] == 2 and result["total"] == 3


async def test_resume_after_last_case_finalizes_without_reexecuting(monkeypatch):
    env = _install(
        monkeypatch,
        {1: _case(1), 2: _case(2)},
        last_step_index=2,
    )

    result = await test_tasks._execute_test_suite_async(1, [1, 2])

    env.executor.execute_test_case.assert_not_awaited()
    status, kwargs = _completed(env)
    assert status == ExecutionStatus.PASSED
    assert kwargs == {"passed": 2, "failed": 0, "error_count": 0, "skipped": 0}
    assert result["status"] == "passed"


async def test_worker_started_while_paused_does_not_run_or_complete(monkeypatch):
    env = _install(monkeypatch, {1: _case(1)})
    env.repos.test_execution.get.return_value.status = ExecutionStatus.PAUSED

    result = await test_tasks._execute_test_suite_async(1, [1])

    env.executor.execute_test_case.assert_not_awaited()
    env.repos.test_execution.mark_completed.assert_not_awaited()
    assert result["status"] == "paused"


async def test_concurrent_group_pauses_only_after_inflight_cases_finish(monkeypatch):
    env = _install(
        monkeypatch,
        {1: _case(1, concurrent=True), 2: _case(2, concurrent=True)},
    )
    running = env.repos.test_execution.get.return_value

    async def complete_then_pause(tc, ctx, device_config=None):
        running.status = ExecutionStatus.PAUSED
        return SimpleNamespace(status="passed")

    env.executor.execute_test_case.side_effect = complete_then_pause

    result = await test_tasks._execute_test_suite_async(1, [1, 2])

    assert env.executor.execute_test_case.await_count == 2
    assert [c.args[1] for c in env.repos.test_execution.update_checkpoint.await_args_list] == [1, 2]
    env.repos.test_execution.mark_completed.assert_not_awaited()
    assert result["status"] == "paused"
    assert running.passed_count == 2


async def test_mixed_sequential_concurrent_resume_has_no_duplicate_or_missing(monkeypatch):
    """N007：原始 [并发,顺序] 交错时，checkpoint 按实际执行顺序切片。"""
    cases = {
        1: _case(1, concurrent=True),
        2: _case(2),
        3: _case(3, concurrent=True),
        4: _case(4),
    }
    env = _install(monkeypatch, cases, results={3: "failed"})
    running = env.repos.test_execution.get.return_value
    paused = SimpleNamespace(**{**vars(running), "status": ExecutionStatus.PAUSED})
    env.repos.test_execution.get = AsyncMock(
        side_effect=[running, running, paused, paused]
    )

    first = await test_tasks._execute_test_suite_async(1, [1, 2, 3, 4])

    assert first["status"] == "paused"
    assert running.test_case_ids == [2, 4, 1, 3]
    assert [c.args[0].id for c in env.executor.execute_test_case.await_args_list] == [2]
    assert [c.args[1] for c in env.repos.test_execution.update_checkpoint.await_args_list] == [1]

    running.status = ExecutionStatus.RUNNING
    env.repos.test_execution.get = AsyncMock(return_value=running)
    second = await test_tasks._execute_test_suite_async(1, running.test_case_ids)

    executed = [c.args[0].id for c in env.executor.execute_test_case.await_args_list]
    assert executed == [2, 4, 1, 3]
    assert len(executed) == len(set(executed)) == 4
    assert [c.args[1] for c in env.repos.test_execution.update_checkpoint.await_args_list] == [1, 2, 3, 4]
    status, kwargs = _completed(env)
    assert status == ExecutionStatus.FAILED
    assert kwargs == {"passed": 3, "failed": 1, "error_count": 0, "skipped": 0}
    assert second["total"] == 4


# ---------------------------------------------------------------------------
# 0B.5 资源租约
# ---------------------------------------------------------------------------

def test_lease_resources_dedup_device_and_extensions():
    cases = [
        _case(1, caller="100", callee="200"),
        _case(2, caller="100", callee="300"),
        _case(3, caller=None, callee=None),
    ]

    resources = test_tasks._lease_resources({"device_id": "pbx-1"}, cases)

    assert resources == [
        ("device", "pbx-1:sip-ua"),
        ("extension", "100"),
        ("extension", "200"),
        ("extension", "300"),
    ]


def test_lease_resources_includes_case_bound_devices():
    """多设备对呼：用例级绑定的主叫/被叫侧设备（含嵌套 callee_device）纳入租约"""
    cases = [_case(1, caller="100", callee="200")]

    resources = test_tasks._lease_resources(
        {"device_id": "pbx-1"},
        cases,
        {1: {"device_id": "pbx-2", "callee_device": {"device_id": "pbx-3"}}},
    )

    assert resources == [
        ("device", "pbx-1:sip-ua"),
        ("device", "pbx-2:sip-ua"),
        ("device", "pbx-3:sip-ua"),
        ("extension", "100"),
        ("extension", "200"),
    ]


async def test_unresolvable_case_device_marks_skipped(monkeypatch):
    """用例设备解析失败：该用例记 SKIPPED（device_unresolved），不阻断批次"""
    case = _case(1, caller="100", callee="200")

    def _boom(repos, tc, *, default_config=None):
        from app.core.errors import InvalidInputError

        raise InvalidInputError("多台被测设备且未指定执行设备")

    monkeypatch.setattr(
        "app.engine.case_devices.resolve_case_device_config", _boom
    )
    env = _install(monkeypatch, {1: case})
    env.repos.session.commit = AsyncMock()

    await test_tasks._execute_test_suite_async(1, [1], device_config={"device_id": "pbx-1"})

    skipped = [
        kw for kw in env.contexts[0].add_result.await_args_list
        if kw.kwargs.get("step_name") == "device_unresolved"
    ]
    assert skipped, "应记录 device_unresolved 的 SKIPPED 结果"
    env.executor.execute_test_case.assert_not_awaited()





def test_lease_resources_use_fine_grained_device_resources():
    """跨批租约细化：按设备资源键(web/capacity/analog-port/sip-call)而非整设备。"""
    web_case = SimpleNamespace(
        id=201,
        steps={"format": "flow-v1", "nodes": [
            {"type": "action", "action": "web_sub", "params": {"sub_action": "查询"}},
        ]},
    )
    capacity_case = SimpleNamespace(
        id=202,
        steps={"format": "flow-v1", "nodes": [
            {"type": "action", "action": "capacity_load", "params": {"codec": "g711a"}},
        ]},
    )
    call_case = SimpleNamespace(
        id=203,
        steps={"format": "flow-v1", "nodes": [
            {"type": "action", "action": "call",
             "params": {"from_ua": "633100", "callee": "633200"}},
        ]},
    )
    analog_case = SimpleNamespace(
        id=204,
        steps={"format": "flow-v1", "nodes": [
            {"type": "action", "action": "analog_case",
             "params": {"scenario": "fxs_inbound_answer", "port": 0}},
        ]},
    )
    web_res = test_tasks._lease_resources({"device_id": "pbx-1"}, [web_case])
    assert ("device", "pbx-1:web") in web_res
    assert ("device", "pbx-1") not in web_res
    cap_res = test_tasks._lease_resources({"device_id": "pbx-1"}, [capacity_case])
    assert ("device", "pbx-1:capacity") in cap_res
    call_res = test_tasks._lease_resources({"device_id": "pbx-1"}, [call_case])
    assert ("device", "pbx-1:sip-call:3") in call_res
    analog_res = test_tasks._lease_resources({"device_id": "pbx-1"}, [analog_case])
    assert ("device", "pbx-1:analog-port:0") in analog_res
    # 不同车道资源不相交（web vs capacity 可跨批并行）
    assert set(web_res).isdisjoint(set(cap_res))


async def test_batch_acquires_device_and_extension_leases(monkeypatch):
    env = _install(
        monkeypatch,
        {1: _case(1, caller="100", callee="200"), 2: _case(2, caller="100", callee="300")},
    )

    await test_tasks._execute_test_suite_async(1, [1, 2], device_config={"device_id": "pbx-1"})

    assert [(a[0], a[1]) for a in env.acquired] == [
        ("device", "pbx-1:sip-ua"),
        ("extension", "100"),
        ("extension", "200"),
        ("extension", "300"),
    ]
    assert all(a[2] == 1 for a in env.acquired)


async def test_leases_released_on_success(monkeypatch):
    env = _install(monkeypatch, {1: _case(1, caller="100", callee="200")})

    await test_tasks._execute_test_suite_async(1, [1], device_config={"device_id": "pbx-1"})

    released = [c.args[0] for c in env.repos.resource_lease.release.await_args_list]
    assert released == ["lease-1", "lease-2", "lease-3"]


async def test_leases_released_on_failure(monkeypatch):
    env = _install(monkeypatch, {1: _case(1, caller="100", callee="200")})
    env.registry.teardown_all.side_effect = RuntimeError("boom")
    monkeypatch.setattr(
        test_tasks, "_ensure_worker_engine", AsyncMock(side_effect=RuntimeError("no db"))
    )

    with pytest.raises(RuntimeError, match="boom"):
        await test_tasks._execute_test_suite_async(
            1, [1], device_config={"device_id": "pbx-1"}
        )

    released = [c.args[0] for c in env.repos.resource_lease.release.await_args_list]
    assert released == ["lease-1", "lease-2", "lease-3"]


async def test_lease_conflict_marks_cases_skipped_and_does_not_execute(monkeypatch):
    env = _install(monkeypatch, {1: _case(1, caller="100", callee="200"), 2: _case(2)})
    env.repos.resource_lease.acquire = AsyncMock(
        side_effect=ResourceBusyError("资源 device:pbx-1 正被执行 9 占用")
    )

    result = await test_tasks._execute_test_suite_async(
        1, [1, 2], device_config={"device_id": "pbx-1"}
    )

    env.executor.execute_test_case.assert_not_awaited()
    env.repos.resource_lease.release.assert_not_awaited()
    status, kwargs = _completed(env)
    assert status == ExecutionStatus.FAILED
    assert kwargs["skipped"] == 2
    assert result["skipped"] == 2
    skipped_calls = env.contexts[0].add_result.await_args_list
    assert [c.kwargs["step_name"] for c in skipped_calls] == ["resource_busy", "resource_busy"]


async def test_paused_and_cancelled_paths_increment_execution_metrics(monkeypatch):
    from app.core import metrics as metrics_module
    from app.core.metrics import MetricsCollector

    collector = MetricsCollector()
    monkeypatch.setattr(metrics_module, "_default_collector", collector)

    paused_env = _install(monkeypatch, {1: _case(1)})
    paused_env.repos.test_execution.get.return_value.status = ExecutionStatus.PAUSED
    paused_result = await test_tasks._execute_test_suite_async(1, [1])
    assert paused_result["status"] == "paused"

    env = _install(monkeypatch, {1: _case(1), 2: _case(2)})
    running = env.repos.test_execution.get.return_value
    cancelled = SimpleNamespace(
        id=1, batch_id="B-1", last_step_index=0,
        status=ExecutionStatus.CANCELLED,
    )
    env.repos.test_execution.get = AsyncMock(side_effect=[running, cancelled, cancelled])
    cancelled_result = await test_tasks._execute_test_suite_async(1, [1, 2])
    assert cancelled_result["status"] == "cancelled"

    output = collector.render()
    assert 'ippbx_executions_total{status="paused"} 1' in output
    assert 'ippbx_executions_total{status="cancelled"} 1' in output
