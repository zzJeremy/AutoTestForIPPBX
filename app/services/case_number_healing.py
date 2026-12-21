"""用例号码自愈：执行前按用例绑定设备校验并替换无效本局号码。

规则：
- 只处理用例声明为 ``FXS模拟用户`` / ``IP用户(SIP)`` 的本局主叫/被叫；
- 中继/路由模块或非本局方向的被叫是路由拨号串，只校验 ``数字/*/#/+`` 语法并
  按原样保留出局字冠，不查本机号码池、不按分机长度替换；
- 中继/路由被叫缺失或拨号串非法时报告为不可自愈，由执行编排记为 SKIPPED；
- 本局号码必须存在于 ``num_list``、未闭塞，且能解析到非空 SIP 注册凭据；
- 替换号码必须与原号码同接口类型、同长度；但 SIP 注册类用例中会被当作
  SIP UA 操作的角色（register/call/answer 等 SipTerminal 动作）强制使用
  IP用户(SIP) 号码，已有的 FXS 号码（CSU/TEU/MIU/SIU）也会被替换为 IP 号码
  （显式登记 fxs_sip_exception 的异常用例除外）；
- 同一批次内逐个分配，候选按号码数值从大到小取，且不和本批已用号码冲突；
- 多设备：按用例绑定设备（caller_device_id > 执行级设备）连对应 ippbx 库；
- 只修改测试平台用例数据，不写被测设备配置。
"""

from __future__ import annotations

import enum
import inspect
import logging
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Optional, Protocol

from app.models.test_case import InterfaceType, Module, TrunkDirection
from app.services.device_db import DeviceDb
from app.services.sip_number_policy import (
    fxs_sip_exception_reason,
    sip_registration_roles,
    sip_ua_number_prefix,
)

logger = logging.getLogger(__name__)

_FLOW_FORMAT = "flow-v1"
_TRUNK_MODULES = {Module.TRUNK.value, Module.ROUTE.value}
_LOCAL_DIRECTIONS = {"", "None", TrunkDirection.LOCAL.value, TrunkDirection.NONE.value}
_OUTBOUND_DIAL_PATTERN = re.compile(r"^[0-9*#+]+$")


class NumberHealingError(Exception):
    """号码自愈失败。"""


class NoReplacementError(NumberHealingError):
    """没有可用的同类型替换号码。"""


class NumberKind(str, enum.Enum):
    FXS = InterfaceType.FXS.value
    IP_SIP = InterfaceType.IP_SIP.value


@dataclass(frozen=True)
class NumberReplacement:
    case_id: str
    role: str
    old_number: str
    new_number: str
    kind: NumberKind


@dataclass
class HealingSummary:
    replacements: list[NumberReplacement] = field(default_factory=list)
    unhealable: list[tuple[str, str]] = field(default_factory=list)

    @property
    def display(self) -> str:
        """用于执行备注的短摘要，保证原号码可追溯。"""
        return "; ".join(
            f"{item.case_id}:{item.role}:{item.old_number}->{item.new_number}"
            for item in self.replacements
        )


class _NumberPool(Protocol):
    async def get_number_registration(self, number: str) -> dict | None: ...

    async def list_valid_numbers(
        self,
        *,
        fxs: bool,
        length: int,
        exclude: set[str] | None = None,
        limit: int = 1000,
        prefix: str | None = None,
    ) -> list[str]: ...

    async def close(self) -> None: ...


def _enum_text(value: Any) -> str:
    return str(getattr(value, "value", value))


def is_routed_callee(test_case: Any) -> bool:
    """被叫是否应按中继/路由拨号串保留，而不是作为本局分机自愈。

    与自动填充的场景判定保持一致：中继对接/路由呼叫模块，或方向不是
    本局/无（含出局、入局、汇接）的用例，其被叫均保留完整路由字冠。
    """
    module = _enum_text(getattr(test_case, "module", None)).strip()
    if module in _TRUNK_MODULES:
        return True
    direction = _enum_text(getattr(test_case, "trunk_direction", None)).strip()
    return direction not in _LOCAL_DIRECTIONS


def _number_kind(interface: Any) -> NumberKind | None:
    text = _enum_text(interface)
    if text == InterfaceType.FXS.value:
        return NumberKind.FXS
    if text == InterfaceType.IP_SIP.value:
        return NumberKind.IP_SIP
    return None


def _compile_mapping(mapping: dict[str, str]) -> list[tuple[re.Pattern[str], str]]:
    """号码映射 → 预编译的全号匹配正则（避免逐字符串重复 compile）。"""
    return [
        (re.compile(rf"(?<!\d){re.escape(old)}(?!\d)"), new)
        for old, new in mapping.items()
    ]


def _replace_numbers(text: str, patterns: list[tuple[re.Pattern[str], str]]) -> str:
    """全号替换，避免 489998 误伤 14899980 这类更长号码。"""
    for pattern, new in patterns:
        text = pattern.sub(new, text)
    return text


def _replace_number_in_json(value: Any, patterns: list[tuple[re.Pattern[str], str]]) -> Any:
    """递归替换 JSON 字符串值中的号码；不改动 dict key 和整数语义字段。"""
    if isinstance(value, str):
        return _replace_numbers(value, patterns)
    if isinstance(value, dict):
        return {key: _replace_number_in_json(item, patterns) for key, item in value.items()}
    if isinstance(value, list):
        return [_replace_number_in_json(item, patterns) for item in value]
    if isinstance(value, tuple):
        return tuple(_replace_number_in_json(item, patterns) for item in value)
    return value


class CaseNumberHealer:
    """按批次分配同类型可用号码。"""

    _TEXT_FIELDS = (
        "case_name",
        "precondition",
        "test_steps",
        "expected_result",
        "verify_points",
        "verify_method",
        "remark",
    )
    _JSON_FIELDS = (
        "parameters",
        "steps",
        "exception_scenarios",
    )

    def __init__(
        self,
        pool: _NumberPool,
        *,
        sip_ua_prefix: str | None = None,
        global_used: set[str] | None = None,
    ):
        self._pool = pool
        # 设备型号对应的平台 SIP UA 专用号段前缀（6U=487 / 3U=387 / 1U=287）
        self._sip_ua_prefix = str(sip_ua_prefix or "").strip() or None
        # 其他用例已占用号码（排他分配，尽量每用例独占）
        self._global_used: set[str] = {str(item) for item in (global_used or set())}
        self._used: dict[tuple[NumberKind, int], set[str]] = defaultdict(set)

    @staticmethod
    def _used_key(kind: NumberKind, number: str) -> tuple[NumberKind, int]:
        return kind, len(number)

    async def _registration_matches(
        self,
        number: str,
        kind: NumberKind,
        *,
        expected_prefix: str | None = None,
    ) -> bool:
        try:
            registration = await self._pool.get_number_registration(number)
        except Exception as exc:
            raise NumberHealingError(f"查询号码 {number} 注册状态失败: {exc}") from exc
        if registration is None:
            return False
        is_fxs = registration.get("fxs_port") is not None
        matched = is_fxs if kind is NumberKind.FXS else not is_fxs
        if matched and expected_prefix and not str(number).startswith(expected_prefix):
            return False
        return matched

    async def _allocate(
        self,
        *,
        case_id: str,
        role: str,
        old: str,
        kind: NumberKind,
    ) -> str:
        key = self._used_key(kind, old)
        try:
            from app.services.analog_loop.config import reserved_numbers

            reserved = set(reserved_numbers())
        except Exception:  # noqa: BLE001
            reserved = set()
        excluded = self._used[key] | reserved | self._global_used
        alloc_kwargs: dict[str, Any] = {
            "fxs": kind is NumberKind.FXS,
            "length": len(old),
            "exclude": excluded,
        }
        if kind is NumberKind.IP_SIP and self._sip_ua_prefix:
            alloc_kwargs["prefix"] = self._sip_ua_prefix
        candidates = await self._pool.list_valid_numbers(**alloc_kwargs)
        if not candidates:
            range_hint = (
                f"，专用号段 {self._sip_ua_prefix}xxx"
                if kind is NumberKind.IP_SIP and self._sip_ua_prefix else ""
            )
            raise NoReplacementError(
                f"用例 {case_id} {role}号码 {old} 无可用的{kind.value}替换号码"
                f"（长度={len(old)}{range_hint}）"
            )
        # DeviceDb 已按数值降序排序；这里再次排序以隔离 SQL 实现细节。
        new_number = sorted(candidates, key=int, reverse=True)[0]
        self._used[key].add(new_number)
        self._global_used.add(new_number)
        return new_number

    async def heal_case(self, case: Any) -> list[NumberReplacement]:
        """原地替换一个用例中的无效主叫/被叫，返回替换明细。"""
        case_id = str(getattr(case, "case_id", "") or getattr(case, "id", ""))

        # 场景模板实例（case-spec-v2）的号码与账号来自编译快照，成对绑定。
        # 自愈只替换号码会造成「新号码 + 旧账号」错配，直接跳过。
        steps = getattr(case, "steps", None)
        if isinstance(steps, dict) and steps.get("format") == "case-spec-v2":
            return []

        replacements: list[NumberReplacement] = []

        sip_roles = (
            set()
            if fxs_sip_exception_reason(case)
            else sip_registration_roles(case)
        )
        routed_callee = is_routed_callee(case)
        roles = (
            ("caller", "caller_number", "caller_interface"),
            ("callee", "callee_number", "callee_interface"),
        )
        for role, number_field, interface_field in roles:
            old = getattr(case, number_field, None)
            if role == "callee" and routed_callee:
                dial_string = str(old or "").strip()
                if not dial_string:
                    raise NoReplacementError(
                        f"用例 {case_id} 被叫出局拨号号码缺失；"
                        "中继/路由被叫不按本局分机自愈，请按路由字冠补齐"
                    )
                if not _OUTBOUND_DIAL_PATTERN.fullmatch(dial_string):
                    raise NoReplacementError(
                        f"用例 {case_id} 被叫出局拨号号码 {dial_string} 不是合法出局拨号串"
                        "（仅允许数字、*、#、+）；拒绝按本局分机自愈"
                    )
                # 保留完整字冠拨号串，不查询 num_list，也不替换步骤/JSON 中的号码。
                continue

            kind = _number_kind(getattr(case, interface_field, None))
            if role in sip_roles:
                kind = NumberKind.IP_SIP
            if kind is None or old is None or not str(old).strip():
                continue
            old = str(old).strip()
            if not old.isdigit():
                raise NoReplacementError(
                    f"用例 {case_id} {role}号码 {old} 不是本局数字号码，拒绝自愈"
                )

            key = self._used_key(kind, old)
            expected_prefix = (
                self._sip_ua_prefix
                if role in sip_roles and kind is NumberKind.IP_SIP
                else None
            )
            if await self._registration_matches(
                old, kind, expected_prefix=expected_prefix
            ):
                self._used[key].add(old)
                continue

            new = await self._allocate(
                case_id=case_id,
                role=role,
                old=old,
                kind=kind,
            )
            setattr(case, number_field, new)
            self._used[self._used_key(kind, new)].add(new)
            replacements.append(
                NumberReplacement(
                    case_id=case_id,
                    role=role,
                    old_number=old,
                    new_number=new,
                    kind=kind,
                )
            )

        if not replacements:
            return replacements

        mapping = {item.old_number: item.new_number for item in replacements}
        patterns = _compile_mapping(mapping)
        flow = steps if isinstance(steps, dict) and steps.get("format") == _FLOW_FORMAT else None
        for field_name in self._TEXT_FIELDS:
            # flow 模式下 test_steps 恒等于流程图渲染文本（C3），由 _heal_flow 统一重渲染。
            if flow is not None and field_name == "test_steps":
                continue
            original = getattr(case, field_name, None)
            if not isinstance(original, str) or not original:
                continue
            replaced = _replace_numbers(original, patterns)
            if replaced != original:
                setattr(case, field_name, replaced)

        for field_name in self._JSON_FIELDS:
            # flow 的节点 id/边引用不能参与全量字符串替换（会把 id 里的号码改坏），
            # 由 _heal_flow 只替换 nodes[].params / nodes[].description / snapshot.text。
            if flow is not None and field_name == "steps":
                continue
            if not hasattr(case, field_name):
                continue
            original = getattr(case, field_name, None)
            replaced = _replace_number_in_json(original, patterns)
            if replaced != original:
                setattr(case, field_name, replaced)

        if flow is not None:
            self._heal_flow(case, flow, patterns)

        return replacements

    @staticmethod
    def _heal_flow(case: Any, flow: dict, patterns: list[tuple[re.Pattern[str], str]]) -> None:
        """flow-v1：替换节点参数/描述与快照文本，重渲染 test_steps 并重编译。

        IR 是唯一事实源（设计 §6.1）：只改图内容，文本由 ``render_text`` 重写，
        保证 C3 一致；``compiled`` 立即按新图重编译（C2），编译失败则清空快照，
        由保存接口在下次保存时重编译并给出校验错误（绝不留过期快照）。
        """
        import copy

        from app.services.flow_graph import compile_flow, render_text

        healed = copy.deepcopy(flow)
        for node in healed.get("nodes") or []:
            if not isinstance(node, dict):
                continue
            if node.get("params") is not None:
                node["params"] = _replace_number_in_json(node.get("params"), patterns)
            if isinstance(node.get("description"), str):
                node["description"] = _replace_number_in_json(node["description"], patterns)
            # 断言节点（如 cdr/sip_signal 的 caller/callee 固定号码）同样需要替换，
            # 否则旧号码残留在断言里会导致验证与执行号码不一致。
            if node.get("assertion") is not None:
                node["assertion"] = _replace_number_in_json(node["assertion"], patterns)
        snapshot = healed.get("snapshot")
        if isinstance(snapshot, dict):
            if isinstance(snapshot.get("text"), str):
                snapshot["text"] = _replace_number_in_json(snapshot["text"], patterns)

        healed.pop("compiled", None)
        variables = {
            "caller": getattr(case, "caller_number", None),
            "callee": getattr(case, "callee_number", None),
        }
        variables.update(getattr(case, "parameters", None) or {})
        try:
            healed["compiled"] = compile_flow(healed, variables)
        except Exception as exc:  # noqa: BLE001 — 编译失败留空快照，保存时重编译
            logger.warning(
                "flow 用例 %s 号码自愈后重编译失败（已清空快照，保存时重编译）: %s",
                getattr(case, "case_id", ""), exc,
            )

        case.steps = healed
        case.test_steps = render_text(healed, case=case)


async def heal_test_case_numbers(
    repos, cases: list[Any], *, default_device_id: Optional[int] = None
) -> HealingSummary:
    """校验并自愈一批已加载用例；只写测试平台数据库，不写设备配置。

    多设备：按用例绑定设备（caller_device_id > default_device_id）分组，
    各自连对应设备的 ippbx 库取号；未绑定且无执行级设备的用例回退全局
    settings（历史行为）。
    """
    from app.config import get_settings
    from app.services.device_access import db_params_for_case

    settings = get_settings()
    settings_pool: DeviceDb | None = None
    device_pools: dict[str, DeviceDb] = {}
    device_prefixes: dict[int, str | None] = {}
    healers: dict[str, CaseNumberHealer] = {}
    summary = HealingSummary()

    # 全局已占用号码：新分配必须避开其他用例（尽量每用例独占号码）。
    global_used: set[str] = set()
    try:
        used_result = repos.test_case.list_used_numbers()
        if inspect.isawaitable(used_result):
            used_result = await used_result
        if isinstance(used_result, (set, frozenset, list, tuple)):
            global_used = {str(item) for item in used_result if item}
    except Exception as exc:  # noqa: BLE001 - 取不到全局占用时退化为批次内排他
        logger.debug("global used numbers unavailable for healing: %s", exc)

    def _settings_pool() -> DeviceDb:
        nonlocal settings_pool
        if settings_pool is None:
            settings_pool = DeviceDb.from_settings(settings)
        return settings_pool

    def _healer_for(key: str, pool: DeviceDb, prefix: str | None) -> CaseNumberHealer:
        if key not in healers:
            healers[key] = CaseNumberHealer(
                pool, sip_ua_prefix=prefix, global_used=set(global_used)
            )
        return healers[key]

    async def _sip_ua_prefix_for(case: Any) -> str | None:
        device_id = getattr(case, "caller_device_id", None) or default_device_id
        if not device_id:
            return None
        try:
            did = int(device_id)
            if did not in device_prefixes:
                device = await repos.device.get(did)
                device_prefixes[did] = sip_ua_number_prefix(device)
            return device_prefixes[did]
        except Exception as exc:  # noqa: BLE001 - 设备读取失败回退通用 IP 池
            logger.debug("device model unavailable for healing (device=%s): %s", device_id, exc)
            return None

    async def _pool_for(case: Any) -> tuple[str, DeviceDb]:
        conn_params = await db_params_for_case(
            repos, case, default_device_id=default_device_id
        )
        if conn_params is None:
            return "settings", _settings_pool()
        key = f"{conn_params['host']}:{conn_params['port']}"
        if key not in device_pools:
            device_pools[key] = DeviceDb(
                host=conn_params["host"], port=conn_params["port"],
                user=conn_params["user"], password=conn_params["password"],
                database=conn_params["db"],
            )
        return key, device_pools[key]

    try:
        for case in cases:
            case_id = str(getattr(case, "case_id", "") or getattr(case, "id", ""))
            try:
                pool_key, pool = await _pool_for(case)
                prefix = await _sip_ua_prefix_for(case)
                healer_key = f"{pool_key}|{prefix or ''}"
                replacements = await _healer_for(healer_key, pool, prefix).heal_case(case)
            except NoReplacementError as exc:
                summary.unhealable.append((case_id, str(exc)))
                continue

            if not replacements:
                continue

            updates: dict[str, Any] = {}
            for item in replacements:
                number_field = "caller_number" if item.role == "caller" else "callee_number"
                updates[number_field] = item.new_number
            for field_name in CaseNumberHealer._TEXT_FIELDS:
                value = getattr(case, field_name, None)
                if isinstance(value, str):
                    updates[field_name] = value
            for field_name in CaseNumberHealer._JSON_FIELDS:
                if hasattr(case, field_name):
                    updates[field_name] = getattr(case, field_name, None)

            await repos.test_case.update(case.id, **updates)
            summary.replacements.extend(replacements)
    finally:
        if settings_pool is not None:
            await settings_pool.close()
        for pool in device_pools.values():
            try:
                await pool.close()
            except Exception:
                pass

    return summary
