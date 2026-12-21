"""场景映射表结构校验（纯 stdlib + YAML 数据）。"""

from __future__ import annotations

from typing import Any

REQUIRED_KEYS = (
    "version",
    "title",
    "source",
    "endpoint_types",
    "observations",
    "call_paths",
    "call_flows",
    "signaling_scenarios",
    "routing_scenarios",
)
VALID_DIRECTIONS = {"local", "outbound", "inbound", "transit", "bidirectional"}
VALID_OUTCOMES = {"connected", "not_connected"}
VALID_ROUTE_OPERATIONS = {
    "select_route",
    "delete_prefix",
    "delete_suffix",
    "add_prefix",
    "add_suffix",
    "match_priority",
    "overflow",
    "load_share",
    "permission",
}


def _require_non_empty_list(value: Any, message: str, errors: list[str]) -> bool:
    if not isinstance(value, list) or not value:
        errors.append(message)
        return False
    return True


def _require_non_empty_str(value: Any, message: str, errors: list[str]) -> bool:
    if not isinstance(value, str) or not value.strip():
        errors.append(message)
        return False
    return True


def _named_items(value: Any, key: str) -> tuple[list[dict[str, Any]], list[str]]:
    if isinstance(value, dict):
        value = [dict(item, id=item_id) if isinstance(item, dict) else item for item_id, item in value.items()]
    if not isinstance(value, list):
        return [], [f"{key} 必须是数组或以 id 为键的对象"]
    items: list[dict[str, Any]] = []
    errors: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        prefix = f"{key}[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{prefix} 必须是对象")
            continue
        item_id = item.get("id")
        if not isinstance(item_id, str) or not item_id:
            errors.append(f"{prefix}.id 必须是非空字符串")
            continue
        if item_id in seen:
            errors.append(f"{prefix}.id 重复: {item_id}")
        seen.add(item_id)
        items.append(item)
    return items, errors


def _validate_refs(
    item: dict[str, Any],
    field: str,
    known: set[str],
    *,
    prefix: str,
) -> list[str]:
    value = item.get(field)
    if value is None:
        return []
    if not isinstance(value, list):
        return [f"{prefix}.{field} 必须是数组"]
    return [f"{prefix}.{field} 引用不存在: {ref}" for ref in value if ref not in known]


def validate_matrix(data: Any) -> list[str]:
    """校验整张场景映射表，返回错误列表（空=通过）。"""
    if not isinstance(data, dict):
        return ["场景映射表必须是对象"]
    errors: list[str] = []
    for key in REQUIRED_KEYS:
        if key not in data:
            errors.append(f"缺少必填字段: {key}")
    if errors:
        return errors

    if not isinstance(data.get("version"), int) or isinstance(data.get("version"), bool) or data["version"] < 1:
        errors.append("version 必须是 >=1 的整数")
    if not isinstance(data.get("title"), str) or not data["title"].strip():
        errors.append("title 必须是非空字符串")
    _require_non_empty_list(data.get("source"), "source 必须是非空数组", errors)

    endpoint_types, endpoint_errors = _named_items(data.get("endpoint_types"), "endpoint_types")
    errors.extend(endpoint_errors)
    endpoint_ids = {item["id"] for item in endpoint_types}
    aliases: dict[str, str] = {}
    for item in endpoint_types:
        prefix = f"endpoint_types.{item['id']}"
        if not isinstance(item.get("label"), str) or not item["label"].strip():
            errors.append(f"{prefix}.label 必须是非空字符串")
        values = item.get("aliases")
        if not _require_non_empty_list(values, f"{prefix}.aliases 必须是非空数组", errors):
            continue
        for alias in values:
            if not isinstance(alias, str) or not alias.strip():
                errors.append(f"{prefix}.aliases 含空值")
                continue
            if alias in aliases:
                errors.append(f"端点别名重复: {alias} ({aliases[alias]} / {item['id']})")
            aliases[alias] = item["id"]

    observations, observation_errors = _named_items(data.get("observations"), "observations")
    errors.extend(observation_errors)
    observation_ids = {item["id"] for item in observations}
    for item in observations:
        if not isinstance(item.get("description"), str) or not item["description"].strip():
            errors.append(f"observations.{item['id']}.description 必须是非空字符串")

    paths, path_errors = _named_items(data.get("call_paths"), "call_paths")
    errors.extend(path_errors)
    for item in paths:
        prefix = f"call_paths.{item['id']}"
        for field in ("caller", "callee"):
            if item.get(field) not in endpoint_ids:
                errors.append(f"{prefix}.{field} 引用不存在: {item.get(field)}")
        if item.get("direction") not in VALID_DIRECTIONS:
            errors.append(f"{prefix}.direction 非法: {item.get('direction')}")
        _require_non_empty_list(item.get("protocols"), f"{prefix}.protocols 必须是非空数组", errors)
        errors.extend(_validate_refs(item, "required_observations", observation_ids, prefix=prefix))
        errors.extend(_validate_refs(item, "recommended_observations", observation_ids, prefix=prefix))

    flows, flow_errors = _named_items(data.get("call_flows"), "call_flows")
    errors.extend(flow_errors)
    for item in flows:
        prefix = f"call_flows.{item['id']}"
        if item.get("outcome") not in VALID_OUTCOMES:
            errors.append(f"{prefix}.outcome 非法: {item.get('outcome')}")
        _require_non_empty_list(item.get("keywords"), f"{prefix}.keywords 必须是非空数组", errors)
        _require_non_empty_str(item.get("expected"), f"{prefix}.expected 必须是非空字符串", errors)
        errors.extend(_validate_refs(item, "required_observations", observation_ids, prefix=prefix))
        errors.extend(_validate_refs(item, "applies_to_callee", endpoint_ids, prefix=prefix))

    signaling, signaling_errors = _named_items(data.get("signaling_scenarios"), "signaling_scenarios")
    errors.extend(signaling_errors)
    for item in signaling:
        prefix = f"signaling_scenarios.{item['id']}"
        if item.get("direction") not in VALID_DIRECTIONS:
            errors.append(f"{prefix}.direction 非法: {item.get('direction')}")
        _require_non_empty_list(item.get("protocols"), f"{prefix}.protocols 必须是非空数组", errors)
        errors.extend(_validate_refs(item, "required_observations", observation_ids, prefix=prefix))

    routing, routing_errors = _named_items(data.get("routing_scenarios"), "routing_scenarios")
    errors.extend(routing_errors)
    for item in routing:
        prefix = f"routing_scenarios.{item['id']}"
        if item.get("operation") not in VALID_ROUTE_OPERATIONS:
            errors.append(f"{prefix}.operation 非法: {item.get('operation')}")
        _require_non_empty_list(item.get("keywords"), f"{prefix}.keywords 必须是非空数组", errors)
        _require_non_empty_str(item.get("expected"), f"{prefix}.expected 必须是非空字符串", errors)
        errors.extend(_validate_refs(item, "required_observations", observation_ids, prefix=prefix))

    return errors
