"""
CDR 话单数据采集器
从 IPPBX MySQL ippbx 库的 CDR_YYYYMMDD 日表中读取通话记录
"""
import asyncio
import logging
import re
from datetime import date, datetime, timedelta

import aiomysql

from app.config import Settings, setting_or
from app.core.device_time import device_now, to_device_naive

logger = logging.getLogger(__name__)

# end_reason 整数值 → 字符串标签映射
# 0=主机挂机, 1=被叫挂机, 2=未接通-CSU, 3=未接通-FS
END_REASON_MAP: dict[int, str] = {
    0: "NORMAL_CLEARING",
    1: "NORMAL_CLEARING",
    2: "TIMEOUT",
    3: "TIMEOUT",
}

# EndDetail 字段中的故障关键词 → 统一 end_reason 标签
# 用于从 EndDetail 文本（如"未接通-FS 临时故障"）中识别非正常结束原因
END_DETAIL_KEYWORDS: dict[str, str] = {
    "未接通": "FAILED",
    "临时故障": "FAILED",
    "FS 临时故障": "FAILED",
    "CSU": "TIMEOUT",
    "无应答": "TIMEOUT",
}

# EndDetail 数值代码 → end_reason 标签（Q.850 原因值 + SIP 状态码）
# IPPBX CDR 的 EndDetail 字段通常存放数值型释放原因码，而非文本。
# 这些码值比 EndReason 整数（仅区分正常/未接通）更精确地描述释放原因。
END_DETAIL_CODE_MAP: dict[int, str] = {
    1: "NOT_FOUND",         # Q.850 Unallocated Number
    16: "NORMAL_CLEARING",  # Q.850 Normal Call Clearing（含转接/取消的正常释放）
    17: "BUSY",             # Q.850 User Busy
    19: "TIMEOUT",          # Q.850 No Answer（用户不应答）
    404: "NOT_FOUND",       # SIP 404 Not Found
    486: "BUSY",            # SIP 486 Busy Here
    487: "CANCELLED",       # SIP 487 Request Terminated（呼叫被取消）
    488: "FAILED",          # SIP 488 Not Acceptable Here（协商失败）
}

# CDR 表名格式: cdr_YYYYMMDD / CDR_YYYYMMDD（大小写不敏感）
CDR_TABLE_PATTERN = re.compile(r"^[Cc][Dd][Rr]_\d{8}$")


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


class CdrDataCollector:
    """IPPBX CDR 话单采集器（MySQL 直连）"""

    def __init__(
        self,
        host: str,
        port: int = 3306,
        user: str | None = None,
        password: str | None = None,
        database: str = "ippbx",
        table_prefix: str = "cdr",
        lookback_days: int = 2,
        device_timezone: str | None = None,
    ):
        user = setting_or(user, "device_db_user")
        password = setting_or(password, "device_db_password")
        self.host = host
        self.port = port
        self.user = user
        self.password = password
        self.database = database
        self.table_prefix = table_prefix
        self.lookback_days = lookback_days
        self.device_timezone = setting_or(device_timezone, "device_timezone")
        self._pool: aiomysql.Pool | None = None

    @classmethod
    def from_settings(cls, settings: Settings) -> "CdrDataCollector":
        """从应用配置创建实例"""
        return cls(
            host=settings.ippbx_mysql_host,
            port=settings.ippbx_mysql_port,
            user=settings.ippbx_mysql_user,
            password=settings.ippbx_mysql_password,
            database=settings.ippbx_mysql_database,
            table_prefix=settings.ippbx_cdr_table_prefix,
            lookback_days=settings.ippbx_cdr_lookback_days,
            device_timezone=getattr(settings, "device_timezone", None),
        )

    @classmethod
    def for_conn_params(cls, conn_params: dict, settings: Settings) -> "CdrDataCollector":
        """从设备级连接参数创建实例（多设备：话单随用例绑定设备走）。

        表前缀/回看天数等采集策略仍取全局 settings；主机/端口/账号/密码/库名
        来自用例绑定设备（device_access.db_params_for_case）。未提供设备凭据时
        由调用方回退 ``from_settings``。
        """
        return cls(
            host=conn_params["host"],
            port=conn_params["port"],
            user=conn_params["user"],
            password=conn_params["password"],
            database=conn_params.get("db", "ippbx"),
            table_prefix=settings.ippbx_cdr_table_prefix,
            lookback_days=settings.ippbx_cdr_lookback_days,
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
            logger.info(f"CDR MySQL pool created: {self.user}@{self.host}:{self.port}/{self.database}")
        return self._pool

    async def close(self):
        """关闭连接池"""
        if self._pool:
            self._pool.close()
            await self._pool.wait_closed()
            self._pool = None
            logger.info("CDR MySQL pool closed")

    def _get_table_name(self, dt: date) -> str:
        """生成 CDR 日表名称: CDR_YYYYMMDD"""
        table_name = f"{self.table_prefix}_{dt.strftime('%Y%m%d')}"
        if not CDR_TABLE_PATTERN.match(table_name):
            raise ValueError(f"Invalid CDR table name: {table_name}")
        return table_name

    @staticmethod
    def _build_query_sql(
        table_name: str,
        since: datetime | None,
        min_duration: int,
        until: datetime | None = None,
        device_timezone: str | None = None,
    ) -> str:
        """构建 CDR 查询 SQL（OCR Suggestion #26：替代脆弱的 sql.replace）

        表名已通过 _get_table_name 的正则校验（CDR_YYYYMMDD 格式），
        因此可安全地直接插入 SQL，避免字符串替换带来的歧义。
        aware 时间转换到设备时区；naive 时间按设备本地时间处理。
        """
        if since is not None:
            since = to_device_naive(since, device_timezone)
        if until is not None:
            until = to_device_naive(until, device_timezone)
        if since is not None and until is not None and since > until:
            raise ValueError("CDR 查询窗口无效: since 必须不晚于 until")
        sql = f"SELECT * FROM `{table_name}` WHERE caller=%s AND callee=%s"
        if since:
            sql += " AND TrBeginDatetime >= %s"
        if until:
            sql += " AND TrBeginDatetime <= %s"
        if min_duration > 0:
            sql += " AND Duration >= %s"
        sql += " ORDER BY id DESC"
        return sql

    @staticmethod
    def _map_end_reason(value: int) -> str:
        """将 end_reason 整数值映射为字符串标签"""
        return END_REASON_MAP.get(value, f"UNKNOWN_{value}")

    @staticmethod
    def _normalize_record(row: dict) -> dict:
        """标准化 CDR 记录字段，与 CdrVerifier 兼容
        注意: IPPBX CDR 表列名使用大写开头（Caller, Callee, Duration, EndReason, EndDetail）
        """
        # 兼容大小写: 优先匹配实际列名（大写开头），fallback 到小写
        raw_caller = row.get("Caller") or row.get("caller") or ""
        raw_callee = row.get("Callee") or row.get("callee") or ""
        raw_duration = row.get("Duration") or row.get("duration") or 0
        raw_end_reason = row.get("EndReason") or row.get("end_reason") or 0
        raw_end_detail = row.get("EndDetail") or row.get("end_detail") or ""
        raw_start = row.get("TrBeginDatetime") or row.get("BeginDatetime") or row.get("start_time") or ""
        raw_answer = row.get("BeginDatetime") or row.get("answer_time") or ""

        # 转换 end_reason 为 int 再映射
        try:
            end_reason_int = int(raw_end_reason)
        except (ValueError, TypeError):
            end_reason_int = -1

        try:
            duration = int(raw_duration)
        except (ValueError, TypeError):
            duration = 0

        # 优先从 EndDetail 识别更精确的释放原因，再回退到 EndReason 整数映射
        end_reason_str = CdrDataCollector._map_end_reason(end_reason_int)
        end_detail_str = str(raw_end_detail).strip()

        # 1) EndDetail 为数值时，查 Q.850/SIP 释放原因码映射表
        #    （比 EndReason 整数更精确：区分 NOT_FOUND/BUSY/CANCELLED 等）
        try:
            end_detail_int = int(end_detail_str)
            if end_detail_int in END_DETAIL_CODE_MAP:
                end_reason_str = END_DETAIL_CODE_MAP[end_detail_int]
        except (ValueError, TypeError):
            pass

        # 2) EndDetail 为文本时，匹配故障关键词
        if end_detail_str:
            for keyword, label in END_DETAIL_KEYWORDS.items():
                if keyword in end_detail_str:
                    end_reason_str = label
                    break

        return {
            "caller": str(raw_caller),
            "callee": str(raw_callee),
            "duration": duration,
            "end_reason": end_reason_str,
            "end_detail": end_detail_str,
            "start_time": str(raw_start),
            "answer_time": str(raw_answer),
        }

    async def query_by_caller_callee(
        self,
        caller: str,
        callee: str,
        target_date: date | None = None,
        since: datetime | None = None,
        min_duration: int = 0,
        until: datetime | None = None,
        raise_on_error: bool = False,
    ) -> list[dict]:
        """
        按主被叫号码和时间窗口查询 CDR 记录

        Args:
            caller: 主叫号码
            callee: 被叫号码
            target_date: 设备本地查询日期；默认取 until 的设备日期，未指定 until 时取设备今天
            since: 设备本地时间窗口下界（含）；aware 输入会转换，naive 输入视为设备本地时间
            min_duration: 最小通话时长过滤（秒），0 表示不过滤；
                          正向场景传 1 以排除未接通记录
            until: 设备本地时间窗口上界（含），避免混入后续批次记录
            raise_on_error: True 时把数据库查询异常抛给调用方；
                            验证采集使用 True，避免异常退化为空结果后静默通过

        Returns:
            标准化的 CDR 记录列表
        """
        if since is not None:
            since = to_device_naive(since, self.device_timezone)
        if until is not None:
            until = to_device_naive(until, self.device_timezone)
        if target_date is None:
            target_date = (until or device_now(self.device_timezone)).date()

        pool = await self._ensure_pool()
        params: list = [caller, callee]
        if since:
            params.append(since.strftime("%Y-%m-%d %H:%M:%S"))
        if until:
            params.append(until.strftime("%Y-%m-%d %H:%M:%S"))
        if min_duration > 0:
            params.append(min_duration)

        # 一次呼叫可能跨越日表分区；遇到当前日有记录就返回会漏掉前一天的分支，
        # 也会让“CDR N 条”在跨日/多轮场景下永远凑不满。遍历窗口覆盖的日表并汇总。
        all_records: list[dict] = []
        lookback = max(0, int(self.lookback_days or 0))
        for offset in range(lookback + 1):
            query_date = target_date - timedelta(days=offset)
            table_name = self._get_table_name(query_date)
            sql = self._build_query_sql(
                table_name, since, min_duration, until=until,
                device_timezone=self.device_timezone,
            )
            try:
                async with pool.acquire() as conn:
                    async with conn.cursor(aiomysql.DictCursor) as cursor:
                        await cursor.execute(sql, tuple(params))
                        rows = await cursor.fetchall()
            except Exception as e:
                # 日表不存在是正常的跨日/空库场景，可继续回溯；其他数据库异常在
                # 验证采集模式下必须传播，不能让调用方把故障误判为“没有记录”。
                missing_table = bool(e.args) and e.args[0] == 1146
                if raise_on_error and not missing_table:
                    raise RuntimeError(f"CDR 查询失败 ({table_name}): {e}") from e
                if offset == 0:
                    logger.warning(f"CDR query failed on {table_name}: {e}")
                else:
                    logger.debug(f"CDR query skipped {table_name}: {e}")
                continue
            if rows:
                logger.info(f"CDR found {len(rows)} records in {table_name}")
                all_records.extend(self._normalize_record(row) for row in rows)

        all_records.sort(key=lambda record: record.get("start_time", ""), reverse=True)
        return all_records

    async def query_with_retry(
        self,
        caller: str,
        callee: str,
        expected_end_reason: str = "",
        since: datetime | None = None,
        max_retries: int = 6,
        retry_interval: float = 2.0,
        until: datetime | None = None,
        raise_on_error: bool = False,
        min_records: int = 1,
    ) -> list[dict]:
        """
        带等待和重试的 CDR 查询，避免 CDR 未写入或取到旧记录。

        Args:
            caller: 主叫号码
            callee: 被叫号码
            expected_end_reason: 期望的结束原因（负向场景非空）
            since: 测试开始时间，用于过滤旧记录
            max_retries: 最大重试次数
            retry_interval: 重试间隔（秒）
            until: 时间窗口上界（含）
            raise_on_error: 是否把数据库异常抛给调用方
            min_records: 期望最少记录数（多轮呼叫用例需等最后几条话单落库）；
                达到该数量即返回，否则继续重试

        Returns:
            标准化的 CDR 记录列表
        """
        # 负向场景（expected_end_reason 非空）允许 Duration=0 的未接通记录；
        # 正向场景要求 Duration>=1 以排除未接通的残留记录
        allow_zero_duration = bool(expected_end_reason)
        min_duration = 0 if allow_zero_duration else 1
        required = max(1, int(min_records or 1))
        attempts = max(1, int(max_retries or 0))

        # OCR Suggestion #25 修复：将 import asyncio 提升至模块顶部
        interval = float(retry_interval or 0)
        total_wait = max(0.0, (attempts - 1) * interval)

        # retry_interval<=0 或仅一次尝试时保持旧行为（固定 attempts 次查询，不引入新等待）。
        if attempts <= 1 or interval <= 0:
            records: list[dict] = []
            for attempt in range(attempts):
                records = await self.query_by_caller_callee(
                    caller,
                    callee,
                    since=since,
                    until=until,
                    min_duration=min_duration,
                    raise_on_error=raise_on_error,
                )
                if len(records) >= required:
                    return records
                if attempt < attempts - 1:
                    logger.info(
                        f"CDR 记录不足（{len(records)}/{required}），{interval}s 后重试 "
                        f"({attempt + 1}/{attempts})"
                    )
                    await asyncio.sleep(interval)
            logger.warning(
                f"CDR 查询重试 {attempts} 次后仍不足 {required} 条 ({caller}->{callee})"
            )
            return records

        # 前密后疏网格：更早发现落库，但总等待窗口仍等于旧实现 (attempts-1)*interval。
        waited = 0.0
        query_count = 0
        records = []
        while True:
            query_count += 1
            records = await self.query_by_caller_callee(
                caller,
                callee,
                since=since,
                until=until,
                min_duration=min_duration,
                raise_on_error=raise_on_error,
            )
            if len(records) >= required:
                return records
            remaining = total_wait - waited
            if remaining <= 1e-9:
                break
            delay = min(_retry_delay(waited, interval), remaining)
            if delay <= 0:
                break
            logger.info(
                f"CDR 记录不足（{len(records)}/{required}），{delay:.2f}s 后重试 "
                f"(第 {query_count} 次查询，总等待窗口 {total_wait:.1f}s)"
            )
            await asyncio.sleep(delay)
            waited += delay

        logger.warning(
            f"CDR 查询重试 {attempts} 次后仍不足 {required} 条 ({caller}->{callee})"
        )
        return records

    async def query_with_date_range(
        self,
        caller: str,
        callee: str,
        start_date: date,
        end_date: date | None = None,
    ) -> list[dict]:
        """
        按主被叫号码和时间范围查询 CDR 记录

        Args:
            caller: 主叫号码
            callee: 被叫号码
            start_date: 设备本地开始日期
            end_date: 设备本地结束日期，默认设备今天

        Returns:
            标准化的 CDR 记录列表
        """
        if end_date is None:
            end_date = device_now(self.device_timezone).date()

        pool = await self._ensure_pool()
        all_records: list[dict] = []

        current = start_date
        while current <= end_date:
            table_name = self._get_table_name(current)
            sql = f"SELECT * FROM `{table_name}` WHERE caller=%s AND callee=%s ORDER BY id DESC"
            try:
                async with pool.acquire() as conn:
                    async with conn.cursor(aiomysql.DictCursor) as cursor:
                        await cursor.execute(sql, (caller, callee))
                        rows = await cursor.fetchall()
                    for row in rows:
                        all_records.append(self._normalize_record(row))
            except Exception as e:
                logger.debug(f"CDR query skipped {table_name}: {e}")

            current += timedelta(days=1)

        return all_records
