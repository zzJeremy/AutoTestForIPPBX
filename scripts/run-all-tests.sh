#!/bin/bash
# run-all-tests: 一键运行所有测试（后端 + SIP + 闭环 + E2E）
set -e

PROJECT_DIR="/opt/AutoTestForIPPBX"
cd "$PROJECT_DIR"

source venv/bin/activate 2>/dev/null || true

echo "=== 1. 后端单元测试 ==="
python3 -m pytest tests/ \
    --ignore=tests/acceptance \
    --ignore=tests/integration \
    --ignore=tests/test_closed_loop.py \
    --ignore=tests/minimal_closed_loop.py \
    --ignore=tests/e2e_full_flow.py \
    --ignore=tests/benchmark_real_device.py \
    --ignore=tests/benchmark_batch_register.py \
    -q 2>&1 | tail -10

echo ""
echo "=== 2. SIP 协议单元测试 ==="
python3 -m pytest tests/protocol/sip/ -q 2>&1 | tail -5

echo ""
echo "=== 3. 集成测试（需 pjsua2） ==="
python3 -m pytest tests/integration/ -q -m "integration" 2>&1 | tail -5

echo ""
echo "=== 4. 闭环测试（mock 模式） ==="
python3 -m pytest tests/minimal_closed_loop.py -q -- --mode mock 2>&1 | tail -5

echo ""
echo "=== 5. 验收测试（需真实设备，可选） ==="
if [ "${RUN_ACCEPTANCE:-0}" = "1" ]; then
    python3 -m pytest tests/acceptance/ -q -m "acceptance" 2>&1 | tail -5
else
    echo "  跳过（设置 RUN_ACCEPTANCE=1 启用）"
fi

echo ""
echo "=== 6. 前端 E2E 测试 ==="
if [ "${RUN_E2E:-0}" = "1" ]; then
    cd web && npx playwright test --reporter=list 2>&1 | tail -10
else
    echo "  跳过（设置 RUN_E2E=1 启用）"
fi

echo ""
echo "=== 全部测试完成 ==="
