#!/usr/bin/env python3
"""F-08: 从 FastAPI OpenAPI 文档离线生成前端 TypeScript 类型。

设计目标（无网络、确定性、stdlib-only）：
- 直接导入 ``app.main.app.openapi()``，不安装 openapi-typescript；
- 为 ``components.schemas`` 中所有 schema 生成 switch-type 接口/类型别名；
- 额外生成 ``ApiEndpointResponseMap``（按 "METHOD path" 排序）记录每个
  200 JSON 响应对应的组件类型；
- 输出只依赖 OpenAPI 文档内容：组件按名称排序、属性按名称排序，便于 CI
  重新生成后与 ``web/src/types/generated-api.ts`` 做逐字节 diff。

裸 ``ApiResponse``（data: Any）门禁：
- ``--check-bare`` 断言不存在裸 ``ApiResponse`` 的 JSON 端点；
- 仅允许 ``BARE_API_RESPONSE_ALLOWLIST`` 中带理由的例外（文件所有权边界）。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_OUTPUT = ROOT / "web" / "src" / "types" / "generated-api.ts"
SCHEMA_REF_PREFIX = "#/components/schemas/"
BARE_API_RESPONSE_REF = "#/components/schemas/ApiResponse"
HTTP_METHODS = ("get", "post", "put", "patch", "delete")

# 显式允许的裸 ApiResponse 端点（key: "METHOD path"）。
# 任务 F-08 所有权边界未包含 app/api/routers/case_dropdowns.py，
# 因此该文件内的 2 个历史端点保留裸 envelope；其余端点必须 typed。
BARE_API_RESPONSE_ALLOWLIST: dict[str, str] = {}

_IDENT_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")
_BARE_REF_RE = re.compile(r"^#/components/schemas/")


def _sanitize_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", name)
    if not cleaned or cleaned[0].isdigit():
        cleaned = f"_{cleaned}"
    return cleaned


def _literal(value: Any) -> str:
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if value is True:
        return "true"
    if value is False:
        return "false"
    if value is None:
        return "null"
    return json.dumps(value, ensure_ascii=False)


def _property_key(name: str) -> str:
    if _IDENT_RE.match(name):
        return name
    return json.dumps(name, ensure_ascii=False)


def _ref_name(ref: str) -> str:
    return ref.rsplit("/", 1)[-1]


def schema_to_ts_type(schema: Any, names: dict[str, str] | None = None) -> str:
    """把单个 OpenAPI schema 转成单行 TypeScript 类型表达式。"""
    names = names or {}
    if not isinstance(schema, dict) or not schema:
        return "unknown"
    if schema.get("nullable") is True and "type" in schema:
        base = dict(schema)
        base.pop("nullable", None)
        return f"{schema_to_ts_type(base, names)} | null"
    if "$ref" in schema:
        ref = str(schema["$ref"])
        if ref.startswith(SCHEMA_REF_PREFIX):
            original = _ref_name(ref)
            return names.get(original, _sanitize_name(original))
        return "unknown"
    if "const" in schema:
        return _literal(schema["const"])
    if "enum" in schema and isinstance(schema["enum"], list):
        return " | ".join(_literal(item) for item in schema["enum"])
    for union_key in ("anyOf", "oneOf"):
        members = schema.get(union_key)
        if isinstance(members, list) and members:
            rendered: list[str] = []
            for member in members:
                text = schema_to_ts_type(member, names)
                if text not in rendered:
                    rendered.append(text)
            return " | ".join(rendered)
    if "allOf" in schema and isinstance(schema["allOf"], list) and schema["allOf"]:
        parts: list[str] = []
        for member in schema["allOf"]:
            text = schema_to_ts_type(member, names)
            if text not in parts:
                parts.append(text)
        return " & ".join(parts)

    schema_type = schema.get("type")
    if isinstance(schema_type, list):
        parts = []
        for item in schema_type:
            part = schema_to_ts_type({"type": item}, names)
            if part not in parts:
                parts.append(part)
        return " | ".join(parts)
    if schema_type == "string":
        return "string"
    if schema_type in ("integer", "number"):
        return "number"
    if schema_type == "boolean":
        return "boolean"
    if schema_type == "null":
        return "null"
    if schema_type == "array":
        item_schema = schema.get("items")
        inner = schema_to_ts_type(item_schema, names) if item_schema else "unknown"
        return f"Array<{inner}>"

    properties = schema.get("properties")
    if isinstance(properties, dict) and properties:
        required = set(schema.get("required") or [])
        fields = []
        for prop_name in sorted(properties):
            marker = "" if prop_name in required else "?"
            prop_type = schema_to_ts_type(properties[prop_name], names)
            fields.append(f"{_property_key(prop_name)}{marker}: {prop_type}")
        additional = schema.get("additionalProperties")
        if additional is True:
            fields.append("[key: string]: unknown")
        body = "; ".join(fields)
        return f"{{ {body} }}"

    additional = schema.get("additionalProperties")
    if isinstance(additional, dict):
        return f"Record<string, {schema_to_ts_type(additional, names)}>"
    if additional is True or schema_type == "object":
        return "Record<string, unknown>"
    return "unknown"


def bare_api_response_endpoints(schema: dict[str, Any]) -> list[str]:
    """返回 200 JSON 响应 schema 为裸 ``#/components/schemas/ApiResponse`` 的端点。"""
    found: list[str] = []
    for path, operations in schema.get("paths", {}).items():
        if not isinstance(operations, dict):
            continue
        for method in HTTP_METHODS:
            operation = operations.get(method)
            if not isinstance(operation, dict):
                continue
            response_schema = (
                operation.get("responses", {})
                .get("200", {})
                .get("content", {})
                .get("application/json", {})
                .get("schema", {})
            )
            if isinstance(response_schema, dict) and response_schema.get("$ref") == BARE_API_RESPONSE_REF:
                found.append(f"{method.upper()} {path}")
    return sorted(found)


def check_bare_endpoints(schema: dict[str, Any]) -> tuple[list[str], list[str], list[str]]:
    """返回 (actual, unexpected, stale_allowlist)。"""
    actual = bare_api_response_endpoints(schema)
    actual_set = set(actual)
    allowlisted = set(BARE_API_RESPONSE_ALLOWLIST)
    unexpected = sorted(actual_set - allowlisted)
    stale = sorted(allowlisted - actual_set)
    return actual, unexpected, stale


def _render_component(name: str, schema: dict[str, Any], names: dict[str, str]) -> str:
    ts_name = names[name]
    properties = schema.get("properties")
    is_object = schema.get("type") == "object" or isinstance(properties, dict)
    if is_object and isinstance(properties, dict) and properties:
        required = set(schema.get("required") or [])
        lines = [f"export interface {ts_name} {{"]
        for prop_name in sorted(properties):
            marker = "" if prop_name in required else "?"
            prop_type = schema_to_ts_type(properties[prop_name], names)
            lines.append(f"  {_property_key(prop_name)}{marker}: {prop_type}")
        additional = schema.get("additionalProperties")
        if additional is True:
            lines.append("  [key: string]: unknown")
        elif isinstance(additional, dict):
            lines.append(f"  [key: string]: {schema_to_ts_type(additional, names)}")
        lines.append("}")
        return "\n".join(lines)
    return f"export type {ts_name} = {schema_to_ts_type(schema, names)}"


def _endpoint_response_entries(schema: dict[str, Any], names: dict[str, str]) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    for path, operations in schema.get("paths", {}).items():
        if not isinstance(operations, dict):
            continue
        for method in HTTP_METHODS:
            operation = operations.get(method)
            if not isinstance(operation, dict):
                continue
            response_schema = (
                operation.get("responses", {})
                .get("200", {})
                .get("content", {})
                .get("application/json", {})
                .get("schema")
            )
            if not response_schema:
                continue
            entries.append((f"{method.upper()} {path}", schema_to_ts_type(response_schema, names)))
    entries.sort(key=lambda item: item[0])
    return entries


def generate_typescript(schema: dict[str, Any]) -> str:
    """根据 OpenAPI schema 生成确定性 TypeScript 源文件内容。"""
    components = schema.get("components", {}).get("schemas", {}) or {}
    names = {name: _sanitize_name(name) for name in components}
    lines: list[str] = [
        "// AUTO-GENERATED FILE. DO NOT EDIT.",
        "// Source: app.openapi() via scripts/generate_openapi_types.py",
        "// Regenerate: python scripts/generate_openapi_types.py",
        "",
    ]
    for name in sorted(components):
        lines.append(_render_component(name, components[name], names))
        lines.append("")

    entries = _endpoint_response_entries(schema, names)
    lines.append("/** 每个端点的 200 JSON 响应 schema（按 METHOD + path 排序） */")
    lines.append("export interface ApiEndpointResponseMap {")
    for key, ts_type in entries:
        lines.append(f"  {json.dumps(key, ensure_ascii=False)}: {ts_type}")
    lines.append("}")
    lines.append("")
    endpoints = sorted(
        {
            f"{method.upper()} {path}"
            for path, operations in schema.get("paths", {}).items()
            if isinstance(operations, dict)
            for method in HTTP_METHODS
            if isinstance(operations.get(method), dict)
        }
    )
    lines.append("/** OpenAPI 暴露的 HTTP 端点清单 */")
    lines.append("export const API_ENDPOINTS = [")
    for endpoint in endpoints:
        lines.append(f"  {json.dumps(endpoint, ensure_ascii=False)},")
    lines.append("] as const;")
    lines.append("")
    return "\n".join(lines)


def _build_schema() -> dict[str, Any]:
    from app.main import app

    return app.openapi()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate deterministic TS types from app.openapi()")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT), help="TS output path")
    parser.add_argument("--check", action="store_true", help="fail if output file differs")
    parser.add_argument("--check-bare", action="store_true", help="fail on unexpected bare ApiResponse")
    args = parser.parse_args(argv)

    schema = _build_schema()
    if args.check_bare:
        actual, unexpected, stale = check_bare_endpoints(schema)
        print(f"bare ApiResponse endpoints: {len(actual)} (allowlist: {len(BARE_API_RESPONSE_ALLOWLIST)})")
        for endpoint in actual:
            reason = BARE_API_RESPONSE_ALLOWLIST.get(endpoint)
            if reason:
                print(f"  allowlisted {endpoint}: {reason}")
        if unexpected:
            print("ERROR: unexpected bare ApiResponse endpoints:", file=sys.stderr)
            for endpoint in unexpected:
                print(f"  - {endpoint}", file=sys.stderr)
            return 1
        if stale:
            print("ERROR: stale allowlist entries (endpoint is now typed or removed):", file=sys.stderr)
            for endpoint in stale:
                print(f"  - {endpoint}", file=sys.stderr)
            return 1

    generated = generate_typescript(schema)
    if args.check:
        output = Path(args.output)
        if not output.exists():
            print(f"ERROR: {output} does not exist; run scripts/generate_openapi_types.py", file=sys.stderr)
            return 1
        if output.read_text(encoding="utf-8") != generated:
            print(f"ERROR: {output} is out of date; run scripts/generate_openapi_types.py", file=sys.stderr)
            return 1
        print(f"ok: {output} is up to date")
        return 0

    if not args.check_bare:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(generated, encoding="utf-8", newline="\n")
        print(f"wrote {output} ({len(generated.splitlines())} lines)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
