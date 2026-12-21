#!/usr/bin/env bash
# 运行不依赖真实设备、SIP 服务或前端的确定性单元测试。
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

PYTHON_BIN="$ROOT_DIR/venv/bin/python"
if [[ ! -x "$PYTHON_BIN" ]]; then
  PYTHON_BIN="python3"
fi

# Mock 仅用于纯逻辑单测；集成/设备测试不得设置此开关。
export IPPBX_ALLOW_MOCK_PLUGINS=true

exec "$PYTHON_BIN" -m pytest tests/ -q \
  -m "not benchmark and not acceptance and not integration and not device and not real_sip" \
  --ignore=tests/acceptance \
  --ignore=tests/integration \
  --ignore=tests/benchmark \
  --ignore=tests/test_closed_loop.py \
  --ignore=tests/minimal_closed_loop.py \
  --ignore=tests/e2e_full_flow.py \
  --ignore=tests/benchmark_real_device.py \
  --ignore=tests/benchmark_batch_register.py
