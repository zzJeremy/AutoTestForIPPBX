"""
DeviceDb 单元测试（mock aiomysql 连接池，不触碰真实设备）

覆盖：
- query_num_business 返回正确字段映射
- query_num_business 无记录返回 None
- is_forward_enabled 校验 enable + value
- is_forward_enabled 未知 forward_type 抛 ValueError
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services.device_db import (
    BUSINESS_ID_NO_ANSWER_FORWARD,
    BUSINESS_ID_UNCONDITIONAL_FORWARD,
    DeviceDb,
)


@pytest.fixture
def mock_pool():
    """mock aiomysql 连接池（acquire 返回 async context manager）"""
    pool = MagicMock()
    conn = MagicMock()
    cursor = MagicMock()
    cursor.execute = AsyncMock()
    cursor.fetchone = AsyncMock()
    cursor.fetchall = AsyncMock(return_value=[])
    cursor.rowcount = 1
    conn.commit = AsyncMock()
    # cursor 作为 async context manager
    cm_cursor = AsyncMock()
    cm_cursor.__aenter__ = AsyncMock(return_value=cursor)
    cm_cursor.__aexit__ = AsyncMock(return_value=False)
    conn.cursor = MagicMock(return_value=cm_cursor)
    # conn 作为 async context manager
    cm_conn = AsyncMock()
    cm_conn.__aenter__ = AsyncMock(return_value=conn)
    cm_conn.__aexit__ = AsyncMock(return_value=False)
    pool.acquire = MagicMock(return_value=cm_conn)
    return pool, cursor


@pytest.fixture
def device_db(mock_pool):
    db = DeviceDb(host="198.51.100.1", user="root", password="", database="ippbx")
    db._pool, _ = mock_pool
    return db


class TestQueryNumBusiness:
    @pytest.mark.asyncio
    async def test_returns_mapped_row(self, device_db, mock_pool):
        _, cursor = mock_pool
        cursor.fetchone.return_value = {
            "number": "661020",
            "business_id": BUSINESS_ID_UNCONDITIONAL_FORWARD,
            "enable": 1,
            "value": "634998",
        }
        row = await device_db.query_num_business("661020", BUSINESS_ID_UNCONDITIONAL_FORWARD)
        assert row is not None
        assert row["enable"] == 1
        assert row["value"] == "634998"
        assert row["business_id"] == BUSINESS_ID_UNCONDITIONAL_FORWARD
        cursor.execute.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_no_record_returns_none(self, device_db, mock_pool):
        _, cursor = mock_pool
        cursor.fetchone.return_value = None
        row = await device_db.query_num_business("661020", BUSINESS_ID_NO_ANSWER_FORWARD)
        assert row is None

    @pytest.mark.asyncio
    async def test_case_insensitive_columns(self, device_db, mock_pool):
        _, cursor = mock_pool
        cursor.fetchone.return_value = {
            "NUMBER": "661020",
            "BUSINESS_ID": 16,
            "ENABLE": 1,
            "VALUE": "634998",
        }
        row = await device_db.query_num_business("661020", 16)
        assert row["enable"] == 1
        assert row["value"] == "634998"


class TestIsForwardEnabled:
    @pytest.mark.asyncio
    async def test_enabled_with_matching_target(self, device_db, mock_pool):
        _, cursor = mock_pool
        cursor.fetchone.return_value = {
            "number": "661020", "business_id": 15, "enable": 1, "value": "634998"
        }
        assert await device_db.is_forward_enabled("661020", "unconditional", "634998") is True

    @pytest.mark.asyncio
    async def test_enabled_wrong_target(self, device_db, mock_pool):
        _, cursor = mock_pool
        cursor.fetchone.return_value = {
            "number": "661020", "business_id": 15, "enable": 1, "value": "634999"
        }
        assert await device_db.is_forward_enabled("661020", "unconditional", "634998") is False

    @pytest.mark.asyncio
    async def test_disabled(self, device_db, mock_pool):
        _, cursor = mock_pool
        cursor.fetchone.return_value = {
            "number": "661020", "business_id": 15, "enable": 0, "value": "634998"
        }
        assert await device_db.is_forward_enabled("661020", "unconditional", "634998") is False

    @pytest.mark.asyncio
    async def test_no_record(self, device_db, mock_pool):
        _, cursor = mock_pool
        cursor.fetchone.return_value = None
        assert await device_db.is_forward_enabled("661020", "busy", "634999") is False

    @pytest.mark.asyncio
    async def test_unknown_type_raises(self, device_db):
        with pytest.raises(ValueError, match="Unknown forward_type"):
            await device_db.is_forward_enabled("661020", "invalid_type", "634998")


class TestDeleteBusiness:
    @pytest.mark.asyncio
    async def test_disable_forward_deletes_and_commits(self, device_db, mock_pool):
        _, cursor = mock_pool
        deleted = await device_db.disable_forward("661020", "unconditional")
        assert deleted == 1
        cursor.execute.assert_awaited_once_with(
            "DELETE FROM num_business WHERE number=%s AND business_id=%s",
            ("661020", BUSINESS_ID_UNCONDITIONAL_FORWARD),
        )
        device_db._pool.acquire.return_value.__aenter__.return_value.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_disable_forward_unknown_type_raises(self, device_db):
        with pytest.raises(ValueError, match="Unknown forward_type"):
            await device_db.disable_forward("661020", "invalid")


class TestListValidNumbers:
    @pytest.mark.asyncio
    async def test_exclude_is_parameterized_before_limit(self, device_db, mock_pool):
        _, cursor = mock_pool
        cursor.fetchall.return_value = [
            {"number": "486000"},
            {"number": "485999"},
        ]

        result = await device_db.list_valid_numbers(
            fxs=True,
            length=6,
            exclude={"486003", "486001", "486002"},
            limit=2,
        )

        sql, params = cursor.execute.await_args.args
        assert "n.number NOT IN (%s, %s, %s)" in sql
        assert sql.index("NOT IN") < sql.index("LIMIT %s")
        assert params == [6, "486001", "486002", "486003", 2]
        assert result == ["486000", "485999"]

    @pytest.mark.asyncio
    async def test_empty_exclude_keeps_legacy_query(self, device_db, mock_pool):
        _, cursor = mock_pool

        await device_db.list_valid_numbers(fxs=False, length=6, limit=10)

        sql, params = cursor.execute.await_args.args
        assert "NOT IN" not in sql
        assert params == [6, 10]

    @pytest.mark.asyncio
    async def test_python_filter_remains_defensive(self, device_db, mock_pool):
        _, cursor = mock_pool
        cursor.fetchall.return_value = [
            {"number": "486002"},
            {"number": "486001"},
        ]

        result = await device_db.list_valid_numbers(
            fxs=True, length=6, exclude={"486002"}, limit=2
        )

        assert result == ["486001"]


class TestNumberTypeAndPassword:
    @pytest.mark.asyncio
    async def test_get_number_type_returns_fxs_flag(self, device_db, mock_pool):
        _, cursor = mock_pool
        cursor.fetchone.return_value = {"fxs_port": 597}
        fxs = await device_db.get_number_type("485085")
        assert fxs == {"number": "485085", "exists": True, "fxs": True, "fxs_port": 597}

        cursor.fetchone.return_value = {"fxs_port": None}
        ip = await device_db.get_number_type("487001")
        assert ip == {"number": "487001", "exists": True, "fxs": False, "fxs_port": None}

        cursor.fetchone.return_value = None
        missing = await device_db.get_number_type("999999")
        assert missing["exists"] is False and missing["fxs"] is False

    @pytest.mark.asyncio
    async def test_get_account_password_queries_num_account(self, device_db, mock_pool):
        _, cursor = mock_pool
        cursor.fetchone.return_value = {"password": "db-only-16chars"}
        assert await device_db.get_account_password("487123") == "db-only-16chars"
        sql, params = cursor.execute.await_args.args
        assert "FROM num_account" in sql and params == ("487123",)

    @pytest.mark.asyncio
    async def test_get_fxs_credentials_prefers_num_account_password(self, device_db, mock_pool):
        _, cursor = mock_pool
        cursor.fetchone.side_effect = [
            {"fxs_account": None},
            {"username": "487123"},
            {"password": "db-only-16chars"},
        ]
        result = await device_db.get_fxs_credentials("487123")
        assert result == {"fxs_account": "487123", "password": "db-only-16chars"}
        assert cursor.execute.await_count == 3

    @pytest.mark.asyncio
    async def test_get_fxs_credentials_falls_back_to_extension_for_num_account(
        self, device_db, mock_pool
    ):
        _, cursor = mock_pool
        cursor.fetchone.side_effect = [
            {"fxs_account": None},
            None,
            {"password": "direct-db-pw"},
        ]
        result = await device_db.get_fxs_credentials("287001")
        assert result == {"fxs_account": "287001", "password": "direct-db-pw"}

    @pytest.mark.asyncio
    async def test_list_valid_numbers_prefix_filters_sql(self, device_db, mock_pool):
        _, cursor = mock_pool
        cursor.fetchall.return_value = [{"number": "487995"}]
        result = await device_db.list_valid_numbers(
            fxs=False, length=6, prefix="487", exclude={"487996"}, limit=5
        )
        sql, params = cursor.execute.await_args.args
        assert "n.number LIKE %s" in sql
        assert sql.index("LIKE %s") < sql.index("NOT IN") < sql.index("LIMIT %s")
        assert params == [6, "487%", "487996", 5]
        assert result == ["487995"]

    @pytest.mark.asyncio
    async def test_list_valid_numbers_rejects_bad_prefix(self, device_db):
        with pytest.raises(ValueError, match="invalid number prefix"):
            await device_db.list_valid_numbers(fxs=False, length=6, prefix="48%")
