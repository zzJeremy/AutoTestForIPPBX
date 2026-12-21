"""场景模板结构校验。

纯确定性校验，不依赖 DB/插件；供 `CATALOG.load()` 与 `validate_plan.py` 复用。
"""

from __future__ import annotations

import re
from typing import Any

from app.engine.step_flow import ACTIONS

REQUIRED_KEYS = (
    "id",
    "version",
    "category",
    "display_name",
    "applicability",
    "slots",
    "steps",
    "assertions",
    "evidence",
)

VALID_CATEGORIES = {"call", "supplementary", "trunk", "web", "capacity", "sip", "interop"}
VALID_SLOT_KINDS = {"actor", "peer", "duration", "literal", "enum", "int", "bool"}
VALID_ASSERTION_TYPES = {
    "sip_signal",
    "cdr",
    "rtp",
    "phone_status",
    "web",
    "ssh",
    "alarm",
    "device_config",
    "capacity",
}
_VAR_RE = re.compile(r"\$\{([^}]+)\}")
_TEMPLATE_ID_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+$")


def _iter_strings(value: Any):
    """递归产出 dict/list 中的字符串。"""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _iter_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _iter_strings(item)


def _take_unique_name(
    item: dict, field: str, seen: set[str], prefix: str, errors: list[str],
) -> str | None:
    """校验非空字符串并在同一集合内查重（slots/steps/assertions 共用）。"""
    value = item.get(field)
    if not isinstance(value, str) or not value:
        errors.append(f"{prefix}.{field} 必须是非空字符串")
        return None
    if value in seen:
        errors.append(f"{prefix}.{field} 重复: {value}")
    else:
        seen.add(value)
    return value


def _validate_slots(tpl: dict) -> list[str]:
    errors: list[str] = []
    slots = tpl.get("slots")
    if not isinstance(slots, list):
        return ["slots 必须是数组"]

    names: set[str] = set()
    for index, slot in enumerate(slots):
        prefix = f"slots[{index}]"
        if not isinstance(slot, dict):
            errors.append(f"{prefix}: 必须是对象")
            continue
        if _take_unique_name(slot, "name", names, prefix, errors) is None:
            continue
        kind = slot.get("kind")
        if kind not in VALID_SLOT_KINDS:
            errors.append(f"{prefix}.kind 非法: {kind!r}")
        if kind == "enum" and not isinstance(slot.get("values"), list):
            errors.append(f"{prefix}.values 在 kind=enum 时必填")
        if "required" in slot and not isinstance(slot["required"], bool):
            errors.append(f"{prefix}.required 必须是布尔值")
    return errors


def _validate_steps(tpl: dict, slot_names: set[str]) -> list[str]:
    errors: list[str] = []
    steps = tpl.get("steps")
    if not isinstance(steps, list) or not steps:
        return ["steps 必须是非空数组"]

    names: set[str] = set()
    for index, step in enumerate(steps):
        prefix = f"steps[{index}]"
        if not isinstance(step, dict):
            errors.append(f"{prefix}: 必须是对象")
            continue
        _take_unique_name(step, "name", names, prefix, errors)

        action = step.get("action")
        if action not in ACTIONS:
            errors.append(f"{prefix}.action 不在动作表: {action!r}")
        if "params" in step and not isinstance(step["params"], dict):
            errors.append(f"{prefix}.params 必须是对象")
        if "when" in step and not isinstance(step["when"], str):
            errors.append(f"{prefix}.when 必须是字符串")
        if "times" in step and (
            isinstance(step["times"], bool)
            or not isinstance(step["times"], int)
            or step["times"] < 1
        ):
            errors.append(f"{prefix}.times 必须是 >=1 的整数")

        for text in _iter_strings(step):
            for path in _VAR_RE.findall(text):
                parts = [part.strip() for part in path.split(".") if part.strip()]
                if not parts:
                    errors.append(f"{prefix}: 空变量引用 {text!r}")
                    continue
                if parts[0] == "slots":
                    if len(parts) < 2 or parts[1] not in slot_names:
                        errors.append(f"{prefix}: 引用了未定义槽位 {path}")
                elif parts[0] not in {"params", "result", "review", "env"}:
                    errors.append(f"{prefix}: 变量根非法 {path}")
    return errors


def _validate_evidence_refs(values: Any, ids: set[str], field: str, errors: list[str]) -> None:
    if not isinstance(values, list):
        errors.append(f"{field} 必须是数组")
        return
    for item in values:
        if item not in ids:
            errors.append(f"{field} 引用了不存在的 assertion: {item}")


def _validate_assertions(tpl: dict) -> list[str]:
    errors: list[str] = []
    assertions = tpl.get("assertions")
    if not isinstance(assertions, list) or not assertions:
        return ["assertions 必须是非空数组"]

    ids: set[str] = set()
    for index, assertion in enumerate(assertions):
        prefix = f"assertions[{index}]"
        if not isinstance(assertion, dict):
            errors.append(f"{prefix}: 必须是对象")
            continue
        _take_unique_name(assertion, "id", ids, prefix, errors)
        assertion_type = assertion.get("type")
        if assertion_type not in VALID_ASSERTION_TYPES:
            errors.append(f"{prefix}.type 非法: {assertion_type!r}")

    evidence = tpl.get("evidence")
    if not isinstance(evidence, dict):
        errors.append("evidence 必须是对象")
        return errors
    required = evidence.get("required")
    if not isinstance(required, list) or not required:
        errors.append("evidence.required 必须是非空数组")
    else:
        _validate_evidence_refs(required, ids, "evidence.required", errors)
    _validate_evidence_refs(evidence.get("optional") or [], ids, "evidence.optional", errors)
    return errors


def validate_template(tpl: Any) -> list[str]:
    """校验单个模板，返回错误列表（空=通过）。"""
    if not isinstance(tpl, dict):
        return ["模板必须是对象"]

    errors: list[str] = []
    for key in REQUIRED_KEYS:
        if key not in tpl:
            errors.append(f"缺少必填字段: {key}")
    if errors:
        return errors

    template_id = tpl.get("id")
    if not isinstance(template_id, str) or not _TEMPLATE_ID_RE.match(template_id):
        errors.append(f"id 格式非法（应形如 call.ip_to_ip）: {template_id!r}")
    if not isinstance(tpl.get("version"), int) or isinstance(tpl.get("version"), bool) or tpl["version"] < 1:
        errors.append("version 必须是 >=1 的整数")
    if tpl.get("category") not in VALID_CATEGORIES:
        errors.append(f"category 非法: {tpl.get('category')!r}")
    if not isinstance(tpl.get("display_name"), str) or not tpl["display_name"].strip():
        errors.append("display_name 必须是非空字符串")

    applicability = tpl.get("applicability")
    if not isinstance(applicability, dict):
        errors.append("applicability 必须是对象")
    else:
        modules = applicability.get("modules")
        if not isinstance(modules, list) or not modules:
            errors.append("applicability.modules 必须是非空数组")
        pairs = applicability.get("interface_pairs")
        if pairs is not None:
            if not isinstance(pairs, list):
                errors.append("applicability.interface_pairs 必须是数组")
            else:
                for pair in pairs:
                    if not isinstance(pair, list) or len(pair) != 2:
                        errors.append("applicability.interface_pairs 每项必须是 [主叫接口, 被叫接口]")
        excluded = applicability.get("exclude_case_types")
        if excluded is not None and not isinstance(excluded, list):
            errors.append("applicability.exclude_case_types 必须是数组")

    slot_errors = _validate_slots(tpl)
    errors.extend(slot_errors)
    slot_names = {
        slot.get("name")
        for slot in (tpl.get("slots") or [])
        if isinstance(slot, dict) and isinstance(slot.get("name"), str)
    }
    errors.extend(_validate_steps(tpl, slot_names))
    errors.extend(_validate_assertions(tpl))
    return errors
