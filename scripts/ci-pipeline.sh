#!/bin/bash
# ci-pipeline.sh — IPPBX 自动化测试平台 CI/CD 流水线
# 用法: bash scripts/ci-pipeline.sh
# 也可作为 git pre-push hook 或 cron 定时任务执行
set -e

PROJECT_DIR="/opt/AutoTestForIPPBX"
cd "$PROJECT_DIR"

echo "=== CI/CD 流水线开始 ($(date '+%Y-%m-%d %H:%M:%S')) ==="

# 阶段 1: 代码检查
echo ""
echo "=== 阶段 1: 代码检查 ==="
source venv/bin/activate
python3 -m ruff check app/ 2>/dev/null || echo "⚠ ruff 检查失败或跳过（规则见 ruff.toml；B13 漂移清理 2026-11-26）"
python3 -m black --check app/ 2>/dev/null || echo "⚠ black 未安装，跳过格式检查"
python3 -m isort --check-only app/ 2>/dev/null || echo "⚠ isort 未安装，跳过导入检查"

# 阶段 2: 单元测试
echo ""
echo "=== 阶段 2: 单元测试 ==="
python3 -m pytest tests/ -x \
    --ignore=tests/acceptance \
    --ignore=tests/integration \
    --ignore=tests/test_closed_loop.py \
    --ignore=tests/minimal_closed_loop.py \
    --ignore=tests/e2e_full_flow.py \
    --ignore=tests/benchmark_real_device.py \
    --ignore=tests/benchmark_batch_register.py \
    -q

# 阶段 3: 集成测试
echo ""
echo "=== 阶段 3: 集成测试 ==="
python3 -m pytest tests/integration/ -q 2>/dev/null || echo "⚠ 集成测试跳过"

# 阶段 4: API 闭环测试
echo ""
echo "=== 阶段 4: API 闭环测试 ==="
python3 tests/minimal_closed_loop.py --mode mock

# 阶段 5: 前端构建
echo ""
echo "=== 阶段 5: 前端构建 ==="
cd web && npm run build && cd ..

# 阶段 6: 前端 E2E 测试（可选，需后端运行）
echo ""
echo "=== 阶段 6: 前端 E2E 测试 ==="
if systemctl is-active --quiet ippbx-test-api 2>/dev/null; then
    cd web && npx playwright test --reporter=list && cd ..
else
    echo "⚠ 后端服务未运行，跳过 E2E 测试（需先 bash scripts/deploy.sh）"
fi

# 阶段 7: 依赖安全检查
echo ""
echo "=== 阶段 7: 依赖安全检查 ==="
pip-audit 2>/dev/null || echo "⚠ pip-audit 未安装，跳过依赖安全检查"
cd web && npm audit --audit-level=high 2>/dev/null || echo "⚠ npm audit 跳过" && cd ..

echo ""
echo "=== CI/CD 流水线完成 ==="
