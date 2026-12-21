"""用例号码/字冠自动填充（多设备场景免手改用例）。

目标（shared-knowledge-base 项目记忆延伸）：换一台被测设备时，不再手工修改用例里的
主叫/被叫号码——本服务从**目标设备的 ippbx 库**读取可注册号码与出局字冠，
自动填充到用例并写入设备绑定，换设备 = 对新设备重跑一次填充。

判定规则：
- 主叫/被叫接口类型映射可注册号码接口：FXS模拟用户→FXS 号码，IP用户(SIP)→
  IP 号码；中继类接口（FXO/E1/SIP中继/无）不做本机号码填充；
- 硬规则：会在步骤中把某角色作为 SIP UA 操作的用例（register/call/answer 等
  SipTerminal 动作）不得使用 FXS 类型号码（CSU/TEU/MIU/SIU 全部 FXS 用户），
  即使接口字段误写为 FXS模拟用户也要改从 IP 用户(SIP) 号码池取号；
  ``parameters.fxs_sip_exception`` 显式登记原因的异常用例除外；
- SIP UA 号码按设备型号从专用号段分配（6U=487xxx、3U=387xxx、1U=287xxx），
  并在全部用例已用号码中排他分配，尽量做到每用例独占；
- 中继/路由类用例（中继对接/路由呼叫模块或 trunk_direction 非本局）的被叫
  优先使用出局字冠 + 本机号码后缀；默认取 route_list 首个前缀，亦可注入
  按协议/目标局查询权威配置表的 prefix_source；
- 排他分配：跳过已被其他用例占用的号码，避免并发执行撞号；
- 同时写 caller_device_id 绑定（callee_device_id 不动），跨机对呼绑定保留人工配置。
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from app.services import device_access
from app.services.case_number_healing import is_routed_callee
from app.services.sip_number_policy import (
    fxs_sip_exception_reason,
    sip_registration_roles,
    sip_ua_number_prefix,
)

logger = logging.getLogger(__name__)

# 中继类接口：主叫是外部对端，不填充本机号码
_TRUNK_INTERFACES = {"FXO环路中继", "E1数字中继", "SIP中继", "无"}

DEFAULT_NUMBER_LENGTH = 6
MAX_PICK = 200


def _interface_to_fxs(interface: Optional[str]) -> Optional[bool]:
    """用例接口类型 → 设备号码接口类型；中继类/未知返回 None（不做本机填充）。

    兼容 API 层的中文字符串与 ORM 的 InterfaceType 枚举对象（如
    ``InterfaceType.IP_SIP``，其 value 才是中文）。
    """
    text = str(getattr(interface, "value", interface) or "").strip()
    if text == "FXS模拟用户":
        return True
    if text == "IP用户(SIP)":
        return False
    return None


def _pick_number(pool: list[str], used: set[str], taken: set[str]) -> Optional[str]:
    for number in pool:
        if number in used or number in taken:
            continue
        return number
    return None


def _strip_used_prefix(number: str, prefix: str) -> str:
    """出局字冠 + 本机号码后缀；字冠为空时直接用本机号码。"""
    if not prefix:
        return number
    return f"{prefix}{number}"


async def auto_fill_case_numbers(
    repos,
    device,
    credentials: dict[str, Optional[str]],
    *,
    case_ids: list[int],
    overwrite: bool = False,
    fill_prefix: bool = True,
    length: int = DEFAULT_NUMBER_LENGTH,
    prefix_source: device_access.PrefixSource | None = None,
    target_office: Optional[str] = None,
) -> dict[str, Any]:
    """按目标设备自动填充用例主叫/被叫号码（就地更新并提交）。

    Args:
        repos: Repositories（test_case / device）。
        device: 目标被测设备记录（ippbx 类型）。
        credentials: 已解密的 DB 凭据（repos.device.decrypt_credentials 产出）。
        case_ids: 要填充的用例 ID。
        overwrite: True=覆盖已有号码（换设备场景）；False=只填空缺。
        fill_prefix: 中继/路由类用例的被叫是否用出局字冠。
        length: 本机号码位数（默认 6 位分机）。
        prefix_source: 可选的权威字冠来源，按协议/目标局返回字冠；注入后
            不再读取 route_list，且无匹配时跳过该用例而不是回退首项。
        target_office: 目标局名，传给 prefix_source；未提供时读取用例可选属性
            ``target_office``。默认 None，保持历史 route_list 首项行为。

    Returns:
        {"filled": [{case_id, case_id_str, caller_number, callee_number,
        prefix, changes: {field: {before, after}}}], "skipped": [...]}
    """
    used = await repos.test_case.list_used_numbers()
    # 模拟线路测试台的独占号码：绝不能被自动填充选中（否则会与环回端口/应答端撞号）
    try:
        from app.services.analog_loop.config import reserved_numbers

        reserved = set(reserved_numbers())
    except Exception:  # noqa: BLE001 - 配置缺失不应阻断历史能力
        reserved = set()
    if reserved:
        used = set(used) | reserved
        logger.info("analog rig reserved numbers excluded: %s", sorted(reserved)[:5])
    taken: set[str] = set()

    number_pools: dict[bool, list[str]] = {}
    sip_ua_prefix = sip_ua_number_prefix(device)
    prefixes: list[dict[str, Any]] = []
    prefixes_loaded = False
    pool_limit = max(MAX_PICK, len(case_ids) * 2)

    filled: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for case_id in case_ids:
        test_case = await repos.test_case.get(case_id)
        if not test_case:
            skipped.append({"case_id": case_id, "reason": "用例不存在"})
            continue

        changes: dict[str, dict] = {}
        caller_fxs = _interface_to_fxs(getattr(test_case, "caller_interface", None))
        callee_fxs = _interface_to_fxs(getattr(test_case, "callee_interface", None))
        # 硬规则：SIP 注册类用例中作为 SIP UA 的角色必须从非 FXS 池选号。
        # 显式登记 fxs_sip_exception 的异常用例保留接口原意。
        if not fxs_sip_exception_reason(test_case):
            sip_roles = sip_registration_roles(test_case)
            if "caller" in sip_roles:
                caller_fxs = False
            if "callee" in sip_roles:
                callee_fxs = False
        trunk_case = is_routed_callee(test_case)

        async def _pool(fxs: bool) -> list[str]:
            if fxs not in number_pools:
                pool_kwargs: dict[str, Any] = {
                    "fxs": fxs,
                    "length": length,
                    "exclude": used | taken,
                    "limit": pool_limit,
                }
                # SIP UA 优先从设备型号专用号段取号（6U=487 / 3U=387 / 1U=287）
                if not fxs and sip_ua_prefix:
                    pool_kwargs["prefix"] = sip_ua_prefix
                number_pools[fxs] = await device_access.list_device_numbers(
                    device,
                    credentials,
                    **pool_kwargs,
                )
            return number_pools[fxs]

        # ---- 主叫 ----
        caller_number = getattr(test_case, "caller_number", None)
        need_caller = overwrite or not caller_number
        if need_caller and caller_fxs is None:
            skipped.append({
                "case_id": case_id,
                "case_id_str": getattr(test_case, "case_id", None),
                "reason": f"主叫接口 {getattr(test_case, 'caller_interface', '') or '无'} 为中继/外部对端，不填充本机号码",
            })
            continue

        # ---- 被叫 ----
        callee_number = getattr(test_case, "callee_number", None)
        need_callee = overwrite or not callee_number
        prefix = ""
        if need_callee and trunk_case and fill_prefix:
            if prefix_source is not None:
                protocol_value = getattr(test_case, "protocol", None)
                protocol = str(getattr(protocol_value, "value", protocol_value) or "").strip() or None
                office_value = target_office or getattr(test_case, "target_office", None)
                case_target_office = (
                    str(getattr(office_value, "value", office_value) or "").strip() or None
                )
                resolved = await prefix_source(
                    protocol=protocol, target_office=case_target_office
                )
                prefix = str(resolved or "").strip()
                if not prefix:
                    skipped.append({
                        "case_id": case_id,
                        "case_id_str": getattr(test_case, "case_id", None),
                        "reason": (
                            f"未找到协议 {protocol or '未指定'} / 目标局 "
                            f"{case_target_office or '未指定'} 的出局字冠"
                        ),
                    })
                    continue
            else:
                if not prefixes_loaded:
                    prefixes = await device_access.list_device_prefixes(device, credentials)
                    prefixes_loaded = True
                prefix = device_access.select_route_prefix(prefixes) or ""

        if not need_caller and not need_callee:
            skipped.append({"case_id": case_id, "reason": "号码已存在（overwrite=False）"})
            continue

        new_caller = caller_number
        if need_caller:
            pool = await _pool(caller_fxs)
            picked = _pick_number(pool, used, taken)
            if picked is None:
                range_hint = (
                    f"（号段 {sip_ua_prefix}xxx）"
                    if (not caller_fxs and sip_ua_prefix) else ""
                )
                skipped.append({
                    "case_id": case_id,
                    "case_id_str": getattr(test_case, "case_id", None),
                    "reason": (
                        f"设备无可用的 {'FXS' if caller_fxs else 'IP SIP'}"
                        f" {length} 位号码{range_hint}"
                    ),
                })
                continue
            new_caller = picked
            taken.add(str(picked))

        new_callee = callee_number
        if need_callee:
            callee_pool_fxs = (
                callee_fxs if callee_fxs is not None
                else (caller_fxs if caller_fxs is not None else False)
            )
            pool = await _pool(callee_pool_fxs)
            picked = _pick_number(pool, used, taken)
            if picked is None:
                skipped.append({
                    "case_id": case_id,
                    "case_id_str": getattr(test_case, "case_id", None),
                    "reason": "设备无可用的被叫号码",
                })
                continue
            new_callee = _strip_used_prefix(picked, prefix) if trunk_case else picked

        if new_caller:
            taken.add(str(new_caller))
        if new_callee:
            taken.add(str(new_callee))

        if str(new_caller or "") != str(caller_number or ""):
            changes["caller_number"] = {"before": caller_number, "after": new_caller}
        if str(new_callee or "") != str(callee_number or ""):
            changes["callee_number"] = {"before": callee_number, "after": new_callee}
        device_id = getattr(device, "id", None)
        if device_id and getattr(test_case, "caller_device_id", None) != device_id:
            changes["caller_device_id"] = {
                "before": getattr(test_case, "caller_device_id", None),
                "after": device_id,
            }

        if not changes:
            skipped.append({"case_id": case_id, "reason": "无需变更"})
            continue

        update_data: dict[str, Any] = {}
        if "caller_number" in changes:
            update_data["caller_number"] = new_caller
        if "callee_number" in changes:
            update_data["callee_number"] = new_callee
        if "caller_device_id" in changes:
            update_data["caller_device_id"] = device_id
        await repos.test_case.update(case_id, **update_data)
        used.update({str(v) for v in (new_caller, new_callee) if v})

        filled.append({
            "case_id": case_id,
            "case_id_str": getattr(test_case, "case_id", None),
            "caller_number": new_caller,
            "callee_number": new_callee,
            "prefix": prefix,
            "changes": changes,
        })

    if filled:
        await repos.session.commit()
    return {"filled": filled, "skipped": skipped, "device_id": getattr(device, "id", None)}
