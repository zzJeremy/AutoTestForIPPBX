"""模拟线路并发车道与号码池（调度资源计划 / rig 场景共享的单一事实源）。

门 D/FWD 车道与 PEERGW 多号码并行：
- 35 条前转用例按 ``case_id % 5`` 分布到 5 条独立车道；每条车道独占
  （主体 IP、目标 IP、主叫 IP、占线 IP、FXS 主体口、FXS 目标口、PEERGW 被叫号），
  五条车道并发时号码/端口零交集；网管前转会话按 lane 常驻独立 page。
- 数字中继/汇接/入局等 PEERGW 相关场景按 2 条逻辑车道分配独立 PEERGW 号码
  （6801200-6801203 主叫、6801601-6801609 被叫，PEERGW 注册池
  6801025-6802080 密码 ExampleSipPass01 实测可注册），避免共用单号导致整组串行。
- 物理端口：5 条 FWD 车道在专用相位独占全部 10 个物理口（每车道一对
  FXS/FXO，端口 0..9 成对），其余模拟线路/中继相位再按低端口池轮转
  （trunk_outbound 等 occupy_below 与 FWD 相位不重叠）。

本模块不导入 engine 层；仅纯数据/函数，engine 与 services 均可引用。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional


@dataclass(frozen=True)
class ForwardLane:
    index: int
    subject_port: int
    target_port: int
    subject_ip: str
    target_ip: str
    caller: str
    occupy: str
    peergw_callee: str


@dataclass(frozen=True)
class RelayLane:
    caller: str
    callee: str


@dataclass(frozen=True)
class TrunkLane:
    peer_number: str
    listen_port: int


@dataclass(frozen=True)
class IpOutLane:
    caller_ip: str
    callee_peergw: str


# 占用/目标/主叫号码均在设备 num_list/num_account 存在（密码 ExampleSipPass01），
# 且不在 71 条模拟线路用例或应答 UA 489980-489989 中使用。
FORWARD_LANES: tuple[ForwardLane, ...] = (
    ForwardLane(
        index=0,
        subject_port=0,
        target_port=1,
        subject_ip="489900",
        target_ip="489901",
        caller="489902",
        occupy="489903",
        peergw_callee="6801601",
    ),
    ForwardLane(
        index=1,
        subject_port=2,
        target_port=3,
        subject_ip="489904",
        target_ip="489905",
        caller="489906",
        occupy="489907",
        peergw_callee="6801602",
    ),
    ForwardLane(
        index=2,
        subject_port=4,
        target_port=5,
        subject_ip="489908",
        target_ip="489909",
        caller="489910",
        occupy="489911",
        peergw_callee="6801603",
    ),
    ForwardLane(
        index=3,
        subject_port=6,
        target_port=7,
        subject_ip="489912",
        target_ip="489913",
        caller="489914",
        occupy="489915",
        peergw_callee="6801604",
    ),
    ForwardLane(
        index=4,
        subject_port=8,
        target_port=9,
        subject_ip="489916",
        target_ip="489917",
        caller="489918",
        occupy="489919",
        peergw_callee="6801605",
    ),
)

# 汇接矩阵 2 车道：PEERGW 主叫/被叫均独占
TANDEM_LANES: tuple[RelayLane, ...] = (
    RelayLane(caller="6801200", callee="6801601"),
    RelayLane(caller="6801203", callee="6801605"),
)

# PRI 入局 2 车道：PEERGW 主叫独占；IP 被叫使用不同本地 IP 用户号
PRI_IN_LANES: tuple[RelayLane, ...] = (
    RelayLane(caller="6801202", callee="489912"),
    RelayLane(caller="6801203", callee="489913"),
)

# 数字中继出局（PEERGW 被叫需远端 UAS 注册）：2 车道，注册端口错开
TRUNK_LANES: tuple[TrunkLane, ...] = (
    TrunkLane(peer_number="6801606", listen_port=5391),
    TrunkLane(peer_number="6801607", listen_port=5392),
)

# IP→PRI 出局 2 车道：本地 IP 主叫与 PEERGW 被叫均独占
IP_PRI_OUT_LANES: tuple[IpOutLane, ...] = (
    IpOutLane(caller_ip="489914", callee_peergw="6801608"),
    IpOutLane(caller_ip="489915", callee_peergw="6801609"),
)

FORWARD_LANE_COUNT = len(FORWARD_LANES)
FORWARD_RESERVED_PORTS = frozenset(
    port
    for lane in FORWARD_LANES
    for port in (lane.subject_port, lane.target_port)
)


def lane_index_for_case(test_case: Any, lane_count: int) -> int:
    """按用例主键稳定分片（同用例多次运行落入同一车道，便于重试/复现）。"""
    count = max(1, int(lane_count or 1))
    try:
        case_id = int(getattr(test_case, "id", 0) or 0)
    except (TypeError, ValueError):
        case_id = 0
    return abs(case_id) % count


def forward_lane_for_case(test_case: Any) -> ForwardLane:
    return FORWARD_LANES[lane_index_for_case(test_case, FORWARD_LANE_COUNT)]


def shard_port_pool(port_count: int = 10, forward_lanes: int = FORWARD_LANE_COUNT) -> list[int]:
    """非 FWD 可轮转物理端口池：避开 FWD 固定端口对。"""
    total = max(0, int(port_count or 0))
    reserved = set()
    for lane in FORWARD_LANES[: max(0, int(forward_lanes or 0))]:
        reserved.update((lane.subject_port, lane.target_port))
    pool = [index for index in range(total) if index not in reserved]
    return pool or list(range(total))


def lane_defaults(scenario: str, lane: int) -> dict[str, Any]:
    """按场景与车道返回号码/端口覆盖（scheduler 与 rig 场景共用）。"""
    index = max(0, int(lane or 0))
    if scenario == "call_forward":
        item = FORWARD_LANES[index % FORWARD_LANE_COUNT]
        return {
            "lane": item.index,
            "subject_port": item.subject_port,
            "target_port": item.target_port,
            "subject_ip": item.subject_ip,
            "target_ip": item.target_ip,
            "caller": item.caller,
            "occupy": item.occupy,
            "peergw_callee": item.peergw_callee,
        }
    if scenario == "tandem":
        item = TANDEM_LANES[index % len(TANDEM_LANES)]
        return {"lane": index % len(TANDEM_LANES), "caller": item.caller, "callee": item.callee}
    if scenario == "pri_in":
        item = PRI_IN_LANES[index % len(PRI_IN_LANES)]
        return {"lane": index % len(PRI_IN_LANES), "caller": item.caller, "ip_callee": item.callee}
    if scenario == "trunk_outbound":
        item = TRUNK_LANES[index % len(TRUNK_LANES)]
        return {
            "lane": index % len(TRUNK_LANES),
            "peer_number": item.peer_number,
            "listen_port": item.listen_port,
        }
    if scenario == "ip_pri_out":
        item = IP_PRI_OUT_LANES[index % len(IP_PRI_OUT_LANES)]
        return {
            "lane": index % len(IP_PRI_OUT_LANES),
            "caller": item.caller_ip,
            "callee": item.callee_peergw,
        }
    return {"lane": index}


__all__ = [
    "FORWARD_LANES",
    "FORWARD_LANE_COUNT",
    "FORWARD_RESERVED_PORTS",
    "ForwardLane",
    "IP_PRI_OUT_LANES",
    "IpOutLane",
    "PRI_IN_LANES",
    "RelayLane",
    "TANDEM_LANES",
    "TRUNK_LANES",
    "TrunkLane",
    "forward_lane_for_case",
    "lane_defaults",
    "lane_index_for_case",
    "shard_port_pool",
]
