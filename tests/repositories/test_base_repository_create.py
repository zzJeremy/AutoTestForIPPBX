"""BaseRepository/TestResultRepository create 热路径测试（不依赖真实数据库）。

验证：
- BaseRepository.create 默认保留 flush + refresh；
- refresh=False 跳过额外 SELECT；
- TestResultRepository.create 默认显式填充 created_at/updated_at 并跳过 refresh。
"""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.models.test_result import ResultStatus
from app.repositories.base import BaseRepository
from app.repositories.test_result_repo import TestResultRepository as _TestResultRepo

pytestmark = pytest.mark.unit


class _Row:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


def _session():
    session = MagicMock()
    session.flush = AsyncMock()
    session.refresh = AsyncMock()
    return session


async def test_base_create_defaults_to_refresh():
    session = _session()
    repo = BaseRepository(_Row, session)

    row = await repo.create(name="x")

    assert isinstance(row, _Row)
    assert row.name == "x"
    session.add.assert_called_once_with(row)
    session.flush.assert_awaited_once()
    session.refresh.assert_awaited_once_with(row)


async def test_base_create_can_skip_refresh():
    session = _session()
    repo = BaseRepository(_Row, session)

    row = await repo.create(refresh=False, name="x")

    assert row.name == "x"
    session.flush.assert_awaited_once()
    session.refresh.assert_not_awaited()


async def test_test_result_create_populates_fields_and_skips_refresh():
    session = _session()
    added: list[object] = []

    def _capture_add(instance):
        added.append(instance)

    def _assign_pk():
        added[0].id = 42

    session.add.side_effect = _capture_add
    session.flush.side_effect = _assign_pk
    repo = _TestResultRepo(session)

    result = await repo.create(
        execution_id=7,
        test_case_id=3,
        status=ResultStatus.PASSED,
    )

    assert result.id == 42
    assert isinstance(result.created_at, datetime)
    assert isinstance(result.updated_at, datetime)
    assert result.created_at.tzinfo is timezone.utc
    assert result.updated_at.tzinfo is timezone.utc
    session.flush.assert_awaited_once()
    session.refresh.assert_not_awaited()


async def test_test_result_create_keeps_explicit_timestamps():
    session = _session()
    session.flush = AsyncMock()
    repo = _TestResultRepo(session)
    explicit = datetime(2026, 12, 15, 8, 0, tzinfo=timezone.utc)

    result = await repo.create(
        execution_id=7,
        test_case_id=3,
        status=ResultStatus.PASSED,
        created_at=explicit,
        updated_at=explicit,
    )

    assert result.created_at == explicit
    assert result.updated_at == explicit
    session.refresh.assert_not_awaited()


async def test_test_result_create_can_opt_into_refresh():
    session = _session()
    repo = _TestResultRepo(session)

    result = await repo.create(
        execution_id=7,
        test_case_id=3,
        status=ResultStatus.PASSED,
        refresh=True,
    )

    session.refresh.assert_awaited_once_with(result)
