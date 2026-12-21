# -*- coding: utf-8 -*-
"""worker 批级预检编排与执行器预检结果复用测试（全部 mock）。"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.engine.executor import TestExecutor
from app.models.test_case import CaseStatus, Module, YesNo
from app.models.test_execution import ExecutionStatus
from app.models.test_result import ResultStatus
from app.services.preflight_service import BatchPreflightResults, PreflightResult
from app.workers import test_tasks

pytestmark = pytest.mark.unit


def _case(pk, concurrent=False):
    return SimpleNamespace(
        id=pk,
        case_id=f"TC-{pk}",
        case_name="c",
        status=CaseStatus.ACTIVE,
        is_concurrent=YesNo.YES if concurrent else YesNo.NO,
        caller_number=None,
        callee_number=None,
        module=Module.BASIC_CALL,
        domain=None,
        parameters=None,
        verify_points="",
        expected_result="",
        verify_method="",
        test_steps="",
        steps=None,
        timeout_sec=30,
        retry_count=1,
        need_capture=None,
    )


class _RecordingExecutor:
    def __init__(self, events):
        self.events = events
        self.calls = []

    async def execute_test_case(
        self, test_case, context, device_config=None, preflight_results=None,
    ):
        self.events.append(("execute", test_case.id))
        self.calls.append(
            {
                "test_case": test_case,
                "context": context,
                "device_config": device_config,
                "preflight_results": preflight_results,
            }
        )
        return SimpleNamespace(status="passed")


def _install_worker(monkeypatch, cases, events):
    session = MagicMock(commit=AsyncMock(), rollback=AsyncMock(), close=AsyncMock())
    case_sessions = []
    execution = SimpleNamespace(
        id=1,
        batch_id="B-1",
        last_step_index=0,
        status=ExecutionStatus.RUNNING,
        test_case_ids=None,
        device_config=None,
        passed_count=0,
        failed_count=0,
        error_count=0,
        skipped_count=0,
        total_cases=len(cases),
    )

    async def create_result(**kwargs):
        return SimpleNamespace(**kwargs)

    repos = MagicMock()
    repos.session = session
    repos.test_result.create = AsyncMock(side_effect=create_result)
    repos.test_execution.get = AsyncMock(return_value=execution)
    repos.test_execution.mark_running = AsyncMock()
    repos.test_execution.update_checkpoint = AsyncMock()
    repos.test_execution.mark_completed = AsyncMock()
    repos.test_case.get = AsyncMock(side_effect=lambda pk: cases.get(pk))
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

    registry = MagicMock(setup_all=AsyncMock(), teardown_all=AsyncMock())
    registry.get = MagicMock(return_value=None)
    executor = _RecordingExecutor(events)
    bus = MagicMock(publish=AsyncMock(), _redis=None)
    settings = SimpleNamespace(execute_only_active_cases=True, max_concurrent_tests=2)

    async def _get_session():
        case_session = MagicMock(
            commit=AsyncMock(), rollback=AsyncMock(), close=AsyncMock()
        )
        case_sessions.append(case_session)
        return case_session

    def _repositories(db_session):
        if db_session is session:
            return repos
        child = MagicMock()
        child.session = db_session
        child.test_result.create = AsyncMock(side_effect=create_result)
        child.test_execution.get = AsyncMock(return_value=execution)
        return child

    monkeypatch.setattr(test_tasks, "_get_db_session", AsyncMock(return_value=session))
    monkeypatch.setattr(test_tasks, "_get_case_db_session", AsyncMock(side_effect=_get_session))
    monkeypatch.setattr(test_tasks, "Repositories", MagicMock(side_effect=_repositories))
    monkeypatch.setattr("app.engine.plugin_registry.get_plugin_registry", lambda: registry)
    monkeypatch.setattr("app.engine.executor.TestExecutor", MagicMock(return_value=executor))
    monkeypatch.setattr("app.config.get_settings", lambda: settings)
    monkeypatch.setattr("app.events.event_bus.get_event_bus", lambda: bus)
    return SimpleNamespace(
        repos=repos, executor=executor, registry=registry, execution=execution,
        acquired=acquired, case_sessions=case_sessions,
    )


async def test_worker_runs_batch_preflight_once_before_execution(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="app.workers.test_tasks")
    events = []
    cases = {1: _case(1), 2: _case(2, concurrent=True)}
    env = _install_worker(monkeypatch, cases, events)
    batch_map = BatchPreflightResults(
        {
            1: PreflightResult(True, [{"check": "device", "status": "passed"}], "ok"),
            2: PreflightResult(False, [], "预检失败：设备离线"),
        },
        summary={
            "total_cases": 2,
            "unique_keys": 2,
            "ok_cases": 1,
            "failed_cases": 1,
            "duration_ms": 1.25,
        },
    )
    preflight_calls = []

    async def fake_batch(
        batch_cases, repos, case_device_configs=None, default_device_config=None, **kwargs,
    ):
        preflight_calls.append(
            {
                "case_ids": [item.id for item in batch_cases],
                "repos": repos,
                "case_device_configs": case_device_configs,
                "default_device_config": default_device_config,
                "kwargs": kwargs,
            }
        )
        events.append(("preflight", len(preflight_calls)))
        return batch_map

    monkeypatch.setattr("app.services.preflight_service.run_batch_preflight", fake_batch)

    await test_tasks._execute_test_suite_async(
        1, [1, 2], device_config={"device_id": "pbx-1"},
    )

    assert len(preflight_calls) == 1
    call = preflight_calls[0]
    assert call["case_ids"] == [1, 2]
    assert call["repos"] is env.repos
    assert call["default_device_config"] == {"device_id": "pbx-1"}
    assert set(call["case_device_configs"]) == {1, 2}
    assert events[0] == ("preflight", 1)
    assert [event for event in events if event[0] == "execute"] == [
        ("execute", 1), ("execute", 2),
    ]
    assert len(env.executor.calls) == 2
    assert all(
        item["preflight_results"] is batch_map for item in env.executor.calls
    )
    assert "batch preflight: unique_keys=2 ok=1 failed=1" in caplog.text


def _exec_case(**kwargs):
    base = dict(
        id=1,
        case_id="TC-1",
        case_name="c",
        status=CaseStatus.ACTIVE,
        is_concurrent=YesNo.NO,
        module=Module.BASIC_CALL,
        domain=None,
        caller_number="633001",
        callee_number="634998",
        parameters=None,
        verify_points="",
        expected_result="",
        verify_method="",
        test_steps="",
        steps=None,
        timeout_sec=30,
        retry_count=1,
        need_capture=None,
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


def _executor():
    registry = MagicMock()
    registry.get.return_value = None
    return TestExecutor(registry)


def _exec_context(device_config=None, *, with_repos=False):
    ctx = SimpleNamespace(
        device_config=device_config if device_config is not None else {},
    )
    ctx.add_result = AsyncMock(side_effect=lambda **kw: SimpleNamespace(**kw))
    if with_repos:
        ctx.repos = object()
    return ctx


async def test_executor_uses_supplied_preflight_without_recompute(monkeypatch):
    async def fail_recompute(*_args, **_kwargs):
        raise AssertionError("run_case_preflight should not be called")

    monkeypatch.setattr("app.services.preflight_service.run_case_preflight", fail_recompute)
    executor = _executor()
    executor._broadcast_progress = AsyncMock()
    executor._start_pbx_log = AsyncMock()
    executor._resolve_steps = MagicMock(return_value=([], {"dropped": [], "policy": "lenient"}))
    executor._execute_default = AsyncMock(
        return_value=SimpleNamespace(status=ResultStatus.PASSED)
    )
    case = _exec_case()
    config = {}
    ctx = _exec_context(config, with_repos=True)
    supplied = PreflightResult(
        True, [{"check": "device", "status": "passed"}], "预检通过：device=passed",
    )

    result = await executor._execute_single(
        case, ctx, 0, preflight_results={case.id: supplied},
    )

    assert result.status == ResultStatus.PASSED
    assert config["preflight"] == supplied.as_dict()
    executor._execute_default.assert_awaited_once()


async def test_executor_supplied_failure_records_skipped_preflight_result(monkeypatch):
    async def fail_recompute(*_args, **_kwargs):
        raise AssertionError("run_case_preflight should not be called")

    monkeypatch.setattr("app.services.preflight_service.run_case_preflight", fail_recompute)
    executor = _executor()
    executor._broadcast_progress = AsyncMock()
    case = _exec_case()
    config = {}
    ctx = _exec_context(config, with_repos=True)
    supplied = PreflightResult(
        False, [{"check": "device", "status": "failed", "reason": "设备状态 offline"}],
        "预检失败：DUT 状态为 offline",
    )

    result = await executor._execute_single(
        case, ctx, 0, preflight_results={case.id: supplied},
    )

    assert result.status == ResultStatus.SKIPPED
    assert result.step_name == "preflight"
    assert result.error_message == supplied.message
    call = ctx.add_result.await_args
    assert call.kwargs["status"] == ResultStatus.SKIPPED
    assert call.kwargs["step_name"] == "preflight"
    assert call.kwargs["error_message"] == supplied.message
    assert call.kwargs["duration"] >= 0
    assert config["preflight"] == supplied.as_dict()
    assert executor._broadcast_progress.await_args.args[2] == "skipped"


async def test_executor_without_map_falls_back_to_case_preflight(monkeypatch):
    fallback = PreflightResult(
        False, [{"check": "device", "status": "failed"}], "预检失败：回退预检",
    )
    recompute = AsyncMock(return_value=fallback)
    monkeypatch.setattr("app.services.preflight_service.run_case_preflight", recompute)
    executor = _executor()
    executor._broadcast_progress = AsyncMock()
    case = _exec_case()
    config = {}
    ctx = _exec_context(config, with_repos=True)

    result = await executor._execute_single(case, ctx, 0)

    recompute.assert_awaited_once()
    assert recompute.await_args.args[0] is case
    assert recompute.await_args.args[1] is ctx.repos
    assert result.status == ResultStatus.SKIPPED
    assert result.step_name == "preflight"
    assert result.error_message == fallback.message


async def test_execute_test_case_retry_reuses_same_preflight_results():
    executor = _executor()
    executor._broadcast_progress = AsyncMock()
    executor._execute_single = AsyncMock(
        side_effect=[
            SimpleNamespace(status=ResultStatus.FAILED),
            SimpleNamespace(status=ResultStatus.PASSED),
        ]
    )
    ctx = _exec_context()
    mapping = {1: PreflightResult(True, [], "ok")}

    result = await executor.execute_test_case(
        _exec_case(retry_count=2), ctx, preflight_results=mapping,
    )

    assert result.status == ResultStatus.PASSED
    assert executor._execute_single.await_count == 2
    for call in executor._execute_single.await_args_list:
        assert call.kwargs["preflight_results"] is mapping
