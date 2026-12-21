#!/usr/bin/env bash
# 部署清单一致性检查（离线，不依赖 Docker daemon / systemd 运行时）。
# 校验 docker-compose、Dockerfile、scripts/systemd/*.service、scripts/deploy.sh 之间
# 的服务集合、命令、环境变量、端口、健康检查与迁移流程一致。
set -euo pipefail
cd "$(dirname "$0")/../.."

PYTHON_BIN="venv/bin/python"
if [[ ! -x "$PYTHON_BIN" ]]; then
  PYTHON_BIN="${PYTHON:-python3}"
fi

echo "::group::部署清单一致性（deploy manifest consistency）"
"$PYTHON_BIN" -m pytest tests/scripts/test_deploy_manifest.py -q
echo "::endgroup::"
