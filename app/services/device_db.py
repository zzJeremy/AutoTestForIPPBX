"""
IPPBX 设备数据库访问工具

直接连接被测 IPPBX 设备的 MySQL，读取/校验补充业务开通状态。
主要用于测试用例在网管开通业务后，校验底层数据库对应表（num_business）
是否正确写入，作为"网管修改 → 应用 → 查库确认开通"流程的最后一环。

连接参数复用 app.config.Settings 的 ippbx_mysql_* 配置，连接池模式
参照 app/services/cdr_collector.py。

禁止对设备数据库操作做 mock：本模块的全部行为以真实设备 MySQL 为准。
"""

import logging

import aiomysql

from app.config import Settings, setting_or

logger = logging.getLogger(__name__)


# 补充业务编号（依据 references/ippbx_database_design.md §17 业务字典）
# 15=无条件前转, 16=无应答前转, 17=遇忙前转
BUSINESS_ID_UNCONDITIONAL_FORWARD = 15
BUSINESS_ID_NO_ANSWER_FORWARD = 16
BUSINESS_ID_BUSY_FORWARD = 17

# forward_type 名称 → business_id 映射
FORWARD_TYPE_TO_BUSINESS_ID: dict[str, int] = {
    "unconditional": BUSINESS_ID_UNCONDITIONAL_FORWARD,
    "no_answer": BUSINESS_ID_NO_ANSWER_FORWARD,
    "busy": BUSINESS_ID_BUSY_FORWARD,
}


class DeviceDb:
    """IPPBX 设备数据库访问（MySQL 直连）"""

    def __init__(
        self,
        host: str,
        port: int = 3306,
        user: str | None = None,
        password: str = "",
        database: str = "ippbx",
    ):
        user = setting_or(user, "device_db_user")
        self.host = host
        self.port = port
        self.user = user
        self.password = password
        self.database = database
        self._pool: aiomysql.Pool | None = None

    @classmethod
    def from_settings(cls, settings: Settings) -> "DeviceDb":
        """从应用配置创建实例"""
        return cls(
            host=settings.ippbx_mysql_host,
            port=settings.ippbx_mysql_port,
            user=settings.ippbx_mysql_user,
            password=settings.ippbx_mysql_password,
            database=settings.ippbx_mysql_database,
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
                f"DeviceDb MySQL pool created: {self.user}@{self.host}:{self.port}/{self.database}"
            )
        return self._pool

    async def close(self) -> None:
        """关闭连接池"""
        if self._pool:
            self._pool.close()
            await self._pool.wait_closed()
            self._pool = None
            logger.info("DeviceDb MySQL pool closed")

    async def fetch_one(self, sql: str, params: tuple = ()) -> dict | None:
        pool = await self._ensure_pool()
        async with pool.acquire() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute(sql, params)
                return await cursor.fetchone()

    async def fetch_all(self, sql: str, params: tuple | list = ()) -> list[dict]:
        pool = await self._ensure_pool()
        async with pool.acquire() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute(sql, params)
                return list(await cursor.fetchall())

    async def query_num_business(
        self, number: str, business_id: int
    ) -> dict | None:
        """
        查询号码的补充业务开通状态（num_business 表）。

        Args:
            number: 号码（被开通业务的号码，如前转的 B 号码）
            business_id: 业务编号（15/16/17 等）

        Returns:
            dict: {"number", "business_id", "enable", "value"} 或 None（无记录）
        """
        sql = (
            "SELECT number, business_id, enable, value "
            "FROM num_business WHERE number=%s AND business_id=%s LIMIT 1"
        )
        logger.debug(f"DeviceDb query num_business: ({number}, {business_id})")
        row = await self.fetch_one(sql, (number, business_id))
        if row is None:
            return None
        # 兼容大小写：MySQL 字段默认小写，但做防御性映射
        return {
            "number": row.get("number") or row.get("NUMBER"),
            "business_id": row.get("business_id") or row.get("BUSINESS_ID"),
            "enable": int(row.get("enable") or row.get("ENABLE") or 0),
            "value": row.get("value") or row.get("VALUE") or "",
        }

    async def is_forward_enabled(
        self, number: str, forward_type: str, target: str | None = None
    ) -> bool:
        """
        校验某号码的某类前转是否已正确开通。

        Args:
            number: 号码
            forward_type: "unconditional" / "no_answer" / "busy"
            target: 期望的转移目标号码；若提供则同时校验 value 匹配

        Returns:
            True 表示 enable=1 且（未提供 target 或 value==target）
        """
        if forward_type not in FORWARD_TYPE_TO_BUSINESS_ID:
            raise ValueError(f"Unknown forward_type: {forward_type}")
        business_id = FORWARD_TYPE_TO_BUSINESS_ID[forward_type]
        row = await self.query_num_business(number, business_id)
        if row is None or int(row["enable"]) != 1:
            return False
        if target is not None and str(row["value"]) != str(target):
            return False
        return True

    async def delete_business(self, number: str, business_id: int) -> int:
        """删除号码的指定补充业务记录，并提交事务。"""
        pool = await self._ensure_pool()
        async with pool.acquire() as conn:
            async with conn.cursor() as cursor:
                await cursor.execute(
                    "DELETE FROM num_business WHERE number=%s AND business_id=%s",
                    (number, business_id),
                )
                deleted = cursor.rowcount
            await conn.commit()
        return deleted

    async def disable_forward(self, number: str, forward_type: str) -> int:
        """删除指定号码的前转业务记录，用于测试清理。"""
        if forward_type not in FORWARD_TYPE_TO_BUSINESS_ID:
            raise ValueError(f"Unknown forward_type: {forward_type}")
        return await self.delete_business(number, FORWARD_TYPE_TO_BUSINESS_ID[forward_type])

    async def get_account_password(self, username: str) -> str | None:
        """从 num_account 表读取账号密码（注册密码单一事实源）。

        返回 None 表示账号不存在或密码为空；调用方不得用固定密码覆盖数据库中
        已存在的非空密码。
        """
        row = await self.fetch_one(
            "SELECT password FROM num_account WHERE username=%s LIMIT 1",
            (str(username),),
        )
        if row is None:
            return None
        password = row.get("password")
        if password is None:
            password = row.get("PASSWORD")
        if password is None:
            return None
        text = str(password)
        return text if text else None

    async def get_fxs_credentials(self, extension: str) -> dict | None:
        """查询分机的 SIP 注册凭据（FXS 及纯 SIP 分机通用）。

        IPPBX 的 SIP 注册账号名通常与分机号不同：
        - FXS 模拟分机（如 631000）：账号名存储在 num_attribute.fxs_account
          （如 6311000），同时 num_associated.username 也记录该映射。
        - 纯 SIP 分机（如 634997）：num_attribute.fxs_account 为 NULL，但
          num_associated.username 记录了真实 SIP 账号（如 7634997）。
        - 平台 SIP UA 号段（如 487xxx）：num_associated.username 为号码本身，
          num_account.password 为该账号在设备库中的实际密码（可能不是默认值）。

        注册密码以设备库 ``num_account`` 为权威来源；不固定使用步骤参数或
        全局默认密码。查询流程：
        1. 从 num_attribute 表按 number=extension 取 fxs_account；
        2. 若 fxs_account 为空，从 num_associated 表按 number=extension
           取 username（覆盖纯 SIP 分机场景）；
        3. 若仍未取到账号名，回退用分机号本身作为账号名查询 num_account；
        4. 从 num_account 表按 username=账号名 取 password；
        5. 找不到账号或密码为空返回 None（由调用方决定兜底/失败）。

        Args:
            extension: 分机号码（如 "631000"、"634997"、"487001"）

        Returns:
            dict: {"fxs_account": str, "password": str} 或 None（无关联账号）
        """
        logger.debug(f"DeviceDb query sip credentials for extension={extension}")

        # 第一步：查询 num_attribute.fxs_account（FXS 分机）
        attr_row = await self.fetch_one(
            "SELECT fxs_account FROM num_attribute WHERE number=%s LIMIT 1", (extension,)
        )
        sip_username: str | None = attr_row.get("fxs_account") if attr_row else None

        # 第二步：若 fxs_account 为空，查询 num_associated.username（纯 SIP 分机）
        if not sip_username:
            assoc_row = await self.fetch_one(
                "SELECT username FROM num_associated WHERE number=%s LIMIT 1", (extension,)
            )
            if assoc_row is not None:
                sip_username = assoc_row.get("username") or None

        # 第三步：账号映射缺失时兜底用分机号本身查 num_account
        if not sip_username:
            sip_username = str(extension) or None
        if not sip_username:
            return None

        # 第四步：查询 num_account.password（数据库为准）
        password = await self.get_account_password(sip_username)
        if password is None:
            logger.warning(
                f"SIP account '{sip_username}' for extension {extension} "
                f"not found or password empty in num_account table"
            )
            return None

        logger.info(
            f"DeviceDb SIP credentials resolved from num_account: extension={extension} "
            f"-> sip_username={sip_username}"
        )
        return {"fxs_account": sip_username, "password": password}

    async def get_number_registration(self, number: str) -> dict | None:
        """查询单个本局号码的可注册状态。

        返回值用于“号码是否合法”的判定，不回显密码：
        - ``num_list`` 必须存在；
        - ``num_attribute.is_blockd`` 必须为 0；
        - 必须能通过 FXS 账号或号码关联找到 ``num_account``，且密码非空；
        - ``fxs_port`` 为空表示 IP 用户(SIP)，非空表示 FXS 模拟用户。
        """
        sql = (
            "SELECT n.number, a.fxs_port, a.is_blockd, "
            "COALESCE(NULLIF(a.fxs_account, ''), na.username, n.number) AS sip_username "
            "FROM num_list n "
            "LEFT JOIN num_attribute a ON a.number=n.number "
            "LEFT JOIN num_associated na ON na.number=n.number "
            "LEFT JOIN num_account acc ON acc.username="
            "COALESCE(NULLIF(a.fxs_account, ''), na.username, n.number) "
            "WHERE n.number=%s AND n.num_type=1 "
            "AND COALESCE(a.is_blockd,0)=0 "
            "AND acc.username IS NOT NULL "
            "AND acc.password IS NOT NULL AND acc.password<>'' "
            "LIMIT 1"
        )
        row = await self.fetch_one(sql, (number,))
        if row is None:
            return None
        return {
            "number": str(row.get("number") or ""),
            "fxs_port": row.get("fxs_port"),
            "is_blockd": int(row.get("is_blockd") or 0),
            "sip_username": row.get("sip_username"),
        }

    async def get_number_type(self, number: str) -> dict:
        """查询号码是否为 FXS 用户（CSU/TEU/MIU/SIU 统一以 fxs_port 判定）。

        返回 ``{"number", "exists", "fxs", "fxs_port"}``：
        - ``num_attribute.fxs_port IS NOT NULL`` → FXS 用户（禁止作为 SIP UA 注册）；
        - ``fxs_port IS NULL`` → IP 用户(SIP)；
        - 号码不在 num_attribute → exists=False（只读判定，不抛异常）。
        """
        row = await self.fetch_one(
            "SELECT fxs_port FROM num_attribute WHERE number=%s LIMIT 1",
            (str(number),),
        )
        if row is None:
            return {
                "number": str(number),
                "exists": False,
                "fxs": False,
                "fxs_port": None,
            }
        fxs_port = row.get("fxs_port")
        return {
            "number": str(number),
            "exists": True,
            "fxs": fxs_port is not None,
            "fxs_port": fxs_port,
        }

    async def list_valid_numbers(
        self,
        *,
        fxs: bool,
        length: int,
        exclude: set[str] | None = None,
        limit: int = 1000,
        prefix: str | None = None,
    ) -> list[str]:
        """按接口类型列出可注册号码，按号码数值从大到小排序。

        - ``fxs=True``：只取 ``num_attribute.fxs_port IS NOT NULL`` 的模拟用户；
        - ``fxs=False``：只取 ``fxs_port IS NULL`` 的 IP 用户(SIP)；
        - ``prefix``：只取指定号段前缀（如 6U 专用 SIP UA 号段 ``487``）；
        - 必须存在关联 SIP 账号和非空密码，且未被闭塞；
        - ``exclude`` 在 SQL 的 ``LIMIT`` 之前排除，已用号码不会挤占候选窗口。
        """
        prefix_text = str(prefix).strip() if prefix is not None else ""
        if prefix_text and not prefix_text.isdigit():
            raise ValueError(f"invalid number prefix: {prefix!r}")
        port_condition = "a.fxs_port IS NOT NULL" if fxs else "a.fxs_port IS NULL"
        prefix_sql = ""
        prefix_params: list[object] = []
        if prefix_text:
            prefix_sql = "AND n.number LIKE %s "
            prefix_params.append(f"{prefix_text}%")
        excluded = sorted({str(item) for item in (exclude or set())})
        exclude_sql = ""
        if excluded:
            placeholders = ", ".join(["%s"] * len(excluded))
            exclude_sql = f"AND n.number NOT IN ({placeholders}) "
        sql = (
            "SELECT n.number FROM num_list n "
            "JOIN num_attribute a ON a.number=n.number "
            "LEFT JOIN num_associated na ON na.number=n.number "
            "JOIN num_account acc ON acc.username="
            "COALESCE(NULLIF(a.fxs_account, ''), na.username, n.number) "
            "WHERE n.num_type=1 AND COALESCE(a.is_blockd,0)=0 "
            f"AND {port_condition} "
            "AND acc.password IS NOT NULL AND acc.password<>'' "
            "AND CHAR_LENGTH(n.number)=%s "
            "AND n.number REGEXP '^[0-9]+$' "
            f"{prefix_sql}"
            f"{exclude_sql}"
            "ORDER BY CAST(n.number AS UNSIGNED) DESC LIMIT %s"
        )
        params: list[object] = [int(length), *prefix_params, *excluded, int(limit)]
        rows = await self.fetch_all(sql, params)
        excluded_set = set(excluded)
        return [
            str(row["number"])
            for row in rows
            if row.get("number") and str(row["number"]) not in excluded_set
        ]
