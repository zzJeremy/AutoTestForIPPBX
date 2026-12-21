#!/usr/bin/env bash
# 后端 CI 检查（M16/M17 → workbench Phase 1b：阻断段收编为 atip，报告段与覆盖率门槛保留）。
# CNB 流水线与本地都调用本脚本。CNB 容器无服务/设备/密钥文件：只跑 L0/L1（设计 §3.2 P1-1）。
#   pip install -r requirements.lock
#   bash scripts/ci/backend-checks.sh
set -euo pipefail
cd "$(dirname "$0")/../.."

# 重构后测试过、要求高覆盖率的模块（逗号分隔，新模块完成后追加）
REFACTORED_MODULES="app/services/report_stats.py,app/protocol/sip/sip_validators.py,app/web/login_flow.py,app/security/device_credentials.py,app/core/errors.py,app/services/verify_methods.py,app/services/case_service.py,app/services/execution_service.py,app/capabilities/ssh_parsers.py"

echo "::group::部署清单一致性（docker-compose / systemd / deploy.sh / Dockerfile）"
bash scripts/ci/check-deploy-manifests.sh
echo "::endgroup::"

echo "::group::依赖锁定一致性（requirements.lock / hashes / platform / web/package-lock.json）"
bash scripts/ci/check-deps-lock.sh
echo "::endgroup::"

echo "::group::OpenAPI 类型契约一致性（裸 ApiResponse allowlist / generated-api.ts）"
bash scripts/ci/check-openapi-types.sh
echo "::endgroup::"

echo "::group::atip check（阻断门禁：ruff 阻断集 + 架构测试）"
bash scripts/atip check
echo "::endgroup::"

echo "::group::alembic check（模型元数据 vs 已应用库结构，防止 autogenerate 误删索引）"
# 仅有数据库 URL 且 psql 可用时才阻断；CNB 容器无数据库服务，跳过。
if [ -n "${IPPBX_DATABASE_URL:-}" ] && command -v psql >/dev/null 2>&1; then
  export IPPBX_DATABASE_URL
  alembic check
else
  echo "skip: IPPBX_DATABASE_URL 未设置或 psql 不可用（无数据库环境）"
fi
echo "::endgroup::"

echo "::group::ruff 完整规则（仅报告，存量问题清零后改为阻断）"
ruff check app tests --exit-zero --statistics
echo "::endgroup::"

echo "::group::ruff 待收紧规则 B / BLE / C901（仅报告）"
ruff check app tests --select B,BLE,C901 --exit-zero --statistics
echo "::endgroup::"

echo "::group::atip unit --ci（pytest + 覆盖率，含 coverage.xml）"
bash scripts/atip unit --ci
echo "::endgroup::"

echo "::group::重构模块覆盖率门槛（90%）"
coverage report --fail-under=90 --include="$REFACTORED_MODULES"
echo "::endgroup::"
