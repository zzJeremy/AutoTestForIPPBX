# AutoTestForIPPBX — IPPBX 自动化测试平台 v2.0

面向 IPPBX（基于 SIP 协议的 IP 语音交换机）的自动化回归测试平台，覆盖 SIP 信令测试、补充业务验证、中继对接测试、CDR 话单校验、SSH/Web 网管操作、PBX 设备日志与场景矩阵等能力。

> 本文数字口径：2026-12-04 评审实跑 + 2026-12-05 只读核对。可复现命令与证据见
> `docs/reports/2026-12-04-project-review.md`；状态唯一事实源为 `docs/project_status.md`。

## 技术栈

- **后端**：Python 3.12 + FastAPI + SQLAlchemy 2.0（async）
- **前端**：Vue 3 + TypeScript + Vite + Naive UI + ECharts + Vue Flow（流程图编辑）
- **任务队列**：Celery + Redis
- **SIP**：PJSIP 2.17（pjsua2 SWIG 绑定）— 通过 Unix Socket IPC 通信
- **数据库**：PostgreSQL（asyncpg）+ IPPBX MySQL（CDR 话单采集，aiomysql）
- **抓包**：tcpdump + tshark
- **Web 自动化**：Playwright（无头 Chromium）

## 架构

```
浏览器 ──HTTP/WSS──► Nginx ──► FastAPI :8003 ──Unix Socket──► SipManager (systemd)
                                    │                              │
                                    ├── Celery Worker (Redis)      └── SipUserAgent × N (pjsua2)
                                    ├── WebSocket (实时推送)              ├── SipAccount (注册)
                                    └── PostgreSQL + Redis               ├── SipCall (呼叫控制)
                                                                         ├── SipDtmf (DTMF 三模式)
                                                                         ├── SipSupplementary (补充业务)
                                                                         └── SipEventBridge (事件桥接)
```

### SIP 双模式

| 模式 | 实现 | 用途 |
|------|------|------|
| PJSIP 模式 | SipManager → SipUserAgent (pjsua2) | 完整 SIP 功能：注册/呼叫/DTMF/补充业务/媒体 |
| UDP 探针模式 | SipUdpClient（纯 Python，零依赖） | 降级回退：仅 register/call/hangup/answer/unregister |

### 能力插件（注册 10 个）

| 插件 | 职责 | 实现状态 |
|------|------|----------|
| SipTerminalPlugin | SIP 终端管理（注册/呼叫/DTMF/前转） | ✅ 完整实现（PJSIP + UDP 回退） |
| PBXWebPlugin（WebPagePlugin 回退） | PBX/IPPBX Web 网管自动化（Playwright） | ✅ 完整实现；48 个页面对象 |
| SshPlugin | SSH 远程命令执行、告警/系统工具查询 | ✅ 完整实现（含命令注入防护） |
| SignalingTracePlugin | 抓包与信令解析（tcpdump/tshark） | ✅ 已注册；缺依赖明确失败，不伪造信令/PCAP |
| SippPlugin | SIPp 压力测试适配器 | ✅ 完整实现（需 /opt/sipp/sipp） |
| IvrPlugin | IVR 自动总机检测（F701–F704） | ✅ 已注册（动作覆盖欢迎语/按键路由/超时/无效键） |
| SecurityAuditPlugin | 安全配置核查（F601–F604） | ✅ 已注册（部分子项返回 unsupported/partial，见已知限制） |
| RoutingPlugin | 路由/信令网关配置（F306/F307） | ✅ 已注册（配置类；不含数字中继信令仿真） |
| SipTrunkPlugin | SIP 中继模拟 | ⚠️ 纯内存模拟，无真实 SIP 交互 |
| E1TrunkPlugin | E1 中继告警注入 | ⚠️ 纯内存模拟，无硬件交互 |

> 另有 `ForwardingConfig` 前转 Web 配置工具（非插件），驱动 Web 网管动作。

## 目录结构

| 路径 | 说明 |
|------|------|
| `app/` | 后端应用（266 个 .py，约 77,455 行） |
| `app/api/` | REST API 路由（101 个路由装饰器 / 运行态 103 条 path） |
| `app/engine/` | 测试引擎（executor、step_resolver、assertion_engine、plugin_registry、capacity_guard） |
| `app/protocol/sip/` | SIP 协议栈（16 个模块，M1–M8 架构） |
| `app/capabilities/` | 能力插件（注册 10 个） |
| `app/services/` | 业务服务（testcase_io、verify_service、flow_graph、test_plan、analog_loop、pbx_log 等） |
| `app/services/verifiers/` | 验证器（sip_signal、cdr、rtp、ssh、web、alarm、phone_status、analog） |
| `app/models/` | 数据模型（15 张表：test_cases / test_results / devices / pbx_log_* 等） |
| `app/repositories/` | 数据仓库层（13 个 Repository 实例） |
| `app/workers/` | Celery 异步任务 |
| `app/events/` | Redis PubSub 事件总线 |
| `app/scenarios/` | 旧场景类（生产零引用；2026-12-05 批次清理中，见 bug_tracker F-09） |
| `web/` | 前端 Vue 3 应用（16 条路由 / 19 个视图组件 / 48 个页面对象） |
| `tests/` | 测试（185 个文件，2,583 个 test 函数） |
| `test_scenarios/` | E2E 测试脚本 + SIPp XML 场景 |
| `testcase_template/` | 用例 JSON 模板/历史快照；**执行事实源是数据库**（见 F-12） |
| `docs/` | 项目文档（设计、ADR、计划、缺陷跟踪、评审） |
| `config/` | 运行时配置（settings.yaml） |
| `scripts/` | 部署和运维脚本（统一入口 `scripts/atip`） |
| `alembic/` | 数据库迁移脚本（22 个 revision，单 head `d0e1f2a3c4b5`） |

## 快速开始

```bash
# 安装依赖
pip install -r requirements.txt

# 数据库迁移
alembic upgrade head

# 启动后端（开发模式）
source venv/bin/activate
uvicorn app.main:app --reload --port 8003

# 启动 SIP 管理器（独立进程）
python -m app.protocol.sip.sip_manager

# 启动 Celery Worker
celery -A app.workers.celery_app worker --concurrency=4 -l info

# 运行测试
pytest -xvs
```

前端开发：

```bash
cd web
npm install
npm run dev
```

统一工作台入口（推荐）：

```bash
./scripts/atip env      # 环境自检
./scripts/atip check    # ruff + 架构分层
./scripts/atip unit     # 后端单测
./scripts/atip front all # 前端 unit/type/build
./scripts/atip gate case <用例库.json|.xlsx>  # 用例判据门禁
```

## 测试与门禁（2026-12-05 实跑）

| 层级 | 数量 | 说明 |
|------|------|------|
| 后端单元测试 | 3,157 total / 3,126 passed / 0 failed / 31 skipped | `atip unit` |
| 前端单元测试 | 148 | Vitest（18 个测试文件） |
| SIP 协议测试函数 | 555 | `tests/protocol` |
| Playwright | 93 | 安全子集 E2E |
| 静态门禁 | pass | `atip check`：ruff 0、架构分层 8/8 |
| 依赖审计 | pass | `atip audit`：113 个包，0 漏洞；密钥扫描 0 命中 |

> 测试数量会随提交变化；以 `atip unit` / `atip front all` 实跑输出为准。

## 用例库现状（2026-12-05 只读核对）

数据库共 **617 条**用例：**ACTIVE 155 / REVIEW 115 / DEPRECATED 347**。
步骤格式：text 461 / structured-v1 73 / flow-v1 61 / case-spec-v2 22。

**155 条 ACTIVE ≠ 155 条有效可执行**：

| 类别 | 数量 | 说明 |
|------|------|------|
| ACTIVE structured-v1 | 73 | `validate_steps_structured` 全部通过，当前最可信的可执行集合 |
| ACTIVE case-spec-v2 | 18 | 已审批，有断言/证据 |
| ACTIVE text | 60 | 全部含 warn，合计 307 条（`unknown_action` 262、`param_build_error` 45） |
| ACTIVE flow-v1 | 4 | TC-FLOW-001/002/003/011 已审批；其余 57 条 REVIEW（8 阻断、49 待批） |
| flow 断言覆盖 | 61/61 | 2026-12-05 自动补 126 个断言候选 |

模块覆盖缺口：告警验证、安全配置、系统工具、路由呼叫、自动总机 **均为 0 条 ACTIVE**。

## 2026-12-05 修复批次

> 状态：**已落地并回归（2026-12-05）**。本批次目标不是加功能，而是收敛"证据可信度"与"用例可执行口径"。

| 工作流 | 内容 | 验收口径 |
|--------|------|----------|
| 1. 证据完整性 | 注册失败不再记 PASSED/SKIPPED；`mark_registered` 仅在 `registered=True`；`_default_status_check` 检查返回值 | 构造注册失败用例，报告该步为 FAILED；补单测 |
| 2. 统一动作契约 | 动作表下沉单一来源，`step_resolver` / `step_flow` / 前端调色板派生 | 两表相等测试；flow 调色板覆盖全部允许动作 |
| 3. 统一验证方式契约 | `/dropdowns` 下发 `verify_method`，前端去静态副本 | 后端白名单 ⊆ 前端选项；73 条「模拟线路」可显示/保存/回读 |
| 4. 用例编写 v3 | flow-v1 为规范格式；批量从 `verify_method`+`expected_result` 派生断言候选 | 49/49 生成候选；人工确认后至少 12 条可激活 |
| 5. 用例工作台 | 批量派生断言 / 机器检查 / 审批激活（`/workbench`） | 评审后可一键审批；无断言禁止 REVIEW→ACTIVE（C8） |
| 6. 文档事实源 | README / project_status / 需求文档 §4 / bug_tracker / dev_plan / user_manual 对齐 | 头部日期与数字可由脚本复核；不再保留旧版测试/插件/页面数量 |

## 已知限制（如实口径）

- **T.38 传真**：仅完成 SDP 协商；非空传真数据会抛 `NotImplementedError`（`app/protocol/sip/sip_media.py:618-641`），不具备端到端传真能力。
- **数字中继信令**：平台不仿真 SS7/PRI/R2/FXO；`SipTrunkPlugin` / `E1TrunkPlugin` 是纯内存模拟。真实数字信令只能经外部 PEERGW 矩阵验证，不能作为平台内真信令证据。
- **流程图审批缺口**：61 条 flow 已全部有断言；4 条已激活（TC-FLOW-001/002/003/011），49 条零阻断待批量批准、8 条仍阻断。
- **文本用例告警**：60 条 ACTIVE text 共 307 条 warn 级步骤问题（262 `unknown_action`、45 `param_build_error`），执行覆盖不完整。
- **安全配置子项**：F601–F604 部分子项（默认组/admin 保护回读、WS/WSS、白名单 enforcement）仍返回 unsupported/partial。
- **通话中能力**：FXS 环回台的通话中 DTMF 与三方拍叉受能力/拓扑限制，仍 blocked。
- **长期稳定性**：24h SIP soak 曾通过（历史记录见归档），但 100 路真实并发历史上限 85/100；pjsua2 keepalive 无上界（R-01），需先修再重跑。
- **F104 汇接 / 完整视频**：仅部分实现，未端到端验收。

## 说明

- `web/node_modules/`、`pjproject-2.17/`、`references/*.pdf` 等
  体积较大的第三方源码与二进制资料已通过 `.gitignore` 排除。
- 项目详细规范见 `ASSISTANT.md`。
- 架构决策记录见 `docs/adr/`。
- 开发计划与进度见 `docs/dev_plan.md` 和 `docs/project_status.md`。
- 开放缺陷见 `docs/bug_tracker.md`；2026-12-05 前的历史台账见 `docs/bug_tracker_archive.md`。

## License

见 [LICENSE](LICENSE)。
