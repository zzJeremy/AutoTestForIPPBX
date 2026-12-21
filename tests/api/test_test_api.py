"""测试执行路由单元测试（M10）

直接调用路由函数，验证与服务层的衔接以及两处状态码修复：
- /test/run 投递失败返回 503（原先被外层 except Exception 吞成 500）
- /test/sipp/* 插件不可用返回 400（原先同样被吞成 500）
"""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from app.api import test_api
from app.core.errors import ConflictError, InvalidInputError, NotFoundError, ResourceBusyError
from app.models.test_case import Module
from app.models.test_execution import ExecutionStatus
from app.models.test_result import ResultStatus
from app.services.execution_service import (
    EnqueueFailedError,
    ExecutionControlResult,
    SubmittedExecution,
)

pytestmark = pytest.mark.unit


def _patch_service(monkeypatch, **methods):
    service = MagicMock(**{k: AsyncMock(**v) for k, v in methods.items()})
    monkeypatch.setattr(test_api, "_execution_service", lambda repos: service)
    return service


def _request(**kw):
    base = dict(
        test_case_ids=[1, 2],
        device_id=None,
        device_config=None,
        triggered_by=None,
        notes=None,
    )
    base.update(kw)
    return SimpleNamespace(**base)


async def test_run_success(monkeypatch):
    service = _patch_service(monkeypatch, submit={"return_value": SubmittedExecution("B-1", 9, 2)})

    resp = await test_api.run_test(_request(notes="n"), repos=MagicMock())

    assert resp.data == {"batch_id": "B-1", "execution_id": 9, "total_cases": 2, "status": "pending"}
    assert resp.message == "Test execution B-1 submitted"
    service.submit.assert_awaited_once_with(
        [1, 2],
        device_id=None,
        device_config=None,
        triggered_by=None,
        notes="n",
    )


async def test_run_forwards_selected_device_id(monkeypatch):
    service = _patch_service(
        monkeypatch,
        submit={"return_value": SubmittedExecution("B-1", 9, 2)},
    )

    await test_api.run_test(_request(device_id=7), repos=MagicMock())

    service.submit.assert_awaited_once_with(
        [1, 2],
        device_id=7,
        device_config=None,
        triggered_by=None,
        notes=None,
    )


def test_execution_request_device_id_http_and_openapi_contract(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from pydantic import ValidationError

    from app.api.deps import get_repos
    from app.api.schemas import ExecutionRequest

    request = ExecutionRequest(test_case_ids=[1], device_id=7)
    assert request.device_id == 7
    with pytest.raises(ValidationError):
        ExecutionRequest(test_case_ids=[1], device_id=0)

    service = _patch_service(
        monkeypatch,
        submit={"return_value": SubmittedExecution("B-1", 9, 1)},
    )
    from app.security.deps import get_current_user

    contract_app = FastAPI()
    contract_app.include_router(test_api.router)
    contract_app.dependency_overrides[get_repos] = lambda: MagicMock()
    contract_app.dependency_overrides[get_current_user] = lambda: {"sub": "tester", "role": "admin"}

    with TestClient(contract_app) as client:
        accepted = client.post("/api/test/run", json={"test_case_ids": [1], "device_id": 7})
        rejected = client.post("/api/test/run", json={"test_case_ids": [1], "device_id": 0})

    assert accepted.status_code == 200
    assert rejected.status_code == 422
    assert service.submit.await_args.kwargs["device_id"] == 7

    schema = contract_app.openapi()["components"]["schemas"]["ExecutionRequest"]
    device_schema = schema["properties"]["device_id"]
    assert device_schema["anyOf"][0]["type"] == "integer"
    assert device_schema["anyOf"][0]["minimum"] == 1
    assert "device_id" not in schema.get("required", [])


async def test_run_enqueue_failure_returns_503(monkeypatch):
    _patch_service(monkeypatch, submit={"side_effect": EnqueueFailedError("Failed to enqueue test execution task")})

    with pytest.raises(HTTPException) as exc:
        await test_api.run_test(_request(), repos=MagicMock())

    assert exc.value.status_code == 503
    assert exc.value.detail == "Failed to enqueue test execution task"


async def test_run_resource_busy_returns_409_with_reason(monkeypatch):
    _patch_service(
        monkeypatch,
        submit={"side_effect": ResourceBusyError("资源 device:pbx-1 正被执行 9 占用")},
    )

    with pytest.raises(HTTPException) as exc:
        await test_api.run_test(_request(), repos=MagicMock())

    assert exc.value.status_code == 409
    assert "pbx-1" in exc.value.detail


async def test_run_unexpected_error_returns_500(monkeypatch):
    _patch_service(monkeypatch, submit={"side_effect": RuntimeError("db")})

    with pytest.raises(HTTPException) as exc:
        await test_api.run_test(_request(), repos=MagicMock())
    assert (exc.value.status_code, exc.value.detail) == (500, "internal error")


async def test_retry_not_found_returns_404(monkeypatch):
    _patch_service(monkeypatch, retry={"side_effect": NotFoundError("Execution B-1 not found")})

    with pytest.raises(HTTPException) as exc:
        await test_api.retry_execution("B-1", repos=MagicMock())
    assert (exc.value.status_code, exc.value.detail) == (404, "Execution B-1 not found")


async def test_retry_success_message(monkeypatch):
    _patch_service(monkeypatch, retry={"return_value": SubmittedExecution("B-2", 10, 3)})

    resp = await test_api.retry_execution("B-1", repos=MagicMock())
    assert resp.message == "Execution B-1 retry submitted as B-2"
    assert resp.data == {"batch_id": "B-2", "execution_id": 10, "total_cases": 3}


async def test_retry_forwards_optional_single_case_query(monkeypatch):
    service = _patch_service(
        monkeypatch, retry={"return_value": SubmittedExecution("B-2", 10, 1)}
    )

    resp = await test_api.retry_execution("B-1", test_case_id=3, repos=MagicMock())

    service.retry.assert_awaited_once_with("B-1", test_case_id=3, only_failed=False)
    assert resp.data["total_cases"] == 1


async def test_retry_target_not_in_batch_returns_400(monkeypatch):
    _patch_service(
        monkeypatch,
        retry={"side_effect": InvalidInputError("用例 99 不属于原批次")},
    )

    with pytest.raises(HTTPException) as exc:
        await test_api.retry_execution("B-1", test_case_id=99, repos=MagicMock())

    assert exc.value.status_code == 400


def test_retry_query_parameter_http_contract(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api.deps import get_repos
    from app.security.deps import get_current_user

    service = _patch_service(
        monkeypatch, retry={"return_value": SubmittedExecution("B-2", 10, 1)}
    )
    contract_app = FastAPI()
    contract_app.include_router(test_api.router)
    contract_app.dependency_overrides[get_repos] = lambda: MagicMock()
    contract_app.dependency_overrides[get_current_user] = lambda: {"sub": "tester", "role": "admin"}

    with TestClient(contract_app) as client:
        targeted = client.post("/api/test/retry/B-1", params={"test_case_id": 3})
        whole_batch = client.post("/api/test/retry/B-1")
        failed_only = client.post("/api/test/retry/B-1", params={"only_failed": "true"})
        invalid = client.post("/api/test/retry/B-1", params={"test_case_id": 0})

    assert targeted.status_code == 200
    assert targeted.json()["data"]["total_cases"] == 1
    assert whole_batch.status_code == 200
    assert failed_only.status_code == 200
    assert invalid.status_code == 422
    assert [call.kwargs["test_case_id"] for call in service.retry.await_args_list] == [3, None, None]
    assert [call.kwargs["only_failed"] for call in service.retry.await_args_list] == [False, False, True]

    operation = contract_app.openapi()["paths"]["/api/test/retry/{batch_id}"]["post"]
    parameter = next(p for p in operation["parameters"] if p["name"] == "test_case_id")
    assert parameter["in"] == "query"
    assert parameter["required"] is False
    assert parameter["schema"].get("anyOf", [parameter["schema"]])
    integer_schema = next(
        schema for schema in parameter["schema"]["anyOf"] if schema.get("type") == "integer"
    )
    assert integer_schema["minimum"] == 1
    only_failed_param = next(p for p in operation["parameters"] if p["name"] == "only_failed")
    assert only_failed_param["in"] == "query"
    assert only_failed_param["required"] is False
    assert {"/api/test/pause/{batch_id}", "/api/test/resume/{batch_id}"} <= set(
        contract_app.openapi()["paths"]
    )


# ---------------------------------------------------------------------------
# Pause / resume (F011)
# ---------------------------------------------------------------------------

async def test_pause_success_returns_paused_state_and_checkpoint(monkeypatch):
    service = _patch_service(
        monkeypatch,
        pause={"return_value": ExecutionControlResult("B-1", 9, "paused", 2, True)},
    )

    resp = await test_api.pause_execution("B-1", repos=MagicMock())

    service.pause.assert_awaited_once_with("B-1")
    assert resp.success is True
    assert resp.data == {
        "batch_id": "B-1", "execution_id": 9, "status": "paused",
        "last_step_index": 2, "changed": True,
    }


async def test_pause_repeated_is_idempotent(monkeypatch):
    _patch_service(
        monkeypatch,
        pause={"return_value": ExecutionControlResult("B-1", 9, "paused", 2, False)},
    )

    resp = await test_api.pause_execution("B-1", repos=MagicMock())

    assert resp.data["changed"] is False
    assert resp.data["last_step_index"] == 2


async def test_pause_not_found_returns_404(monkeypatch):
    _patch_service(monkeypatch, pause={"side_effect": NotFoundError("Execution B-1 not found")})

    with pytest.raises(HTTPException) as exc:
        await test_api.pause_execution("B-1", repos=MagicMock())

    assert exc.value.status_code == 404


async def test_pause_terminal_returns_409(monkeypatch):
    _patch_service(monkeypatch, pause={"side_effect": ConflictError("批次已结束")})

    with pytest.raises(HTTPException) as exc:
        await test_api.pause_execution("B-1", repos=MagicMock())

    assert exc.value.status_code == 409


async def test_resume_success_requeues_same_batch(monkeypatch):
    service = _patch_service(
        monkeypatch,
        resume={"return_value": ExecutionControlResult("B-1", 9, "running", 2, True)},
    )

    resp = await test_api.resume_execution("B-1", repos=MagicMock())

    service.resume.assert_awaited_once_with("B-1")
    assert resp.data == {
        "batch_id": "B-1", "execution_id": 9, "status": "running",
        "last_step_index": 2, "changed": True,
    }


async def test_resume_repeated_is_idempotent(monkeypatch):
    _patch_service(
        monkeypatch,
        resume={"return_value": ExecutionControlResult("B-1", 9, "running", 2, False)},
    )

    resp = await test_api.resume_execution("B-1", repos=MagicMock())

    assert resp.data["changed"] is False


async def test_resume_enqueue_failure_returns_503(monkeypatch):
    _patch_service(
        monkeypatch,
        resume={"side_effect": EnqueueFailedError("Failed to enqueue test execution task")},
    )

    with pytest.raises(HTTPException) as exc:
        await test_api.resume_execution("B-1", repos=MagicMock())

    assert exc.value.status_code == 503


# ---------------------------------------------------------------------------
# SIPp
# ---------------------------------------------------------------------------

def _registry(monkeypatch, plugin=None):
    registry = MagicMock()
    registry.has.return_value = plugin is not None
    registry.get.return_value = plugin
    monkeypatch.setattr("app.engine.plugin_registry.get_plugin_registry", lambda: registry)
    return registry


@pytest.mark.parametrize(
    "call",
    [
        lambda: test_api.stop_sipp_scenario("s1"),
        lambda: test_api.get_sipp_scenario_status("s1"),
        lambda: test_api.list_sipp_scenarios(),
        lambda: test_api.run_sipp_scenario(MagicMock(), MagicMock()),
    ],
)
async def test_sipp_unavailable_returns_400(monkeypatch, call):
    _registry(monkeypatch, plugin=None)

    with pytest.raises(HTTPException) as exc:
        await call()
    assert (exc.value.status_code, exc.value.detail) == (400, "SIPp plugin not available")


async def test_sipp_plugin_set_up_lazily(monkeypatch):
    plugin = MagicMock(_runner=None, setup=AsyncMock(), execute=AsyncMock(return_value={"items": []}))
    _registry(monkeypatch, plugin)

    assert await test_api.list_sipp_scenarios() == {"items": []}
    plugin.setup.assert_awaited_once()
    plugin.execute.assert_awaited_once_with("list_scenarios")


async def test_sipp_plugin_error_returns_500(monkeypatch):
    plugin = MagicMock(_runner=object(), execute=AsyncMock(side_effect=RuntimeError("sipp crashed")))
    _registry(monkeypatch, plugin)

    with pytest.raises(HTTPException) as exc:
        await test_api.get_sipp_scenario_status("s1")
    assert exc.value.status_code == 500


async def test_stop_execution_commits_cancelled_status():
    repos = MagicMock()
    repos.test_execution.get_by_batch_id = AsyncMock(
        return_value=SimpleNamespace(id=5, batch_id="B-1")
    )
    repos.test_execution.update_status = AsyncMock()
    repos.session.commit = AsyncMock()

    resp = await test_api.stop_execution("B-1", repos=repos)

    repos.test_execution.update_status.assert_awaited_once_with(5, ExecutionStatus.CANCELLED)
    repos.session.commit.assert_awaited_once()
    assert resp.message == "Execution B-1 cancelled"


# ---------------------------------------------------------------------------
# List / results contracts
# ---------------------------------------------------------------------------

async def test_list_executions_invalid_status_returns_400_with_valid_values():
    repos = MagicMock()
    repos.test_execution.search = AsyncMock()

    with pytest.raises(HTTPException) as exc:
        await test_api.list_executions(
            page=1, page_size=20, status="not-a-status", keyword=None, repos=repos
        )

    assert exc.value.status_code == 400
    assert "Invalid status: not-a-status" in exc.value.detail
    for valid in ExecutionStatus:
        assert valid.value in exc.value.detail
    repos.test_execution.search.assert_not_awaited()


def _result(result_id=1, status=ResultStatus.PASSED):
    return SimpleNamespace(
        id=result_id,
        execution_id=1,
        test_case_id=result_id,
        status=status,
        step_name="step",
        duration=0.1,
        error_message=None,
        screenshot_path=None,
        step_index=1,
        actual_result="ok",
        start_time=None,
        end_time=None,
        created_at=datetime.now(timezone.utc),
        test_case=SimpleNamespace(
            case_id=f"TC-{result_id}",
            case_name=f"case {result_id}",
            module=Module.BASIC_CALL,
        ),
    )


async def test_get_execution_results_paginates_and_filters_by_status():
    repos = MagicMock()
    repos.test_execution.get = AsyncMock(return_value=SimpleNamespace(id=1))
    repos.test_result.list_by_execution_paginated_with_case = AsyncMock(
        return_value=([_result()], 3)
    )

    resp = await test_api.get_execution_results(
        execution_id=1,
        status="passed",
        page=2,
        page_size=1,
        repos=repos,
    )

    repos.test_result.list_by_execution_paginated_with_case.assert_awaited_once_with(
        execution_id=1,
        page=2,
        page_size=1,
        status=ResultStatus.PASSED,
    )
    assert resp.data["page"] == 2
    assert resp.data["page_size"] == 1
    assert resp.data["total"] == 3
    [item] = resp.data["items"]
    assert item.case_id == "TC-1"
    assert item.case_name == "case 1"


async def test_get_execution_results_missing_execution_returns_404():
    repos = MagicMock()
    repos.test_execution.get = AsyncMock(return_value=None)
    repos.test_result.list_by_execution_paginated_with_case = AsyncMock()

    with pytest.raises(HTTPException) as exc:
        await test_api.get_execution_results(
            execution_id=99, status=None, page=1, page_size=20, repos=repos
        )

    assert exc.value.status_code == 404
    repos.test_result.list_by_execution_paginated_with_case.assert_not_awaited()


async def test_get_execution_results_forwards_server_side_filters():
    repos = MagicMock()
    repos.test_execution.get = AsyncMock(return_value=SimpleNamespace(id=1))
    repos.test_result.list_by_execution_paginated_with_case = AsyncMock(
        return_value=([_result()], 1)
    )

    resp = await test_api.get_execution_results(
        execution_id=1,
        status="failed",
        page=3,
        page_size=25,
        case_id=" TC-CALL-001 ",
        test_case_id=7,
        keyword=" 呼叫 ",
        module="基本呼叫",
        repos=repos,
    )

    repos.test_result.list_by_execution_paginated_with_case.assert_awaited_once_with(
        execution_id=1,
        page=3,
        page_size=25,
        status=ResultStatus.FAILED,
        case_id="TC-CALL-001",
        test_case_id=7,
        keyword="呼叫",
        module=Module.BASIC_CALL,
    )
    assert (resp.data["page"], resp.data["page_size"], resp.data["total"]) == (3, 25, 1)


async def test_get_execution_results_ignores_blank_case_id_and_keyword():
    repos = MagicMock()
    repos.test_execution.get = AsyncMock(return_value=SimpleNamespace(id=1))
    repos.test_result.list_by_execution_paginated_with_case = AsyncMock(
        return_value=([], 0)
    )

    await test_api.get_execution_results(
        execution_id=1,
        status=None,
        page=1,
        page_size=20,
        case_id="   ",
        keyword="  ",
        repos=repos,
    )

    repos.test_result.list_by_execution_paginated_with_case.assert_awaited_once_with(
        execution_id=1,
        page=1,
        page_size=20,
        status=None,
    )


async def test_get_execution_results_invalid_module_returns_400():
    repos = MagicMock()
    repos.test_execution.get = AsyncMock(return_value=SimpleNamespace(id=1))
    repos.test_result.list_by_execution_paginated_with_case = AsyncMock()

    with pytest.raises(HTTPException) as exc:
        await test_api.get_execution_results(
            execution_id=1,
            status=None,
            page=1,
            page_size=20,
            module="不存在模块",
            repos=repos,
        )

    assert exc.value.status_code == 400
    assert "Invalid module: 不存在模块" in exc.value.detail
    repos.test_result.list_by_execution_paginated_with_case.assert_not_awaited()


async def test_get_execution_results_summary_returns_repo_aggregate():
    repos = MagicMock()
    repos.test_execution.get = AsyncMock(return_value=SimpleNamespace(id=1))
    repos.test_result.summary_by_execution = AsyncMock(
        return_value={
            "total": 7,
            "status_counts": {
                "passed": 2,
                "failed": 2,
                "error": 0,
                "skipped": 1,
                "inconclusive": 1,
                "timeout": 1,
            },
            "test_case_count": 3,
            "module_counts": [
                {
                    "module": "基本呼叫",
                    "total": 5,
                    "passed": 2,
                    "failed": 1,
                    "error": 0,
                    "skipped": 0,
                    "inconclusive": 1,
                    "timeout": 1,
                }
            ],
        }
    )

    resp = await test_api.get_execution_results_summary(execution_id=1, repos=repos)

    assert resp.success is True
    assert resp.data["execution_id"] == 1
    assert resp.data["total"] == 7
    assert resp.data["status_counts"]["inconclusive"] == 1
    assert resp.data["test_case_count"] == 3
    repos.test_result.summary_by_execution.assert_awaited_once_with(1)


async def test_get_execution_results_summary_missing_execution_returns_404():
    repos = MagicMock()
    repos.test_execution.get = AsyncMock(return_value=None)
    repos.test_result.summary_by_execution = AsyncMock()

    with pytest.raises(HTTPException) as exc:
        await test_api.get_execution_results_summary(execution_id=99, repos=repos)

    assert exc.value.status_code == 404
    repos.test_result.summary_by_execution.assert_not_awaited()


async def test_get_execution_results_invalid_status_returns_400_with_valid_values():
    repos = MagicMock()
    repos.test_execution.get = AsyncMock(return_value=SimpleNamespace(id=1))
    repos.test_result.list_by_execution_paginated_with_case = AsyncMock()

    with pytest.raises(HTTPException) as exc:
        await test_api.get_execution_results(
            execution_id=1,
            status="not-a-status",
            page=1,
            page_size=20,
            repos=repos,
        )

    assert exc.value.status_code == 400
    assert "Invalid status: not-a-status" in exc.value.detail
    for valid in ResultStatus:
        assert valid.value in exc.value.detail
    repos.test_result.list_by_execution_paginated_with_case.assert_not_awaited()


# ---------------------------------------------------------------------------
# F-16: /status/{batch_id} current_case 推导
# ---------------------------------------------------------------------------

def _status_execution(status=ExecutionStatus.RUNNING, **kw):
    base = dict(
        id=1,
        batch_id="B-1",
        status=status,
        total_cases=2,
        passed_count=1,
        failed_count=0,
        error_count=0,
        skipped_count=0,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _latest_result(case_id="TC-001", case_name="登录流程"):
    return SimpleNamespace(
        id=10,
        execution_id=1,
        test_case_id=1,
        status=ResultStatus.PASSED,
        test_case=SimpleNamespace(case_id=case_id, case_name=case_name),
    )


async def test_get_status_running_populates_current_case_from_latest_result():
    execution = _status_execution()
    repos = MagicMock()
    repos.test_execution.get_by_batch_id = AsyncMock(return_value=execution)
    repos.test_execution.get_latest_result_with_case = AsyncMock(return_value=_latest_result())

    resp = await test_api.get_execution_status("B-1", repos=repos)

    assert resp.status == "running"
    assert resp.current_case == "TC-001 登录流程"
    repos.test_execution.get_latest_result_with_case.assert_awaited_once_with(1)


async def test_get_status_pending_with_latest_result_populates_current_case():
    execution = _status_execution(status=ExecutionStatus.PENDING)
    repos = MagicMock()
    repos.test_execution.get_by_batch_id = AsyncMock(return_value=execution)
    repos.test_execution.get_latest_result_with_case = AsyncMock(return_value=_latest_result("TC-002", "呼叫"))

    resp = await test_api.get_execution_status("B-1", repos=repos)

    assert resp.current_case == "TC-002 呼叫"


async def test_get_status_running_empty_results_returns_null_current_case():
    execution = _status_execution()
    repos = MagicMock()
    repos.test_execution.get_by_batch_id = AsyncMock(return_value=execution)
    repos.test_execution.get_latest_result_with_case = AsyncMock(return_value=None)

    resp = await test_api.get_execution_status("B-1", repos=repos)

    assert resp.current_case is None


async def test_get_status_terminal_states_return_null_current_case():
    for status in (
        ExecutionStatus.PASSED,
        ExecutionStatus.FAILED,
        ExecutionStatus.CANCELLED,
        ExecutionStatus.PAUSED,
    ):
        execution = _status_execution(status=status)
        repos = MagicMock()
        repos.test_execution.get_by_batch_id = AsyncMock(return_value=execution)
        repos.test_execution.get_latest_result_with_case = AsyncMock(return_value=_latest_result())

        resp = await test_api.get_execution_status("B-1", repos=repos)

        assert resp.current_case is None
        repos.test_execution.get_latest_result_with_case.assert_not_awaited()


async def test_get_status_falls_back_to_result_listing_without_special_query():
    execution = _status_execution()
    repos = MagicMock()
    repos.test_execution.get_by_batch_id = AsyncMock(return_value=execution)
    repos.test_execution.get_latest_result_with_case = AsyncMock(side_effect=RuntimeError("no query"))
    repos.test_result.list_by_execution_with_case = AsyncMock(return_value=[_latest_result("TC-003", "回落")])

    resp = await test_api.get_execution_status("B-1", repos=repos)

    assert resp.current_case == "TC-003 回落"
    repos.test_result.list_by_execution_with_case.assert_awaited_once_with(1)


async def test_get_status_current_case_lookup_failure_returns_null_safely():
    execution = _status_execution()
    repos = MagicMock()
    repos.test_execution.get_by_batch_id = AsyncMock(return_value=execution)
    repos.test_execution.get_latest_result_with_case = AsyncMock(side_effect=RuntimeError("db down"))
    repos.test_result.list_by_execution_with_case = AsyncMock(side_effect=RuntimeError("db down"))

    resp = await test_api.get_execution_status("B-1", repos=repos)

    assert resp.status == "running"
    assert resp.current_case is None


async def test_get_status_missing_execution_still_404():
    repos = MagicMock()
    repos.test_execution.get_by_batch_id = AsyncMock(return_value=None)

    with pytest.raises(HTTPException) as exc:
        await test_api.get_execution_status("missing", repos=repos)

    assert exc.value.status_code == 404
