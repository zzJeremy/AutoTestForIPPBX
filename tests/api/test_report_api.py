"""报告 API 单元测试（M14）

直接调用路由函数并传入假的 repos，不依赖数据库：
- domain-stats / detail 返回 errors、skipped，且按模块分组
- 旧 domain 字符串不再导致 detail 接口崩溃
- summary / history / trend 的通过率不把跳过的用例算进分母
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from app.api import report_api
from app.models.test_case import Module
from app.models.test_execution import ExecutionStatus
from app.models.test_result import ResultStatus

pytestmark = pytest.mark.unit

NOW = datetime.now(timezone.utc)


def _execution(exec_id=1, *, total=10, passed=6, failed=1, errors=1, skipped=2, created_at=None):
    return SimpleNamespace(
        id=exec_id,
        batch_id=f"BATCH-{exec_id}",
        status=ExecutionStatus.FAILED,
        total_cases=total,
        passed_count=passed,
        failed_count=failed,
        error_count=errors,
        skipped_count=skipped,
        start_time=None,
        end_time=None,
        duration=1.5,
        created_at=created_at or NOW,
    )


def _result(rid, status, module=Module.BASIC_CALL, domain=None):
    return SimpleNamespace(
        id=rid,
        execution_id=1,
        test_case_id=rid,
        status=status,
        step_name="case_not_active" if status == ResultStatus.SKIPPED else "step",
        duration=0.0,
        error_message="用例状态为「草稿」，仅「已激活」用例参与执行" if status == ResultStatus.SKIPPED else None,
        screenshot_path=None,
        step_index=None,
        actual_result=None,
        start_time=None,
        end_time=None,
        created_at=NOW,
        test_case=SimpleNamespace(
            module=module, domain=domain, case_id=f"TC-{rid}", case_name=f"case {rid}"
        ),
    )


def _repos(executions=(), results=()):
    repos = MagicMock()
    executions = list(executions)
    repos.test_execution.get = AsyncMock(
        side_effect=lambda i: next((e for e in executions if e.id == i), None)
    )
    repos.test_execution.list = AsyncMock(return_value=(executions, len(executions)))
    repos.test_execution.list_by_date_range = AsyncMock(return_value=(executions, len(executions)))
    repos.test_result.list_by_execution_with_case = AsyncMock(return_value=list(results))
    repos.test_result.list_by_execution_paginated_with_case = AsyncMock(return_value=([], 0))
    repos.test_result.summary_by_execution = AsyncMock(return_value={})
    repos.test_result.list_by_execution = AsyncMock(return_value=list(results))
    repos.test_result.list_by_executions_with_case = AsyncMock(return_value=list(results))
    return repos


def _dump(model):
    return model.model_dump() if hasattr(model, "model_dump") else model


# ---------------------------------------------------------------------------
# /domain-stats
# ---------------------------------------------------------------------------

async def test_domain_stats_includes_errors_and_skipped():
    results = [
        _result(1, ResultStatus.PASSED),
        _result(2, ResultStatus.ERROR),
        _result(3, ResultStatus.SKIPPED),
        _result(4, ResultStatus.PASSED, module=Module.ALARM),
    ]
    repos = _repos([_execution()], results)

    resp = await report_api.get_domain_stats(days=30, page=1, page_size=20, repos=repos)

    items = [_dump(i) for i in resp.data["items"]]
    assert [i["domain"] for i in items] == ["基本呼叫", "告警验证"]
    basic = items[0]
    assert (basic["total"], basic["passed"], basic["errors"], basic["skipped"]) == (3, 1, 1, 1)
    assert basic["pass_rate"] == 50.0  # 1 / (3 - 1)
    assert resp.data["total"] == 2


async def test_domain_stats_only_uses_executions_within_days():
    old = _execution(1, created_at=NOW - timedelta(days=40))
    recent = _execution(2, created_at=NOW - timedelta(days=1))
    repos = _repos([old, recent], [])

    await report_api.get_domain_stats(days=30, page=1, page_size=20, repos=repos)

    repos.test_result.list_by_executions_with_case.assert_awaited_once_with([2])


async def test_domain_stats_pagination():
    results = [_result(i, ResultStatus.PASSED, module=m) for i, m in enumerate(Module, start=1)]
    repos = _repos([_execution()], results)

    resp = await report_api.get_domain_stats(days=30, page=2, page_size=5, repos=repos)

    assert resp.data["total"] == len(Module)
    assert [_dump(i)["domain"] for i in resp.data["items"]] == [m.value for m in list(Module)[5:10]]


# ---------------------------------------------------------------------------
# /detail
# ---------------------------------------------------------------------------

async def test_detail_with_legacy_domain_string_does_not_crash():
    """回归：TestCase.domain 是字符串，旧代码调用 .value 抛 AttributeError → 500"""
    results = [_result(1, ResultStatus.PASSED, module=None, domain="trunk")]
    repos = _repos([_execution()], results)

    resp = await report_api.get_report_detail(execution_id=1, repos=repos)

    stats = [_dump(s) for s in resp.data.domain_stats]
    assert stats[0]["domain"] == "中继对接"


async def test_detail_summary_pass_rate_excludes_skipped():
    repos = _repos([_execution(total=10, passed=6, skipped=2)], [])

    resp = await report_api.get_report_detail(execution_id=1, repos=repos)

    assert resp.data.summary.skipped == 2
    assert resp.data.summary.pass_rate == 75.0  # 6 / (10 - 2)


async def test_detail_not_found():
    with pytest.raises(report_api.HTTPException) as exc:
        await report_api.get_report_detail(execution_id=99, repos=_repos())
    assert exc.value.status_code == 404


async def test_detail_include_results_false_uses_summary_aggregation():
    repos = _repos([_execution()], [_result(1, ResultStatus.PASSED)])
    repos.test_result.summary_by_execution = AsyncMock(
        return_value={
            "total": 5,
            "status_counts": {
                "passed": 3,
                "failed": 1,
                "error": 0,
                "skipped": 0,
                "inconclusive": 0,
                "timeout": 1,
            },
            "test_case_count": 2,
            "module_counts": [
                {
                    "module": "基本呼叫",
                    "total": 4,
                    "passed": 2,
                    "failed": 1,
                    "error": 0,
                    "skipped": 0,
                    "inconclusive": 0,
                    "timeout": 1,
                },
                {
                    "module": "告警验证",
                    "total": 1,
                    "passed": 1,
                    "failed": 0,
                    "error": 0,
                    "skipped": 0,
                    "inconclusive": 0,
                    "timeout": 0,
                },
            ],
        }
    )

    resp = await report_api.get_report_detail(
        execution_id=1, include_results=False, repos=repos
    )

    repos.test_result.list_by_execution_with_case.assert_not_awaited()
    repos.test_result.summary_by_execution.assert_awaited_once_with(1)
    assert resp.data.results == []
    stats = [_dump(s) for s in resp.data.domain_stats]
    assert [s["domain"] for s in stats] == ["基本呼叫", "告警验证"]
    assert stats[0]["total"] == 4
    assert stats[0]["passed"] == 2
    assert stats[0]["failed"] == 2  # failed + timeout
    assert stats[0]["pass_rate"] == 50.0


async def test_detail_default_includes_results():
    repos = _repos([_execution()], [_result(1, ResultStatus.PASSED)])

    resp = await report_api.get_report_detail(execution_id=1, repos=repos)

    repos.test_result.list_by_execution_with_case.assert_awaited_once_with(1)
    repos.test_result.summary_by_execution.assert_not_awaited()
    assert len(resp.data.results) == 1


async def test_evidence_returns_assertion_payloads():
    evidence = SimpleNamespace(
        id=7,
        result_id=10,
        execution_id=1,
        test_case_id=2,
        assertion_id="signaling_complete",
        assertion_type="sip_signal",
        status="pass",
        source="verifier",
        payload={"events": ["INVITE", "200"]},
        digest="abc",
        step_index=1,
        created_at=NOW,
    )
    repos = _repos([_execution()])
    repos.result_evidence.list_by_execution = AsyncMock(return_value=[evidence])

    resp = await report_api.get_report_evidence(
        execution_id=1, result_id=None, test_case_id=None, repos=repos
    )

    assert resp.success is True
    assert resp.data[0].assertion_id == "signaling_complete"
    assert resp.data[0].payload == {"events": ["INVITE", "200"]}
    repos.result_evidence.list_by_execution.assert_awaited_once_with(
        1, result_id=None, test_case_id=None
    )


async def test_evidence_not_found():
    with pytest.raises(report_api.HTTPException) as exc:
        await report_api.get_report_evidence(
            execution_id=99, result_id=None, test_case_id=None, repos=_repos()
        )
    assert exc.value.status_code == 404


# ---------------------------------------------------------------------------
# /summary /history /trend
# ---------------------------------------------------------------------------

async def test_summary_pass_rate_excludes_skipped():
    repos = _repos([_execution(total=4, passed=2, skipped=2)])

    resp = await report_api.get_report_summary(execution_id=1, repos=repos)

    assert resp.data.pass_rate == 100.0


async def test_history_pass_rate_excludes_skipped():
    repos = _repos([_execution(total=5, passed=3, skipped=2)])

    resp = await report_api.get_history(page=1, page_size=20, days=None, status=None, repos=repos)

    [item] = resp.data["items"]
    assert item.skipped == 2
    assert item.pass_rate == 100.0


async def test_history_all_skipped_has_zero_pass_rate():
    repos = _repos([_execution(total=3, passed=0, failed=0, errors=0, skipped=3)])

    resp = await report_api.get_history(page=1, page_size=20, days=None, status=None, repos=repos)

    assert resp.data["items"][0].pass_rate == 0.0


async def test_trend_counts_skipped_and_excludes_from_rate():
    repos = _repos([_execution(total=10, passed=6, skipped=2, created_at=NOW)])

    resp = await report_api.get_trend(days=3, domain=None, repos=repos)

    today = resp.data[-1]
    assert today.skipped == 2
    assert today.pass_rate == 75.0
    assert len(resp.data) == 3


# ---------------------------------------------------------------------------
# Results / history / compare contracts
# ---------------------------------------------------------------------------

async def test_report_results_missing_execution_returns_404():
    repos = _repos()

    with pytest.raises(HTTPException) as exc:
        await report_api.get_report_results(
            execution_id=99,
            status=None,
            domain=None,
            page=1,
            page_size=20,
            repos=repos,
        )

    assert exc.value.status_code == 404
    repos.test_result.list_by_execution_paginated_with_case.assert_not_awaited()


async def test_report_results_preserves_pagination_and_case_context():
    repos = _repos([_execution()], [_result(1, ResultStatus.PASSED)])
    repos.test_result.list_by_execution_paginated_with_case.return_value = (
        [_result(1, ResultStatus.PASSED)],
        7,
    )

    resp = await report_api.get_report_results(
        execution_id=1,
        status="passed",
        domain=None,
        page=3,
        page_size=2,
        repos=repos,
    )

    repos.test_result.list_by_execution_paginated_with_case.assert_awaited_once_with(
        execution_id=1,
        page=3,
        page_size=2,
        status=ResultStatus.PASSED,
    )
    assert (resp.data["page"], resp.data["page_size"], resp.data["total"]) == (3, 2, 7)
    assert resp.data["items"][0].case_id == "TC-1"


async def test_report_results_forwards_server_side_filters_and_domain_alias():
    repos = _repos([_execution()], [])
    repos.test_result.list_by_execution_paginated_with_case.return_value = ([], 4)

    resp = await report_api.get_report_results(
        execution_id=1,
        status="passed",
        domain=None,
        page=2,
        page_size=10,
        case_id="TC-1",
        keyword="呼叫",
        module="基本呼叫",
        repos=repos,
    )

    repos.test_result.list_by_execution_paginated_with_case.assert_awaited_once_with(
        execution_id=1,
        page=2,
        page_size=10,
        status=ResultStatus.PASSED,
        case_id="TC-1",
        keyword="呼叫",
        module=Module.BASIC_CALL,
    )
    assert resp.data["total"] == 4

    await report_api.get_report_results(
        execution_id=1,
        status=None,
        domain="告警验证",
        page=1,
        page_size=20,
        repos=repos,
    )
    assert repos.test_result.list_by_execution_paginated_with_case.await_args.kwargs["module"] == Module.ALARM


async def test_report_results_summary_returns_aggregate():
    repos = _repos([_execution()])
    repos.test_result.summary_by_execution = AsyncMock(
        return_value={
            "total": 2,
            "status_counts": {
                "passed": 1,
                "failed": 1,
                "error": 0,
                "skipped": 0,
                "inconclusive": 0,
                "timeout": 0,
            },
            "test_case_count": 1,
            "module_counts": [],
        }
    )

    resp = await report_api.get_report_results_summary(execution_id=1, repos=repos)

    assert resp.data["execution_id"] == 1
    assert resp.data["total"] == 2
    repos.test_result.summary_by_execution.assert_awaited_once_with(1)


async def test_report_results_invalid_status_lists_valid_values():
    with pytest.raises(HTTPException) as exc:
        await report_api.get_report_results(
            execution_id=1,
            status="not-a-status",
            domain=None,
            page=1,
            page_size=20,
            repos=_repos([_execution()]),
        )

    assert exc.value.status_code == 400
    assert "Invalid status: not-a-status" in exc.value.detail
    for valid in ResultStatus:
        assert valid.value in exc.value.detail


async def test_history_invalid_status_returns_400_with_valid_values():
    repos = _repos([_execution()])

    with pytest.raises(HTTPException) as exc:
        await report_api.get_history(
            page=1, page_size=20, days=None, status="not-a-status", repos=repos
        )

    assert exc.value.status_code == 400
    assert "Invalid status: not-a-status" in exc.value.detail
    for valid in ExecutionStatus:
        assert valid.value in exc.value.detail
    repos.test_execution.list.assert_not_awaited()
    repos.test_execution.list_by_date_range.assert_not_awaited()


@pytest.mark.parametrize("execution_ids", ["1,99", "98,99"])
async def test_compare_missing_execution_returns_404(execution_ids):
    repos = _repos([_execution(1)], [_result(1, ResultStatus.PASSED)])

    with pytest.raises(HTTPException) as exc:
        await report_api.compare_executions(execution_ids=execution_ids, repos=repos)

    assert exc.value.status_code == 404
    assert "not found" in exc.value.detail.lower()


async def test_compare_existing_executions_keeps_success_shape():
    repos = _repos(
        [_execution(1), _execution(2)],
        [_result(1, ResultStatus.PASSED), _result(2, ResultStatus.FAILED)],
    )

    resp = await report_api.compare_executions(execution_ids="1,2", repos=repos)

    assert resp.success is True
    assert resp.data["count"] == 2
    assert [item["id"] for item in resp.data["executions"]] == [1, 2]
    assert [item["results_count"] for item in resp.data["executions"]] == [2, 2]
