#!/usr/bin/env bash
# observability_up.sh — 离线校验并可选手动启停 IPPBX 可观测性栈（Prometheus/Grafana/Loki/Promtail）。
# 默认 dry-run：只校验 deploy/observability 资产并打印计划命令，不调用 docker。
# 用法：scripts/observability_up.sh [--dry-run] [--up] [--down] [--status] [--help]
# 退出码：0 成功；2 参数/环境不满足或 docker 不可用；4 资产校验失败；其他为 docker compose 返回码。
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OBS_DIR="$ROOT_DIR/deploy/observability"
COMPOSE_FILE="$OBS_DIR/docker-compose.observability.yml"
LOG_DIR="$ROOT_DIR/data/logs"

ACTION="dry-run"

usage() {
  cat <<'EOF'
用法: scripts/observability_up.sh [--dry-run | --up | --down | --status | --help]

  --dry-run   默认行为；离线校验 compose/配置/仪表盘资产并打印计划命令，不调用 docker
  --up        校验通过后执行 docker compose up -d（需要环境变量 GRAFANA_ADMIN_PASSWORD）
  --down      停止并移除本栈容器（不删除命名数据卷）
  --status    查看本栈容器状态（docker compose ps）
  -h, --help  显示本帮助

环境变量:
  GRAFANA_ADMIN_PASSWORD  必填（--up 时），Grafana admin 密码，禁止写入仓库或文档
  GRAFANA_ADMIN_USER      可选（默认 admin）
  GRAFANA_HTTP_PORT       可选（默认 3000），Grafana 监听端口；3000 被占用时改用其他端口
  OBS_CONTAINER_PREFIX    可选（默认 ippbx），容器名前缀；避免与已有同名容器冲突

访问地址（host network）:
  Grafana      http://127.0.0.1:${GRAFANA_HTTP_PORT:-3000}
  Prometheus   http://127.0.0.1:9090
  Loki         http://127.0.0.1:3100
  Promtail     http://127.0.0.1:9080
EOF
}

if [[ $# -gt 1 ]]; then
  echo "错误：一次只能指定一个动作（收到 $# 个参数）" >&2
  usage >&2
  exit 2
fi

GRAFANA_PORT="${GRAFANA_HTTP_PORT:-3000}"
if [[ ! "$GRAFANA_PORT" =~ ^[0-9]+$ ]] || (( GRAFANA_PORT < 1 || GRAFANA_PORT > 65535 )); then
  echo "错误：GRAFANA_HTTP_PORT 必须是 1-65535 的整数（收到 ${GRAFANA_HTTP_PORT:-}）" >&2
  exit 2
fi

case "${1:-}" in
  ""|--dry-run)
    ACTION="dry-run"
    ;;
  --up)
    ACTION="up"
    ;;
  --down)
    ACTION="down"
    ;;
  --status)
    ACTION="status"
    ;;
  -h|--help)
    usage
    exit 0
    ;;
  *)
    echo "错误：未知参数 ${1:-}" >&2
    usage >&2
    exit 2
    ;;
esac

find_python() {
  if [[ -x "$ROOT_DIR/venv/bin/python" ]]; then
    printf '%s\n' "$ROOT_DIR/venv/bin/python"
  elif command -v python3 >/dev/null 2>&1; then
    command -v python3
  else
    return 1
  fi
}

validate_assets() {
  local py
  if ! py="$(find_python)"; then
    echo "错误：未找到 python3/venv，无法离线校验可观测性资产" >&2
    exit 4
  fi
  if ! "$py" - "$OBS_DIR" <<'PY'
from __future__ import annotations

import json
import sys
from pathlib import Path

try:
    import yaml
except Exception as exc:  # pragma: no cover - 环境缺少 PyYAML 时给出明确失败
    print(f"错误：缺少 PyYAML，无法校验 YAML 资产: {exc}", file=sys.stderr)
    raise SystemExit(4)

root = Path(sys.argv[1])
required_files = [
    root / "docker-compose.observability.yml",
    root / "prometheus.yml",
    root / "loki-config.yml",
    root / "promtail-config.yml",
    root / "grafana-dashboard.json",
    root / "grafana" / "provisioning" / "datasources" / "prometheus.yml",
    root / "grafana" / "provisioning" / "dashboards" / "dashboards.yml",
]
missing = [str(path) for path in required_files if not path.is_file()]
if missing:
    print("错误：缺少可观测性资产文件: " + ", ".join(missing), file=sys.stderr)
    raise SystemExit(4)


def load_yaml(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} 顶层必须是 mapping")
    return data


try:
    compose = load_yaml(root / "docker-compose.observability.yml")
    services = compose.get("services")
    if not isinstance(services, dict):
        raise ValueError("compose 缺少 services")
    for name in ("prometheus", "grafana", "loki", "promtail"):
        if name not in services:
            raise ValueError(f"compose 缺少服务 {name}")
        if (services[name] or {}).get("network_mode") != "host":
            raise ValueError(f"compose 服务 {name} 必须使用 network_mode: host")

    provisioning_ds = load_yaml(
        root / "grafana" / "provisioning" / "datasources" / "prometheus.yml"
    )
    if provisioning_ds.get("apiVersion") != 1 or not provisioning_ds.get("datasources"):
        raise ValueError("Grafana datasource provisioning 无效")

    provisioning_dash = load_yaml(
        root / "grafana" / "provisioning" / "dashboards" / "dashboards.yml"
    )
    providers = provisioning_dash.get("providers") or []
    if provisioning_dash.get("apiVersion") != 1 or not providers:
        raise ValueError("Grafana dashboard provider 配置无效")
    provider_path = (providers[0].get("options") or {}).get("path")
    if provider_path != "/var/lib/grafana/dashboards":
        raise ValueError(f"Grafana dashboard provider path 非预期: {provider_path!r}")

    dashboard = json.loads((root / "grafana-dashboard.json").read_text(encoding="utf-8"))
    if not isinstance(dashboard, dict) or not dashboard.get("uid"):
        raise ValueError("grafana-dashboard.json 缺少 uid")
except Exception as exc:
    print(f"错误：可观测性资产校验失败: {exc}", file=sys.stderr)
    raise SystemExit(4)

print("✓ 可观测性资产校验通过（compose / provisioning / dashboard JSON）")
PY
  then
    exit 4
  fi
}

require_docker() {
  if ! command -v docker >/dev/null 2>&1; then
    echo "blocked：未找到 docker 命令，无法启停容器栈" >&2
    return 2
  fi
  if ! docker compose version >/dev/null 2>&1; then
    echo "blocked：docker compose 不可用（需要 Docker Compose v2 插件）" >&2
    return 2
  fi
  return 0
}

compose_down_env() {
  # compose 文件对 GRAFANA_ADMIN_PASSWORD 使用 :? 必填校验；down/status 不需要真实密码，
  # 仅在未设置时提供占位符以满足 compose 插值，不会创建或更新任何容器。
  if [[ -n "${GRAFANA_ADMIN_PASSWORD:-}" ]]; then
    printf '%s\n' "$GRAFANA_ADMIN_PASSWORD"
  else
    printf '%s\n' "__unset_for_observability_control__"
  fi
}

cmd_dry_run() {
  validate_assets
  if [[ -z "${GRAFANA_ADMIN_PASSWORD:-}" ]]; then
    echo "提示：GRAFANA_ADMIN_PASSWORD 未设置；--up 启动前必须设置（dry-run 不读取/不输出密码）。" >&2
  fi
  echo "Planned commands (dry-run: 不调用 docker，不拉取镜像，不启动服务):"
  echo "  export GRAFANA_ADMIN_PASSWORD='<redacted>'"
  echo "  docker compose -f $COMPOSE_FILE up -d"
  echo "  docker compose -f $COMPOSE_FILE ps"
  echo "  docker compose -f $COMPOSE_FILE down"
  echo "访问地址（host network）:"
  echo "  Grafana      http://127.0.0.1:${GRAFANA_PORT}"
  echo "  Prometheus   http://127.0.0.1:9090"
  echo "  Loki         http://127.0.0.1:3100"
  echo "  Promtail     http://127.0.0.1:9080"
  echo "宿主机抓取目标: http://127.0.0.1:8003/metrics ; 日志目录: $LOG_DIR"
}

cmd_up() {
  validate_assets
  if [[ -z "${GRAFANA_ADMIN_PASSWORD:-}" ]]; then
    echo "错误：--up 需要设置环境变量 GRAFANA_ADMIN_PASSWORD（不得写入仓库）。" >&2
    exit 2
  fi
  require_docker || exit $?
  mkdir -p "$LOG_DIR"
  docker compose -f "$COMPOSE_FILE" up -d
  echo "✓ 可观测性栈已启动（host network）:"
  echo "  Grafana      http://127.0.0.1:${GRAFANA_PORT}"
  echo "  Prometheus   http://127.0.0.1:9090"
  echo "  Loki         http://127.0.0.1:3100"
  echo "  Promtail     http://127.0.0.1:9080"
}

cmd_down() {
  validate_assets
  require_docker || exit $?
  GRAFANA_ADMIN_PASSWORD="$(compose_down_env)" \
    docker compose -f "$COMPOSE_FILE" down
  echo "✓ 可观测性栈已停止（命名数据卷保留）"
}

cmd_status() {
  validate_assets
  require_docker || exit $?
  GRAFANA_ADMIN_PASSWORD="$(compose_down_env)" \
    docker compose -f "$COMPOSE_FILE" ps
}

case "$ACTION" in
  dry-run)
    cmd_dry_run
    ;;
  up)
    cmd_up
    ;;
  down)
    cmd_down
    ;;
  status)
    cmd_status
    ;;
esac
