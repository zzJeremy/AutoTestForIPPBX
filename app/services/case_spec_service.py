"""场景实例（case-spec-v2）编译与确定性校验。

用例侧只存 `{scenario_id, scenario_version, slots, assertions, compiled}`；
执行只读 `compiled.steps` 快照，不随模板升级漂移。

设计见 docs/design/case-scenario-redesign-20261128.md。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any

from app.engine.capacity_guard import is_capacity_text
from app.engine.step_flow import STEPS_FORMAT, expand_steps
from app.scenario_templates import CATALOG

CASE_SPEC_FORMAT = "case-spec-v2"
_NUMBER_RE = re.compile(r"^\d{3,}$")
_VAR_RE = re.compile(r"\$\{([^}]+)\}")


class SpecValidationError(ValueError):
    """场景实例校验失败。"""

    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("; ".join(errors))


def _lookup(variables: dict, path: str) -> Any:
    current: Any = variables
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _substitute(value: Any, variables: dict, *, keep_unresolved: bool = False) -> Any:
    if isinstance(value, str):
        def replace(match: re.Match) -> str:
            resolved = _lookup(variables, match.group(1).strip())
            if resolved is None:
                # 编译时保持占位符再统一报未解析变量；派生旧数据时保留原样避免丢值。
                return match.group(0) if keep_unresolved else ""
            return str(resolved)

        return _VAR_RE.sub(replace, value)
    if isinstance(value, dict):
        return {
            key: _substitute(item, variables, keep_unresolved=keep_unresolved)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_substitute(item, variables, keep_unresolved=keep_unresolved) for item in value]
    return value


def resolve_slot_variables(value: Any, slots: dict[str, Any] | None) -> Any:
    """用 case-spec 的 slots 物化断言里的 ``${slots.*}`` 占位符。

    旧版 spec 可能在 assertions 中遗留未替换的槽位占位符；派生 flow-v1 或读取
    只读派生图时先物化，避免 C11「变量未定义」把可激活用例堵死。未命中槽位的
    占位符原样保留，交给 C11 显式报错而不是静默变成空串。
    """
    return _substitute(value, {"slots": dict(slots or {})}, keep_unresolved=True)


def _apply_slot_defaults(template: dict[str, Any], slots: dict[str, Any] | None) -> dict[str, Any]:
    """填充槽位默认值；default 可引用其他已填槽位。"""
    normalized: dict[str, Any] = dict(slots or {})
    for _ in range(3):
        variables = {"slots": normalized}
        changed = False
        for slot in template.get("slots") or []:
            name = slot.get("name")
            if not name:
                continue
            if normalized.get(name) not in (None, ""):
                continue
            if slot.get("default") is None:
                continue
            normalized[name] = _substitute(slot["default"], variables)
            changed = True
        if not changed:
            break
    return normalized


def _template_digest(template: dict[str, Any]) -> str:
    payload = json.dumps(template, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def compile_spec(
    scenario_id: str,
    slots: dict[str, Any] | None,
    *,
    scenario_version: int | None = None,
    assertions: list[dict] | None = None,
    review: dict[str, Any] | None = None,
    env: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """模板 + 槽位 → case-spec-v2（含 compiled.steps 快照）。

    Raises:
        KeyError: 模板/版本不存在
        SpecValidationError: 存在未解析变量或编译结果为空
    """
    template = CATALOG.get(scenario_id, scenario_version)
    normalized = _apply_slot_defaults(template, slots)

    variables = {
        "slots": normalized,
        "review": review or {},
        "env": env or {},
    }
    compiled = expand_steps(
        {"format": STEPS_FORMAT, "steps": template.get("steps") or []},
        variables,
    )
    if not compiled:
        raise SpecValidationError(["编译结果为空：模板 steps 未产生可执行步骤"])

    unresolved: list[str] = []
    for step in compiled:
        if "${" in json.dumps(step, ensure_ascii=False):
            unresolved.append(str(step.get("name") or step.get("action")))
    if unresolved:
        raise SpecValidationError([f"步骤存在未解析变量: {', '.join(unresolved)}"])

    resolved_assertions = _substitute(
        assertions or template.get("assertions") or [],
        variables,
        keep_unresolved=True,
    )
    unresolved_assertions: list[str] = []
    for item in resolved_assertions:
        if "${" in json.dumps(item, ensure_ascii=False):
            unresolved_assertions.append(str(item.get("id") or item.get("type") or "assertion"))
    if unresolved_assertions:
        raise SpecValidationError(
            [f"断言存在未解析变量: {', '.join(unresolved_assertions)}"]
        )
    return {
        "format": CASE_SPEC_FORMAT,
        "scenario_id": template["id"],
        "scenario_version": template["version"],
        "category": template["category"],
        "slots": normalized,
        "assertions": resolved_assertions,
        "evidence": template.get("evidence") or {},
        "compiled": {
            "steps": compiled,
            "template_digest": _template_digest(template),
            "compiled_at": datetime.now(timezone.utc).isoformat(),
        },
    }


def validate_spec(
    template: dict[str, Any],
    slots: dict[str, Any],
    *,
    module: str | None = None,
    caller_interface: str | None = None,
    callee_interface: str | None = None,
    case_type: str | None = None,
    protocol: str | None = None,
    text: str = "",
) -> list[str]:
    """V4~V7/V11 的确定性校验（V1~V3/V9/V10 由 plan 层与编译层负责）。"""
    errors: list[str] = []

    if not CATALOG.matches(
        template,
        module=module,
        caller_interface=caller_interface,
        callee_interface=callee_interface,
        case_type=case_type,
        protocol=protocol,
    ):
        errors.append("scenario_not_applicable: 用例模块/接口/类型与模板不匹配")

    for slot in template.get("slots") or []:
        name = slot.get("name")
        if not name:
            continue
        value = slots.get(name)
        if slot.get("required") and value in (None, "", {}):
            errors.append(f"slot_missing: {name}")
            continue
        if slot.get("kind") == "actor" and value:
            if not isinstance(value, dict):
                errors.append(f"slot_invalid: {name} 必须是包含 number/account 的对象")
                continue
            number = str(value.get("number") or "")
            if not _NUMBER_RE.match(number):
                errors.append(f"slot_invalid: {name}.number 必须是 3 位以上数字")
            if not value.get("account") and not value.get("fxs_port"):
                errors.append(f"slot_invalid: {name} 需要 account 或 fxs_port")
        if slot.get("kind") == "enum" and value not in (slot.get("values") or []):
            errors.append(f"slot_invalid: {name} 不在枚举值 {slot.get('values')}")
        if slot.get("kind") == "peer" and value:
            if not isinstance(value, dict) or not value.get("ip"):
                errors.append(f"slot_invalid: {name} 需要 ip")
            elif not str(value.get("port") or "").isdigit():
                errors.append(f"slot_invalid: {name}.port 必须是数字")

    if template.get("category") != "capacity" and is_capacity_text(text):
        errors.append("capacity_mismatch: 功能模板不得接收容量/呼损验收文本")

    evidence = template.get("evidence") or {}
    if not evidence.get("required"):
        errors.append("assertion_missing: evidence.required 不能为空")

    return errors


def spec_steps(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """读取编译快照；缺失时按模板现场编译（兼容手写 spec）。"""
    compiled = spec.get("compiled") or {}
    steps = compiled.get("steps")
    if steps:
        return list(steps)
    rebuilt = compile_spec(
        spec["scenario_id"],
        spec.get("slots") or {},
        scenario_version=spec.get("scenario_version"),
    )
    return rebuilt["compiled"]["steps"]


def assertions_to_verify_method(spec: dict[str, Any]) -> str:
    """把 assertion 类型映射为既有验证方式，供 VerificationRunner 采集证据。

    最终判定由 AssertionEngine 消费 ``require/require_sequence``，不只依赖此映射。
    """
    mapping = {
        "sip_signal": "SIP信令",
        "cdr": "CDR话单",
        "rtp": "RTP媒体",
        "phone_status": "话机状态",
        "web": "Web网管",
        "ssh": "SSH命令",
        "alarm": "告警日志",
        "device_config": "设备配置",
    }
    methods: list[str] = []
    for assertion in spec.get("assertions") or []:
        if not isinstance(assertion, dict):
            continue
        assertion_type = assertion.get("type")
        if not isinstance(assertion_type, str):
            continue
        label = mapping.get(assertion_type)
        if label and label not in methods:
            methods.append(label)
    return ",".join(methods)
