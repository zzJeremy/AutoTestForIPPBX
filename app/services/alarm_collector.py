"""
IPPBX 告警日志采集器
从 IPPBX MySQL ippbx 库的 log_alarm 表及按日分区表 log_alarm_YYYYMMDD 中读取告警记录。

实际表结构（已通过 DESCRIBE 验证 2026-07-27）：
- log_alarm 基表：空（仅作 schema 占位）
- log_alarm_YYYYMMDD 日分区表：存放当日告警事件
- def_alarm 表：告警类型定义

log_alarm 列：
    id          int unsigned PK auto_increment
    datetime    datetime        告警时间戳
    level       tinyint         1=告警产生, 3=告警恢复
    type        int unsigned    FK -> def_alarm.type
    target      char(32)        告警目标（如 "Device Manager"）
    location    char(32)        位置（如 "1"）
    info        char(128)       告警详情（如 "TDM2: Loss of Signal"）
    confirm     tinyint         是否已确认
    upload      tinyint         是否已上传

def_alarm 列：
    type        smallint unsigned PK   告警类型编号（如 771=LOS）
    description varchar(64)            告警描述（如 "LOS告警(无码流)"）

E1 告警类型编号：
    769/770 = LFA 告警/恢复
    771/772 = LOS 告警/恢复
    773/774 = AIS 告警/恢复
    775/776 = RAI 告警/恢复
    777/778/779 = LOCK 告警
"""
import asyncio
import logging
import re
from datetime import date, datetime

import aiomysql

from app.config import Settings, setting_or
from app.core.device_time import to_device_naive

logger = logging.getLogger(__name__)

# log_alarm 日分区表名：log_alarm_YYYYMMDD（大小写不敏感）
LOG_ALARM_PARTITION_PATTERN = re.compile(r"^log_alarm_\d{8}$", re.IGNORECASE)

# log_alarm.level 数值 → AlarmVerifier 期望的 level 标签
# IPPBX 约定：1=告警产生(critical), 3=告警恢复(info)
LEVEL_MAP: dict[int, str] = {
    1: "critical",
    2: "major",
    3: "info",
    4: "warning",
}

# 从 def_alarm.description 提取告警类型代码的映射
# description 形如 "LOS告警(无码流)" / "LFA告警(帧失步)" / "LOS告警恢复正常"
# 提取前缀英文代码作为 type 字段，便于 AlarmVerifier 关键字匹配
ALARM_TYPE_CODE_PATTERN = re.compile(r"^([A-Z]+)")


def _retry_delay(elapsed: float, retry_interval: float) -> float:
    """重试等待：前 2s 用 0.25s，2–5s 用 1s，之后回到原间隔。

    retry_interval <= 0 时返回 0；原间隔小于网格时取原间隔，避免比旧实现更慢。
    """
    if retry_interval <= 0:
        return 0.0
    if elapsed < 2.0:
        grid = 0.25
    elif elapsed < 5.0:
        grid = 1.0
    else:
        grid = retry_interval
    return min(grid, retry_interval)


class AlarmCollector:
    """IPPBX 告警日志采集器（MySQL 直连）

    PBX 告警存储在 ippbx 库的 log_alarm 表及按日分区表 log_alarm_YYYYMMDD 中。
    基表 log_alarm 通常为空，实际数据写入当日分区表。本采集器自动发现并查询
    最近 N 个分区表（按名称排序），关联 def_alarm 获取类型描述。
    """

    def __init__(
        self,
        host: str,
        port: int = 3306,
        user: str | None = None,
        password: str | None = None,
        database: str = "ippbx",
        lookback_days: int = 7,
        device_timezone: str | None = None,
    ):
        user = setting_or(user, "device_db_user")
        password = setting_or(password, "device_db_password")
        self.host = host
        self.port = port
        self.user = user
        self.password = password
        self.database = database
        # 告警分区表不一定每天存在（无告警则不创建），需要更大的回溯窗口
        self.lookback_days = lookback_days
        self.device_timezone = setting_or(device_timezone, "device_timezone")
        self._pool: aiomysql.Pool | None = None

    @classmethod
    def from_settings(cls, settings: Settings) -> "AlarmCollector":
        """从应用配置创建实例"""
        return cls(
            host=settings.ippbx_mysql_host,
            port=settings.ippbx_mysql_port,
            user=settings.ippbx_mysql_user,
            password=settings.ippbx_mysql_password,
            database=settings.ippbx_mysql_database,
            lookback_days=7,  # 告警回溯 7 天，覆盖周末和假期无告警的日子
            device_timezone=getattr(settings, "device_timezone", None),
        )

    @classmethod
    def for_conn_params(cls, conn_params: dict, settings: Settings) -> "AlarmCollector":
        """从设备级连接参数创建实例（多设备：告警随用例绑定设备走）。"""
        return cls(
            host=conn_params["host"],
            port=conn_params["port"],
            user=conn_params["user"],
            password=conn_params["password"],
            database=conn_params.get("db", "ippbx"),
            lookback_days=7,  # 告警回溯 7 天，覆盖周末和假期无告警的日子
            device_timezone=getattr(settings, "device_timezone", None),
        )

    async def _ensure_pool(self) -> aiomysql.Pool:
        """惰性创建连接池"""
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
                maxsize=3,
            )
            logger.info(
                f"Alarm MySQL pool created: {self.user}@{self.host}:{self.port}/{self.database}"
            )
        return self._pool

    async def close(self):
        """关闭连接池"""
        if self._pool:
            self._pool.close()
            await self._pool.wait_closed()
            self._pool = None
            logger.info("Alarm MySQL pool closed")

    async def _discover_partition_tables(self, raise_on_error: bool = False) -> list[str]:
        """发现 log_alarm_YYYYMMDD 日分区表，按名称倒序返回最近的 N 个。

        策略：从 information_schema 查询所有 log_alarm_% 表，按名称倒序排序后
        取前 lookback_days + 2 个（覆盖回溯窗口 + 当天 + 缓冲）。
        不按日期过滤是因为无告警的日子不会创建分区表。
        """
        pool = await self._ensure_pool()
        try:
            async with pool.acquire() as conn:
                async with conn.cursor() as cursor:
                    await cursor.execute(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema=%s AND table_name LIKE %s "
                        "ORDER BY table_name DESC",
                        (self.database, "log_alarm_%"),
                    )
                    rows = await cursor.fetchall()
        except Exception as e:
            if raise_on_error:
                raise RuntimeError(f"Alarm 分区发现失败: {e}") from e
            logger.warning(f"_discover_partition_tables failed: {e}")
            return []

        candidates: list[str] = []
        for row in rows:
            table_name = row[0] if isinstance(row, (list, tuple)) else row
            table_name = str(table_name)
            # 跳过非 log_alarm_YYYYMMDD 格式的表（如 log_alarm 基表无后缀）
            if not LOG_ALARM_PARTITION_PATTERN.match(table_name):
                continue
            candidates.append(table_name)
        # 取最近 N 个分区表
        max_tables = self.lookback_days + 2
        result = candidates[:max_tables]
        logger.info(
            f"Discovered {len(candidates)} log_alarm partitions total, "
            f"querying latest {len(result)}: {result}"
        )
        return result

    @staticmethod
    def _normalize_record(row: dict) -> dict:
        """标准化告警记录字段，与 AlarmVerifier 兼容。

        AlarmVerifier 期望字段:
            - level: "critical" / "major" / "minor" / "warning"
            - type: 告警类型字符串（如 "LOS" / "AIS" / "RAI"）
            - message: 告警描述文本
            - timestamp: 时间戳字符串
            - active: 是否仍活跃（True=告警产生, False=已恢复）

        log_alarm + def_alarm JOIN 后的列:
            - datetime: 告警时间
            - level: 1=告警, 3=恢复
            - type: 数值类型编号（关联 def_alarm.type）
            - description (from def_alarm): 类型描述（如 "LOS告警(无码流)"）
            - info: 告警详情（如 "TDM2: Loss of Signal"）
            - target, location, confirm, upload
        """
        # 优先使用 def_alarm.description 作为类型描述
        description = (
            row.get("description")
            or row.get("Description")
            or ""
        )
        # 从描述中提取类型代码（如 "LOS告警(无码流)" → "LOS"）
        type_str = ""
        if description:
            match = ALARM_TYPE_CODE_PATTERN.match(description.strip())
            if match:
                type_str = match.group(1).upper()

        # level: 1=告警产生(critical), 3=告警恢复(info)
        raw_level = row.get("level", row.get("Level", 1))
        try:
            level_int = int(raw_level)
        except (ValueError, TypeError):
            level_int = 1
        level_str = LEVEL_MAP.get(level_int, "warning")
        # active: level=1 表示告警产生（活跃），level=3 表示已恢复
        active = (level_int == 1)

        # message: 优先用 info 字段，加上 description 作为上下文
        info_text = (
            row.get("info")
            or row.get("Info")
            or ""
        )
        message = str(info_text).strip()
        if not message:
            message = str(description).strip()
        elif description and description not in message:
            message = f"{message} [{description}]"

        # timestamp: datetime 字段
        timestamp = (
            row.get("datetime")
            or row.get("Datetime")
            or row.get("occur_time")
            or row.get("timestamp")
            or ""
        )

        return {
            "level": level_str,
            "type": type_str,
            "message": str(message),
            "timestamp": str(timestamp),
            "active": active,
            # 保留原始字段供调试
            "raw": {
                "id": str(row.get("id", "")),
                "datetime": str(timestamp),
                "level": str(level_int),
                "type_code": str(row.get("type", "")),
                "description": str(description),
                "target": str(row.get("target", "")),
                "location": str(row.get("location", "")),
                "info": str(info_text),
            },
        }

    async def _query_table(
        self,
        table_name: str,
        since: datetime | None = None,
        limit: int = 50,
        until: datetime | None = None,
        raise_on_error: bool = False,
    ) -> list[dict]:
        """查询单个分区表，LEFT JOIN def_alarm 获取类型描述。

        JOIN 条件: log_alarm.type = def_alarm.type（两者都是数值类型编号）
        aware 时间转换到设备时区；naive 时间按设备本地时间处理。
        """
        if since is not None:
            since = to_device_naive(since, self.device_timezone)
        if until is not None:
            until = to_device_naive(until, self.device_timezone)
        if since is not None and until is not None and since > until:
            raise ValueError("Alarm 查询窗口无效: since 必须不晚于 until")
        pool = await self._ensure_pool()
        sql = (
            f"SELECT t.id, t.datetime, t.level, t.type, t.target, t.location, "
            f"t.info, t.confirm, t.upload, d.description "
            f"FROM `{table_name}` t "
            f"LEFT JOIN `def_alarm` d ON t.type = d.type "
            f"WHERE 1=1"
        )
        params: list = []
        if since:
            sql += " AND t.datetime >= %s"
            params.append(since.strftime("%Y-%m-%d %H:%M:%S"))
        if until:
            sql += " AND t.datetime <= %s"
            params.append(until.strftime("%Y-%m-%d %H:%M:%S"))
        sql += " ORDER BY t.id DESC LIMIT %s"
        params.append(limit)

        try:
            async with pool.acquire() as conn:
                async with conn.cursor(aiomysql.DictCursor) as cursor:
                    await cursor.execute(sql, tuple(params))
                    rows = await cursor.fetchall()
            return rows
        except Exception as e:
            # 基表/分区表不存在表示该时间段没有对应记录，不是采集故障。
            missing_table = bool(e.args) and e.args[0] == 1146
            if missing_table:
                logger.debug(f"Alarm table absent, treated as empty: {table_name}")
                return []
            if raise_on_error:
                raise RuntimeError(f"Alarm 查询失败 ({table_name}): {e}") from e
            logger.warning(f"Alarm query failed on {table_name}: {e}")
            return []

    async def query_recent(
        self,
        since: datetime | None = None,
        target_date: date | None = None,
        limit: int = 50,
        until: datetime | None = None,
        raise_on_error: bool = False,
    ) -> list[dict]:
        """查询最近的告警记录。

        自动发现 log_alarm 基表及最近的日分区表，关联 def_alarm 获取类型描述，
        按时间倒序返回标准化记录。

        Args:
            since: 设备本地时间窗口下界（含）；aware 输入会转换，naive 输入视为设备本地时间
            target_date: 未使用（保留兼容性），分区发现按表名排序
            limit: 总返回记录数上限
            until: 设备本地时间窗口上界（含），避免混入后续批次告警
            raise_on_error: True 时把数据库异常抛给验证采集层

        Returns:
            标准化的告警记录列表
        """
        if since is not None:
            since = to_device_naive(since, self.device_timezone)
        if until is not None:
            until = to_device_naive(until, self.device_timezone)
        if since is not None and until is not None and since > until:
            raise ValueError("Alarm 查询窗口无效: since 必须不晚于 until")
        all_rows: list[dict] = []

        # 1) 先查基表 log_alarm（通常为空，但有些版本会写入）
        base_rows = await self._query_table(
            "log_alarm", since=since, until=until, limit=limit, raise_on_error=raise_on_error
        )
        if base_rows:
            all_rows.extend(base_rows)
            logger.info(f"log_alarm base table returned {len(base_rows)} rows")

        # 2) 查询最近的分区表
        partitions = await self._discover_partition_tables(raise_on_error=raise_on_error)
        per_table_limit = max(limit, 50)
        for table_name in partitions:
            rows = await self._query_table(
                table_name,
                since=since,
                until=until,
                limit=per_table_limit,
                raise_on_error=raise_on_error,
            )
            if rows:
                logger.info(f"{table_name} returned {len(rows)} rows")
                all_rows.extend(rows)
            if len(all_rows) >= limit * 2:
                break

        # 标准化并返回（按 timestamp 倒序，空 timestamp 排在最后）
        records = [self._normalize_record(row) for row in all_rows]
        records.sort(
            key=lambda r: r.get("timestamp", ""),
            reverse=True,
        )
        return records[:limit]

    async def query_with_retry(
        self,
        since: datetime | None = None,
        expected_type: str = "",
        max_retries: int = 5,
        retry_interval: float = 2.0,
        until: datetime | None = None,
        raise_on_error: bool = False,
    ) -> list[dict]:
        """带等待和重试的告警查询，避免告警未及时写入。

        Args:
            since: 设备本地时间窗口下界（含）；aware 输入会转换，naive 输入视为设备本地时间
            expected_type: 期望的告警类型（如 "LOS"）。若指定，则在找到匹配类型的
                告警时立即返回；否则重试至 max_retries。
            max_retries: 最大重试次数
            retry_interval: 重试间隔（秒）
            until: 时间窗口上界（含）
            raise_on_error: 是否把数据库异常抛给调用方

        Returns:
            标准化的告警记录列表
        """
        if since is not None:
            since = to_device_naive(since, self.device_timezone)
        if until is not None:
            until = to_device_naive(until, self.device_timezone)
        if since is not None and until is not None and since > until:
            raise ValueError("Alarm 查询窗口无效: since 必须不晚于 until")
        expected_upper = (expected_type or "").upper()
        records: list[dict] = []
        attempts = int(max_retries)
        interval = float(retry_interval or 0)

        def _ready_result(found: list[dict], attempt_no: int):
            if found:
                if expected_upper:
                    matched = [
                        r for r in found
                        if expected_upper in r.get("type", "").upper()
                        or expected_upper in r.get("message", "").upper()
                    ]
                    if matched:
                        logger.info(
                            f"Alarm found {len(matched)} {expected_upper} records "
                            f"(attempt {attempt_no}/{attempts})"
                        )
                        return matched
                    # 找到了告警但没有匹配类型，继续重试
                    logger.info(
                        f"Alarm found {len(found)} records but none matched "
                        f"type={expected_upper}, retrying..."
                    )
                    return None
                logger.info(
                    f"Alarm found {len(found)} records "
                    f"(attempt {attempt_no}/{attempts})"
                )
                return found
            logger.info(
                f"Alarm no records yet, retrying ({attempt_no}/{attempts})"
            )
            return None

        # retry_interval<=0 或仅一次尝试时保持旧行为（固定 attempts 次查询，不引入新等待）。
        if attempts <= 1 or interval <= 0:
            for attempt in range(attempts):
                records = await self.query_recent(
                    since=since, until=until, raise_on_error=raise_on_error
                )
                result = _ready_result(records, attempt + 1)
                if result is not None:
                    return result
                if attempt < attempts - 1:
                    await asyncio.sleep(interval)
        else:
            # 前密后疏网格：更早发现落库，但总等待窗口仍等于旧实现 (attempts-1)*interval。
            total_wait = max(0.0, (attempts - 1) * interval)
            waited = 0.0
            query_count = 0
            while True:
                query_count += 1
                records = await self.query_recent(
                    since=since, until=until, raise_on_error=raise_on_error
                )
                result = _ready_result(records, query_count)
                if result is not None:
                    return result
                remaining = total_wait - waited
                if remaining <= 1e-9:
                    break
                delay = min(_retry_delay(waited, interval), remaining)
                if delay <= 0:
                    break
                await asyncio.sleep(delay)
                waited += delay

        logger.warning(
            f"Alarm query retried {max_retries} times, returning best effort "
            f"(expected_type={expected_upper or 'any'}, found={len(records)})"
        )
        # 最后一次返回所有找到的记录（即使不匹配），便于 verifier 给出明确报错
        return records
