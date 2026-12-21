"""F-15：并发 SIP 用例重叠执行与插件作用域隔离测试。"""

import asyncio
from contextvars import ContextVar
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.engine.executor import TestContext
from app.models.test_case import YesNo
from app.models.test_execution import ExecutionStatus
from app.models.test_result import ResultStatus
from app.workers import test_tasks
from app.workers.test_tasks import _Checkpoint, _SuiteCounts

pytestmark = pytest.mark.unit


def _case(pk, concurrent=True):
    return SimpleNamespace(
        id=pk,
        case_id=f"TC-{pk}",
        is_concurrent=YesNo.YES if concurrent else YesNo.NO,
        caller_number=None,
        callee_number=None,
    )


class _FakeSipPlugin:
    """按真实 SipTerminalPlugin 的 ContextVar/owner 契约模拟并发隔离。"""

    def __init__(self):
        self._resources: ContextVar = ContextVar("fake_sip_resources", default=None)
        self._terminals: dict[str, dict] = {}
        self._terminal_owners: dict[str, dict] = {}
        self.events: list[tuple] = []
        self.teardown_terminals: list[frozenset] = []

    def begin_case(self) -> None:
        current = self._resources.get()
        if current is not None and current["active"]:
            raise RuntimeError("SIP case scope already active")
        self._resources.set({"terminals": set(), "active": True})
        self.events.append(("begin",))

    def claim(self, ua_id: str) -> None:
        resources = self._resources.get()
        owner = self._terminal_owners.get(ua_id)
        if owner is not None and owner is not resources and owner["active"]:
            raise RuntimeError(f"UA {ua_id} is in use by another test case")
        self._terminals[ua_id] = {"ua_id": ua_id}
        self._terminal_owners[ua_id] = resources
        resources["terminals"].add(ua_id)

    async def teardown_case(self) -> None:
        resources = self._resources.get()
        if resources is None:
            return
        try:
            self.teardown_terminals.append(frozenset(resources["terminals"]))
            self.events.append(("teardown", tuple(sorted(resources["terminals"]))))
            for ua_id in list(resources["terminals"]):
                if self._terminal_owners.get(ua_id) is resources:
                    self._terminals.pop(ua_id, None)
                    self._terminal_owners.pop(ua_id, None)
                resources["terminals"].discard(ua_id)
        finally:
            resources["active"] = False
            self._resources.set(None)


def _harness(monkeypatch):
    execution = SimpleNamespace(
        id=1,
        batch_id="B-1",
        status=ExecutionStatus.RUNNING,
        last_step_index=0,
        passed_count=0,
        failed_count=0,
        error_count=0,
        skipped_count=0,
        total_cases=2,
    )
    main_session = MagicMock(commit=AsyncMock(), rollback=AsyncMock(), close=AsyncMock())

    async def create_result(**kwargs):
        return SimpleNamespace(**kwargs)

    main_repos = SimpleNamespace(
        session=main_session,
        test_result=SimpleNamespace(create=AsyncMock(side_effect=create_result)),
        test_execution=SimpleNamespace(
            get=AsyncMock(return_value=execution),
            update_checkpoint=AsyncMock(),
        ),
    )
    case_sessions = []

    def make_session():
        session = MagicMock(commit=AsyncMock(), rollback=AsyncMock(), close=AsyncMock())
        case_sessions.append(session)
        return session

    monkeypatch.setattr(test_tasks, "_get_case_db_session", AsyncMock(side_effect=make_session))
    monkeypatch.setattr(
        test_tasks,
        "Repositories",
        MagicMock(side_effect=lambda session: SimpleNamespace(
            session=session,
            test_result=SimpleNamespace(create=AsyncMock(side_effect=create_result)),
            test_execution=SimpleNamespace(
                get=AsyncMock(return_value=execution),
                update_checkpoint=AsyncMock(),
            ),
        )),
    )
    counts = _SuiteCounts()
    checkpoint = _Checkpoint(
        main_repos, main_session, 1, start=0, execution=execution, counts=counts
    )
    context = TestContext(execution, main_repos, {})
    return execution, main_repos, main_session, case_sessions, counts, checkpoint, context


async def test_concurrent_sip_cases_overlap_with_isolated_resources_and_teardown(monkeypatch):
    execution, main_repos, main_session, case_sessions, counts, checkpoint, context = _harness(monkeypatch)
    plugin = _FakeSipPlugin()
    uas = {1: "1001", 2: "1002"}
    started = set()
    both_started = asyncio.Event()
    active = 0
    max_active = 0

    async def execute(test_case, case_context, device_config=None):
        nonlocal active, max_active
        plugin.claim(uas[test_case.id])
        active += 1
        max_active = max(max_active, active)
        started.add(test_case.id)
        plugin.events.append(("start", test_case.id, tuple(sorted(plugin._resources.get()["terminals"]))))
        if len(started) == 2:
            both_started.set()
        await asyncio.wait_for(both_started.wait(), timeout=1.0)
        assert case_context.device_config is not context.device_config
        active -= 1
        plugin.events.append(("end", test_case.id))
        if test_case.id == 1:
            raise RuntimeError("case 1 failed after registering")
        return SimpleNamespace(status=ResultStatus.PASSED)

    executor = SimpleNamespace(execute_test_case=execute)
    cases = [_case(1), _case(2)]

    control = await test_tasks._run_concurrent(
        cases, executor, context, 2, counts, checkpoint, main_repos, 1,
        sip_plugin=plugin,
    )

    assert control is None
    assert max_active == 2
    starts = [e for e in plugin.events if e[0] == "start"]
    first_end = next(i for i, e in enumerate(plugin.events) if e[0] == "end")
    assert all(plugin.events.index(start) < first_end for start in starts)
    assert {e[2] for e in starts} == {("1001",), ("1002",)}
    assert set(plugin.teardown_terminals) == {frozenset({"1001"}), frozenset({"1002"})}
    assert plugin._terminals == {}
    assert plugin._terminal_owners == {}
    assert counts.passed == 1 and counts.errors == 1
    error_calls = [
        c for c in context.repos.test_result.create.await_args_list
        if c.kwargs.get("step_name") == "concurrent_error"
    ]
    assert error_calls[0].kwargs["test_case_id"] == 1
    assert sum(s.commit.await_count for s in case_sessions) == 1
    assert sum(s.rollback.await_count for s in case_sessions) == 1
    assert all(s.close.await_count == 1 for s in case_sessions)
    main_session.rollback.assert_not_awaited()


async def test_concurrent_sip_same_ua_is_rejected_without_corrupting_owner(monkeypatch):
    execution, main_repos, main_session, case_sessions, counts, checkpoint, context = _harness(monkeypatch)
    plugin = _FakeSipPlugin()
    first_claimed = asyncio.Event()
    second_done = asyncio.Event()

    async def execute(test_case, case_context, device_config=None):
        if test_case.id == 1:
            plugin.claim("1001")
            first_claimed.set()
            await asyncio.wait_for(second_done.wait(), timeout=1.0)
            return SimpleNamespace(status=ResultStatus.PASSED)
        await asyncio.wait_for(first_claimed.wait(), timeout=1.0)
        try:
            plugin.claim("1001")
        finally:
            second_done.set()
        return SimpleNamespace(status=ResultStatus.PASSED)

    executor = SimpleNamespace(execute_test_case=execute)
    cases = [_case(1), _case(2)]

    control = await test_tasks._run_concurrent(
        cases, executor, context, 2, counts, checkpoint, main_repos, 1,
        sip_plugin=plugin,
    )

    assert control is None
    assert counts.passed == 1 and counts.errors == 1
    assert plugin._terminals == {}
    assert plugin._terminal_owners == {}
    # 第二例 teardown 只清空自己的空作用域，不能误删第一例拥有的 UA
    assert set(plugin.teardown_terminals) == {frozenset(), frozenset({"1001"})}
    error_calls = [
        c for c in context.repos.test_result.create.await_args_list
        if c.kwargs.get("step_name") == "concurrent_error"
    ]
    assert len(error_calls) == 1
    assert "in use by another test case" in error_calls[0].kwargs["error_message"]
    assert sum(s.commit.await_count for s in case_sessions) == 1
    assert sum(s.rollback.await_count for s in case_sessions) == 1
    assert all(s.close.await_count == 1 for s in case_sessions)
    main_session.rollback.assert_not_awaited()


async def test_concurrent_without_sip_plugin_preserves_overlap(monkeypatch):
    execution, main_repos, main_session, case_sessions, counts, checkpoint, context = _harness(monkeypatch)
    started = set()
    both_started = asyncio.Event()

    async def execute(test_case, case_context, device_config=None):
        started.add(test_case.id)
        if len(started) == 2:
            both_started.set()
        await asyncio.wait_for(both_started.wait(), timeout=1.0)
        return SimpleNamespace(status=ResultStatus.PASSED)

    executor = SimpleNamespace(execute_test_case=execute)
    control = await test_tasks._run_concurrent(
        [_case(1), _case(2)], executor, context, 2, counts, checkpoint, main_repos, 1,
        sip_plugin=None,
    )

    assert control is None
    assert counts.passed == 2 and counts.errors == 0
    assert all(s.commit.await_count == 1 for s in case_sessions)
    main_session.rollback.assert_not_awaited()
