# 测试方案（TestPlan）设计——测试用例包 / 回归方案层

> 版本：v1（2026-11-27）；状态：已实施（backend 本文档同步代码）
> 上层背景：用例编排已有三轨道（test_steps 文本 / structured-v1 / 插件动作），执行层有
> TestExecution 批次（断点恢复/暂停/租约/报告）。缺一层**面向测试目标的用例组织**：
> 回归、冒烟、验收都是"一组用例 + 一个执行意图"，目前每次都要手工挑选 case_id 提交。

## 1. 目标与非目标

**目标（v1）**
- 持久化"测试方案"：名称、测试目标（objective）、用例包、执行设备、状态机。
- 用例选择双轨：
  - **静态列表**：显式勾选的用例（有序、可备注），适合固定冒烟集；
  - **动态筛选**：`dynamic_filter`（module/priority/case_type/keyword），执行时解析，
    新建匹配用例自动纳入——适合回归（用例库增长自动覆盖）。
  - **空筛选安全语义（2026-11-27 live 实测修正）**：dynamic_filter 完全无条件
    （无 modules/priorities/case_types/keyword/statuses）时动态轨道**不贡献用例**——
    空条件等价于"未配置动态筛选"，绝不等价于"全部已激活用例"
    （否则一个未配置的方案会把全库用例投进执行，实测曾误纳 320 条，已停批修复）。
- 执行解析规则（resolve）：
  1. 静态列表按 seq 顺序全保留（去重）；
  2. 动态筛选结果追加（排除已在静态列表中的）；
  3. **已废弃用例一律排除**；未激活（草稿/评审中）保留但记 warning（worker 侧会记 SKIPPED）。
- `POST /plan/run` 复用现有执行管线（ExecutionService.submit），TestExecution 记录
  `plan_id`（String 业务 ID，可多次执行同方案）。
- `POST /plan/preview` 干跑解析：总数、静态/动态拆分、按模块/优先级分布、告警列表。

**非目标（v1）**
- 不做定时调度（触发仍是手动/API；定时属执行层既有 TriggerType.SCHEDULED 范畴）；
- 不做方案间依赖/套件嵌套；不做方案级聚合报告（批次报告已覆盖）；
- 不加 TriggerType 枚举成员（Postgres ENUM ALTER 属额外迁移；`plan_id` 非空即标识方案触发）；
- 不做用例执行顺序依赖编排（步骤内顺序已有，用例间按列表顺序执行）。

## 2. 数据模型

```
test_plans
  id            PK
  plan_id       String(50) unique   业务 ID，默认 "TP-{YYYYMMDD}-{6hex}"，可显式指定
  name          String(200)         方案名称
  objective     Text                测试目标（回归/冒烟/验收说明）
  dynamic_filter JSONB              {modules:[], priorities:[], case_types:[], keyword:str} 可空
  device_id     Integer 可空        默认执行设备（run 时可覆盖）
  execution_config JSONB            v1 预留（并发/失败策略），暂不消费
  status        Enum(草稿/已激活/已废弃)  默认草稿
  designer      String(100) 可空
  remark        Text 可空
  + TimestampMixin(created_at/updated_at)

test_plan_cases
  id            PK
  plan_id       Integer FK→test_plans.id ON DELETE CASCADE   （DB int，同 test_results.execution_id 风格）
  test_case_id  Integer FK→test_cases.id
  seq           Integer             展示/执行顺序
  note          String(200) 可空    用例在本方案中的备注
  UNIQUE(plan_id, test_case_id)

test_executions
  plan_id       String(50) 可空 + 索引 ix_test_executions_plan_id   （业务 ID，标记来源方案）
```

命名注意：`test_plan_cases.plan_id` 是 **DB int FK**（沿用 test_result.test_case_id 惯例）；
`test_executions.plan_id` 与 `test_plans.plan_id` 是 **String 业务 ID**（沿 batch_id 风格）。

## 3. 服务与 API

`app/services/test_plan_service.py`（TestPlanService）：
- CRUD：create（校验 name 必填、plan_id 冲突、device 存在、case_items 中 case 存在）、
  update、delete、get_by_plan_id、list（分页/状态/关键字）；
- `set_cases(plan, items)`：全量替换静态列表（校验用例存在；seq 缺省按提交顺序）；
- `resolve(plan)`：静态+动态合并（规则见 §1），返回 (case_ids, warnings, breakdown)；
- `preview(plan)`：resolve + 按模块/优先级分布；
- `run(plan, device_id, notes, triggered_by)`：resolve → 空列表抛 InvalidInputError →
  ExecutionService.submit(case_ids, device_id=覆盖或 plan.device_id, plan_id=plan.plan_id, ...)。

API（`app/api/plan_api.py`，prefix `/api/plan`，main.py 挂载）：

| 方法/路径 | 语义 |
|---|---|
| POST /create | 创建方案（可带 case_items） |
| GET /list | 分页/状态/关键字；含 static_case_count |
| GET /detail/{plan_id} | 元数据 + 用例明细 + 分布摘要 |
| PUT /update/{plan_id} | 元数据/筛选/状态更新 |
| PUT /cases/{plan_id} | 全量替换静态用例列表 |
| DELETE /delete/{plan_id} | 删除（级联清 test_plan_cases） |
| POST /preview | {plan_id} → 干跑解析结果 |
| POST /run | {plan_id, device_id?, notes?, triggered_by?} → batch_id/execution_id/total_cases |

响应沿用 ApiResponse(success/message/data)；校验失败回 400 + errors；不存在回 404。

## 4. 前端（v2，2026-12-01 用例包编辑与用例跳转）

- `/plans` TestPlanList.vue：表格（plan_id/名称/目标/状态/静态用例数/设计者）+ 新建对话框 +
  操作（详情/执行/删除）；
- `/plans/:planId` TestPlanDetail.vue：元信息 + 用例明细表 + 预览分布（按模块/优先级）+
  「执行」按钮（选设备可覆盖）→ 跳转执行监控。

### 4.1 编辑用例包（下拉勾选，确认保存）

- 入口：页头「编辑用例包」与静态明细卡片右上角按钮，打开 `web/src/components/PlanCasePicker.vue`。
- 用例包窗口：顶部「添加用例」主按钮 + 已选计数 + 清空；下方按执行顺序列出已选用例，可上移/下移/移除；
  「确认保存」调用 `PUT /plan/cases/{plan_id}` 全量替换并按顺序重编 seq。
- 「添加用例」（2026-12-01 按用户反馈改为专用按钮 + 搜索弹窗）：打开 `web/src/components/CasePickerDialog.vue`，
  支持关键词（ID/名称/子功能）+ 模块 + 状态筛选，服务端分页（remote），表格勾选（已在包内的用例禁用并标「已加入」）；
  「添加选中（N）」只把勾选项追加到当前用例包，仍需在上一窗口「确认保存」才落库（可继续搜索添加多批）。
- 空包保存需二次确认（方案可仅靠动态筛选）；已删除用例（无 case_id）无法重选，保存时自动清理并告警；
  已废弃用例允许选中但明确提示「执行时会被排除」。
- 纯函数在 `web/src/utils/planCases.ts`（选项合并/去重、追加选中、顺序移动、保存载荷），vitest 覆盖。

### 4.2 静态用例明细 → 用例编辑窗口（跳转/检查/修改）

- 明细行整行可点击（含用例ID链接与「查看/编辑」按钮），打开 `web/src/components/CaseFormModal.vue`，
  按 `test_case_id` 拉取 `GET /case/detail/{id}`，展示用例全量可编辑字段（基本信息/需求追溯/分类标签/
  接口协议/号码与设备绑定/测试流程/执行配置/元数据），可直接修改并保存（`PUT /case/update/{id}`）。
- 保存成功后回调方案页 `loadDetail()`，用例名称/模块/优先级/状态即时刷新，分布摘要与告警同步更新；
  用例内容改动对所有引用该用例的方案生效（弹窗内有提示）。
- **case-spec-v2 场景参数（2026-12-01 修复"改了文本但执行还是旧值"）**：用例若由场景模板驱动，
  「测试步骤」等文本只是描述，实际执行读 `spec.slots` 与 `spec.compiled.steps`（如通话时长）。
  编辑弹窗新增 `CaseSpecSlotsEditor.vue`：展示并编辑场景槽位（actor 的 number/account、duration 等），
  提示"执行参数以下面为准"，并展示当前编译步骤；文本与 `talk_duration` 不一致时提示（可立即同步）。
  **保存时自动对账**（`utils/caseSpec.ts`）：文本改了且槽位没被手改 → 自动把"通话 N 秒"/主被叫号码同步进槽位；
  用户在场景参数里显式改过的槽位优先，不被文本覆盖。槽位或 `test_steps` 变化时调用
  `POST /case/{id}/spec/apply` 重新编译（保留 coverage 审计链并按句序对齐），用例进入评审中；
  勾选"保存后立即审批并激活"时再调 `/plan/approve` 立即生效。用户只改文本、不点任何同步按钮也能生效。
- 表单字段抽成 `web/src/components/CaseFormFields.vue`，与用例管理页新建/编辑弹窗共用；
  表单模型/映射/校验抽成 `web/src/utils/caseForm.ts`（`defaultCaseForm`/`caseToForm`/`caseFormToPayload`/
  `validateCaseForm`），下拉选项由 `useCaseFormOptions` 统一提供，避免两处表单漂移。
- 用例ID校验与后端 `case_service` 对齐：`^TC-[A-Z]+-\d{3,}$`。
- 深链：`/cases?edit=<id>` 打开用例管理并自动弹出该用例编辑窗（用例详情页「编辑」按钮、方案页跳转复用）；
  消费后清理 query，避免刷新重复弹窗。

### 4.3 单用例「校验执行」（2026-12-01 新增）

- 静态明细操作列在「查看/编辑」之后新增「校验执行」：打开 `web/src/components/CaseVerifyDialog.vue`，
  展示用例摘要（ID/名称/状态/模块/优先级/方案），选定执行设备（默认方案绑定设备，未绑定则手选），
  点「开始校验」提交 `POST /test/run`（只含该用例）。
- 真实执行：复用正式执行管线，执行备注写明「方案 {plan_id} 单例校验：{case_id}（时间）」，便于执行监控检索；
  弹窗内 2s 轮询 `/test/status/{batch_id}`，终态后读 `/test/results/{execution_id}` 展示该用例结果
  （通过/失败/错误/跳过、步骤、耗时、原因、实际结果），可「查看执行详情 / 重新校验 / 停止校验」。
- 未激活（草稿/评审中）用例：弹窗明确提示「仅已激活用例会实际执行，直接校验会记为 SKIPPED」，
  结果按后端语义展示为「未执行（跳过）」+ 原因，不伪装成通过；case-spec 用例需先审批再激活。
- 设备保护：执行设备需手动确认后才提交，弹窗提示真实设备执行会产生呼叫/配置校验动作；用例级设备绑定优先。
- 纯函数在 `web/src/utils/executionVerify.ts`（终态判定、状态文案/Tag、执行备注、结果挑选），vitest 覆盖。

- 路由/类型：web/src/router/index.ts、web/src/types/plan.ts；
- API 客户端沿用现有 web/src/api 模式。

## 5. 兼容与风险

| 风险 | 处置 |
|---|---|
| alembic 双头（与其他并行会话各自加迁移） | 本迁移 down_revision=d2e3f4a5b6c7（当前 head）；合并时如出现双头，后合并方 re-parent |
| resolve 结果为空 | run 显式 400（InvalidInputError），不静默投空批次 |
| 静态列表含未激活/已废弃用例 | preview 告警；废弃在 resolve 即排除；未激活交由 worker 既有 _skip_inactive_cases 记 SKIPPED |
| 动态筛选误纳大量用例 | preview 先行；run 响应回显 total_cases；filter 字段服务端白名单校验 |
| device_id 无效 | create/update 校验存在性；run 时 ExecutionService.resolve_device_config 兜底解析 |

## 6. 测试

- `tests/services/test_plan_service.py`：resolve 合并/去重/废弃排除/告警、set_cases 校验、
  run 投递（mock enqueue 断言 plan_id/device 透传）、CRUD 校验分支；
- `tests/api/test_plan_api.py`（live 风格，默认 skip；`IPPBX_RUN_LIVE_API_TESTS=1` 实测）；
- 回归：现有 tests/services、tests/engine 全量不回归。
