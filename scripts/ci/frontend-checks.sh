#!/usr/bin/env bash
# 前端 CI 检查（M16）。GitHub Actions 与 CNB 流水线都调用本脚本。
set -euo pipefail
cd "$(dirname "$0")/../../web"

npm ci

if [ -x node_modules/.bin/vitest ]; then
  echo "::group::Vitest 单元测试"
  npm run test:unit
  echo "::endgroup::"
else
  # vitest 必须写入 devDependencies；缺依赖即失败，不能静默跳过。
  echo "::error::vitest 未安装（缺少 devDependencies），前端单元测试门禁失败"
  exit 1
fi

echo "::group::类型检查 + 构建（vue-tsc && vite build）"
npm run build
echo "::endgroup::"
