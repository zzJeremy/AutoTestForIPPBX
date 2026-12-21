# 下一版本设计方向：可信执行与资源治理（Trusted Execution & Resource Governance）

> 状态：草案（待评审/排期）
> 日期：2026-12-21
> 基线：`d0798753`（2026-12-19）
> 输入：外部架构评审（基于 `docs/reports/project-overview-for-review-20261221.md`）+ 对当前代码的静态核对
> 关联：`docs/design/refactor-case-execution-10x-20261218.md`、`docs/handoff/CURRENT.md`、`docs/testing/TESTING_POLICY.md`

## 0. 结论

10× 重构已把「如何让测试跑起来、跑得快」基本解决；下一版本主题切换为 **可信执行与资源治理**：

1. 每个用例执行前，能解释它需要哪些资源；
2. 每次设备写操作，有明确所有权与恢复计划；
3. 每次任务中断，能确定设备处于什么状态；
4. 每个 PASS，可追溯到属于本次执行的充分证据；
5. 每个 ERROR，有可理解、可定位的原因；
6. 每次性能提升，可证明未降低原有判定标准；
7. 每增加一种设备/实验室拓扑，不再改核心调度代码。

核心领域收敛为五个：**Authoring / Execution / Resource / Evidence / Verdict**。保留模块化单体与现有技术栈，不做全面重写、不微服务化、不引入事件溯源。

## 1. 验收口径（先于技术工作）

- 拆成三个独立指标：`REG-137 ≤760s`（已满足，665s，同口径约 8.5×）、`CAP-003 ≤760s`（已满足，558s）、`FULL-140 ≤760s`（未验证，顺序约 1223s）。不得再用「7592/665 = 11.4×」的异集合比值宣称整轮 10×。
- 不稳定集合（14 条）从「用例 ID 白名单」升级为「故障指纹登记」：case_id、failure_category、failure_fingerprint、first/last_seen、baseline_failure_rate、owner、issue_id、expires_at、allowed_deviation。门禁：新增失败指纹=0、稳定基线用例失败=0、平台未分类 ERROR=0、过期豁免=0、证据完整性违规=0。
- 性能验收补重复口径：P50/P90/P95/max 墙钟、冷启动、非 PASS 数、证据完整率。

## 2. 对当前代码的 P0 核对结果（静态，基线 d0798753）

| 评审项 | 当前代码事实 | 结论 |
|---|---|---|
| P0-02 `shard_port_pool` 回退 | `app/services/analog_loop/lanes.py::shard_port_pool` 末尾 `return pool or list(range(total))`：FWD 占满 0..9 时返回全 10 口 | 已确认，属隐式扩资源，需要显式复用契约或返回空/报错 |
| P0-06 `case_final` 唯一性 | `app/models/test_result.py` 仅 `ix_test_results_execution_id`、`ix_test_results_test_case_id`，无 `case_final` 条件唯一索引；仓库中无 alembic/迁移目录，靠 `create_all` 或手写 DDL | 已确认：仅应用层收敛，缺 DB 级唯一约束 |
| P0-07 父子资源冲突 | 批内锁 `test_tasks.py::_locks_free` 是精确字符串 `lock not in lock_owner`；`device:rig-exclusive` 与 `device:analog-port:N` 不会天然冲突，依赖相位/排序兜底 | 已确认：无资源树/冲突矩阵 |
| P0-04 失租处理 | `_lease_renew_loop` 仅周期调用 `_renew_leases_once` 并记录 `renewed/total`，续租失败只告警；没有「失租后停止新设备写操作」机制 | 已确认 |
| P0-03 跨入口资源协调 | 批次级 `resource_leases`（PG）按 `(resource_type, resource_id)` 与 execution 持有；`atip lease` 使用 181 `/var/lock` 文件锁；API worker 与 CLI/loop 仍为两套事实源 | 已确认分属两套机制，需统一 LeaseAuthority |
| P0-05 中断释放粒度 | `_release_leases` 在恢复路径调用 `release_by_execution(execution_id)`，按 execution_id 无条件删除全部租约（不校验 token/generation/worker 实例） | 已确认风险：旧实例与新恢复实例可能互释；无 attempt/generation |
| P0-08 共享 rig 证据归属 | `rig.py` 使用 append-only `_transitions` + `MonitorWindow` 起止切片，`stop_monitor_window` 按窗口索引截取；事件归属仅靠时间/端口/通道过滤 | 需继续演进：引入 event_id/call_session 关联，不能只靠切片 |
| P0-09 执行版本冻结 | `test_executions` 持久化 `test_case_ids`，未持久化用例 flow/compiled/资源契约/编译器版本摘要 | 需新增不可变 Execution Manifest |
| P0-10 必需证据/负向断言 | 激活门 C8 仅校验 `compiled.evidence.required` 非空；`assertion_engine` 支持 `response_absent`，窗口完整性校验需逐断言审计 | 需新增 C13–C18 类断言覆盖/匹配/窗口门禁 |
| P0-11 清理失败 | `cleanup_port`/`cleanup` 失败后的资源在批内锁释放后即可被复用，没有 QUARANTINED/RECOVERY_REQUIRED 状态 | 需在资源/租约状态机中加入隔离 |
| P0-12 Loop 变更分级 | Loop 已有门禁/选择性部署/回滚，但无「修改判据/PASS 条件/白名单」的独立审批等级 | 需变更等级 L0–L4 与受保护资产清单 |
| 交叉核查：Web 跨进程 | `app/core/web_session.py` 是进程级 asyncio.Lock；多 Celery 进程间不共享，跨批靠设备租约，同批靠 `device:web` 锁；FWD 5 车道页面是否共享单认证会话需按代码/真机确认 | 高优先级核实 |
| 交叉核查：事务投递 | `execution_service` 先 commit 再 `.delay()`，失败时置 ERROR；未见 Transactional Outbox | 需补投递补偿/Outbox |
| 交叉核查：并发采集 session | 每用例独立 session，但验证阶段 `asyncio.gather` 多路采集是否共用同一 AsyncSession 需逐路径审计 | 需事务边界专项核查 |

注：以上为静态代码核对，未跑真机；不改变「blocked/fail/error」语义，不触碰正在使用中的设备与租约。

## 3. 目标架构（五领域）

```text
Authoring  : flow-v1 IR / 校验 C1-C12(+C13-C18) / 编译 / 版本
Execution  : Execution Orchestrator / Frozen Plan / Attempt / Finalizer / Recovery / Cancellation
Resource   : Topology / Resource Contract / Scheduler / Allocator / Lease Authority / Recovery Guard
Evidence   : Call Correlation / Collectors / Assertion Engine / Evidence Store / Completeness
Verdict    : 唯一判定入口 / 四维状态（execution / assertion / evidence / cleanup）
```

分层约束：
- Authoring 产出 Canonical IR → 编译为不可变 Execution Plan（含资源需求、证据需求、恢复计划、版本摘要）。
- Execution 只消费冻结计划；恢复使用同一 manifest，不重新读取/编译当前最新用例。
- Resource 是唯一允许决定「能否执行、用哪条车道/端口、是否可写设备」的模块；Capability/DeviceAdapter 不再自行加锁绕过。
- Evidence 采集器只产事实（带归属 ID），Assertion Engine 只做判定，worker 不覆盖结果。
- Verdict 区分 `execution_status / assertion_verdict / evidence_status / cleanup_status`，`case_final` 为唯一终态且数据库级唯一。

### 3.1 Resource Contract 最小模型

- 资源类型：EXCLUSIVE / SHARED / READ_WRITE / CAPACITY / POOL / HIERARCHICAL / GLOBAL。
- 资源树：lab → dut → {configuration, web_session, call_plane, capacity_domain, analog_rig(port:0..9)}、sip-manager(handle/media/account)、peer PEERGW(number_pool/trunk)。
- 锁获取按树展开：持父节点锁或声明 READ_WRITE 的配置写操作，与受影响子资源冲突；整 rig 独占阻止所有端口分配。
- 车道/端口/号码从 `lanes.py` 迁到配置（profile/topology/pools/policies），Python 只保留分配与校验逻辑，不造 YAML 编程语言。
- `analog_shard_port_count` 只是并发上限，实际可用 = min(配置上限, 拓扑端口数, 健康端口数, 未占用端口数)；池空不回退全量。

### 3.2 Lease / 外部副作用状态机

```text
AVAILABLE → RESERVED → IN_USE → RELEASING → VERIFYING → AVAILABLE
                                   └──────────────→ QUARANTINED / RECOVERY_REQUIRED
```

- 租约归属：execution_id + execution_attempt_id + worker_instance_id + lease_id + generation(fencing)。
- 释放必须针对具体 lease 实例；失租/续租失败后，受控设备写入口拒绝新的写操作；未知在途状态先隔离核对再复用。
- DeviceMutation 记录（PLANNED→APPLYING→APPLIED→VERIFIED→RESTORING→RESTORED / UNKNOWN / RESTORE_FAILED）。
- 预检拆两层：StaticPreflight（格式/参数/平台配置/资源需求计算，无需租约）与 LivePreflight（设备状态/能力/恢复条件，必须在有效租约+恢复计划后）。
- `atip lease`（/var/lock）作为本机保护层，但权威所有权统一到 LeaseAuthority/PG，CLI/worker/loop 共用同一入口。

### 3.3 执行与证据

- 引入执行实例模型：Execution → ExecutionCase → Attempt → StepResult/Evidence → FinalResult；步骤运行标识含 attempt/iteration/step，避免重试/循环证据覆盖。
- Transactional Outbox 解决 DB 提交与 Celery 投递双写窗口；终态写入与 checkpoint/证据引用同事务边界。
- LogicalCall/CallLeg 关联：execution/case/attempt/call_session/SIP Call-ID/ESL UUID/PBX session/CDR ID/RTP/端口/时间观察；证据归属分 A/B/C/D 级，不明确判 INCONCLUSIVE。
- 负向断言（缺席）必须证明采集健康+窗口完整+范围有效才可 PASS。
- 证据资产状态机 PENDING→UPLOADING→STORED→VERIFIED→AVAILABLE / FAILED / ORPHANED / DELETED；必需证据未就绪不得 PASS。
- 证据四维状态与 `overall_status` 分离展示。

## 4. 分阶段路线（参考 10–14 周）

### 阶段 0（1–2 周）：冻结基线与正确性补强
- 修订验收口径；固化 140 条 Execution Manifest；核对端口池复用语义；加 `case_final` 条件唯一索引与幂等终态；核查跨进程资源锁与并发采集 session；整理 14 条不稳定用例故障指纹；定义平台不变量文档 `docs/architecture/platform-invariants.md`；固化原始性能基线。
- 验收：`atip check`/`atip unit` 通过；现有真机回归无判定下滑；不变量测试映射齐全。

### 阶段 1（2–3 周）：资源协调与拓扑模型
- Resource Contract、资源树与冲突矩阵、LeaseAuthority 统一、恢复/隔离状态、拓扑 schema 与 `atip topology validate|explain`、车道一等对象、资源预算、影子调度器与确定性调度模拟器（离线）。
- 原调度器仍为正式路径，新模型影子判定记录差异；相位保留，逐项等价替换。
- 验收：影子对比 0 未解释冲突；离线模拟无死锁/饥饿/超配；`atip topology validate` 进 L0 门禁。

### 阶段 2（2–3 周）：执行可靠性与恢复
- ExecutionCase/Attempt、冻结计划、DeviceMutation、失租处理、清理/恢复确认、统一终态收敛、Outbox、恢复矩阵测试（离线状态机 + 受控真机窗口）。
- 验收：kill/恢复/重复投递矩阵全过；清理失败资源不重新分配；失租后无新写操作。

### 阶段 3（2–3 周）：证据关联与结果可信度
- LogicalCall/CallLeg、共享 rig 转场事件 ID 归属、CDR/ESL/PBX 关联、负向断言窗口、业务目标断言覆盖门禁 C13+、Verifier/Assertion 职责分离。
- 验收：真机高并发批次证据完整率 100%；无跨用例证据归属；缺失/模糊证据均 INCONCLUSIVE 而非 PASS。

### 阶段 4（3–4 周）：核心拆分与性能优化
- 拆分 `test_tasks.py`、`rig.py`、断言引擎；执行甘特图 + 资源等待原因 + 领域指标；FWD 关键路径按 `phase_timings` 优化；调度器正式切换；旧开关/兼容路径逐项退出。
- 验收：行为等价回归通过；REG-137 P95 ≤760s（新口径）；核心文件职责清晰、可离线测试。

## 5. 不做清单（本版本内）

微服务化、替换 Celery、全量 Event Sourcing、直接提高全局并发、盲目加 FWD 车道、同设备多管理员并行、直接调大 UA 池、为达标强行重叠容量与回归、自动重试仅显示最终 PASS、批量自动批准派生断言、一次性拆除全部相位、把业务规则全部写成 YAML、多核心模块同时大重构。

## 6. 待源码审计清单（下一轮）

- 调度/租约：`test_tasks.py`、`case_resources.py`、`scheduler.py`、`lanes.py`、`web_session.py`、`config.py`、`config/analog_rig.yaml` + resource_leases ORM/仓储/服务 + `atip lease` 实现。
- 执行一致性：`executor.py`、`execution_service.py`、`step_runner.py`、`runtime_evidence.py`、`celery_app.py`、models/repositories。
- 证据判定：`verification.py`、`verification_adapter.py`、`assertion_engine.py`、`verifiers/`、`evidence_pool.py`、`evidence_store.py`、`cdr_collector.py`、`pbx_log/session.py`。
- 设备生命周期：`rig.py`、`forwarding_config.py`、`sip_terminal_plugin.py`、`sip_manager.py`、`builtin_actions.py`、`ua_lifecycle.py`。
