#!/usr/bin/env bash
#
# dev.sh — 一键开发启动脚本
#
# 用法:
#   ./scripts/dev.sh          启动全部（API 热重载 + SIP + Worker）
#   ./scripts/dev.sh api      只启动 API（热重载模式）
#   ./scripts/dev.sh restart  重启所有服务（systemd 生产模式）
#   ./scripts/dev.sh stop     停止开发模式，恢复 systemd 服务
#   ./scripts/dev.sh status   查看各服务状态
#   ./scripts/dev.sh logs     实时查看 API 日志
#
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
VENV="$PROJECT_DIR/venv/bin/activate"
ENV_FILE="$PROJECT_DIR/.env"
API_PORT=8003

# 颜色
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
NC='\033[0m'

log()  { echo -e "${GREEN}[dev]${NC} $*"; }
warn() { echo -e "${YELLOW}[dev]${NC} $*"; }
err()  { echo -e "${RED}[dev]${NC} $*" >&2; }

# ---- 工具函数 ----

check_deps() {
    local missing=()
    command -v python3 >/dev/null || missing+=(python3)
    command -v redis-cli >/dev/null || missing+=(redis-cli)
    [ -f "$VENV" ] || missing+=("venv ($VENV)")
    [ -f "$ENV_FILE" ] || missing+=(".env ($ENV_FILE)")
    if [ ${#missing[@]} -gt 0 ]; then
        err "缺少依赖: ${missing[*]}"
        exit 1
    fi
}

port_pid() {
    ss -tlnp 2>/dev/null | grep ":$1 " | grep -oP 'pid=\K\d+' | head -1
}

wait_port() {
    local port=$1 max=${2:-10} i=0
    while [ $i -lt $max ]; do
        if port_pid "$port" >/dev/null 2>&1; then return 0; fi
        sleep 0.5
        i=$((i+1))
    done
    return 1
}

# ---- 状态 ----

cmd_status() {
    echo -e "${CYAN}=== IPPBX 开发环境状态 ===${NC}"
    echo ""

    # API
    local api_pid
    api_pid=$(port_pid $API_PORT)
    if [ -n "$api_pid" ]; then
        local mode="systemd"
        if grep -q "\-\-reload" /proc/"$api_pid"/cmdline 2>/dev/null; then
            mode="dev (热重载)"
        fi
        echo -e "  API (:${API_PORT}):     ${GREEN}运行中${NC}  PID=$api_pid  模式=$mode"
    else
        echo -e "  API (:${API_PORT}):     ${RED}未运行${NC}"
    fi

    # SipManager
    local sip_pid
    sip_pid=$(pgrep -f "sip_manager" 2>/dev/null | head -1)
    if [ -n "$sip_pid" ]; then
        echo -e "  SipManager:  ${GREEN}运行中${NC}  PID=$sip_pid"
    else
        echo -e "  SipManager:  ${RED}未运行${NC}"
    fi

    # Celery
    local celery_pid
    celery_pid=$(pgrep -f "celery.*worker" 2>/dev/null | head -1)
    if [ -n "$celery_pid" ]; then
        echo -e "  Celery:      ${GREEN}运行中${NC}  PID=$celery_pid"
    else
        echo -e "  Celery:      ${RED}未运行${NC}"
    fi

    # Redis
    if redis-cli ping >/dev/null 2>&1; then
        echo -e "  Redis:       ${GREEN}运行中${NC}"
    else
        echo -e "  Redis:       ${RED}未运行${NC}"
    fi

    # PostgreSQL
    if pg_isready -q 2>/dev/null; then
        echo -e "  PostgreSQL:  ${GREEN}运行中${NC}"
    else
        echo -e "  PostgreSQL:  ${RED}未运行${NC}"
    fi

    # Vite dev server
    local vite_pid
    vite_pid=$(port_pid 5173)
    if [ -n "$vite_pid" ]; then
        echo -e "  Vite (:5173):  ${GREEN}运行中${NC}  PID=$vite_pid"
    else
        echo -e "  Vite (:5173):  ${YELLOW}未运行${NC}  (cd web && npm run dev)"
    fi

    echo ""
}

# ---- 启动 API（热重载模式）----

start_api_dev() {
    # 清理可能的残留 PID 文件
    local pid_file="/tmp/ippbx-dev-api.pid"
    if [ -f "$pid_file" ]; then
        local old_pid
        old_pid=$(cat "$pid_file")
        if ! kill -0 "$old_pid" 2>/dev/null; then
            rm -f "$pid_file"
        fi
    fi

    # 停止 systemd 的 API 服务（释放端口）
    if systemctl is-active --quiet ippbx-test-api 2>/dev/null; then
        log "停止 systemd API 服务..."
        systemctl stop ippbx-test-api || true
        sleep 2
    fi

    # 清理端口上的残留进程
    local old_pid
    old_pid=$(port_pid $API_PORT) || true
    if [ -n "$old_pid" ]; then
        warn "清理端口 $API_PORT 上的残留进程 (PID=$old_pid)"
        kill "$old_pid" 2>/dev/null || true
        sleep 2
    fi

    log "启动 API (热重载模式, 端口 $API_PORT)..."
    source "$VENV"
    cd "$PROJECT_DIR"

    # 保存 PID 便于 stop 清理
    uvicorn app.main:app \
        --host 0.0.0.0 \
        --port "$API_PORT" \
        --reload \
        --reload-dir "$PROJECT_DIR/app" \
        --log-level info &
    local pid=$!
    echo "$pid" > /tmp/ippbx-dev-api.pid
    log "API 已启动 (PID=$pid)，改代码自动重载"
    log "停止请运行: ./scripts/dev.sh stop"
    wait $pid 2>/dev/null || true
}

# ---- 确保后台服务运行 ----

ensure_services() {
    # SipManager
    if ! pgrep -f "sip_manager" >/dev/null 2>&1; then
        log "启动 SipManager..."
        systemctl start ippbx-test-sip
    fi

    # Celery Worker
    if ! pgrep -f "celery.*worker" >/dev/null 2>&1; then
        log "启动 Celery Worker..."
        systemctl start ippbx-test-worker
    fi
}

# ---- 恢复 systemd 模式 ----

cmd_stop() {
    log "停止开发模式..."

    # 优先用 PID 文件
    local pid_file="/tmp/ippbx-dev-api.pid"
    if [ -f "$pid_file" ]; then
        local pid
        pid=$(cat "$pid_file")
        if kill -0 "$pid" 2>/dev/null; then
            kill "$pid" 2>/dev/null || true
            sleep 1
        fi
        rm -f "$pid_file"
    fi

    # 兜底：杀端口上的非 systemd 进程
    local api_pid
    api_pid=$(port_pid $API_PORT)
    if [ -n "$api_pid" ]; then
        if ! grep -q "systemd" /proc/"$api_pid"/cgroup 2>/dev/null; then
            kill "$api_pid" 2>/dev/null || true
            sleep 1
        fi
    fi

    # 恢复 systemd 服务
    log "恢复 systemd API 服务..."
    systemctl start ippbx-test-api
    if wait_port $API_PORT 15; then
        log "已恢复生产模式 (端口 $API_PORT 就绪)"
    else
        warn "systemd 服务启动中，请稍等..."
        sleep 3
    fi
}

# ---- 重启所有服务 ----

cmd_restart() {
    log "重启所有 systemd 服务..."
    systemctl restart ippbx-test-sip ippbx-test-worker
    sleep 1

    # 如果当前是 dev 模式，重启 uvicorn
    local api_pid
    api_pid=$(port_pid $API_PORT)
    if [ -n "$api_pid" ] && grep -q "\-\-reload" /proc/"$api_pid"/cmdline 2>/dev/null; then
        warn "当前 API 是 dev 模式，重启请用 ./scripts/dev.sh api"
    else
        systemctl restart ippbx-test-api
    fi

    log "重启完成"
    cmd_status
}

# ---- 日志 ----

cmd_logs() {
    journalctl -u ippbx-test-api -u ippbx-test-sip -u ippbx-test-worker -f --no-pager
}

# ---- 主入口 ----

main() {
    local cmd="${1:-all}"
    check_deps

    case "$cmd" in
        api)
            start_api_dev
            ;;
        all)
            ensure_services
            start_api_dev
            ;;
        stop)
            cmd_stop
            ;;
        restart)
            cmd_restart
            ;;
        status)
            cmd_status
            ;;
        logs)
            cmd_logs
            ;;
        *)
            echo "用法: $0 {api|all|stop|restart|status|logs}"
            echo ""
            echo "  api       只启动 API 热重载模式"
            echo "  all       启动全部（API 热重载 + SIP + Worker）默认"
            echo "  stop      停止开发模式，恢复 systemd 服务"
            echo "  restart   重启所有 systemd 服务"
            echo "  status    查看各服务状态"
            echo "  logs      实时查看日志"
            exit 1
            ;;
    esac
}

main "$@"
