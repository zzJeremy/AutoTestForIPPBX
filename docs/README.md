# 文档索引

> 本目录是项目文档入口。**不移动旧文件**；新增文档在此登记，避免多 Agent 找不到。
> 状态图例：**草案**（未评审）｜**待评审**（已成型，等批准）｜**实施中**（已批准，进行中）｜**已实现**（代码已落地）｜**已被取代**（结论过期，仅留历史，顶部有指向）｜**历史**（审计/计划类记录，不再维护）｜**参考**（资料、模板、外部输入，不是方案）

## 新会话阅读顺序

1. `../AGENTS.md`、`../ASSISTANT.md` — 规则与硬性约束
2. [handoff/CURRENT.md](handoff/CURRENT.md) — 上一端刚做了什么、当前活跃目标
3. [project_status.md](project_status.md) — 里程碑与整体进度（**状态唯一事实源**）
4. [dev_plan.md](dev_plan.md) — 待办与决策日志
5. 按任务进入对应设计文档（见"设计与决策"）

### 三个状态文档的分工

| 文档 | 职责 | 时效 | 谁维护 |
|---|---|---|---|
| [project_status.md](project_status.md) | 里程碑、进度、活跃任务的**结论** | 随阶段更新 | Git 事实源，`scripts/save-memory.sh` 同步到 Memory |
| [handoff/CURRENT.md](handoff/CURRENT.md) | 最近一轮的**过程**：提交号、证据路径、未竟事项 | 每轮会话更新 | 当前执行的 Agent |
| [memory/PROJECT_MEMORY.md](memory/PROJECT_MEMORY.md) | 跨 Agent 的**提炼经验**（踩坑、口径） | 有新经验即更新 | 各 Agent 提炼后写入 |

冲突时以 `project_status.md` 为准；发现冲突请修正 `handoff/CURRENT.md`。

## 协同与规则

| 文档 | 说明 |
|---|---|
| [../COLLABORATION.md](../COLLABORATION.md) | 多 Agent/多模型协同规则（方案 A：Git 事实源 + 181 受控执行） |
| [../AGENTS.md](../AGENTS.md) | 项目 Agent 规则、局域网资产索引、硬性规则 |
| [../ASSISTANT.md](../ASSISTANT.md) | Assistant/项目技术栈与测试策略 |
| [testing/TESTING_POLICY.md](testing/TESTING_POLICY.md) | 测试分层、边界、判据、证据模板 |
| [handoff/CURRENT.md](handoff/CURRENT.md) | 当前交接状态（最新） |
| [memory/PROJECT_MEMORY.md](memory/PROJECT_MEMORY.md) | 跨 Agent 共享项目记忆（提炼版） |

## 状态与跟踪

| 文档 | 说明 |
|---|---|
| [project_status.md](project_status.md) | 项目状态（唯一事实源） |
| [dev_plan.md](dev_plan.md) | 开发计划 |
| [bug_tracker.md](bug_tracker.md) | 缺陷跟踪（唯一写入点） |
| [gate_backlog.yaml](gate_backlog.yaml) | 门禁固化台账（三态封闭，B1–B17） |
| [gate_prose_inventory.md](gate_prose_inventory.md) | AGENTS/COLLABORATION 规则可转检查盘点 |
| [gate_baseline_plan.md](gate_baseline_plan.md) | M3 基线燃尽计划（ruff+noqa 合并计量） |
| [device_lease.md](device_lease.md) | 设备预约台账（锁实体在 /var/lock，台账只是视图） |
| [automation_workflow.md](automation_workflow.md) | 自动化工作流 |
| [user_manual.md](user_manual.md) | 用户手册 |
| [reports/2026-12-04-project-review.md](reports/2026-12-04-project-review.md) | 全项目梳理与架构评审（2026-12-04，含模块进度/联动/文档一致性/选型建议） |
| [reports/2026-12-15-module-review-and-execution-optimization.md](reports/2026-12-15-module-review-and-execution-optimization.md) | 全模块设计完备性审查与用例执行核心流程优化（2026-12-15，含本轮实测基准/门禁证据） |

## 测试记录（`docs/testing/`）

| 文档 | 状态 | 说明 |
|---|---|---|
| [testing/TESTING_POLICY.md](testing/TESTING_POLICY.md) | 现行 | 测试策略与判据 |
| [testing/baseline-a8cbf32-2026-11-24.md](testing/baseline-a8cbf32-2026-11-24.md) | 历史 | 基线记录 |
| [testing/full-validation-2026-11-24.md](testing/full-validation-2026-11-24.md) | 历史 | 全量验证记录 |
| [testing/refactor-changelist-2026-11-23.md](testing/refactor-changelist-2026-11-23.md) | 历史 | 重构变更清单 |
| [testing/refactor-test-checklist-2026-11-23.md](testing/refactor-test-checklist-2026-11-23.md) | 历史 | 重构测试清单 |
| [testing/refactor-test-guide-2026-11-23.md](testing/refactor-test-guide-2026-11-23.md) | 历史 | 重构测试指南 |
| [testing/用例管理模块假绿根因与重设计输入-20261128.md](testing/用例管理模块假绿根因与重设计输入-20261128.md) | 历史 | 假绿根因诊断（仅诊断）；修复方案见 `design/case-scenario-redesign-20261128.md` |
| [testing/plans/2026-11-30-executable-regression.md](testing/plans/2026-11-30-executable-regression.md) | 实施中 | 可执行用例（22 条 ACTIVE 结构化/spec）真机回归方案 |
| [testing/sessions/](testing/sessions/) | 持续追加 | 测试会话记录（按日期/Agent 建文件） |
| [testing/sessions/2026-11-27-opencode-pbx-testcase-redesign.md](testing/sessions/2026-11-27-opencode-pbx-testcase-redesign.md) | 历史 | PBX 测试用例重设计证据（最终 167 条，校验 0 错误） |
| [testing/sessions/2026-11-28-opencode-pbx-log-module.md](testing/sessions/2026-11-28-opencode-pbx-log-module.md) | 历史 | PBX 设备日志模块：单测/门禁 + ES 真实数据 30 通流程判定 + conf 只读实测 |
| [testing/sessions/2026-11-30-fxs-fxo-loop-rig-p0.md](testing/sessions/2026-11-30-fxs-fxo-loop-rig-p0.md) | 历史 | FXS/FXO 环回测试台 P0 摸底 |
| [testing/sessions/2026-11-30-fxs-fxo-loop-rig-p1.md](testing/sessions/2026-11-30-fxs-fxo-loop-rig-p1.md) | 历史 | FXS/FXO 环回 P1：3 口 12/12、10 口 40/40 |
| [testing/sessions/2026-11-30-fxs-fxo-loop-rig-p2.md](testing/sessions/2026-11-30-fxs-fxo-loop-rig-p2.md) | 历史 | FXS/FXO 环回 P2：10 路并发+串音、通话中 DTMF/来显 |

交接记录（按会话）在 [handoff/sessions/](handoff/sessions/)。

## 设计与决策

### 双端 Loop 开发（DSH 实测 × opencode 修复）

| 文档 | 状态 | 说明 |
|---|---|---|
| [design/loop-dev-design-20261216.md](design/loop-dev-design-20261216.md) | 实施中（v1 已落地，真实闭环 2026-12-16；D16 模型路由 2026-12-17） | 181 opencode 修复 ↔ Windows DSH Playwright MCP 实测的 loop 方案：DSH 外环（Playwright MCP + ssh 问题单/复测）、`/opt/loop` 契约、`loopctl` 编排与写窗口/lease/选择性部署、证据与度量、Phase 0–3 及待确认决策 D1–D16。v1（Trae CN 版）见 git `b9efde38` |
| [loop/README.md](loop/README.md) | 已实现（v1） | Loop v1 契约与运行手册：`/opt/loop` 目录、issue/round/retest/result/receipt/release 六份 schema、`scripts/loop` 命令面、写窗口/lease/R-01 守卫、一次修复轮 11 步、DSH QA SOP、模型路由（fixer=Go `deepseek-v4.1-flash` / chore=OpenRouter 免费）、实测记录与已知限制 |
| [prompts/loop-tester.md](prompts/loop-tester.md) | 实施中 | DSH QA 外环提示词：Playwright MCP 只读实测、token 注入、轮次与证据落盘、`tick` 触发与复测 |
| [prompts/loop-fixer.md](prompts/loop-fixer.md) | 实施中 | opencode 修复内环提示词：任务卡/结果契约、允许目录与禁止事项、测试弱化禁令 |
| [prompts/loop-triage.md](prompts/loop-triage.md) | 实施中 | Loop 人工分诊指南：blocked/needs_human/rejected/复测失败/回滚处置 |

### 架构决策记录（`docs/adr/`）

| ADR | 状态 | 说明 |
|---|---|---|
| [design/risk-remediation-plan-20261215.md](design/risk-remediation-plan-20261215.md) | 待评审 | R-01/R-03/R-06 长期风险拆分整改设计（分阶段方案/测试/DoD） |
| [design/observability-deployment.md](design/observability-deployment.md) | 已实现 | Prometheus/Grafana/Loki/Promtail 与 OTLP traces/metrics 部署说明 |
| [design/evidence-storage-s3.md](design/evidence-storage-s3.md) | 已实现 | R-06 证据 S3/MinIO 存储、流式/回填/GC/lifecycle/smoke 运维说明 |
| [design/multi-platform-build.md](design/multi-platform-build.md) | 待评审 | R-10 多平台 wheelhouse 可行性探测结果与阻塞清单 |
| [design/bluegreen-sip-cell.md](design/bluegreen-sip-cell.md) | 已实现（离线） | R-01-B SipManager 蓝绿 cell 切换工具与运行手册 |
| [adr/001-unix-socket-ipc.md](adr/001-unix-socket-ipc.md) | 已接受 | FastAPI 与 SipManager 走 Unix Socket IPC |
| [adr/002-mock-mode-design.md](adr/002-mock-mode-design.md) | 已接受 | Mock 模式的适用边界 |
| [adr/003-pjsip-client-modular-design.md](adr/003-pjsip-client-modular-design.md) | 已接受 | PJSIP 客户端模块化 |
| [adr/004-case-scenario-template.md](adr/004-case-scenario-template.md) | 已接受 | 用例场景模板 + AI 拆分协议 + 证据门禁 |

### 用例与步骤编排（当前主线）

| 文档 | 状态 | 说明 |
|---|---|---|
| [design/flowchart-steps-design.md](design/flowchart-steps-design.md) | **已实施**（v2，2026-12-01） | 测试步骤图形化 P1 方案：NL/步骤列表/流程图三视图同级自动同步、`flow-v1` IR、断言节点、拖拽编辑、编译 structured-v1、失败定位、9 处引擎接线、导入导出适配、分期与工作量 |
| [design/case-scenario-redesign-20261128.md](design/case-scenario-redesign-20261128.md) | 实施中（P0 与试点完成） | 用例管理重设计：场景模板 + AI 拆槽 + 确定性编译 + 证据门禁（ADR-004） |
| [design/structured-steps-design.md](design/structured-steps-design.md) | 已实现 | `structured-v1` 结构化步骤格式；代码 `app/engine/step_flow.py` |
| [design/flow-v1-implementation.md](design/flow-v1-implementation.md) | 已实现 | flow-v1 实施说明：模块地图、与方案的差异（`and`/措辞保留/C12 投影/loop body）、API、9 处引擎接线、导入导出与迁移、验收测试 |
| [design/flow-editor-slot-insertion.md](design/flow-editor-slot-insertion.md) | 实施中（2026-12-07） | flow-v1 编辑器借鉴 q-pbx 的 slot 插入：列表行间插入点、面板搜索、两步点击；不替换 Vue Flow/IR，不复制 AGPL 代码 |
| [design/case-authoring-v3.md](design/case-authoring-v3.md) | 已实现（2026-12-05） | 用例工作台：flow-v1 单一事实源、机器门禁+例外评审、批量补断言/检查/批准、作者队列 |
| [design/steps-dual-track-retire.md](design/steps-dual-track-retire.md) | **已被取代** | steps JSON 双轨收敛；"test_steps 唯一事实源"的结论已被 structured/case-spec/flow 推翻 |
| [design/test-plan-design.md](design/test-plan-design.md) | 已实现 | 测试计划设计 |
| [design/case-device-binding-design.md](design/case-device-binding-design.md) | 已实现 | 用例与设备绑定 |
| [design/scenario-matrix-20261129.md](design/scenario-matrix-20261129.md) | 已实现（V1） | 固定场景映射表：呼叫路径 × 流程 × 观察点 |
| [design/scenario-matrix-coverage-pbx-20261129.md](design/scenario-matrix-coverage-pbx-20261129.md) | 参考 | 场景矩阵覆盖报告 |
| [design/test-scenario-matrix-20261130.md](design/test-scenario-matrix-20261130.md) | 待评审 | 测试场景矩阵 |
| [design/scenario-templates-draft/](design/scenario-templates-draft/) | 草案 | 场景模板 YAML 草稿（SIP 注册/基本呼叫/取消/中继/IMS 出局） |
| [design/ai-case-planning-kit/](design/ai-case-planning-kit/) | 参考 | AI 用例规划包：plan schema、矩阵、模板、校验脚本、prompt |

### 设备与对局测试

| 文档 | 状态 | 说明 |
|---|---|---|
| [design/fxs-fxo-loop-rig-20261130.md](design/fxs-fxo-loop-rig-20261130.md) | 实施中（P0/P1 完成，P3 真机 PASS 2026-12-01） | FXS 自动化测试方案：FXO 当机器人话机 + 两通耦合呼叫 + CDR 判据 |
| [design/sip-protocol-interop-test-design-20261128.md](design/sip-protocol-interop-test-design-20261128.md) | 实施中 | SIP 协议一致性（A 组）与对接兼容性（C 组）用例设计 |
| [design/ims-133-parameter-request.md](design/ims-133-parameter-request.md) | 参考 | 第二套 IMS 对接参数请求单 |
| [design/IMS-133参数采集结果_2026-11-28.md](design/IMS-133参数采集结果_2026-11-28.md) | 参考 | IMS 对接参数采集结果 |
| [design/local-lab-peer-parameters-20261128.md](design/local-lab-peer-parameters-20261128.md) | 参考 | 本地配合局参数 |
| [design/sipp-scenarios/](design/sipp-scenarios/) | 参考 | SIPp XML 场景（注册、UAC/UAS、486、hold 等） |
| [design/pbx-log-module-design.md](design/pbx-log-module-design.md) | 已实现并部署（2026-11-29） | PBX 设备日志模块：混合采集、板位/解析/流程判定/证据固定/API |
| [design/pbx-log-module-matrix.md](design/pbx-log-module-matrix.md) | 参考 | PBX `[Logger]` 模块开关 → 呼叫类型/阶段 → 分级档位矩阵（只读探索结论） |
| [design/pbx-log-scenario-matrix.md](design/pbx-log-scenario-matrix.md) | 参考 | PBX 全量开关真机场景映射：SIP/PRI/SS7/TUP/FXS |

### 平台与工作台

| 文档 | 状态 | 说明 |
|---|---|---|
| [design/workbench-design-autotest-for-ippbx.md](design/workbench-design-autotest-for-ippbx.md) | 实施中（已评审修订 2026-11-26） | 开发工作台 v1.1：atip CLI / 三级门禁 / 门禁固化 / loop 工程 |
| [design/refactor-plan-2026-11-23.md](design/refactor-plan-2026-11-23.md) | 实施中 | 全模块重构计划；验证见 `testing/full-validation-2026-11-24.md` |
| [design/execution-monitor-redesign-2026-07-22.md](design/execution-monitor-redesign-2026-07-22.md) | 已实现 | 执行监控页重设计 |
| [design/pjsip-client-design.md](design/pjsip-client-design.md) | 参考 | PJSIP 客户端规划层结构设计（依据 ADR-003） |
| [design/PJSIP并发_进程级隔离_完整设计文档.md](design/PJSIP并发_进程级隔离_完整设计文档.md) | 参考 | 多 SipManager 进程级隔离架构 |
| [design/adr-0001-mock-plugins.md](design/adr-0001-mock-plugins.md) | 参考 | 早期 ADR 草稿；**位置应在 `adr/`**，与 ADR-002 相关，待归并 |
| [design/plan-template.md](design/plan-template.md) | 现行模板 | Plan 标准模板（ASSISTANT.md 规定所有 Plan 必须使用） |
| [design/refactor-case-execution-10x-20261218.md](design/refactor-case-execution-10x-20261218.md) | 实施中（Phase 0–3 离线实现 2026-12-18；T-004 门 C / T-005 181 真机验收待执行） | 真机 140 条 ACTIVE 整轮 10 倍加速重构 Plan：四路审计证据、流式资源调度、共享 rig/UA 常驻复用、容量决策门 C、验收与风险；实施记录见 §9/§12 |

### 历史记录（不再维护）

| 文档 | 说明 |
|---|---|
| [design/总体改进方案 v2（定稿）.md](<design/总体改进方案 v2（定稿）.md>) | 全项目代码审核与总体改进方案 v2（基线 `a8cbf32`） |
| [design/总体改进方案 v2 执行设计与步骤.md](<design/总体改进方案 v2 执行设计与步骤.md>) | 上述方案的执行设计 |
| [design/comprehensive-audit-2026-07-22.md](design/comprehensive-audit-2026-07-22.md) | 全模块审核 |
| [design/sprint-h-refactor-plan-2026-07-22.md](design/sprint-h-refactor-plan-2026-07-22.md) | Sprint H 重构计划 |
| [design/bugfix-plan-20260701.md](design/bugfix-plan-20260701.md) | 早期批量修复计划 |
| [design/bugfix-infra-002-sipmanager-crash-2026-07-13.md](design/bugfix-infra-002-sipmanager-crash-2026-07-13.md) | INFRA-002 SipManager 崩溃修复方案（已修复） |
| [design/概要设计文档_GLM5.2_20260624.md](design/概要设计文档_GLM5.2_20260624.md) | 外部输入：概要设计 |
| [design/详细设计文档_GLM5.2_20260624.md](design/详细设计文档_GLM5.2_20260624.md) | 外部输入：详细设计 |
| `design/中国移动标准_测试用例_all*.xlsx`（3 个版本） | 数据文件，不是设计文档；按"不移动旧文件"规则原地保留 |

### 其它目录

| 路径 | 说明 |
|---|---|
| [prompts/](prompts/) | 代码审查/缺陷修复/功能实现/重构提示词 |
| [reports/](reports/) | 报告产物 |
| [web_automation/](web_automation/) | Web 自动化相关文档 |
| [pbx/](pbx/) | PBX 研发过程资料（设计/测试/验收规范），含[测试用例重设计说明](pbx/测试用例重设计说明.md) |

## 能力资产（仓库内）

| 路径 | 说明 |
|---|---|
| [../references/agents/README.md](../references/agents/README.md) | Agent 适配索引 |
| [../references/skills/INDEX.md](../references/skills/INDEX.md) | Skills/专家资产索引 |
| [../references/agent-capability-usage.md](../references/agent-capability-usage.md) | Agent 能力使用说明 |
| [../references/mcp-181.md](../references/mcp-181.md) | 181 MCP 参考 |
| [../references/experts/](../references/experts/) | 专家包（sipp-expert 等） |

## 维护规则

- 新增文档后在本索引登记，**状态列必填**（取值见顶部图例）。
- 文档结论被后续文档推翻时：在**原文顶部**加"已被取代"并指向新文档，索引状态同步改为"已被取代"；不删除原文。
- 不搬迁旧文件；如需迁移，先在索引写明旧路径 -> 新路径，并保留过渡说明。
- 测试记录写 `docs/testing/sessions/`；交接写 `docs/handoff/sessions/`。
- 文件名约定：日期后缀统一 `YYYYMMDD`（如 `-20261128`）；不含空格；中文或英文均可但同一系列保持一致。存量不符合的不改名，仅约束新文件。
- 状态取值发生歧义时，以 `project_status.md` 为准并在本文档修正。
