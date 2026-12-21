#!/usr/bin/env bash
# F-08: OpenAPI typed 契约门禁（离线，不依赖网络/openapi-typescript）。
# 1) 断言不存在未登记的裸 ApiResponse 端点（显式 allowlist 见生成器脚本）；
# 2) 重新生成 TS 类型到临时文件，与 web/src/types/generated-api.ts 做逐字节 diff。
set -euo pipefail
cd "$(dirname "$0")/../.."

PYTHON_BIN="${CHECK_OPENAPI_PYTHON:-}"
if [[ -z "$PYTHON_BIN" ]]; then
  if [[ -x "venv/bin/python" ]]; then
    PYTHON_BIN="venv/bin/python"
  else
    PYTHON_BIN="${PYTHON:-python3}"
  fi
fi

echo "::group::OpenAPI typed 契约（裸 ApiResponse allowlist）"
"$PYTHON_BIN" scripts/generate_openapi_types.py --check-bare
echo "::endgroup::"

TMP_FILE="$(mktemp "${TMPDIR:-/tmp}/generated-api.XXXXXX.ts")"
trap 'rm -f "$TMP_FILE"' EXIT
"$PYTHON_BIN" scripts/generate_openapi_types.py --output "$TMP_FILE"
if ! diff -u web/src/types/generated-api.ts "$TMP_FILE"; then
  echo "ERROR: web/src/types/generated-api.ts 与 app.openapi() 不一致；请运行 $PYTHON_BIN scripts/generate_openapi_types.py 并提交更新。" >&2
  exit 1
fi
echo "openapi-types check passed: web/src/types/generated-api.ts up to date"
