#!/bin/bash
# scan-defects: 缺陷统计与扫描
set -e

PROJECT_DIR="/opt/AutoTestForIPPBX"
cd "$PROJECT_DIR"

BUG_FILE="docs/bug_tracker.md"

echo "=== 缺陷统计 ==="
echo "已修复: $(grep -c '| 已修复 |' "$BUG_FILE" 2>/dev/null || echo 0)"
echo "待修复: $(grep -c '| 待修复 |' "$BUG_FILE" 2>/dev/null || echo 0)"
echo "挂起:   $(grep -c '| 挂起 |' "$BUG_FILE" 2>/dev/null || echo 0)"
echo "非问题: $(grep -c '| 已确认非问题 |' "$BUG_FILE" 2>/dev/null || echo 0)"

echo ""
echo "=== 待修复 Critical/High 缺陷 ==="
grep '| 待修复 |' "$BUG_FILE" 2>/dev/null | grep -E '\*\*(Critical|High)\*\*' || echo "无"

echo ""
echo "=== 待修复安全类缺陷 ==="
grep '| 待修复 |' "$BUG_FILE" 2>/dev/null | grep '| SEC |' || echo "无"

echo ""
echo "=== 修复中 ==="
grep '| 修复中 |' "$BUG_FILE" 2>/dev/null || echo "无"
