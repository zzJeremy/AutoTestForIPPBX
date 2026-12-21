"""FXS/FXO 环回测试台（Analog Rig）配置。

单一事实源：``config/analog_rig.yaml``。
- 拓扑：MIU 的 FXO 线 ↔ 本板 FXS 线 ↔ FXS 号码 ↔ 应答端 IP 号码；
- 号码独占：``reserved_numbers`` 只允许测试台使用，用例号码自动填充/修复必须跳过；
- 设备凭据不落库：按设备 IP 从平台设备表解密（与其它设备能力一致）。

只依赖 yaml + 标准库；设备/DB 访问在 ``rig.py``。
"""

from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[3] / "config" / "analog_rig.yaml"


@dataclass(frozen=True)
class RigPort:
    """一个 FXO↔FXS 对。"""

    index: int
    fxo_line: int
    fxs_line: int
    fxs_number: str
    station: int
    prefix: str
    gateway: str
    answer_number: str
    fxs_port: int = 0


@dataclass(frozen=True)
class RigTrunk:
    """FXS 终端出入局所经过的中继（数字中继 PRI / SIP 中继）。

    ``direction``: ``out`` = FXS 终端经该中继出局；``in`` = 外部经该中继呼入 FXS。
    ``peer`` 是设备侧需要可达的对端（PRI 为 PEERGW IP；SIP 为对端 host:port）。
    ``listen`` 是设备外部 SIP 中继监听地址（仅 SIP 入局用）。
    """

    name: str
    kind: str
    direction: str
    station: int = 0
    prefix: str = ""
    gateway: str = ""
    peer: str = ""
    listen: str = ""
    test_number: str = ""
    # 入局主叫号码（中继侧主叫身份，如 SIP 中继对端送出的外部号码）
    caller_number: str = ""
    require_peer: bool = True
    local_ip: str = ""
    # 被叫预置：PEERGW IP 用户（202 网段注册）+ SIPp UAS 控制接听/挂机
    peer_control: str = ""
    peer_host_ssh: str = ""
    # 对端 SSH 私钥（默认取当前用户 ~/.ssh/id_rsa；worker 下需可读路径）
    peer_ssh_key: str = ""
    peer_sip_host: str = ""
    peer_sip_port: int = 0
    peer_local_ip: str = ""
    peer_listen_port: int = 0
    peer_talk_seconds: int = 8
    # 中继矩阵：PEERGW 侧 SIP 主叫/被叫（注册到 198.51.100.10:5060）
    peer_caller: str = ""
    peer_caller_password: str = ""
    peer_callee_password: str = ""
    peer_in_prefix: str = ""
    # SIP 中继入局：由中继侧 SIP 终端（Asterisk trunk peer）经 AMI 发起
    ami_host: str = ""
    ami_port: int = 0
    ami_user: str = ""
    ami_conf: str = ""
    ami_endpoint: str = ""

    @property
    def peer_host(self) -> str:
        text = str(self.peer or "").strip()
        if not text:
            return ""
        return text.rsplit(":", 1)[0] if text.count(":") == 1 else text

    @property
    def peer_port(self) -> int:
        text = str(self.peer or "").strip()
        if ":" not in text:
            return 0
        try:
            return int(text.rsplit(":", 1)[1])
        except ValueError:
            return 0


@dataclass(frozen=True)
class RigConfig:
    device_host: str
    board: int
    fxs_line_start: int
    fxo_line_start: int
    port_count: int
    fxs_number_start: int
    answer_number_start: int
    caller_number: str
    station_by_fxo_line: dict[int, int]
    prefix_by_station: dict[int, str]
    gateway_by_station: dict[int, str]
    timers: dict[str, int]
    reserved_numbers: frozenset[str]
    ip_caller: str = "489999"
    # 前转矩阵：本局 IP 目标 / 主叫 / 占线主叫
    forward_ip_target: str = "489995"
    forward_caller: str = "489994"
    forward_occupy_caller: str = "489993"
    trunks: dict[str, RigTrunk] = field(default_factory=dict)
    source: str = ""

    # ---- 派生 ----

    def _build_port(self, i: int) -> RigPort:
        fxo = self.fxo_line_start + i
        station = self.station_by_fxo_line.get(fxo, 0)
        return RigPort(
            index=i,
            fxo_line=fxo,
            fxs_line=self.fxs_line_start + i,
            fxs_number=str(self.fxs_number_start + i),
            station=station,
            prefix=self.prefix_by_station.get(station, ""),
            gateway=self.gateway_by_station.get(station, ""),
            answer_number=str(self.answer_number_start + i),
            fxs_port=(self.board - 1) * 128 + self.fxs_line_start + i,
        )

    def ports(self) -> list[RigPort]:
        return [self._build_port(i) for i in range(self.port_count)]

    def port(self, index: int) -> RigPort:
        if 0 <= index < self.port_count:
            return self._build_port(index)
        raise KeyError(f"port {index} 不在 0..{self.port_count - 1}")

    def trunk(self, name: str) -> RigTrunk:
        try:
            return self.trunks[str(name)]
        except KeyError as exc:
            raise KeyError(f"unknown trunk: {name}; known={sorted(self.trunks)}") from exc

    def trunk_names(self) -> list[str]:
        return sorted(self.trunks)


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def load_rig_config(path: str | os.PathLike | None = None) -> RigConfig:
    """加载拓扑配置；``ANALOG_RIG_CONFIG`` 可覆盖默认路径。"""

    cfg_path = Path(path or os.environ.get("ANALOG_RIG_CONFIG") or DEFAULT_CONFIG_PATH)
    if not cfg_path.exists():
        raise FileNotFoundError(f"Analog rig config not found: {cfg_path}")
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}

    station_map = {
        _as_int(k): _as_int(v) for k, v in (raw.get("station_by_fxo_line") or {}).items()
    }
    prefix_map = {
        _as_int(k): str(v) for k, v in (raw.get("prefix_by_station") or {}).items()
    }
    gateway_map = {
        _as_int(k): str(v) for k, v in (raw.get("gateway_by_station") or {}).items()
    }
    reserved = frozenset(str(n).strip() for n in (raw.get("reserved_numbers") or []) if str(n).strip())

    trunks: dict[str, RigTrunk] = {}
    for trunk_name, item in (raw.get("trunks") or {}).items():
        if not isinstance(item, dict):
            continue
        name = str(trunk_name).strip()
        trunks[name] = RigTrunk(
            name=name,
            kind=str(item.get("kind") or "").strip(),
            direction=str(item.get("direction") or "").strip(),
            station=_as_int(item.get("station")),
            prefix=str(item.get("prefix") or "").strip(),
            gateway=str(item.get("gateway") or "").strip(),
            peer=str(item.get("peer") or "").strip(),
            listen=str(item.get("listen") or "").strip(),
            test_number=str(item.get("test_number") or "").strip(),
            caller_number=str(item.get("caller_number") or "").strip(),
            require_peer=bool(item.get("require_peer", True)),
            local_ip=str(item.get("local_ip") or "").strip(),
            peer_control=str(item.get("peer_control") or "").strip(),
            peer_host_ssh=str(item.get("peer_host_ssh") or "").strip(),
            peer_ssh_key=str(item.get("peer_ssh_key") or "").strip(),
            peer_sip_host=str(item.get("peer_sip_host") or "").strip(),
            peer_sip_port=_as_int(item.get("peer_sip_port")),
            peer_local_ip=str(item.get("peer_local_ip") or "").strip(),
            peer_listen_port=_as_int(item.get("peer_listen_port")),
            peer_talk_seconds=_as_int(item.get("peer_talk_seconds"), 8),
            ami_host=str(item.get("ami_host") or "").strip(),
            ami_port=_as_int(item.get("ami_port")),
            ami_user=str(item.get("ami_user") or "").strip(),
            ami_conf=str(item.get("ami_conf") or "").strip(),
            ami_endpoint=str(item.get("ami_endpoint") or "").strip(),
            peer_caller=str(item.get("peer_caller") or "").strip(),
            peer_caller_password=str(item.get("peer_caller_password") or "").strip(),
            peer_callee_password=str(item.get("peer_callee_password") or "").strip(),
            peer_in_prefix=str(item.get("peer_in_prefix") or "").strip(),
        )

    return RigConfig(
        device_host=str(raw.get("device_host") or "").strip(),
        board=_as_int(raw.get("board"), 6),
        fxs_line_start=_as_int(raw.get("fxs_line_start"), 16),
        fxo_line_start=_as_int(raw.get("fxo_line_start"), 0),
        port_count=_as_int(raw.get("port_count"), 10),
        fxs_number_start=_as_int(raw.get("fxs_number_start"), 486016),
        answer_number_start=_as_int(raw.get("answer_number_start"), 489980),
        caller_number=str(raw.get("caller_number") or "").strip(),
        station_by_fxo_line=station_map,
        prefix_by_station=prefix_map,
        gateway_by_station=gateway_map,
        timers={str(k): _as_int(v) for k, v in (raw.get("timers") or {}).items()},
        reserved_numbers=reserved,
        trunks=trunks,
        source=str(cfg_path),
    )


@lru_cache(maxsize=1)
def get_rig_config() -> RigConfig:
    return load_rig_config()


def reserved_numbers() -> frozenset[str]:
    """本测试台独占号码（供用例号码填充/修复排除）。"""

    return get_rig_config().reserved_numbers


def is_reserved(number: Any) -> bool:
    text = str(number or "").strip()
    return bool(text) and text in reserved_numbers()


@lru_cache(maxsize=8)
def validate_host(host: str) -> str:
    """设备地址只允许 IP（避免把主机名拼进 shell/URI）。"""

    try:
        return str(ipaddress.ip_address(str(host).strip()))
    except ValueError as exc:
        raise ValueError(f"invalid device ip: {host}") from exc
