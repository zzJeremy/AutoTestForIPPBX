# AutoTestForIPPBX 项目设计总览（供外部评审 / 优化建议）

> 生成时间：2026-12-21（Asia/Shanghai）
> 代码基线：本地已 `git pull --ff-only` 到 `origin/master` **d0798753**（2026-12-19 19:56 UTC，"docs: record 10x regression/capacity live acceptance and evidence"），工作树干净。本次拉取新增 27 个提交（10x 重构真机验收、并发/车道/容量修复等）。
> 说明：本文是从仓库代码与文档提炼的**文字版总览**，用于交给外部模型做架构/设计/优化审查，不含任何密钥、口令、token。

---

## 1. 项目定位与背景

**AutoTestForIPPBX** 是一套面向 **IPPBX / PBX（下一代语音网关，6U/3U/1U 机框）** 的自动化测试平台（v2.0）。它把「自动化测试平台本体」与「对真实被测设备（DUT）的受控测试」结合：

- 平台侧：FastAPI 后端 + Vue 3 前端 + Celery/Redis 执行 worker + PostgreSQL + PJSIP（pjsua2）SIP 协议栈服务 + Web 自动化（Playwright）。
- 被测侧：真实 IPPBX/PBX 设备（示例地址 `198.51.100.6`/`.33`）、PEERGW 局端/中继对端、TGW 网关（`.52`）、SIPp UAC/UAS 压测机（`198.51.100.26/82`）、本机 Asterisk 对端等。
- 核心原则（硬约束）：
  1. **真实设备验收禁止 mock**；mock 只用于离线单测/无外部依赖的逻辑层。
  2. **真机写操作/压测必须先申请设备租约（lease）+ 恢复方案**，不满足一律 `blocked`（退出码 2），不得绕过。
  3. **证据优先**：无命令输出/日志/截图/报告/数据记录不标 PASS；失败先排查工具/环境层再归因产品缺陷。
  4. **写操作可回滚、可清理**；禁止高频查询远程设备（sshd `MaxSessions=1` 限制）。
  5. **SIPp XML 禁止重写**（先查 sipp-repo catalog，命中即用）；网关/中继方向以 `trunk_*_station.signaling_direction` 为准。
  6. **FXS 用户不得作为 SIP 注册类用例的 UA**（仅显式登记异常用例除外）。

### 主要使用方 / 场景

- 测试工程师：用例库维护、流程编排、测试方案/批次执行、查看报告与证据。
- 系统管理员：设备/凭据管理、能力探测、系统设置、观测运维。
- 自动化 Agent（本项目开发本身也使用多 Agent 协同 + `atip` 门禁 + `loop` 自动修复闭环）。

---

## 2. 完整需求（功能 + 非功能 + 约束）

### 2.1 功能需求

1. **用例管理与编排**
   - 用例 CRUD、批量导入导出（Excel/JSON）、筛选/搜索/分页、设备绑定、编号自动填充与自愈（FXS/IP/平台 SIP UA 号段策略）。
   - 多种步骤表达：`flow-v1`（目标模型：节点+连线+断言 IR，列表/NL/流程图三视图同源）、`case-spec-v2`（模板+槽位+编译快照）、`structured-v1`（结构化步骤列表）、`text`（自然语言步骤，导入器/只读投影）。`flow-v1` 是唯一可编辑结构；新用例只允许 flow-v1。
   - 流程图编辑器（Vue Flow）：动作/条件/断言/循环节点、拖拽连线、slot 插入、校验 C1–C12 阻断/警告、保存重编译、状态机（ai_draft → 评审中 → ACTIVE / REVIEW / DEPRECATED）。
   - 用例工作台（`/workbench`）：批量派生断言（规则确定性，不做智能推断）、机器检查、批量批准（只批准零阻断且有断言者）、作者队列（needs_migration / manual / needs_assertion / blocked / ready / active / deprecated）。
   - 场景模板（`app/scenario_templates/*.yaml`，29 个：SIP 注册/呼叫/DTMF/PRACK/OPTIONS/SDP/Session Timer/前转/中继/容量矩阵等）与场景矩阵（`app/scenario_matrix/matrix.yaml`：呼叫路径 × 流程 × 观察点）。

2. **测试方案与执行**
   - 测试方案（TestPlan）：静态用例包 + 动态筛选 + 执行溯源；支持从方案/用例列表/API 触发批次执行。
   - 执行能力：并发、超时、重试（`retry_count` 为总尝试次数）、暂停/取消/恢复、断点续跑（唯一终态 `case_final`）、状态统计（PASSED/FAILED/ERROR/SKIPPED/INCONCLUSIVE 等）、批次历史与矩阵导出。
   - 执行监控页：实时进度（WebSocket/Redis 事件桥）、批次详情、逐条结果/步骤/耗时、失败原因。

3. **设备与对局管理**
   - 设备档案：IP/类型/角色/凭据（加密列）、连接测试/健康检查、能力探测（Web/SSH/DB/SIP/板卡）、多设备对局（主/被叫设备）。
   - 设备租约（`resource_leases`）：按 `(device, resource)` 粒度申请，TTL 自动回收；worker 跨批冲突改为排队等待 + 后台续租；中断恢复按 execution 释放。
   - 号码策略：FXS/IP/平台 SIP UA 号段自动分配与冲突独占；模拟线路保留号段（`config/analog_rig.yaml`）单一事实源。

4. **测试能力（插件化）**
   - SIP 终端（PJSIP/pjsua2 常驻 UA 管理；注册/注销/呼叫/应答/挂机/DTMF 三模式/前转/保持/转接/补充业务；UDP 零依赖回退客户端）。
   - Web 网管自动化（PBX Web 页面对象：登录/号码/路由/中继/告警/话单/操作日志/备份恢复/应用与 `notifyAll` 校验；Playwright 无头 Chromium）。
   - SSH 远程命令/解析、E1 中继告警注入、SIP 中继内存模拟、IVR 自动总机检测、安全配置核查（弱密码/鉴权/端口/管理员凭据）、路由/信令网关配置、抓包与信令追踪（tcpdump/tshark）、SIPp 压测/容量。
   - 模拟线路环回（Analog Rig）：PBX-6U MIU 板 FXO 0-9 ↔ FXS 16-25 物理环回，17+ 场景（入局应答/挂机/出局/前转/汇接/数字中继/入局/取消/无应答/并发/DTMF 等）。
   - PBX 设备日志模块：单板 `[Logger]` 开关热更新、日志外送（ES/syslog/UDP relay/5514/5515）、跨板会话聚合、流程判定、证据固定、API 与两个前端页面。
   - 容量压测：G.711A/G.729/AMR 三编解码× 呼叫规模矩阵，远端 runner（UAC/UAS/TGW/PBX CDR 采集 + 媒体门禁）。

5. **验证与断言**
   - 10 种验证方式：SIP信令、CDR话单、SSH命令、Web网管、RTP媒体、话机状态、告警日志、设备配置、PBX日志、模拟线路。
   - 11 个专用验证器（`app/services/verifiers/`）+ 断言引擎（1.8k 行 `assertion_engine.py`）：支持 `require`（字段/数值/包含/序列/响应码/头字段/缺席）、`step_result` 步骤结果断言、证据缺失时 `inconclusive` 不伪造通过。
   - 验证方式契约由 `/dropdowns` 下发，前端不维护静态副本；断言候选派生规则与激活门禁（C8：`compiled.evidence.required` 非空）。

6. **证据与报告**
   - 结果证据（`result_evidence`）与证据资产（`evidence_assets`）：逐步结果、截图、pcap、CDR、告警、转场、SSH/Web 快照、相册、PBX 日志结论。
   - 证据存储支持本地与 S3/MinIO（流式上传、回填、GC/生命周期、预签名）；`atip evidence` 校验会话证据文档完整性。
   - 报告中心：统计/历史/趋势、逐条明细、PDF/XLSX 导出。

7. **工作台与质量门禁（`scripts/atip`）**
   - 统一入口：`env / check / unit / audit / front / integration / live / e2e / soak / lease / gate / flow / evidence / report / hooks`。
   - 三级门禁（L0 静态/ruff+架构、L1 单测、L2 集成、L3 真机、L4 端到端、L5 稳定/性能）、用例判断门禁（`gate case`）、门禁固化台账（`gate backlog`）、`atip lease` 设备预约原语、`atip flow plan|apply|verify` 迁移核对、`atip hooks install` pre-commit。
   - 双端 Loop 自动修复闭环（`loopctl/` + `scripts/loop` + `/opt/loop` 文件契约 + DSH Playwright MCP 实测 + opencode fixer + 选择性部署 + 证据/回执/回滚）。

8. **观测、运维、安全**
   - 可观测性：Prometheus 指标（HTTP/执行/业务计数）、Prometheus 快照（worker 指标合并 `/metrics`）、OpenTelemetry traces（OTLP HTTP/gRPC + JSONL + Promtail/Loki）、结构化日志（含追踪 ID）。
   - 安全：JWT 鉴权中间件（默认所有 `/api/*`）、OIDC（Discovery/JWKS/introspection、本地用户禁用联动、共享 Redis 缓存 epoch/pubsub 失效协调、吊销存储 Redis/Lua 原子）、RBAC/scopes、CORS 白名单、密钥加密列、依赖审计/secret scan、SSH 严格 host key。
   - 部署：systemd 多服务（api/worker/scheduler/sip/scheduler/pbx-log-receiver）、Docker Compose、nginx、多平台 wheelhouse（Linux x86_64/aarch64、Windows 离线开发）。

### 2.2 非功能需求

| 维度 | 要求 |
|---|---|
| 性能 | 140 条 ACTIVE 真机用例整轮墙钟从 ~7700s 降至 ≤760s（≥10×）；容量 3 条独立验收 ≤760s；成功标准含两批并行 max 墙钟或分项如实报告 |
| 准确性 | 逐条 PASS/FAIL/ERROR 状态矩阵与基线对齐（126 条基线全绿必须全绿；6 持续失败 + 8 偶发允许同集合波动）；证据字段与改造前同构，不降级证据门禁 |
| 可靠性 | worker 中途 kill 后恢复不丢不重（已完成不重跑、未完成不跳过）；租约/重试/超时/取消语义确定 |
| 稳定性 | 24h SIP soak（已 PASS：0 failed、0 sample errors、RSS 远低于阈值）；并发/长稳不崩 |
| 真实性 | 真机验收禁 mock；blocked 与 fail 严格区分（退出码 0/1/2/3/4 语义） |
| 安全合规 | 无密钥入库/入日志；真机写可清理；设备凭据加密；审计可追溯 |
| 可维护性 | 分层依赖方向、ruff 0 违规、架构测试 8/8、类型/OpenAPI 同步脚本、单测 4447 项（4416 passed / 31 skipped） |
| 可移植性 | Linux x86_64 主运行；aarch64 离线 wheel 验证；Windows 可离线跑单测 |

---

## 3. 总体架构

### 3.1 部署拓扑（逻辑）

```
浏览器 (Vue 3 SPA, nginx)
   │ HTTP/WSS
   ▼
FastAPI :8003  (app.main) ── JWT/OIDC AuthMiddleware / MetricsMiddleware
   ├── PostgreSQL (asyncpg, SQLAlchemy 2.0 async)      # 用例/执行/结果/证据/租约/设备/用户/PBX 日志
   ├── Redis (事件总线/进度、Celery broker/backend、OIDC/吊销缓存)
   ├── Celery Worker (app.workers.test_tasks)          # 执行套件/并发调度/证据任务
   ├── Celery Scheduler / 定时任务
   ├── SipManager 进程 (pjsua2, Unix Socket IPC)
   │      └── SipUserAgent × N (注册/呼叫/媒体/DTMF/补充业务)
   ├── PBX Log Receiver / pbx-session-aggregator (可选)
   └── Playwright Chromium (设备 Web 网管自动化)

外部被测与对端资产：
  PBX/IPPBX 真机 (198.51.100.6)、MySQL CSU/FXS 数据 (.33)、
  TGW (.52)、PEERGW 对端、SIPp UAC/UAS (198.51.100.26/82)、本机 Asterisk (181:15082)
```

### 3.2 技术栈

- 后端：Python 3.12+（本机开发 3.14）、FastAPI、SQLAlchemy 2.0 async、asyncpg、aiomysql、Celery + Redis、pjsua2（PJSIP 2.17 SWIG）、Playwright、asyncssh/paramiko、websockets。
- 前端：Vue 3 + TypeScript + Vite + Naive UI + ECharts + Vue Flow；vitest / Playwright E2E；19 个视图组件、16 条路由。
- 测试：pytest（4447 项）、vitest、Playwright、ruff、架构测试、`atip` CLI。
- 数据：PostgreSQL（主业务库）、MySQL（设备侧只读/CDR）、S3/MinIO（证据可选）、本地文件（pcap/截图/报告）。
- 部署：systemd units、Docker Compose、nginx、`.env`/`/etc/sysconfig/ippbx-test`（mode 600）。

### 3.3 代码分层与依赖方向

```
app/api, app/main.py         HTTP/WS 接口、认证中间件、schemas
      │
app/services, app/engine     业务服务 / 执行引擎（用例模型、步骤解析、验证、调度、号码、证据、报告）
      │
app/capabilities            能力插件（SIP 终端/Web/SSH/SIPp/中继/IVR/安全/路由/抓包）
app/protocol                协议栈与外部工具封装（PJSIP/SipManager/UA/媒体/SIPp runner）
      │
app/services/analog_loop    模拟线路环回测试台（rig/ESL/DB/lanes/音频/PEERGW 对端）
app/services/pbx_log         PBX 设备日志采集解析
app/services/flow_graph     flow-v1 IR/编译/校验/NL 同步
app/services/verifiers      11 个验证器
      │
app/models, app/repositories, app/db     ORM 模型 / 仓储 / 会话
app/core, app/security, app/events      基础设施（配置、错误、指标、追踪、鉴权、事件总线）
app/workers                  Celery 任务与批执行调度
```

规模：`app/` 约 291 个 Python 文件、8.2 万行（services 25.4k、web 8.9k、engine 8.7k、protocol 8.3k、capabilities 7.3k、api 6.9k、core 5.5k、workers 2.6k、repositories 2.8k、security 3.0k）；前端 `web/src` 有 19 个视图；`tests/` 277 个测试文件。

---

## 4. 模块设计

| 包/目录 | 规模 | 职责与关键模块 |
|---|---|---|
| `app/main.py` / `app/config.py` | 324 / 274 行 | FastAPI 应用、lifespan（鉴权校验、场景矩阵加载、DB/事件总线/插件注册/Redis 桥接/OIDC 失效订阅）、鉴权与指标中间件、SPA 静态托管；Pydantic Settings 统一配置（数据库/Redis/Celery/PJSIP/Web 自动化/设备凭据/并发/功能开关/指标追踪/OIDC/吊销/SSH/PBX 日志） |
| `app/api/` | 24 文件 6.9k 行 | `auth_api`、`test_api`（执行触发/监控/取消/恢复）、`plan_api`、`device_api`、`report_api`、`evidence_api`、`signaling_api`、`settings_api`、`pbx_log_api`、`ws_api`（WebSocket + Redis 桥）、`metrics_api`、`log_api`、`notification_api`、`routers/case_*`（CRUD/flow/spec/authoring/import_export/dropdowns）、统一异常与 schemas |
| `app/engine/` | 23 文件 8.7k 行 | 执行引擎核心：`executor`（TestContext/TestExecutor，超时/重试/取消/状态统计）、`step_resolver`（1.1k 行：步骤解析/变量/默认链）、`step_runner`、`builtin_actions`（内置动作/共享 rig 缓存/端口注入）、`default_chain`、`runtime_evidence`（截图/证据/PBX 日志收尾）、`verification`（1.7k 行验证主流程与采集编排）、`verification_adapter`、`verifiers` 调度、`ua_lifecycle`（UA 会话生命周期）、`case_resources`（资源键单一表）、`actions`（动作单一事实源）、`step_flow`（flow→步骤编译）、`plugin_registry`、`case_devices`/`case_number_healing`/`capacity_guard`/`progress`/`scheduler`/`capture` |
| `app/capabilities/` | 15 文件 7.3k 行 | `base_plugin` 抽象；`sip_terminal_plugin`（SIP UA/呼叫/常驻池/句柄槽）、`sip_trunk_plugin`、`e1_trunk_plugin`、`analog_rig`（模拟线路插件入口）、`forwarding_config`（前转网管配置，FWD 会话/车道）、`pbx_web_plugin`（PBX 网管页面对象/批量方法）、`web_page_plugin`、`ssh_plugin` + `ssh_parsers`、`sipp_plugin`（SIPp/capacity）、`ivr_plugin`、`routing_plugin`、`security_audit_plugin`、`signaling_trace_plugin`（抓包/tshark/分区隔离） |
| `app/services/` | 75 文件 25.4k 行 | 业务编排与领域服务：`assertion_engine`、`case_service`/`case_authoring_service`/`case_spec_service`/`case_plan_service`/`case_number_autofill`/`case_number_healing`/`sip_number_policy`、`flow_service` + `flow_graph/`（model/rules/validate/compile/nl_sync/sentences/importer/assertions）、`execution_service`、`device_access`/`device_db`/`device_config`/`preflight_service`、`cdr_collector`/`alarm_collector`/`evidence_pool`/`evidence_store`、`testcase_io`/`xlsx_exporter`/`pdf_exporter`、`report_stats`/`verify_service`/`verify_methods`/`step_parser`、`email_sender`、`verifiers/`（10+ 验证器）、`analog_loop/`（见 5.6）、`pbx_log/`（见 5.10）、`test_plan_service` |
| `app/protocol/` | 17 文件 8.3k 行 | `sipp_runner`（SIPp XML 执行/解析/统计）；`sip/`：`sip_manager`（Unix Socket IPC 服务/请求分发）、`sip_endpoint`、`sip_account`（注册）、`sip_call`（呼叫状态机）、`sip_client`、`sip_udp_client`（零依赖 UDP 回退）、`sip_user_agent`、`sip_media`（RTP 统计/媒体门禁）、`sip_dtmf`（RFC2833/INFO/INBAND）、`sip_supplementary`（前转/等待/三方/会议/DND）、`sip_ua_registry`、`sip_event_bridge`、`sip_validators`、`bluegreen`（蓝绿切换） |
| `app/workers/` | 4 文件 2.6k 行 | `celery_app`、`test_tasks`（2.2k 行：套件入口、预检、租约、流式资源调度、相位、独立 session 隔离执行、`case_final` 收敛、checkpoint/counts、恢复）、`evidence_tasks`（证据回填/GC 等异步任务） |
| `app/core/` | 10 文件 5.4k 行 | 配置/错误分类/指标（Prometheus 中间件与业务计数）/追踪（OTLP/JSONL）/设备时间/并发工具/`web_session`（进程级 Web 单会话重入锁）/告警等 |
| `app/security/` | 9 文件 3.0k 行 | 鉴权（JWT）、RBAC、OIDC、吊销存储（Redis/Lua/事务回退）、加密/密钥、审批/审计相关 |
| `app/models/` + `repositories/` | 14 + 12 文件 | 16 张表（devices、test_cases、test_plans、test_plan_cases、test_executions、test_results、result_evidence、evidence_assets、resource_leases、signaling_traces、pbx_log_boards/sessions/events/findings、settings、users）；仓储封装查询/事务 |
| `app/web/` | 76 文件 8.9k 行 | 平台内嵌的 Web 页面对象：`page_base`（Playwright 基类/goto/iframe 探针）、`pages/`（PBX/设备/号码/路由/中继/告警/话单等页面对象）、`layui` 辅助 |
| `app/scenario_matrix/` + `scenario_templates/` | 6 文件 | 固定场景矩阵（路径×流程×观察点）与 YAML 场景模板（29 个）+ schema/编译 |
| `app/events/` + `app/db/` | 4 文件 | Redis 事件总线/发布订阅；异步 DB engine/session 工厂 |
| `web/` | Vue 3 前端 | 视图：Dashboard、TestCaseList/Table/Detail、CaseFlowEditor、CaseWorkbench、ScenarioMatrix、TestPlanList/Detail、ExecutionMonitor、ReportDetail、DeviceManage、SignalingTraceView、SystemLogs、SystemSettings、UgLogSessions、UgLogSwitch、Login；api/composables/components/layouts/router/types/styles/utils |
| `scripts/` + `atip/` | CLI/运维/数据脚本 | `atip` 统一门禁 CLI；`analog_rig.py`（模拟线路 CLI）、`capacity_sipp_load.py`（容量压测 wrapper）、`ci/*`（用例耗时报告、R-01 soak 核验、依赖锁/OpenAPI/部署清单校验等）、数据迁移/清洗/导入脚本、Loop 部署脚本 |
| `loopctl/` + `docs/loop/` + `docs/prompts/` | Loop v1 | 双端自动修复闭环（issue/round/retest/receipt/release 契约、节拍器、写窗口/lease 守卫、选择性部署、证据落盘） |
| `deploy/observability/`、`scripts/systemd` 等 | 部署 | Prometheus/Grafana/Loki/Promtail/OTLP 配置与 systemd unit、nginx、docker-compose |
| `config/` | YAML | `analog_rig.yaml`（模拟线拓扑/号码/中继/保留号段单一事实源）、`settings.yaml` |

---

## 5. 核心功能设计详解

### 5.1 用例模型与编排

- 四格式并存但收敛：`flow-v1` 为唯一可编辑/执行 IR；`case-spec-v2` 保留为模板/槽位投影；`structured-v1`/`text` 仅作导入器输入与只读投影。导入路径：Excel/文本/结构化/场景模板 → flow-v1；`case-spec-v2` 可 `derive` 为 flow。
- **flow-v1**：图由节点（start/end/action/condition/assertion/loop，及文本投影节点）与边组成；`flow_graph` 负责结构校验（连通性/环/悬空/重复 id/变量/动作白名单）、拓扑排序、NL 投影与同步、确定性编译成 `compiled.steps / assertions / evidence`。
- **动作词表单一事实源**：`app/engine/actions.py` 定义 31 个动作（规范名+同义名+插件+插件动作+是否可入图）：register/unregister/off_hook/call/answer/hangup/disconnect/dtmf/forward/register_forward/cancel_forward/feature_code/send_feature_code/hold/unhold/transfer/wait/ssh/web/web_sub/verify/alarm/restore/expect_timeout/expect_4xx/expect_busy/expect_status/cancel/sipp/capacity/capacity_load/analog_case。执行侧、编译侧、前端调色板统一派生。
- **断言/证据**：断言节点支持 `sip_signal`（含 header_checks/response_absent/序列）、`cdr`、`rtp`、`phone_status`、`web`、`ssh`、`alarm`、`device_config`、`pbx_log`、`analog_case`、`step_result`；激活门 `spec_review_status == approved` + `compiled.evidence.required` 非空（C8）。
- **机器门禁 C1–C12**：flow 校验 + 断言缺失/断链/未知动作/变量未解析/非法节点等；`review_action` 审批/拒绝/激活/废弃状态机。
- **号码与设备策略**：FXS 号（`num_attribute.fxs_port IS NOT NULL`）禁作 SIP UA 注册（运行期双保险 fail-closed）；平台 SIP UA 号段按机框型号（6U=487xxx、3U=387xxx、1U=287xxx）；模拟线路保留号段（`config/analog_rig.yaml`）独占；注册密码以设备库 `num_account.password` 为权威。

### 5.2 执行引擎

- `TestExecutor` 编排一次用例执行：预检/编号自愈/超时/重试 → 步骤解析（`StepResolver`：参数替换、变量、默认链、动作→插件映射）→ 逐步执行（`StepRunner` / `BuiltinActions` / 插件 `execute`）→ 验证收尾（`VerificationRunner` / `VerificationAdapter`）→ 证据落库（`RuntimeEvidenceMixin`）。
- 结果状态：PASSED / FAILED / ERROR / SKIPPED / INCONCLUSIVE 等；步骤结果按 `test_results` 落库（支持 `step_index`）；每用例最终由 worker 收敛点写唯一终态 `case_final`（`step_name='case_final', step_index=-1`），覆盖正常/异常/跳过/缺失/取消/超时/预检失败/步骤解析失败/号码不可自愈等全部路径。
- `TestContext`：持有 `execution_id`（避免 rollback 后 ORM 过期）、`case_statuses`、`add_result`；执行中 `device_config` 深拷贝，防并发用例互相污染。
- 验证器（`app/services/verifiers/`）：`sip_signal`（UA 事件/抓包/信令序列/头字段）、`cdr`（设备 MySQL CDR 查询 + 窗口/号码过滤，软证据属性）、`alarm`、`phone_status`、`rtp`（RTP/PCAP 统计）、`web`（HTTP/页面/DOM/会话）、`ssh`、`device_config`（设备库配置查询）、`pbx_log`（PBX 日志结论）、`analog_line`（模拟线路场景结果/转场/音频/CDR 校验）；`assertion_engine.py`（1.8k 行）统一判定 `require` 与 `step_result`。
- 采集编排：话机状态先行（决定 CDR 跳过判据），其后 CDR/告警/信令/设备配置四路 `asyncio.gather`；失败语义/证据字段保持一致。

### 5.3 并发调度、资源锁与租约（10× 重构核心）

- 旧模型：单 Celery 套件任务内「顺序组→并发组」两阶段屏障、整批设备租约冲突即整批 SKIPPED、有效并行度 ~1。新模型：**流式资源调度器**（`app/workers/test_tasks.py::_run_resource_scheduled`）：
  - 单套件任务内每用例独立 DB session / Repositories / TestContext + `device_config` 深拷贝；任务内 ContextVar 隔离（端口/车道/证据池）；主协程串行收敛 counts/checkpoint/`case_final`。
  - `app/engine/case_resources.py` 是「用例 → 资源键」单一事实源：从步骤/场景有效参数派生，不只看 DB caller/callee。已知锁键：`device:capacity`、`device:rig-exclusive`、`device:analog-port:N`、`device:forward-lane:<i>`（5 条 FWD 车道）、`device:forward`（回退常量）、`device:web`、`device:analog-trunk`、`device:analog-inbound`（`pri_in` 全局串行）、`device:asterisk-ami`、`device:sip-call:<0..7>`（8 分片，ioqueue 句柄保护）、`device:sip-handle:<0..5>`（6 个呼叫句柄槽）、`ext:<号码>`。
  - **调度相位**（真实设备为稳定引入）：phase 0 = 预检/全口并发/会改设备配置的 Web 用例；phase 1 = FWD 前转（独立 5 车道，期间只并行纯只读 Web）；phase 2 = 其余呼叫/模拟/中继用例（按 tandem→occupy_below→pri/trunk→其他呼叫→单口模拟 的优先级）；phase -1 = 纯只读 Web（FWD 期间也可跑）。phase 0 的 FWD/预检完成并刷新清理后才进入后续相位，避免 `notifyAll`/配置重载/预检打断在途呼叫。
  - **端口分片**：可分片单口模拟场景按用例轮转分配端口；多口/共享中继/未知场景独占整 rig；`fxs_outbound_dial`/`trunk_outbound` 因 `occupy_below` 锁 0..port 前缀且不做分片。
  - **端口/车道池**（`app/services/analog_loop/lanes.py`）：5 条 FWD 车道各占一对 FXS/FXO 端口（0..9）与独立号码/IP（489900–489919、PEERGW 被叫 6801601–6801605）；tandem/pri_in/ip_pri_out 各 2 条车道；trunk_outbound 2 条车道（UAS 监听端口 5391/5392）；`case_id % lane_count` 稳定分片。**注意：`shard_port_pool()` 在 5 条 FWD 车道占满 0..9 时回退返回 `range(10)`，与调度注释“非 FWD 使用 6..9”存在语义漂移（见 §8 评审关注点）。**
  - **跨批租约**：`(device, 资源)` 粒度 `resource_leases`，TTL 默认 7200s；冲突排队等待（`_acquire_leases_waiting`），后台 `_lease_renew_loop` 续租；worker 重启/中断恢复按 `execution_id` 释放遗留租约。
  - **断点恢复**：done-set = 存在 `case_final` 行；counts 按 `case_final.status` 重建；旧批次无 `case_final` 回退 `_resume_point` 指数切片；`resume_stale_executions` 优先用 `execution.test_case_ids` 持久化计划，已终态执行重复派发幂等 no-op。
  - **开关**（`app/config.py`，默认开、可逐项回退）：`resource_scheduling_enabled`、`analog_shared_rig`、`analog_port_sharding`、`analog_shard_port_count=8`、`sip_ua_resident_pool`。

### 5.4 插件系统

- `BasePlugin` 抽象（name/description/supported_domains/supported_actions/setup/teardown/execute）；`PluginRegistry` 自动发现 `*_plugin.py`，启动时 setup；`allow_mock_plugins` 仅测试环境允许。
- 内置插件：SipTerminal（SIP 终端）、WebPage（通用 Web）、PBXWeb（PBX 网管页面方法）、Ssh（SSH）、SipTrunk（内存模拟）、E1Trunk（告警注入）、SignalingTrace（抓包/解析）、SIPp（压测/容量）、Ivr（IVR）、SecurityAudit（安全核查）、Routing（路由/网关配置）、AnalogRig（模拟线路）。
- 插件调用契约：动作名 → `(plugin, plugin_action)`（`actions.py` 派生），结果包含 status/evidence/metrics 等。

### 5.5 SIP 协议栈

- `SipManager`（pjsua2 SWIG，systemd 独立进程，Unix Socket IPC，单 Endpoint 请求分发，`PJ_IOQUEUE_MAX_HANDLES=64` 硬约束）：账号注册、呼叫/应答/挂机/取消、DTMF 三模式（RFC2833/SIP INFO/INBAND）、前转/等待/三方/会议/DND、媒体统计（RTP/音频门禁）、事件桥（Redis/JSON）；提供 `SipUdpClient` 零依赖回退。
- 并发保护：`SIP_HANDLE_SLOTS=6` 呼叫句柄槽、`SIP_CALL_LOCK` 8 分片、UA 常驻池（`sip_ua_resident_pool`：挂机后 0.1s×5s 空闲+注册确认、返回池前清 signal events、失败销毁重建、上限 64 + TTL 1800s、批次 teardown 清空）；`SipMedia` 统计 `.last`、应答/来电有界等待、按账号分配媒体端口段避免 RTP 端口冲突。
- 蓝绿切换（`bluegreen.py`）与 SipManager 重启/恢复、R-01 长稳（24h soak 已 PASS）。

### 5.6 模拟线路测试台（Analog Rig，`app/services/analog_loop/` + `config/analog_rig.yaml`）

- 拓扑：PBX-6U board6 MIU，FXO 0-9 ↔ 本板 FXS 16-25（FXS 号码 486016-486025），每口独占应答 UA 489980-489989，模拟主叫 489992、本局 IP 主叫 489999；FXO 出局站向 16（76@）/254（79@）+ 中继配置；PEERGW 号码池 6801025–6802080。
- 控制面：设备 WebSocket(8888)+OAM 0x0584 / ESL 8021（SSH direct-tcpip）/ 设备 MySQL（CDR、号码、中继）/ SSH。
- 场景（17+）：`fxs_inbound_answer`、`fxs_inbound_callee_hangup`、`fxs_outbound_dial`、`caller_cancel`、`fxs_inbound_no_answer`、`dtmf_probe`、`ip_to_fxs`、`pri_in`、`ip_pri_out`、`sip_in_ip`、`three_party`（当前 blocked）、`tandem`、`trunk_outbound`、`trunk_inbound`、`call_forward`、`concurrent_talk`、`precheck`、`analog_loop` 等；结果 `RigResult` 含 checks/evidence/transitions/ok/blocked。
- 共享复用（批次内）：`builtin_actions` 按 (host, ssh_user) 缓存共享 rig，套件末 `cleanup_shared_rigs`；`AnalogRig` 保留 append-only 转场历史 + 每场景 `MonitorWindow` 切片（覆盖 `scenario_call_forward`、`scenario_trunk_inbound`、`_sip_inbound_via_uac` 直调路径），切片后 transitions 语义不变；`cleanup_port(p)` 逐口清理替代全局 `cleanup/hupall`；`AnalogDb` 连接池 8；CDR 按端口号码对/时间窗预过滤 + 0.25s 细网格；双向音频 gather 与 `talk_seconds` 重叠；ESL 单流加锁 + 事件按窗口/dest/通道过滤；`precheck` 逐口 gather；`fxs_outbound_dial` 共享模式释放 `occupy_below` 占用的低位端口。
- FWD 前转：`forwarding_config` 复用常驻活跃 PBX 页直调网管 JSON API（`setOneNumberConfig`/`notifyAll`），5 条车道独立页面/会话常驻，操作锁；`reload/call` 读写门控保护在途前转呼叫；OAM 重载 `to_thread` 并做公平门控（排空在途模拟呼叫且不饿死）；`phase_timings` 段级耗时证据落库（forward_close_before_open / forward_open / forward_db_verify / forward_prepare_call / forward_call_test / cleanup / cdr / total）。
- 已知设备特性：FXO 网关只接受 AMR（`external_csu` 关闭 late-negotiation/zrtp-passthru）；CDR 落库约 10s、时钟秒级偏差；FS `sleep` 单位毫秒；`pri_in` 并发两路会触发应答后 ~50ms BYE，故 `device:analog-inbound` 串行且保留应答稳定窗；数字中继 `occupy_below` 依赖低位口占满。

### 5.7 Web 自动化

- Playwright 无头 Chromium + `BrowserPool`（默认 4）；PBX 网管是单管理员会话设备（新登录踢旧会话）→ `app/core/web_session.py` 进程级可重入 Web 会话锁 + 活跃 page 复用（FWD 复用当前 PBX 页直调 API，不可用时回退自有 page）。
- `PBXPageBase.goto`：iframe 即时 `query_selector`、networkidle 5s + URL 命中直采信、登录重定向重登兜底；登录后弹层 0.1s×10 短轮询；页面方法（号码/路由/中继/告警/话单/操作日志/黑白名单/DND/备份恢复/应用/重启/标准组网/批量开户等）。
- 设备写操作后传播等待 2–3s + `notifyAll` 校验/失败兜底；表格单次 JS 回读与有界等待；Web 用例统一由 `device:web` 锁串行（阶段 -1 只读 Web/FWD 例外）。

### 5.8 容量压测（SIPp）

- `sipp-repo` catalog 的 XML 场景 + `scenario_templates/capacity_codec_matrix.yaml`（G.711A/G.729/AMR × 呼叫数）；`app/protocol/sipp_runner.py` 执行/统计。
- `scripts/capacity_sipp_load.py`：远端 runner（UAC 198.51.100.40 / UAS 198.51.100.26 / TGW 198.51.100.25 / PBX CDR 采集 + 媒体门禁），`PHASE_TRACE=1` 透传输出 `phase=<stage> ts=<epoch>` 阶段埋点（wrapper_start、codec_preflight、runner_start/end、uas_ready、sipp_run、media_gate、cdr、cleanup 等）与 JSON `timeline`；修复临时文件承接输出（防 `ssh -f`/ControlMaster 继承管道挂起）。
- 3 条容量用例（TC-PBXAUX-019/020/031）通过 `device:capacity` 独占锁串行，三编解码腿保持串行（不改变单链路负载语义）；当前实测：019 77.9s、020 400.9s、031 78.1s，3/3 PASS（exec499）。
- 决策门 C：容量 3 条拆出回归批独立验收（已实测成立），两批顺序执行时回归批 137 条 665s + 容量批 558s，未做并行重叠墙钟；rate 未改。

### 5.9 PBX 设备日志模块（`app/services/pbx_log/`）

- 数据链路：单板 `[Logger]` conf（`disp=0/1/2`、syslog 外送地址/端口，热生效）→ CSU relay（`ippbx_relay.js` 注入 `BOARD[ip]`）→ 181 Vector UDP 5514 → ES `ippbx_logs-*` → `pbx-session-aggregator` 产 `ippbx_call_sessions`；平台优先查 ES，也支持 5515 自建接收端；文件源/SSH 采集。
- 模块：`boards`（板位发现 `atca-get-board-type/id` 权威、管理网随主控槽位选择）、`probe`、`logger_conf`、`receiver`、`parser`（板卡日志解析）、`session`（跨板 UUID/call_id + Line/PcmTs ±3s 聚合）、`flow`（流程判定）、`rules`（场景正则以 `docs/design/pbx-log-scenario-matrix.md` 为准）、`analysis`、`es`、`writer`、`aggregate`。
- 数据表：`pbx_log_boards/sessions/events/findings`；API `/api/pbx-log/*`；前端 `/pbx-logs`（只读会话/事件/结论）与 `/pbx-log-switch`（按板位热更新 Logger）；验证方式 `PBX日志`。

### 5.10 证据、报告与可观测性

- 证据：`result_evidence`（逐步骤结果/断言详情/phase_timings 等）+ `evidence_assets`（截图/pcap/日志/报告等，S3/MinIO 或本地）；`evidence_store`（1.7k 行）支持流式上传、回填（含 `--discover-local` 从 pcap/sipp_logs 按窗口发现）、GC/生命周期/预签名/符号链接安全；`evidence_pool`/`evidence_scope` 批次级复用 CDR/告警采集器与 `DeviceDb`。
- 报告：`report_api`/`report_stats`/`pdf_exporter`/`xlsx_exporter`；历史批次按 `case_final` 去重聚合；`scripts/ci/case_timing_report.py` 支持离线 JSON/活库 `--execution-id`/`--export-cases`/`--capacity-log` 聚合逐条/逐步耗时 P50/P90。
- 可观测性：`MetricsMiddleware` + 业务计数（`ippbx_executions_total`、`ippbx_execution_cases_total` 等）、worker 指标快照文件合并 `/metrics`；OTLP traces（HTTP/gRPC/TLS/mTLS/重载/重试/队列）+ JSONL + Promtail/Loki；`deploy/observability/` 提供 Prometheus/Grafana/Loki/Promtail 配置与部署文档。

### 5.11 安全

- JWT 鉴权中间件（`/api/*` 默认强制，白名单 `/health`、`/api/auth/login`、文档）；`auth_enabled`/`allow_auth_disabled` fail-closed 配置校验；OIDC（Discovery/JWKS 缓存、introspection、本地用户禁用联动、共享 Redis 用户缓存 epoch + Lua/事务 CAS + pubsub 失效）；token 吊销 Redis（Lua 原子）。
- RBAC/operator scopes；设备凭据加密列与 settings 加密；SSH `known_hosts` + strict host key；CORS 白名单；依赖锁/哈希/审计脚本、`atip audit`；安全测试覆盖 OIDC/吊销/Redis 真实集成。

### 5.12 工作台 `atip`、门禁与 Loop

- `atip` CLI（`atip/cli.py`）：统一退出码语义 0 pass / 1 fail / 2 blocked / 3 invalid-input / 4 error；子命令见 §2.1；verdict JSON 落 `docs/testing/sessions/assets/`；`atip evidence` 校验会话文档必须字段/章节；`atip gate case` 用例判断门禁；`atip lease` 设备预约（锁实体 181 `/var/lock`，台账 `docs/device_lease.md` 只是视图）。
- Git 协同：方案 A「Git 事实源 + 181 受控执行」，Windows 只做本地 clone+SSH 执行/只读 SMB；pre-commit 跑 `atip check`（G-local `scripts/atip hooks install`）。
- Loop v1（`loopctl/`）：`/opt/loop` 目录契约（inbox/outbox/state）、`scripts/loop` 命令面（init/validate/status/tick/window/retry/close/show/qa-token/install-timer/prune）、tick 消费 issue→worktree 修复→门禁→ff-only 合并→选择性部署→只读 e2e→证据/回执/自动回滚；写窗口、R-01 守卫、fixer/chore 模型路由；QA 端由 Windows DSH（Playwright MCP）执行。

---

## 6. 数据模型（16 张表）

| 表 | 用途 |
|---|---|
| `devices` | 设备档案/角色/凭据（加密）/状态/配置 |
| `test_cases` | 用例（32 字段 + steps/flow/compiled/verify_method/参数/状态/设备绑定/编号） |
| `test_plans` / `test_plan_cases` | 测试方案与用例映射 |
| `test_executions` | 执行批次（batch_id/状态/触发/设备配置/计划用例 id/统计/起止时间） |
| `test_results` | 步骤与终态结果（含 `case_final` 唯一终态、状态、耗时、错误、证据指针） |
| `result_evidence` | 步骤/用例结果证据（payload JSON 等） |
| `evidence_assets` | 证据资产（类型、路径/对象存储键、大小、哈希、归属执行/用例、状态） |
| `resource_leases` | 资源租约（类型/资源 id/持有者 execution/令牌/TTL/过期） |
| `signaling_traces` | 抓包与信令解析产物 |
| `pbx_log_boards/sessions/events/findings` | PBX 日志板位/会话/事件/判定结论 |
| `settings` | 系统设置（加密值） |
| `users` | 用户/角色/禁用状态/密码哈希 |

---

## 7. 典型端到端流程（一次批量执行）

1. 用户/API/方案提交执行 → `execution_service` 建 `test_executions`（PENDING）+ 持久化 `test_case_ids` + 投递 Celery 套件任务。
2. Worker：恢复/幂等检查 → 预检（设备/能力/号码自愈/场景矩阵加载）→ 申请 `(device,资源)` 租约（冲突排队等待 + 后台续租）→ 激活批次采集池。
3. `_run_resource_scheduled` 流式调度：按相位/优先级启动用例；每用例独立 DB session/Repositories/TestContext/设备配置深拷贝/ContextVar（端口、车道、共享 rig、证据池）。
4. `TestExecutor`：步骤解析→动作执行（SIP UA/Web/SSH/SIPp/模拟线路 rig/抓包）→话机状态验证→并行采集 CDR/告警/信令/设备配置→断言/验证器判定→证据落库（截图后台化收割）。
5. 主协程串行收敛：错误明细→`case_final`→counts→checkpoint；释放资源锁；触发下一个可运行用例。
6. 套件结束：清理共享 rig/证据池/释放租约/刷新上报；前端通过 WebSocket/Redis 实时进度展示；报告/证据/导出可用；失败/中断可按 `case_final` 断点恢复。

---

## 8. 当前进展、实测数据与已知限制（评审重点）

### 8.1 最近实测状态（2026-12-19，181 真机）

- 回归批 137 条：**665s**（对 137 条基线 5662s 约 8.5×，对整轮 7592/7820s 约 11.4×/11.8×），**132 PASSED / 5 ERROR / 0 FAILED / 0 SKIPPED**，非 PASS 全部在基线 14 条不稳定集合内；126 条基线全绿全过。
- 容量批 3 条：**558s，3/3 PASS**（019 77.956s / 020 400.925s / 031 78.105s）；两批顺序分项验收，未测并行重叠墙钟。
- 单测：`atip unit` 4447 total / 4416 passed / 0 failed / 31 skipped；`atip check` pass；架构测试 8/8。
- 用例库：非废弃 270 条 = **ACTIVE 140**（flow-v1 123 + case-spec-v2 17）+ REVIEW 130（待用户审核废弃清单）；DEPRECATED 347。
- 已知不稳定/外部阻塞：14 条基线不稳（6 条持续失败多为设备 CSU/FXS 应答后 BYE、PEERGW 局数据暂改、容量远端偶发媒体门禁）；`TC-FWD-021~034`/`TC-FXS-030/033` 环境暂缓。

### 8.2 已知限制 / 尚未完成

- **硬编码与单一拓扑耦合**：`config/analog_rig.yaml` 与 `lanes.py` 大量具体号码/端口/IP/槽位；FWD 5 车道、tandem/pri_in/trunk 2 车道、PEERGW 号码池均与 6U 实验室拓扑绑定；换设备/换局点需改配置代码。
- **调度语义仍有隐式耦合**：相位 0/1/2/-1 判定依赖动作名/只读 Web 白名单/场景名；FWD 重载对呼叫面的影响靠相位隔离而非设备侧能力；`shard_port_pool()` 在 FWD 占满 0..9 时回退全端口（与注释“非 FWD 用 6..9”不一致，依赖相位隔离兜底）；分片数 `analog_shard_port_count=8` 与实际可用端口池需核对。
- **SipManager 仍是单进程单 Endpoint 分发模型**（ioqueue 64 句柄硬上限）：靠 `SIP_HANDLE_SLOTS=6`、8 分片、UA 常驻缓解，未做进程级多实例/并发分发；`SipClientPool` 未真正接线；远期中长期压测/高并发扩展受限。
- **Web 自动化单管理员会话**：同一设备 Web 业务仍串行（`device:web` + 进程级锁），虽然 FWD 复用活跃页直调 API，但 Web 用例整体并行度低；per-device 多 BrowserContext/多会话是 Phase 4 未做。
- **FWD 前转**：已做 5 车道与常驻页、免逐例 notifyAll，但单条仍受网管 3 次操作/清理（exec378 实测 total ~33s，Web 操作 + cleanup 占大头）；车道参数与用例 `case_id % 5` 绑定；no_answer 等待窗 80s。
- **容量车道**：rate 未改；三腿串行；远端 runner 仍有环境/跨日界/管道挂起等运维坑（已修日期取设备本地时间、临时文件输出）；容量批与回归批尚未并行重叠实测。
- **用例格式遗留**：仍有 structured-v1/text/case-spec 历史格式；130 条 REVIEW 待用户决定废弃；manual 桶包含不可自动化用例说明；部分用例判据/断言依赖人工审核。
- **证据一致性风险**：共享 rig 窗口切片/逐口清理/CDR 预过滤/ESL 事件过滤在真机高并发下的等价性有金丝雀与 exec497 验证，但仍有长尾并发污染风险（如 `TC-FXS-003/024/025`、`PBXROUTE-002` 单点失败曾出现）；`cleanup_port` 兜底 12s 与全局 hupall 时序、OAM 重载与在途呼叫互斥仍需持续观察。
- **测试环境限制**：Windows 本地开发无 playwright/部分轮子 DLL/符号链接权限/GBK 编码，部分脚本测试只能在 181 跑；真机侧有 CSU/FS 偶发主备/板卡恢复操作（运维注意：不要与 API/worker 并行跑 `analog_rig.py` CLI，会清 resident UA 池）。
- **规模与可维护性**：`app/services` 25k 行、`rig.py` 3.5k 行、`test_tasks.py` 2.2k 行、`assertion_engine.py` 1.8k 行，复杂度集中于少数巨型文件；`docs/handoff/CURRENT.md` 130KB、设计/状态文档与代码/实测存在个别漂移（如 Plan 中的旧预算/开关说明被后续真机修复迭代）。
- **架构优化候选**：
  1. 将车道/端口/号码/相位规则从代码下沉到 YAML 配置并做冲突校验；修正 `shard_port_pool` 回退与端口预算一致性。
  2. 资源键/锁粒度进一步从“场景+相位”收敛为“显式资源声明 + 校验”，减少只读 Web/动作白名单等隐式分支。
  3. SipManager 并发扩展（多 worker/连接池/请求并发分发）与 ioqueue 句柄预算的长期方案。
  4. Web per-device 多上下文并行（在设备会话上限实测后）。
  5. 证据与执行状态模型（`case_final` 已是唯一边界，但步骤结果/重试/证据的幂等与清理可统一为 event-sourced 或明确状态机）。
  6. 大文件拆分（rig/test_tasks/assertion_engine）、共享 rig 生命周期抽象、用例格式最终收敛与 130 条 REVIEW 清理。
  7. 容量批与回归批并行调度/拆批拍板（门 C）、FWD 号码参数化与独立车道扩展（门 D）、跨批租约租户/公平性。
  8. 可观测性和回归：执行耗时/车道/资源等待指标进一步接入 Prometheus；flaky 集管理与自动重试/归因。

### 8.3 关键配置开关（可回退）

| 开关 | 默认 | 作用 |
|---|---|---|
| `resource_scheduling_enabled` | true | 流式资源调度 + `case_final` 恢复；false 回退旧顺序→并发两阶段 |
| `analog_shared_rig` | true | 批次内共享模拟线路 rig（SSH/ESL/DB/UA 复用） |
| `analog_port_sharding` | true | 单口 analog 场景端口分片轮转（需共享 rig） |
| `analog_shard_port_count` | 8 | 分片端口数 |
| `sip_ua_resident_pool` | true | SIP UA 常驻池 |
| `max_concurrent_tests` | 20 | 最大并发用例槽位 |
| `celery_concurrency` | 16 | Celery worker 并发 |
| `sip_max_clients` | 1000 | SipManager 客户端上限 |
| `verify_policy` | strict | 验证严格策略 |
| `execute_only_active_cases` | true | 仅执行 ACTIVE 用例 |
| `case_number_self_healing` | true | 号码自动修复 |

---

## 9. 关键命令与文件速查

- 统一门禁：`scripts/atip env|check|unit|audit|front|integration|live|e2e|soak|lease|gate|flow|evidence|report|hooks`（Linux 181 `/opt/AutoTestForIPPBX`；本机 Windows 可跑离线/pytest）。
- 模拟线路 CLI：`python scripts/analog_rig.py selfcheck|run <scenario> --port N|suite|concurrent|dtmf|precheck`。
- 容量压测：`python scripts/capacity_sipp_load.py ...`；耗时报告：`python scripts/ci/case_timing_report.py --execution-id ... | --input ... | --capacity-log ...`。
- 文档入口：`docs/README.md`、`docs/project_status.md`、`docs/handoff/CURRENT.md`、`docs/memory/PROJECT_MEMORY.md`、`docs/design/refactor-case-execution-10x-20261218.md`（§12–§13 实施/真机验收）、`docs/testing/TESTING_POLICY.md`、`docs/design/flowchart-steps-design.md`、`docs/design/fxs-fxo-loop-rig-20261130.md`、`docs/design/pbx-log-module-design.md`。
- 关键代码：`app/workers/test_tasks.py`、`app/engine/case_resources.py`、`app/engine/executor.py`、`app/engine/verification.py`、`app/engine/actions.py`、`app/services/analog_loop/rig.py`、`app/services/analog_loop/lanes.py`、`app/capabilities/forwarding_config.py`、`app/capabilities/sip_terminal_plugin.py`、`app/protocol/sip/sip_manager.py`、`app/services/flow_graph/`、`app/services/assertion_engine.py`、`app/core/web_session.py`、`app/security/`、`scripts/capacity_sipp_load.py`、`atip/cli.py`。
