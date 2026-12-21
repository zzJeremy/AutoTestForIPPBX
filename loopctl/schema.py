"""最小 JSON Schema 子集校验器（项目 venv 无 jsonschema 依赖）。

支持 docs/loop/schemas/*.schema.json 实际用到的关键字：
type / const / enum / required / properties / additionalProperties / items /
pattern / minLength / maxLength / minItems / maxItems / allOf / if / then / else。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

_TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "boolean": bool,
    "integer": int,
    "number": (int, float),
    "null": type(None),
}


def _type_ok(value, expected) -> bool:
    names = expected if isinstance(expected, list) else [expected]
    for name in names:
        if name == "integer" and isinstance(value, bool):
            continue
        if name == "number" and isinstance(value, bool):
            continue
        py = _TYPES.get(name)
        if py is not None and isinstance(value, py):
            return True
    return False


def _validate(instance, schema: dict, path: str, errors: list[str]) -> None:
    if not isinstance(schema, dict):
        return
    if "type" in schema and not _type_ok(instance, schema["type"]):
        errors.append(f"{path}: 类型应为 {schema['type']}")
        return
    if "const" in schema and instance != schema["const"]:
        errors.append(f"{path}: 必须等于 {schema['const']!r}")
        return
    if "enum" in schema and instance not in schema["enum"]:
        errors.append(f"{path}: 不在枚举 {schema['enum']}")
        return
    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            errors.append(f"{path}: 长度不足 {schema['minLength']}")
        if "maxLength" in schema and len(instance) > schema["maxLength"]:
            errors.append(f"{path}: 长度超过 {schema['maxLength']}")
        if "pattern" in schema and re.search(schema["pattern"], instance) is None:
            errors.append(f"{path}: 不匹配模式 {schema['pattern']}")
    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            errors.append(f"{path}: 至少 {schema['minItems']} 项")
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            errors.append(f"{path}: 最多 {schema['maxItems']} 项")
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for i, item in enumerate(instance):
                _validate(item, item_schema, f"{path}[{i}]", errors)
    if isinstance(instance, dict):
        for key in schema.get("required", []):
            if key not in instance:
                errors.append(f"{path}: 缺少必需字段 {key}")
        props = schema.get("properties", {})
        for key, value in instance.items():
            if key in props:
                _validate(value, props[key], f"{path}.{key}" if path != "$" else f"$.{key}", errors)
            elif schema.get("additionalProperties") is False:
                errors.append(f"{path}: 不允许的字段 {key}")
    for sub in schema.get("allOf", []):
        _validate(instance, sub, path, errors)
    if "if" in schema:
        probe: list[str] = []
        _validate(instance, schema["if"], path, probe)
        branch = schema.get("then") if not probe else schema.get("else")
        if isinstance(branch, dict):
            _validate(instance, branch, path, errors)


def validate(instance, schema: dict) -> list[str]:
    """返回错误列表（空列表 = 通过）。"""
    errors: list[str] = []
    _validate(instance, schema, "$", errors)
    return errors


def load_schema(schemas_dir: Path, name: str) -> dict:
    """name 形如 issue / round / retest / result / receipt / release。"""
    path = schemas_dir / f"{name}.schema.json"
    return json.loads(path.read_text(encoding="utf-8"))


def validate_named(instance, schemas_dir: Path, name: str) -> list[str]:
    return validate(instance, load_schema(schemas_dir, name))
