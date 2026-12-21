"""CDR/告警采集时间窗口与异常传播回归测试（mock MySQL，不触碰设备）。"""

from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from app.services.alarm_collector import AlarmCollector
from app.services.cdr_collector import CdrDataCollector


def _mock_pool(cursor):
    conn = MagicMock()
    cursor_cm = AsyncMock()
    cursor_cm.__aenter__ = AsyncMock(return_value=cursor)
    cursor_cm.__aexit__ = AsyncMock(return_value=False)
    conn.cursor = MagicMock(return_value=cursor_cm)

    conn_cm = AsyncMock()
    conn_cm.__aenter__ = AsyncMock(return_value=conn)
    conn_cm.__aexit__ = AsyncMock(return_value=False)
    pool = MagicMock()
    pool.acquire = MagicMock(return_value=conn_cm)
    return pool


def _cursor():
    cursor = MagicMock()
    cursor.execute = AsyncMock()
    cursor.fetchall = AsyncMock(return_value=[])
    return cursor


@pytest.mark.asyncio
async def test_cdr_query_isolates_caller_callee_and_window_across_partitions():
    since = datetime(2026, 11, 23, 23, 59, 30)
    until = datetime(2026, 11, 24, 0, 1, 30)
    cursor = _cursor()
    cursor.fetchall.side_effect = [
        [],
        [{"Caller": "633001", "Callee": "633002", "Duration": 5, "EndReason": 0}],
    ]
    collector = CdrDataCollector(host="db", user="u", password="p", lookback_days=1)
    collector._pool = _mock_pool(cursor)

    records = await collector.query_by_caller_callee(
        "633001",
        "633002",
        target_date=date(2026, 11, 24),
        since=since,
        until=until,
        raise_on_error=True,
    )

    assert len(records) == 1
    assert cursor.execute.await_count == 2
    for call in cursor.execute.await_args_list:
        sql, params = call.args
        assert "caller=%s AND callee=%s" in sql
        assert "TrBeginDatetime >= %s" in sql
        assert "TrBeginDatetime <= %s" in sql
        assert params == (
            "633001",
            "633002",
            since.strftime("%Y-%m-%d %H:%M:%S"),
            until.strftime("%Y-%m-%d %H:%M:%S"),
        )


@pytest.mark.asyncio
async def test_cdr_default_table_uses_device_date_across_utc_midnight():
    cursor = _cursor()
    collector = CdrDataCollector(host="db", user="u", password="p", lookback_days=0)
    collector._pool = _mock_pool(cursor)
    device_local_now = datetime(2026, 11, 25, 0, 30, tzinfo=ZoneInfo("Asia/Shanghai"))

    with patch("app.services.cdr_collector.device_now", return_value=device_local_now):
        records = await collector.query_by_caller_callee("633001", "633002")

    assert records == []
    sql, params = cursor.execute.await_args.args
    assert "`cdr_20261125`" in sql
    assert "`cdr_20261124`" not in sql
    assert params == ("633001", "633002")


@pytest.mark.asyncio
async def test_cdr_utc_window_converts_to_device_local_with_inclusive_boundaries():
    since_utc = datetime(2026, 11, 24, 15, 59, 30, tzinfo=timezone.utc)
    until_utc = datetime(2026, 11, 24, 16, 1, 30, tzinfo=timezone.utc)
    cursor = _cursor()
    collector = CdrDataCollector(host="db", user="u", password="p", lookback_days=0)
    collector._pool = _mock_pool(cursor)

    await collector.query_by_caller_callee(
        "633001",
        "633002",
        target_date=date(2026, 11, 25),
        since=since_utc,
        until=until_utc,
    )

    sql, params = cursor.execute.await_args.args
    assert "`cdr_20261125`" in sql
    assert "TrBeginDatetime >= %s" in sql
    assert "TrBeginDatetime <= %s" in sql
    assert params == (
        "633001",
        "633002",
        "2026-11-24 23:59:30",
        "2026-11-25 00:01:30",
    )


@pytest.mark.asyncio
async def test_cdr_date_range_default_end_uses_device_date():
    cursor = _cursor()
    collector = CdrDataCollector(host="db", user="u", password="p")
    collector._pool = _mock_pool(cursor)
    device_local_now = datetime(2026, 11, 25, 0, 30, tzinfo=ZoneInfo("Asia/Shanghai"))

    with patch("app.services.cdr_collector.device_now", return_value=device_local_now):
        records = await collector.query_with_date_range(
            "633001", "633002", start_date=date(2026, 11, 24)
        )

    assert records == []
    tables = [call.args[0].split("`")[1] for call in cursor.execute.await_args_list]
    assert tables == ["cdr_20261124", "cdr_20261125"]


def test_cdr_from_settings_passes_device_timezone():
    settings = SimpleNamespace(
        ippbx_mysql_host="db",
        ippbx_mysql_port=3306,
        ippbx_mysql_user="u",
        ippbx_mysql_password="p",
        ippbx_mysql_database="ippbx",
        ippbx_cdr_table_prefix="cdr",
        ippbx_cdr_lookback_days=2,
        device_timezone="UTC",
    )
    assert CdrDataCollector.from_settings(settings).device_timezone == "UTC"


@pytest.mark.asyncio
async def test_cdr_query_error_propagates_in_strict_collection_mode():
    cursor = _cursor()
    cursor.execute.side_effect = RuntimeError("mysql unavailable")
    collector = CdrDataCollector(host="db", user="u", password="p")
    collector._pool = _mock_pool(cursor)

    with pytest.raises(RuntimeError, match="CDR 查询失败.*mysql unavailable"):
        await collector.query_by_caller_callee(
            "633001", "633002", since=datetime(2026, 11, 24, 10, 0), raise_on_error=True
        )


@pytest.mark.asyncio
async def test_cdr_query_error_default_mode_keeps_best_effort_compatibility():
    cursor = _cursor()
    cursor.execute.side_effect = RuntimeError("mysql unavailable")
    collector = CdrDataCollector(host="db", user="u", password="p", lookback_days=0)
    collector._pool = _mock_pool(cursor)

    records = await collector.query_by_caller_callee("633001", "633002")

    assert records == []


def test_cdr_rejects_inverted_window():
    with pytest.raises(ValueError, match="since.*until"):
        CdrDataCollector._build_query_sql(
            "CDR_20261124",
            since=datetime(2026, 11, 24, 10, 1),
            min_duration=0,
            until=datetime(2026, 11, 24, 10, 0),
        )


@pytest.mark.asyncio
async def test_cdr_query_aggregates_records_across_day_partitions():
    since = datetime(2026, 11, 23, 23, 59, 30)
    until = datetime(2026, 11, 24, 0, 1, 30)
    cursor = _cursor()
    cursor.fetchall.side_effect = [
        [{"Caller": "633001", "Callee": "633002", "Duration": 5,
          "EndReason": 0, "TrBeginDatetime": "2026-11-24 00:01:00"}],
        [{"Caller": "633001", "Callee": "633002", "Duration": 3,
          "EndReason": 0, "TrBeginDatetime": "2026-11-23 23:59:45"}],
    ]
    collector = CdrDataCollector(host="db", user="u", password="p", lookback_days=1)
    collector._pool = _mock_pool(cursor)

    records = await collector.query_by_caller_callee(
        "633001", "633002", target_date=date(2026, 11, 24),
        since=since, until=until, raise_on_error=True,
    )

    assert len(records) == 2
    assert [record["start_time"] for record in records] == [
        "2026-11-24 00:01:00", "2026-11-23 23:59:45",
    ]
    tables = [call.args[0].split("`")[1] for call in cursor.execute.await_args_list]
    assert tables == ["cdr_20261124", "cdr_20261123"]


def test_cdr_query_has_no_fixed_five_record_limit():
    sql = CdrDataCollector._build_query_sql(
        "CDR_20261124", since=datetime(2026, 11, 24, 10, 0), min_duration=0
    )
    assert "LIMIT" not in sql.upper()


@pytest.mark.asyncio
async def test_cdr_retry_with_zero_attempts_still_performs_one_query():
    collector = CdrDataCollector(host="db", user="u", password="p")
    collector.query_by_caller_callee = AsyncMock(return_value=[])

    records = await collector.query_with_retry(
        "633001", "633002", max_retries=0, retry_interval=0
    )

    assert records == []
    collector.query_by_caller_callee.assert_awaited_once()


@pytest.mark.asyncio
async def test_alarm_query_isolates_execution_window():
    since = datetime(2026, 11, 24, 10, 0)
    until = datetime(2026, 11, 24, 10, 1)
    cursor = _cursor()
    cursor.fetchall.side_effect = [
        [],
        [("log_alarm_20261124",)],
        [{
            "id": 7,
            "datetime": datetime(2026, 11, 24, 10, 0, 30),
            "level": 1,
            "type": 771,
            "description": "LOS告警(无码流)",
            "info": "TDM2: Loss of Signal",
        }],
    ]
    collector = AlarmCollector(host="db", user="u", password="p")
    collector._pool = _mock_pool(cursor)

    records = await collector.query_recent(since=since, until=until, raise_on_error=True)

    assert len(records) == 1
    assert records[0]["type"] == "LOS"
    query_calls = cursor.execute.await_args_list
    assert len(query_calls) == 3  # 基表、分区发现、当日分区
    for call in (query_calls[0], query_calls[2]):
        sql, params = call.args
        assert "t.datetime >= %s" in sql
        assert "t.datetime <= %s" in sql
        assert params[:2] == (
            since.strftime("%Y-%m-%d %H:%M:%S"),
            until.strftime("%Y-%m-%d %H:%M:%S"),
        )


@pytest.mark.asyncio
async def test_alarm_utc_window_converts_to_device_local_with_inclusive_boundaries():
    since_utc = datetime(2026, 11, 24, 15, 59, 30, tzinfo=timezone.utc)
    until_utc = datetime(2026, 11, 24, 16, 1, 30, tzinfo=timezone.utc)
    cursor = _cursor()
    cursor.fetchall.side_effect = [[], [("log_alarm_20261125",)], []]
    collector = AlarmCollector(host="db", user="u", password="p")
    collector._pool = _mock_pool(cursor)

    records = await collector.query_recent(since=since_utc, until=until_utc)

    assert records == []
    for call in (cursor.execute.await_args_list[0], cursor.execute.await_args_list[2]):
        sql, params = call.args
        assert "t.datetime >= %s" in sql
        assert "t.datetime <= %s" in sql
        assert params[:2] == ("2026-11-24 23:59:30", "2026-11-25 00:01:30")


@pytest.mark.asyncio
async def test_alarm_retry_normalizes_mixed_aware_and_naive_device_window():
    collector = AlarmCollector(host="db", user="u", password="p")
    collector.query_recent = AsyncMock(return_value=[])
    since_utc = datetime(2026, 11, 24, 16, 0, tzinfo=timezone.utc)
    until_device = datetime(2026, 11, 25, 0, 1)

    await collector.query_with_retry(since=since_utc, until=until_device, max_retries=1)

    collector.query_recent.assert_awaited_once_with(
        since=datetime(2026, 11, 25, 0, 0),
        until=until_device,
        raise_on_error=False,
    )


def test_alarm_from_settings_passes_device_timezone():
    settings = SimpleNamespace(
        ippbx_mysql_host="db",
        ippbx_mysql_port=3306,
        ippbx_mysql_user="u",
        ippbx_mysql_password="p",
        ippbx_mysql_database="ippbx",
        device_timezone="UTC",
    )
    assert AlarmCollector.from_settings(settings).device_timezone == "UTC"


@pytest.mark.asyncio
async def test_alarm_missing_base_table_is_empty_even_in_strict_mode():
    cursor = _cursor()
    cursor.execute.side_effect = [Exception(1146, "table missing"), None, None]
    cursor.fetchall.side_effect = [[("log_alarm_20261124",)], []]
    collector = AlarmCollector(host="db", user="u", password="p")
    collector._pool = _mock_pool(cursor)

    records = await collector.query_recent(
        since=datetime(2026, 11, 24, 10, 0), raise_on_error=True
    )

    assert records == []


@pytest.mark.asyncio
async def test_alarm_query_error_default_mode_keeps_best_effort_compatibility():
    cursor = _cursor()
    cursor.execute.side_effect = RuntimeError("mysql unavailable")
    collector = AlarmCollector(host="db", user="u", password="p")
    collector._pool = _mock_pool(cursor)

    records = await collector.query_recent(since=datetime(2026, 11, 24, 10, 0))

    assert records == []


@pytest.mark.asyncio
async def test_alarm_query_error_propagates_in_strict_collection_mode():
    cursor = _cursor()
    cursor.execute.side_effect = RuntimeError("mysql unavailable")
    collector = AlarmCollector(host="db", user="u", password="p")
    collector._pool = _mock_pool(cursor)

    with pytest.raises(RuntimeError, match="Alarm 查询失败.*mysql unavailable"):
        await collector.query_recent(
            since=datetime(2026, 11, 24, 10, 0), raise_on_error=True
        )
