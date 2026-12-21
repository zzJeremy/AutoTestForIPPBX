#!/bin/bash
# monitor.sh — IPPBX 自动化测试平台系统监控
# 用法: bash scripts/monitor.sh 或 cron 定时执行
set -e

echo "=== 系统监控 ($(date '+%Y-%m-%d %H:%M:%S')) ==="

# 服务状态
echo ""
echo "[服务状态]"
for svc in ippbx-test-api ippbx-test-worker ippbx-test-scheduler ippbx-test-sip redis postgresql; do
    if systemctl is-active --quiet "$svc" 2>/dev/null; then
        echo "  ✓ $svc 运行中"
    else
        echo "  ✗ $svc 未运行或不存在"
    fi
done

# 健康检查
echo ""
echo "[健康检查]"
if curl -s http://localhost:8003/health 2>/dev/null | grep -q "ok"; then
    echo "  ✓ API 健康"
else
    echo "  ✗ API 异常或未运行"
fi

# 资源使用
echo ""
echo "[资源使用]"
echo "  CPU: $(top -bn1 | grep "Cpu(s)" | awk '{print $2}' | cut -d'%' -f1)%"
echo "  内存: $(free -m | awk 'NR==2{printf "%.1f%%", $3*100/$2}')"
echo "  磁盘: $(df -h / | awk 'NR==2{print $5}')"

# 最近错误（1小时内）
echo ""
echo "[最近错误（1小时内）]"
api_errors=$(journalctl -u ippbx-test-api --since "1 hour ago" --no-pager 2>/dev/null | grep -i "error" | tail -3)
worker_errors=$(journalctl -u ippbx-test-worker --since "1 hour ago" --no-pager 2>/dev/null | grep -i "error" | tail -3)

if [ -n "$api_errors" ]; then
    echo "  API 错误:"
    echo "$api_errors" | sed 's/^/    /'
else
    echo "  API: 无错误"
fi

if [ -n "$worker_errors" ]; then
    echo "  Worker 错误:"
    echo "$worker_errors" | sed 's/^/    /'
else
    echo "  Worker: 无错误"
fi

# PBX 连通性
echo ""
echo "[PBX 连通性]"
if timeout 2 bash -c "echo > /dev/tcp/198.51.100.1/5060" 2>/dev/null; then
    echo "  ✓ PBX 198.51.100.1:5060 可达"
else
    echo "  ✗ PBX 198.51.100.1:5060 不可达"
fi

echo ""
echo "=== 监控完成 ==="
