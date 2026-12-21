# 可观测性部署设计（R-07 follow-up）

> 范围：离线可部署的指标/追踪/日志采集资产与标准库 OTLP 指标/日志导出器。
> 不新增第三方依赖、不自动安装服务；主 `docker-compose.yaml` 与 API/worker systemd
> unit 仅内置最小观测环境默认值（快照目录 / worker trace 开关与路径，见 §9.6）。
> 相关实现：`app/core/metrics.py`、`app/core/otlp_metrics.py`、`app/core/otlp_logs.py`、
> `app/core/tracing.py`、`app/api/metrics_api.py`；部署资产在 `deploy/observability/`。

## 1. 架构

```
                    ┌──────────────────────────────┐
                    │ IPPBX API 进程 (port 8003)   │
                    │  MetricsMiddleware           │
                    │  GET /metrics (Prometheus)   │
                    │  trace_span -> traces.jsonl  │
                    │  OtlpMetricsExporter(可选)   │
                    └───────┬───────────┬──────────┘
        scrape /metrics     │           │ POST /v1/metrics (OTLP/HTTP JSON, 4318 可选)
                            │           ▼
                    ┌───────▼─────┐  ┌────────────────┐
                    │ Prometheus  │  │ 外部 OTLP HTTP │
                    │   :9090     │  │ collector      │
                    └───────┬─────┘  └────────────────┘
                            │ query
                    ┌───────▼─────┐
                    │  Grafana    │◄── Loki datasource ──┐
                    │   :3000     │                      │
                    └─────────────┘                      │
                                             ┌───────────┴──────────┐
                    worker 快照 (*.json) ───► │ Loki :3100 (filesystem)│
                    data/metrics             └───────────▲──────────┘
                                                         │ push
                    data/logs/traces.jsonl ──► Promtail :9080
                    data/logs/app.log*      ──► Promtail
```

- 指标主链路：Prometheus 每 15s 抓取 API 的 `/metrics`；OTLP 导出为**可选**推送链路，
  两条链路均从同一进程内 `MetricsCollector` 读取数据。
- worker 执行指标：worker 通过 `write_snapshot` 原子写 `data/metrics/<service>-<pid>.json`
  （限流 + 终态写入，TTL 120s），API 的 `/metrics` 合并未过期快照中的
  `ippbx_execution_cases_total` / `ippbx_executions_total`；OTLP 导出器在配置
  `IPPBX_METRICS_SNAPSHOT_DIR` 时使用同一合并口径。
- 日志链路：`tracing.py` 写 JSONL span 到 `data/logs/traces.jsonl`，应用日志写
  `data/logs/app.log*`；Promtail 采集后推送到本机 Loki（本地文件系统存储）。
- OTLP 边界：默认实现 **OTLP/HTTP JSON traces、metrics 与 logs**（标准库 `urllib`）；
  OTLP Logs 通过可选 `OtlpLogsExporter` 推送到 collector 的 `/v1/logs`（见第 10 节）；
  另可选 **OTLP/gRPC (4317)** 导出（`IPPBX_OTLP_PROTOCOL=grpc`，见第 11 节），默认仍为 HTTP。

## 2. 指标目录与 OTLP 映射

`app/core/metrics.py` 采集器线程安全；HTTP 标签受控（方法归一化、路由模板、路由
标签上限 256 折叠为 `other`、兜底 `unmatched`）；`/metrics` 自身请求不计入。
`app/core/otlp_metrics.py` 通过 `MetricsCollector.export_state()` 读取结构化状态。

| 指标名 | Prometheus 类型 | OTLP 数据类型 | 标签 / 属性 | 说明 |
|---|---|---|---|---|
| `ippbx_app_info` | gauge（恒 1） | Gauge | `app`, `version` | 构建信息 |
| `ippbx_python_info` | gauge（恒 1） | Gauge | `version`, `implementation` | Python 运行时 |
| `ippbx_process_start_time_seconds` | gauge | Gauge | 无 | 进程启动 unix 秒 |
| `ippbx_process_uptime_seconds` | gauge | Gauge | 无 | 进程运行时长秒 |
| `ippbx_http_requests_in_flight` | gauge | Gauge | 无 | 当前在途 HTTP 请求 |
| `ippbx_http_requests_total` | counter | Sum（`isMonotonic=true`, temporality=1） | `method`, `route`, `status` | HTTP 请求数 |
| `ippbx_http_request_duration_seconds` | histogram | Histogram（temporality=1） | `method`, `route`；`explicitBounds` | HTTP 耗时 |
| `ippbx_execution_cases_total` | counter | Sum（`isMonotonic=true`, temporality=1） | `status`（passed/failed/error/skipped/inconclusive/timeout/other） | 执行用例数（可合并 worker） |
| `ippbx_executions_total` | counter | Sum（`isMonotonic=true`, temporality=1） | `status`（passed/failed/error/cancelled/paused/other） | 批次收敛数（可合并 worker） |

### OTLP JSON 细节

- 顶层：`resourceMetrics[0].resource.attributes=[{key:"service.name", value:{stringValue:...}}]`；
  `scopeMetrics[0].scope={name:"ippbx-metrics", version:"1.0.0"}`。
- **时间口径**：计数器/直方图采用 `aggregationTemporality=1`（CUMULATIVE，
  `AGGREGATION_TEMPORALITY_CUMULATIVE`），`startTimeUnixNano` 为进程启动时间，
  `timeUnixNano` 为本次导出时间；两者都是十进制整数字符串。Gauge 的时间点也
  带 `startTimeUnixNano`/`timeUnixNano` 字符串。
- **属性类型**：所有指标标签映射为 `{"key": "...", "value": {"stringValue": "..."}}`。
- **数值类型**：Sum 的计数写 `asInt` 字符串（int64）；Gauge 的整数（如 in_flight、
  app_info）写 `asInt` 字符串，秒数/浮点数写 `asDouble`；Histogram 的 `count`、
  `bucketCounts` 为字符串数组，`sum` 为 JSON number。
- **直方图桶**：`explicitBounds` 来自采集器桶边界（不含 +Inf）；OTLP
  `bucketCounts` 是**每桶非累计计数**（长度 = 桶边界数 + 1，末尾为 +Inf 溢出），
  由 Prometheus 累计桶差分得到。例：累计桶 `[1, 2]`、count=2 → `bucketCounts=["1","1","0"]`。
- 空计数器/直方图在无数据点时省略对应指标；进程 gauge 始终输出。

示例 payload（节选）：

```json
{
  "resourceMetrics": [{
    "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "ippbx-api"}}]},
    "scopeMetrics": [{
      "scope": {"name": "ippbx-metrics", "version": "1.0.0"},
      "metrics": [
        {
          "name": "ippbx_http_requests_in_flight",
          "unit": "1",
          "gauge": {"dataPoints": [{
            "attributes": [],
            "startTimeUnixNano": "1700000000000000000",
            "timeUnixNano": "1700000010500000000",
            "asInt": "1"
          }]}
        },
        {
          "name": "ippbx_http_requests_total",
          "unit": "1",
          "sum": {
            "dataPoints": [{
              "attributes": [
                {"key": "method", "value": {"stringValue": "GET"}},
                {"key": "route", "value": {"stringValue": "/api/device/list"}},
                {"key": "status", "value": {"stringValue": "200"}}
              ],
              "startTimeUnixNano": "1700000000000000000",
              "timeUnixNano": "1700000010500000000",
              "asInt": "2"
            }],
            "aggregationTemporality": 1,
            "isMonotonic": true
          }
        },
        {
          "name": "ippbx_http_request_duration_seconds",
          "unit": "s",
          "histogram": {
            "dataPoints": [{
              "attributes": [
                {"key": "method", "value": {"stringValue": "GET"}},
                {"key": "route", "value": {"stringValue": "/api/device/list"}}
              ],
              "startTimeUnixNano": "1700000000000000000",
              "timeUnixNano": "1700000010500000000",
              "count": "2",
              "sum": 0.55,
              "bucketCounts": ["1", "1", "0"],
              "explicitBounds": [0.1, 1.0]
            }],
            "aggregationTemporality": 1
          }
        }
      ]
    }]
  }]
}
```

### OTLP 配置与运行

| 环境变量 | 默认 | 说明 |
|---|---|---|
| `IPPBX_OTLP_METRICS_ENABLED` | `false` | 必须显式开启才启动后台 daemon 线程 |
| `IPPBX_OTLP_METRICS_ENDPOINT` | 空 | 完整 `.../v1/metrics` 或 base URL（自动补 `/v1/metrics`），仅 http/https |
| `IPPBX_OTLP_SERVICE_NAME` | `ippbx-api` | resource `service.name` |
| `IPPBX_OTLP_METRICS_INTERVAL` | `15` | 周期秒（下限 0.05、上限 86400） |
| `IPPBX_OTLP_EXPORT_TIMEOUT` | `3` | 单次请求超时秒 |
| `IPPBX_OTLP_HEADERS` | 空 | JSON 对象或 `key=value,key2=value2`；仅随 POST 头发送，不入日志/统计/payload |
| `IPPBX_METRICS_SNAPSHOT_DIR` | 空 | 可选 worker 快照目录；同 `/metrics` 合并口径 |

接口：`start_otlp_metrics_exporter(collector=None, ...)`（幂等；关闭/非法 endpoint
时返回 `None` 且不启线程）、`stop_otlp_metrics_exporter()`、`flush_otlp_metrics()`、
`otlp_metrics_stats()`、`configure_otlp_metrics()`、`reset_otlp_metrics()`。
失败安全：序列化/网络/HTTP 503/超时只更新错误统计并按 `log_rate_limit`（默认 30s）
限流记录 warning，不向业务路径抛异常；响应体读取有界。统计只含 header 名称与脱敏
endpoint（URL userinfo/查询串凭据脱敏）。

## 3. Trace schema

`app/core/tracing.py` 每条 span 一行 JSON，写入 `IPPBX_TRACE_LOG_PATH`（默认
`data/logs/traces.jsonl`）：

| 字段 | 说明 |
|---|---|
| `trace_id` / `span_id` / `parent_span_id` | 32/16 hex；嵌套 ASGI/任务通过 contextvars 继承父 span |
| `name` | 操作名（如 `test_case`、`test_suite`、`http_request`） |
| `service.name` | 服务名（`IPPBX_SERVICE_NAME` 或显式覆盖） |
| `start_time_unix_nano` / `end_time_unix_nano` / `duration_ms` | 纳秒时间戳与耗时 |
| `status` | `ok` / `error`（异常会记录脱敏 `error_message` 与属性） |
| `attributes` | 业务属性；密码/token/Authorization/URL 口令/JWT 等统一脱敏为 `***` |

Promtail 采集 `traces.jsonl` 时通过 JSON pipeline 只把有界字段 `name`→`span_name`
与 `status`→`span_status` 提升为 Loki 标签；`trace_id`/`span_id`/`error_message`/
`attributes` 等无界或自由文本字段不建标签，完整保留在原始 JSON 行中（查询侧
`| json` 或原始行过滤），详见 §4 与 §9.5.2。

OTLP traces 导出（`IPPBX_TRACING_ENABLED=true` + `IPPBX_OTLP_EXPORT_ENABLED=true` +
`IPPBX_OTLP_TRACES_ENDPOINT`，端点补 `/v1/traces`）在有界队列 + 后台线程中发送
`resourceSpans/scopeSpans`，失败不影响 JSONL 落盘。

## 4. 部署资产与 Dashboard

- `deploy/observability/prometheus.yml`：抓取 `127.0.0.1:8003/metrics`，15s 间隔，
  标签 `service=ippbx-api`、`component=api`；compose 内可改 `api:8003`。
- `deploy/observability/grafana-dashboard.json`：uid `ippbx-observability`，
  模板变量 `${DS_PROMETHEUS}`；7 个面板：
  1. HTTP Requests Rate：`sum(rate(ippbx_http_requests_total[...]))`
  2. HTTP Request Latency p95：`histogram_quantile(0.95, sum by (le) (rate(ippbx_http_request_duration_seconds_bucket[...])))`
  3. HTTP 5xx Error Rate：5xx 请求占比
  4. HTTP In-Flight Requests：`sum(ippbx_http_requests_in_flight)`
  5. Process Uptime / RSS：`ippbx_process_uptime_seconds` 与
     `process_resident_memory_bytes`（RSS 依赖可选 process-exporter/node_exporter）
  6. Execution Cases by Status：`sum by (status) (increase(ippbx_execution_cases_total[...]))`
  7. Executions by Status：`sum by (status) (increase(ippbx_executions_total[...]))`
- `deploy/observability/loki-config.yml`：单机 filesystem + TSDB v13，HTTP 3100，
  保留 7 天（`retention_period: 168h`），compactor 开启 retention；
  `server.http_listen_address`/`grpc_listen_address` 均为 `127.0.0.1`（loopback）。
- `deploy/observability/promtail-config.yml`：采集
  `/opt/AutoTestForIPPBX/data/logs/traces.jsonl`（JSONL span）和
  `/opt/AutoTestForIPPBX/data/logs/app.log*`，推送到 `http://127.0.0.1:3100`；
  `server.http_listen_address`/`grpc_listen_address` 均为 `127.0.0.1`。
  - `ippbx-traces` job 配置 `pipeline_stages`：`json` stage（`drop_malformed: false`）
    提取 `span_name`（源 `name`）、`span_status`（源 `status`）、`duration_ms`、
    `trace_id`、`span_id`、`error_message`；`labels` stage 仅把有界低基数字段
    `span_name`（代码内有限 span，当前 `test_case`/`test_suite`）与 `span_status`
    （`ok`/`error`）追加为 Loki 标签。`job/service/log_type/filename` 静态标签不变。
  - 基数与容错：`trace_id`/`span_id`/`parent_span_id`/`error_message`/`attributes`/
    耗时/时间戳等无界或自由文本字段**禁止建标签**，仍保留在原始 JSON 行中，查询时
    用 LogQL `| json` 解析（例如
    `{job="ippbx",log_type="trace",span_name="test_case",span_status="error"}` 或
    `{job="ippbx",log_type="trace"} | json | duration_ms > 1000`）。
    `drop_malformed: false` 确保残缺/非 JSON 行不会被丢弃：原样转发且只带静态标签。
  - `ippbx-app-logs`（纯文本 `app.log*`）不添加 JSON stage，避免误解析/丢日志。
- 使用说明见 `deploy/observability/README.md`。

## 5. 保留策略

- Prometheus：由启动参数/外部存储决定（默认本示例未设置 `retention` 参数，
  运维按磁盘容量设置 `--storage.tsdb.retention.time=15d` 等）。
- Loki：`limits_config.retention_period: 168h` + `compactor.retention_enabled: true`。
- 指标快照：worker 快照超过 120s 被 `/metrics` 与 OTLP 导出器忽略；目录清理由
  运维/后续 GC 负责。
- 应用日志轮转沿用现有部署（`data/logs/app.log` 及 `.1` 轮转）；Promtail
  `__path__: .../app.log*` 兼容轮转文件。

## 6. 安全与权限

- `IPPBX_METRICS_ENABLED=false` 时 `/metrics` 返回 404 且中间件停止记录。
- `IPPBX_METRICS_PUBLIC=true`（默认，与 `/health` 同级）允许无 token 抓取，标签
  不含凭据/用户输入/查询串；需要收紧时设置 `IPPBX_METRICS_PUBLIC=false`，鉴权
  启用下要求 admin JWT（401/403），Prometheus 侧需配置 bearer token 文件或
  内网受限访问。
- OTLP collector 凭据只通过 `IPPBX_OTLP_HEADERS` 环境变量/密钥管理注入（示例
  占位符 `Bearer <token>`），**不得**写入配置文件、文档、提交或日志。配置 repr、
  统计和失败日志都不输出 header 值；endpoint 中的 userinfo/query token 脱敏。
- 追踪属性与异常信息经 `sanitize_text`/`sanitize_attributes` 脱敏；JSONL 与 OTLP
  payload 不包含已识别的密码/token/Bearer/JWT。
- Grafana/Loki/Prometheus/Promtail 均绑定 `127.0.0.1`（loopback），不暴露公网；
  生产启用 Grafana 认证与只读数据源。

## 7. 限制与后续

- 进程内指标（HTTP 计数器/直方图/在途数、uptime）按 API 进程独立统计；多
  uvicorn worker 下 Prometheus 需加 `instance`/`pod` 标签聚合（当前单实例示例）。
  `in_flight` 为单进程瞬时值，跨实例求和只表示近似总在途。
- worker 执行指标依赖共享快照目录；snapshot TTL 120s，worker 退出/长时间不写
  快照后其贡献会消失（按当前瞬时累计口径，非持久化事件流）。
- OTLP metrics 为拉模式之外的推送补充分支，历史累积在进程重启后归零；未实现
  delta temporality、exemplars 与 collector 内置部署；OTLP/gRPC (4317) 已通过第 11
  节的可选协议开关支持；OTLP Logs 已通过第 10 节的可选导出器支持（默认关闭、需显式
  接入，不替代 Promtail → Loki 文件采集）。
- RSS 面板依赖外部 process-exporter/node_exporter 提供
  `process_resident_memory_bytes`；本仓库 `/metrics` 当前不导出 RSS。
- Promtail trace JSON pipeline 只把 `span_name`/`span_status` 提升为 Loki 标签，
  `span_name` 的流基数取决于代码中 span 名称集合（当前 `test_case`/`test_suite`），
  不得将用户输入/用例 ID 等动态值作为 span 名称；`duration_ms`/`trace_id`/
  `error_message` 等仍通过原始 JSON 行 + 查询侧 `| json` 使用；残缺非 JSON 行会被
  保留（只带静态标签）。
- `IPPBX_OTLP_METRICS_ENABLED` 仅配置环境变量不会自动挂载到 `app/main.py` 启动
  流程（本轮不改 `app/main.py`）；需由启动入口或运维脚本显式调用
  `start_otlp_metrics_exporter()`。OTLP traces 已在 tracing 内部按需自动创建导出器。

## 8. 验证命令

```bash
venv/bin/python -m pytest tests/core/test_otlp_metrics.py tests/core/test_metrics.py \
  tests/scripts/test_observability_assets.py -q
venv/bin/python -m ruff check app/core/otlp_metrics.py tests/core/test_otlp_metrics.py \
  tests/scripts/test_observability_assets.py
./scripts/atip check
```

离线测试使用本地 `http.server` 捕获 POST 并校验 OTLP JSON schema，不访问网络；
不依赖 Docker/系统服务。部署资产校验（YAML/JSON 解析、抓取目标/端口/路径、
dashboard 表达式、promtail 路径与 trace 默认路径一致性、文档环境变量与无敏感值）。

## 9. 可观测性容器栈部署（Prometheus / Grafana / Loki / Promtail）

`deploy/observability/docker-compose.observability.yml` 提供**独立**的观测栈，不改动
主 `docker-compose.yaml`；`scripts/observability_up.sh` 是唯一入口，默认 `--dry-run`
只做离线校验并打印计划命令，**不调用 docker、不拉镜像、不启动服务**。

### 9.1 快速开始

```bash
# 1) 离线校验 + 预览（无需密码/网络/Docker 守护进程）
bash scripts/observability_up.sh --dry-run

# 2) 启动（必须显式提供 Grafana admin 密码；从密钥管理/环境注入，勿写入仓库）
export GRAFANA_ADMIN_PASSWORD='<从密钥管理注入>'
bash scripts/observability_up.sh --up

# 3) 查看状态 / 停止（down 保留命名数据卷）
bash scripts/observability_up.sh --status
bash scripts/observability_up.sh --down
```

环境变量与退出码：

- `GRAFANA_ADMIN_PASSWORD`：必填，compose 使用 `${GRAFANA_ADMIN_PASSWORD:?...}`
  强制校验，仓库/文档中不含明文值；`GRAFANA_ADMIN_USER` 可选（默认 `admin`）。
- `GRAFANA_HTTP_PORT`：可选（默认 `3000`）；宿主机 3000 被占用时改用其他端口，
  compose 同时调整 Grafana 监听端口与 healthcheck，脚本校验端口为 1-65535 整数。
- `OBS_CONTAINER_PREFIX`：可选（默认 `ippbx`）；容器名变为
  `${OBS_CONTAINER_PREFIX}-{prometheus,grafana,loki,promtail}`，避免与已有同名容器冲突。
- 脚本 `--dry-run` 在变量未设置时仅提示 warning 并仍以 0 退出；`--up` 未设置时以 2
  退出且不调用 docker；未知参数以 2 退出；资产校验失败以 4 退出；docker/compose
  缺失以 2（blocked）退出。

### 9.2 栈设计与网络

| 服务 | 镜像（固定 tag） | 宿主端口 / 访问地址 | 挂载 / 配置 | 说明 |
|---|---|---|---|---|
| prometheus | `prom/prometheus:v2.55.1` | `http://127.0.0.1:9090` | `prometheus.yml:/etc/prometheus/prometheus.yml:ro`、卷 `prometheus_data:/prometheus` | 抓取 `127.0.0.1:8003/metrics`，保留 15d，`--web.listen-address=127.0.0.1:9090` |
| grafana | `grafana/grafana:11.2.2` | `http://127.0.0.1:3000`（可用 `GRAFANA_HTTP_PORT` 覆盖） | datasource provisioning、`dashboards.yml`、`grafana-dashboard.json:/var/lib/grafana/dashboards/ippbx-dashboard.json:ro`、卷 `grafana_data:/var/lib/grafana` | `depends_on: prometheus`；数据源自动指向 `127.0.0.1:9090` 与 `127.0.0.1:3100`；admin 密码仅由环境变量注入 |
| loki | `grafana/loki:3.2.1` | `http://127.0.0.1:3100`（gRPC 9096） | `loki-config.yml:/etc/loki/local-config.yaml:ro`、卷 `loki_data:/loki` | 本地文件系统 + TSDB v13，7 天保留（168h） |
| promtail | `grafana/promtail:3.2.1` | `http://127.0.0.1:9080` | `promtail-config.yml:/etc/promtail/config.yml:ro`、`/opt/AutoTestForIPPBX/data/logs:/opt/AutoTestForIPPBX/data/logs:ro` | `depends_on: loki`；采集 `data/logs/traces.jsonl` 与 `data/logs/app.log*` 推送到 `127.0.0.1:3100`；trace job 经 JSON pipeline 提取 `span_name`/`span_status` 低基数标签（其余字段保留原始行） |

- **网络**：栈内 4 个服务统一使用 `network_mode: host`（host network），因此无需端口映射，
  且直接复用现有资产中的 `127.0.0.1` 目标：Prometheus → API `127.0.0.1:8003`、Promtail →
  Loki `127.0.0.1:3100`、Grafana datasource → `127.0.0.1:9090` / `127.0.0.1:3100`。
  该方案适用于 Linux 宿主机；host network 下四个服务均绑定 `127.0.0.1`：
  Prometheus 使用 `--web.listen-address=127.0.0.1:9090`、Grafana 使用
  `GF_SERVER_HTTP_ADDR=127.0.0.1`、Loki/Promtail 在配置中设置
  `http_listen_address: 127.0.0.1` 与 `grpc_listen_address: 127.0.0.1`（gRPC 9096/0）。
  仍建议通过防火墙/反向代理限制访问，切勿暴露公网。
- **Grafana provisioning**：
  - `deploy/observability/grafana/provisioning/datasources/prometheus.yml`：`apiVersion: 1`，
    Prometheus datasource `name=Prometheus`、`uid=prometheus`、`type=prometheus`、
    `access=proxy`、`url: http://127.0.0.1:9090`、`isDefault: true`，并附带 Loki datasource
    `uid=loki`（`url: http://127.0.0.1:3100`）便于日志查询。
  - `deploy/observability/grafana/provisioning/dashboards/dashboards.yml`：`apiVersion: 1`，
    provider `path: /var/lib/grafana/dashboards`；compose 将现有 `grafana-dashboard.json`
    以只读方式挂载为该目录下的 `ippbx-dashboard.json`（不复制/不改动原 dashboard，避免
    双份漂移；仓库内 `provisioning/dashboards/ippbx-dashboard.json` 仅为指向原文件的符号链接）。
- **数据目录/卷**：Prometheus 数据在命名卷 `prometheus_data`；Grafana 在 `grafana_data`；
  Loki 在 `loki_data`（`/loki/chunks`、`/loki/rules`、`/loki/retention`）；Promtail 只读挂载
  宿主机日志目录 `/opt/AutoTestForIPPBX/data/logs`（trace 默认 `data/logs/traces.jsonl`、
  应用日志 `data/logs/app.log*`）。worker 执行指标快照目录为 `data/metrics`
  （`IPPBX_METRICS_SNAPSHOT_DIR`），需由 API/worker 共享且不被容器覆盖。
- **健康检查**：四个服务均配置 HTTP healthcheck（Prometheus `/-/healthy`、Grafana
  `/api/health`、Loki `/ready`、Promtail `/ready`），仅用于容器内自检。

### 9.3 安全配置（metrics 鉴权 + OTLP）

- 默认 `IPPBX_METRICS_ENABLED=true`、`IPPBX_METRICS_PUBLIC=true` 时 `/metrics` 无 token
  可抓取（同 `/health` 级别）；生产/共享环境应设置：

```text
IPPBX_METRICS_ENABLED=true
IPPBX_METRICS_PUBLIC=false
```

  此时鉴权启用下 `/metrics` 需要 admin JWT（401/403）。Prometheus 侧需在抓取 job 配置
  bearer token 文件（示例字段，token 值只放宿主机受限文件，不提交仓库）：

```yaml
# 在 prometheus.yml 的 ippbx-api job 中增加（示例）；token 文件通过只读卷/密钥管理注入
authorization:
  type: "Bearer"
  credentials_file: /etc/prometheus/metrics_token
```

  不要将 token 明文写入 `prometheus.yml`、compose、文档或日志；也可通过内网访问控制
  限制 API `8003` 仅本机/观测主机可达。Grafana 已关闭匿名访问与注册，admin 密码只通过
  `GRAFANA_ADMIN_PASSWORD` 环境变量注入（仓库内仅占位符/变量引用）。
- OTLP 推送链路仍为可选，配置入口与第 2 节一致：`IPPBX_OTLP_METRICS_ENABLED`、
  `IPPBX_OTLP_METRICS_ENDPOINT`、`IPPBX_OTLP_SERVICE_NAME`、`IPPBX_OTLP_METRICS_INTERVAL`、
  `IPPBX_OTLP_EXPORT_TIMEOUT`、`IPPBX_OTLP_HEADERS`（凭据只走环境变量/密钥管理）；
  traces 导出使用 `IPPBX_TRACING_ENABLED=true` + `IPPBX_OTLP_EXPORT_ENABLED=true` +
  `IPPBX_OTLP_TRACES_ENDPOINT`；logs 导出使用 `IPPBX_OTLP_LOGS_ENABLED=true` +
  `IPPBX_OTLP_LOGS_ENDPOINT`（默认均为 OTLP/HTTP JSON，见第 10 节；可设
  `IPPBX_OTLP_PROTOCOL=grpc` 或 `IPPBX_OTLP_GRPC_ENDPOINT` 改用 gRPC 4317，见第 11 节）。
- API/worker 的 systemd unit 与 compose 已默认设置
  `IPPBX_METRICS_SNAPSHOT_DIR=/opt/AutoTestForIPPBX/data/metrics`，使 `/metrics` 合并
  worker 执行指标快照；worker 还默认开启 tracing 写 `data/logs/traces.jsonl`（见 §9.6）。
  可在 `/etc/sysconfig/ippbx-test` 或 compose 环境变量中覆盖，变更后需重启 API/worker；
  Loki 保留期仍为 168h。

### 9.4 离线校验与边界

```bash
bash -n scripts/observability_up.sh
bash scripts/observability_up.sh --dry-run
venv/bin/python -m pytest tests/scripts/test_observability_assets.py -q
venv/bin/python -m ruff check tests/scripts/test_observability_assets.py
GRAFANA_ADMIN_PASSWORD='<local-compose-config-check-only>' \
  docker compose -f deploy/observability/docker-compose.observability.yml config -q
./scripts/atip check
```

- 测试与 `--dry-run` **只做离线资产/脚本校验，不启动真实 Prometheus/Grafana/Loki/Promtail、
  不调用 docker、不访问网络**；上面的 `GRAFANA_ADMIN_PASSWORD` 占位符仅用于本地 compose
  插值语法校验，不是真实密码。
- 容器镜像 tag 为固定版本（`prom/prometheus:v2.55.1`、`grafana/grafana:11.2.2`、
  `grafana/loki:3.2.1`、`grafana/promtail:3.2.1`），已在本机 Docker 真实拉取并验证可运行，
  见 §9.5；离线环境（CI/测试）仍不拉取镜像、不启动容器。

### 9.5 真实部署验证记录（2026-12-16，R-07）

在 181 宿主机使用本地 Docker 对 `docker-compose.observability.yml` 做真实启动/观测/清理验证
（未修改主 compose/systemd，未重启或触碰 SipManager/soak 等宿主服务）：

- **前置检查**：`ss -ltnp` 显示 `127.0.0.1:3000` 被既有 nginx 占用（未触碰），
  `9090/3100/9080` 空闲；另有既有已停止容器 `ippbx-loki`（非本栈）导致默认容器名冲突。
  因此按需使用 `GRAFANA_HTTP_PORT=13000 OBS_CONTAINER_PREFIX=ippbx-r07` 启动，
  默认配置仍为 `3000` / `ippbx`。`scripts/observability_up.sh --dry-run` 离线校验通过，
  `docker compose config -q` 退出 0。
- **启动健康**：四个镜像按固定 tag 拉取成功；四个容器约 50s 内全部进入 healthy：
  Prometheus `GET /-/healthy` → 200；Grafana `GET /api/health`（127.0.0.1:13000）→ 200
  `{"database":"ok","version":"11.2.2"}`；Loki `GET /ready` → 200 `ready`；
  Promtail `GET /ready` → 200 `Ready`。
- **Prometheus 抓取**：`/api/v1/targets` 中 `job=ippbx-api`、`instance=127.0.0.1:8003`、
  `scrapeUrl=http://127.0.0.1:8003/metrics`、`health=up`、`lastError=""`；即时查询
  `up{job="ippbx-api"}=1`、`ippbx_app_info=1{version="2.0.0"}`，且可见
  `ippbx_http_requests_total` 实际请求序列；retention 15d。
- **Grafana provisioning**：使用 admin 基本认证访问 `/api/datasources`，返回
  Prometheus `uid=prometheus`（`isDefault=true`、`url=http://127.0.0.1:9090`、`readOnly=true`）
  与 Loki `uid=loki`（`url=http://127.0.0.1:3100`、`readOnly=true`）；两者
  `/api/datasources/uid/<uid>/health` 均 200 `status=OK`。`/api/dashboards/uid/ippbx-observability`
  → 200，`title=IPPBX AutoTest Platform — Observability`、`folder=IPPBX`、`panels=7`、
  `provisioned=true`；`/api/search` 可见该 uid。
- **Loki / Promtail**：Loki `/loki/api/v1/labels` 返回
  `filename/job/log_type/service/service_name`；`job=ippbx`、`log_type=app`；
  `/loki/api/v1/series` 列出 `app.log`、`app.log.1`、`app.log.2`、`app.log.3` 四个宿主机日志流；
  `query_range` 返回真实应用日志条目（未额外修改/写入仓库日志）。Promtail
  容器内 `/tmp/positions.yaml` 已推进到 `app.log: 838693` 等偏移；Promtail 日志无 error。
  `data/logs/traces.jsonl` 当时不存在（未启用 trace 写入），因此未产生 trace 流，属预期。
- **容器日志**：Prometheus、Promtail 无 error/fatal/panic；Loki 有一次启动期瞬时
  `level=error ... "error getting ingester clients" err="empty ring"`，随后 `/ready` 200 且读写正常；
  Grafana 有两条 `pluginId=xychart ... already registered` 的 error 级别日志，服务健康、
  数据源/仪表盘正常（镜像内置插件重复注册，本栈未使用 xychart）。
- **清理**：`OBS_CONTAINER_PREFIX=ippbx-r07 GRAFANA_HTTP_PORT=13000 scripts/observability_up.sh --down`
  退出 0，四容器全部移除（保留 3 个命名卷）；随后
  `docker compose ... down -v --remove-orphans` 移除 3 个卷；无本栈网络残留，
  `9090/13000/3100/9080` 无监听，既有 `ippbx-loki` 停止容器未触碰；临时随机
  `GRAFANA_ADMIN_PASSWORD` 仅在 shell/临时文件（权限 600）使用并已删除，未写入仓库、
  日志或证据；本次拉取的镜像已清理。
- **发现并修复的问题**：仅需增强配置健壮性——① Grafana 端口改为
  `GRAFANA_HTTP_PORT` 可覆盖（同时影响 `GF_SERVER_HTTP_PORT`、healthcheck 与脚本输出），
  解决宿主机 3000 被占用；② 容器名改为 `OBS_CONTAINER_PREFIX` 可覆盖，解决与既有容器
  同名冲突。Prometheus/Loki/Promtail/Grafana provisioning 与 dashboard 原配置无需修改。
- **残留风险**：`9090/3100/9080` 尚不可通过环境变量改端口（被占用时需手工 override/改端口）；
  Loki/Promtail 在 host network 下原先绑定所有网卡且无鉴权，已在配置中加固为仅绑定
  `127.0.0.1`（`http_listen_address`/`grpc_listen_address`），但 Loki 仍无鉴权，
  需继续用防火墙/反向代理限制；traces 链路（需 `data/logs/traces.jsonl`）与 worker
  指标快照目录未在本轮真实验证中覆盖；Grafana/Loki 上述启动日志噪声不影响功能但会出现在
  容器日志中。

### 9.5.1 残留复核：loopback 绑定 + traces.jsonl → Loki + worker 快照（2026-12-16 第二轮）

在上一轮基础上，对加固后的 `127.0.0.1` 绑定配置做真实容器复测，并补齐 traces 与 worker
指标快照链路（未改主 compose/systemd，未重启或触碰宿主机 API/worker/SipManager/soak）：

- **前置与启动**：`ss -ltnp` 复核 `3000` 仍为既有 nginx、`9090/3100/9080/9096` 空闲
  （`9100` 为既有无关进程，本栈不使用）；以 `GRAFANA_HTTP_PORT=13000`、
  `OBS_CONTAINER_PREFIX=ippbx-r07b` 和临时随机 `GRAFANA_ADMIN_PASSWORD` 执行
  `scripts/observability_up.sh --up`，四个镜像重新拉取成功、四个容器约 50s 内全部
  `healthy`。`--dry-run` 资产校验通过、`docker compose config -q` 退出 0。
- **HTTP 健康**：Prometheus `/-/healthy` 200；Grafana `127.0.0.1:13000/api/health` 200
  `{"database":"ok","version":"11.2.2"}`；Loki `/ready` 200 `ready`；Promtail `/ready`
  200 `Ready`。
- **Prometheus 抓取/查询**：`/api/v1/targets?state=active` 中 `job=ippbx-api`、
  `scrapeUrl=http://127.0.0.1:8003/metrics`、`health=up`、`lastError=""`；即时查询
  `up{job="ippbx-api"}=1`、`ippbx_app_info{version="2.0.0"}=1`；对宿主机 `/health` 发起
  一次真实请求并等待抓取后，`ippbx_http_requests_total{method="GET",route="/health",status="200"}=2`
  可查询（抓取前该 counter 无样本、查询为空属正常）。
- **Grafana**：`/api/datasources` 返回 `prometheus`（`isDefault=true`、`readOnly=true`、
  `url=http://127.0.0.1:9090`）与 `loki`（`url=http://127.0.0.1:3100`、`readOnly=true`）；
  两个 `/api/datasources/uid/<uid>/health` 均 200 `status=OK`；
  `/api/dashboards/uid/ippbx-observability` 200，`folder=IPPBX`、`panels=7`、
  `provisioned=true`。
- **trace 真实链路**：验证前 `data/logs/traces.jsonl` 不存在；用
  `app.core.tracing.configure_tracing(enabled=True, log_path="/opt/AutoTestForIPPBX/data/logs/traces.jsonl", service_name="ippbx-api")`
  + `with trace_span("r07-real-verify", {"check": "traces"}): pass` 子进程真实写入 1 行
  301 字节 JSONL（`trace_id`/`span_id`/`name=r07-real-verify`/`status=ok`）。Promtail 采集后
  Loki `/loki/api/v1/labels` 含 `filename/job/log_type/service/service_name`；
  `/loki/api/v1/series` 出现 `log_type=trace`、`filename=/opt/AutoTestForIPPBX/data/logs/traces.jsonl`；
  `query_range{job="ippbx",log_type="trace"}` 返回 1 条流/1 条日志，内容为完整 trace JSON
  （含 `r07-real-verify`/`check=traces`），容器内 `/tmp/positions.yaml` 推进到
  `traces.jsonl: "301"`；Promtail 无 error（仅启动 `enable watchConfig` warning）。
  Promtail 当前原样转发 JSONL 行，未配置 JSON 解析阶段，字段筛选需在查询侧/后续 pipeline 处理
  （该残留已在 §9.5.2 中为 `ippbx-traces` 补齐 JSON pipeline，本节为当轮验证记录）。
- **worker 指标快照端到端**：设置 `IPPBX_METRICS_SNAPSHOT_DIR=data/metrics-verify` 的临时子进程
  通过真实 `app.workers.test_tasks._write_metrics_snapshot(force=True)` 原子写出
  `worker-<pid>.json`（`schema=1`、`service="worker"`，`execution_cases{passed:2,failed:1}`、
  `executions{passed:1}`），`load_snapshots` 读取 1 份；随后以同一环境变量启动临时
  uvicorn（挂载真实 `app.api.metrics_api.router`，端口 `18099`，非宿主机服务），
  `GET /metrics` 实际输出 `ippbx_execution_cases_total{status="failed"} 1`、
  `ippbx_execution_cases_total{status="passed"} 2`、`ippbx_executions_total{status="passed"} 1`，
  证明快照 schema、读取与 `/metrics` 合并链路可用。宿主机现有 API 进程未设置
  `IPPBX_METRICS_SNAPSHOT_DIR`，故其 `/metrics` 仍不输出 worker 维度（部署时需同时为 API/worker
  注入该环境变量并重启，本轮按约束未改宿主机服务/环境）。
- **loopback 绑定实证**：运行期 `ss -ltnp` 仅见 `127.0.0.1:3100`（loki）、
  `127.0.0.1:9096`（loki gRPC）、`127.0.0.1:9090`（prometheus）、`127.0.0.1:9080`
  （promtail）、`127.0.0.1:13000`（grafana）；`0.0.0.0`/`[::]` 上上述端口均无监听。
- **日志噪声**：Loki 启动期仍有 1 条 `error getting ingester clients ... empty ring`，
  Grafana 仍有 `xychart already registered` 两条 error 级日志，均不影响健康检查与功能；
  Prometheus/Promtail 无 error。
- **清理**：`scripts/observability_up.sh --down` + `docker compose ... down -v --remove-orphans`
  移除 4 容器与 3 命名卷；`docker rmi` 清理本轮拉取的 4 个镜像；删除临时 `traces.jsonl`、
  `data/metrics-verify/`、临时 uvicorn 脚本/输出与随机密码文件；复核无 `ippbx-r07b` 容器、
  无 `ippbx-observability` 卷、无相关镜像、`9090/13000/3100/9080/9096` 无监听，既有 nginx
  未触碰，仓库无凭据落地。
- **本轮结论**：上一轮新增的 `127.0.0.1` 绑定配置真实生效，无需再改配置；traces.jsonl 到
  Loki 采集链路与 worker 快照合并逻辑经真实组件/临时 API 验证通过。残留：宿主机 API/worker
  运行期未启用快照目录/trace 写入（需部署配置变更并重启）；Promtail trace job 当轮未做
  JSON 解析（已由 §9.5.2 补齐）；Loki 仍无鉴权，仅依赖 loopback + 防火墙边界。

### 9.5.2 残留回填：Promtail traces JSON pipeline（2026-12-16）

针对 §9.5.1 的“Promtail 未做 JSON 解析”残留，仅修改
`deploy/observability/promtail-config.yml`（`ippbx-traces` job）及对应测试/文档；
未触碰主 compose/systemd、应用代码/SipManager/soak，未重启宿主机服务：

- **配置变更**：`ippbx-traces` 新增 `pipeline_stages`：
  1. `json` stage，`drop_malformed: false`，提取 `span_name<-name`、
     `span_status<-status`、`duration_ms`、`trace_id`、`span_id`、`error_message`；
  2. `labels` stage 只提升 `span_name`、`span_status`（低基数/有界），静态标签
     `job=ippbx`/`service=ippbx-api`/`log_type=trace` 与 `filename` 不变。
     `trace_id`/`span_id`/`error_message`/`attributes`/耗时等字段不建标签；
     原始 JSON 行保持不变，查询侧可用 `| json` 或标签过滤。`ippbx-app-logs` 未加
     JSON stage。
- **真实 Promtail 验证**：使用本地 Docker `grafana/promtail:3.2.1`：
  - 对仓库生产配置执行 `-config.file=/etc/promtail/config.yml -check-syntax`
    → `Valid config file! No syntax issues found`（退出 0）。
  - 使用相同 pipeline_stages 的临时配置 + 临时样本文件（3 行：`test_suite/ok`、
    `test_case/error`、一行截断的非 JSON `not-json-partial-line`）执行 `-dry-run`：
    两条 JSON 行输出标签分别含 `span_name="test_suite", span_status="ok"` 与
    `span_name="test_case", span_status="error"` 且静态标签完整；第三条残缺行未被
    丢弃，原样输出且仅有静态标签 `job/log_type/service/filename`（无 `span_*` 标签）。
- **离线测试**：`tests/scripts/test_observability_assets.py` 新增配置级断言，校验
  trace job 存在且唯一 `json`+`labels` stage、顺序正确、`drop_malformed is False`、
  必需提取字段映射、标签仅 `span_name`/`span_status` 且来自提取字段、所有 job 的
  标签/静态标签不含 `trace_id`/`span_id`/`error_message`/`attributes` 等无界字段，
  以及 `ippbx-app-logs` 无 `pipeline_stages`。
- **已知边界/基数风险**：`span_name` 标签的流基数取决于代码中 span 名称集合
  （当前仅 `test_case`/`test_suite` 两个），不得把用户输入、用例 ID 等动态值作为
  `trace_span` 名称；若未来新增大量 span 名称需评估标签基数或改为查询侧字段。
  Promtail 的 json 提取字段除被 labels 引用外不会单独入 Loki，`duration_ms`/
  `trace_id` 等仍通过原始 JSON 行 + LogQL `| json` 查询；非 JSON 行会被保留但无
  `span_*` 标签，可能出现在宽泛的 `log_type="trace"` 流中。Loki 仍无鉴权，依赖
  loopback/防火墙边界。

### 9.6 应用侧部署默认值（R-07 最终接线）

为避免“仓库资产已就绪但运行时未接线”，systemd unit 与 compose 现默认注入以下非敏感
环境变量（不改动 `app/**`）：

| 部署目标 | 默认环境变量 |
|---|---|
| `scripts/systemd/ippbx-test-worker.service` | `IPPBX_METRICS_SNAPSHOT_DIR=/opt/AutoTestForIPPBX/data/metrics`、`IPPBX_TRACING_ENABLED=true`、`IPPBX_TRACE_LOG_PATH=/opt/AutoTestForIPPBX/data/logs/traces.jsonl` |
| `scripts/systemd/ippbx-test-api.service` | `IPPBX_METRICS_SNAPSHOT_DIR=/opt/AutoTestForIPPBX/data/metrics` |
| `docker-compose.yaml` `worker.environment` | 同上三项（容器内路径 `/opt/AutoTestForIPPBX/data/...`，通过 `./data` 挂载共享） |
| `docker-compose.yaml` `api.environment` | 同上快照目录（与 `worker` 共享 `./data`） |

- **覆盖优先级**：systemd 的 `Environment=` 行位于 `EnvironmentFile=/etc/sysconfig/ippbx-test`
  之前，因此 `/etc/sysconfig/ippbx-test` 中同名变量可覆盖（例如设置
  `IPPBX_TRACING_ENABLED=false` 关闭 worker trace 写入或改快照目录）；compose 通过 shell
  环境或 override 文件覆盖。`scheduler`/`sip`/`pbx-log-receiver`/`migrate` 不注入这些变量，
  避免误开 worker trace 或把无关进程写入快照目录。
- **目录创建与权限**：`app/core/tracing.py` 写 JSONL 前、`app/core/metrics.py`
  `write_snapshot` 写快照前均执行 `mkdir(parents=True, exist_ok=True)`，不依赖预建
  `data/logs`/`data/metrics`；systemd 已有 `ReadWritePaths=/opt/AutoTestForIPPBX/data`
  允许在 `data` 下创建两目录。
- **Promtail 路径对齐**：默认 `IPPBX_TRACE_LOG_PATH` 与
  `deploy/observability/promtail-config.yml` 的 trace `__path__`
  （`/opt/AutoTestForIPPBX/data/logs/traces.jsonl`）一致；compose 部署应将 `./data/logs`
  挂载到 Promtail 容器内同一路径。若运维改了 trace 路径，必须同步改 Promtail
  `__path__`，否则 trace 无日志流。Promtail 只读取日志目录，不需要快照目录。
- **无密钥**：以上默认值不含任何凭据；OTLP/collector 的 token 等仍只通过环境变量或
  密钥管理注入，不写入 unit/compose/文档/仓库。
- **生效条件（宿主机）**：仓库默认值落地后，宿主机还需在 `/etc/sysconfig/ippbx-test`
  追加对应变量（或依赖 unit 默认值）并重启 `ippbx-test-api` / `ippbx-test-worker`
  （`scripts/deploy.sh` 会安装并重启全部服务）。未重启前运行中的进程不会获得新默认值；
  `tests/scripts/test_deploy_manifest.py` 离线断言 systemd/compose 默认值对齐、
  可被 `EnvironmentFile` 覆盖以及非观测服务未误注入。

## 10. OTLP Logs 导出（app/core/otlp_logs.py）

`app/core/otlp_logs.py` 提供标准库实现的 **OTLP/HTTP JSON logs** 导出器
（无第三方依赖；gRPC 由第 11 节可选协议支持）。与 traces/metrics 一致，默认关闭：仅配置
endpoint 不会自动启用，必须显式设置 `IPPBX_OTLP_LOGS_ENABLED=true` 或调用
`start_otlp_logs_exporter()`；关闭/endpoint 非法时不创建后台线程、不发任何请求。

### 10.1 配置（环境变量）

| 环境变量 | 默认 | 说明 |
|---|---|---|
| `IPPBX_OTLP_LOGS_ENABLED` | `false` | 必须显式开启才启动后台 daemon 导出线程 |
| `IPPBX_OTLP_LOGS_ENDPOINT` | 空 | 完整 `.../v1/logs` 或 base URL（自动补 `/v1/logs`），仅 http/https |
| `IPPBX_OTLP_SERVICE_NAME` | `ippbx-api` | `resource.attributes` 中的 `service.name` |
| `IPPBX_OTLP_EXPORT_TIMEOUT` | `3` | 单次 POST 超时秒（下限 0.05、上限 120） |
| `IPPBX_OTLP_HEADERS` | 空 | JSON 对象或 `key=value,key2=value2`；仅随 POST 头发送，不入日志/统计/payload |
| `IPPBX_OTLP_LOGS_QUEUE_SIZE` | `1024` | 有界队列容量；满时丢弃最旧记录并计入 `dropped` |
| `IPPBX_OTLP_LOGS_LEVEL` | 空 | 可选最低级别（`TRACE`/`DEBUG`/`INFO`/`WARN`/`ERROR`/`FATAL` 或 1/5/9/13/17/21）；低于阈值被过滤并计入 `filtered` |

Python API：`emit_log(level, message, attributes=None, trace_id=None, span_id=None)`、
`OtlpLogsExporter`、`start_otlp_logs_exporter()`、`stop_otlp_logs_exporter()`、
`flush_otlp_logs()`、`otlp_logs_stats()`、`configure_otlp_logs()`、
`reset_otlp_logs()`，以及可选 `OtlpLogHandler`（`logging.Handler` 适配器，转换
`LogRecord` 并跳过导出器自身 logger 以防递归；**不会自动全局安装**，需显式
`logging.getLogger(...).addHandler(OtlpLogHandler())`）。

```bash
# 环境变量示例（collector 地址与 header 占位符由部署环境注入）
export IPPBX_OTLP_LOGS_ENABLED=true
export IPPBX_OTLP_LOGS_ENDPOINT=http://127.0.0.1:4318
export IPPBX_OTLP_SERVICE_NAME=ippbx-api
# 可选凭据仅从密钥管理注入，勿写入仓库/文档：
# export IPPBX_OTLP_HEADERS='{"Authorization": "Bearer <token>"}'
```

```python
from app.core.otlp_logs import emit_log, start_otlp_logs_exporter
from app.core.tracing import get_current_span_ids

start_otlp_logs_exporter()  # 幂等；按 IPPBX_OTLP_LOGS_* 环境变量启动
ids = get_current_span_ids() or ("", "")
emit_log(
    "INFO",
    "用例执行完成",
    attributes={"case_id": 123, "status": "passed"},
    trace_id=ids[0],
    span_id=ids[1],
)
```

### 10.2 OTLP JSON 映射与示例

- 顶层：`resourceLogs[0].resource.attributes=[{key:"service.name", value:{stringValue:...}}]`；
  `scopeLogs[0].scope={name:"ippbx-logs", version:"1.0.0"}`；
  `scopeLogs[0].logRecords[]` 为日志记录数组。
- `timeUnixNano` / `observedTimeUnixNano`：十进制整数字符串（int64 以字符串表示）。
- `severityNumber`：`TRACE=1`、`DEBUG=5`、`INFO=9`、`WARN=13`、`ERROR=17`、`FATAL=21`；
  `severityText` 为规范化文本（`WARNING` 归一化为 `WARN`）。
- `body`：`{"stringValue": "..."}`，经 `sanitize_text` 脱敏后截断至 4096 字符
  （超长追加 `...[truncated]`）。
- `attributes`：强类型 KeyValue（`stringValue` / `boolValue` / `intValue` 字符串 /
  `doubleValue`）；密码/token/Authorization 等敏感 key 脱敏为 `***`；提供或当前
  trace 上下文存在 `trace_id`/`span_id` 时同时写入同名属性。
- `traceId` / `spanId`：仅当 `trace_id` 为合法 32 位 hex、`span_id` 为合法 16 位 hex
  时写入顶层字段（小写归一），否则只保留属性。
- 失败安全：HTTP 503/超时/序列化失败只累加 `errors`/`dropped` 并按 `log_rate_limit`
  （默认 30s）限流记录 warning，不向业务代码抛异常；统计只含 header 名称与脱敏
  endpoint（URL userinfo/query token 脱敏为 `***`），header 值绝不进入日志、统计或 payload。

示例 payload（节选）：

```json
{
  "resourceLogs": [{
    "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "ippbx-api"}}]},
    "scopeLogs": [{
      "scope": {"name": "ippbx-logs", "version": "1.0.0"},
      "logRecords": [{
        "timeUnixNano": "1700000000250000000",
        "observedTimeUnixNano": "1700000000250000000",
        "severityNumber": 9,
        "severityText": "INFO",
        "body": {"stringValue": "用例执行完成"},
        "attributes": [
          {"key": "case_id", "value": {"intValue": "123"}},
          {"key": "status", "value": {"stringValue": "passed"}},
          {"key": "trace_id", "value": {"stringValue": "0123456789abcdef0123456789abcdef"}},
          {"key": "span_id", "value": {"stringValue": "0123456789abcdef"}}
        ],
        "traceId": "0123456789abcdef0123456789abcdef",
        "spanId": "0123456789abcdef"
      }]
    }]
  }]
}
```

### 10.3 collector 与部署边界

- 目标 collector 需暴露 **OTLP HTTP 接收端点**（标准端口 **4318**，路径
  `/v1/logs`；例如 OpenTelemetry Collector 的 `otlp` HTTP receiver 或兼容后端）。
  `IPPBX_OTLP_LOGS_ENDPOINT` 填 `http://<collector>:4318` 即可自动补 `/v1/logs`。
- 本仓库不内置 collector 部署（与 metrics/traces 相同）；可复用已有 OTLP HTTP
  collector 并在其 pipeline 中导出到 Loki/后端。现有 Promtail（`promtail-config.yml`）
  与 Loki（`loki-config.yml`）文件采集链路保持不变，OTLP Logs 是可选推送补充，
  不需要改动这两份配置。
- 默认仍使用 OTLP/HTTP JSON；可选 gRPC（4317）见第 11 节（`IPPBX_OTLP_PROTOCOL=grpc`）。
- 与 OTLP metrics 一样，`IPPBX_OTLP_LOGS_ENABLED` 不会自动挂载到 `app/main.py`
  启动流程；`emit_log()` 在未启动导出器时为 no-op（返回 `False`），需由入口/运维脚本
  显式调用 `start_otlp_logs_exporter()` 或显式安装 `OtlpLogHandler`。默认应用日志仍写
  `data/logs/app.log*` 并由 Promtail 采集。

验证命令：

```bash
venv/bin/python -m pytest tests/core/test_otlp_logs.py tests/core/test_otlp_metrics.py \
  tests/core/test_tracing.py tests/scripts/test_observability_assets.py -q
venv/bin/python -m ruff check app/core/otlp_logs.py tests/core/test_otlp_logs.py
```

## 11. OTLP/gRPC 导出（app/core/otlp_grpc.py）

`app/core/otlp_grpc.py` 为 traces/metrics/logs 提供可选的 **OTLP/gRPC (4317)** 传输，
与既有 OTLP JSON payload 生成器共用同一份数据模型，默认协议仍为 HTTP，HTTP 行为与
统计口径不变。顶层仅标准库（import-safe），实际导出时才懒加载 `grpcio`、`protobuf`、
`opentelemetry-proto`；缺少可选依赖时抛出 `OtlpGrpcUnavailableError`（调用方计入
`errors`，不向业务路径抛异常）。

### 11.1 配置开关

| 环境变量 | 默认 | 说明 |
|---|---|---|
| `IPPBX_OTLP_PROTOCOL` | `http` | `http`（默认，OTLP/HTTP JSON）或 `grpc`（OTLP/gRPC） |
| `IPPBX_OTLP_GRPC_ENDPOINT` | `http://127.0.0.1:4317` | gRPC target：`http://host:port` / `https://host:port` / `host:port` / `host`（自动补 4317）；不接受 userinfo/路径/query |
| `IPPBX_OTLP_GRPC_INSECURE` | `true` | `true` 使用明文 insecure channel；`false` 使用系统 CA 的 TLS credentials（`TLS=auto` 且无自定义 TLS 材料时生效） |
| `IPPBX_OTLP_GRPC_TLS` | `auto` | `auto`/`on`/`off`（兼容 `true`/`false`）：`on` 强制 TLS，`off` 强制明文（仅实验室），`auto` 在配置 CA/客户端证书时启用 TLS，否则沿用 `IPPBX_OTLP_GRPC_INSECURE` |
| `IPPBX_OTLP_GRPC_CA_FILE` | 空 | 自定义 CA PEM 文件路径；设置后 `auto` 自动启用 TLS，仅校验收到的服务端证书链到该 CA |
| `IPPBX_OTLP_GRPC_CERT_FILE` | 空 | mTLS 客户端证书 PEM 文件路径；必须与 `IPPBX_OTLP_GRPC_KEY_FILE` 成对配置 |
| `IPPBX_OTLP_GRPC_KEY_FILE` | 空 | mTLS 客户端私钥 PEM 文件路径；必须与 `IPPBX_OTLP_GRPC_CERT_FILE` 成对配置 |
| `IPPBX_OTLP_GRPC_SERVER_NAME_OVERRIDE` | 空 | 覆盖 TLS 主机名校验（映射 channel option `grpc.ssl_target_name_override`），用于 target 为 IP 而证书 CN/SAN 为域名的场景 |
| `IPPBX_OTLP_GRPC_MAX_MESSAGE_BYTES` | `4194304` | gRPC 收发消息上限（字节，1 KiB–256 MiB）；同时设置 `grpc.max_receive_message_length`/`grpc.max_send_message_length` |
| `IPPBX_OTLP_GRPC_KEEPALIVE_SECONDS` | `0` | 可选 keepalive 间隔秒（`<=0`/未设置禁用）；启用时设置 `grpc.keepalive_time_ms`/`grpc.keepalive_timeout_ms`/`grpc.keepalive_permit_without_calls` |
| `IPPBX_OTLP_GRPC_RETRIES` | `0` | 仅对 gRPC `UNAVAILABLE` 的重试次数（范围 0–3）；默认 0 不改变既有单次调用行为；指数小退避（50ms/100ms/200ms，上限 500ms），受 deadline/jitter 控制 |
| `IPPBX_OTLP_GRPC_RETRY_DEADLINE_SECONDS` | `10` | 重试总时间预算秒（范围 0.05–120）；仅 `RETRIES>0` 时生效，每次尝试的 gRPC deadline 取 `min(TIMEOUT, 剩余预算)`；下一次退避放不下剩余预算时立即失败不超时等待；`RETRIES=0` 时完全不生效 |
| `IPPBX_OTLP_GRPC_RETRY_JITTER` | `true` | 重试退避抖动开关（`true` 时乘 `random.uniform(0.5, 1.0)`，仍不超过 500ms 上限；`false` 保持确定性 50/100/200ms） |
| `IPPBX_OTLP_GRPC_PARTIAL_SPLIT_DEPTH` | `0` | partial success 批次二分重发最大深度（0–4）；默认 0 保持原行为（不重发、不拆分），`>0` 见 §11.4 |
| `IPPBX_OTLP_GRPC_TLS_RELOAD_SECONDS` | `300` | TLS/mTLS 文件（CA/cert/key）变更检查间隔秒（0–86400）；`0` 表示每次导出前检查；仅安全 channel 且配置了文件路径时生效；`mtime_ns`/`size` 变化才重建 credentials/channel |
| `IPPBX_OTLP_GRPC_COMPRESSION` | 空 | 可选 `gzip`（per-call gRPC 压缩） |
| `IPPBX_OTLP_EXPORT_TIMEOUT` | `3` | gRPC 调用 deadline 秒（0.05–120） |
| `IPPBX_OTLP_HEADERS` | 空 | 复用 JSON 对象或 `key=value,key2=value2`；作为 gRPC metadata 发送，key 自动归一为小写，值仅去除换行，绝不写入日志/统计/payload；`-bin` 结尾的 key 按 base64 严格解码为 bytes（也接受原始 bytes），非法 base64 仅报 key 名不回显值 |
| 各信号既有开关 | 不变 | traces：`IPPBX_TRACING_ENABLED` + `IPPBX_OTLP_EXPORT_ENABLED`；metrics：`IPPBX_OTLP_METRICS_ENABLED`；logs：`IPPBX_OTLP_LOGS_ENABLED` |

- 显式 `IPPBX_OTLP_PROTOCOL=grpc`（或显式传 `protocol="grpc"`）时使用 gRPC；
  若协议未设置但设置了非空 `IPPBX_OTLP_GRPC_ENDPOINT`，也自动选用 gRPC；
  显式 `http` 优先保持 HTTP。gRPC 模式下不再要求各信号 HTTP endpoint 非空，
  默认目标为 `127.0.0.1:4317`；关闭信号开关时不创建线程/不发请求。
- 各模块统计新增 `protocol`（metrics/logs）或 `otlp_protocol`（tracing）字段及
  `otlp_grpc_insecure`（tracing）；`endpoint` 显示归一化后的脱敏目标（gRPC 为
  `host:port`，HTTP 仍为完整 URL 且 userinfo/query 凭据脱敏），既有统计字段保留。
- HTTP 默认路径零行为变化：`normalize_otlp_endpoint` / `normalize_metrics_endpoint` /
  `normalize_logs_endpoint`、既有 OTLP JSON payload 与测试全部保持。

### 11.2 JSON → protobuf 映射与校验

- traces：`resourceSpans` → `ExportTraceServiceRequest`，调用
  `opentelemetry.proto.collector.trace.v1.trace_service_pb2_grpc.TraceServiceStub.Export`；
- metrics：`resourceMetrics` → `ExportMetricsServiceRequest`，调用
  `MetricsServiceStub.Export`（Sum `isMonotonic=true`、`aggregationTemporality=1`；
  Histogram `bucketCounts`/`explicitBounds`/`count`/`sum` 保持既有 JSON 语义）；
- logs：`resourceLogs` → `ExportLogsServiceRequest`，调用 `LogsServiceStub.Export`
  （`body`、`severityNumber`、`severityText`、时间戳 int64、`traceId`/`spanId` 保持）。
- 转换由 `google.protobuf.json_format.ParseDict` 完成；兼容处理两处 JSON 表示差异：
  OTLP/JSON 的 `traceId`/`spanId`/`parentSpanId` 为 hex 字符串，而 protobuf JSON 的
  `bytes` 字段期望 base64——转换器在 payload 深拷贝上把合法 32/16 hex 编码为 base64
  （不修改调用方 payload），因此服务端收到 `bytes.fromhex(hex)` 的准确字节；int64
  仍按 OTLP/JSON 十进制字符串接受，枚举（如 status code、severityNumber）按数值接受。
- Python API：`export_json_payload(signal, payload, *, endpoint=None, insecure=None,
  timeout=None, headers=None, compression=None, tls_mode=None, ca_file=None,
  cert_file=None, key_file=None, server_name_override=None, max_message_bytes=None,
  keepalive_seconds=None, retries=None, retry_deadline_seconds=None, retry_jitter=None,
  partial_split_depth=None, tls_reload_seconds=None)`（同步，单次 channel，autoclose）、
  `export_json_payload_async(...)`（`asyncio.to_thread` 包装）、
  `OtlpGrpcExporter(endpoint=..., insecure=True, timeout=3.0, headers=..., compression=...,
  tls_mode=..., ca_file=..., cert_file=..., key_file=..., server_name_override=...,
  max_message_bytes=..., keepalive_seconds=..., retries=..., retry_deadline_seconds=...,
  retry_jitter=..., partial_split_depth=..., tls_reload_seconds=...)`（可复用 channel，
  `close()` 幂等，支持 with 上下文；只读属性 `retry_deadline_seconds`/`retry_jitter`/
  `partial_split_depth`/`tls_reload_seconds`）、`build_channel_credentials(...)`、
  `build_channel_options(...)`、`inspect_export_response(signal, response)`、
  `payload_to_protobuf(signal, payload)`、`last_export_result()`、
  `normalize_grpc_endpoint`、`is_otlp_grpc_available`；信号接受
  `traces`/`metrics`/`logs`（单数别名兼容）。`OtlpGrpcError` 消息经脱敏截断，
  不包含 header value、文件内容/路径或 payload。

### 11.3 TLS / mTLS 与二进制 metadata 加固（R-07 residual）

凭据映射：`build_channel_credentials` 仅使用标准 gRPC API
`grpc.ssl_channel_credentials(...)`：

| 配置 | 映射 | 说明 |
|---|---|---|
| `IPPBX_OTLP_GRPC_TLS=on` 且无 CA/cert/key | `ssl_channel_credentials()` | 系统 CA 校验证书 |
| `CA_FILE`（仅 CA） | `ssl_channel_credentials(root_certificates=<ca bytes>)` | 自定义私有 CA；`auto` 下自动启用 TLS |
| `CA_FILE` + `CERT_FILE` + `KEY_FILE` | `ssl_channel_credentials(root_certificates=<ca>, private_key=<key>, certificate_chain=<cert>)` | mTLS 双向认证 |
| 仅 `CERT_FILE` 或仅 `KEY_FILE` | 抛 `OtlpGrpcError` | 必须成对配置；错误信息不含路径/内容 |
| 不可读/空证书文件 | 抛 `OtlpGrpcError`（仅文件角色 + 异常类型） | 不泄露文件路径、PEM 或私钥内容 |
| channel options | `grpc.max_receive_message_length` / `grpc.max_send_message_length` / `grpc.ssl_target_name_override` / keepalive 选项 | 所有 channel 创建路径（insecure/secure）一致应用，channel 仍复用且 `close()` 幂等 |

安全建议：**生产/跨主机环境优先 TLS 或 mTLS**（`IPPBX_OTLP_GRPC_TLS=on` + 私有 CA/客户端证书），
证书与私钥文件权限收紧到服务账号可读、由密钥管理/部署系统注入；`IPPBX_OTLP_GRPC_INSECURE=true`
或 `IPPBX_OTLP_GRPC_TLS=off` 的明文 gRPC 仅用于本机/隔离实验室默认，不应在共享网络中启用。
证书/私钥/CA 热加载（长生命周期 `OtlpGrpcExporter`）：
- 仅当启用安全 channel 且配置了 `IPPBX_OTLP_GRPC_CA_FILE`/`CERT_FILE`/`KEY_FILE`
  中任一文件路径时启用；系统 CA（无文件）或明文 channel 不适用。
- 每次导出前按 `IPPBX_OTLP_GRPC_TLS_RELOAD_SECONDS` 间隔（默认 300s，`0` 表示每次
  导出前）`os.stat` 相关文件，比较 `(role, path, mtime_ns, size)` 指纹；未变化不重建。
- 指纹变化时在锁内先用新文件构建 credentials 与新 channel，成功后原子替换 channel，
  旧 channel 在锁外关闭；失败（瞬态坏文件/缺文件/证书解析失败）保留旧 channel 继续导出，
  并按 30s 限流记录脱敏 warning（只含异常类型/脱敏消息，不含路径、PEM 或私钥内容），
  下个检查周期继续重试。
- 累计计数见 `stats["tls_reloads"]` / `stats["tls_reload_failures"]`；重建仍受
  `_load_signal_backend` 懒加载与 `close()` 幂等语义约束。
- **真实本地证书轮换 E2E（2026-12-16）**：`tests/core/test_otlp_grpc.py` 中
  `test_real_local_tls_ca_file_hot_reload_rotation` 与
  `test_real_local_mtls_cert_key_and_ca_hot_reload_rotation` 使用 `cryptography`
  生成两套真实 CA/服务端/客户端证书，在本机 loopback 临时端口启动真实 TLS gRPC
  server：首次导出成功后关闭旧 server、同一端口以新证书/新 CA 重启，并原子替换
  客户端 CA（mTLS 用例同时替换 CA + 客户端证书 + 私钥）文件；同一个
  `OtlpGrpcExporter`（`tls_reload_seconds=0`）无需重建即检测指纹变化、重建
  credentials/channel 并成功导出到新服务端，验证 `stats["tls_reloads"] == 1`、
  `tls_reload_failures == 0`、导出计数为 2、旧 channel 被替换且无错误/凭据泄露。
  TLS（仅 CA 轮换）与 mTLS（CA + 客户端证书/私钥 + 服务端信任 CA 同时轮换）均通过。
- 真实 E2E 覆盖成功轮换路径；失败保留旧 channel（瞬态坏文件/缺文件/凭据构建失败、
  30s warning 限流）、检查间隔缓存（`TLS_RELOAD_SECONDS` 未到期不重建）仍由假
  channel + 假时钟单测覆盖（未做真实证书失败 E2E）。轮换推荐使用临时文件 +
  `rename`/原子替换并确保 `mtime_ns` 或 `size` 变化，避免同尺寸且保留 mtime 的
  原地覆盖无法被 `os.stat` 指纹发现。

```bash
# 生产推荐示例：容器/宿主机证书由密钥管理挂载，以下仅为路径占位符，无真实证书/私钥
export IPPBX_OTLP_PROTOCOL=grpc
export IPPBX_OTLP_GRPC_ENDPOINT=https://collector.internal:4317
export IPPBX_OTLP_GRPC_TLS=on
export IPPBX_OTLP_GRPC_CA_FILE=/etc/ippbx/otlp/ca.pem
export IPPBX_OTLP_GRPC_CERT_FILE=/etc/ippbx/otlp/client.pem
export IPPBX_OTLP_GRPC_KEY_FILE=/etc/ippbx/otlp/client.key
# 可选：target 为 IP 时按证书 CN/SAN 校验
export IPPBX_OTLP_GRPC_SERVER_NAME_OVERRIDE=collector.internal
# 可选：消息上限（默认 4 MiB）与 keepalive
export IPPBX_OTLP_GRPC_MAX_MESSAGE_BYTES=8388608
export IPPBX_OTLP_GRPC_KEEPALIVE_SECONDS=30
```

二进制 metadata：`IPPBX_OTLP_HEADERS` 中 key 以 `-bin` 结尾时，值按 base64 严格解码为
bytes 发送（也接受 Python 原始 `bytes` 值），普通 key 保持文本；key 统一小写。
非法 base64 抛出 `OtlpGrpcError`，消息仅含 key 名称，不回显值、不记录日志。

```bash
# JSON 形式（值仅为占位示例）：trace-bin -> bytes(01 02 03)
# export IPPBX_OTLP_HEADERS='{"trace-bin": "AQID", "Authorization": "Bearer <token>"}'
```

### 11.4 partial_success、拆分重发与重试语义

- `Export*ServiceResponse.partial_success` 不视为失败：默认 `PARTIAL_SPLIT_DEPTH=0`
  时原型响应原样返回（保持既有返回值兼容），`rejected_spans`/`rejected_data_points`/
  `rejected_log_records` 与 `error_message` 经 `sanitize_text` 脱敏后记录到：
  - `OtlpGrpcExporter.last_result`：`{signal, ok, attempts, partial_success,
    rejected_count, partial_error}`（不含敏感值）；
  - `OtlpGrpcExporter.stats`：累计 `exports`/`partial_successes` 与最近一次
    `partial_success`/`rejected_count`/`partial_error`/`attempts`；并提供同名只读属性
    `partial_success`/`rejected_count`/`partial_error`；
  - 模块级 `last_export_result()`（单次导出路径同样更新）。
  - 非空 partial success 按 30 秒窗口限流记录 warning（含 signal/rejected/sanitized error），
    持续失败不会刷屏。
- 批次二分重发（`IPPBX_OTLP_GRPC_PARTIAL_SPLIT_DEPTH`，默认 0，最大 4）：
  - `depth=0` 完全保持原行为：只发 1 次请求，不重发、不拆分，`last_result` 不新增字段。
  - `depth>0` 且响应 `rejected_count>0` 且请求叶子记录数 `>1` 时，把
    `resourceSpans/scopeSpans/spans`、`resourceLogs/scopeLogs/logRecords` 或
    `resourceMetrics/scopeMetrics/metrics/*/dataPoints` 按 traversal 顺序均分为两个
    protobuf 请求并分别重发；任一半仍部分拒绝且该半记录数 `>1`、深度未耗尽则继续二分，
    直到全部接受或到达深度上限/单条记录叶子。深度 `d` 最多额外发送 `2^(d+1)-2` 次子请求
    （`d=4` 最多 30 次），且每层 item 数严格减半，不会无限循环。
  - traces/logs 拆分保留原 resource/scope 元数据；metrics 仅在 dataPoint 粒度切分，
    metric 名称/单位/描述/metadata、`aggregationTemporality`/`isMonotonic` 等描述符在
    两个子请求中原样复制；每个 dataPoint 自带 `count`/`sum`/`bucketCounts`/
    `explicitBounds` 等，不合并/不重算。拆分后为空的 scope/resource/metric 被裁剪，
    含数据点的 metric 描述符保持一致。
  - 最终响应对象的 `partial_success` 字段被改写为拆分后的残留汇总（残留为 0 时清零
    `rejected_count` 与 `error_message`）；`last_result`/`stats` 的 `rejected_count`/
    `partial_success`/`partial_error` 均为残留聚合值，`attempts` 为本次导出实际调用总次数
    （含各子请求重试）。发生拆分时 `last_result` 额外记录 `split_requests`（额外子请求数）
    与 `split_recovered`（最终残留为 0 时为 `true`），`stats` 透出同名字段。
  - 已知限制（协议语义）：OTLP 响应只给拒绝计数+消息、不提供记录 ID；若接收端实际只拒绝了
    批次内的部分记录，拆分重发两个半批可能把原批次中已接受的记录再次发送（at-least-once，
    可能重复）。因此默认关闭（depth=0），启用时建议深度尽量小，并由后端/collector 幂等
    或接受观测数据重复；残留计数为各叶子拒绝数按叶子记录数截断后的汇总，不是原始响应的
    简单相加。
- 重试：`IPPBX_OTLP_GRPC_RETRIES` 默认 `0`（单次调用行为与 `timeout` 完全不变，不受
  deadline/jitter 影响）；设为 1–3 时仅对 gRPC `UNAVAILABLE` 以 50ms/100ms/200ms
  （上限 500ms）指数退避重试，`IPPBX_OTLP_GRPC_RETRY_JITTER` 默认 `true` 时每次退避乘
  `random.uniform(0.5, 1.0)`（`false` 为确定性退避）。`IPPBX_OTLP_GRPC_RETRY_DEADLINE_SECONDS`
  默认 10s 为单次导出的重试总预算：每次 gRPC 调用的 `timeout=min(TIMEOUT, 剩余预算)`，
  若下一次退避时间放不进剩余预算则直接失败不等待；拆分产生的子请求共享同一导出预算与
  重试配置。成功/最终失败均记录 `attempts`；非 `UNAVAILABLE`（如
  `INVALID_ARGUMENT`/`UNAUTHENTICATED`/超时）不重试。
- 失败沿用各 exporter 既有 `errors`/`dropped` 计数与限流日志；未实现背压/队列丢弃策略调整。

### 11.5 验证与已知边界

```bash
export IPPBX_OTLP_PROTOCOL=grpc
export IPPBX_OTLP_GRPC_ENDPOINT=http://127.0.0.1:4317   # 默认即此值
export IPPBX_OTLP_GRPC_INSECURE=true                    # 仅本机/实验室默认
# 凭据只从密钥管理注入（HTTP/gRPC 通用，勿写入仓库/文档）：
# export IPPBX_OTLP_HEADERS='{"Authorization": "Bearer <token>"}'
```

- 依赖：`requirements.txt` 新增直接依赖 `grpcio>=1.67.0`、`protobuf>=5.28.0`、
  `opentelemetry-proto==1.45.2`（不引入 opentelemetry-sdk）；当前 lock 116 个 pin
  （`grpcio==1.86.1`、`protobuf==7.37.0`、`opentelemetry-proto==1.45.2`），
  `requirements.hashes.json` / `requirements.hashed.lock` / `platform` / `markers`
  由 `bash scripts/ci/check-deps-lock.sh --write-hashes /root/.cache/pip` 一致重生成。
- 离线测试启动本地真实 `grpc.server`（127.0.0.1:0，注册 Trace/Metrics/Logs
  三个 Export servicer），覆盖 JSON→proto 的 traceId/spanId 字节、时间戳、属性类型、
  status、直方图桶、body/severity、metadata（含 `-bin` base64→bytes 与非法 base64）、
  异步包装、复用 channel、三个 exporter 的 env/protocol=grpc 接线与统计、不可达
  endpoint/非法 payload/缺依赖的失败安全；TLS/mTLS 使用测试内 `cryptography` 生成
  临时 CA/服务端/客户端证书并启动真实本地 TLS gRPC server 完成双向认证往返、错误 CA/
  缺客户端证书失败与服务器名覆盖；真实本地 TLS/mTLS 证书轮换 E2E（同端口重启服务端 +
  原子替换 CA / 客户端证书 / 私钥文件，同一 exporter 不重建，`tls_reloads` 递增且导出
  成功）覆盖 CA 轮换与 mTLS 双向轮换；证书热加载的失败保留旧 channel、warning 脱敏/
  限流、检查间隔缓存与旧 channel 关闭用假 grpc channel + 假时钟验证；partial_success
  通过本地 server 返回 `rejected_*` 响应验证统计/脱敏/限流 warning，
  拆分重发验证 depth=0 不变、logs/traces/metrics 二分恢复、残留计数/子请求统计、
  直方图 dataPoint count/sum/bucketCounts/explicitBounds 与 metric 元数据保持一致；
  重试用本地 UNAVAILABLE 注入 + 假时钟/假 sleep/假随机验证默认 0 不变、N 次失败后成功、
  deadline 预算不超时等待与 jitter 幅度。
- 边界：客户端证书/CA 仅支持 PEM 文件；文件热加载通过 `os.stat`（`mtime_ns,size`）触发，
  同一尺寸且 mtime 未变化的原地覆盖可能无法检测（推荐临时文件 + 原子 rename/替换，或
  显式更新 mtime；真实轮换 E2E 按该方式验证），且系统 CA/明文 channel 不适用，默认
  300s 检查间隔下轮换生效最长延迟一个间隔（`TLS_RELOAD_SECONDS=0` 为每次导出前检查）；
  真实本地证书轮换 E2E 只覆盖成功路径，失败保留旧 channel 与限流 warning 由假 channel
  单测覆盖；`IPPBX_OTLP_GRPC_INSECURE` 与
  `IPPBX_OTLP_GRPC_TLS` 同时配置时显式 `TLS=on/off` 优先；partial success 拆分重发
  仅按半批隔离、不识别具体被拒记录，可能重复已接受记录（协议无记录 ID），默认 depth=0
  关闭；retries 仅限 `UNAVAILABLE`，deadline 仅在 `RETRIES>0` 时生效；默认仍不自动
  挂载到 `app/main.py`，需要由入口/运维脚本显式启动（与 HTTP 导出相同）。
