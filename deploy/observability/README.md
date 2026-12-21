# 可观测性部署资产（Prometheus / Grafana / Loki / OTLP）

本目录只提供**示例配置资产**，不自动安装/启动任何服务。所有服务建议仅监听本机或内网，
不要暴露到公网。主 `docker-compose.yaml` 与 API/worker systemd unit 已内置最小观测
环境默认值（见 §1），无需再手工改部署文件。

## 端口与组件

| 组件 | 默认端口 | 说明 |
|---|---|---|
| IPPBX API `/metrics` | `8003` | Prometheus 文本指标（`GET /metrics`） |
| Prometheus | `9090` | 抓取 API `/metrics`，加载 `prometheus.yml` |
| Grafana | `3000` | 导入 `grafana-dashboard.json`，选择 Prometheus datasource |
| Loki | `3100` | 本地文件系统单机存储（HTTP 3100 / gRPC 9096） |
| Promtail | `9080` | 读取 `data/logs/traces.jsonl` 与 `data/logs/app.log*` 推送到 Loki |
| OTLP/HTTP collector（可选） | `4318` | 仅当部署了外部 OTLP HTTP JSON collector 时使用；本仓库不内置 collector |

## 1. 启动应用侧指标

```bash
# 基础 Prometheus 抓取（默认 metrics_enabled=true / metrics_public=true）
# 若需收紧抓取权限，在 /etc/sysconfig/ippbx-test 或 compose 环境变量中设置：
IPPBX_METRICS_ENABLED=true
IPPBX_METRICS_PUBLIC=false   # 鉴权启用时 /metrics 需要 admin JWT
```

worker 的执行指标（`ippbx_execution_cases_total` / `ippbx_executions_total`）需要
**快照目录 + 共享卷**，API 在 `/metrics` 时合并未过期（TTL 120s）快照；worker 执行
追踪（`trace_span`）需要开启 tracing 并指向 Promtail 采集的 JSONL 路径。仓库默认值：

| 位置 | 默认环境变量 |
|---|---|
| systemd worker (`ippbx-test-worker.service`) | `IPPBX_METRICS_SNAPSHOT_DIR=/opt/AutoTestForIPPBX/data/metrics`、`IPPBX_TRACING_ENABLED=true`、`IPPBX_TRACE_LOG_PATH=/opt/AutoTestForIPPBX/data/logs/traces.jsonl` |
| systemd api (`ippbx-test-api.service`) | `IPPBX_METRICS_SNAPSHOT_DIR=/opt/AutoTestForIPPBX/data/metrics` |
| compose `worker` | 同上三项（容器内路径 `/opt/AutoTestForIPPBX/data/...`，挂载 `./data`） |
| compose `api` | 同上快照目录（容器内路径，与 `worker` 共享 `./data`） |

- 上述 `Environment=` 行写在 systemd unit 的 `EnvironmentFile=/etc/sysconfig/ippbx-test`
  之前，因此可在 `/etc/sysconfig/ippbx-test` 中追加同名变量覆盖（例如临时关闭
  `IPPBX_TRACING_ENABLED=false` 或改快照目录）；compose 可通过 shell 环境或 override
  文件覆盖 `api`/`worker` 的 `environment`。
- 修改 unit 默认值或 `/etc/sysconfig/ippbx-test` 后需重启宿主机 `ippbx-test-api` 与
  `ippbx-test-worker`（`scripts/deploy.sh` 会重启全部应用服务）；当前宿主机环境仍需
  由运维确认/追加对应变量后再重启。
- `data/logs` 与 `data/metrics` 无需手工预建：`tracing.py` 写 JSONL 前与
  `metrics.write_snapshot` 写快照前都会 `mkdir(parents=True, exist_ok=True)`；systemd
  `ReadWritePaths=/opt/AutoTestForIPPBX/data` 已允许服务在 `data` 下创建两目录。
- Promtail 路径对齐：`promtail-config.yml` 默认采集
  `/opt/AutoTestForIPPBX/data/logs/traces.jsonl` 与 `app.log*`，与上述
  `IPPBX_TRACE_LOG_PATH` 默认值一致；compose 部署把 `./data/logs` 挂载到 Promtail
  容器内同一路径。若覆盖了 `IPPBX_TRACE_LOG_PATH`，必须同步修改 Promtail 的
  `__path__`（或改回默认路径），否则 trace 不会被采集。
- 无凭据：以上变量均非敏感值，不包含 token/密码；OTLP 凭据（如
  `IPPBX_OTLP_HEADERS`）仍只通过环境变量/密钥管理注入，勿写入 unit、compose 或仓库。

## 2. Prometheus

```bash
docker run -d --name ippbx-prometheus --network host \
  -v "$PWD/deploy/observability/prometheus.yml:/etc/prometheus/prometheus.yml:ro" \
  prom/prometheus:v2.55.1 \
  --config.file=/etc/prometheus/prometheus.yml
```

- 默认抓取 `127.0.0.1:8003/metrics`（systemd 宿主机路径）。
- 如 Prometheus 跑在 compose 网络中，把 `prometheus.yml` 的 target 改为
  `api:8003`；如远端抓取，改为 API 宿主机内网 IP，并配合防火墙白名单。
- 抓取间隔 15s；无需为 OTLP 配置单独的 scrape job。

校验配置：

```bash
docker run --rm -v "$PWD/deploy/observability/prometheus.yml:/etc/prometheus/prometheus.yml:ro" \
  prom/prometheus:v2.55.1 --config.file=/etc/prometheus/prometheus.yml --syntax-only
```

## 3. Grafana

1. 启动 Grafana（`3000`），添加 Prometheus datasource（url 指向 Prometheus）。
2. Import `deploy/observability/grafana-dashboard.json`；面板使用模板变量
   `${DS_PROMETHEUS}`，导入时选择对应 Prometheus 数据源即可。
3. 面板包含：HTTP 请求速率、HTTP p95 延迟、5xx 错误率、在途请求、按状态统计的
   执行用例/批次、进程运行时长与 RSS（RSS 来自 `process_resident_memory_bytes`，
   需可选 process-exporter/node_exporter；未部署时该 target 显示 No data）。

## 4. Loki + Promtail

`loki-config.yml` 使用本地文件系统 + TSDB schema v13，保留 7 天（168h）；
`promtail-config.yml` 默认挂载路径为 `/opt/AutoTestForIPPBX/data/logs`：

```bash
docker run -d --name ippbx-loki -p 127.0.0.1:3100:3100 \
  -v /opt/AutoTestForIPPBX/deploy/observability/loki-config.yml:/etc/loki/local-config.yaml:ro \
  -v ippbx_loki_data:/loki \
  grafana/loki:3.2.1 -config.file=/etc/loki/local-config.yaml

docker run -d --name ippbx-promtail --network host \
  -v "$PWD/deploy/observability/promtail-config.yml:/etc/promtail/config.yml:ro" \
  -v /opt/AutoTestForIPPBX/data/logs:/opt/AutoTestForIPPBX/data/logs:ro \
  grafana/promtail:3.2.1 -config.file=/etc/promtail/config.yml
```

- trace 默认路径：`data/logs/traces.jsonl`（`IPPBX_TRACE_LOG_PATH` 为空时的
  `app/core/tracing.py` 默认值）；应用日志：`data/logs/app.log` 及轮转文件。
- compose 部署请把 `./data/logs` 挂载到 promtail 容器内同一路径，或修改
  `promtail-config.yml` 的 `__path__`。
- 若修改了 `IPPBX_TRACE_LOG_PATH`，需要同步修改 promtail 的 trace 路径。
- **trace JSON pipeline**：`ippbx-traces` job 的 `pipeline_stages` 先执行
  `json` 解析（`drop_malformed: false`），提取 `span_name`（源字段 `name`）、
  `span_status`（源字段 `status`）、`duration_ms`、`trace_id`、`span_id`、
  `error_message`；随后的 `labels` 阶段只把有界低基数字段 `span_name`
  （代码内有限 span，当前为 `test_case`/`test_suite`）与 `span_status`
  （`ok`/`error`）提升为 Loki 标签，原有静态标签 `job/service/log_type/filename`
  保持不变。`trace_id`/`span_id`/`error_message`/`attributes` 及耗时等无界或
  自由文本字段**不建标签**（避免 Loki 流基数爆炸），仍完整保留在原始 JSON 行中，
  查询时用 `| json` 解析。残缺/非 JSON 行（如写入中断的半个行）因
  `drop_malformed: false` 不会丢弃：Promtail 原样转发且不附加 `span_*` 标签。
  `ippbx-app-logs` 为纯文本日志，未加 JSON stage。
- LogQL 查询示例：

  ```logql
  # 直接按已提取的低基数标签筛选
  {job="ippbx", log_type="trace", span_name="test_case", span_status="error"}
  # 耗时/追踪 ID 等字段在查询侧解析原始 JSON 行
  {job="ippbx", log_type="trace"} | json | duration_ms > 1000
  {job="ippbx", log_type="trace"} | json | trace_id="0123456789abcdef0123456789abcdef"
  ```

  Promtail 配置语法校验（可选，需本地 Docker）：

  ```bash
  docker run --rm -v "$PWD/deploy/observability/promtail-config.yml:/etc/promtail/config.yml:ro" \
    grafana/promtail:3.2.1 -config.file=/etc/promtail/config.yml -check-syntax
  ```

## 5. OTLP 指标（可选）

`app/core/otlp_metrics.py` 是标准库实现的 OTLP/HTTP JSON 推送器，默认关闭。
在 API 进程（或独立进程）启动时显式调用：

```python
from app.core.otlp_metrics import start_otlp_metrics_exporter

start_otlp_metrics_exporter()  # 读取 IPPBX_OTLP_* 环境变量；幂等
```

环境变量（`IPPBX_OTLP_METRICS_ENABLED=true` 才会启动后台线程）：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `IPPBX_OTLP_METRICS_ENABLED` | `false` | 指标导出开关 |
| `IPPBX_OTLP_METRICS_ENDPOINT` | 空 | 完整 `.../v1/metrics` 或 base URL（自动补 `/v1/metrics`） |
| `IPPBX_OTLP_SERVICE_NAME` | `ippbx-api` | resource `service.name` |
| `IPPBX_OTLP_METRICS_INTERVAL` | `15` | 导出周期（秒） |
| `IPPBX_OTLP_EXPORT_TIMEOUT` | `3` | 单次 POST 超时（秒） |
| `IPPBX_OTLP_HEADERS` | 空 | JSON 对象或 `key=value,key2=value2`，仅随请求头发送 |
| `IPPBX_METRICS_SNAPSHOT_DIR` | 空 | 可选：合并 worker 指标快照目录 |

安全注意：

- 不要在配置文件/文档/提交中写真实 token；`IPPBX_OTLP_HEADERS` 的凭据只通过
  环境变量或密钥管理注入（示例用占位符 `Bearer <token>`）。
- 导出器统计（`otlp_metrics_stats()`）只记录 header 名称与脱敏 endpoint，
  不记录 header 值；payload 不含请求头。
- OTLP Logs 与 OTLP/gRPC（4317）导出为可选能力且默认关闭（见设计文档 §10/§11）；
  默认日志链路仍为 Promtail → Loki 采集。

## 6. Compose 一键栈（可选）

仓库提供独立 compose 栈（不改动主 `docker-compose.yaml`/systemd）：

```bash
bash scripts/observability_up.sh --dry-run            # 离线校验，不调用 docker
export GRAFANA_ADMIN_PASSWORD='<从密钥管理注入>'
bash scripts/observability_up.sh --up                 # host network 启动四组件
bash scripts/observability_up.sh --status
bash scripts/observability_up.sh --down               # 保留命名数据卷
```

- `GRAFANA_HTTP_PORT`（默认 `3000`）：宿主机 3000 被占用时可改用其他端口，
  compose 会同步调整 Grafana 监听与 healthcheck。
- `OBS_CONTAINER_PREFIX`（默认 `ippbx`）：容器名前缀，避免与已有同名容器冲突。
- 2026-12-16 真实本地 Docker 验证（Prometheus/Grafana/Loki/Promtail 健康检查、
  抓取目标、数据源、仪表盘、日志采集与清理）见
  `docs/design/observability-deployment.md` §9.5。

## 7. 文档与校验

详细架构、指标目录、trace schema、保留策略与限制见
`docs/design/observability-deployment.md`。离线校验命令：

```bash
venv/bin/python -m pytest tests/core/test_otlp_metrics.py tests/core/test_metrics.py \
  tests/scripts/test_observability_assets.py -q
venv/bin/python -m ruff check app/core/otlp_metrics.py tests/core/test_otlp_metrics.py \
  tests/scripts/test_observability_assets.py
./scripts/atip check
```
