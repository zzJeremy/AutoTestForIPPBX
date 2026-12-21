"""被测设备能力检查：ippbx 库直连、SSH 主控、号码/字冠采集、生效判据。

设计要点（依据 shared-knowledge-base 项目记忆与 AGENTS.md 硬规则）：
- 全部走**设备级**凭据（devices 表 ssh_*/db_* 列），测不同设备不改全局配置；
- 只做**只读**检查与查询：SSH 默认执行 ``echo ok`` 探活，业务查询仅 SELECT；
  高频连续查询远程设备被明确禁止（sshd MaxSessions=1），调用方须自行节流；
- 凭据由调用方（API 层 / 验证执行器）经 ``repos.device.decrypt_credentials``
  解密后传入，本模块不接触 repositories（分层 services → BASE|models）。

数据库表语义依据 references/ippbx_database_design.md：
- ``num_list``/``num_attribute``/``num_account``：号码与 SIP 账号（生效判据）；
- ``num_business``：补充业务开通状态（网管修改后生效判据，15/16/17=前转）；
- ``route_list``.dial_rule：出局字冠/拨号规则（自动填充字冠来源）。
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Sequence
from contextlib import asynccontextmanager
from typing import Any, Optional, Protocol

logger = logging.getLogger(__name__)

IPPBX_DATABASE = "ippbx"


@asynccontextmanager
async def _mysql_conn(conn_params: dict[str, Any]):
    """按连接参数直连设备 MySQL（autocommit + 8s 超时），退出时关闭。"""
    import aiomysql

    conn = await aiomysql.connect(
        host=conn_params["host"], port=conn_params["port"], user=conn_params["user"],
        password=conn_params["password"], db=conn_params["db"], autocommit=True,
        connect_timeout=8,
    )
    try:
        yield conn
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001 - 关闭失败不影响结果
            pass


@asynccontextmanager
async def _device_db(conn_params: dict[str, Any]):
    """按连接参数打开 DeviceDb 并保证关闭。

    批次证据采集池激活时（worker 套件执行期间）按连接参数 key 复用同一个
    DeviceDb，不逐判据建池/关池；未激活时保持原「谁打开谁关闭」语义。
    """
    from app.services.device_db import DeviceDb

    host = conn_params["host"]
    port = conn_params["port"]
    user = conn_params["user"]
    password = conn_params["password"]
    database = conn_params["db"]

    pool = None
    try:
        from app.services.evidence_pool import get_batch_pool

        pool = get_batch_pool()
    except Exception:  # noqa: BLE001 - 池不可用不影响原路径
        pool = None

    if pool is not None:
        key = (str(host), int(port or 0), str(user), str(password or ""), str(database))
        db = await pool.get_or_create_device_db(
            key,
            lambda: DeviceDb(host=host, port=port, user=user, password=password, database=database),
        )
        yield db
        return

    db = DeviceDb(
        host=host, port=port, user=user, password=password, database=database,
    )
    try:
        yield db
    finally:
        await db.close()


class PrefixSource(Protocol):
    """按用例协议与目标局解析字冠的可注入来源。

    实现可读取权威配置表或外部规划数据；返回 ``None``/空串表示无匹配。
    默认自动填充流程不注入该来源，保持“首个 route_list 前缀”的历史行为。
    """

    async def __call__(
        self, *, protocol: Optional[str], target_office: Optional[str]
    ) -> Optional[str]: ...


def db_params_from_device(device, credentials: dict[str, Optional[str]]) -> dict[str, Any]:
    """从设备记录 + 已解密凭据构建 ippbx 库连接参数（主机=设备 IP）。"""
    host = str(getattr(device, "ip_address", "") or "").strip()
    if not host:
        raise ValueError("设备缺少 IP 地址，无法连接设备数据库")
    user = getattr(device, "db_user", None)
    if not user:
        raise ValueError("设备未配置数据库账号（db_user），请先在设备管理中完善")
    port = int(getattr(device, "db_port", None) or 3306)
    password = credentials.get("db_password") or ""
    return dict(host=host, port=port, user=str(user), password=password, db=IPPBX_DATABASE)


def ssh_params_from_device(device, credentials: dict[str, Optional[str]]) -> dict[str, Any]:
    """从设备记录 + 已解密凭据构建 SSH 连接参数。"""
    host = str(getattr(device, "ip_address", "") or "").strip()
    if not host:
        raise ValueError("设备缺少 IP 地址，无法 SSH 到主控")
    user = getattr(device, "ssh_user", None)
    if not user:
        raise ValueError("设备未配置 SSH 账号（ssh_user），请先在设备管理中完善")
    return dict(
        host=host,
        port=int(getattr(device, "ssh_port", None) or 22),
        username=str(user),
        password=credentials.get("ssh_password") or "",
    )


async def check_device_db(device, credentials: dict[str, Optional[str]]) -> dict[str, Any]:
    """检查设备 ippbx 库连通性与关键表，返回只读体检结果（不回显凭据）。"""
    import aiomysql

    conn_params = db_params_from_device(device, credentials)
    started = time.perf_counter()
    result: dict[str, Any] = {"ok": False, "host": conn_params["host"]}
    try:
        async with _mysql_conn(conn_params) as conn:
            async with conn.cursor(aiomysql.DictCursor) as cursor:
                for table, key in (
                    ("num_list", "num_list_count"),
                    ("route_list", "route_list_count"),
                    ("num_business", "num_business_count"),
                ):
                    await cursor.execute(f"SELECT COUNT(*) AS n FROM {table}")
                    row = await cursor.fetchone()
                    result[key] = int((row or {}).get("n") or 0)
        result["ok"] = True
    except Exception as exc:
        result["error"] = str(exc)
    result["latency_ms"] = round((time.perf_counter() - started) * 1000, 1)
    return result


async def check_device_ssh(
    device,
    credentials: dict[str, Optional[str]],
    *,
    command: str = "echo ok",
    timeout: float = 10.0,
) -> dict[str, Any]:
    """SSH 到设备主控执行只读探活命令（默认 ``echo ok``），返回输出（不回显凭据）。"""
    import asyncssh

    conn_params = ssh_params_from_device(device, credentials)
    started = time.perf_counter()
    result: dict[str, Any] = {"ok": False, "host": conn_params["host"], "command": command}
    try:
        async with asyncssh.connect(
            conn_params["host"], port=conn_params["port"],
            username=conn_params["username"], password=conn_params["password"],
            known_hosts=None, client_keys=[], agent_path=None, config=None,
            x509_trusted_certs=[], x509_trusted_cert_paths=[], login_timeout=8,
        ) as conn:
            proc = await conn.run(command, check=False, timeout=timeout)
            result["exit_code"] = proc.exit_status
            result["output"] = (proc.stdout or "").strip()
            if proc.stderr:
                result["stderr"] = proc.stderr.strip()
            result["ok"] = proc.exit_status == 0
    except Exception as exc:
        result["error"] = str(exc)
    result["latency_ms"] = round((time.perf_counter() - started) * 1000, 1)
    return result


async def db_list_valid_numbers(
    conn_params: dict[str, Any],
    *,
    fxs: bool,
    length: int = 6,
    limit: int = 50,
    exclude: Optional[set[str]] = None,
    prefix: Optional[str] = None,
) -> list[str]:
    """按接口类型/号段前缀列出设备上可注册的本局号码（自动填充号码来源）。"""
    kwargs: dict[str, Any] = {
        "fxs": fxs, "length": length, "exclude": exclude, "limit": limit,
    }
    if prefix is not None:
        kwargs["prefix"] = prefix
    async with _device_db(conn_params) as db:
        return await db.list_valid_numbers(**kwargs)


async def list_device_numbers(
    device,
    credentials: dict[str, Optional[str]],
    *,
    fxs: bool,
    length: int = 6,
    limit: int = 50,
    exclude: Optional[set[str]] = None,
    prefix: Optional[str] = None,
) -> list[str]:
    """按设备记录列出可注册号码（连接参数经 db_params_from_device 解析）。"""
    kwargs: dict[str, Any] = {
        "fxs": fxs, "length": length, "limit": limit, "exclude": exclude,
    }
    if prefix is not None:
        kwargs["prefix"] = prefix
    return await db_list_valid_numbers(
        db_params_from_device(device, credentials),
        **kwargs,
    )


def parse_dial_rule_prefix(dial_rule: str) -> str:
    """解析拨号规则的前导数字字冠："9xxxxxx" → "9"、"83@" → "83"。

    仅当字面段后跟随通配符（x/×/@/.）时才算字冠；纯字面规则（如 "*7788#"、
    精确号码路由）返回空串——它们不是"字冠+号码"的组合规则。
    """
    text = str(dial_rule or "").strip()
    if not text:
        return ""
    match = re.match(r"^([0-9*#]+)([xX×.@])", text)
    return match.group(1) if match else ""


def _normalized_protocol(value: Any) -> str:
    text = str(getattr(value, "value", value) or "").strip().casefold()
    key = re.sub(r"\s+", "", text)
    aliases = {
        "中国1号": "no1",
        "china1": "no1",
        "no.1": "no1",
        "no1": "no1",
        "ss7(isup/tup)": "ss7",
        "ss7": "ss7",
        "pri(dss1)": "pri",
        "pri": "pri",
    }
    return aliases.get(key, key)


def _normalized_office(value: Any) -> str:
    return re.sub(r"\s+", "", str(getattr(value, "value", value) or "").strip().casefold())


def _prefix_from_item(item: dict[str, Any]) -> str:
    prefix = str(item.get("prefix") or "").strip()
    if prefix:
        return prefix
    return parse_dial_rule_prefix(str(item.get("dial_rule") or ""))


def _is_outbound_item(item: dict[str, Any]) -> bool:
    direction_code = item.get("direction_code")
    try:
        if int(direction_code) == 1:
            return False
    except (TypeError, ValueError):
        pass
    direction = str(item.get("direction") or "")
    inbound = "来话" in direction or "入局" in direction
    return not (inbound and "双向" not in direction)


def select_route_prefix(
    prefixes: Sequence[dict[str, Any]],
    *,
    protocol: Optional[str] = None,
    target_office: Optional[str] = None,
) -> Optional[str]:
    """从路由/权威配置行中按协议与目标局选择字冠。

    行可提供 ``prefix``，或由 ``dial_rule`` 解析；协议字段接受
    ``protocol``/``signaling``，目标局字段接受 ``target_office``/``to``/``peer``。
    显式 ``direction_code=1`` 或“来话/入局（非双向）”行不参与出局选择。
    未提供筛选条件时返回首个可用前缀，保持默认行为；有筛选条件但无匹配时
    返回 ``None``，调用方不得静默回退到不相关的首个路由。
    """
    wanted_protocol = _normalized_protocol(protocol)
    wanted_office = _normalized_office(target_office)
    for item in prefixes:
        if not _is_outbound_item(item):
            continue
        prefix = _prefix_from_item(item)
        if not prefix:
            continue
        if wanted_office:
            item_office = (
                item.get("target_office")
                or item.get("to")
                or item.get("peer")
                or item.get("peer_office")
            )
            if _normalized_office(item_office) != wanted_office:
                continue
        if wanted_protocol:
            item_protocol = item.get("protocol") or item.get("signaling")
            if _normalized_protocol(item_protocol) != wanted_protocol:
                continue
        return prefix
    return None


async def db_list_prefixes(
    conn_params: dict[str, Any],
    *,
    prefix_parser: Optional[Callable[[str], str]] = None,
) -> list[dict[str, Any]]:
    """读取出局路由规则（route_list.dial_rule）作为字冠来源。

    返回 [{route_id, route_name, dial_rule, prefix}]；``prefix`` 为拨号规则
    前导数字，无法解析时为空串。``prefix_parser`` 可注入不同的规则解析器。
    """
    import aiomysql

    rows: list[dict[str, Any]] = []
    parser = prefix_parser or parse_dial_rule_prefix
    async with _mysql_conn(conn_params) as conn:
        async with conn.cursor(aiomysql.DictCursor) as cursor:
            await cursor.execute(
                "SELECT route_id, route_name, dial_rule FROM route_list ORDER BY route_id"
            )
            for row in await cursor.fetchall():
                dial_rule = str(row.get("dial_rule") or "")
                rows.append({
                    "route_id": row.get("route_id"),
                    "route_name": row.get("route_name"),
                    "dial_rule": dial_rule,
                    "prefix": parser(dial_rule),
                })
    return rows


async def list_device_prefixes(
    device,
    credentials: dict[str, Optional[str]],
    *,
    prefix_parser: Optional[Callable[[str], str]] = None,
) -> list[dict[str, Any]]:
    """按设备记录读取出局字冠（连接参数经 db_params_from_device 解析）。"""
    conn_params = db_params_from_device(device, credentials)
    if prefix_parser is None:
        return await db_list_prefixes(conn_params)
    return await db_list_prefixes(conn_params, prefix_parser=prefix_parser)


async def db_get_number_registration(
    conn_params: dict[str, Any], number: str
) -> Optional[dict[str, Any]]:
    """查询单个号码在本设备的注册生效状态（num_list 存在、未闭塞、有可注册账号）。

    Returns:
        {"number","fxs_port","is_blockd","sip_username"} 或 None（未开通/不可用）。
    """
    async with _device_db(conn_params) as db:
        return await db.get_number_registration(str(number))


async def db_verify_business(
    conn_params: dict[str, Any],
    *,
    number: str,
    business_id: int,
    expected_enable: bool = True,
    expected_value: Optional[str] = None,
) -> dict[str, Any]:
    """网管配置修改后的生效判据：查 num_business 实际状态并与期望比对。"""
    async with _device_db(conn_params) as db:
        row = await db.query_num_business(str(number), int(business_id))

    actual_enable = bool(row and int(row.get("enable") or 0) == 1)
    actual_value = (row or {}).get("value") or ""
    matched = actual_enable == bool(expected_enable) and (
        expected_value is None or str(actual_value) == str(expected_value)
    )
    return {
        "ok": matched,
        "number": str(number),
        "business_id": int(business_id),
        "actual_enable": actual_enable,
        "actual_value": actual_value,
        "expected_enable": bool(expected_enable),
        "expected_value": expected_value,
    }


async def verify_device_business(
    device,
    credentials: dict[str, Optional[str]],
    *,
    number: str,
    business_id: Optional[int] = None,
    forward_type: Optional[str] = None,
    expected_enable: bool = True,
    expected_value: Optional[str] = None,
) -> dict[str, Any]:
    """按设备记录验证业务生效（连接参数经 db_params_from_device 解析）。"""
    if business_id is None and forward_type is None:
        raise ValueError("必须提供 business_id 或 forward_type")
    if business_id is None:
        from app.services.device_db import FORWARD_TYPE_TO_BUSINESS_ID

        if forward_type not in FORWARD_TYPE_TO_BUSINESS_ID:
            raise ValueError(
                f"Unknown forward_type: {forward_type}. "
                f"Valid values: {sorted(FORWARD_TYPE_TO_BUSINESS_ID)}"
            )
        business_id = FORWARD_TYPE_TO_BUSINESS_ID[forward_type]
    conn_params = db_params_from_device(device, credentials)
    return await db_verify_business(
        conn_params,
        number=number,
        business_id=int(business_id),
        expected_enable=expected_enable,
        expected_value=expected_value,
    )


async def db_params_for_case(
    repos,
    test_case,
    *,
    default_device_id: Optional[int] = None,
) -> Optional[dict[str, Any]]:
    """按用例解析 ippbx 库连接参数（多设备：CDR/告警/自愈随用例走设备）。

    优先级：用例 ``caller_device_id`` 绑定 > ``default_device_id``（执行级设备）。
    设备不存在或未配置数据库账号/凭据不可解密时返回 None，由调用方回退
    全局 settings（历史行为）。
    """
    device_id = getattr(test_case, "caller_device_id", None) or default_device_id
    if not device_id:
        return None
    try:
        device = await repos.device.get(int(device_id))
        if device is None or not getattr(device, "db_user", None):
            return None
        credentials = repos.device.decrypt_credentials(
            device, include_sip=False, include_web=False, include_db=True
        )
        return db_params_from_device(device, credentials)
    except Exception as exc:
        logger.warning(
            f"Per-case device db params unavailable (device {device_id}): {exc}"
        )
        return None
