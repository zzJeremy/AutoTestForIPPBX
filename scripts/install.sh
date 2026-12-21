#!/bin/bash
# IPPBX 自动化测试平台一键部署脚本
# 适用于 Ubuntu 22.04+

set -e

# 颜色定义
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

# 配置
INSTALL_DIR="/opt/AutoTestForIPPBX"
VENV_DIR="${INSTALL_DIR}/venv"
DB_NAME="ippbx_test"
DB_USER="postgres"
DB_PASS="ExampleInstallPass01"

echo -e "${GREEN}========================================${NC}"
echo -e "${GREEN}IPPBX 自动化测试平台安装脚本${NC}"
echo -e "${GREEN}========================================${NC}"

# 检查 root 权限
if [ "$EUID" -ne 0 ]; then
    echo -e "${RED}请使用 root 权限运行此脚本${NC}"
    exit 1
fi

# Step 1: 安装系统依赖
echo -e "\n${YELLOW}[1/8] 安装系统依赖...${NC}"
apt-get update
apt-get install -y \
    python3 \
    python3-pip \
    python3-venv \
    postgresql \
    postgresql-contrib \
    redis-server \
    nginx \
    curl \
    wget \
    git \
    build-essential \
    python3-dev \
    libpq-dev

# Step 2: 启动基础服务
echo -e "\n${YELLOW}[2/8] 启动基础服务...${NC}"
systemctl enable postgresql redis-server
systemctl start postgresql redis-server

# Step 3: 配置 PostgreSQL
echo -e "\n${YELLOW}[3/8] 配置 PostgreSQL...${NC}"
sudo -u postgres psql -c "CREATE DATABASE ${DB_NAME};" 2>/dev/null || echo "数据库已存在"
sudo -u postgres psql -c "ALTER USER ${DB_USER} WITH PASSWORD '${DB_PASS}';" 2>/dev/null || true

# Step 4: 创建 Python 虚拟环境
echo -e "\n${YELLOW}[4/8] 创建 Python 虚拟环境...${NC}"
if [ ! -d "${VENV_DIR}" ]; then
    python3 -m venv ${VENV_DIR}
fi
source ${VENV_DIR}/bin/activate

# Step 5: 安装 Python 依赖
echo -e "\n${YELLOW}[5/8] 安装 Python 依赖...${NC}"
pip install --upgrade pip
pip install -r ${INSTALL_DIR}/requirements.txt

# Step 6: 初始化数据库
echo -e "\n${YELLOW}[6/8] 初始化数据库...${NC}"
cd ${INSTALL_DIR}
PYTHONPATH=${INSTALL_DIR} alembic upgrade head 2>/dev/null || echo "Alembic 迁移待配置"

# Step 7: 构建前端
echo -e "\n${YELLOW}[7/8] 构建前端...${NC}"
if command -v node &> /dev/null; then
    cd ${INSTALL_DIR}/web
    npm install
    npm run build
else
    echo -e "${YELLOW}Node.js 未安装，跳过前端构建${NC}"
    echo -e "${YELLOW}请手动安装 Node.js 并执行: cd web && npm install && npm run build${NC}"
fi

# Step 8: 配置 Systemd 和 Nginx
echo -e "\n${YELLOW}[8/8] 配置 Systemd 和 Nginx...${NC}"

# 复制 systemd 服务文件
cp ${INSTALL_DIR}/scripts/systemd/*.service /etc/systemd/system/
systemctl daemon-reload

# 配置 Nginx
cp ${INSTALL_DIR}/nginx.conf /etc/nginx/sites-available/ippbx-test
ln -sf /etc/nginx/sites-available/ippbx-test /etc/nginx/sites-enabled/
rm -f /etc/nginx/sites-enabled/default

# 测试 Nginx 配置
nginx -t

# 启动服务（unit 清单以 scripts/systemd/*.service 为单一事实源，与 deploy.sh 一致）
echo -e "\n${GREEN}启动服务...${NC}"
mapfile -t SERVICES < <(basename -s .service "${INSTALL_DIR}"/scripts/systemd/*.service | sort)
if [[ ${#SERVICES[@]} -eq 0 ]]; then
    echo -e "${RED}未找到 scripts/systemd/*.service${NC}"
    exit 1
fi
systemctl enable "${SERVICES[@]}"
systemctl start "${SERVICES[@]}"
systemctl restart nginx

# 创建数据目录
mkdir -p ${INSTALL_DIR}/{data/pcap,data/screenshots,data/reports,logs}
chmod -R 755 ${INSTALL_DIR}/data

echo -e "\n${GREEN}========================================${NC}"
echo -e "${GREEN}安装完成!${NC}"
echo -e "${GREEN}========================================${NC}"
echo ""
echo -e "访问地址: ${GREEN}http://$(hostname -I | awk '{print $1}')${NC}"
echo ""
echo -e "服务管理:"
echo -e "  启动: ${YELLOW}systemctl start ippbx-test-api${NC}"
echo -e "  停止: ${YELLOW}systemctl stop ippbx-test-api${NC}"
echo -e "  状态: ${YELLOW}systemctl status ippbx-test-api${NC}"
echo -e "  日志: ${YELLOW}journalctl -u ippbx-test-api -f${NC}"
echo ""
echo -e "数据库: ${YELLOW}postgresql://${DB_USER}:${DB_PASS}@localhost:5432/${DB_NAME}${NC}"
echo -e "Redis: ${YELLOW}redis://localhost:6379${NC}"
