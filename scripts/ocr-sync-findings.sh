#!/bin/bash
# ocr-sync-findings.sh — 将 OCR 审查发现同步到 docs/bug_tracker.md
#
# 用法:
#   bash scripts/ocr-sync-findings.sh              # 同步最新 session
#   bash scripts/ocr-sync-findings.sh --session 2026-07-01-master
#   bash scripts/ocr-sync-findings.sh --dry-run     # 仅预览
#   bash scripts/ocr-sync-findings.sh --force        # 忽略已同步标记
#
# 多项目安全: 从 .ocr/sessions/ 路径推导项目根目录

set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

exec python3 "$SCRIPT_DIR/ocr-sync-findings.py" "$@"
