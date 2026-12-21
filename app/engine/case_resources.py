"""用例资源键派生（流式资源调度的单一事实源）。

依据 `docs/design/refactor-case-execution-10x-20261218.md` §3.1 / §3.4：

- 资源键从**有效执行参数**派生：步骤 JSON（structured-v1 / flow-v1 /
  case-spec-v2）的 action/params + 场景 → 资源键单一表；不能只看 DB 的
  ``caller_number`` / ``callee_number``（模拟线路/前转/中继真实占用的是端口、
  保留池号码与中继对端，DB 字段多为通用值）。
- 锁键按字典序排序，调度器按序获取以防死锁。
- 本模块只做纯派生（读取配置除外），不做任何 IO/DB 操作；engine 层可依赖
  services（模拟线路配置 / case-spec 步骤快照）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

from app.engine.actions import ACTION_SPECS, resolve_action
from app.services.analog_loop.lanes import (
    FORWARD_LANES,
    FORWARD_LANE_COUNT,
    IP_PRI_OUT_LANES,
    PRI_IN_LANES,
    TANDEM_LANES,
    TRUNK_LANES,
    forward_lane_for_case,
    lane_index_for_case,
    lane_defaults,
)

# ---------------------------------------------------------------------------
# 锁键常量（与 §3.1 资源键表一一对应）
# ---------------------------------------------------------------------------
CAPACITY_LOCK = "device:capacity"
RIG_EXCLUSIVE_LOCK = "device:rig-exclusive"
FORWARD_LOCK = "device:forward"  # 保留常量/回退键；并发车道使用 FORWARD_LANE_LOCK_PREFIX
FORWARD_LANE_LOCK_PREFIX = "device:forward-lane:"
WEB_LOCK = "device:web"
ANALOG_TRUNK_LOCK = "device:analog-trunk"
# 设备/PBX 对同一 PEERGW 入口同时发起两路 pri_in（入局）来话时，后一路会
# 触发前一入口来话在应答后立即 BYE（实测 TC-FXS-035 与 038/040 并发复现）；
# pri_in 全场景共享单锁串行，待设备/环境侧定位后再放开。
ANALOG_INBOUND_LOCK = "device:analog-inbound"
ASTERISK_AMI_LOCK = "device:asterisk-ami"
# pjsua2 当前构建 select ioqueue 仅 64 个句柄（PJ_IOQUEUE_MAX_HANDLES=64），
# 每呼叫腿占 RTP/RTCP 2 句柄；按用例 id 分 8 个互斥分片，最多 8 个
# SipTerminal call 用例并行（≤32 句柄），避免并发句柄耗尽崩溃。
SIP_CALL_LOCK = "device:sip-call"
_SIP_CALL_SHARDS = 8
# SipManager 为单一 pjsua2 Endpoint（select ioqueue 硬上限 64 handles）。
# 每个活动呼叫约占 2 个媒体句柄、每个模拟/对呼场景约 2 条腿；用 10 个句柄槽
# 限制同时活跃的呼叫型场景数，避免并发波次把 SipManager 打崩（连接 reset）。
SIP_HANDLE_LOCK_PREFIX = "device:sip-handle:"
SIP_HANDLE_SLOTS = 6
ANALOG_PORT_PREFIX = "device:analog-port:"
EXTENSION_PREFIX = "ext:"

# 动作别名以 app.engine.actions 为单一事实源（禁止在调度侧另写动作名单）。
# 容量/SIPp 压测动作：所有 plugin=SIPp 的登记动作（sipp/capacity/capacity_load）。
CAPACITY_ACTIONS = frozenset(
    name for name, spec in ACTION_SPECS.items() if spec.plugin == "SIPp"
)
# Web 业务动作：所有 WebPage/PBXWeb 插件登记动作（web/web_sub）。
WEB_ACTIONS = frozenset(
    name
    for name, spec in ACTION_SPECS.items()
    if spec.plugin in {"WebPage", "PBXWeb"}
)
ANALOG_CASE_ACTION = "analog_case"
if ANALOG_CASE_ACTION not in ACTION_SPECS:  # pragma: no cover - 动作表守护
    raise RuntimeError("ACTION_SPECS 缺少 analog_case 登记")


def _canonical_action(name: str) -> str:
    """按 app.engine.actions 归一化动作名（别名 → 规范名；未登记原样返回）。

    case-spec-v2 编译快照的 ``compiled.steps[].action`` 是**插件动作名**
    （如 SIPp 的 ``run_capacity_load`` / ``run_scenario``、PBXWeb 的
    ``pbx_call_page_method``），不是注册表规范名；须按 plugin_action 反查，
    否则容量/抓包/Web 用例会丢失容量锁与 Web 锁（T-003 回归）。
    """
    raw = str(name or "").strip()
    spec = ACTION_SPECS.get(raw) or resolve_action(raw)
    if spec is not None:
        return spec.name
    lowered = raw.lower()
    for candidate in ACTION_SPECS.values():
        if candidate.plugin_action.lower() == lowered:
            return candidate.name
    return raw

# 模拟线路场景 → 资源键登记表（rig.py run_scenario 支持的全部场景）。
# - SINGLE_PORT：只占用自身端口两线（FXS/FXO 铜线环回）+ 端口专属应答 UA；
#   可做端口分片并行。
# - SHARED_IP_CALLER：单口 + 共用的本局 IP 主叫 UA（489999）。
# - FORWARD：固定 p0/p1 + 保留池前转号码 + 网管会话（device:forward 串行）。
# - RIG_EXCLUSIVE：多口 / 共享中继/对端/UAS，独占整台 rig。
SINGLE_PORT_SCENARIOS = frozenset({
    "fxs_inbound_answer",
    "fxs_inbound_callee_hangup",
    "fxs_outbound_dial",
    "caller_cancel",
    "fxs_inbound_no_answer",
    "dtmf_probe",
})
SHARED_IP_CALLER_SCENARIOS = frozenset({"ip_to_fxs"})
FORWARD_SCENARIOS = frozenset({"call_forward"})
# 单口物理线路可轮转分片的场景（FWD 占 0..5，其余走空闲端口池 6..9）。
PORT_SHARD_SCENARIOS = frozenset(
    set(SINGLE_PORT_SCENARIOS)
    | set(SHARED_IP_CALLER_SCENARIOS)
    | {"pri_in", "trunk_outbound", "trunk_inbound"}
)
# occupy_below(port) 依赖“低位口占满→设备落到目标口”，高并发/非 0 口
# 易被设备选口策略影响；这两类收敛到固定 port0 串行（原本也被前缀锁全局串行）。
NON_SHARD_OCCUPY_SCENARIOS = frozenset({"fxs_outbound_dial", "trunk_outbound"})
# 只走中继/本地 IP、不触碰物理 FXS/FXO 线路的场景（可不占端口锁）。
PORTLESS_EVIDENCE_SCENARIOS = frozenset({"tandem", "ip_pri_out", "sip_in_ip"})
# 需要全部 10 个物理口的独占场景。
RIG_EXCLUSIVE_SCENARIOS = frozenset({"concurrent_talk", "precheck"})
# 三方会议当前直接 blocked，不触达设备；仅按声明端口加锁。
NO_DEVICE_SCENARIOS = frozenset({"three_party"})
FORWARD_TRUNK_TARGETS = frozenset({"pri", "tup", "isup", "no1", "sip"})

# 步骤参数中可能携带 UA/号码的键（用于 ext: 号码互斥锁）
_EXT_PARAM_KEYS = (
    "ua_id",
    "extension",
    "from_ua",
    "to_ua",
    "caller",
    "callee",
    "from_extension",
    "to_extension",
)

_DEFAULT_PORT_COUNT = 10
_DEFAULT_SHARD_COUNT = 8
_DEFAULT_IP_CALLER = "489999"
_DEFAULT_FORWARD_IP_TARGET = "489995"
_DEFAULT_FORWARD_CALLER = "489994"
_DEFAULT_FORWARD_OCCUPY_CALLER = "489993"


@dataclass(frozen=True)
class CaseResourcePlan:
    """单用例的资源计划。

    Attributes:
        locks: 排序后的互斥锁键集合（调度器按序获取）。
        scenario: 识别出的 analog_case 场景名（非模拟线路为空）。
        analog_port: 模拟线路用例生效端口（分片后为轮转端口）。
        shard_port: 需要注入 ``CURRENT_ANALOG_PORT`` 的分片端口；不参与分片为 None。
        shard_eligible: 该用例是否为可轮转端口分片的单口模拟线路场景。
    """

    locks: tuple[str, ...] = ()
    scenario: str = ""
    analog_port: Optional[int] = None
    shard_port: Optional[int] = None
    shard_eligible: bool = False
    sip_slot_eligible: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


def _settings_bool(name: str, default: bool) -> bool:
    """读取布尔开关；非布尔（测试桩/MagicMock）回退默认值。"""
    try:
        from app.config import get_settings

        value = getattr(get_settings(), name, None)
    except Exception:  # pragma: no cover - 配置不可读时按默认
        return default
    if isinstance(value, bool):
        return value
    return default


def _settings_int(name: str, default: int) -> int:
    try:
        from app.config import get_settings

        value = getattr(get_settings(), name, None)
    except Exception:  # pragma: no cover
        return default
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return default


def iter_case_steps(test_case: Any) -> list[tuple[str, dict]]:
    """递归/展平用例步骤，返回 [(action, params), ...]。

    支持 structured-v1、flow-v1（nodes）、case-spec-v2（编译快照）以及
    兼容旧 ``steps`` 列表结构。无法识别时返回空列表（调用方回退到号码锁）。
    """
    steps = getattr(test_case, "steps", None)
    if not isinstance(steps, dict):
        return []
    fmt = str(steps.get("format") or "")

    if fmt == "flow-v1" or isinstance(steps.get("nodes"), list) and fmt not in {
        "structured-v1", "case-spec-v2",
    }:
        result: list[tuple[str, dict]] = []
        for node in steps.get("nodes") or []:
            if not isinstance(node, dict):
                continue
            if node.get("type") not in (None, "action"):
                continue
            action = str(node.get("action") or "").strip()
            if not action:
                continue
            params = node.get("params")
            result.append((action, dict(params) if isinstance(params, dict) else {}))
        return result

    if fmt == "case-spec-v2" or isinstance(steps.get("compiled"), dict):
        try:
            from app.services.case_spec_service import spec_steps

            compiled_steps = spec_steps(steps)
        except Exception:
            compiled_steps = (steps.get("compiled") or {}).get("steps") or []
        result = []
        for step in compiled_steps or []:
            if not isinstance(step, dict):
                continue
            action = str(step.get("action") or "").strip()
            if not action:
                continue
            params = step.get("params")
            result.append((action, dict(params) if isinstance(params, dict) else {}))
        return result

    raw_steps = steps.get("steps")
    if isinstance(raw_steps, list):
        result = []
        for step in raw_steps:
            if not isinstance(step, dict):
                continue
            action = str(step.get("action") or "").strip()
            if not action:
                continue
            params = step.get("params")
            result.append((action, dict(params) if isinstance(params, dict) else {}))
        return result
    return []


def _load_rig_config():
    """读取模拟线路 rig 配置；失败返回 None（后续使用内置默认号码/端口数）。"""
    try:
        from app.services.analog_loop.config import get_rig_config

        return get_rig_config()
    except Exception:
        return None


def _rig_values(cfg) -> dict[str, Any]:
    """抽取资源派生需要的 rig 拓扑/号码（不依赖 RigPort 对象也可用）。"""
    if cfg is None:
        return {
            "port_count": _DEFAULT_PORT_COUNT,
            "ip_caller": _DEFAULT_IP_CALLER,
            "forward_ip_target": _DEFAULT_FORWARD_IP_TARGET,
            "forward_caller": _DEFAULT_FORWARD_CALLER,
            "forward_occupy_caller": _DEFAULT_FORWARD_OCCUPY_CALLER,
            "fxs_number": lambda i: str(486016 + i),
            "trunk": lambda _name: None,
        }
    def _trunk(name: str):
        try:
            return cfg.trunk(name)
        except Exception:
            return None

    return {
        "port_count": int(getattr(cfg, "port_count", _DEFAULT_PORT_COUNT) or _DEFAULT_PORT_COUNT),
        "ip_caller": str(getattr(cfg, "ip_caller", _DEFAULT_IP_CALLER) or _DEFAULT_IP_CALLER),
        "forward_ip_target": str(
            getattr(cfg, "forward_ip_target", _DEFAULT_FORWARD_IP_TARGET)
            or _DEFAULT_FORWARD_IP_TARGET
        ),
        "forward_caller": str(
            getattr(cfg, "forward_caller", _DEFAULT_FORWARD_CALLER)
            or _DEFAULT_FORWARD_CALLER
        ),
        "forward_occupy_caller": str(
            getattr(cfg, "forward_occupy_caller", _DEFAULT_FORWARD_OCCUPY_CALLER)
            or _DEFAULT_FORWARD_OCCUPY_CALLER
        ),
        "fxs_number": lambda i: str(cfg.port(i).fxs_number),
        "trunk": _trunk,
    }


def _rig_wide_locks(values: dict[str, Any], shard_count: int) -> set[str]:
    port_count = max(int(values["port_count"]), int(shard_count), _DEFAULT_PORT_COUNT)
    return {f"{ANALOG_PORT_PREFIX}{i}" for i in range(port_count)}


def _normalize_port(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _ports_param(params: dict) -> list[int]:
    raw = params.get("ports")
    if raw in (None, "", []):
        return []
    if isinstance(raw, str):
        items = [part.strip() for part in raw.split(",") if part.strip()]
        return [_normalize_port(item) for item in items]
    if isinstance(raw, (list, tuple)):
        return [_normalize_port(item) for item in raw]
    return []


_FALLBACK_TRUNKS = {
    "sip_out": ("87", "871001", ""),
    "pri_out": ("25", "6801601", "peergw_ip"),
    "tup_out": ("61", "6801601", "peergw_ip"),
    "isup_out": ("62", "6801601", "peergw_ip"),
    "no1_out": ("64", "6801601", "peergw_ip"),
}


def _trunk_meta(values: dict[str, Any], name: str) -> tuple[str, str, str]:
    trunk = values.get("trunk", lambda _n: None)(name)
    if trunk is not None:
        return (
            str(getattr(trunk, "prefix", "") or ""),
            str(getattr(trunk, "test_number", "") or ""),
            str(getattr(trunk, "peer_control", "") or ""),
        )
    return _FALLBACK_TRUNKS.get(name, ("", "", ""))


def _analog_plan(
    scenario: str,
    params: dict,
    *,
    shard_port: Optional[int],
    values: dict[str, Any],
    sharding_enabled: bool,
    shard_count: int,
    lane: int = 0,
) -> CaseResourcePlan:
    declared_port = _normalize_port(params.get("port"), 0)
    explicit_ports = _ports_param(params)
    lane_no = max(0, int(lane or 0))

    if scenario in FORWARD_SCENARIOS:
        item = FORWARD_LANES[lane_no % FORWARD_LANE_COUNT]
        subject_kind = str(params.get("subject_kind") or "ip")
        target_kind = str(params.get("target_kind") or "ip")
        mode = str(params.get("mode") or "unconditional")
        locks = {
            f"{FORWARD_LANE_LOCK_PREFIX}{item.index}",
            f"{ANALOG_PORT_PREFIX}{item.subject_port}",
            f"{ANALOG_PORT_PREFIX}{item.target_port}",
            f"{EXTENSION_PREFIX}{item.caller}",
            f"{EXTENSION_PREFIX}{item.occupy}",
        }
        if subject_kind == "ip":
            subject_number = item.subject_ip
        else:
            subject_number = str(values["fxs_number"](item.subject_port))
        locks.add(f"{EXTENSION_PREFIX}{subject_number}")
        if target_kind == "fxs":
            locks.add(f"{EXTENSION_PREFIX}{values['fxs_number'](item.target_port)}")
        elif target_kind == "ip":
            locks.add(f"{EXTENSION_PREFIX}{item.target_ip}")
        elif target_kind in FORWARD_TRUNK_TARGETS:
            # PEERGW 侧注册的被叫号按车道独占（6801601/2/3）。
            locks.add(f"{EXTENSION_PREFIX}{item.peergw_callee}")
        elif target_kind == "sip":
            prefix, test_number, _ = _trunk_meta(values, "sip_out")
            if prefix or test_number:
                locks.add(f"{EXTENSION_PREFIX}{prefix}{test_number}")
        return CaseResourcePlan(
            locks=tuple(sorted(locks)),
            scenario=scenario,
            analog_port=item.subject_port,
            shard_port=None,
            shard_eligible=False,
            metadata={
                "lane": item.index,
                "forward_lane": item.index,
                "subject_port": item.subject_port,
                "target_port": item.target_port,
                "mode": mode,
            },
        )

    if scenario in RIG_EXCLUSIVE_SCENARIOS:
        return CaseResourcePlan(
            locks=tuple(sorted(_rig_wide_locks(values, shard_count))),
            scenario=scenario,
            analog_port=declared_port,
            shard_port=None,
            shard_eligible=False,
        )

    if scenario in NO_DEVICE_SCENARIOS:
        return CaseResourcePlan(
            locks=(f"{ANALOG_PORT_PREFIX}{declared_port}",),
            scenario=scenario,
            analog_port=declared_port,
            shard_port=None,
            shard_eligible=False,
        )

    if scenario == "tandem":
        lane_no = lane_no % len(TANDEM_LANES)
        info = TANDEM_LANES[lane_no]
        matrix = str(params.get("matrix") or "sip_pri")
        locks = {
            f"{EXTENSION_PREFIX}{info.caller}",
            f"{EXTENSION_PREFIX}{info.callee}",
        }
        if matrix in ("sip_pri", "sip_sip"):
            locks.add(ASTERISK_AMI_LOCK)
        return CaseResourcePlan(
            locks=tuple(sorted(locks)),
            scenario=scenario,
            analog_port=declared_port,
            shard_port=None,
            shard_eligible=False,
            metadata={"lane": lane_no},
        )

    if scenario == "ip_pri_out":
        lane_no = lane_no % len(IP_PRI_OUT_LANES)
        info = IP_PRI_OUT_LANES[lane_no]
        locks = {
            f"{EXTENSION_PREFIX}{info.caller_ip}",
            f"{EXTENSION_PREFIX}{info.callee_peergw}",
        }
        return CaseResourcePlan(
            locks=tuple(sorted(locks)),
            scenario=scenario,
            analog_port=declared_port,
            shard_port=None,
            shard_eligible=False,
            metadata={"lane": lane_no},
        )

    if scenario == "sip_in_ip":
        target = str(params.get("callee") or values["ip_caller"])
        locks = {
            f"{EXTENSION_PREFIX}{target}",
            ASTERISK_AMI_LOCK,
        }
        return CaseResourcePlan(
            locks=tuple(sorted(locks)),
            scenario=scenario,
            analog_port=declared_port,
            shard_port=None,
            shard_eligible=False,
            metadata={"lane": 0},
        )

    if scenario in PORT_SHARD_SCENARIOS:
        if explicit_ports:
            # 显式多口参数：不能只锁单口，退化为独占全部端口。
            return CaseResourcePlan(
                locks=tuple(sorted(_rig_wide_locks(values, shard_count))),
                scenario=scenario,
                analog_port=declared_port,
                shard_port=None,
                shard_eligible=False,
            )
        eligible = bool(sharding_enabled) and scenario not in NON_SHARD_OCCUPY_SCENARIOS
        if eligible and shard_port is not None:
            effective_port = int(shard_port)
        else:
            effective_port = declared_port
        locks = {f"{ANALOG_PORT_PREFIX}{effective_port}"}
        if scenario in ("fxs_outbound_dial", "trunk_outbound"):
            # occupy_below(port) 会逐口占住所有低位端口到目标口（trunk_outbound
            # 对所有中继类型均会调用）；并发运行低位端口场景会被抢占/串扰，
            # 因此同时锁住 0..effective_port 的前缀端口（调度器原子持锁）。
            locks.update(
                f"{ANALOG_PORT_PREFIX}{index}"
                for index in range(0, max(0, effective_port) + 1)
            )
        lane_meta: dict[str, Any] = {"lane": 0}
        if scenario in SHARED_IP_CALLER_SCENARIOS:
            locks.add(f"{EXTENSION_PREFIX}{values['ip_caller']}")
        elif scenario == "pri_in":
            lane_no = lane_no % len(PRI_IN_LANES)
            locks.add(ANALOG_INBOUND_LOCK)
            info = PRI_IN_LANES[lane_no]
            answer_target = str(params.get("answer_target") or "fxs")
            locks.add(f"{EXTENSION_PREFIX}{info.caller}")
            if answer_target == "ip":
                locks.add(f"{EXTENSION_PREFIX}{info.callee}")
            lane_meta = {"lane": lane_no, "caller": info.caller, "ip_callee": info.callee}
        elif scenario == "trunk_outbound":
            trunk_name = str(params.get("trunk") or "sip_out")
            prefix, test_number, peer_control = _trunk_meta(values, trunk_name)
            lane_no = lane_no % len(TRUNK_LANES)
            if peer_control == "peergw_ip":
                info = TRUNK_LANES[lane_no]
                locks.add(f"{EXTENSION_PREFIX}{info.peer_number}")
                lane_meta = {
                    "lane": lane_no,
                    "peer_number": info.peer_number,
                    "listen_port": info.listen_port,
                }
            else:
                if prefix or test_number:
                    locks.add(f"{EXTENSION_PREFIX}{prefix}{test_number}")
                lane_meta = {"lane": 0}
        elif scenario == "trunk_inbound":
            trunk_name = str(params.get("trunk") or "sip_in")
            _prefix, _num, peer_control = _trunk_meta(values, trunk_name)
            if peer_control == "asterisk_trunk":
                locks.add(ASTERISK_AMI_LOCK)
        return CaseResourcePlan(
            locks=tuple(sorted(locks)),
            scenario=scenario,
            analog_port=effective_port,
            shard_port=int(shard_port) if eligible and shard_port is not None else None,
            shard_eligible=eligible,
            metadata=lane_meta,
        )

    # 未知场景：独占全部端口最保守。
    return CaseResourcePlan(
        locks=tuple(sorted(_rig_wide_locks(values, shard_count))),
        scenario=scenario,
        analog_port=declared_port,
        shard_port=None,
        shard_eligible=False,
    )


def _collect_extension_numbers(test_case: Any, steps: Iterable[tuple[str, dict]]) -> set[str]:
    numbers: set[str] = set()
    for field_name in ("caller_number", "callee_number"):
        value = getattr(test_case, field_name, None)
        if value not in (None, ""):
            numbers.add(str(value).strip())
    for _action, params in steps:
        for key in _EXT_PARAM_KEYS:
            value = params.get(key)
            if isinstance(value, (str, int)) and str(value).strip():
                numbers.add(str(value).strip())
    return {item for item in numbers if item}


def case_resource_plan(
    test_case: Any,
    *,
    shard_port: Optional[int] = None,
    sharding_enabled: Optional[bool] = None,
    shard_count: Optional[int] = None,
    rig_config: Any = None,
    sip_slot: Optional[int] = None,
) -> CaseResourcePlan:
    """派生用例资源计划（纯函数；配置读取可显式传入便于测试）。

    Args:
        test_case: 用例对象（需有 ``steps`` 与 ``caller_number``/``callee_number``）。
        shard_port: 调度器为可分片单口模拟线路用例分配的轮转端口。
        sharding_enabled: 是否启用端口分片；None 读 ``analog_port_sharding``。
        shard_count: 分片端口数；None 读 ``analog_shard_port_count``（默认 8）。
        rig_config: 可选的 rig 配置对象（None 时读取 config/analog_rig.yaml）。
    """
    if sharding_enabled is None:
        sharding_enabled = _settings_bool("analog_port_sharding", True)
    if shard_count is None:
        shard_count = _settings_int("analog_shard_port_count", _DEFAULT_SHARD_COUNT)
    shard_count = max(1, int(shard_count or _DEFAULT_SHARD_COUNT))

    steps = iter_case_steps(test_case)
    values = _rig_values(rig_config if rig_config is not None else _load_rig_config())

    locks: set[str] = set()
    analog_plans: list[CaseResourcePlan] = []
    has_call_action = False
    for action, params in steps:
        action_name = _canonical_action(action.strip().lower())
        if action_name in CAPACITY_ACTIONS:
            locks.add(CAPACITY_LOCK)
        if action_name in WEB_ACTIONS:
            locks.add(WEB_LOCK)
        if action_name == "call":
            has_call_action = True
            shard = abs(int(getattr(test_case, "id", 0) or 0)) % _SIP_CALL_SHARDS
            locks.add(f"{SIP_CALL_LOCK}:{shard}")
        elif action_name in {"answer", "dtmf", "hold", "unhold", "transfer"}:
            has_call_action = True
        if action_name == ANALOG_CASE_ACTION:
            scenario = str(params.get("scenario") or "").strip()
            if not scenario:
                scenario = "fxs_inbound_answer"
            if scenario in FORWARD_SCENARIOS:
                step_lane = forward_lane_for_case(test_case).index
            elif scenario in ("tandem", "pri_in", "trunk_outbound", "ip_pri_out"):
                step_lane = lane_index_for_case(test_case, 2)
            else:
                step_lane = 0
            analog_plans.append(
                _analog_plan(
                    scenario,
                    params,
                    shard_port=shard_port,
                    values=values,
                    sharding_enabled=bool(sharding_enabled),
                    shard_count=shard_count,
                    lane=step_lane,
                )
            )

    if analog_plans:
        # 同一用例出现多个模拟线路步骤时取并集（保守串行于所有涉及端口）。
        scenario_names = [plan.scenario for plan in analog_plans]
        for plan in analog_plans:
            locks.update(plan.locks)
        # 模拟线路步骤的有效参数已经覆盖端口/号码资源，不再按 DB 通用号码追加 ext 锁，
        # 否则 71 条模拟线路会被通用 caller/callee 全串行化（见 Plan §11.2 第 8 条）。
        first = analog_plans[0]
        single = len(analog_plans) == 1
        scenario_names_list = scenario_names
        if any(name in RIG_EXCLUSIVE_SCENARIOS for name in scenario_names_list):
            # 10 口并发/预检独占全部呼叫句柄槽，避免与其它呼叫型用例同时压爆 ioqueue。
            for index in range(SIP_HANDLE_SLOTS):
                locks.add(f"{SIP_HANDLE_LOCK_PREFIX}{index}")
            slot_eligible = False
        else:
            slot_eligible = True
            if sip_slot is not None:
                locks.add(f"{SIP_HANDLE_LOCK_PREFIX}{int(sip_slot)}")
        return CaseResourcePlan(
            locks=tuple(sorted(locks)),
            scenario=scenario_names[0] if single else ",".join(scenario_names),
            analog_port=first.analog_port,
            shard_port=first.shard_port if single else None,
            shard_eligible=first.shard_eligible if single else False,
            sip_slot_eligible=slot_eligible,
            metadata=dict(first.metadata),
        )

    for number in _collect_extension_numbers(test_case, steps):
        locks.add(f"{EXTENSION_PREFIX}{number}")
    slot_eligible = bool(has_call_action)
    if slot_eligible and sip_slot is not None:
        locks.add(f"{SIP_HANDLE_LOCK_PREFIX}{int(sip_slot)}")
    return CaseResourcePlan(locks=tuple(sorted(locks)), sip_slot_eligible=slot_eligible)


def scheduler_shard_ports(shard_count: int = 8) -> list[int]:
    """流式调度器给非 FWD 端口场景分配的轮转端口列表（避开 FWD 固定端口）。"""
    from app.services.analog_loop.lanes import FORWARD_LANE_COUNT, shard_port_pool

    cfg = _load_rig_config()
    port_count = int(getattr(cfg, "port_count", _DEFAULT_PORT_COUNT) or _DEFAULT_PORT_COUNT)
    pool = shard_port_pool(port_count=port_count, forward_lanes=FORWARD_LANE_COUNT)
    limit = max(1, int(shard_count or 1))
    return pool[:limit] or pool


__all__ = [
    "ANALOG_CASE_ACTION",
    "ANALOG_PORT_PREFIX",
    "ANALOG_TRUNK_LOCK",
    "ANALOG_INBOUND_LOCK",
    "CAPACITY_ACTIONS",
    "CAPACITY_LOCK",
    "CaseResourcePlan",
    "EXTENSION_PREFIX",
    "ASTERISK_AMI_LOCK",
    "FORWARD_LANE_LOCK_PREFIX",
    "FORWARD_LOCK",
    "PORTLESS_EVIDENCE_SCENARIOS",
    "PORT_SHARD_SCENARIOS",
    "RIG_EXCLUSIVE_LOCK",
    "SIP_HANDLE_LOCK_PREFIX",
    "SIP_HANDLE_SLOTS",
    "WEB_ACTIONS",
    "scheduler_shard_ports",
    "WEB_LOCK",
    "case_resource_plan",
    "iter_case_steps",
]
