"""ResourceLeaseRepository 集成测试（0B.5）

仓库使用 PostgreSQL 原子 upsert（ON CONFLICT ... WHERE），无法用 SQLite 等价验证。
这些用例要求一个**一次性**测试库，通过 IPPBX_TEST_DATABASE_URL 注入：

    IPPBX_TEST_DATABASE_URL=postgresql+asyncpg://user:ExampleUrlsecret007@host:port/db \
        pytest tests/repositories/test_resource_lease_repo.py -q

fixture 会先删除并重建 resource_leases 表，不要把该变量指向共享/生产库。
未设置变量时整组用例 skip。
"""

import os
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.errors import ResourceBusyError
from app.models.resource_lease import ResourceLease
from app.repositories.resource_lease_repo import ResourceLeaseRepository

TEST_DATABASE_URL = os.getenv("IPPBX_TEST_DATABASE_URL", "")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not TEST_DATABASE_URL,
        reason="IPPBX_TEST_DATABASE_URL not set (requires throwaway PostgreSQL)",
    ),
]


@pytest.fixture
async def sessions():
    engine = create_async_engine(TEST_DATABASE_URL, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.run_sync(
            lambda sync_conn: ResourceLease.__table__.drop(sync_conn, checkfirst=True)
        )
        await conn.run_sync(ResourceLease.__table__.create)

    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(
                lambda sync_conn: ResourceLease.__table__.drop(sync_conn, checkfirst=True)
            )
        await engine.dispose()


async def _acquire(sessions, resource_id="dev-1", execution_id=1, ttl=60):
    async with sessions() as session:
        repo = ResourceLeaseRepository(session)
        lease = await repo.acquire("device", resource_id, execution_id, ttl)
        await session.commit()
    return lease


async def test_acquire_and_release(sessions):
    lease = await _acquire(sessions)
    assert lease.resource_type == "device"
    assert lease.resource_id == "dev-1"
    assert lease.execution_id == 1
    assert lease.token

    async with sessions() as session:
        repo = ResourceLeaseRepository(session)
        assert await repo.release(lease.token) is True
        await session.commit()
        remaining = (await session.execute(select(ResourceLease))).scalars().all()
        assert remaining == []

        # 重复释放是幂等的
        assert await repo.release(lease.token) is False


async def test_acquire_conflict_raises_resource_busy(sessions):
    first = await _acquire(sessions, execution_id=1)

    async with sessions() as session:
        repo = ResourceLeaseRepository(session)
        with pytest.raises(ResourceBusyError) as exc_info:
            await repo.acquire("device", "dev-1", 2, 60)
        await session.rollback()

    assert exc_info.value.http_status == 409
    assert exc_info.value.result_status == "skipped"
    assert exc_info.value.details["holder_execution_id"] == 1
    assert exc_info.value.details["resource_id"] == "dev-1"
    assert first.token


async def test_renew_extends_expiry(sessions):
    lease = await _acquire(sessions, ttl=60)

    async with sessions() as session:
        repo = ResourceLeaseRepository(session)
        renewed = await repo.renew(lease.token, ttl=600)
        await session.commit()

    assert renewed is not None
    assert renewed.token == lease.token
    assert renewed.execution_id == 1
    assert renewed.expires_at > lease.expires_at


async def test_expired_lease_can_be_taken_over_and_not_renewed(sessions):
    lease = await _acquire(sessions, execution_id=1)
    past = datetime.now(timezone.utc) - timedelta(seconds=1)

    async with sessions() as session:
        await session.execute(
            update(ResourceLease)
            .where(ResourceLease.lease_token == lease.token)
            .values(expires_at=past)
        )
        await session.commit()

        # 过期后不可续约
        assert await ResourceLeaseRepository(session).renew(lease.token, ttl=60) is None
        await session.commit()

    taken = await _acquire(sessions, execution_id=2)
    assert taken.execution_id == 2
    assert taken.token != lease.token


async def test_same_execution_can_reacquire(sessions):
    first = await _acquire(sessions, execution_id=7)

    async with sessions() as session:
        repo = ResourceLeaseRepository(session)
        again = await repo.acquire("device", "dev-1", 7, 60)
        await session.commit()

    assert first.token != again.token
    async with sessions() as session:
        rows = (await session.execute(select(ResourceLease))).scalars().all()
    assert len(rows) == 1
    assert str(rows[0].lease_token) == again.token


async def test_reap_expired(sessions):
    lease = await _acquire(sessions)
    past = datetime.now(timezone.utc) - timedelta(seconds=1)
    future = datetime.now(timezone.utc) + timedelta(seconds=600)

    async with sessions() as session:
        await session.execute(
            update(ResourceLease)
            .where(ResourceLease.lease_token == lease.token)
            .values(expires_at=past)
        )
        await session.commit()

        repo = ResourceLeaseRepository(session)
        assert await repo.reap_expired() == 1
        await session.commit()
        assert await repo.reap_expired(now=future) == 0
        await session.commit()
