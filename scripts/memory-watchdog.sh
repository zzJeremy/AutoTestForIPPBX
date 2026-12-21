#!/bin/bash
# memory-watchdog.sh
# 独立于 AI 的内存守护脚本，确保会话状态自动保存
#
# 功能:
#   1. 定期自动保存（每 5 分钟）
#   2. 捕获退出信号（Ctrl+C/SSH断开/进程终止）
#   3. 运行时状态监控
#
# 使用:
#   在 Assistant 会话开始时运行:
#     bash scripts/memory-watchdog.sh &
#   脚本会自动在后台运行，退出时自动保存。
#
# 信号处理:
#   SIGINT  (Ctrl+C)     → 保存后退出
#   SIGTERM (kill)       → 保存后退出
#   SIGHUP  (SSH断开)    → 保存后退出
#   EXIT    (脚本结束)   → 保存后退出

set -e

# 配置
PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# 使用目录名的 Assistant slug 格式
MEMORY_DIR_NAME="$(basename "$PROJECT_DIR")"
if [[ "$MEMORY_DIR_NAME" != opt-* ]]; then
  MEMORY_DIR_NAME="opt-${MEMORY_DIR_NAME}"
fi
MEMORY_DIR="/root/.assistant/projects/${MEMORY_DIR_NAME}/memory"
SAVE_SCRIPT="${PROJECT_DIR}/scripts/save-memory.sh"
WATCHDOG_PID_FILE="/tmp/assistant-memory-watchdog-${MEMORY_DIR_NAME}.pid"
SAVE_INTERVAL=300  # 5 分钟（秒）
LOG_FILE="/tmp/assistant-memory-watchdog-${MEMORY_DIR_NAME}.log"

# 颜色输出
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
CYAN='\033[0;36m'
NC='\033[0m' # No Color

log() {
  local level=$1
  local msg=$2
  local ts=$(date '+%Y-%m-%d %H:%M:%S')
  case "$level" in
    INFO)  echo -e "${ts} ${GREEN}[INFO]${NC} ${msg}" | tee -a "$LOG_FILE" ;;
    WARN)  echo -e "${ts} ${YELLOW}[WARN]${NC} ${msg}" | tee -a "$LOG_FILE" ;;
    ERROR) echo -e "${ts} ${RED}[ERROR]${NC} ${msg}" | tee -a "$LOG_FILE" ;;
    SAVE)  echo -e "${ts} ${CYAN}[SAVE]${NC} ${msg}" | tee -a "$LOG_FILE" ;;
  esac
}

do_save() {
  local reason="$1"
  if [ -f "$SAVE_SCRIPT" ]; then
    log "SAVE" "Triggered by: ${reason}"
    bash "$SAVE_SCRIPT" 2>&1 | tee -a "$LOG_FILE"
    log "INFO" "Save completed"
  else
    log "WARN" "save-memory.sh not found at ${SAVE_SCRIPT}"
  fi
}

cleanup_and_exit() {
  local exit_signal="$1"
  log "INFO" "Received ${exit_signal}, saving memory before exit..."
  do_save "signal-${exit_signal}"
  rm -f "$WATCHDOG_PID_FILE"
  log "INFO" "Watchdog stopped (${exit_signal})"
  exit 0
}

show_status() {
  local pid="$(cat "$WATCHDOG_PID_FILE" 2>/dev/null || echo 'unknown')"
  if kill -0 "$pid" 2>/dev/null; then
  echo -e "${GREEN}Watchdog is running${NC}"
  echo "  PID:      ${pid}"
  echo "  Project:  ${MEMORY_DIR_NAME}"
  echo "  Interval: ${SAVE_INTERVAL}s"
  echo "  Log:      ${LOG_FILE}"
  return 0
  else
    echo -e "${RED}Watchdog is NOT running${NC}"
    return 1
  fi
}

# ---- 主入口 ----

# 如果是 status 模式，显示状态并退出
if [ "${1:-}" = "status" ]; then
  show_status
  exit $?
fi

# 如果是 stop 模式，停止看门狗并退出前保存一次
if [ "${1:-}" = "stop" ]; then
  log "INFO" "Stop requested"
  do_save "manual-stop"
  if [ -f "$WATCHDOG_PID_FILE" ]; then
    OLD_PID=$(cat "$WATCHDOG_PID_FILE")
    kill "$OLD_PID" 2>/dev/null || true
    rm -f "$WATCHDOG_PID_FILE"
    log "INFO" "Process ${OLD_PID} stopped"
  fi
  exit 0
fi

# 如果是前台一次性保存模式
if [ "${1:-}" = "save" ]; then
  do_save "manual-save"
  exit $?
fi

# ---- 启动守护进程（后台模式） ----

# 检查是否有已运行的实例
if [ -f "$WATCHDOG_PID_FILE" ]; then
  OLD_PID=$(cat "$WATCHDOG_PID_FILE")
  if kill -0 "$OLD_PID" 2>/dev/null; then
    log "WARN" "Watchdog already running (PID: ${OLD_PID})"
    echo "Watchdog already running (PID: ${OLD_PID})"
    echo "Use 'bash scripts/memory-watchdog.sh stop' to stop it"
    echo "Or 'bash scripts/memory-watchdog.sh status' to check status"
    exit 0
  else
    log "WARN" "Stale PID file found, removing"
    rm -f "$WATCHDOG_PID_FILE"
  fi
fi

# 记录 PID
echo "$$" > "$WATCHDOG_PID_FILE"

# 注册信号处理
trap 'cleanup_and_exit "SIGINT"'  SIGINT
trap 'cleanup_and_exit "SIGTERM"' SIGTERM
trap 'cleanup_and_exit "SIGHUP"'  SIGHUP
trap 'cleanup_and_exit "EXIT"'    EXIT

log "INFO" "========================================"
log "INFO" "Memory Watchdog started"
log "INFO" "  Project:    ${MEMORY_DIR_NAME}"
log "INFO" "  PID:        $$"
log "INFO" "  PID File:   ${WATCHDOG_PID_FILE}"
log "INFO" "  Save Every: ${SAVE_INTERVAL}s (${SAVE_INTERVAL}s)"
log "INFO" "  Log:        ${LOG_FILE}"
log "INFO" "  Ctrl+C / SSH断开 / kill 均自动保存"
log "INFO" "========================================"

# 首次立即保存
do_save "initial"

# 定期保存循环
while true; do
  sleep "$SAVE_INTERVAL"
  do_save "periodic"
done
