"""单板日志配置只读探测（SSH，经主控跳板）。

平台运行在 181，能直连主控（如 198.51.100.6），但**直连不到背板网段**
（文档示例网段）。线卡的 SSH 管理网必须经主控做 SSH 隧道。

探测内容（全部只读，不写设备）：

- ``atca-get-board-type`` / ``atca-get-board-id``：板型与 0-based 板位；
- ``/examplevendor/etc/<板型>.conf`` 的 ``[Logger]`` / ``[Board]`` 段。

约束：

- 设备 sshd 常有 ``MaxSessions=1``，且连续多命令会断连 → **一次连接只跑一条
  合并命令**，板卡之间串行，失败即返回 ``error`` 不重试轰炸。
- 绝不在这里改配置；启用日志属于写操作，必须走 ``scripts/atip lease`` + 维护窗口。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Iterable, Sequence

from app.services.pbx_log.boards import BoardInfo, board_name_from_ip, board_type_of
from app.services.pbx_log.logger_conf import (
    conf_path_for,
    parse_board_section,
    parse_logger_conf,
)

logger = logging.getLogger(__name__)

# 服务进程（ippbx）不能依赖 /home/ippbx/.ssh 默认私钥/配置；显式关闭自动发现。
_SSH_DEFAULTS = dict(
    known_hosts=None,
    client_keys=[],
    agent_path=None,
    config=None,
    x509_trusted_certs=[],
    x509_trusted_cert_paths=[],
)

__all__ = [
    "backplane_addr_for_slot",
    "line_card_hosts_for_slot",
    "probe_device",
    "probe_host",
]

def line_card_hosts_for_slot(slot: int) -> tuple[str, ...]:
    """接口板 SSH 管理地址随主控槽位变化（真机实测）。

    - 主控 slot1（board id 0）：接口板管理网 198.51.100.4~106
    - 主控 slot2（board id 1）：接口板管理网 198.51.100.5~106

    背板 syslog 源网段与管理网不同，且部分网段仅在特定槽位可达。
    """
    if int(slot) == 1:
        return ("198.51.100.4", "198.51.100.64", "198.51.100.65")
    return ("198.51.100.5", "198.51.100.61", "198.51.100.62")


def backplane_addr_for_slot(slot: int) -> str:
    """主控同网段背板地址（[Logger] addr 的目标）。

    slot1 -> 198.51.100.16；slot2 -> 198.51.100.17（真机实测）。
    """
    slot = int(slot)
    return "198.51.100.16" if slot == 1 else "198.51.100.17"

# 一条命令读全部所需信息，避免多次 exec 触发 MaxSessions/断连
_PROBE_CMD = r"""
set -e
echo "@@TYPE"; atca-get-board-type 2>/dev/null || echo unknown
echo "@@ID"; atca-get-board-id 2>/dev/null || echo -1
echo "@@CONF64:csu";  sed -n '1,999p' /examplevendor/etc/csu.conf 2>/dev/null | base64
echo "@@CONF64:teu";  sed -n '1,999p' /examplevendor/etc/teu.conf 2>/dev/null | base64
echo "@@CONF64:siu";  sed -n '1,999p' /examplevendor/etc/siu.conf 2>/dev/null | base64
echo "@@CONF64:miu";  sed -n '1,999p' /examplevendor/etc/miu.conf 2>/dev/null | base64
"""


def _parse_probe_output(text: str) -> tuple[str, int | None, dict[str, str]]:
    """解析合并命令输出 → (board_type, board_id, {conf_type: content})。"""
    board_type = "unknown"
    board_id: int | None = None
    confs: dict[str, str] = {}
    mode = "idle"  # idle | type | id | conf | conf64
    current_conf: str | None = None
    buffer: list[str] = []

    def flush() -> None:
        nonlocal buffer
        if current_conf is not None and buffer:
            if mode == "conf":
                confs[current_conf] = "\n".join(buffer)
            elif mode == "conf64":
                try:
                    import base64

                    confs[current_conf] = base64.b64decode(
                        "".join(buffer).strip()
                    ).decode("latin-1")
                except Exception:  # noqa: BLE001
                    confs[current_conf] = ""
        buffer = []

    for line in text.splitlines():
        if line.startswith("@@TYPE"):
            flush()
            mode = "type"
            continue
        if line.startswith("@@ID"):
            flush()
            mode = "id"
            continue
        if line.startswith("@@CONF64:"):
            flush()
            current_conf = line.split(":", 1)[1].strip()
            mode = "conf64"
            continue
        if line.startswith("@@CONF:"):
            flush()
            current_conf = line.split(":", 1)[1].strip()
            mode = "conf"
            continue
        if line.startswith("@@"):
            continue

        if mode == "type":
            value = line.strip().lower()
            if value and value not in {"unknown", "-1"}:
                board_type = value
            mode = "idle"
            continue
        if mode == "id":
            value = line.strip()
            try:
                number = int(value)
            except ValueError:
                number = -1
            board_id = number if number >= 0 else None
            mode = "idle"
            continue
        if mode in {"conf", "conf64"}:
            buffer.append(line)
    flush()
    return board_type, board_id, confs


async def probe_host(
    host: str,
    *,
    username: str,
    password: str,
    tunnel=None,
    timeout: float = 10.0,
    backplane_ip: str | None = None,
) -> BoardInfo:
    """探测单块板卡（host 为 SSH 管理地址）。"""
    import asyncssh

    try:
        async with asyncssh.connect(
            host,
            username=username,
            password=password,
            **_SSH_DEFAULTS,
            tunnel=tunnel,
            connect_timeout=timeout,
        ) as conn:
            result = await asyncio.wait_for(conn.run(_PROBE_CMD, check=False), timeout=timeout)
            board_type, board_id, confs = _parse_probe_output(result.stdout or "")
            conf_text = confs.get(board_type) or ""
            logger_conf = parse_logger_conf(conf_text) if conf_text else None
            board_section = parse_board_section(
                {"Board": _extract_section(conf_text, "Board")}
            )
            name = board_name_from_ip(backplane_ip)
            if name == "unknown" and board_type in {"teu", "siu", "miu"}:
                name = board_type
            if name == "unknown" and board_type == "csu":
                name = "csu_master"
            return BoardInfo(
                name=name,
                board_type=board_type if board_type != "unknown" else board_type_of(name),
                ip=backplane_ip,
                ssh_ip=host,
                slot=(board_id + 1) if board_id is not None and board_id >= 0 else None,
                source="probe",
                reachable=True,
                logger=logger_conf,
                conf_path=conf_path_for(board_type),
                extra={
                    "conf_board_slot": board_section.slot,
                    "conf_cli_port": board_section.cli_port,
                    "logger_issues": _issues(board_type, logger_conf),
                },
            )
    except Exception as exc:  # noqa: BLE001 - 探测失败必须降级为证据，不阻断用例
        logger.info("PBX 日志配置探测失败 host=%s: %s", host, type(exc).__name__)
        return BoardInfo(
            name=board_name_from_ip(backplane_ip),
            board_type="unknown",
            ip=backplane_ip,
            ssh_ip=host,
            source="probe",
            reachable=False,
            error=f"{type(exc).__name__}: {str(exc)[:200]}",
        )


def _extract_section(text: str, name: str) -> dict[str, str]:
    from app.services.pbx_log.logger_conf import parse_conf

    return parse_conf(text).get(name) or {}


def _issues(board_type: str, logger_conf) -> list[str]:
    if logger_conf is None:
        return ["未读到 [Logger] 配置"]
    from app.services.pbx_log.logger_conf import conf_issues

    return conf_issues(logger_conf, board_type=board_type)


async def _scan_board_hosts(
    host: str,
    *,
    username: str,
    password: str,
    subnet: str,
    timeout: float,
) -> list[str]:
    """在主控上扫描背板管理网段，返回有响应的地址。

    不写死 6U 的 .104~.106：不同机型/板位数量不同，扫描 .101~.112 后
    再用 atca 板型识别。仅响应主机才建 SSH，避免 11 次超时。
    """
    import asyncssh

    script = (
        "for i in 101 102 103 104 105 106 107 108 109 110 111 112; do "
        f"ping -c1 -W1 {subnet}.$i >/dev/null 2>&1 && echo $i; done; true"
    )
    try:
        async with asyncssh.connect(
            host,
            username=username,
            password=password,
            connect_timeout=timeout,
            **_SSH_DEFAULTS,
        ) as conn:
            result = await asyncio.wait_for(conn.run(script, check=False), timeout=timeout + 8)
            return [
                f"{subnet}.{line.strip()}"
                for line in (result.stdout or "").splitlines()
                if line.strip().isdigit()
            ]
    except Exception:  # noqa: BLE001
        return []


async def probe_device(
    host: str,
    *,
    username: str,
    password: str,
    line_cards: Sequence[str] | Iterable[str] | None = None,
    timeout: float = 10.0,
) -> list[BoardInfo]:
    """探测主控 + 线卡。

    主控连接成功后复用为 SSH 隧道，逐个探测线卡（串行，避免 MaxSessions 限制）。
    """
    import asyncssh

    boards: list[BoardInfo] = []
    try:
        async with asyncssh.connect(
            host,
            username=username,
            password=password,
            **_SSH_DEFAULTS,
            connect_timeout=timeout,
        ) as main:
            result = await asyncio.wait_for(main.run(_PROBE_CMD, check=False), timeout=timeout)
            board_type, board_id, confs = _parse_probe_output(result.stdout or "")
            conf_text = confs.get(board_type) or confs.get("csu") or ""
            logger_conf = parse_logger_conf(conf_text) if conf_text else None
            slot = (board_id + 1) if board_id is not None and board_id >= 0 else 1
            main_board = BoardInfo(
                name="csu_master" if board_type == "csu" else board_name_from_ip(None),
                board_type=board_type,
                ip=None,
                ssh_ip=host,
                slot=slot,
                source="probe",
                reachable=True,
                logger=logger_conf,
                conf_path=conf_path_for(board_type),
                extra={
                    "logger_issues": _issues(board_type, logger_conf),
                    "main_slot": slot,
                    "main_backplane_ip": backplane_addr_for_slot(slot),
                    "ssh_network": line_card_hosts_for_slot(slot)[0].rsplit(".", 1)[0],
                },
            )
            boards.append(main_board)

            if line_cards:
                groups = [list(line_cards)]
            else:
                subnet = "203.0.113" if slot == 1 else "192.0.2"
                discovered = await _scan_board_hosts(
                    host,
                    username=username,
                    password=password,
                    subnet=subnet,
                    timeout=timeout,
                )
                # 跳过主控自身地址
                own = f"{subnet}.{100 + slot}"
                groups = [[ip for ip in discovered if ip != own]]
                if not groups[0]:
                    # 槽位判据不成立时回退另一套管理网再扫一次。
                    alt = "192.0.2" if slot == 1 else "203.0.113"
                    groups = [[ip for ip in await _scan_board_hosts(
                        host, username=username, password=password,
                        subnet=alt, timeout=timeout,
                    ) if not ip.endswith(f".{100 + slot}")]]

            for group in groups:
                found_any = False
                for card in group:
                    if any(existing.ssh_ip == card for existing in boards):
                        continue
                    try:
                        async with asyncssh.connect(
                            host,
                            username=username,
                            password=password,
                            **_SSH_DEFAULTS,
                            connect_timeout=timeout,
                        ) as jump:
                            info = await probe_host(
                                card,
                                username=username,
                                password=password,
                                tunnel=jump,
                                timeout=timeout,
                                backplane_ip=None,
                            )
                    except Exception as exc:  # noqa: BLE001
                        info = BoardInfo(
                            name=board_name_from_ip(None),
                            board_type="unknown",
                            ssh_ip=card,
                            source="probe",
                            reachable=False,
                            error=f"{type(exc).__name__}: {str(exc)[:120]}",
                        )
                    if info.reachable or info.board_type != "unknown":
                        if info.board_type == "csu" and info.slot and info.slot != slot:
                            info.name = "csu_backup"
                        info.extra["main_slot"] = slot
                        info.extra["main_backplane_ip"] = backplane_addr_for_slot(slot)
                        info.extra["line_card_ssh_network"] = card.rsplit(".", 1)[0]
                        boards.append(info)
                        found_any = True
                if found_any:
                    break
    except Exception as exc:  # noqa: BLE001
        logger.info("PBX 日志主控探测失败 host=%s: %s", host, type(exc).__name__)
        boards.append(
            BoardInfo(
                name="csu_master",
                board_type="csu",
                ssh_ip=host,
                source="probe",
                reachable=False,
                error=f"{type(exc).__name__}: {str(exc)[:200]}",
            )
        )
    return boards
