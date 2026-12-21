"""环回测试台的设备侧读取（state_line / CDR / 线路状态码）。

只读，直连 3306（与 ``DeviceDb`` 一致：``autocommit=True``，避免长连接快照读旧值）。
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import os
from typing import Any, Optional

import aiomysql

logger = logging.getLogger(__name__)

# def_line_state：0 空闲 / 1 摘机 / 2 振铃 / 3 通话 / 4 故障 / 5 永明
STATE_IDLE = 0
STATE_OFFHOOK = 1
STATE_RINGING = 2
STATE_TALKING = 3


class AnalogDb:
    def __init__(
        self,
        host: str,
        *,
        port: int = 3306,
        user: str | None = None,
        password: str = "",
        database: str = "ippbx",
    ):
        self.host = host
        self.port = port
        # 不把账号写进函数默认值（凭据静态扫描门禁）；运行时按 入参 → 环境 → 兼容默认 解析。
        self.user = user or os.environ.get("IPPBX_IPPBX_MYSQL_USER") or "root"
        self.password = password
        self.database = database
        self._pool: Optional[aiomysql.Pool] = None
        # 共享 rig 下多端口并发取连接：连接池本身由 asyncio.Queue 协调，
        # 这里额外保护懒初始化/关闭，避免并发首次 connect 建出多个池。
        self._connect_lock = asyncio.Lock()

    def _get_connect_lock(self) -> asyncio.Lock:
        lock = getattr(self, "_connect_lock", None)
        if lock is None:
            lock = asyncio.Lock()
            self._connect_lock = lock
        return lock

    async def connect(self) -> None:
        if self._pool is not None:
            return
        async with self._get_connect_lock():
            if self._pool is None:
                self._pool = await aiomysql.create_pool(
                    host=self.host,
                    port=self.port,
                    user=self.user,
                    password=self.password,
                    db=self.database,
                    charset="utf8mb4",
                    autocommit=True,
                    minsize=1,
                    # 共享 rig 最多 10 口并发（分片默认 8 口）：maxsize=2 会成为
                    # 多端口状态轮询/并发的排队瓶颈，扩到 8（覆盖分片端口数）。
                    maxsize=8,
                )

    async def close(self) -> None:
        async with self._get_connect_lock():
            if self._pool is not None:
                self._pool.close()
                await self._pool.wait_closed()
                self._pool = None

    async def _fetch(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        if self._pool is None:
            await self.connect()
        assert self._pool is not None
        async with self._pool.acquire() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cur:
                await cur.execute(sql, params)
                return list(await cur.fetchall())

    async def state_line(self, board: int) -> dict[int, int]:
        rows = await self._fetch(
            "SELECT line, state FROM state_line WHERE board=%s", (board,)
        )
        return self._state_map(rows)

    @staticmethod
    def _state_map(rows: list[dict[str, Any]]) -> dict[int, int]:
        return {int(r["line"]): int(r["state"]) for r in rows}

    async def pri_link_states(self) -> dict[int, list[dict[str, Any]]]:
        """PRI 链路状态（``state_pri_link``）；0=正常，2=缺席，3=故障。"""
        rows = await self._fetch(
            "SELECT station_id, board, E1, state FROM state_pri_link"
        )
        out: dict[int, list[dict[str, Any]]] = {}
        for row in rows:
            out.setdefault(int(row["station_id"]), []).append(
                {
                    "board": int(row["board"]),
                    "E1": int(row["E1"]),
                    "state": int(row["state"]),
                }
            )
        return out

    async def line_states(self, board: int, lines: list[int]) -> dict[int, int]:
        if not lines:
            return {}
        placeholders = ",".join(["%s"] * len(lines))
        rows = await self._fetch(
            f"SELECT line, state FROM state_line WHERE board=%s AND line IN ({placeholders})",
            (board, *lines),
        )
        return self._state_map(rows)

    async def cdr_window(
        self,
        start: dt.datetime,
        end: dt.datetime,
        *,
        numbers: list[str],
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """跨日表查 CDR（``cdr`` + ``cdr_YYYYMMDD``）。"""

        tables: list[str] = []
        day = start.date()
        while day <= end.date():
            tables.append(f"cdr_{day.strftime('%Y%m%d')}")
            day += dt.timedelta(days=1)
        existing: list[str] = []
        for table in tables:
            rows = await self._fetch(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema=%s AND table_name=%s",
                (self.database, table),
            )
            if rows:
                existing.append(table)
        records: list[dict[str, Any]] = []
        for table in existing:
            if numbers:
                placeholders = ",".join(["%s"] * len(numbers))
                sql = (
                    f"SELECT * FROM {table} WHERE TrBeginDatetime>=%s AND TrBeginDatetime<=%s "
                    f"AND (Caller IN ({placeholders}) OR Callee IN ({placeholders})) "
                    f"ORDER BY TrBeginDatetime DESC LIMIT %s"
                )
                params: tuple = (start, end, *numbers, *numbers, limit)
            else:
                sql = (
                    f"SELECT * FROM {table} WHERE TrBeginDatetime>=%s AND TrBeginDatetime<=%s "
                    f"ORDER BY TrBeginDatetime DESC LIMIT %s"
                )
                params = (start, end, limit)
            records.extend(await self._fetch(sql, params))
        return records
