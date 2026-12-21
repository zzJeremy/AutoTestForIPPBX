#!/bin/bash

# IPPBX 前端功能测试脚本
# 使用项目内 Playwright 避免版本冲突

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WEB_DIR="$SCRIPT_DIR"
PLAYWRIGHT_BIN="$WEB_DIR/node_modules/.bin/playwright"
CONFIG_FILE="$WEB_DIR/playwright.config.ts"

echo "=========================================="
echo "IPPBX 前端功能测试"
echo "=========================================="

# 检查 Node.js 是否安装
if ! command -v node &> /dev/null; then
    echo "错误: Node.js 未安装"
    exit 1
fi

# 检查依赖是否安装
if [ ! -d "$WEB_DIR/node_modules" ]; then
    echo "安装依赖..."
    cd "$WEB_DIR" && npm install
fi

# 检查 Playwright 是否安装
if [ ! -f "$PLAYWRIGHT_BIN" ]; then
    echo "安装 Playwright..."
    cd "$WEB_DIR" && npm install -D @playwright/test
fi

# 检查 Playwright 浏览器是否安装
if [ ! -d "$WEB_DIR/node_modules/playwright/.local-browsers" ] && [ ! -d "$HOME/.cache/ms-playwright" ]; then
    echo "安装 Playwright 浏览器..."
    "$PLAYWRIGHT_BIN" install chromium
fi

echo ""
echo "开始运行测试..."
echo ""

# 使用项目内 Playwright 运行所有测试
"$PLAYWRIGHT_BIN" test -c "$CONFIG_FILE" --reporter=list

echo ""
echo "=========================================="
echo "测试完成！"
echo "=========================================="