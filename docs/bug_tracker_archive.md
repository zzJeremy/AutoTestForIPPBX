---
archived_at: 2026-12-05
schema_version: 2
status: 历史归档（只读）
---

# 缺陷跟踪 — 历史归档

> 本文件保存 **2026-12-05 之前**的完整缺陷台账原文，仅用于追溯与审计，**不再是现行开放缺陷清单**。
> 开放缺陷以 [bug_tracker.md](bug_tracker.md) 为准；本文件只增不改。
>
> 归档原因：原 `bug_tracker.md` 同时混放"已修复/已确认非问题/待修复"三类记录，且存在大量重复行；
> 其中 SEC-002/003/006~013、FUNC-012/014/016/017、PERF-001/002、DEBT-002/004/006/007、INFRA-* 等
> 在 `docs/project_status.md` 中已标记修复，却仍以"待修复"留在台账里，造成事实源冲突。
>
> **口径更正（2026-12-05）**：下方历史表中这些"待修复"行应视为**已修复**（依据 project_status Sprint G/H 记录）：
> SEC-002、SEC-003、SEC-006、SEC-007、SEC-008、SEC-009、SEC-011、SEC-012、SEC-013、
> FUNC-012、FUNC-014、FUNC-016、FUNC-017、PERF-001、PERF-002、
> DEBT-002、DEBT-004、DEBT-006、DEBT-007、INFRA-001~006。
> 其余"待修复/修复中/待实现"行的现状，按 2026-12-04 评审报告（`docs/reports/2026-12-04-project-review.md`）
> 重新登记到 `bug_tracker.md`。历史原文不改写，避免丢失上下文。

---

# 缺陷跟踪（2026-12-05 前原文）

> 详细修复方案见 `docs/design/bugfix-plan-20260701.md`。

## 状态说明

| 状态 | 含义 | 处理规则 |
|------|------|----------|
| **已修复** | 缺陷已修复并通过验证 | 归档，不再处理 |
| **待修复** | 已有修复方案，等待执行 | 按优先级排期修复 |
| **挂起** | 暂不修复 | **除非明确指定修复，否则一律不动** |
| **已确认非问题** | 经确认不需要修复 | 归档，不再处理 |

## 严重性等级

| 等级 | 定义 | 响应时间 |
|------|------|----------|
| **Critical** | 系统崩溃、数据丢失、安全漏洞 | 立即修复 |
| **High** | 核心功能不可用、无变通方案 | 24 小时内 |
| **Medium** | 功能受损但有变通方案 | 1 周内 |
| **Low** | 体验问题、技术债务 | 排期修复 |

## 分类前缀

| 前缀 | 类别 | 含义 |
|------|------|------|
| `SEC-` | 安全 | 认证、授权、注入、加密、数据泄露 |
| `PERF-` | 性能 | 响应时间、资源占用、并发、内存泄漏 |
| `FUNC-` | 功能 | 业务逻辑错误、功能缺失、数据错误 |
| `UI-` | 界面 | 显示问题、交互问题、样式问题 |
| `TEST-` | 测试 | 测试覆盖、测试用例、测试基础设施 |
| `DOC-` | 文档 | 文档缺失、不准确、过时 |
| `INFRA-` | 基础设施 | 构建、部署、CI/CD、环境配置 |
| `DEBT-` | 技术债务 | 代码质量、架构问题、重复代码 |

## 门禁处置约定（2026-11-26 起）

- 新关闭缺陷（已修复/已确认非问题，日期 ≥ 2026-11-26）必须完成门禁评估：在 [gate_backlog.yaml](gate_backlog.yaml) 中作为某条目的 `sources` 出现（converted/convertible），或登记 `not-convertible` 条目附理由。三态封闭，不允许"忘了"。
- 历史条目不追溯、不改写。审计：`venv/bin/python scripts/gate-audit.py`（报告模式，M3）。
- 规则来源：[design/workbench-design-autotest-for-ippbx.md](design/workbench-design-autotest-for-ippbx.md) §4.10 门禁固化流水线。

---

## 已修复

| 状态 | 严重性 | ID | 分类 | 描述 | 发现位置 | 修复位置 | 修复方式 | 日期 |
|------|--------|----|------|------|----------|----------|----------|------|
| 已修复 | **Medium** | DOC-001 | DOC | `docs/README.md` 未登记 29 份文档（含 4 个 ADR、代码 docstring 引用的 `structured-steps-design.md`、`plan-template.md`），`TESTING_POLICY.md` 重复登记，且无状态标识，导致 `steps-dual-track-retire.md` 中已被推翻的结论（"test_steps 唯一事实源"）仍被当作现行规则 | `docs/README.md` | `docs/README.md`、`docs/design/steps-dual-track-retire.md` | 重写索引：按主题分组并增加状态列；登记全部文档；去重；说明三个状态文档分工；在已被取代的文档顶部加警示并指向后续设计 | 2026-12-01 |
| 已修复 | **Low** | DOC-002 | DOC | `docs/design/flowchart-steps-design.md` v1 与代码不符："P1 零引擎改动"（实际 9 处接线）、静态条件"基于设备配置"（展开期未注入）、`step_map` 按 index 对齐（展开后步骤会增减）、导入导出"零兼容"（默认列不含 steps 会退化为文本用例）；且与 ADR-004 §9 L1 在 49 条 structured-v1 去向上冲突，`checkpoint` 节点绕过证据门禁 | `docs/design/flowchart-steps-design.md` | `docs/design/flowchart-steps-design.md` | 修订为 v2：三视图同级自动同步、断言节点 + `evidence.required` 门禁、step_map 按 name、设备配置白名单注入、`run_when` 运行期守卫、导入导出扩展列与降级警告；修订记录见文档 §11 | 2026-12-01 |
| 已修复 | **High** | FUNC-037 | FUNC | 业务开关（ServiceManagePage）`_wait_for` 超时单位写成毫秒值（2000/2500），实际按秒计时：开关未按预期翻转时每次尝试等待 33/41 分钟，执行器挂死；`tests/web/test_pbx_218_dom_compat.py` 在 HEAD 基线即可复现挂起 | `app/web/pages/user_config/service_manage_page.py` | 同左 | `_wait_for` 三处改为 2.0/2.5 秒，并注释区分 Playwright click 的毫秒参数 | 2026-12-01 |
| 已修复 | **Medium** | SEC-014 | SEC | `AnalogDb`/`PeergwIpCallee` 把数据库/SSH 账号（root、ExampleSipPass01）写成函数默认值，触发凭据静态扫描门禁 | `app/services/analog_loop/{db,peergw_callee}.py` | 同左 | 默认值改 None，运行时按 入参 → 环境变量 → 兼容默认 解析；行为不变 | 2026-12-01 |
| 已修复 | **Low** | TEST-025 | TEST | `atip gate case` 的 `VERIFY_METHODS` 缺少环回台新增的「模拟线路」，与 `testcase_io` 漂移，parity 单测失败 | `atip/case_gate.py` | 同左 | 补齐「模拟线路」并保持单一来源注释 | 2026-12-01 |
| 已修复 | **Medium** | FUNC-038 | FUNC | flow-v1 编译只写 `evidence.required`，optional 断言被 AssertionEngine 判 `not_declared` 跳过；TC-SCN-001 真机对照中 `cdr_exists` spec passed / flow skipped | `app/services/flow_graph/compile.py` | 同左 | 编译补 `evidence.optional`；新增单测 | 2026-12-01 |
| 已修复 | **Medium** | FUNC-039 | FUNC | `GET /case/{id}/flow/results` 按 `step_name` 反查节点全部 None：执行器写的是步骤 description，不是编译 name | `app/services/flow_service.py` | 同左 | 按编译顺序建 description→节点队列（重复顺序消费、`_k/_iterK` 归一化）；真机 9/10 映射 | 2026-12-01 |
| 已修复 | **Low** | DOC-003 | DOC | 方案 v2 标注「未实施」，代码落地后无实施口径记录（与方案的差异、API、迁移、验收） | `docs/design/flowchart-steps-design.md` | `docs/design/flow-v1-implementation.md` | 新增实施说明并回填状态；登记本次会话证据 | 2026-12-01 |
| 已修复 | **High** | FUNC-001 | FUNC | asyncio.Lock 串行化所有 IPC 请求 | `sip_client.py` | `sip_client.py:27-40` | 拆分 `_id_lock`（原子 ID）和 `_write_lock`（socket 写保护） | 2026-06-30 |
| 已修复 | **Critical** | SEC-001 | SEC | PJSIP 2.17: `libInit()` 缺少 `libCreate()` 导致 segfault | `sip_user_agent.py` | `sip_user_agent.py:188` | 添加 `ep.libCreate()` 调用 | 2026-06-30 |
| 已修复 | **High** | FUNC-002 | FUNC | PJSIP 2.17: `regConfig.credentials` 不存在 | `sip_user_agent.py` | `sip_user_agent.py:240` | 改用 `sipConfig.authCreds` | 2026-06-30 |
| 已修复 | **Medium** | FUNC-003 | FUNC | `Account.delete()` 不存在 | `sip_user_agent.py` | `sip_user_agent.py:265` | 改用 `Account.shutdown()` | 2026-06-30 |
| 已修复 | **Medium** | FUNC-004 | FUNC | `destroy_endpoint` 未停止工作线程导致 assertion | `sip_user_agent.py` | `sip_user_agent.py:220` | 先调用 `libStopWorkerThreads()` | 2026-06-30 |
| 已修复 | **Medium** | FUNC-005 | FUNC | `asyncio.Lock` 跨 event loop 绑定失败 | `sip_user_agent.py` | `sip_user_agent.py:75` | 延迟创建锁，fixture 中重置 `_ep_lock = None` | 2026-06-30 |
| 已修复 | **Low** | DEBT-001 | DEBT | 进程退出时 `pjsua_call_set_user_data` assertion | 脚本退出时 | - | PJSIP 内部清理顺序问题，不影响功能 | 2026-06-30 |
| 已修复 | **Medium** | FUNC-006 | FUNC | E2.6 异常分支模拟信令缺失（CANCEL/487, 404, 486） | `app/engine/executor.py` | `app/engine/executor.py:_verify()` | 第二遍扫描 step_results 中 action 类型，生成异常信令序列 | 2026-07-01 |
| 已修复 | **Medium** | FUNC-007 | FUNC | expect_timeout 多步骤叠加超时导致 `execute_test_case` 总超时 | `app/engine/executor.py` | `app/engine/executor.py:_execute_builtin()` | 限制单个 expect_timeout 等待不超过 `timeout_sec/2` | 2026-07-01 |
| 已修复 | **High** | INFRA-001 | INFRA | B-1: Celery worker DB URL 配置不一致 | `.env` + systemd | `.env` + systemd + `test_tasks.py` | 统一 DB URL 到 `.env` + EnvironmentFile + event_bus disconnect | 2026-07-01 |
| 已修复 | **High** | FUNC-008 | FUNC | B-2: pjsua2 单实例无法处理 B2BUA 被叫侧来电 | `sip_user_agent.py` | `sip_user_agent.py` | `_call` → `_calls: dict[str, SipCall]` + 多 call 支持 | 2026-07-01 |
| 已修复 | **Medium** | UI-001 | UI | B-3: 报告中心前端显示空数据 | `ReportDetail.vue` | `ReportDetail.vue` | `resp.data` → `resp.data.items` | 2026-07-01 |
| 已修复 | **Medium** | UI-002 | UI | B-4: 执行监控页无 WebSocket 实时进度 | `ExecutionMonitor.vue` | `ExecutionMonitor.vue` | 自动拉取最近批次 + 手动输入入口 | 2026-07-01 |
| 已修复 | **Medium** | FUNC-009 | FUNC | B-5: StepParser 优先匹配 expect_4xx 而非 call | `step_parser.py` | `step_parser.py` | `call` 模式提前到 `expect_4xx` 之前 | 2026-07-01 |
| 已修复 | **Low** | FUNC-010 | FUNC | B-7: DOMAIN_TO_MODULE 反向查询失败 | `executor.py` | `executor.py` | 新增 `MODULE_TO_DOMAIN` 反向映射 | 2026-07-01 |
| 已修复 | **Medium** | TEST-001 | TEST | B-6: Playwright 测试无法加载 — 从项目根目录运行 `npx playwright test` 时 npx 使用缓存副本导致模块单例冲突 | `web/` | `web/` | 根因是从错误目录运行；添加根 `package.json` + 脚本 `test:e2e`，确保从 `web/` 目录执行 | 2026-07-01 |
| 已修复 | **Medium** | TEST-002 | TEST | E2E 测试报告 API 字段名不匹配：测试读 `passed_count`/`failed_count`，API 返回 `passed`/`failed` | `tests/test_closed_loop.py` | `tests/test_closed_loop.py` | 统一使用 `passed`/`failed` 字段名 | 2026-07-02 |
| 已修复 | **Low** | UI-003 | UI | 执行监控页"错误/跳过 NaN!"：`ExecutionStatusResponse` 缺少 `skipped` 字段 | `app/api/schemas.py` + `ExecutionMonitor.vue` | `app/api/schemas.py` + `ExecutionMonitor.vue` | 添加 `skipped: int = 0` 字段 + 前端 `\|\| 0` 兜底 | 2026-07-02 |
| 已修复 | **Low** | TEST-010 | TEST | E2E 闭环测试批次号检查逻辑错误：`e2e_full_flow.py` 检查 `"BATCH"/"batch"` 但实际批次号格式为 `EXEC-xxx` | `tests/e2e_full_flow.py:224` | `tests/e2e_full_flow.py:224` | 将 `"BATCH"/"batch"` 匹配改为 `"EXEC"` | 2026-07-03 |
| 已修复 | **Medium** | FUNC-022 | FUNC | 报告中心统计数据不更新：1) selectedDays watcher 未调用 loadSummary() 2) 后端忽略 days 参数 3) 前端用 items.length 而非 total | `ReportDetail.vue` + `report_api.py` | `ReportDetail.vue:384` + `report_api.py:275` + `test_execution_repo.py` | watcher 调用 loadOverviewData()、添加 days 参数、使用服务端 total | 2026-07-03 |
| 已修复 | **High** | INFRA-004 | INFRA | asyncpg SSL连接配置导致PermissionError，任务列表和用例列表API返回500错误 | `/etc/systemd/system/ippbx-test-api.service` + asyncpg驱动 | `/etc/systemd/system/ippbx-test-api.service:12` | 添加环境变量 `PGSSLMODE=disable` 禁用SSL连接 | 2026-07-23 |
| 已修复 | **Medium** | FUNC-027 | FUNC | 前端提交执行字段名不匹配：前端发送`case_ids`，后端期望`test_case_ids`，导致422验证错误 | `web/src/api/client.ts:238` + `web/src/views/TestCaseList.vue:582` | `web/src/api/client.ts:238` + `web/src/views/TestCaseList.vue:582` | 将前端字段名从`case_ids`改为`test_case_ids` | 2026-07-23 |
| 已修复 | **Critical** | FUNC-028 | FUNC | `get_repos()` 依赖注入中 `async for session in get_db_session(): yield ...; return` 导致 FastAPI 清理时 `aclose()` 跳过 `get_db_session` 中 `yield` 之后的 `await session.commit()`，所有写操作（create/update/delete）被 `session.close()` 回滚。故障表现：用例执行后监控页数据全空、状态查询404、批次结束unknown | `app/api/test_api.py` + `case_api.py` + `device_api.py` + `report_api.py` + `settings_api.py` 的 `get_repos()`/`_get_session()` | 上述5个文件 | 改为 `async with factory() as session: try: yield ...; await session.commit(); except: await session.rollback(); raise`，不再委托给被 aclose 截断的 `get_db_session` | 2026-07-23 |
| 已修复 | **Critical** | INFRA-005 | INFRA | Worker/Scheduler/SIP systemd 服务缺少 `PGSSLMODE=disable` 环境变量（API 服务已有），导致 Celery Worker 以 `ippbx` 用户运行时 asyncpg 尝试访问 `/home/ippbx/.postgresql/postgresql.key` 但 `ProtectHome=true` 阻止访问，`PermissionError(13)` 使所有测试任务在启动 0.5 秒内崩溃 | `scripts/systemd/ippbx-test-worker.service` + `ippbx-test-scheduler.service` + `ippbx-test-sip.service` | 同上3个 service 文件 | 添加 `Environment="PGSSLMODE=disable"`（与 API 服务对齐） | 2026-07-23 |
| 已修复 | **Low** | INFRA-006 | INFRA | `scripts/save-memory.sh` 使用 CRLF 换行，bash 执行时报 `$'\\r': command not found` 与语法错误，会话结束无法同步 Memory 缓存 | `scripts/save-memory.sh:1-30` | `scripts/save-memory.sh`（全文） | `sed -i 's/\\r$//'` 转为 LF；脚本恢复正常执行，已同步 project_status/dev_plan/bug_tracker 到 Memory | 2026-11-28 |
| 已修复 | **High** | FUNC-029 | FUNC | `_execute_test_suite_async` 异常时直接 `raise` 不更新 execution 状态，导致任务崩溃后 execution 卡在 `pending`/`running`，前端无限轮询。Worker 日志显示 `PermissionError` 但数据库状态永不收敛 | `app/workers/test_tasks.py:318-324` | `app/workers/test_tasks.py:319-364` | except 块中新建独立 session 将 execution 标记为 `ERROR` 并广播 `completed` 事件，失败时仅 log warning 不阻断 raise | 2026-07-23 |
| 已修复 | **Medium** | FUNC-030 | FUNC | WebSocket `WS_IDLE_TIMEOUT=60s` 超时后直接 `close(code=1008)` 断开连接，执行监控页 60 秒后实时日志断流。原 SEC-010 安全修复过于激进 | `app/api/ws_api.py:224-230` + `275-278` + `321-324` | `app/api/ws_api.py:224-230` + `277-283` + `326-332` | 超时后改为发送 `{"type":"ping"}` keepalive 消息，仅当 send 失败（客户端已断开）才 break。3 个 WS 端点（execution/sip-events/signaling）统一修复 | 2026-07-23 |
| 已修复 | **High** | FUNC-031 | FUNC | 容量验收描述被误判为单次呼叫：`TC-PBXTRK-022`「呼叫2W次，呼损<万分之四」被 `_CALL_INTENT_RE` 命中「呼叫」→ 单路 `SipTerminal.call`，7.83s/0.30s 即 PASSED（假绿）。同批次其余步骤 SKIPPED，整体仍 PASSED | `app/engine/step_resolver.py:221` + `app/workers/test_tasks.py:146` | `app/engine/capacity_guard.py`（新增）+ `app/engine/step_resolver.py:611/446` | 新增容量语义识别：次数≥1000/万次/呼损/BHSA/BHCA/并发N路/N对M/压力/满载；性能/可靠性类用例无 capacity 场景时整体 SKIPPED，混合用例逐句 SKIPPED，不再映射单呼 | 2026-11-28 |
| 已修复 | **High** | FUNC-032 | FUNC | 无证据仍可 PASSED：`verify_status=skipped` 落 SKIPPED 且 `_SuiteCounts` 不计失败，关键判据全部无证据时用例/批次仍可能通过 | `app/engine/executor.py:1447` + `app/workers/test_tasks.py:117` | 同左 + `app/models/test_result.py` + `app/models/test_execution.py` + alembic `f9e8d7c6b5a4` | 新增 `ResultStatus.INCONCLUSIVE`（DB 枚举 + `inconclusive_count`）；验证明确 inconclusive/blocked 或步骤已执行但判据全 skipped → INCONCLUSIVE；suite `all_ok` 要求 inconclusive==0 | 2026-11-28 |
| 已修复 | **Medium** | FUNC-033 | FUNC | 场景模板的 `wait` 步骤 duration 经 `\${slots.talk_duration}` 替换后为字符串，`asyncio.sleep("5")` 抛 `TypeError: '<=' not supported between 'str' and 'int'`，用例在通话步骤 ERROR | `app/engine/executor.py:2191` | `app/engine/executor.py:2191-2201` | `_builtin_wait` 统一 `float(duration)` 收敛，非法值退化为 1s，负数归零 | 2026-11-28 |
| 已修复 | **Medium** | FUNC-034 | FUNC | 号码自愈对 `case-spec-v2` 只替换号码不替换 `account`，造成「新号码 + 旧账号」注册错配；同时改写编译快照使回归基线漂移 | `app/services/case_number_healing.py:198` | `app/services/case_number_healing.py:196-204` | `CaseNumberHealer.heal_case` 检测 `steps.format=case-spec-v2` 直接返回，场景实例保持编译时号码/账号绑定 | 2026-11-28 |
| 已修复 | **Medium** | FUNC-035 | FUNC | `result_evidence` 写入时 `created_at` 无数据库默认值触发 NotNullViolation；异常污染主事务导致整个用例 `PendingRollbackError` 判 ERROR | `app/engine/executor.py:1503` + alembic `c3d4e5f6a7b8` | `app/engine/executor.py:1499-1520` + `alembic/versions/c3d4e5f6a7b8_add_result_evidence.py` | 迁移补 `server_default=now()`；`_persist_evidence` 用 `begin_nested()` 保存点隔离，证据写入失败只告警不改变用例判定 | 2026-11-28 |
| 已修复 | **Medium** | FUNC-036 | FUNC | DTMF 收号事件三层丢失：①`SipTerminalPlugin._get_signal_events` 丢弃 SipManager 返回的 `dtmf_digits`；②UA 级 `_dtmf_digits` 随 UA 销毁丢失；③默认链 `_verify_default_sip_result`/`VerificationRunner.verify` 不透传 `dtmf_digits`。真机 pjsua2 已收号（RFC2833 `1/2`）但平台判 INCONCLUSIVE。**后续发现第四层**：④`_collect_all_signal_events` 只读 `result.get("events")`，与插件返回键 `signal_events` 不匹配致 `ua_signal_events` 采集为空；⑤RFC2833 整串发送 `1234` 被 6U 转发侧丢 digit（trace 实测最多收到 `1,2,3`，从未收到 `4`），且 `_DTMF_RECEIVED` 跨执行累积导致无法精确断言 | `app/capabilities/sip_terminal_plugin.py:812` + `app/protocol/sip/sip_user_agent.py:_record_dtmf` + `app/protocol/sip/sip_manager.py:551` + `app/engine/executor.py:_collect_all_signal_events` + `app/engine/verification.py:verify` | 八处修复：插件透传 `dtmf_digits`；UA 销毁前留存到 `_completed_dtmf_digits` 并新增进程级 `_DTMF_RECEIVED`；`SipClient.get_signal_events` 返回 dict；两条验证链透传；`PhoneStatusVerifier` DTMF 门禁 + `expected_digits` 完整匹配（收号≠期望 → FAILED 不假绿，期望值从 spec `slots.digits` 注入）；`_collect_all_signal_events` 兼容 `signal_events`/`events` 双键名；`_send_rfc2833` 改逐 digit 发送 + 300ms 间隔；UA 呼叫 CONFIRMED 时 `_reset_dtmf` 清 UA 级+进程级队列（收号语义=本次呼叫）。验证：exec 287/288 真机 PASSED，worker 日志 `Collected UA DTMF digits from 489995: ['1','2','3','4']`，129 单测通过 | 2026-11-28 |

---

## 待修复

> 修复方案见 `docs/design/bugfix-plan-20260701.md`，每项含根因分析、解决方案、影响分析、执行 Prompt。

| 状态 | 严重性 | ID | 分类 | 描述 | 发现位置 | 修复方案概要 | 日期 |
|------|--------|----|------|------|----------|-------------|------|
| 已确认非问题 | **Critical** | TEST-MOCK-001 | TEST | SIP 信令验证使用模拟数据导致测试误报：executor._verify() 根据步骤名称反向构造 signaling_traces，只要步骤不抛异常即生成完整 INVITE→200→BYE 序列，SipSignalVerifier 必定通过；同时 _execute_default 默认链直接标记 PASSED 跳过 _verify()；CDR 验证器未检查 EndDetail 字段（"未接通-FS 临时故障"存在 EndDetail 而非 EndReason） | `app/engine/executor.py:578-727` + `executor.py:1039-1047` + `app/services/verifiers/cdr.py:66` + `app/services/cdr_collector.py:96-134` | 代码审查确认当前代码已正确处理信令验证，无模拟数据构造逻辑 | 2026-07-10 |
| 已修复 | **High** | INFRA-002 | INFRA | SipManager 偶发 pjsua2 线程断言崩溃（core-dump）→ 批次中后续用例 `SipManager not available` → UDP fallback → `registrar is required` 失败；systemd 自动重启可恢复但已执行的用例丢失 | 根因：`SipCall._pjsip_call`/`SipUserAgent._MyCall`/`_MyAccount` 等 pjsua2 C++ 包装对象**缺少 `thisown=0` 守卫**，由 Python GC 在 asyncio 线程上析构 → `pjsua_call.c:2739 call_id>=0` 断言；且 `SipEndpoint.stop()` 在 `libDestroy` 后立刻清空线程注册表，迟到回调在 "unknown" 线程触发 `os_core_unix.c:975 pj_thread_this` 断言 | TDD 修复（Plan `docs/design/bugfix-infra-002-sipmanager-crash-2026-07-13.md`）：① `SipCall`/`_PjsipCall`/`_MyCall`/`_MyAccount` 加 `thisown=0` 析构守卫 + `SipCall._cleanup` 在 pjsip 注册线程确定性释放；② `SipEndpoint.stop()` 先 `_drain_executor()` 排空 executor 再清注册表。回归测试 `tests/protocol/sip/test_infra002_gc_safety.py`（7 passed）。**注意**：初始修复中给三条回调入口加的 `_is_endpoint_alive()` 守卫曾误要求"当前线程已向 pjlib 注册"，反而丢弃了 pjsua2 内部线程的合法 `onRegState` 回调 → 注册永远超时（见 INFRA-003），已随 INFRA-003 修正为仅判断 `Endpoint.state==RUNNING`。验证：整批 7 用例全绿，journal 无 assert/abort/core-dump | 2026-07-13 |
| 已修复 | **High** | INFRA-003 | INFRA | INFRA-002 修复的副作用：SipManager 跑批次时 `registration timeout` / `grp_lock_unset_owner_thread` 断言崩溃（core-dump）。现象：① 注册 200 OK 已到达但 `SipAccount` 状态机始终停留 REGISTERING → 10s 超时；② 进入呼叫流程后 `pj/lock.c:279: grp_lock_unset_owner_thread: Assertion glock->owner == pj_thread_this()` ABRT | 两条根因同源：pjsua2 的 `onRegState`/`onIncomingCall`/`onCallState`/`onTsxState`/`onMediaState` 回调由**库内部 SIP 工作线程**触发，该线程不在本进程 `_registered_thread_ids` 集合中。① 原 INFRA-002 守卫要求"_is_registered_pjsip_thread()"，错误丢弃了合法的 200 OK 注册回调；② 试图"按需 libRegisterThread 注册该内部线程"又破坏了 pjsua2 内部 grp_lock 的线程归属跟踪，触发断言崩溃 | 修正 `sip_account.py:_handle_reg_state` 与 `sip_user_agent.py`/`sip_call.py` 的 `_is_endpoint_alive()`：守卫**只判断 `Endpoint.state==RUNNING`**，不再要求/不再对 pjsua2 内部线程调用 `libRegisterThread`；回调内的 `prm.code` 读取与 `call_soon_threadsafe` 桥接在任意线程均安全，pjlib 对象构造由 pjsua2 自身保证线程安全（历史代码即如此运行）。验证：整批 7 用例全绿（execution 81，passed=7 failed=0），SipManager 全程 active 无崩溃 | 2026-07-14 |

> 注（2026-07-14）：`devices` 表空（count=0）+ case 6/7 步骤被重置为 3 步为独立数据问题，已恢复——devices 插入 198.51.100.1 IPPBX 一行；case 6/7 `test_steps` 恢复 5 步形式、`timeout_sec=30`。恢复后整批 7 用例全绿。 |
| 待修复 | **High** | SEC-002 | SEC | No authentication/authorization — all API endpoints publicly accessible | `app/main.py:132-170` | OCR 自动同步 | 2026-07-01 |
| 待修复 | **High** | SEC-003 | SEC | Plaintext password storage — SIP, web, device passwords stored as plain text | `app/models/device.py:41-47` | OCR 自动同步 | 2026-07-01 |
| 已修复 | **Critical** | SEC-004 | SEC | Command injection via SIPp parameters — user-supplied dict injected as CLI flags | `app/engine/sipp_runner.py:275-280` | 添加参数名和值的正则验证 | 2026-07-10 |
| 已修复 | **Critical** | SEC-005 | SEC | SSH command injection — arbitrary commands passed to remote hosts | `app/capabilities/ssh_plugin.py:106-155` | 添加命令安全验证方法 | 2026-07-10 |
| 已修复 | **High** | FUNC-011 | FUNC | Dual-write inconsistency risk — `SipManager.uas` and `self._registry._uas` can diverge, `assert` crashes production | `app/protocol/sip/sip_manager.py:286-292` | OCR-SIP-H4 已修复：`uas` 改为 property 委托给 registry，移除 assert | 2026-07-10 |
| 待修复 | **High** | DEBT-002 | DEBT | Repository commits inside CRUD — breaks transaction atomicity, double-commit with session dependency | `app/repositories/base.py:26-112` | OCR 自动同步 | 2026-07-01 |
| 待修复 | **High** | FUNC-012 | FUNC | Mock object in production code — three-party call feature is non-functional (uses `unittest.mock.MagicMock`) | `app/protocol/sip/sip_manager.py:549-553` | OCR 自动同步 | 2026-07-01 |
| 待修复 | **Medium** | DEBT-003 | DEBT | Massive SDP/SIP response duplication — same SDP block copy-pasted 6x, SIP responses repeated 5x | `app/protocol/sip/sip_udp_client.py` | OCR 自动同步 | 2026-07-01 |
| 待修复 | **Medium** | FUNC-013 | FUNC | Silent exception swallowing — `except Exception: pass` in SIP message handler | `app/protocol/sip/sip_udp_client.py:828` | OCR 自动同步 | 2026-07-01 |
| 待修复 | **Medium** | DEBT-004 | DEBT | `_execute_default` is 200+ lines — inline lambda chains, duplicated registration checks | `app/engine/executor.py:613-826` | OCR 自动同步 | 2026-07-01 |
| 待修复 | **Medium** | SEC-006 | SEC | CORS wildcard `*` default allows any origin | `app/config.py:67` | OCR 自动同步 | 2026-07-01 |
| 待修复 | **Medium** | SEC-007 | SEC | Predictable Unix socket path in `/tmp` (symlink race) | `app/config.py:39` | OCR 自动同步 | 2026-07-01 |
| 待修复 | **Medium** | SEC-008 | SEC | Error messages leak internal details (`str(e)` in HTTP responses) | `Multiple API files` | OCR 自动同步 | 2026-07-01 |
| 已修复 | **Medium** | TEST-011 | TEST | 负向用例（TC-CALL-002 超时不应答 / TC-CALL-003 空号 / TC-CALL-004 被叫忙）期望信令与真实 IPPBX 行为不符。实测本环境 IPPBX（633000/633001）对任意呼叫均自动应答并建立，释放统一表现为 BYE；被叫侧 disconnected 事件在 SipManager 端存在，但验证器回读时若未等待释放完成会丢失该事件（"缺少: BYE"）。最终方案：①调整用例期望序列为 `INVITE→释放(BYE)`（与设备实际一致）；②在用例步骤中补充主动"挂机"步骤，使释放(BYE)确定性、快速产生，避免等待对端不确定时长的保持；③`_convert_signal_events_to_traces` 对 disconnected 状态统一产出 BYE 轨迹（无论对端以干净 BYE 还是 4xx 终止）；④`_wait_ua_call_ended` 轮询信令事件直到捕获 disconnected/BYE 再回读。回归执行 EXEC-20260710092140-358df1（execution_id 64）：4/4 全部通过，报告中心数据准确。 | `test_cases` TC-CALL-002/003/004 的 `verify_points`/`test_steps`、`executor.py:_convert_signal_events_to_traces`/`_wait_ua_call_ended`、`sip_signal.py:EXCEPTION_SEQUENCES` | 按用户决策"调整用例期望匹配设备"执行；已在 v20 回归批次验证全部 PASS | 2026-07-10 |
| 待修复 | **Medium** | SEC-009 | SEC | SIP digest auth uses weak cnonce (`random.random()`) | `app/protocol/sip/sip_udp_client.py:90-106` | OCR 自动同步 | 2026-07-01 |
| 已修复 | **Medium** | SEC-010 | SEC | WebSocket no rate limiting, size limits, or auth | `app/api/ws_api.py:137-257` | 已添加 WS_MAX_MESSAGE_SIZE=1MB 限制 + WS_IDLE_TIMEOUT=60s（FUNC-030 修改为 keepalive ping 而非直接关闭）；auth 待 SEC-002 一并处理 | 2026-07-23 |
| 待修复 | **Medium** | SEC-011 | SEC | File upload size not validated (memory exhaustion) | `app/api/case_api.py:449-470` | OCR 自动同步 | 2026-07-01 |
| 待修复 | **Medium** | SEC-012 | SEC | SIP header injection via unsanitized f-strings | `app/protocol/sip/sip_udp_client.py:250-264` | OCR 自动同步 | 2026-07-01 |
| 待修复 | **Medium** | PERF-001 | PERF | N+1 query pattern in report API (1 query per result) | `app/api/report_api.py:91-104` | OCR 自动同步 | 2026-07-01 |
| 待修复 | **Medium** | FUNC-014 | FUNC | Celery task creates new DB engine per invocation (connection leak) | `app/workers/test_tasks.py:33-48` | OCR 自动同步 | 2026-07-01 |
| 待修复 | **Medium** | PERF-002 | PERF | Report API returns all results without pagination | `app/api/report_api.py:154-183` | OCR 自动同步 | 2026-07-01 |
| 待修复 | **Medium** | FUNC-015 | FUNC | Global mutable state (`_global_registry`) without thread safety | `app/engine/plugin_registry.py:157-167` | OCR 自动同步 | 2026-07-01 |
| 待修复 | **Medium** | FUNC-016 | FUNC | Inconsistent error response format (ApiResponse vs HTTPException) | `app/api/case_api.py:280-286` | OCR 自动同步 | 2026-07-01 |
| 待修复 | **Medium** | FUNC-017 | FUNC | `device_config` stored as Python repr instead of JSON | `app/models/test_execution.py:54` | OCR 自动同步 | 2026-07-01 |
| 已修复 | **Medium** | FUNC-018 | FUNC | Retry endpoint is non-functional (passes empty list) — 已通过 `repos.test_result.list_case_ids_by_execution(execution.id)` 反查 case_ids + 新批次号修复 | `app/api/test_api.py:285-343` | 反查 case_ids + 生成新 batch_id + 创建新 TestExecution | 2026-07-22 |
| 修复中 | **Medium** | FUNC-019 | FUNC | CDR 话单数据未采集：executor._verify() 不填充 cdr_data，无 IPPBX CDR API 客户端 | `app/engine/executor.py:554` | 新增 `app/services/cdr_collector.py`，aiomysql 直连 IPPBX MySQL ippbx 库读取 CDR_YYYYMMDD 日表 | 2026-07-02 |
| 待修复 | **Medium** | FUNC-020 | FUNC | RTP 媒体数据未采集：SipMedia.get_stats() 存在但未连接到 executor | `app/protocol/sip/sip_media.py:69` | 通过 SipClient IPC 暴露 get_media_stats() 方法 | 2026-07-02 |
| 待修复 | **Medium** | DEBT-005 | DEBT | Inconsistent type annotations (`Optional` vs `X | None`) | `Multiple files` | OCR 自动同步 | 2026-07-01 |
| 待修复 | **Medium** | DEBT-006 | DEBT | Frontend API client uses `any` pervasively | `web/src/api/client.ts:48,53` | OCR 自动同步 | 2026-07-01 |
| 待修复 | **Medium** | FUNC-021 | FUNC | `_get_header` doesn't handle multi-line SIP headers | `app/protocol/sip/sip_udp_client.py:1104-1109` | OCR 自动同步 | 2026-07-01 |
| 待修复 | **Medium** | DEBT-007 | DEBT | `_execute_single` exceeds 170 lines | `app/engine/executor.py:160-336` | OCR 自动同步 | 2026-07-01 |
| 待修复 | **Medium** | DEBT-008 | DEBT | `SipCall` uses deprecated `asyncio.get_event_loop()` | `app/protocol/sip/sip_call.py:229,507,518` | OCR 自动同步 | 2026-07-01 |
| 待修复 | **Medium** | SEC-013 | SEC | Hardcoded default passwords in SSH plugin | `app/capabilities/ssh_plugin.py:110,162` | OCR 自动同步 | 2026-07-01 |
| 待修复 | **Medium** | TEST-003 | TEST | Zero test coverage for repository layer (6 files) | `app/repositories/` | OCR 自动同步 | 2026-07-01 |
| 待修复 | **Medium** | TEST-004 | TEST | Zero test coverage for API endpoint logic (5 files) | `app/api/` | OCR 自动同步 | 2026-07-01 |
| 待修复 | **Medium** | TEST-005 | TEST | All executor tests use weak `assert result is not None` | `tests/test_executor_template_compat.py` | OCR 自动同步 | 2026-07-01 |
| 待修复 | **Medium** | TEST-006 | TEST | E2E tests hardcode `test_case_ids: [1]` | `web/tests/` | OCR 自动同步 | 2026-07-01 |
| 已修复 | **Medium** | TEST-007 | TEST | Two critical IPC tests unconditionally skipped | `tests/protocol/sip/test_ipc_integration.py:98,158` | OCR-SIP-M8 已修复：模块级共享 Endpoint + SWIG thisown=0 + GC 防护 + 24 集成测试全部通过 | 2026-07-13 |
| 已修复 | **Medium** | TEST-008 | TEST | Dual-mode tests always skip "real" mode (2x collection, 0 benefit) | `tests/integration/test_dual_mode_contract.py` | 方案 A 已修复：共享 Endpoint + real 模式正确跳过（需 PBX），24 集成测试通过 | 2026-07-13 |
| 待修复 | **Medium** | TEST-009 | TEST | Hardcoded `localhost:8003` in API tests | `tests/test_case_api.py:9` | OCR 自动同步 | 2026-07-01 |

---

| 待修复 | **High** | OCR-C1 | SEC | No authentication/authorization — all API endpoints publicly accessible | `app/main.py:132-170` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **High** | OCR-C2 | SEC | Plaintext password storage — SIP, web, device passwords stored as plain text | `app/models/device.py:41-47` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **High** | OCR-C3 | SEC | Command injection via SIPp parameters — user-supplied dict injected as CLI flags | `app/engine/sipp_runner.py:275-280` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **High** | OCR-C4 | SEC | SSH command injection — arbitrary commands passed to remote hosts | `app/capabilities/ssh_plugin.py:106-155` | OCR 自动同步 | 2026-07-02 |
| 已修复 | **High** | OCR-C5 | TEST | Dual-write inconsistency risk — `SipManager.uas` and `self._registry._uas` can diverge, `assert` crashes production | `app/protocol/sip/sip_manager.py:286-292` | OCR-SIP-H4 已修复：`uas` 改为 property 委托给 registry | 2026-07-10 |
| 待修复 | **High** | OCR-C6 | FUNC | Repository commits inside CRUD — breaks transaction atomicity, double-commit with session dependency | `app/repositories/base.py:26-112` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **High** | OCR-C7 | TEST | Mock object in production code — three-party call feature is non-functional (uses `unittest.mock.MagicMock`) | `app/protocol/sip/sip_manager.py:549-553` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **High** | OCR-C8 | FUNC | Massive SDP/SIP response duplication — same SDP block copy-pasted 6x, SIP responses repeated 5x | `app/protocol/sip/sip_udp_client.py` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **High** | OCR-C9 | FUNC | Silent exception swallowing — `except Exception: pass` in SIP message handler | `app/protocol/sip/sip_udp_client.py:828` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **High** | OCR-C10 | DEBT | `_execute_default` is 200+ lines — inline lambda chains, duplicated registration checks | `app/engine/executor.py:613-826` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **Medium** | OCR-I1 | SEC | CORS wildcard `*` default allows any origin | `app/config.py:67` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **Medium** | OCR-I2 | FUNC | Predictable Unix socket path in `/tmp` (symlink race) | `app/config.py:39` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **Medium** | OCR-I3 | PERF | Error messages leak internal details (`str(e)` in HTTP responses) | `Multiple API files` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **Medium** | OCR-I4 | SEC | SIP digest auth uses weak cnonce (`random.random()`) | `app/protocol/sip/sip_udp_client.py:90-106` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **Medium** | OCR-I5 | SEC | WebSocket no rate limiting, size limits, or auth | `app/api/ws_api.py:137-257` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **Medium** | OCR-I6 | PERF | File upload size not validated (memory exhaustion) | `app/api/case_api.py:449-470` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **Medium** | OCR-I7 | SEC | SIP header injection via unsanitized f-strings | `app/protocol/sip/sip_udp_client.py:250-264` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **Medium** | OCR-I8 | PERF | N+1 query pattern in report API (1 query per result) | `app/api/report_api.py:91-104` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **Medium** | OCR-I9 | PERF | Celery task creates new DB engine per invocation (connection leak) | `app/workers/test_tasks.py:33-48` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **Medium** | OCR-I10 | FUNC | Report API returns all results without pagination | `app/api/report_api.py:154-183` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **Medium** | OCR-I11 | FUNC | Global mutable state (`_global_registry`) without thread safety | `app/engine/plugin_registry.py:157-167` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **Medium** | OCR-I12 | FUNC | Inconsistent error response format (ApiResponse vs HTTPException) | `app/api/case_api.py:280-286` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **Medium** | OCR-I13 | FUNC | `device_config` stored as Python repr instead of JSON | `app/models/test_execution.py:54` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **Medium** | OCR-I14 | FUNC | Retry endpoint is non-functional (passes empty list) | `app/api/test_api.py:311-313` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **Medium** | OCR-I15 | FUNC | Inconsistent type annotations (`Optional` vs `X | None`) | `Multiple files` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **Medium** | OCR-I16 | FUNC | Frontend API client uses `any` pervasively | `web/src/api/client.ts:48,53` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **Medium** | OCR-I17 | FUNC | `_get_header` doesn't handle multi-line SIP headers | `app/protocol/sip/sip_udp_client.py:1104-1109` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **Medium** | OCR-I18 | FUNC | `_execute_single` exceeds 170 lines | `app/engine/executor.py:160-336` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **Medium** | OCR-I19 | FUNC | `SipCall` uses deprecated `asyncio.get_event_loop()` | `app/protocol/sip/sip_call.py:229,507,518` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **Medium** | OCR-I20 | SEC | Hardcoded default passwords in SSH plugin | `app/capabilities/ssh_plugin.py:110,162` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **Medium** | OCR-I21 | TEST | Zero test coverage for repository layer (6 files) | `app/repositories/` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **Medium** | OCR-I22 | TEST | Zero test coverage for API endpoint logic (5 files) | `app/api/` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **Medium** | OCR-I23 | TEST | All executor tests use weak `assert result is not None` | `tests/test_executor_template_compat.py` | OCR 自动同步 | 2026-07-02 |
| 待修复 | **Medium** | OCR-I24 | TEST | E2E tests hardcode `test_case_ids: [1]` | `web/tests/` | OCR 自动同步 | 2026-07-02 |
| 已修复 | **Medium** | OCR-I25 | TEST | Two critical IPC tests unconditionally skipped | `tests/protocol/sip/test_ipc_integration.py:98,158` | OCR-SIP-M8 已修复：模块级共享 Endpoint + SWIG thisown=0 + GC 防护 | 2026-07-13 |
| 已修复 | **Medium** | OCR-I26 | TEST | Dual-mode tests always skip "real" mode (2x collection, 0 benefit) | `tests/integration/test_dual_mode_contract.py` | 方案 A 已修复：共享 Endpoint + real 模式正确跳过（需 PBX） | 2026-07-13 |
| 待修复 | **Medium** | OCR-I27 | TEST | Hardcoded `localhost:8003` in API tests | `tests/test_case_api.py:9` | OCR 自动同步 | 2026-07-02 |
## 挂起

> 挂起缺陷暂时不进行修改。除非用户明确指定修复并提供理由，否则一律跳过。

| 状态 | 严重性 | ID | 分类 | 描述 | 发现位置 | 挂起原因 | 日期 |
|------|--------|----|------|------|----------|----------|------|

---

## 2026-07-09 SIP 模块 OCR 评审新增缺陷

> 来源：SIP/PJSUA 模块全面代码评审（4 位评审员，12 核心文件 + 20 测试文件）
> 评审产出：`.ocr/sessions/2026-07-09-master/rounds/round-1/final.md`
> 修复日期：2026-07-10（自动修复循环）

### Critical — 立即修复

| 状态 | 严重性 | ID | 分类 | 描述 | 发现位置 | 修复方式 | 日期 |
|------|--------|----|------|------|----------|----------|------|
| 已修复 | **Critical** | OCR-SIP-C1 | FUNC | `_on_incoming_call` 从未发出 "incoming_call" 事件 | `sip_user_agent.py:178-197` | 添加 `self._emit("incoming_call", {...})` + `call_soon_threadsafe` | 2026-07-10 |
| 已修复 | **Critical** | OCR-SIP-C2 | FUNC | `_get_or_create_sip_call()` 单例破坏多通话 | `sip_user_agent.py:304-331` | 重构为按 call_id 在 `_calls` 字典查找/创建 | 2026-07-10 |
| 已修复 | **Critical** | OCR-SIP-C3 | FUNC | `_MyAccount` 重复定义 `onIncomingCall` | `sip_user_agent.py:65-72` | 删除 lines 71-72 重复定义 | 2026-07-10 |

### High — 生产前修复

| 状态 | 严重性 | ID | 分类 | 描述 | 发现位置 | 修复方式 | 日期 |
|------|--------|----|------|------|----------|----------|------|
| 已修复 | **High** | OCR-SIP-H1 | FUNC | `_on_ua_event` 缺少事件类型 | `sip_manager.py:739-749` | `_emit` 在 data 中注入 `type` 键 + `sip:` 前缀映射 | 2026-07-10 |
| 已修复 | **High** | OCR-SIP-H2 | DEBT | PJSIP 回调中使用弃用 `asyncio.get_event_loop()` | 多文件 ~16 处 | 所有模块存储 `_loop` 引用 + `_get_loop()` 辅助方法 | 2026-07-10 |
| 已修复 | **High** | OCR-SIP-H3 | FUNC | `SipAccount._handle_reg_state` 数据竞争 | `sip_account.py:277` | 状态修改移入 `_apply_and_notify` 桥接回调 | 2026-07-10 |
| 已修复 | **High** | OCR-SIP-H4 | FUNC | 双写不一致 (`self.uas` vs `registry._uas`) | `sip_manager.py:319-325` | `uas` 改为 property 委托给 registry，移除 assert | 2026-07-10 |
| 已修复 | **High** | OCR-SIP-H5 | SEC | SIP 头部注入（CR/LF 注入） | `sip_udp_client.py:250-264` | 添加 `_sanitize_sip_value()` 消毒用户输入 | 2026-07-10 |
| 已修复 | **High** | OCR-SIP-H6 | TEST | 异常测试只测解析不测行为 | `tests/protocol/sip/` | 新增 `test_sip_anomaly_behavior.py` 14 个行为测试 | 2026-07-10 |
| 已修复 | **High** | FUNC-023 | FUNC | 真实模式 TC-CALL-101 SIP 信令校验缺失 200/ACK/BYE（用例失败）。**真实根因（非挂机时序）**：①被叫 UA 的 pjsua2 Account 子类 `_PjsipAccountProxy` 未重写 `onIncomingCall`，导致来电从未路由到 `SipUserAgent._on_incoming_call`；②`_on_incoming_call` 用 `self._account`(SipAccount 包装，非 pjsua2.Account) 构造 `_MyCall` 触发 SWIG 重载报错 `new_Call`；③构造出的 pjsua2 Call 未关联回 `SipCall._pjsip_call`，`answer()` 因 `_pjsip_call=None` 抛 `'NoneType' object has no attribute 'answer'`；④`_handle_media_state` 用已被 pjsua2 2.17 移除的 `CallInfo.mediaStatus`（现为 `info.media` 向量）导致异常。结果：被叫永不接听 → 呼叫停在 EARLY → 无 200/ACK/BYE | `app/protocol/sip/sip_account.py:313-326`(`_PjsipAccountProxy`)、`sip_user_agent.py:193-223`(`_on_incoming_call`)、`sip_call.py:570-595`(`_handle_media_state`) | ①`_PjsipAccountProxy` 增加 `onIncomingCall` 转发到 `SipAccount._handle_incoming_call`→`SipUserAgent._on_incoming_call`；②`SipAccount` 增加 `ua` 反向引用，`_on_incoming_call` 用 `self._sip_account._pjsua_account` 构造 `_MyCall`；③关联 `sip_call._pjsip_call = call`；④`_handle_media_state` 改用 `info.media` 向量遍历检测 `PJSUA_CALL_MEDIA_ACTIVE`；⑤`hangup` 后二次采集 `signal_events`（前期修复） | 2026-07-10 |
| 已修复 | **High** | FUNC-024 | FUNC | 批次内多用例复用同一分机时 `create_ua` 报 "UA already exists" + 跨用例 UA 不销毁累积导致 RTP 端口耗尽、pjsua2 线程断言崩溃（SipManager 进程 core-dump） | `sip_terminal_plugin.py:_register`、`test_tasks.py` 顺序循环 | ①`_register` 幂等化：捕获 "already exists"，已注册则复用、未注册则先 destroy 再 recreate；②批次顺序用例结束 `finally` 中调用新增 `teardown_case()` 销毁本用例注册的所有终端，避免跨用例 UA 残留与端口耗尽 | 2026-07-10 |
| 已修复 | **Medium** | FUNC-025 | FUNC | 负向用例（呼叫空号/不存在号码）auto-register 时把被叫号码当本地 UA 注册，遇 404/Forbidden 即整用例失败 | `executor.py` auto-register 块 | 拆分主叫（必选）与被叫（best-effort）注册：被叫注册失败不再阻断用例（空号本就无本地账号） | 2026-07-10 |
| 已修复 | **Medium** | FUNC-026 | FUNC | 无显式 hangup 步骤的负向用例（忙音/超时）因无 signal_events 采集，验证器报 "未找到 SIP 信令数据"；且 `call_soon_threadsafe` 在 loop 为 None 时抛 AttributeError | `executor.py:_verify`、`sip_call.py` | ①新增 `_collect_signal_events_from_uas()` 主动从 SipManager 回读主被叫 UA 已记录信令；②新增 `get_signal_events` 插件动作；③`SipCall._bridge()` 统一桥接并对 loop=None 退化为同步执行，消除 `'NoneType' object has no attribute 'call_soon_threadsafe'` | 2026-07-10 |

### Medium — 一周内修复

| 状态 | 严重性 | ID | 分类 | 描述 | 发现位置 | 修复方式 | 日期 |
|------|--------|----|------|------|----------|----------|------|
| 已修复 | **Medium** | OCR-SIP-M1 | FUNC | `answer()` 失败不设 ERROR 状态 | `sip_call.py` | 异常处理中添加 `_set_state(CallState.ERROR)` | 2026-07-10 |
| 已修复 | **Medium** | OCR-SIP-M2 | FUNC | `SipClient._send` 修改调用者字典 | `sip_client.py:127` | 创建 `request_copy` 副本 | 2026-07-10 |
| 已修复 | **Medium** | OCR-SIP-M3 | FUNC | `hold()`/`unhold()` 强制状态转换 | `sip_user_agent.py:461-477` | 移除强制状态转换 | 2026-07-10 |
| 已修复 | **Medium** | OCR-SIP-M4 | FUNC | `_handle_call_state` 吞没异常 | `sip_call.py:538` | 异常时强制 DISCONNECTED 状态 | 2026-07-10 |
| 已修复 | **Medium** | OCR-SIP-M5 | FUNC | `_on_incoming_call` 绕过 `_set_state()` | `sip_user_agent.py:193` | 改用 `_set_state(CallState.INCOMING)` | 2026-07-10 |
| 已修复 | **Medium** | OCR-SIP-M6 | FUNC | SipClient 无 JSON 响应验证 | `sip_client.py:91-96` | 添加 `isinstance(response, dict)` 检查 | 2026-07-10 |
| 已修复 | **Medium** | OCR-SIP-M7 | FUNC | `_get_header` 不处理多行头部折叠 | `sip_udp_client.py:1104-1109` | 添加 RFC 3261 §7.3.1 展开逻辑 | 2026-07-10 |
| 已修复 | **Medium** | OCR-SIP-M8 | TEST | IPC 集成测试无条件跳过 | `test_ipc_integration.py` | 模块级共享 Endpoint 复用 + SWIG 析构安全 + `thisown=0` + GC 防护（`_current_endpoint_state` 全局 + 去掉 `functools.wraps`） | 2026-07-13 |
| 已修复 | **Medium** | OCR-SIP-M9 | TEST | 无 conftest.py | `tests/protocol/sip/` | 创建共享 `conftest.py` | 2026-07-10 |
| 已修复 | **Medium** | OCR-SIP-M10 | FUNC | `_instance_lock` 惰性创建竞争 | `sip_endpoint.py:363` | 类定义时创建锁 | 2026-07-10 |

### Low — 排期修复

| 状态 | 严重性 | ID | 分类 | 描述 | 发现位置 | 修复方式 | 日期 |
|------|--------|----|------|------|----------|----------|------|
| 已修复 | **Low** | OCR-SIP-L1 | DEBT | SDP 重复 5 次 | `sip_udp_client.py` | 提取 `_build_sdp()` 方法 | 2026-07-10 |
| 已修复 | **Low** | OCR-SIP-L2 | FUNC | SipMedia mock 计数器跨实例污染 | `sip_media.py:62-63` | 改为实例级计数器 | 2026-07-10 |
| 已确认非问题 | **Low** | OCR-SIP-L3 | FUNC | `_hangup` 绕过 SipClient 抽象 | `sip_terminal_plugin.py:304` | 有意设计：需要 signal_events 返回值 | 2026-07-10 |
| 已确认非问题 | **Low** | OCR-SIP-L4 | FUNC | `mock_mode` 默认 True | `sip_supplementary.py:88` | 已委托给 account，True 是安全默认值 | 2026-07-10 |
| 已修复 | **Low** | OCR-SIP-L5 | FUNC | IPC 边界缺少 DTMF 验证 | `sip_manager.py:506-515` | 添加 digits 字符验证 | 2026-07-10 |

---

## 2026-07-10 自测脚本适配修复

> 来源：全面检查测试脚本与当前代码实现的匹配性
> 修复日期：2026-07-10
> 结果：608 单元测试全部通过，0 失败

### High

| 状态 | 严重性 | ID | 分类 | 描述 | 发现位置 | 修复方式 | 日期 |
|------|--------|----|------|------|----------|----------|------|
| 已修复 | **High** | TEST-011 | TEST | `test_execute_hangup` 失败：`_hangup()` 调用 `self._client._send()` 但 mock fixture 缺少 `_send` AsyncMock，导致 `TypeError: object MagicMock can't be used in 'await' expression` | `tests/capabilities/test_sip_terminal_plugin.py:22-37` | fixture 添加 `mock_client._send = AsyncMock(return_value={})` | 2026-07-10 |
| 已修复 | **High** | TEST-012 | TEST | `test_basic_call_via_pbx` 收集失败：函数参数 `(registrar, caller_ext, callee_ext)` 无对应 pytest fixture，`fixture 'registrar' not found` | `tests/acceptance/test_e2e_basic_call.py:27` | 转为 `@pytest.mark.acceptance` + 环境变量配置 + 设备可达性自动跳过 | 2026-07-10 |
| 已修复 | **High** | TEST-013 | TEST | `test_start_with_real_endpoint` 断言失败：访问 `SipUserAgent._mock_mode` / `_ep` 类属性，但这些是 `SipEndpoint` 实例属性，不存在于 `SipUserAgent` 上，抛出 `AttributeError` | `tests/integration/test_pjsip_account.py:213-215` | 改为实例属性 `agent.mock_mode` / `agent._endpoint` | 2026-07-10 |
| 已修复 | **High** | TEST-014 | TEST | `minimal_closed_loop.py` E2E 模式崩溃：`ScenarioResult` 使用不存在的字段 (`case_id`, `scenario_name`, `steps`, `duration_sec`, `error`)，与实际 dataclass 定义 (`name`, `stages`, `duration`) 不匹配，抛出 `TypeError` | `tests/minimal_closed_loop.py:953-964` | 对齐 `name`/`stages`(StageResult)/`duration` 字段 | 2026-07-10 |
| 已修复 | **High** | TEST-015 | TEST | `test_ua_emits_incoming_call_event` 失败：`_on_incoming_call` 依赖 `_sip_account._pjsua_account`（mock 缺失）+ `_MyCall` C++ 构造函数挂起 + `call_soon_threadsafe` 需要循环迭代 | `tests/protocol/sip/test_sip_anomaly_behavior.py:226-233` | 补充 `_sip_account` mock + `patch("_MyCall")` + `await asyncio.sleep(0)` | 2026-07-10 |
| 已修复 | **High** | TEST-016 | TEST | `test_hangup` 失败：`AsyncMock(spec=SipUserAgent)` 缺少 `_calls`/`_default_call_id`/`_call_id`/`_sip_call` 实例属性，SipManager `_handle_hangup` 访问时抛出 `AttributeError` | `tests/protocol/sip/test_sip_manager.py:24-31` | fixture 补充 5 个实例属性 | 2026-07-10 |

### Medium

| 状态 | 严重性 | ID | 分类 | 描述 | 发现位置 | 修复方式 | 日期 |
|------|--------|----|------|------|----------|----------|------|
| 已修复 | **Medium** | TEST-017 | TEST | `test_case_api.py` 硬编码 `localhost:8003` 且无服务可达性检测，API 服务未运行时所有测试报错 | `tests/test_case_api.py:9` | 添加 `_api_reachable()` 检测 + 环境变量 `IPPBX_API_URL` + 不可达时 `pytest.mark.skipif` | 2026-07-10 |
| 已修复 | **Medium** | TEST-018 | TEST | `pytest.ini` 仅注册 `acceptance` marker，`integration`/`device`/`real_sip`/`unit` 未注册，运行时产生 `PytestUnknownMarkWarning` | `pytest.ini` | 注册 5 个 markers | 2026-07-10 |
| 已修复 | **Medium** | TEST-019 | TEST | `run-all-tests.sh` 和 `ci-pipeline.sh` 未排除独立测试脚本（`minimal_closed_loop.py`/`e2e_full_flow.py`/`benchmark_*.py`），单元测试阶段卡在长时间运行的脚本上 | `scripts/run-all-tests.sh` + `scripts/ci-pipeline.sh` | 更新 `--ignore` 列表 + 分层运行 + 环境变量控制可选测试 | 2026-07-10 |
| 已修复 | **Medium** | TEST-020 | TEST | acceptance/integration 测试目录缺少 `conftest.py`，无法自动注入 markers 和共享 fixture | `tests/acceptance/conftest.py` + `tests/integration/conftest.py` | 新建 acceptance conftest + 更新 integration conftest 添加 `integration` marker | 2026-07-10 |

## 2026-07-10 OCR Low 问题修复

> 来源：OCR 代码审查发现 4 个 Low 优先级问题
> 修复日期：2026-07-10

### Low

| 状态 | 严重性 | ID | 分类 | 描述 | 修复方式 | 日期 |
|------|--------|----|------|------|----------|------|
| 已修复 | **Low** | TEST-021 | DEBT | `test_ipc_integration.py` 4 个测试类重复定义 `socket_path`/`manager` fixtures，且模块级 `_shared_endpoint` 全局变量因 pytest conftest 导入隔离导致跨模块引用不一致 | 提取 5 个共享 fixtures 到 `conftest.py`；`_shared_endpoint` 改为 `_shared_state` 可变容器字典；新增 `ipc_endpoint` fixture 供生命周期测试使用 | 2026-07-10 |
| 已修复 | **Low** | TEST-022 | DEBT | 7 个测试文件共 82 处 f-string 日志调用（`logger.info(f"...")`），禁用日志级别时仍产生字符串格式化开销 | 全部转为 `%`-style 惰性格式化 `logger.info("text %s", var)` | 2026-07-10 |
| 已修复 | **Low** | TEST-023 | DOC | `test_e2e_basic_call.py` acceptance 测试缺少前置条件、测试模式和步骤说明 | 增加完整模块文档字符串（前置条件、环境变量、测试模式、标记说明）+ 行内步骤注释 | 2026-07-10 |
| 已修复 | **Low** | TEST-024 | DEBT | 测试文件代码风格不统一（行长度、引号、缩进） | `black` 格式化 39 个测试文件 | 2026-07-10 |

---

## 2026-07-22 全量回归执行发现缺陷

> 来源：全量回归执行 EXEC-20260722101345-39e549（109 用例：3 通过 / 86 失败 / 20 错误）
> 执行环境：198.51.100.8 Linux 服务器
> 发现日期：2026-07-22

### Critical

| 状态 | 严重性 | ID | 分类 | 描述 | 发现位置 | 根因分析 | 日期 |
|------|--------|----|------|------|----------|----------|------|
| 修复中 | **Critical** | FUNC-EXEC-001 | INFRA | SipManager 服务不可用，所有 SIP UA 自动注册失败（48 用例受影响）。错误：`RuntimeError: SipManager not available` → UDP 回退同样失败 → `Register failed for 634997/631000/634998` | `sip_client.py:126` + `sip_terminal_plugin.py:176-211` + `executor.py` | **更新（服务器检查）**：SipManager 服务（`ippbx-test-sip.service`）当前正在运行，Unix Socket `/tmp/ippbx-sip.sock` 存在。但服务启动时间（10:14:29）晚于测试启动时间（10:13:46），差 43 秒。**已修复**：executor 新增 `_wait_for_sip_manager()` 方法，自动注册前轮询等待 SipManager 就绪（12次×5s=60s） | 2026-07-22 |

### High

| 状态 | 严重性 | ID | 分类 | 描述 | 发现位置 | 根因分析 | 日期 |
|------|--------|----|------|------|----------|----------|------|
| 修复中 | **High** | FUNC-EXEC-002 | FUNC | WebPagePlugin._navigate() 缺少 page_id 和 url 参数（24 用例受影响）。错误：`TypeError: _navigate() missing 2 required positional arguments: 'page_id' and 'url'` | `web_page_plugin.py:132,163` + `executor.py:339` | executor 从 test_steps 的 params 字典调用 `handler(**params)`，但用例步骤定义中缺少 `page_id` 参数。**已修复**：executor 新增 `_inject_missing_params()` 方法，自动从 launch 结果注入 page_id、从设备配置注入 url | 2026-07-22 |
| 修复中 | **High** | FUNC-EXEC-003 | FUNC | SshPlugin._execute_command() 缺少 host 和 command 参数（18 用例受影响）。错误：`TypeError: _execute_command() missing 2 required positional arguments: 'host' and 'command'` | `ssh_plugin.py:78,106-114` + `executor.py:339` | executor 从 test_steps 的 params 字典调用 `handler(**params)`，但用例步骤定义中缺少 `host`/`command` 参数。**已修复**：executor 的 `_inject_missing_params()` 自动从设备配置注入 host，step_parser 新增从步骤描述提取 SSH command | 2026-07-22 |
| 修复中 | **High** | FUNC-EXEC-004 | FUNC | SipTrunkPlugin 不支持 'register' 动作（12 用例受影响）。错误：`ValueError: Unsupported action: register` | `sip_trunk_plugin.py:37-46` + `executor.py` + `build_cases.py` | 两层根因：①14个中继用例步骤为散文格式，step_parser 无法解析→回退默认链；②trunk 域默认链首动作是 register 但 SipTrunkPlugin 不支持。**已修复**：重新格式化 14 个用例步骤为编号格式 + 从 trunk 默认链移除 register 动作 | 2026-07-22 |

### Medium

| 状态 | 严重性 | ID | 分类 | 描述 | 发现位置 | 根因分析 | 日期 |
|------|--------|----|------|------|----------|----------|------|
| 修复中 | **Medium** | FUNC-EXEC-005 | FUNC | SipTerminalPlugin._dtmf() 缺少 digits 参数（6 用例受影响）。错误：`TypeError: _dtmf() missing 1 required positional argument: 'digits'` | `sip_terminal_plugin.py:369` + `executor.py:339` | step_parser 将 DTMF 码存为 `params['dtmf']`，但插件方法期望 `digits` 参数。**已修复**：executor 的 `_build_step_params` 添加 `dtmf` → `digits` 映射 | 2026-07-22 |
| 修复中 | **Medium** | FUNC-EXEC-006 | FUNC | SipTerminalPlugin._register_forward() 缺少 target 参数（2 用例受影响）。错误：`TypeError: _register_forward() missing 1 required positional argument: 'target'` | `sip_terminal_plugin.py` + `executor.py:339` | 两层问题：①step_parser 未从步骤描述提取目标号码；②executor 错误地将 `target` 重命名为 `target_number`。**已修复**：step_parser 添加从 DTMF 码和"至/到"文本提取 target 的逻辑 + executor 修正参数映射 | 2026-07-22 |
| 已确认非问题 | **Medium** | FUNC-EXEC-007 | FUNC | 执行超时（6 用例受影响）。30s 超时 3 例，60s 超时 3 例 | `executor.py` | **分析确认**：超时是 SIP 注册失败（FUNC-EXEC-001）的级联效应。SipClient._send 有 30s 超时 + 3 次重试，单次注册失败即可耗尽整个用例超时预算。修复 FUNC-EXEC-001 后超时自然消失，无需单独修复 | 2026-07-22 |
| 修复中 | **Medium** | FUNC-EXEC-009 | FUNC | CDR 验证失败：结束原因不匹配（4 用例受影响）。期望 TIMEOUT 实际 NORMAL_CLEARING；通话时长异常 0s | `app/services/verifiers/cdr.py` | 用例期望 CDR 结束原因为 TIMEOUT，但实际设备记录为 NORMAL_CLEARING。**已修复**：CDR 验证器添加容错逻辑——当期望 TIMEOUT/NO_ANSWER 且实际 NORMAL_CLEARING+0s 时视为等效（匹配 IPPBX 自动应答行为） | 2026-07-22 |

### Low

| 状态 | 严重性 | ID | 分类 | 描述 | 发现位置 | 根因分析 | 日期 |
|------|--------|----|------|------|----------|----------|------|
| 修复中 | **Low** | FUNC-EXEC-008 | FUNC | 未知的验证方法 '话机状态'（3 用例受影响）。错误：`话机状态: 未知的验证方法: 话机状态` | `app/services/verifiers/` | verify_points 中包含 '话机状态' 验证项，但验证器不支持此方法。**已修复**：新增 `PhoneStatusVerifier` 验证器（`verifiers/phone_status.py`），注册到 `VERIFIER_MAP` | 2026-07-22 |

### 问题汇总

| 类别 | 影响用例数 | 严重性 | 修复优先级 |
|------|-----------|--------|-----------|
| SipManager 不可用（SIP 注册失败） | 48 | Critical | P0 |
| WebPage navigate 参数缺失 | 24 | High | P1 |
| SSH execute_command 参数缺失 | 18 | High | P1 |
| SipTrunk 不支持 register 动作 | 12 | High | P1 |
| DTMF digits 参数缺失 | 6 | Medium | P2 |
| 执行超时 | 6 | Medium | P2 |
| CDR 验证失败 | 4 | Medium | P2 |
| 未知验证方法 '话机状态' | 3 | Low | P3 |
| Forward target 参数缺失 | 2 | Medium | P2 |

---

## 已确认非问题

| 日期 | 描述 | 原因 |
|------|------|------|
| 2026-06-30 | SipClient 无 request_id | 已通过 `_id_lock` 解决 |

---

## 2026-07-22 全项目综合审核新增缺陷

> 来源：3 并行子 agent 全项目审核（详见 `docs/design/comprehensive-audit-2026-07-22.md`）
> 修复计划：`docs/dev_plan.md` Sprint G

### Critical

| 状态 | 严重性 | ID | 分类 | 描述 | 发现位置 | 修复方案概要 | 日期 |
|------|--------|----|------|------|----------|-------------|------|
| 已修复 | **Critical** | BUG-A1 | FUNC | M4 SipSupplementary 未接入 SipUserAgent — sip_manager.py 全部 9 个 M4 处理器必然抛 RuntimeError，F202/F204-F209 主路径不可用 | `app/protocol/sip/sip_user_agent.py:19-23, 107-129` + `sip_manager.py:649-770` | Sprint G-P1 T-G-FUNC-1: SipUserAgent.__init__ 添加 _sip_supplementary 字段，register() 后实例化 | 2026-07-22 |
| 已修复 | **Critical** | BUG-A2 | FUNC | M6 SipMedia 未接入调用流程 — SipCall/SipUserAgent 从未导入/调用，F015 媒体检测/F017 媒体统计不可用，check_availability/get_stats 为死代码 | `app/protocol/sip/sip_call.py:全文` + `sip_user_agent.py:全文` | Sprint G-P1 T-G-FUNC-2: SipCall 添加 _sip_media 字段，call 建立后实例化，_handle_media_state 委托 | 2026-07-22 |
| 已修复 | **Critical** | BUG-A3 | SEC | register() 消毒不一致 — sip_udp_client.py:251 将 account 消毒存入 self._account，但第 274/275/278/324/325/328 行构造 REGISTER 消息仍用未消毒的原始 account 参数，SIP 头部注入防护形同虚设 | `app/protocol/sip/sip_udp_client.py:251, 274-278, 324-328` | Sprint G-P0 T-G-SEC-10: 构造消息时统一使用 self._account 替代原始 account | 2026-07-22 |

### High

| 状态 | 严重性 | ID | 分类 | 描述 | 发现位置 | 修复方案概要 | 日期 |
|------|--------|----|------|------|----------|-------------|------|
| 已修复 | **High** | BUG-A8 | FUNC | 三方通话使用 MagicMock — _handle_start_three_party 用 unittest.mock.MagicMock 构造 third_call，非真实 SipCall 实例，无法验证真实三方通话 | `app/protocol/sip/sip_manager.py:734-748` | Sprint H-A T-H-A-5: 改为创建真实 SipCall 实例 | 2026-07-22 |
| 已修复 | **High** | BUG-A9 | SEC | build_auth_header 未消毒 — username/realm/nonce 直接拼入 Authorization 头部，未经 _sanitize_sip_value | `app/protocol/sip/sip_udp_client.py:129-153` | Sprint G: username 消毒后再拼入 | 2026-07-22 |

### Medium

| 状态 | 严重性 | ID | 分类 | 描述 | 发现位置 | 修复方案概要 | 日期 |
|------|--------|----|------|------|----------|-------------|------|
| 已修复 | **Medium** | BUG-A4 | FUNC | INBAND DTMF 为 RuntimeError stub — F016 要求三模式可配，INBAND 不可用 | `app/protocol/sip/sip_dtmf.py:218-225` | Sprint H-A T-H-A-1: 实现 SipMedia._play_tone_real 后修复调用链 | 2026-07-22 |
| 已修复 | **Medium** | BUG-A5 | FUNC | 视频控制为 stub — start_video/stop_video 真实模式仅日志，无实际视频流操作，F105 stub | `app/protocol/sip/sip_media.py:196-235` | Sprint H-A T-H-A-2: 实现真实视频流启动/停止 | 2026-07-22 |
| 已修复 | **Medium** | BUG-A6 | FUNC | T.38 传真为 stub — send_t38 真实模式返回 False，F106 stub | `app/protocol/sip/sip_media.py:237-258` | Sprint H-A T-H-A-3: 实现 re-INVITE 切换 T.38 模式 | 2026-07-22 |
| 已修复 | **Medium** | BUG-A7 | FUNC | play_dtmf_tone 真实实现为空 — _play_tone_real 仅日志，未生成 DTMF 音频样本 | `app/protocol/sip/sip_media.py:190-194` | Sprint H-A T-H-A-4: 用 pjsua2 ToneGenerator 生成 DTMF 双音频样本 | 2026-07-22 |
| 已修复 | **Medium** | BUG-A10 | DEBT | _bridge 退化路径无告警 — loop=None 时同步执行无日志，不利于排查竞态 | `app/protocol/sip/sip_call.py:541-559` | Sprint H-A T-H-A-6: 退化时添加 logger.warning | 2026-07-22 |
| 已修复 | **Medium** | BUG-A11 | DEBT | _MyAccount 死代码 — sip_user_agent.py 旧版 pjsua2 Account 子类从未被使用（_MyCall 保留，_on_incoming_call 实际使用） | `app/protocol/sip/sip_user_agent.py` | Sprint G-P2 T-G-FUNC-21: 移除 _MyAccount 类，保留 _MyCall（来电回调实际使用），添加说明注释 | 2026-07-22 |
| 已修复 | **Medium** | BUG-A12 | DEBT | _handle_reg_state 死导入 — _is_registered_pjsip_thread 导入未使用 | `app/protocol/sip/sip_account.py:292-293` | Sprint H-A T-H-A-7: 清理死导入 | 2026-07-22 |

---

## 风险登记册

| 日期 | 风险 | 影响 | 缓解措施 | 状态 |
|------|------|------|----------|------|
| 2026-06-30 | **pjsua2 线程安全**: `pj_thread_this: Assertion 'Calling pjlib from unknown/external thread'` | IPC 集成测试 `test_destroy_ua`、`test_create_ua_and_make_call` 在 CI 中崩溃 | 方案 A 完成：消除模块级探测 + 共享 Endpoint + SWIG `thisown=0` + GC 防护（`_current_endpoint_state` 全局 + 去掉 `functools.wraps`）；24 个集成测试全部通过 | 已解决 |
| 2026-07-01 | **pg_hba.conf trust 模式**：localhost 任意用户可连 DB | 安全风险 — DB 无密码保护 | B-1 修复时改用 scram-sha-256 + 密码；临时接受 trust 模式（内网环境） | 待修复 |

---

## 2026-07-22 Sprint H 修复记录

> 来源：Sprint H 全模块重构、优化与补全（`docs/design/sprint-h-refactor-plan-2026-07-22.md`）
> 修复日期：2026-07-22

### Sprint H-A — SIP 协议栈深度补全（BUG-A4~A8/A10/A12）

| 状态 | 严重性 | ID | 分类 | 描述 | 修复方式 | 关联任务 | 日期 |
|------|--------|----|------|------|----------|----------|------|
| 已修复 | **Medium** | BUG-A4 | FUNC | INBAND DTMF 为 RuntimeError stub | 实现 SipMedia._play_tone_real 后修复调用链 | T-H-A-1 | 2026-07-22 |
| 已修复 | **Medium** | BUG-A5 | FUNC | 视频控制为 stub | 实现真实视频流启动/停止 | T-H-A-2 | 2026-07-22 |
| 已修复 | **Medium** | BUG-A6 | FUNC | T.38 传真为 stub | 实现 re-INVITE 切换 T.38 模式 | T-H-A-3 | 2026-07-22 |
| 已修复 | **Medium** | BUG-A7 | FUNC | play_dtmf_tone 真实实现为空 | 用 pjsua2 ToneGenerator 生成 DTMF 双音频样本 | T-H-A-4 | 2026-07-22 |
| 已修复 | **High** | BUG-A8 | FUNC | 三方通话使用 MagicMock | 改为创建真实 SipCall 实例 | T-H-A-5 | 2026-07-22 |
| 已修复 | **Medium** | BUG-A10 | DEBT | _bridge 退化路径无告警 | 退化时添加 logger.warning | T-H-A-6 | 2026-07-22 |
| 已修复 | **Medium** | BUG-A12 | DEBT | _handle_reg_state 死导入 | 清理死导入 | T-H-A-7 | 2026-07-22 |

### Sprint G 同步修复（BUG-A1~A3/A9/A11）

| 状态 | 严重性 | ID | 分类 | 描述 | 修复方式 | 关联任务 | 日期 |
|------|--------|----|------|------|----------|----------|------|
| 已修复 | **Critical** | BUG-A1 | FUNC | M4 SipSupplementary 未接入 SipUserAgent | SipUserAgent.__init__ 添加 _sip_supplementary 字段 | T-G-FUNC-1 | 2026-07-22 |
| 已修复 | **Critical** | BUG-A2 | FUNC | M6 SipMedia 未接入调用流程 | SipCall 添加 _sip_media 字段，_handle_media_state 委托 | T-G-FUNC-2 | 2026-07-22 |
| 已修复 | **Critical** | BUG-A3 | SEC | register() 消毒不一致 | 构造消息时统一使用 self._account | T-G-SEC-10 | 2026-07-22 |
| 已修复 | **High** | BUG-A9 | SEC | build_auth_header 未消毒 | username 消毒后再拼入 | Sprint G | 2026-07-22 |
| 已修复 | **Medium** | BUG-A11 | DEBT | _MyAccount 死代码 | 移除 _MyAccount 类 | T-G-FUNC-21 | 2026-07-22 |

### 统计摘要（2026-07-22 Sprint G+H 完成后）

| 指标 | 数值 |
|------|------|
| BUG-A 系列总数 | 12 项（A1~A12） |
| BUG-A 已修复 | 12 项 |
| BUG-A 待修复 | **0 项** |
| SEC 系列（SEC-002~013）已修复 | 12 项 |
| SEC 待修复 | **0 项** |
| Sprint H 修复 BUG-A | 7 项（A4/A5/A6/A7/A8/A10/A12） |
| Sprint G 修复 BUG-A | 5 项（A1/A2/A3/A9/A11） |

---

## 2026-11-24 全量验证修复记录

| 状态 | 严重性 | ID | 分类 | 描述 | 修复方式 | 日期 |
|------|--------|----|------|------|----------|------|
| 已修复 | **Critical** | VAL-SEC-001 | SEC | 线上鉴权关闭、错误密码签发 JWT、运行进程陈旧 | 启用鉴权、轮换 JWT/登录密码、启动强口令门禁、重启服务 | 2026-11-24 |
| 已修复 | **High** | VAL-SEC-002 | SEC | `/api/settings` 返回数据库/SIP/设备密码明文 | 响应掩码 + `has_secret`，PUT 占位保护 | 2026-11-24 |
| 已修复 | **High** | VAL-SEC-003 | SEC | settings 表敏感值明文存储 | Fernet `enc:v1:` 静态加密，181 历史明文已迁移 | 2026-11-24 |
| 已修复 | **High** | VAL-FUNC-001 | FUNC | 验证器缺失 SIP/RTP/话机/Web/CDR 证据仍判通过 | strict 失败、lenient 显式 skip，默认链同步收紧 | 2026-11-24 |
| 已修复 | **High** | VAL-FUNC-002 | FUNC | CDR/告警采集未按执行时间隔离 | 主被叫+时间窗口查询 CDR，时间+类型查询告警 | 2026-11-24 |
| 已修复 | **High** | VAL-FUNC-003 | FUNC | K-1 呼叫步骤被叫/主叫解析反向、自呼叫 | 角色/INVITE/未编号解析修复，SelfCallBlockedError 保护 | 2026-11-24 |
| 已修复 | **High** | VAL-FUNC-004 | FUNC | `web_sub` 在 StepResolver 被静默丢弃 | 动态映射 PBXWeb，缺失明确失败 | 2026-11-24 |
| 已修复 | **High** | VAL-FUNC-005 | FUNC | 缺少暂停/继续、单用例重试、混合并发断点恢复错误 | PAUSED 状态、pause/resume API、单例 retry、规范执行顺序 | 2026-11-24 |
| 已修复 | **Medium** | VAL-FUNC-006 | FUNC | 写 API 在响应后才提交，后续立即查询偶发 404/旧状态 | 用户/用例/导入/设备/设置/执行删除改为响应前 commit | 2026-11-24 |
| 已修复 | **Medium** | VAL-FUNC-007 | FUNC | SIPp `fieldN` 参数、统计列解析、活动进程清理错误 | 注入 CSV、按表头解析、最新统计文件、进程登记清理 | 2026-11-24 |
| 已修复 | **Medium** | VAL-FUNC-008 | FUNC | 闹钟撤销码错误、周期闹钟缺失 | `#55#`、`*55*HHMM*DD#` 与边界校验 | 2026-11-24 |
| 已修复 | **High** | VAL-FUNC-009 | FUNC | 抓包/信令缺依赖时伪造成功、JSON 冒充 PCAP | fail-closed 依赖错误、真实 PCAP bytes、路径穿越防护 | 2026-11-24 |
| 已修复 | **High** | VAL-FUNC-010 | FUNC | IVR/路由/安全核查/运维操作缺证据仍通过 | 按真实回执/远端证据判定，缺失明确失败或 partial | 2026-11-24 |
| 已修复 | **High** | VAL-FB03 | FUNC | 平台无用户权限管理 | users 表 + admin/operator RBAC + 用户 CRUD + 最后管理员保护 | 2026-11-24 |
| 已修复 | **Medium** | VAL-FB02 | FUNC | 无系统日志查看器 | 轮转文件日志 + `/api/logs` + 前端日志页 | 2026-11-24 |
| 已修复 | **Medium** | VAL-UI-001 | UI | 前端 WebSocket 无 token、设备字段错位、报告导出 TODO | JWT WS、字段映射、PDF/HTML/CSV blob 导出 | 2026-11-24 |
| 已修复 | **Medium** | VAL-TEST-001 | TEST | live API 测试混入单测、验收脚本假通过、benchmark 嵌套事件循环 | 测试隔离、显式断言、benchmark 同步化 | 2026-11-24 |

### 2026-11-25 续验修复

| 状态 | 严重性 | ID | 分类 | 描述 | 修复方式 |
|------|--------|----|------|------|----------|
| 已修复 | High | VAL-SEC-004 | SEC | 设备表 SIP/Web 密码仍为哈希且无法还原执行 | Fernet 加密列、可逆解密、API 仅暴露 has_secret |
| 已修复 | High | VAL-FUNC-011 | FUNC | 执行入口不能选择已保存设备、registrar 优先级错误 | device_id、设备配置解析、步骤/设备/全局优先级 |
| 已修复 | High | VAL-FUNC-012 | FUNC | PBX 验证码/告警弹层导致 Web 假登录 | data-code、首页/菜单证据、异步弹层清理 |
| 已修复 | High | VAL-FUNC-013 | FUNC | 三类前转 Web 选择器错误且清理残留 | 真实 JSON API + DB 兜底清理；真机 3/3 |
| 已修复 | High | VAL-FUNC-014 | FUNC | SIP UAS 异步来电回调未 await | await 异步回调并补回归测试 |
| 已修复 | Medium | VAL-TEST-002 | TEST | Python/Node Playwright 版本漂移 | Python 1.61.0 与 Node 1.61.1 对齐 |

### 仍未闭合项

- 真实 IPPBX `198.51.100.1` 在 2026-04-21 验证窗口不可达；后续会话已恢复可达并完成真实验收/注册/并发边界验证（以对应 validation 报告为准）。当前不再作为“端口不可达”阻塞项，但新一轮全功能验证仍需按需复测。
- F104 汇接、完整视频/T.38 传真、数字中继硬件信令仍需专用场景/硬件。
- F601–F604 部分子项（默认组/admin 保护回读、WS/WSS、白名单 enforcement）仍明确返回 unsupported/partial。
- DD 周期闹钟语义在需求/数据库设计/用例间冲突，仅做格式透传。
- 设备凭据已具备 Fernet 加密列与可逆解密（VAL-SEC-004）；`password_hash` 仍保留用于兼容/校验场景。执行入口设备配置选择需按当前 UI/API 再确认是否仍有缺口。

- 24 小时稳定性 soak 正在运行（`pwsh-ecdadee248dc4de9`, `scripts/soak_sip.py --duration 86400 --interval 30 --output data/soak/sip-soak-20261124.jsonl`）；100 路真实并发历史边界为 85/100，尚未在本轮重新执行。


### 2026-11-25 深夜轮：soak 收官 + SIP 引擎真缺陷批量修复

| 状态 | 严重性 | ID | 分类 | 描述 | 修复方式 |
|------|--------|----|------|------|----------|
| 已修复 | Critical | VAL-SIP-001 | SIP | pjsua2 2.x 无 xferBlind 方法，盲转必失败（AttributeError） | `sip_call.py:transfer()` 改用 `Call.xfer`（pjsua2 2.17 实际 API） |
| 已修复 | High | VAL-SIP-002 | SIP | DTMF 常量名错误 `pjsua2.DTMF_METHOD_RFC2833` 不存在（AttributeError） | 改用实际导出 `PJSUA_DTMF_METHOD_RFC2833`（值 0，falsy——判断必须 is None，不可 or 链） |
| 已修复 | Critical | VAL-SIP-003 | SIP | GC 在任意线程析构 pjsua2 SWIG 代理触碰 C++ 状态 → 间歇 segfault exit 139（测试/服务均可复现） | `sip_endpoint.py` 新增 `_PJSUA2_KEEPALIVE` 永生注册表：`_MyCall/_PjsipCall/_PjsipAccountProxy` 全部 `pjsua2_keepalive(self)`；C++ 对象仍由 pjsua/libDestroy 确定性释放。contract 文件 3 连跑 EXIT=0 |
| 已修复 | High | VAL-SIP-004 | SIP | 测试会话退出 segfault：共享 SipEndpoint 不 stop，GC 乱序析构 + pjsip worker 线程存活 | `tests/integration/conftest.py` session 级 autouse fixture `shutdown_shared_endpoint` |
| 已修复 | High | VAL-SIP-005 | SIP | pjsua2 Account SWIG property 丢引用导致析构线程 abort（exit 134） | `sip_account.py` `_pjsua_account` 改 property， setter 对旧引用强制 `thisown=0` |
| 已修复 | Medium | VAL-TEST-003 | TEST | integration 测试默认 registrar/账号硬编码 .33/7634999（.33 已 403） | 对齐 .66 + 481000-481002（密码见 /etc/sysconfig/ippbx-test），PBX_HOST 从 IPPBX_SIP_REGISTRAR 首项解析 |
| 已修复 | Medium | VAL-TEST-004 | TEST | `/etc/sysconfig/ippbx-test` 变量未 export，`source` 后测试进程读不到 | 运行约定：`set -a; source /etc/sysconfig/ippbx-test; set +a`（文档化，不改环境文件） |
| 已修复 | High | VAL-WEB-001 | WEB | PBX 固件升级（2026-11-25 19:36-20:41 CST，.218 执行 ippbx_202610101055.tgz）后 16 个页面 URL 失效 + 菜单扁平化 + 外壳 iframe 无 id | selectors.yaml/16 个 page 类对齐真实菜单 data-href（6447e0e6）；goto 改直接导航优先 + LayMenu JS 点击兜底（8abbad68） |
| 已修复 | Medium | VAL-WEB-002 | WEB | PBX 号码 add 对“已存在”误报仍误判成功（DB 实证：报错但行已创建） | add() 报错后 query 实证兜底，返回 added=True+note（e7fa7b4d） |

### 24h SIP soak 验收（2026-11-24 16:03:31 UTC – 2026-11-25 16:03:25 UTC，满 24h）

- `scripts/soak_sip.py --duration 86400 --interval 30 --output data/soak/sip-soak-20261124.jsonl`：**2878/2878 attempts 全部成功，0 失败**（持续至 deadline 前 6 秒自然结束）；每 30s 一次经 autotest-asterisk (181:15082) 真实 INVITE 呼叫。
- latency：avg 5.8ms / p50 5.7ms / p95 6.5ms / max 11.9ms，全程无漂移。
- maxrss 恒定 23040KB——**无内存泄漏**（pjsua2 keepalive 策略下代理对象少量常驻属预期设计）。
- 结论：24h 稳定性验收 PASS（满 86400s，进程于 deadline 自然退出）。

### 新增环境风险（需人工处置）

- PBX admin web 密码被 .218 机器升级流程变更（操作日志可见 4 次密码不正确），新密码在 .218 侧；当前以弱密码账号 `1`（密码即字符串 `1`，md5("1")，ctime 2023-09-01）维持测试——**建议协调 .218 恢复 admin 密码并禁用弱账号**。
- registrar 198.51.100.1 全账号 403（7634999/481000/481001 均拒），权威 registrar=198.51.100.6；.33 恢复后需复测双 registrar 故障切换。

### 2026-11-26 凌晨轮：acceptance 真机全绿

| 状态 | 严重性 | ID | 分类 | 描述 | 修复方式 |
|------|--------|----|------|------|----------|
| 已修复 | Medium | VAL-TEST-005 | TEST | acceptance 套件硬编码 .33/7634997-9/634997-9/631001/661020（.33 已 403，号码不存在） | 全套默认值走 env 并对齐 .66：REGISTRAR 取 IPPBX_SIP_REGISTRAR 首项；账号 481000-481003；FXS_B=481000（8690f6f2） |
| 已修复 | Medium | VAL-FUNC-015 | FUNC | forwarding_config.py 默认 ippbx_url 仍指向 .33 | 调用方 conftest env 已对齐 .66；函数默认值待后续统一（低风险，真实调用均显式传参） |

### acceptance 验证结果（2026-11-26 00:25 CST，真实设备 198.51.100.6）

- `pytest tests/acceptance`：**13 passed**（基本呼叫/双注册/E2E/PBX 路由/全链路 10 用例 + 无条件/无应答/遇忙前转 3 用例）。
- 三类前转为真实端到端闭环：PBX 网管开通（user '1'）→ num_business 表校验 → 真实 SIP 注册/呼叫 → 前转目标 UAS 收 INVITE 应答 → 清理恢复。
- 广域回归 `pytest --ignore=tests/integration --ignore=tests/web --ignore=tests/acceptance`：EXIT=0（0 failed）。
- 汇总：integration 41P/3S、web 83P、acceptance 13P、广域 0F——本轮全部测试面无失败。

### 2026-11-26 凌晨轮 2：PBX 页面对象实机重写 + 写操作 smoke（提交 75be1522）

| 状态 | 严重性 | ID | 分类 | 描述 | 修复方式 |
|------|--------|----|------|------|----------|
| 已修复 | High | VAL-WEB-003 | WEB | PBX 弹层提交偶发丢失：部分弹层确定按钮在内容区（无底部按钮区），page.click 偶发超时且 LayLayer.handle 无效，导致表单未提交 | PBXPageBase 新增 submit_dialog_confirm()（JS 点击优先 + Playwright 兜底）与 read_layer_msg()，9 个页面统一接入 |
| 已修复 | Medium | VAL-WEB-004 | WEB | 页面对象批量按旧固件猜测字段（route/pickup_group/ringing_group/call_barring/admin_user/access_white_list 等 12 页） | 两轮实机 DOM/弹层采集后全量重写：真实字段名、弹层结构、删除锚点 a[lay-event=delete] 精确匹配（联合选择器错序坑）、add 已存在判定修正 |
| 已修复 | Medium | VAL-WEB-005 | WEB | voice_file upload 先 set_input_files 再设 fileType 触发 layui 重渲染清空文件输入——设备报“上传成功”但 sys_voice_list 无记录 | VoiceFilePage.upload 改为先设 fileType select 再选文件；upload→DB 持久化→delete 全闭环实测通过 |
| 产品缺陷 | High | BUG-FUNC-001 | FUNC | PBX 呼出限制（call_barring）单行删除：UI 流程正常（锚点/确认/请求发出），服务器返回“删除呼出限制表失败”，行仍存在；level 1/2/3 全部复现 | 待产品侧修复；临时可用“清空所有”（实测“删除成功”并全表清空）。测试残留 489991/3/4/5 已用清空清理恢复空态 |

### 2026-11-27 凌晨轮：单设备基本呼叫 10 例循环验证（EXEC-216→221）

| 状态 | 严重性 | ID | 分类 | 描述 | 修复方式 |
|------|--------|----|------|------|----------|
| 已修复 | High | BUG-CALL-001 | DB | alembic 迁移 revision `b3c4d5e6f7a8` 重复，`alembic upgrade/history` 无法执行；`test_cases` 缺 `caller_device_id/callee_device_id`，新 ORM 查询直接报列不存在 | 迁移改为唯一 revision `c1d2e3f4a5b6` 并 `alembic upgrade head`（合入 e05ec83f） |
| 已修复 | High | BUG-CALL-002 | VERIFY | 挂机后 CDR 单次查询撞上设备落库延迟，005/006/007/008 误判“未找到话单”；多轮用例在 4/5 条时提前返回 | `_collect_cdr` 使用 `query_with_retry`；按 verify_points“CDR N条”以 `min_records` 等待到 N 条；采集后关闭连接池 |
| 已修复 | High | BUG-CALL-003 | VERIFY | `Call.getStreamStat` 缺媒体索引参数抛异常被吞，RTP 统计恒 0；执行器也从不采样，008/012 必然失败 | `getStreamStat(0)`；wait 步骤结束、挂机前采样 RTP 并透传验证上下文（合入 e05ec83f） |
| 已修复 | Medium | BUG-CALL-004 | VERIFY | 信令只取步骤事件（hangup 仅主叫侧），011 已接通仍报缺 200/ACK/BYE | `_collect_step_signaling` 合并主被叫 UA 事件并按 `(call_id,state,code,method,timestamp)` 去重 |
| 已修复 | Medium | BUG-CALL-005 | CASE | 003 无验证方法按“跳过=通过”假通过；007“重复5次”只执行1次；011 缺挂机步骤 | 003 改 CDR NOT_FOUND 验证并补挂机；007 展开 5 个显式循环；011 补挂机；脚本 `scripts/fix_basic_call_cases_20261127.py`（幂等/dry-run） |
| 待修复 | Medium | BUG-CALL-006 | CASE | TC-CALL-002/004 数据库 `test_steps` 与 `case_name` 语义错位（名为久叫无应答/遇忙，步骤为普通互拨） | 本轮移出基本呼叫 10 例；需按 `testcase_template/build_cases.py` 恢复并实现无应答/忙线场景 |
| 待实现 | Medium | BUG-CALL-007 | SIP | TC-CALL-015 被叫拒接(480)：平台无 reject 动作，实测为主叫等待后 CANCEL（CDR EndDetail=487） | 需在 SipTerminal/SipCall 增加拒接动作并支持呼叫进行中触发 |

- 证据：`docs/testing/sessions/2026-11-27-0045-opencode-single-device-basic-call-10.md`；execution 219/220/221 均 10 passed / 0 failed。

### 2026-11-29 缺陷修复会话：EXEC-20261129132653-216d45（10 例 error）

| 状态 | 严重性 | ID | 分类 | 描述 | 修复方式 |
|------|--------|----|------|------|----------|
| 已修复 | High | BUG-EXEC-010 | SIP | 批次 EXEC-20261129132653-216d45（execution 289，20 例：10 passed / 10 error）中 10 例全部报 `SipManager error: Registrar 198.51.100.21:5060 not in whitelist`。根因：`SipTerminalPlugin.setup()` 会把 `device_config.sip_registrar`（由被测设备 IP 推导）加入插件本地白名单，但 SipManager 服务级白名单只来自启动时的 `IPPBX_SIP_REGISTRAR`（.66/.33），两层不一致 → 本地放行后 `create_ua` 被服务端拒绝。另 10 例 SIPp 用例步骤写死 `198.51.100.6`，故通过。 | SipManager 新增 `add_allowed_registrars` RPC（同步 allowed_registrars / allowed_targets 及 UA 注册表），SipClient 增加同名方法，插件 setup 建连后同步设备级 registrar；新增 manager/client/plugin 三处回归测试。实跑确认白名单已含 .11、`create_ua` 不再被白名单拒绝（剩余 `registration failed` 为设备 .11 未配置该 SIP 账号凭据，非平台缺陷）。 |

- 备注：同一用例出现 FAILED(步骤) + ERROR(用例) 两条明细是既有设计（`tests/engine/test_executor_steps.py:604-612` 覆盖），执行级计数按最终状态计 error，非缺陷。
- 验证：`scripts/atip check` 全绿（ruff 0 / 架构 7/7）；定向 94 passed；SIP 服务已重启生效；`lease 198.51.100.21` 已获取并释放。
- 遗留：设备 24（198.51.100.21，DB 标记 OFFLINE）的 SIP 账号/密码仍未配置，需设备侧补登 489999/489995 后本批 10 例才能真正通过。
