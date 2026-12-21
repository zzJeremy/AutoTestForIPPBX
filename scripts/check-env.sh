#!/bin/bash
# check-env: 开发/部署环境检查
set -euo pipefail

ENV_FILE="${IPPBX_ENV_FILE:-/etc/sysconfig/ippbx-test}"
if [[ -f "$ENV_FILE" ]]; then
  set -a
  source "$ENV_FILE"
  set +a
fi

PYTHON_BIN="/opt/AutoTestForIPPBX/venv/bin/python"
[[ -x "$PYTHON_BIN" ]] || PYTHON_BIN="python3"

echo "=== 环境检查 ==="
echo "Python: $("$PYTHON_BIN" --version 2>&1)"
echo "Node:   $(node --version 2>/dev/null || echo '未安装')"
echo "pip:    $("$PYTHON_BIN" -m pip --version 2>/dev/null | head -1 || echo '未安装')"

echo ""
echo "=== 服务状态 ==="
for svc in ippbx-test-api ippbx-test-worker ippbx-test-scheduler ippbx-test-sip postgresql redis; do
    status=$(systemctl is-active "$svc" 2>/dev/null || echo "未知")
    echo "$svc: $status"
done

echo ""
echo "=== 关键 Python 依赖 ==="
for pkg in fastapi sqlalchemy celery redis pydantic httpx; do
    ver=$("$PYTHON_BIN" -c "import $pkg; print($pkg.__version__)" 2>/dev/null || echo "未安装")
    echo "$pkg: $ver"
done

echo ""
echo "=== 前端依赖 ==="
if [ -f /opt/AutoTestForIPPBX/web/node_modules/.package-lock.json ]; then
    echo "node_modules: 已安装"
else
    echo "node_modules: 未安装（需 npm install）"
fi

echo ""
echo "=== 鉴权配置 ==="
if [[ -f "$ENV_FILE" ]]; then
  mode="$(stat -c '%a' "$ENV_FILE")"
  if [[ "$mode" != "600" ]]; then
    echo "$ENV_FILE 权限为 $mode，必须为 600" >&2
    exit 1
  fi
  if [[ "${IPPBX_AUTH_ENABLED:-true}" != "true" ]]; then
    echo "IPPBX_AUTH_ENABLED 必须为 true" >&2
    exit 1
  fi
  JWT_SECRET="${IPPBX_JWT_SECRET:-}"
  if [[ ${#JWT_SECRET} -lt 32 ]]; then
    echo "IPPBX_JWT_SECRET 长度不足 32" >&2
    exit 1
  fi
  AUTH_PASSWORD="${IPPBX_AUTH_PASSWORD:-}"
  if [[ -z "${IPPBX_AUTH_USERNAME:-}" || -z "$AUTH_PASSWORD" ]]; then
    echo "IPPBX_AUTH_USERNAME / IPPBX_AUTH_PASSWORD 未配置" >&2
    exit 1
  fi
  if [[ ${#AUTH_PASSWORD} -lt 16 ]]; then
    echo "IPPBX_AUTH_PASSWORD 长度不足 16" >&2
    exit 1
  fi
  SETTINGS_KEY="${IPPBX_SETTINGS_ENCRYPTION_KEY:-}"
  if [[ ${#SETTINGS_KEY} -lt 40 ]]; then
    echo "IPPBX_SETTINGS_ENCRYPTION_KEY 未配置或不是有效 Fernet 密钥" >&2
    exit 1
  fi
  if [[ -n "${PLAYWRIGHT_BROWSERS_PATH:-}" ]]; then
    PW_EXEC="$("$PYTHON_BIN" -c 'from playwright.sync_api import sync_playwright; p=sync_playwright().start(); print(p.chromium.executable_path); p.stop()' 2>/dev/null || true)"
    if [[ -z "$PW_EXEC" || ! -x "$PW_EXEC" ]]; then
      echo "PLAYWRIGHT_BROWSERS_PATH 与 Python Playwright 版本不匹配或浏览器缺失" >&2
      exit 1
    fi
  fi
  echo "鉴权: 已启用；JWT secret 与登录凭据已配置；环境文件权限 600"
else
  echo "鉴权: 未找到 $ENV_FILE（开发环境跳过运行时门禁）"
fi

echo ""
echo "=== PBX 连通性 ==="
PBX_REGISTRAR="${IPPBX_REGISTRAR:-198.51.100.1:5060}"
PBX_HOST="${PBX_REGISTRAR%:*}"
PBX_PORT="${PBX_REGISTRAR##*:}"
if "$PYTHON_BIN" -c 'import socket,sys; s=socket.create_connection((sys.argv[1],int(sys.argv[2])),timeout=2); s.close()' "$PBX_HOST" "$PBX_PORT" 2>/dev/null; then
  echo "PBX $PBX_REGISTRAR ✓"
else
  echo "PBX $PBX_REGISTRAR ✗ (不可达)"
fi

echo ""
echo "=== Redis 连通性 ==="
if timeout 2 bash -c "echo > /dev/tcp/127.0.0.1/6379" 2>/dev/null; then
    echo "Redis 127.0.0.1:6379 ✓"
else
    echo "Redis 127.0.0.1:6379 ✗ (不可达)"
fi

echo ""
echo "=== PostgreSQL 连通性 ==="
if timeout 2 bash -c "echo > /dev/tcp/127.0.0.1/5432" 2>/dev/null; then
    echo "PostgreSQL 127.0.0.1:5432 ✓"
else
    echo "PostgreSQL 127.0.0.1:5432 ✗ (不可达)"
fi
