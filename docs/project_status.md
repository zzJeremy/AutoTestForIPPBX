---
last_updated: 2026-12-05
milestone: v3.2 — 用例编写 v3（flow-v1 规范格式 + 工作台）与证据完整性修复，2026-12-05 批次已落地
status: 进行中（批次已落地，剩余项见文末待闭合）
schema_version: 1
---

# 项目状态快照

## 进度摘要

| 阶段 | 状态 | 完成度 |
|------|------|--------|
| **整体完成度** | ⚠️ 核心平台已验证 | 真机/硬件/长期稳定性待闭合 |
| SIP 协议栈 — SipUserAgent mock 模式 | ✅ 已完成 | 100% |
| SIP 协议栈 — SipClient IPC 通信 | ✅ 已完成 | 100% |
| SIP 协议栈 — SipManager 服务管理 | ✅ 已完成 | 100% |
| SIP 协议栈 — IPC 集成测试 | ✅ 已完成 | 100% |
| SIP 协议栈 — 真实 PJSIP 集成测试 | ✅ 已完成 | pjsua2 SWIG v2.17 + 注册到 PBX 验证 |
| SIP 协议栈 — 纯 Python UDP SIP 客户端 | ✅ 已完成 | SipUdpClient (零依赖) |
| SIP 协议栈 — 基本呼叫 E2E 测试 | ✅ 已完成 | P2P + PBX 注册测试 |
| SIP 协议栈 — SipTerminalPlugin 集成 | ✅ 已完成 | SipUdpClient 回退机制 |
| SipTerminalPlugin — 单元测试 | ✅ 已完成 | 100% |
| SipTerminalPlugin — 集成测试 | ✅ 已完成 | 100% |
| 数据库集成 | ✅ 已完成 | 100% |
| 事件通知系统 | ✅ 已完成 | 100% |
| 开发工具链 — 全过程方案 | ✅ 已完成 | 100% |
| 前端 Playwright 测试 | ✅ 已完成 | 安全子集 93 项（2026-12-05 实跑） |
| 测试用例模板对齐 — 后端模型/迁移/API | ✅ 已完成 | 100% |
| 测试用例模板对齐 — 前端 UI 改造 | ✅ 已完成 | 100% |
| 测试用例模板对齐 — 5 条示例用例导入 | ✅ 已完成 | 100% |
| 测试用例模板对齐 — 后端单元测试 | ✅ 已完成 | 100% (28/28 通过) |
| 用例场景化重设计 — 模板/编译/AI 规则包 | ✅ 已完成 | 3 模板 + 10 条试点真机验证 |
| 用例场景化重设计 — P0 假绿防护 | ✅ 已完成 | 容量阻断 + INCONCLUSIVE + 证据门禁 |
| 用例场景化重设计 — 前端编排 UI（case-spec 槽位/审批） | ✅ 已完成 | 2026-11-30 落地（详情页场景编排 + 列表场景/评审筛选） |
| flow-v1 — 后端 IR/编译/API/引擎接线/迁移 | ✅ 已完成 | 2026-12-01 落地，49 条 structured 迁移，`atip flow verify 49/49` |
| flow-v1 — 前端流程图编辑器三视图 | ✅ 已完成 | 2026-12-01 落地，Playwright 真实后端拖拽/导入导出验收通过 |
| 测试方案（TestPlan） | ✅ 已完成 | 静态用例包 + 动态筛选 + 执行溯源；真实 API/UI 闭环 |
| PBX 设备日志 | ✅ 已完成 | 4 张表 + 解析/验证器 + 2 个前端页 + receiver service |
| 环回测试台（FXS/FXO analog_loop） | ✅ 已完成 | P0–P3 真机 12/12、40/40、10 口并发；通话中 DTMF/三方 blocked |
| 用例工作台（批量派生/机器检查/审批） | ✅ 已完成 | 2026-12-05 落地：49 条 flow 自动补 126 个断言候选，4 条激活、53 条待批；`/workbench` |
| 测试用例模板对齐 — StepParser 服务 | ✅ 已完成 | 100% |
| 测试用例模板对齐 — 用例详情页 | ✅ 已完成 | 100% |
| 测试用例模板对齐 — 前转动作支持 | ✅ 已完成 | 100% |
| 测试用例模板对齐 — 场景模板 | ✅ 已完成 | 100% |
| **PJSIP 客户端模块化（ADR-003）** | ✅ 已完成 | Sprint A ✅ B ✅ C ✅ D ✅ + 验收补漏 ✅ |
| **性能优化 — PJSUA_MAX_ACC=1024** | ✅ 已完成 | 批量注册 100 UA 成功，吞吐 95.7 UA/s |
| **2026-07-09 OCR-SIP 评审修复** | ✅ 已完成 | 24 缺陷全部修复（3C/6H/10M/5L），含 M8 IPC 集成测试 |
| **2026-07-10 自测脚本适配** | ✅ 已完成 | 10 缺陷修复（6H/4M），608 单元测试全部通过 |
| **2026-07-13 pjsua2 测试隔离** | ✅ 已完成 | 方案 A：消除探测+共享 Fixture+GC 防护，24 集成测试通过 |
| **Sprint G — 全项目综合审核修复** | ✅ 已完成 | 44 项任务（SEC-1~12/FUNC-1~22/OPS-1~6/DOC-1~4）全部完成 |
| **Sprint H-A — SIP 协议栈深度补全** | ✅ 已完成 | 7 项：BUG-A4~A8/A10/A12 修复；INBAND DTMF 实现；视频/T.38 为部分实现（T.38 仅 SDP 协商） |
| **Sprint H-B — 补充业务全面补齐** | ✅ 已完成 | 11 项：F201/F212-F224 全部实现 |
| **Sprint H-C — 中继路由与设备管理补齐** | ✅ 已完成 | 11 项：F302-F307/F407-F411。路由/配置类已实现；**数字中继信令（SS7/PRI/R2/FXO）不在平台内仿真**，F302-F305 通过 SipTerminal 拨打字冠占用中继测试 |
| **Sprint H-D — 报告导出与系统功能** | ✅ 已完成 | 7 项：F503/FB03/N014/PERF-002/FUNC-016/N018 实现 |
| **Sprint H-E — 文档治理与状态同步** | ✅ 已完成 | 5 项：dev_plan/需求/详细设计/project_status/bug_tracker 同步 |
| **2026-07-23 部署后修复** | ✅ 已完成 | 4 项缺陷修复（FUNC-028/INFRA-005/FUNC-029/FUNC-030），两轮部署+浏览器全流程验证通过 |

## 2026-12-05 修复批次（已落地）

> 里程碑 v3.2。目标：先修"证据可信度"与"用例可执行口径"，不加功能。**状态以提交/门禁为准。**

| 工作流 | 内容 | 状态 |
|--------|------|------|
| 证据完整性 | 注册失败不再记 PASSED/SKIPPED；`mark_registered` 仅在 `registered=True`；默认状态检查看返回 | ✅ 已完成 |
| 动作契约 | 动作表下沉单一来源，`step_resolver`/`step_flow`/前端调色板派生 | ✅ 已完成 |
| 验证方式契约 | `/dropdowns` 下发 `verify_method`，前端去静态副本 | ✅ 已完成 |
| 用例编写 v3 | flow-v1 为规范格式；49 条 flow 自动补 126 个断言候选，4 条激活、53 条待批 | ✅ 已完成 |
| 用例工作台 | 批量派生断言 / 机器检查 / 审批激活（`/workbench`） | ✅ 已完成 |
| 文档事实源 | README / project_status / 需求 §4 / bug_tracker / dev_plan / user_manual 对齐 | ✅ 本批次产物 |

## 活跃任务

### PJSIP 客户端模块化（ADR-003，2026-06-30 启动）

详细设计：`docs/design/pjsip-client-design.md`

**Sprint A（P0，✅ 完成）**：M1 Endpoint + M2 Account + M7 事件桥接
- ✅ T-M1-1..8: Endpoint 生命周期重构（解 OCR blocker #1 视频未禁用）
- ✅ T-M2-1..8: Account 拆分（解 OCR blocker #2 硬编码密码）
- ✅ T-M7-1..8: 事件桥接到 Redis PubSub
- ✅ T-X-1..3: OCR blocker #1/#2/#3 修复

**Sprint B（P0，✅ 完成）**：M3 Call + M5 DTMF + M6 媒体
- ✅ T-M3-1..11: Call 控制（make/answer/hangup/hold/transfer/reinvite）
- ✅ T-M5-1..8: DTMF 三模式（RFC2833/SIP INFO/INBAND）
- ✅ T-M6-1..9: 媒体引擎（RTP 统计/视频/T.38 传真）
- ✅ T-X-4..6: OCR should-fix 修复

**Sprint C（P1，✅ 完成）**：M4 补充业务 + M8 UA 容器
- ✅ T-M4-1..9: 前转/等待/三方/会议/免打扰（F201–F209）
- ✅ T-M8-1..10: UA 注册表与状态聚合（F017）+ SipManager 重构

**Sprint D（P1，✅ 完成）**：跨模块测试 + SipUdpClient 护栏
- ✅ T-X-4..6: OCR should-fix #4/#5/#8 修复
- ✅ T-X-7: 双模式契约测试（mock + real）
- ✅ T-X-10: SipUdpClient 方案 B 落地（4 动作护栏 + 埋点统计）

**验收补漏（✅ 完成）**：4 项 acceptance 修复
- ✅ 问题 1: unregister 支持 + 边界测试
- ✅ 问题 2: M8 双写一致性断言 + 测试
- ✅ 问题 3: IPC 测试 skip + 风险登记册
- ✅ 问题 4: 白名单模块级函数复用

## 已完成里程碑

### 2026-07-03: E2E 闭环测试修复 + 报告中心统计修复
- **TEST-010**: E2E 闭环测试批次号检查逻辑错误 → `"BATCH"/"batch"` 匹配改为 `"EXEC"`
- **FUNC-022**: 报告中心统计数据不更新 → 三个问题修复：
  1. `selectedDays` watcher 未调用 `loadSummary()` → 改为调用 `loadOverviewData()`
  2. 后端 `/api/report/history` 忽略 `days` 参数 → 添加 `days` 参数 + `list_by_date_range()`
  3. 前端用 `items.length` 计算总执行次数 → 使用服务端 `total`
- 验证：E2E 闭环测试 23 步全部 PASSED
- API 验证：`/api/report/history?days=30` 返回正确 `total=93`

### 2026-07-01: Bugfix 计划完成（B-1~B-7 全部修复）
- B-1: Celery worker DB URL 配置不一致 → `.env` + EnvironmentFile + event_bus disconnect
- B-2: pjsua2 单实例无法处理 B2BUA → `_calls: dict[str, SipCall]` 多 call 支持
- B-3: 报告中心前端显示空数据 → `resp.data.items` 修复
- B-4: 执行监控页无手动批次入口 → 自动拉取 + 手动输入
- B-5: StepParser 优先匹配 expect_4xx → `call` 模式提前到 `expect_4xx` 之前
- B-6: Playwright 测试无法加载 → 根因是从项目根目录运行，`cd web && npx playwright test` 正常
- B-7: DOMAIN_TO_MODULE 反向查询失败 → 新增 `MODULE_TO_DOMAIN` 反向映射
- 最终测试：162 passed, 3 warnings, 1 error（pre-existing acceptance test）

### 2026-06-30: ADR-003 验收补漏完成
- 问题 1: `_execute_udp` 新增 `unregister` 支持 + 2 个边界测试
- 问题 2: M8 双写一致性断言（`assert set(uas) == set(registry._uas)`）+ 2 个测试
- 问题 3: `test_destroy_ua` / `test_create_ua_and_make_call` 加 `@pytest.mark.skip` + 风险登记册
- 问题 4: `validate_registrar` / `validate_to_uri` 提取为模块级函数，SipManager / SipUaRegistry / SipTerminalPlugin 三处复用
- 最终回归：409 测试全绿（排除 integration / IPC / acceptance）

### 2026-06-30: PJSIP 客户端模块化（ADR-003）v1.0 完成
- Sprint A/B/C/D 全部完成
- 8 模块拆分（M1–M8）+ 70+ 子任务
- 254 个单元测试全部通过
- SipUdpClient 方案 B 落地（信令探针）
- 双模式契约测试（mock 7 测试全绿）
- OCR blocker #1/#2/#3 + should-fix #4/#5/#8 全部修复

### 2026-06-30: PJSIP 客户端模块化 Sprint C 完成
- M4 补充业务模块：sip_supplementary.py
  - 三类前转：无条件/无应答/遇忙（*57*DN# / *41*DN# / *40*DN#）
  - 呼叫等待：*58# / #58#
  - 免打扰：*56# / #56#
  - 三方通话：DTMF "3" 触发
  - 多方会议：*6 召集
  - 27 个单元测试全部通过
- M8 UA 容器模块：sip_ua_registry.py
  - SipUaRegistry：UA 生命周期管理
  - UaStatus/RegistryHealth 数据类
  - 白名单校验（allowed_registrars/allowed_targets）
  - 18 个单元测试全部通过
- SipManager 重构：
  - 集成 SipUaRegistry
  - 新增 IPC method：register_forward/cancel_forward/enable_call_waiting/disable_call_waiting/enable_dnd/disable_dnd/start_three_party/start_conference/leave_conference/get_registry_health/list_ua_status
- 248 个测试全部通过

### 2026-07-10: 自测脚本适配 — 10 缺陷修复，608 单元测试全部通过

**背景**: 代码持续演进（ADR-003 模块化、OCR-SIP 评审修复等）导致测试脚本与当前实现不匹配。

**修复统计**:
| 严重性 | 总数 | 已修复 |
|--------|------|--------|
| High | 6 | 6 |
| Medium | 4 | 4 |
| **合计** | **10** | **10** |

**关键修复**:
- **TEST-011**: `_hangup()` mock 缺少 `_send` AsyncMock → 补充 mock
- **TEST-012**: `test_e2e_basic_call.py` fixture 缺失 → 转为 `@pytest.mark.acceptance` + 环境变量
- **TEST-013**: `SipUserAgent._mock_mode` 类属性不存在 → 改为实例属性 `agent.mock_mode`
- **TEST-014**: `ScenarioResult` 字段不匹配 → 对齐 `name`/`stages`/`duration`
- **TEST-015**: `_on_incoming_call` 依赖缺失 + `_MyCall` C++ 构造挂起 → patch + asyncio.sleep(0)
- **TEST-016**: `AsyncMock(spec=)` 缺少 `_calls` 等属性 → fixture 补充
- **TEST-017**: `test_case_api.py` 无服务可达性检测 → 添加 skipif
- **TEST-018**: `pytest.ini` 缺少 markers → 注册 5 个 markers
- **TEST-019**: CI 脚本未排除独立脚本 → 更新 ignore 列表
- **TEST-020**: conftest.py 缺失 → 新建 acceptance + 更新 integration conftest

**验证**: 608 单元测试全部通过（22s），0 失败

---

### 2026-07-10: 2026-07-09 SIP 模块 OCR 评审 24 缺陷全部修复

**来源**: SIP/PJSUA 模块全面代码评审（4 位评审员，12 核心文件 + 20 测试文件）

**修复统计**:
| 严重性 | 总数 | 已修复 | 已确认非问题 |
|--------|------|--------|-------------|
| Critical | 3 | 3 | 0 |
| High | 6 | 6 | 0 |
| Medium | 10 | 10 | 0 |
| Low | 5 | 3 | 2 |
| **合计** | **24** | **22** | **2** |

**关键修复**:
- **OCR-SIP-C1**: `_on_incoming_call` 从未发出 "incoming_call" 事件 → 添加 `self._emit("incoming_call", {...})`
- **OCR-SIP-C2**: `_get_or_create_sip_call()` 单例破坏多通话 → 按 call_id 字典查找/创建
- **OCR-SIP-H1**: `_on_ua_event` 缺少事件类型 → `_emit` 注入 `type` 键
- **OCR-SIP-H2**: PJSIP 回调中使用弃用 `asyncio.get_event_loop()` → 所有模块存储 `_loop` 引用
- **OCR-SIP-H4**: 双写不一致 → `uas` 改为 property 委托给 registry
- **OCR-SIP-H5**: SIP 头部注入 → 添加 `_sanitize_sip_value()` 消毒
- **OCR-SIP-M7**: `_get_header` 不处理多行头部折叠 → RFC 3261 §7.3.1 展开
- **OCR-SIP-M8**: IPC 集成测试无条件跳过 → 模块级共享 Endpoint 复用 + SWIG 析构安全
- **OCR-SIP-L1**: SDP 重复 5 次 → 提取 `_build_sdp()` 方法

**验证**: 全部 97 个 SIP 测试通过（16 个测试文件），22 个 IPC 集成测试通过（exit code 0，无 crash）

### 2026-07-13: pjsua2 测试隔离方案 A 实施完成

**问题**: pjsua2 C++ Endpoint 单例在测试中触发 `pj_thread_this` assert abort
- 根因：模块级探测 `ep = pjsua2.Endpoint(); del ep` 污染 C++ 单例状态
- 次因：`functools.wraps` 捕获 `self` 引用，GC 在非 pjsip 线程析构 pjsua2 对象

**方案 A 实施（选定方案）**:
- ✅ 消除模块级探测：`sip_endpoint.py` 改为纯 `import` 检查
- ✅ 共享 Endpoint：`conftest.py` 使用 `_shared_state` + `_get_shared_endpoint()`
- ✅ GC 防护：`_current_endpoint_state` 全局字典替代 `functools.wraps` 闭包
- ✅ SWIG 析构安全：`sip_account.py` 添加 `__del__` 设置 `thisown=0`
- ✅ Account 引用保护：`sip_user_agent.py` 添加 `_pjsua_account_ref` 属性
- ✅ bug_tracker.md 更新 6 个过期条目状态

**备选方案**: B（pytest-forked 进程隔离）、C（跳过测试）

**验证结果**:
- 非集成测试：617 passed, 0 failed, 12 warnings
- 集成测试：24 passed, 7 skipped, 0 failed
- GC abort 完全消除

### 2026-07-08: 性能优化 — PJSUA_MAX_ACC 突破 8 账号限制

**目标**: 支持 500+ 并发 SIP UA

**关键成果**:
- ✅ 重新编译 PJSIP 2.17，PJSUA_MAX_ACC 从 8 提升到 1024
- ✅ 批量注册 API 实现（`create_ua_batch` / `destroy_ua_batch`）
- ✅ 连接池实现（`SipClientPool`）
- ✅ Celery 并发从 4 提升到 16
- ✅ 数据库连接池优化（pool_size=20, max_overflow=40）

**基准测试结果（真实设备 198.51.100.1）**:
| 测试场景 | 成功率 | 耗时 | 吞吐量 | 性能提升 |
|----------|--------|------|--------|----------|
| 串行注册 10 UA | 100% | 5.02s | 2.0 UA/s | 基准 |
| 批量注册 100 UA | 100% | 1.04s | 95.7 UA/s | **48.1x** |

**技术细节**:
- 修改 `pjproject-2.17/pjsip/include/pjsua-lib/pjsua.h`: PJSUA_MAX_ACC=1024
- 创建 `pjproject-2.17/pjlib/include/pj/config_site.h`: PJSIP_MAX_DIALOGS=1024, PJSIP_MAX_TSX_COUNT=1024
- 修复 SipEventBridge 事件类型错误（dict → SipEvent）
- PJSIP 线程池必须为单线程（PJSIP 要求同一线程调用）

**已知限制**:
- PJSIP 线程池必须为 1（PJSIP 不支持多线程并发调用）
- 高并发场景下（concurrency>10）SipManager 可能不稳定
- 需要进一步优化 PJSIP 线程注册机制

### 2026-06-30: PJSIP 客户端模块化 Sprint D 完成
- T-X-4: _execute_udp 6 分支单测（TestExecuteUdpFallback 9 个测试）
- T-X-5: send_dtmf hasattr 改 NotImplementedError
- T-X-6: INVITE 407 retry 复用 from_tag（RFC 3261 合规）
- T-X-7: 双模式契约测试（SipUserAgent + SipTerminalPlugin mock/real）
- T-X-10: SipUdpClient 方案 B 落地
  - 仅 4 动作支持：register/call/hangup/answer
  - 移除硬编码默认值（password/registrar 无默认值）
  - 埋点统计：入口日志 + 计数器 + 退场 warning
  - 新增 test_sip_udp_fallback_boundary.py（19 个边界测试）
  - 284 个 SIP + capabilities 测试全部通过

### 2026-06-30: PJSIP 客户端模块化设计完成（ADR-003）
- 输出 `docs/adr/003-pjsip-client-modular-design.md`
- 输出 `docs/design/pjsip-client-design.md`（8 模块 + 70+ TODO + 执行 Prompt）
- 基于 OCR 评审（2026-06-30）+ CodeGraph + 需求文档 F013–F305
- 待办录入 `docs/dev_plan.md` P3.5

### 2026-06-29: 测试用例模板对齐 — P0+P1 完成
- 扩展 TestCase 模型至 32 字段（新增 28 列）
- 新增 11 个枚举类型（Module, CaseType, DeviceModel 等）
- Priority 枚举值从 P0_CRITICAL/P1_HIGH/P2_MEDIUM/P3_LOW 迁移至 P0/P1/P2/P3
- Alembic 迁移脚本支持数据迁移（domain→module, name→case_name 等）
- 新增 API 端点：/template, /import, /export, /validate, /dropdowns, /by-case-id, /batch-status
- 5 条示例用例成功导入
- 前端 TestCaseList.vue 完全重构：12 列表格、32 字段表单、Excel 导入导出
- 后端单元测试 28/28 通过（case_api 16 + step_parser 12）
- StepParser 服务实现（编号文本→可执行步骤解析）
- TestCaseDetail.vue 用例详情页（32字段分组展示）
- SipTerminalPlugin 新增 register_forward/cancel_forward 动作
- 场景模板：BasicCallScenario、CallForwardScenario

## 已知问题

开放缺陷见 [bug_tracker.md](bug_tracker.md)；2026-12-05 前的完整历史台账见 [bug_tracker_archive.md](bug_tracker_archive.md)。

---

## 安全债务

> 来源：2026-07-22 综合审核（`docs/design/comprehensive-audit-2026-07-22.md`）

### Critical（P0，立即处理）

| ID | 描述 | 状态 |
|----|------|------|
| SEC-002 | API 无认证授权 — 所有端点公开可访问 | ✅ 已修复（Sprint G） |
| SEC-003 / N017 | 密码明文存储 — SIP/Web/设备密码未加密 | ✅ 已修复（Sprint G） |
| SEC-013 | SSH 插件硬编码默认密码 | ✅ 已修复（Sprint G） |
| BUG-A3 | register() 消毒不一致 — SIP 头部注入防护形同虚设 | ✅ 已修复（Sprint G） |
| BUG-A9 | build_auth_header 未消毒 — username/realm 直接拼入 | ✅ 已修复（Sprint G） |

### High（P1，生产前修复）

| ID | 描述 | 状态 |
|----|------|------|
| SEC-006 | CORS 通配符 `*` 默认允许任意来源 | ✅ 已修复（Sprint G） |
| SEC-007 | Unix Socket 路径在 /tmp（符号链接竞争） | ✅ 已修复（Sprint G） |
| SEC-008 | 错误消息泄露内部细节（str(e)） | ✅ 已修复（Sprint G） |
| SEC-009 | SIP digest auth 使用弱 cnonce（random.random()） | ✅ 已修复（Sprint G） |
| SEC-010 | WebSocket 无限流/大小限制/鉴权 | ✅ 已修复（Sprint G） |
| SEC-011 | 文件上传大小未校验（内存耗尽） | ✅ 已修复（Sprint G） |
| SEC-012 | SIP 头部注入 — 未消毒 f-string 拼接 | ✅ 已修复（Sprint G/H） |

### Medium（P2，排期修复）

| ID | 描述 | 状态 |
|----|------|------|
| settings.yaml | 残留默认 IP/凭证（198.51.100.1 等） | ✅ 已修复（Sprint G） |
| requirements.txt | 缺少 asyncssh/openpyxl/passlib[bcrypt]/python-jose/cryptography | ✅ 已修复（Sprint G） |
| systemd | 全 root 运行（Sprint G-P3 已修复为 ippbx 用户） | ✅ 已修复 |
| nginx | 无 limit_req（Sprint G-P3 已修复） | ✅ 已修复 |

---

## 历史需求补齐记录（2026-07-22 审核来源）

> 下列条目原为"未实现需求"，Sprint G/H 已补齐；保留在此用于追溯，当前口径见文首"2026-12-05 当前快照"。

> 来源：2026-07-22 综合审核（`docs/design/comprehensive-audit-2026-07-22.md`）

### 功能需求

| 需求 ID | 描述 | 状态 | 备注 |
|---------|------|------|------|
| F210 | 闹钟服务 | ✅ 已实现 | Sprint G-P2 T-G-FUNC-15 |
| F211 | 遇忙回叫 | ✅ 已实现 | Sprint G-P2 T-G-FUNC-15 |
| F217 | 指定代接 | ✅ 已实现 | Sprint G-P2 T-G-FUNC-15 |
| F218 | 同组代接 | ✅ 已实现 | Sprint G-P2 T-G-FUNC-15 |
| F701-F704 | IVR 自动总机测试 | ✅ 已实现 | Sprint G-P2 T-G-FUNC-16 (IvrPlugin) |
| F601-F604 | 安全配置核查 | ✅ 已实现 | Sprint G-P2 T-G-FUNC-18 (SecurityAuditPlugin) |
| F901-F902 | 系统工具（ntpq/ping） | ✅ 已实现 | Sprint G-P2 T-G-FUNC-17 (SshPlugin) |
| F016 | INBAND DTMF | ✅ 已实现 | Sprint H-A T-H-A-1，BUG-A4 已修复 |
| F105 | 视频控制 | 🟡 部分实现 | 媒体协商/控制已接入；完整视频端到端真机验收未完成 |
| F106 | T.38 传真 | 🟡 部分实现 | 仅 SDP 协商；非空传真数据抛 `NotImplementedError`（`app/protocol/sip/sip_media.py:618-641`） |
| FB01 | PDF 报告导出 | ✅ 已实现 | Sprint G-P1 T-G-FUNC-9，weasyprint 完整模板 |
| FB03 | 邮件发送 | ✅ 已实现 | Sprint H-D T-H-D-2，aiosmtplib |
| F401-F411 | 设备管理/中继路由 | 🟡 部分实现 | 路由/配置类（F306/F307/F407–F411）已实现；数字中继信令（SS7/PRI/R2/FXO）不在平台内仿真，只能经外部 PEERGW 矩阵验证；F302–F305 以 SipTerminal 拨字冠验证占用中继流程 |

### 非功能需求

| 需求 ID | 描述 | 状态 | 备注 |
|---------|------|------|------|
| N007 | 断点续跑 | ✅ 已实现 | Sprint G-P1 T-G-FUNC-14，TestExecution 加 checkpoint |
| N009 | 用户手册 | ✅ 已实现 | Sprint G-P2 T-G-FUNC-22 (docs/user_manual.md) |
| N014 | 性能基准测试套件 | ✅ 已实现 | Sprint H-D T-H-D-3 |
| N017 | 密码加密 | ✅ 已实现 | Sprint G-P0 T-G-SEC-1，passlib[bcrypt] |
| N018 | 无安全漏洞 | ✅ 已实现 | Sprint H-D T-H-D-7，SEC-002~013 全部修复 |

### 技术债务

| ID | 描述 | 状态 | 备注 |
|----|------|------|------|
| DEBT-002 | Repository 内部 commit 破坏事务原子性 | ✅ 已修复 | Sprint G-P1 T-G-FUNC-6 |
| DEBT-004 | _execute_default 200+ 行 | ✅ 已重构 | Sprint G-P2 T-G-FUNC-19 dispatch 表 |
| DEBT-006 | 前端 client.ts 使用 any | ✅ 已修复 | Sprint G-P2 T-G-FUNC-20 |
| DEBT-007 | _execute_single 170+ 行 | ✅ 已重构 | Sprint G-P2 T-G-FUNC-19 dispatch 表 |
| BUG-A11 | _MyAccount 死代码 | ✅ 已修复 | Sprint G-P2 T-G-FUNC-21 |
| BUG-A12 | _handle_reg_state 死导入 | ✅ 已修复 | Sprint H-A T-H-A-7 |
| PERF-001 | 报告 API N+1 查询 | ✅ 已修复 | Sprint G-P1 T-G-FUNC-5 selectinload |
| FUNC-014 | Celery 每次调用创建新 DB engine | ✅ 已修复 | Sprint G-P1 T-G-FUNC-7 复用全局 engine |

---

## 文档治理状态

| 文档 | 状态 | 备注 |
|------|------|------|
| ADR-003 | ✅ 已更新 | Sprint G-P4: Proposed → Adopted + 实现验证附录 |
| bug_tracker.md | ✅ 已重构（2026-12-05） | 只保留开放项；历史台账归档到 bug_tracker_archive.md |
| README.md | ✅ 已对齐（2026-12-05） | 插件 10 / 路由 16 / Repository 12 / 测试 3157+148 / 用例 617 |
| project_status.md | ✅ 已对齐（2026-12-05） | 新增当前快照 + 有效可执行口径 + 待闭合 |
| 需求文档.md §4 | ✅ 已标注（2026-12-05） | 旧表标"历史快照（2026-07-22）"，新增当前状态表 |
| user_manual.md | ✅ 已补（2026-12-05） | 新增测试方案/流程图/工作台/场景矩阵/PBX 日志章节 |

---

## Sprint H 完成记录（2026-07-22）

> 来源：`docs/design/sprint-h-refactor-plan-2026-07-22.md`
> 目标：实现 F201/F212-F224/F302-F307/F407-F411/F503/FB03/N014 全部需求，修复 BUG-A4~A12

### Sprint H-A — SIP 协议栈深度补全（7 项，✅ 已完成）

| 任务 | 说明 | 关联缺陷 |
|------|------|----------|
| T-H-A-1 | sip_dtmf.py INBAND DTMF 真实实现 | BUG-A4 |
| T-H-A-2 | sip_media.py 视频通话真实实现（F105） | BUG-A5（后续复核：仅协商/控制，端到端视频未验收） |
| T-H-A-3 | sip_media.py T.38 传真真实实现（F106） | BUG-A6（后续复核：仅 SDP 协商，非空传真数据未实现） |
| T-H-A-4 | sip_media.py play_dtmf_tone 实现 | BUG-A7 |
| T-H-A-5 | sip_manager.py 三方通话去除 MagicMock | BUG-A8 |
| T-H-A-6 | sip_call.py _bridge 退化路径告警日志 | BUG-A10 |
| T-H-A-7 | sip_account.py 死导入移除 | BUG-A12 |

### Sprint H-B — 补充业务全面补齐（11 项，✅ 已完成）

| 任务 | 说明 |
|------|------|
| T-H-B-1 | F201 来电显示实现 |
| T-H-B-2 | F212 呼出限制（*54*KSSSS#） |
| T-H-B-3 | F213 缩位拨号（*51*MN*TN#） |
| T-H-B-4 | F214 延时热线（*52*DN#） |
| T-H-B-5 | F215 立即热线 |
| T-H-B-6 | F216 缺席用户服务（*50#） |
| T-H-B-7 | F219 秘书服务（*13*） |
| T-H-B-8 | F220 禁止呼出 |
| T-H-B-9 | F221 撤销所有补充业务（#22*SSSS#） |
| T-H-B-10 | F222 修改业务密码（*77*） |
| T-H-B-11 | F223 号码查询 + F224 振铃查号 |

### Sprint H-C — 中继路由与设备管理补齐（11 项，✅ 已完成）

> **本期不进行数字中继信令仿真（SS7/PRI/R2/FXO）**，F302-F305 通过 SipTerminal 拨打字冠占用中继测试正常/异常流程（拨打空号、振铃中途挂机等未正常接续场景）。`app/protocol/sip/sip_trunk.py` 已删除，`e1_trunk_plugin.py` 仅保留告警注入与链路状态查询。

| 任务 | 说明 |
|------|------|
| T-H-C-1 | F302 SS7 数字中继 — 通过 SipTerminal 拨打字冠占用中继测试正常/异常流程（不仿真信令） |
| T-H-C-2 | F303 PRI 数字中继 — 通过 SipTerminal 拨打字冠占用中继测试正常/异常流程（不仿真信令） |
| T-H-C-3 | F304 中国1号 — 通过 SipTerminal 拨打字冠占用中继测试正常/异常流程（不仿真信令） |
| T-H-C-4 | F305 FXO 环路中继 — 通过 SipTerminal 拨打字冠占用中继测试正常/异常流程（不仿真信令） |
| T-H-C-5 | F306 路由配置 |
| T-H-C-6 | F307 信令网关配置 |
| T-H-C-7 | F407 系统参数配置 |
| T-H-C-8 | F408 程序更新 |
| T-H-C-9 | F409 恢复出厂设置 |
| T-H-C-10 | F410 镜像功能 |
| T-H-C-11 | F411 自动备份 |

### Sprint H-D — 报告导出与系统功能（7 项，✅ 已完成）

| 任务 | 说明 |
|------|------|
| T-H-D-1 | F503 操作日志 xlsx 导出 |
| T-H-D-2 | FB03 邮件发送 |
| T-H-D-3 | N014 性能基准测试套件 |
| T-H-D-4 | PERF-002 report_api 分页 |
| T-H-D-5 | FUNC-016 case_api 响应类型统一 |
| T-H-D-6 | ssh_plugin known_hosts 修复 |
| T-H-D-7 | N018 安全回归测试套件 |

### Sprint H-E — 文档治理与状态同步（5 项，✅ 已完成）

| 任务 | 说明 |
|------|------|
| T-H-E-1 | dev_plan Sprint G 状态同步 + Sprint H 添加 |
| T-H-E-2 | 需求文档实现状态更新 |
| T-H-E-3 | 详细设计文档更新 |
| T-H-E-4 | project_status 更新 |
| T-H-E-5 | bug_tracker 更新 |

**Sprint H 合计**：41 项任务全部完成（7 + 11 + 11 + 7 + 5）。

---

## 2026-12-05 当前快照

> 实跑基线：2026-12-04 评审（HEAD `b2a39460`）+ 2026-12-05 只读复核。命令与证据见
> `docs/reports/2026-12-04-project-review.md` §0.2 / §6。

| 项目 | 当前值 | 说明 |
|------|--------|------|
| 后端测试 | 3,157 total / 3,126 passed / 0 failed / 31 skipped | `atip unit` |
| 前端测试 | 148（Vitest，18 文件） | `atip front all`：unit/type/build 全过 |
| SIP 协议测试函数 | 555 | `tests/protocol` |
| Playwright | 93 | 安全子集 E2E |
| 静态门禁 | pass | `atip check`：ruff 0、架构 8/8 |
| 依赖审计 | pass | 113 个包、0 漏洞、密钥扫描 0 命中 |
| 服务状态 | 6/6 active | `atip env`；`/health` 返回 2.0.0 |
| API | 101 个路由装饰器 / 103 条运行态 path | `/openapi.json` |
| 数据表 | 15 张 | test_cases / test_results / devices / pbx_log_* 等 |
| 能力插件 | 注册 10 个 | SipTerminal / PBXWeb(→WebPage) / Ssh / SignalingTrace / Sipp / Ivr / SecurityAudit / Routing / SipTrunk(模拟) / E1Trunk(模拟) |
| 前端 | 16 条路由 / 19 个视图组件 / 48 个页面对象 | Vue Flow 流程图编辑器已上线 |
| Alembic | 22 revisions，单 head `d0e1f2a3c4b5`（DB 在 head） | `alembic check`：No new upgrade operations detected（12 个索引/61 个注释已对齐） |
| 仓库 | 后端 266 个 .py / 77,455 行；测试 185 文件 / 2,583 test 函数 | `find/wc` |

### 当前有效可执行口径

**617 条用例 ≠ 617 条有效可执行；155 条 ACTIVE 也不是 155 条都能跑。**

| 维度 | 数量 | 判定 |
|------|------|------|
| 用例总量 | 617 | ACTIVE 155 / REVIEW 115 / DEPRECATED 347 |
| 步骤格式 | text 461 / structured-v1 73 / flow-v1 61 / case-spec-v2 22 | — |
| ACTIVE structured-v1 | 73 | 结构化校验 0 invalid，当前最可信可执行集合 |
| ACTIVE case-spec-v2 | 18 | 已审批，有断言/证据 |
| ACTIVE text | 60 | 全部有 warn，合计 307 条（`unknown_action` 262、`param_build_error` 45） |
| ACTIVE flow-v1 | 4 | TC-FLOW-001/002/003/011 已审批；其余 57 条 REVIEW（8 条阻断、49 条待批） |
| flow 断言覆盖 | 61/61 | 2026-12-05 批量补 126 个断言候选，仍有 49 条待人工/批量批准 |

ACTIVE 模块覆盖：补充业务 47、中继 38、基本呼叫 24、设备管理 23、辅助 18、增值 1；
**告警验证 0/11、安全配置 0/8、系统工具 0/6、路由呼叫 0/4、自动总机 0/3**。
即 F501–F504 / F601–F604 / F701–F704 / F901–F902 代码已实现，但用例层没有 ACTIVE 可执行证据。

### 待闭合（2026-12-05 口径）

1. **flow 审批**：61 条 flow 已全部有断言；4 条已激活，49 条零阻断待批量批准、8 条仍阻断（C11 变量/结构）。
2. **ACTIVE text 告警**：60 条共 307 条 warn；统一动作契约后收敛，未收敛前不新增 text ACTIVE。
3. **模块 0 ACTIVE**：告警/安全/系统工具/路由/自动总机补 ACTIVE（优先 flow/structured）。
4. **T.38 传真数据**：仅 SDP 协商，非空数据未实现（`sip_media.py:618-641`）。
5. **数字中继信令**：平台不仿真 SS7/PRI/R2/FXO，只能经外部 PEERGW 矩阵验证。
6. **长期稳定性/并发**：24h soak 历史 PASS，但 100 路真实并发历史上限 85/100；pjsua2 keepalive 无上界（R-01），需先修再重跑。
7. **RBAC 粒度**：设备/设置写操作已加 admin 门禁；执行、用例删除等仍登录即可（F-07 部分关闭）。
8. **可观测性**：无 OTel/Prometheus/`/metrics`（R-07）；证据仍只存 DB/本地盘（R-06，MinIO 未接）。
9. **typed API**：75/103 响应为 `data:Any`，前端类型手写，OpenAPI 漂移无法自动发现（F-08）。
10. **用例源多副本**：552 个唯一 case_id 中 168 个出现在 >1 个 JSON（F-12）。
