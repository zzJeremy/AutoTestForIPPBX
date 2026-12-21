"""PBX 单板 ``/examplevendor/etc/<board>.conf`` 的 ``[Logger]`` / ``[Board]`` 解析。

只做纯文本解析，不访问设备；设备读取由 ``boards.py`` / ``device_probe.py`` 负责。

真实 conf 片段（6U CSU，2026-11 实读）::

    [Board]
    slot=1
    chassis=3
    port=9000
    cli_port=9003
    ntp_port=9004
    oam_port=9005

    [Logger]
    disp=0
    file=/dev/null
    addr=0.0.0.0
    port=10000
    SCM=0
    SS7_FSM=0
    ...
    DEV=1

约束（来自 shared-knowledge-base / pbx-ssh-ops 实测）：

- ``disp``：``0``=关闭（可走标准输出/CLI），``1``=写文件，``2``=syslog 外送。
- ``addr`` 必须是主控同子网背板 IP（11.101→11.102；12.104~106→12.102），
  填错会送给备份板或直接丢弃。
- ``port`` 必须 ∈[1024, 65535]，不能填 514。
- conf 里的 ``slot=`` 是手填值，实测四份 conf 全部与实际板位不符 →
  板位以 ``atca-get-board-id`` / IP 绑定规则为准，本模块只记录原值。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Mapping

__all__ = [
    "BOARD_TYPES",
    "BoardSection",
    "LoggerConfig",
    "PROFILE_MODULES",
    "build_logger_updates",
    "conf_path_for",
    "conf_issues",
    "known_modules",
    "parse_conf",
    "parse_logger_conf",
    "profile_modules",
    "update_logger_text",
]

BOARD_TYPES = ("csu", "teu", "siu", "miu")

# 板型 → 配置文件名
_CONF_NAMES = {name: f"/examplevendor/etc/{name}.conf" for name in BOARD_TYPES}

# 日志档位 → 每类板要开的模块。原则：默认不开 DEV/DSP/MDM/SLM 噪声。
_SIGNALING_CSU = (
    "SCM", "CLM", "CRM", "CMM", "DSS1_FSM", "SS7_FSM", "SS7_IFC",
    "MTP2_IFC", "PRI_IFC", "DL_FSM", "RCTN_FSM",
)
_SIGNALING_TEU = ("MTP2_IFC", "PRI_IFC", "DL_FSM")
_NORMAL_CSU = _SIGNALING_CSU + ("SLIC_FSM",)
_NORMAL_TEU = _SIGNALING_TEU + ("SLIC_FSM",)
_NOISE = ("DSP", "DEV", "MDM", "SLM")

PROFILE_MODULES: dict[str, dict[str, tuple[str, ...]]] = {
    "minimal": {
        "csu": ("SCM", "DSS1_FSM", "SS7_FSM"),
        "teu": ("MTP2_IFC", "PRI_IFC"),
        "siu": ("SLIC_FSM",),
        "miu": ("SLIC_FSM",),
    },
    "signaling": {
        "csu": _SIGNALING_CSU,
        "teu": _SIGNALING_TEU,
        "siu": (),
        "miu": (),
    },
    # 实测摘挂机/按键由 SLM 打印，SLIC_FSM 多为生命周期；两开关同开。
    "user_line": {name: ("SLIC_FSM", "SLM") for name in BOARD_TYPES},
    "media": {name: ("DSP",) for name in BOARD_TYPES},
    "normal": {
        "csu": _NORMAL_CSU,
        "teu": _NORMAL_TEU,
        "siu": ("SLIC_FSM",),
        "miu": ("SLIC_FSM",),
    },
    "diag": {
        "csu": _NORMAL_CSU + _NOISE,
        "teu": _NORMAL_TEU + _NOISE,
        "siu": ("SLIC_FSM",) + _NOISE,
        "miu": ("SLIC_FSM",) + _NOISE,
    },
}

# [Logger] 里不是模块开关的键
_NON_MODULE_KEYS = {"disp", "file", "addr", "port", "level", "size", "count", "name"}

_SECTION_RE = re.compile(r"^\s*\[([^\]]+)\]\s*$")
_KEY_VALUE_RE = re.compile(r"^\s*([A-Za-z0-9_.\-]+)\s*=\s*(.*?)\s*$")


@dataclass(slots=True)
class BoardSection:
    """``[Board]`` 段（原值，不做板位可信性判断）。"""

    slot: int | None = None
    chassis: int | None = None
    port: int | None = None
    cli_port: int | None = None
    ntp_port: int | None = None
    oam_port: int | None = None
    raw: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class LoggerConfig:
    """``[Logger]`` 段解析结果。"""

    disp: int | None = None
    file: str | None = None
    addr: str | None = None
    port: int | None = None
    modules: dict[str, int] = field(default_factory=dict)
    unknown: dict[str, str] = field(default_factory=dict)

    @property
    def source_mode(self) -> str:
        """归一化输出方式：network / file / cli / none / unknown。"""
        if self.disp == 2:
            return "network"
        if self.disp == 1:
            return "file"
        if self.disp == 0:
            # disp=0 本身是"关闭"；设备仍有标准输出/CLI 通道，可主动读取。
            return "cli"
        return "unknown"

    @property
    def enabled_modules(self) -> tuple[str, ...]:
        return tuple(sorted(name for name, value in self.modules.items() if value == 1))

    @property
    def network_ready(self) -> bool:
        """是否具备网络外送条件（disp=2 + 非零 addr + 合法 port）。"""
        return (
            self.disp == 2
            and bool(self.addr)
            and self.addr not in {"0.0.0.0", "::", ""}
            and self.port is not None
            and 1024 <= self.port <= 65535
        )


def conf_path_for(board_type: str) -> str:
    """返回板型对应的日志配置文件路径。"""
    return _CONF_NAMES.get(board_type.lower(), f"/examplevendor/etc/{board_type.lower()}.conf")


def parse_conf(text: str) -> dict[str, dict[str, str]]:
    """容错解析 INI 风格 conf（重复键后者覆盖，忽略注释/空行）。

    不用 ``configparser``：设备 conf 存在重复键、无值键、``#`` 注释混排，
    configparser 会直接抛异常。这里只做"段 → 键值"的扁平化。
    """
    sections: dict[str, dict[str, str]] = {}
    current: str | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        section = _SECTION_RE.match(line)
        if section:
            current = section.group(1).strip()
            sections.setdefault(current, {})
            continue
        if current is None:
            continue
        kv = _KEY_VALUE_RE.match(line)
        if kv:
            key, value = kv.group(1), kv.group(2)
            # 去掉行尾注释（保留值里的 # 需要引号；设备 conf 无此形态）
            if " #" in value:
                value = value.split(" #", 1)[0].strip()
            sections[current][key] = value
    return sections


def _to_int(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(str(value).strip(), 0)
    except (TypeError, ValueError):
        return None


def parse_board_section(sections: Mapping[str, Mapping[str, str]]) -> BoardSection:
    raw = dict(sections.get("Board") or {})
    return BoardSection(
        slot=_to_int(raw.get("slot")),
        chassis=_to_int(raw.get("chassis")),
        port=_to_int(raw.get("port")),
        cli_port=_to_int(raw.get("cli_port")),
        ntp_port=_to_int(raw.get("ntp_port")),
        oam_port=_to_int(raw.get("oam_port")),
        raw=raw,
    )


def parse_logger_conf(text: str) -> LoggerConfig:
    """解析 conf 文本中的 ``[Logger]`` 段。"""
    sections = parse_conf(text)
    raw = sections.get("Logger") or {}
    config = LoggerConfig(
        disp=_to_int(raw.get("disp")),
        file=raw.get("file"),
        addr=raw.get("addr"),
        port=_to_int(raw.get("port")),
    )
    for key, value in raw.items():
        if key.lower() in _NON_MODULE_KEYS:
            continue
        number = _to_int(value)
        if number is None:
            config.unknown[key] = value
        else:
            config.modules[key.upper()] = number
    return config


def profile_modules(board_type: str, profile: str) -> tuple[str, ...]:
    """返回档位下该板型应开启的模块。未知档位回退 normal。"""
    board = board_type.lower()
    levels = PROFILE_MODULES.get(profile) or PROFILE_MODULES["normal"]
    return levels.get(board, ())


def conf_issues(
    logger: LoggerConfig, *, board_type: str, profile: str = "normal"
) -> list[str]:
    """返回配置层面的可读问题列表（空列表=具备采集条件）。

    只描述事实与建议，不在这里做设备写操作。
    """
    issues: list[str] = []
    if logger.disp is None:
        issues.append("[Logger] 缺少 disp 字段，无法判断日志输出方式")
    elif logger.disp == 0:
        issues.append("disp=0：日志已关闭（仅标准输出/CLI 可用，需先开 telnet 或走串口）")
    elif logger.disp == 1:
        issues.append(f"disp=1：日志写文件 {logger.file or '(未配置)'}，需 SSH 读取")
    elif logger.disp == 2:
        if not logger.addr or logger.addr in {"0.0.0.0", "::"}:
            issues.append("disp=2 但 addr=0.0.0.0：日志不会外送")
        if logger.port is None or not (1024 <= logger.port <= 65535):
            issues.append(f"disp=2 但 port={logger.port}：必须是 1024~65535（不能是 514）")

    wanted = set(profile_modules(board_type, profile))
    if wanted:
        missing = sorted(wanted - set(logger.enabled_modules))
        if missing:
            issues.append(
                f"{board_type.upper()} 档位 {profile} 缺少模块开关：{', '.join(missing)}"
            )
    noise = sorted(set(_NOISE) & set(logger.enabled_modules))
    if noise and profile != "diag":
        issues.append(f"噪声模块已开（建议关闭）：{', '.join(noise)}")
    return issues


def known_modules(board_type: str) -> tuple[str, ...]:
    """该板型在任一堆荐档位中出现过的模块全集（用于显式关闭噪声）。"""
    names: set[str] = set()
    for levels in PROFILE_MODULES.values():
        names.update(levels.get(board_type.lower(), ()))
    names.update(_NOISE)
    return tuple(sorted(names))


def build_logger_updates(
    board_type: str,
    *,
    profile: str | None = None,
    disp: int | None = None,
    addr: str | None = None,
    port: int | None = None,
    file: str | None = None,
    modules: Mapping[str, int] | None = None,
) -> dict[str, str]:
    """构建 ``[Logger]`` 待写键值（不读写设备）。

    档位会先把该板型已知模块全部置 0，再打开档位模块，避免残留噪声；
    显式 ``modules`` 最后覆盖。
    """
    board = board_type.lower()
    updates: dict[str, str] = {}
    if profile:
        level = profile.lower()
        if level not in PROFILE_MODULES and level not in {"off"}:
            raise ValueError(f"未知日志档位: {profile}")
        for name in known_modules(board):
            updates[name] = "0"
        if level != "off":
            for name in profile_modules(board, level):
                updates[name] = "1"
        if level == "off":
            updates["disp"] = "0"
    if modules:
        for name, value in modules.items():
            updates[str(name).upper()] = "1" if int(value) else "0"
    if disp is not None:
        updates["disp"] = str(int(disp))
        if int(disp) == 0:
            updates["file"] = "/dev/null"
        elif int(disp) == 1 and file:
            updates["file"] = file
        elif int(disp) == 2:
            updates["file"] = "/dev/null"
    if addr is not None:
        updates["addr"] = str(addr)
    if port is not None:
        updates["port"] = str(int(port))
    if file is not None:
        updates["file"] = str(file)
    return updates


def update_logger_text(text: str, updates: Mapping[str, str]) -> tuple[str, list[str]]:
    """原地更新 ``[Logger]`` 段，保留注释/其他段/行尾风格。"""
    lines = text.splitlines(keepends=True)
    start = None
    end = len(lines)
    for index, line in enumerate(lines):
        section = _SECTION_RE.match(line)
        if not section:
            continue
        if start is None:
            if section.group(1).strip().lower() == "logger":
                start = index
        elif index > start:
            end = index
            break
    if start is None:
        if lines and not lines[-1].endswith(("\n", "\r")):
            lines[-1] += "\n"
        lines.append("[Logger]\n")
        start = len(lines) - 1
        end = len(lines)
    changes: list[str] = []
    for key, value in updates.items():
        value = str(value)
        replaced = False
        for index in range(start + 1, end):
            match = _KEY_VALUE_RE.match(lines[index])
            if match and match.group(1).lower() == key.lower():
                old = match.group(2)
                if old != value:
                    changes.append(f"{key}: {old} -> {value}")
                newline = "\r\n" if lines[index].endswith("\r\n") else "\n"
                lines[index] = f"{key}={value}{newline}"
                replaced = True
                break
        if not replaced:
            insert_at = end
            newline = "\r\n" if lines and lines[0].endswith("\r\n") else "\n"
            lines.insert(insert_at, f"{key}={value}{newline}")
            end += 1
            changes.append(f"{key}: (absent) -> {value}")
    return "".join(lines), changes
