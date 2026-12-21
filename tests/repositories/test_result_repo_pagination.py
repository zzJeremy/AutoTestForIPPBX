"""TestResultRepository 分页过滤与聚合摘要单元测试。

使用同步 SQLite 内存库 + 轻量 async 适配器，直接验证真实 SQL 过滤/计数/聚合，
覆盖 status / case_id / test_case_id / keyword / module 组合过滤与分页总数。
"""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.models.test_case import Module
from app.models.test_case import TestCase as _TestCase
from app.models.test_result import ResultStatus
from app.models.test_result import TestResult as _TestResult
from app.repositories.test_result_repo import TestResultRepository as _TestResultRepository

pytestmark = pytest.mark.unit


class _AsyncSessionAdapter:
    """把同步 Session 的少量方法包装成异步接口，仅供仓库只读查询测试。"""

    def __init__(self, session: Session):
        self._session = session

    async def execute(self, statement, *args, **kwargs):
        return self._session.execute(statement, *args, **kwargs)

    async def flush(self):
        self._session.flush()

    async def commit(self):
        self._session.commit()

    async def rollback(self):
        self._session.rollback()

    async def refresh(self, instance):
        self._session.refresh(instance)

    def add(self, instance):
        self._session.add(instance)


@pytest.fixture
def repo():
    engine = create_engine("sqlite:///:memory:")
    _TestCase.__table__.create(engine)
    _TestResult.__table__.create(engine)
    session = Session(engine)
    cases = [
        _TestCase(id=1, case_id="TC-CALL-001", case_name="呼叫建立成功", module=Module.BASIC_CALL),
        _TestCase(id=2, case_id="TC-ALARM-002", case_name="告警验证测试", module=Module.ALARM),
        _TestCase(id=3, case_id="TC-CALL-003", case_name="呼叫释放", module=Module.BASIC_CALL),
    ]
    session.add_all(cases)
    session.flush()
    rows = [
        # execution 1
        _TestResult(id=1, execution_id=1, test_case_id=1, status=ResultStatus.PASSED, step_index=1),
        _TestResult(id=2, execution_id=1, test_case_id=1, status=ResultStatus.FAILED, step_index=2),
        _TestResult(id=3, execution_id=1, test_case_id=1, status=ResultStatus.PASSED, step_index=3),
        _TestResult(id=4, execution_id=1, test_case_id=2, status=ResultStatus.SKIPPED, step_index=1),
        _TestResult(id=5, execution_id=1, test_case_id=2, status=ResultStatus.FAILED, step_index=2),
        _TestResult(id=6, execution_id=1, test_case_id=3, status=ResultStatus.TIMEOUT, step_index=1),
        _TestResult(id=7, execution_id=1, test_case_id=3, status=ResultStatus.INCONCLUSIVE, step_index=2),
        # execution 2（应被 execution_id 隔离）
        _TestResult(id=8, execution_id=2, test_case_id=1, status=ResultStatus.PASSED, step_index=1),
    ]
    session.add_all(rows)
    session.commit()
    try:
        yield _TestResultRepository(_AsyncSessionAdapter(session))
    finally:
        session.close()
        engine.dispose()


async def _total(repo, **filters):
    _items, total = await repo.list_by_execution_paginated_with_case(
        execution_id=1, page=1, page_size=100, **filters
    )
    return total


async def test_pagination_without_filters_keeps_total_and_case_context(repo):
    items, total = await repo.list_by_execution_paginated_with_case(
        execution_id=1, page=1, page_size=2
    )

    assert total == 7
    assert [item.id for item in items] == [1, 2]
    assert items[0].test_case.case_id == "TC-CALL-001"


async def test_status_filter_and_total_are_consistent(repo):
    items, total = await repo.list_by_execution_paginated_with_case(
        execution_id=1, page=1, page_size=10, status=ResultStatus.FAILED
    )
    assert total == 2
    assert [item.id for item in items] == [2, 5]


async def test_case_id_and_test_case_id_filters(repo):
    assert await _total(repo, case_id="TC-CALL-001") == 3
    assert await _total(repo, case_id="TC-CALL-003") == 2
    assert await _total(repo, case_id=" #2 ") == 2
    assert await _total(repo, test_case_id=2) == 2
    assert await _total(repo, case_id="TC-MISSING") == 0


async def test_keyword_matches_case_id_or_name_case_insensitively(repo):
    assert await _total(repo, keyword="call") == 5
    assert await _total(repo, keyword="CALL-003") == 2
    assert await _total(repo, keyword="告警") == 2
    # LIKE 通配符按字面量处理
    assert await _total(repo, keyword="%") == 0


async def test_module_filter(repo):
    assert await _total(repo, module=Module.BASIC_CALL) == 5
    assert await _total(repo, module="告警验证") == 2


async def test_combined_filters_and_pagination_total(repo):
    items, total = await repo.list_by_execution_paginated_with_case(
        execution_id=1,
        page=1,
        page_size=2,
        status=ResultStatus.PASSED,
        keyword="call",
        module=Module.BASIC_CALL,
    )

    assert total == 2
    assert [item.id for item in items] == [1, 3]
    assert all(item.test_case.module == Module.BASIC_CALL for item in items)

    page2, total2 = await repo.list_by_execution_paginated_with_case(
        execution_id=1,
        page=2,
        page_size=2,
        status=ResultStatus.PASSED,
        keyword="call",
        module=Module.BASIC_CALL,
    )
    assert total2 == 2
    assert page2 == []


async def test_summary_by_execution_aggregates_status_and_modules(repo):
    summary = await repo.summary_by_execution(1)

    assert summary["total"] == 7
    assert summary["test_case_count"] == 3
    assert summary["status_counts"] == {
        "passed": 2,
        "failed": 2,
        "error": 0,
        "skipped": 1,
        "inconclusive": 1,
        "timeout": 1,
    }
    assert [item["module"] for item in summary["module_counts"]] == ["基本呼叫", "告警验证"]
    basic, alarm = summary["module_counts"]
    assert (basic["total"], basic["passed"], basic["failed"]) == (5, 2, 1)
    assert (basic["timeout"], basic["inconclusive"]) == (1, 1)
    assert (alarm["total"], alarm["skipped"], alarm["failed"]) == (2, 1, 1)


async def test_summary_empty_execution(repo):
    summary = await repo.summary_by_execution(999)

    assert summary["total"] == 0
    assert summary["test_case_count"] == 0
    assert summary["module_counts"] == []
    assert summary["status_counts"] == {
        "passed": 0,
        "failed": 0,
        "error": 0,
        "skipped": 0,
        "inconclusive": 0,
        "timeout": 0,
    }
