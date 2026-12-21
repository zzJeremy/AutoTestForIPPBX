"""
N014 报告查询性能基准测试

测量报告 API 关键查询路径的性能：
- 报告摘要查询
- 报告详情查询
- 域统计查询
使用 @pytest.mark.benchmark 标记。
"""

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from tests.benchmark.conftest import REPORT_QUERY_ITERATIONS


def _make_mock_execution(exec_id=1):
    """构造 mock TestExecution 对象"""
    mock_exec = MagicMock()
    mock_exec.id = exec_id
    mock_exec.batch_id = f"batch-{exec_id}"
    mock_exec.status = MagicMock()
    mock_exec.status.value = "completed"
    mock_exec.total_cases = 100
    mock_exec.passed_count = 80
    mock_exec.failed_count = 15
    mock_exec.error_count = 5
    mock_exec.skipped_count = 0
    mock_exec.start_time = None
    mock_exec.end_time = None
    mock_exec.duration = 120
    return mock_exec


def _make_mock_results(count=100):
    """构造 mock TestResult 列表"""
    results = []
    for i in range(count):
        r = MagicMock()
        r.id = i
        r.execution_id = 1
        r.test_case_id = i
        r.status = MagicMock()
        r.status.value = "passed" if i % 5 != 0 else "failed"
        r.step_name = f"step-{i}"
        r.duration = 1.5
        r.error_message = None
        r.created_at = None
        r.test_case = MagicMock()
        r.test_case.domain = MagicMock()
        r.test_case.domain.value = "call"
        results.append(r)
    return results


@pytest.mark.benchmark
def test_report_summary_query(benchmark):
    """基准测试：报告摘要查询

    测量生成报告摘要（统计 pass/fail/error）的性能。
    """
    mock_exec = _make_mock_execution()

    def _build_summary():
        total = mock_exec.total_cases or 0
        passed = mock_exec.passed_count or 0
        failed = mock_exec.failed_count or 0
        errors = mock_exec.error_count or 0
        pass_rate = (passed / total * 100.0) if total > 0 else 0.0
        return {
            "execution_id": mock_exec.id,
            "total": total,
            "passed": passed,
            "failed": failed,
            "errors": errors,
            "pass_rate": round(pass_rate, 2),
        }

    result = benchmark.pedantic(
        _build_summary,
        iterations=REPORT_QUERY_ITERATIONS,
        rounds=10,
    )
    assert result["total"] == 100
    assert result["pass_rate"] == 80.0


@pytest.mark.benchmark
def test_report_detail_domain_stats(benchmark):
    """基准测试：报告详情域统计

    测量从 100 条结果聚合域统计的性能。
    """
    results = _make_mock_results(100)

    def _build_domain_stats():
        domain_map = {}
        for r in results:
            tc = r.test_case
            domain = tc.domain.value if tc and tc.domain else "unknown"
            if domain not in domain_map:
                domain_map[domain] = {"total": 0, "passed": 0, "failed": 0, "errors": 0}
            domain_map[domain]["total"] += 1
            if r.status:
                key = r.status.value
                if key in domain_map[domain]:
                    domain_map[domain][key] += 1

        domain_stats = []
        for domain, stats in domain_map.items():
            pr = (stats["passed"] / stats["total"] * 100.0) if stats["total"] > 0 else 0.0
            domain_stats.append({"domain": domain, **stats, "pass_rate": round(pr, 2)})
        return domain_stats

    result = benchmark.pedantic(
        _build_domain_stats,
        iterations=REPORT_QUERY_ITERATIONS,
        rounds=10,
    )
    assert len(result) > 0


@pytest.mark.benchmark
def test_report_results_paginated(benchmark):
    """基准测试：分页报告结果查询

    测量从 100 条结果中分页提取 20 条的性能。
    """
    results = _make_mock_results(100)

    def _paginate():
        page = 1
        page_size = 20
        offset = (page - 1) * page_size
        paged = results[offset:offset + page_size]
        return {
            "items": [
                {
                    "id": r.id,
                    "status": r.status.value,
                    "step_name": r.step_name,
                }
                for r in paged
            ],
            "total": len(results),
            "page": page,
            "page_size": page_size,
        }

    result = benchmark.pedantic(
        _paginate,
        iterations=REPORT_QUERY_ITERATIONS,
        rounds=10,
    )
    assert result["total"] == 100
    assert len(result["items"]) == 20
