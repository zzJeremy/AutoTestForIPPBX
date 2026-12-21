"""F-08: OpenAPI -> TS 类型生成器与 CI 一致性离线守卫。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = ROOT / "scripts"
GENERATOR = SCRIPTS_DIR / "generate_openapi_types.py"
CHECK_SCRIPT = SCRIPTS_DIR / "ci" / "check-openapi-types.sh"
BACKEND_CHECKS = SCRIPTS_DIR / "ci" / "backend-checks.sh"
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
GENERATED_TS = ROOT / "web" / "src" / "types" / "generated-api.ts"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import generate_openapi_types as gen  # noqa: E402

EXPECTED_ALLOWLIST: set[str] = set()


@pytest.fixture(scope="module")
def schema():
    return gen._build_schema()


def test_generator_output_is_deterministic(schema):
    first = gen.generate_typescript(schema)
    second = gen.generate_typescript(schema)
    assert first == second
    assert first.startswith("// AUTO-GENERATED FILE. DO NOT EDIT.")
    assert "export interface ApiEndpointResponseMap {" in first
    assert "export const API_ENDPOINTS = [" in first


def test_schema_to_ts_type_handles_common_shapes():
    names = {"CaseItem": "CaseItem"}
    assert gen.schema_to_ts_type({"$ref": "#/components/schemas/CaseItem"}, names) == "CaseItem"
    assert gen.schema_to_ts_type({"type": "array", "items": {"type": "string"}}, names) == "Array<string>"
    assert gen.schema_to_ts_type({"anyOf": [{"type": "string"}, {"type": "null"}]}, names) == "string | null"
    assert (
        gen.schema_to_ts_type(
            {
                "type": "object",
                "properties": {"sub-id": {"type": "integer"}, "name": {"type": "string"}},
                "required": ["name"],
            },
            names,
        )
        == '{ name: string; "sub-id"?: number }'
    )
    assert gen.schema_to_ts_type({"type": "object", "additionalProperties": True}, names) == "Record<string, unknown>"


def test_committed_generated_types_file_is_up_to_date(schema):
    assert GENERATED_TS.is_file(), "web/src/types/generated-api.ts missing"
    committed = GENERATED_TS.read_text(encoding="utf-8")
    assert committed == gen.generate_typescript(schema), (
        "generated-api.ts out of date; run python scripts/generate_openapi_types.py"
    )


def test_bare_api_response_coverage_meets_allowlist_contract(schema):
    actual, unexpected, stale = gen.check_bare_endpoints(schema)
    assert unexpected == [], f"untyped bare ApiResponse endpoints: {unexpected}"
    assert stale == [], f"stale allowlist entries: {stale}"
    assert set(actual) == EXPECTED_ALLOWLIST
    assert set(gen.BARE_API_RESPONSE_ALLOWLIST) == EXPECTED_ALLOWLIST
    assert all(reason.strip() for reason in gen.BARE_API_RESPONSE_ALLOWLIST.values())

    components = schema["components"]["schemas"]
    total_envelope = 0
    typed_envelope = 0
    for path, operations in schema["paths"].items():
        for method in ("get", "post", "put", "patch", "delete"):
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
            ref = response_schema.get("$ref") if isinstance(response_schema, dict) else None
            if not ref or not ref.startswith("#/components/schemas/ApiResponse"):
                continue
            total_envelope += 1
            name = ref.rsplit("/", 1)[-1]
            if name != "ApiResponse":
                typed_envelope += 1
                assert name in components, name
    assert total_envelope - typed_envelope == len(EXPECTED_ALLOWLIST)
    # 既有试点 23 + F-08 收尾迁移 57 = 80 个 typed envelope 端点。
    assert typed_envelope >= 80


def test_generator_cli_check_modes_pass():
    check = subprocess.run(
        [sys.executable, str(GENERATOR), "--check", "--output", str(GENERATED_TS)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert check.returncode == 0, check.stdout + check.stderr

    bare = subprocess.run(
        [sys.executable, str(GENERATOR), "--check-bare"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert bare.returncode == 0, bare.stdout + bare.stderr
    assert "bare ApiResponse endpoints: 0" in bare.stdout


def test_ci_wiring_references_openapi_types_check():
    check_script = CHECK_SCRIPT.read_text(encoding="utf-8")
    assert "generate_openapi_types.py --check-bare" in check_script
    assert "diff -u web/src/types/generated-api.ts" in check_script
    assert "check-openapi-types.sh" in BACKEND_CHECKS.read_text(encoding="utf-8")
    assert "check-openapi-types.sh" in CI_WORKFLOW.read_text(encoding="utf-8")
