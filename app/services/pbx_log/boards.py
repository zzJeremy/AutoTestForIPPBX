"""PBX 板卡身份与采集范围判定。

铁律（shared-knowledge-base / pbx-ssh-ops 实测）：

- 板身份**不能**用 conf 里的 ``slot=``：四份 conf 手填值全部与实际板位不符
  （teu=6/siu=5/miu=5，实测 TEU=4/SIU=5/MIU=6）。
- 权威判据是 ``atca-get-board-id``（0-based，物理板位 = id + 1）与
  ``atca-get-board-type``；日志里的 ``BOARD[ip]`` 标签是背板地址。
- 6U 背板地址尾号映射：主用/备用 CSU、TEU、SIU、MIU（以实测为准，允许被 ES/探测结果覆盖）。
- 线卡 SSH 管理网与 syslog 源网段可能不同，二者不是同一地址。

本模块只做纯函数映射与合并，不做 IO。
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field
from typing import Iterable

from app.services.pbx_log.logger_conf import LoggerConfig

__all__ = [
    "BOARD_PRIORITY",
    "BoardInfo",
    "board_name_from_ip",
    "board_type_of",
    "boards_for_case",
    "merge_boards",
    "normalize_board_name",
    "slot_from_ip",
]

# 板位名 → 板型
_BOARD_TYPE = {
    "csu_master": "csu",
    "csu_backup": "csu",
    "csu": "csu",
    "teu": "teu",
    "siu": "siu",
    "miu": "miu",
    "unknown": "unknown",
}

# 板位名 → 采集优先级（数字越小越优先）
BOARD_PRIORITY = {
    "csu_master": 0,
    "csu_backup": 1,
    "teu": 2,
    "siu": 3,
    "miu": 4,
    "unknown": 9,
}

# 背板尾号 → (板位名, 物理板位)
_SUFFIX_MAP = {
    "16": ("csu_master", 1),
    "15": ("csu_backup", 2),
    "5": ("teu", 4),
    "61": ("siu", 5),
    "62": ("miu", 6),
}


@dataclass(slots=True)
class BoardInfo:
    """一块单板的身份与日志配置。"""

    name: str
    board_type: str
    ip: str | None = None
    ssh_ip: str | None = None
    slot: int | None = None
    model: str | None = None
    source: str = "unknown"  # es / probe / heuristic / conf
    reachable: bool | None = None
    logger: LoggerConfig | None = None
    conf_path: str | None = None
    error: str | None = None
    extra: dict = field(default_factory=dict)

    @property
    def priority(self) -> int:
        return BOARD_PRIORITY.get(self.name, 9)

    def to_row(self, device_id: int) -> dict:
        """转换为 ``UgLogBoard`` 行字段。"""
        return {
            "device_id": device_id,
            "board_ip": self.ip or self.ssh_ip or "",
            "ssh_ip": self.ssh_ip,
            "backplane_ip": self.extra.get("main_backplane_ip"),
            "main_slot": self.extra.get("main_slot"),
            "board_name": self.name,
            "board_type": self.board_type,
            "slot": self.slot,
            "conf_path": self.conf_path,
            "logger_config": _logger_payload(self.logger),
            "source_mode": self.logger.source_mode if self.logger else None,
            "reachable": bool(self.reachable),
            "last_error": self.error,
        }


def _logger_payload(logger: LoggerConfig | None) -> dict | None:
    if logger is None:
        return None
    return {
        "disp": logger.disp,
        "file": logger.file,
        "addr": logger.addr,
        "port": logger.port,
        "modules": dict(logger.modules),
        "source_mode": logger.source_mode,
        "network_ready": logger.network_ready,
    }


_BOARD_ALIASES = {
    "csu": "csu_master",
    "master": "csu_master",
    "csu_master": "csu_master",
    "main": "csu_master",
    "backup": "csu_backup",
    "csu_backup": "csu_backup",
    "teu": "teu",
    "siu": "siu",
    "miu": "miu",
}


def normalize_board_name(value: str | None) -> str:
    """把 ES/conf/人工输入的各种写法归一化为板位名。"""
    if not value:
        return "unknown"
    text = str(value).strip().lower().replace("-", "_").replace(" ", "_")
    return _BOARD_ALIASES.get(text, "unknown")


def board_type_of(name: str | None) -> str:
    return _BOARD_TYPE.get(normalize_board_name(name), "unknown")


def slot_from_ip(ip: str | None) -> int | None:
    if not ip:
        return None
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return None
    suffix = str(address).rsplit(".", 1)[-1]
    entry = _SUFFIX_MAP.get(suffix)
    return entry[1] if entry else None


def board_name_from_ip(ip: str | None, model: str | None = None) -> str:
    """按背板尾号推断板位名（启发式，可被 ES/探测结果覆盖）。"""
    if not ip:
        return "unknown"
    try:
        address = str(ipaddress.ip_address(ip))
    except ValueError:
        return "unknown"
    entry = _SUFFIX_MAP.get(address.rsplit(".", 1)[-1])
    # 1U/3U 只有 CSU：备用 CSU 尾号视为备用 CSU 仍然成立；其余尾号无法判定。
    return entry[0] if entry else "unknown"


def merge_boards(*groups: Iterable[BoardInfo]) -> list[BoardInfo]:
    """按 IP 合并多来源板卡信息，再按板位名合并同一块板的多种地址。

    优先级：probe（真实板型/板位）> conf > es（真实日志标签）> heuristic。
    """
    rank = {"probe": 0, "conf": 1, "es": 2, "heuristic": 3, "unknown": 4}

    def prefer(primary: BoardInfo, secondary: BoardInfo) -> BoardInfo:
        if rank.get(primary.source, 9) < rank.get(secondary.source, 9):
            return _fill_missing(primary, secondary)
        return _fill_missing(secondary, primary)

    by_address: dict[str, BoardInfo] = {}
    for group in groups:
        for board in group:
            key = board.ip or board.ssh_ip or f"name:{board.name}"
            current = by_address.get(key)
            by_address[key] = board if current is None else prefer(board, current)

    # 同一块板可能同时有背板 IP（日志）和 SSH 管理 IP（探测）→ 按板位名再合一次
    by_name: dict[str, BoardInfo] = {}
    leftovers: list[BoardInfo] = []
    for board in by_address.values():
        if board.name == "unknown":
            leftovers.append(board)
            continue
        current = by_name.get(board.name)
        by_name[board.name] = board if current is None else prefer(board, current)

    return sorted(
        list(by_name.values()) + leftovers,
        key=lambda item: (item.priority, item.slot or 99),
    )


def _fill_missing(primary: BoardInfo, secondary: BoardInfo) -> BoardInfo:
    for attr in ("ip", "ssh_ip", "slot", "model", "logger", "conf_path", "error"):
        if getattr(primary, attr) in (None, "", "unknown") and getattr(secondary, attr) not in (
            None,
            "",
            "unknown",
        ):
            setattr(primary, attr, getattr(secondary, attr))
    if primary.name == "unknown" and secondary.name != "unknown":
        primary.name = secondary.name
        primary.board_type = secondary.board_type
    return primary


def boards_for_case(
    *,
    board_type: str | None = None,
    caller_interface: str | None = None,
    callee_interface: str | None = None,
    protocol: str | None = None,
) -> tuple[list[str], dict]:
    """按用例元数据给出"必须关注"的板位名（按优先级排序）。

    返回值 ``(boards, detail)``：``boards`` 是板位名列表（空=关注全部），
    ``detail`` 记录判定依据，便于报告解释"为什么看这些板"。

    规则（来自板卡功能实测）：

    - FXS/FXO 用户线 → 带 SLIC_FSM 的板：SIU/MIU/TEU/CSU 都可能承载，
      无法从用例元数据确定物理板，因此**不缩小范围**，只标注优先板。
    - E1/PRI/SS7 → CSU（呼叫控制）+ TEU（E1 链路层，若该 E1 在 TEU）。
    - SIP → CSU。
    """

    detail: dict = {
        "board_type": board_type,
        "caller_interface": caller_interface,
        "callee_interface": callee_interface,
        "protocol": protocol,
    }
    interfaces = f"{caller_interface or ''} {callee_interface or ''}"
    proto = (protocol or "").upper()

    priority: list[str] = []
    if "E1" in interfaces or "PRI" in proto or "SS7" in proto or "ISUP" in proto or "TUP" in proto:
        priority.extend(["csu_master", "teu"])
        detail["reason"] = "E1/SS7 呼叫控制日志在 CSU，E1 链路层日志在拥有该 E1 的板"
    elif "FXS" in interfaces or "FXO" in interfaces:
        priority.extend(["siu", "miu", "teu", "csu_master"])
        detail["reason"] = "FXS/FXO 用户线日志在带 SLIC_FSM 的板，需按实际板位采集"
    elif "SIP" in interfaces or "SIP" in proto:
        priority.extend(["csu_master"])
        detail["reason"] = "SIP 信令日志（SCM）在 CSU"

    declared = normalize_board_name(board_type)
    if declared != "unknown" and declared not in priority:
        priority.insert(0, declared)

    ordered = list(dict.fromkeys(priority))
    detail["priority_boards"] = ordered
    return ordered, detail
