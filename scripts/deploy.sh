#!/bin/bash
# deploy.sh — 一键部署 IPPBX 自动化测试平台
# 用法: bash scripts/deploy.sh
set -e

PROJECT_DIR="/opt/AutoTestForIPPBX"
cd "$PROJECT_DIR"

ENV_FILE="${IPPBX_ENV_FILE:-/etc/sysconfig/ippbx-test}"
if [[ -f "$ENV_FILE" ]]; then
  set -a
  source "$ENV_FILE"
  set +a
  sudo chmod 600 "$ENV_FILE"
fi

echo "=== 一键部署开始 ==="

# 1. 环境检查（含鉴权 fail-closed 与机密文件权限门禁）
bash scripts/check-env.sh

# 2. 数据库迁移
echo "=== 数据库迁移 ==="
source venv/bin/activate
alembic upgrade head
python -m app.api.settings_api --apply

# 3. 前端构建
echo "=== 前端构建 ==="
cd web && npm run build && cd ..

# 4. 部署 Systemd 服务（unit 清单以 scripts/systemd/*.service 为单一事实源）
echo "=== 部署 Systemd 服务 ==="
sudo install -d -o ippbx -g ippbx -m 0750 "$PROJECT_DIR/data/logs" "$PROJECT_DIR/data/pbx_log" "$PROJECT_DIR/data/pbx_log/spool" "$PROJECT_DIR/data/pbx_log/evidence"
if [[ -f "$PROJECT_DIR/data/logs/app.log" ]]; then
  sudo chown ippbx:ippbx "$PROJECT_DIR/data/logs/app.log"
  sudo chmod 0640 "$PROJECT_DIR/data/logs/app.log"
fi
mapfile -t SERVICES < <(basename -s .service scripts/systemd/*.service | sort)
if [[ ${#SERVICES[@]} -eq 0 ]]; then
  echo "✗ scripts/systemd/ 下未找到 .service 文件" >&2
  exit 1
fi
sudo cp scripts/systemd/*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable "${SERVICES[@]}"
sudo systemctl restart "${SERVICES[@]}"

# 5. 配置 Nginx（如 nginx.conf 存在）
echo "=== 配置 Nginx ==="
if [ -f scripts/nginx.conf ]; then
    sudo cp scripts/nginx.conf /etc/nginx/sites-available/ippbx-test
    sudo ln -sf /etc/nginx/sites-available/ippbx-test /etc/nginx/sites-enabled/
    sudo nginx -t && sudo systemctl reload nginx
    echo "✓ Nginx 配置完成"
else
    echo "⚠ scripts/nginx.conf 不存在，跳过 Nginx 配置"
fi

# 6. 验证部署（覆盖全部已部署 unit，避免新增服务漏检）
echo "=== 验证部署 ==="
sleep 5
for svc in "${SERVICES[@]}"; do
  if systemctl is-active --quiet "$svc"; then
    echo "✓ $svc 运行中"
  else
    echo "✗ $svc 未运行"
  fi
done

curl -s http://localhost:8003/health | grep -q "ok" && echo "✓ API 健康检查通过" || echo "✗ API 健康检查失败"

echo "=== 一键部署完成 ==="
