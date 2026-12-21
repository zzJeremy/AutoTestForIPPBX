"""FXS 用户不得作为 SIP 注册类用例的硬规则（CSU/TEU/MIU/SIU 均适用）。

权威判据：
- 设备 ippbx 库 ``num_attribute.fxs_port IS NOT NULL`` 表示 FXS 用户
  （CSU/TEU/MIU/SIU 单板的 FXS 端口用户）；
- ``fxs_port IS NULL`` 表示可作为 SIP UA 注册的 IP 用户（SIP）。

本模块集中提供：
1. ``fxs_sip_exception_reason``：唯一允许的显式例外入口——用例 ``parameters``
   中登记非空原因（``fxs_sip_exception`` 或 ``fxs_sip_exception_reason``）；
2. ``sip_registration_roles``：静态识别用例中哪些主/被叫角色会被当作
   SIP UA 操作（注册、呼叫主叫 UA、应答/挂机等）；
3. ``FxsSipRegistrationError``：运行期在 SIP UA 注册前拦截 FXS 用户时抛出的
   不可吞异常。

规则是硬编码的，不提供全局开关；例外必须逐用例显式说明原因。
"""

from __future__ import annotations

import re
from typing import Any, Iterator, Optional

# 角色名与 flow 变量保持一致
CALLER = "caller"
CALLEE = "callee"

_CALLER_VAR_RE = re.compile(r"\$\{\s*caller\s*\}")
_CALLEE_VAR_RE = re.compile(r"\$\{\s*callee\s*\}")
# SipTerminal 动作里引用「要操作的 UA」的参数键；call 的 callee/to_uri 是
# 被叫目标而非本端 UA，故意不列入（FXS 用户可以被 SIP 用户呼叫）。
_UA_PARAM_KEYS = ("extension", "from_ua", "ua_id", "to_ua", "target_ua")


class FxsSipRegistrationError(RuntimeError):
    """FXS 用户被用作 SIP 注册类用例的 SIP UA（硬规则，禁止吞掉重试）。"""


# 平台 SIP UA 专用测试号码段（暂定，按被测设备机箱型号划分）：
#   6U -> 487xxx，3U -> 387xxx，1U -> 287xxx。
# 这些号段在设备 ippbx 库中应作为普通 IP 用户配置（fxs_port IS NULL），
# 每个用例尽可能独占一对号码，避免不同用例/CDR 互相串话。
SIP_UA_NUMBER_RANGES: dict[str, tuple[int, int]] = {
    "6U": (487000, 487999),
    "3U": (387000, 387999),
    "1U": (287000, 287999),
}
SIP_UA_NUMBER_PREFIXES: dict[str, str] = {
    model: str(bounds[0])[:3] for model, bounds in SIP_UA_NUMBER_RANGES.items()
}
_MODEL_RE = re.compile(r"(?<![0-9A-Za-z])(6U|3U|1U)(?![0-9A-Za-z])", re.IGNORECASE)


def infer_device_model(device: Any) -> Optional[str]:
    """从设备记录推断 6U/3U/1U 机箱型号（无则返回 None）。

    devices 表没有独立型号列，设备名称/描述约定包含 ``IPPBX-6U`` 等标识；
    也兼容测试桩/未来新增的 ``device_model`` / ``model`` / ``chassis`` 属性。
    """
    if device is None:
        return None
    values: list[Any] = []
    if isinstance(device, str):
        values.append(device)
    else:
        for attr in ("device_model", "model", "chassis", "name", "description", "location"):
            value = getattr(device, attr, None)
            if not isinstance(value, str):
                value = getattr(value, "value", value)
            values.append(value)
    for value in values:
        if not isinstance(value, str):
            continue
        match = _MODEL_RE.search(value.strip())
        if match:
            return match.group(1).upper()
    return None


def sip_ua_number_prefix(device: Any) -> Optional[str]:
    """返回设备型号对应的平台 SIP UA 专用号码段前缀（如 6U -> "487"）。"""
    model = infer_device_model(device)
    if model is None:
        return None
    return SIP_UA_NUMBER_PREFIXES.get(model)


def _sip_ua_actions() -> frozenset[str]:
    """所有由 SipTerminal 执行的动作名（从单一动作注册表派生）。"""
    from app.engine.actions import ACTION_SPECS

    return frozenset(
        spec.name for spec in ACTION_SPECS.values() if spec.plugin == "SipTerminal"
    )


def fxs_sip_exception_reason_from_params(params: Any) -> Optional[str]:
    """从参数字典读取显式登记的例外原因；空/非字符串一律不放行。"""
    if not isinstance(params, dict):
        return None
    direct = params.get("fxs_sip_exception")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    if isinstance(direct, dict):
        reason = direct.get("reason")
        if isinstance(reason, str) and reason.strip():
            return reason.strip()
    reason = params.get("fxs_sip_exception_reason")
    if isinstance(reason, str) and reason.strip():
        return reason.strip()
    return None


def fxs_sip_exception_reason(case: Any) -> Optional[str]:
    """用例级例外说明（写在 ``test_case.parameters``）。"""
    if case is None:
        return None
    return fxs_sip_exception_reason_from_params(
        getattr(case, "parameters", None)
    )


def _iter_actions(value: Any) -> Iterator[tuple[str, dict]]:
    """递归提取 steps 中的 (action, params)；覆盖 flow/structured/case-spec。"""
    if isinstance(value, dict):
        action = value.get("action")
        if isinstance(action, str) and action:
            params = value.get("params")
            yield action, params if isinstance(params, dict) else {}
        for key in ("nodes", "steps", "compiled"):
            item = value.get(key)
            if isinstance(item, (list, dict)):
                yield from _iter_actions(item)
    elif isinstance(value, list):
        for item in value:
            yield from _iter_actions(item)


def _iter_text_actions(case: Any) -> Iterator[tuple[str, dict]]:
    """文本步骤兜底解析（仅对非人工/未阻断用例）。"""
    text = getattr(case, "test_steps", None)
    if not isinstance(text, str) or not text.strip():
        return
    params = getattr(case, "parameters", None)
    if isinstance(params, dict) and (
        params.get("case_kind") == "manual" or params.get("blocked") is True
    ):
        return
    try:
        from app.services.step_parser import parse_test_steps

        for step in parse_test_steps(text):
            yield step.action, step.params if isinstance(step.params, dict) else {}
    except Exception:  # noqa: BLE001 - 解析失败不阻断历史数据
        return


def _role_from_value(value: Any, case: Any) -> Optional[str]:
    """判断参数值是否引用 caller/callee 角色（变量或与用例号码完全一致）。"""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if _CALLER_VAR_RE.search(text):
        return CALLER
    if _CALLEE_VAR_RE.search(text):
        return CALLEE
    caller = str(getattr(case, "caller_number", None) or "").strip()
    callee = str(getattr(case, "callee_number", None) or "").strip()
    if caller and (text == caller or f"sip:{caller}@" in text):
        return CALLER
    if callee and (text == callee or f"sip:{callee}@" in text):
        return CALLEE
    return None


def _scenario_id(case: Any, steps: Any) -> str:
    for value in (getattr(case, "scenario_id", None), steps.get("scenario_id") if isinstance(steps, dict) else None):
        text = str(value or "").strip()
        if text:
            return text
    return ""


def sip_registration_roles(case: Any) -> set[str]:
    """返回会被当作 SIP UA 操作的用例角色集合：{"caller"} / {"callee"} 或二者。

    注意：只标记 SipTerminal 动作里作为「本端 UA」出现的号码（register 的
    extension、call 的 from_ua、answer/hangup/dtmf 等的 ua_id），不标记
    call 的被叫目标——SIP 用户呼叫 FXS 用户是允许的。被显式登记
    ``fxs_sip_exception`` 的异常用例由调用方跳过强制；本函数返回静态事实。
    """
    if case is None:
        return set()
    steps = getattr(case, "steps", None)
    actions = list(_iter_actions(steps))
    if not actions:
        actions = list(_iter_text_actions(case))

    sip_actions = _sip_ua_actions()
    roles: set[str] = set()
    for action, params in actions:
        if action not in sip_actions:
            continue
        for key in _UA_PARAM_KEYS:
            if key not in params:
                continue
            role = _role_from_value(params.get(key), case)
            if role:
                roles.add(role)

    if roles:
        return roles

    # 场景模板（sip.register / sip.options 等）以槽位承载账号，字段未用
    # ${caller}/${callee}；按 SIP 场景处理，必要时主被叫都走非 FXS 池。
    scenario = _scenario_id(case, steps).lower()
    if scenario.startswith("sip."):
        return {CALLER, CALLEE}

    # 没有 ${caller}/${callee} 变量引用的显式 SipTerminal 动作（例如步骤写死
    # 号码）无法映射到用例字段角色，由运行期注册前硬校验兜底拦截 FXS 号码。
    # 无步骤用例不做推断，避免把人工/历史 FXS 用例误判为 SIP 注册类。
    return set()


def case_uses_sip_registration(case: Any) -> bool:
    """用例是否属于 SIP 注册类用例（含 SIP 动作或 SIP 场景模板）。"""
    if case is None:
        return False
    if sip_registration_roles(case):
        return True
    steps = getattr(case, "steps", None)
    actions = list(_iter_actions(steps)) or list(_iter_text_actions(case))
    sip_actions = _sip_ua_actions()
    if any(action in sip_actions for action, _ in actions):
        return True
    scenario = _scenario_id(case, steps).lower()
    return scenario.startswith("sip.")


__all__ = [
    "CALLEE",
    "CALLER",
    "FxsSipRegistrationError",
    "SIP_UA_NUMBER_PREFIXES",
    "SIP_UA_NUMBER_RANGES",
    "case_uses_sip_registration",
    "fxs_sip_exception_reason",
    "fxs_sip_exception_reason_from_params",
    "infer_device_model",
    "sip_registration_roles",
    "sip_ua_number_prefix",
]
