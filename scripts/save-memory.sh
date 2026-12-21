#!/bin/bash
# save-memory: 将会话状态从 docs/ 同步到 Assistant Memory 缓存
# 在会话结束前由 AI 调用，确保跨会话持久化
#
# 使用: bash scripts/save-memory.sh
# 效果: 将 docs/project_status.md docs/dev_plan.md docs/bug_tracker.md
#       同步到 /root/.assistant/projects/<project>/memory/ 下

set -e

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# 使用目录名的 Assistant slug 格式（如 AutoTestForIPPBX → opt-AutoTestForIPPBX）
MEMORY_DIR_NAME="$(basename "$PROJECT_DIR")"
# 检查是否有 opt- 前缀
if [[ "$MEMORY_DIR_NAME" != opt-* ]]; then
  MEMORY_DIR_NAME="opt-${MEMORY_DIR_NAME}"
fi
MEMORY_DIR="/root/.assistant/projects/${MEMORY_DIR_NAME}/memory"

echo "=== Save Memory ==="
echo "Project:  ${MEMORY_DIR_NAME}"
echo "Source:  ${PROJECT_DIR}/docs/"
echo "Target:  ${MEMORY_DIR}"

# 检查源文件
MISSING=0
for f in project_status.md dev_plan.md bug_tracker.md; do
  if [ ! -f "${PROJECT_DIR}/docs/${f}" ]; then
    echo "[WARN] docs/${f} not found, skipping"
    MISSING=$((MISSING + 1))
  fi
done

# 同步到 Memory 缓存
SYNCED=0
for f in project_status.md dev_plan.md bug_tracker.md architecture.md; do
  SRC="${PROJECT_DIR}/docs/${f}"
  DST="${MEMORY_DIR}/${f}"
  if [ -f "$SRC" ]; then
    cp "$SRC" "$DST"
    echo "[OK] ${f} synced ($(wc -c < "$SRC") bytes)"
    SYNCED=$((SYNCED + 1))
  fi
done

# MEMORY.md 由 AI 维护，此处不覆盖
echo "[OK] MEMORY.md preserved (managed by AI)"

echo "=== Done: ${SYNCED} files synced ==="
