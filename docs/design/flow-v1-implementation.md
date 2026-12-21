# flow-v1 实施说明（P1 落地记录）

> 状态：**已实施（代码 + 单测 + 迁移工具）**，对应方案 `flowchart-steps-design.md` v2
> 日期：2026-12-01｜实施：OpenCode（多 Agent 并行：后端核心 / 引擎接线 / 导入导出迁移 / 前端）
> 目标：把"自然语言 / 步骤列表 / 流程图 三视图同级同步"落到可运行代码，并接通执行、门禁与导入导出。

本文只记录**实施口径**（模块边界、与方案的差异、运维方式、验收证据）。规则与设计理由见
`flowchart-steps-design.md`，不重复。

---

## 1. 模块地图（方案章节 → 代码）

| 方案 | 代码 | 说明 |
|---|---|---|
| §3 SSOT / §7.1 Schema | `app/services/flow_graph/model.py` | `FLOW_FORMAT`、节点/边、`ir_digest`、`text_digest`、拓扑排序 |
| §4.3 NL↔IR | `sentences.py` + `nl_sync.py` | 规范句式渲染 + 逐句 diff（`sync_text`） |
| §4.2 C1-C12 | `validate.py` | 阻断/警告/建议三级，`issues_payload` 供 API/前端 |
| §6.1 编译 | `compile.py` | IR → `compiled.steps/step_map/assertions/evidence` |
| §4.4 规则 | `rules.py` | R-REG-01 / R-HUP-01 / R-ASSERT-01 / R-DUR-01 / R-NUM-01 / R-TRUNK-01 / R-ORDER-01 / R-CONF-01 / R-UNMAP-01 |
| §7.4 迁移 | `importer.py` + `scripts/flow_migrate.py` | structured-v1 → 线性 flow；文本 → flow（保留 unmapped） |
| §7.3 API | `app/api/routers/case_flow.py` + `app/services/flow_service.py` | GET/PUT/validate/preview/sync-text/apply-sync/apply-rules/revert/review/render/results |
| §7.5 导入导出 | `app/services/testcase_io.py` | `flow JSON` 扩展列 + 服务端重编译 + 降级警告 |
| §6.2 引擎接线 | `step_resolver.py` / `executor.py` / `verification.py` / `capacity_guard.py` / `case_number_healing.py` / `case_crud.py` | 9 处接线，见 §2 |
| §5 图编辑器 | `web/src/views/CaseFlowEditor.vue` + `web/src/components/flow/*` | Vue Flow 画布 + 列表 + NL 三视图 |
| P1.3 | `step_flow.run_when` + `IPPBX_FLOW_RUN_WHEN` | 运行期守卫（开关默认关闭） |

---

## 2. 与方案的差异（实施口径，需评审确认）

1. **`and` 合取扩展**：`when` / `run_when` 白名单语法新增 `and`（`&&` 同义）。
   原因：嵌套条件/循环守卫需要叠加多个条件，否则只能禁止嵌套被否决的常见写法。
   纯增量语法，不含 `and` 的存量表达式求值结果不变；`validate_steps_structured`
   会拒绝括号（见 §6 单测）。
2. **措辞保留规则**：渲染器优先输出节点 `description`，**仅当该句解析出的动作/参数与
   节点不一致时**才改写为规范句式。这样"拨号489995"不会被强制改成"呼叫489995"
   （§4.3 的"措辞保留"），同时 C12 仍能保证往返一致；不一致由 R-DUR-01 / C12 提示。
3. **C12 的判定是"文本投影幂等"**：`text_digest` 只覆盖 NL 可表达字段（顺序、类型、
   动作、可文本化参数、断言类型/required、句子），不覆盖 `position`、`source`、
   `auto_fill`、`assertion.expected`、节点 id。原因：文本无法承载这些字段，把它们
   纳入摘要会让任何一次往返都必然失败。`ir_digest`（C2）仍覆盖完整结构。
4. **自定义/不可解析句子不阻断激活**：无法识别的句子以 `unmapped` 节点保留并**阻断**
   （C10）；人工在图/列表里写死的、能解析但措辞非规范的句子，只要渲染文本不变即视为
   合法的"手工措辞"（C12 警告）。只有 `source.origin == "nl"`（来自文本解析）的
   语义不一致才阻断，避免用户在图里合法编辑却被文本规则卡死。
5. **NL 结构变更限制**：含 `condition` / `loop` 的流程，NL 视图只允许逐句改写，
   增删节点返回 `branch_flow_structure_locked`（不静默改图）。线性流程可自由增删，
   服务端重建链路边。
6. **loop 节点的 body 是显式数组**（`loop.body: [node_id...]`）：P1 的边模型不为
   循环画回边（C1 仍要求无环）。循环体静态展开 N 份（`{id}_iterK`），`step_map`
   归到原节点；`until` 语义由循环体节点上的 `run_when` 表达（如 `not exists done`）。
   **循环不进入 NL 文本**（只在列表/图中编辑），避免文本投影无法表达循环体。
7. **已审批流程可编辑但自动降级**：保存已 `approved` 的流程会把评审状态重置为
   `ai_draft`（并保留 `review_log`），激活仍需重新审批。方案 §4.5 写的是"锁定、
   仅允许新建版本"，实施选择"可编辑 + 强制重审"以避免阻塞修 bug；两者的安全边界
   一致（激活门禁不放宽）。
8. **`allow_self_call` 等既有参数不受影响**：flow 只做参数映射，不改变各动作的
   执行语义。

---

## 3. API 速查

前缀 `/api/case`，响应统一 `{success, message, data}`。

| 方法与路径 | 语义 |
|---|---|
| `GET /{id}/flow` | 读 flow（无则返回导入预览，`flow_created=true`）+ 文本 + 问题分组 + 规则 + 统计 |
| `PUT /{id}/flow` | 规范化 + auto 规则 + 服务端重编译 + 落库草稿；`base_digest` 乐观锁 |
| `POST /{id}/flow/derive` | case-spec-v2 → 可编辑 flow-v1：继承断言/证据（optional 保持 optional），进入 `ai_draft`；非 spec/已是 flow/容量模板 409 |
| `POST /{id}/flow/validate` | 纯校验（重编译后跑 C1-C12），不落库 |
| `POST /{id}/flow/preview` | 干跑 `build_step_params`，不触设备 |
| `POST /{id}/flow/sync-text` | 逐句同步预览：`items/summary/errors`，不落库 |
| `POST /{id}/flow/apply-sync` | 应用同步并落库 |
| `POST /{id}/flow/apply-rules` | 应用 auto 级或一条 suggest 建议（不落库） |
| `POST /{id}/flow/revert` | 回滚保存点（最多 10 个） |
| `POST /{id}/flow/review` | `submit/approve/reject`；approve 前强制阻断项清零 |
| `POST /{id}/flow/render` | IR → 文本（服务端为准） |
| `GET /{id}/flow/results` | 最近执行结果按 `step_name → node_id` 映射（回放高亮） |

`PUT /{id}/flow` 保存时：`test_steps := render_text(flow)`、`spec_review_status := ai_draft`、
`status := 评审中`、`verify_method := 断言类型映射`。

`/case/update` 兼容：flow 用例携带 `steps_structured` → 409；携带 `test_steps` → 409
并提示用 `/flow/sync-text`（与 case-spec 的保护同构）。

---

## 4. 执行接线（9 处，方案 §6.2）

1. `resolve_steps_reported` 增加 `flow-v1` 分支，读 `compiled.steps`，缺失时现场编译；
   report 带 `source=flow-v1`、`step_map`、`assertions`、`evidence`。
2. `_expand_structured`/flow 展开期注入 `device.*`（`DEVICE_VAR_ALLOWLIST`，**无凭据键**）。
3. `capacity_guard.is_capacity_case` 对 flow 按 `case_type` 判定，不扫渲染文本。
4. `verification._declared_step_actions` 识别 `compiled.steps`。
5. `case_crud`：flow 覆盖保护 + 激活要求 `approved` 且 evidence.required 非空。
6. `case_number_healing`：替换 flow 节点参数/描述后重渲染 `test_steps` 并清 `compiled`。
7. `executor`：flow 的 `compiled.assertions` 走 AssertionEngine（case-spec 同构），
   写入 `result_evidence`。
8. 丢弃/跳过条目携带 `name`/`node_id`，SKIPPED 结果可反查节点。
9. `run_when` 运行期守卫（`IPPBX_FLOW_RUN_WHEN`，默认关闭；关闭时含运行期节点的流程
   被校验阻断，不会静默降级）。

---

## 5. 导入导出与迁移

- 导出：`include_spec=True` 时追加 `flow JSON` 列（去 `position/compiled/history/review_log`）；
  flow 用例未带该列导出时返回降级警告。
- 导入：含 `flow JSON` 时**忽略导入的 compiled**，服务端重编译、重算 `test_steps`、
  置 `ai_draft`；同时带 case-spec 与 flow 视为冲突；纯文本行覆盖 flow 用例被拒绝。
- case-spec 派生：`POST /api/case/{id}/flow/derive`（流程页只读横幅「派生为 flow-v1」、用例详情页
  「派生为可编辑流程图」）——节点来自 `compiled.steps`，断言/证据原样继承，`derived_from`
  记录来源模板/版本/摘要；派生后 `steps=flow-v1`、`ai_draft`/评审中，`scenario_id` 列保留溯源；
  `category=capacity` 拒绝派生。
- 迁移：`scripts/flow_migrate.py plan|apply|verify`（默认 dry-run，apply 前强制备份；
  只迁移 structured-v1（及显式 `--case-id` 的文本用例），DEPRECATED 不动；迁移后统一
  `ai_draft` + 评审中，不直接激活）。也可用 `scripts/atip flow plan|apply|verify` 走统一门禁。
- 2026-12-01 已执行：49 条 structured-v1 ACTIVE → flow-v1（REVIEW/ai_draft），
  `atip flow verify` 49/49 通过（C2/C3），幂等复跑 0 变更；备份
  `data/backups/flow-migration-20261201-101754/`。22 条 case-spec、60 ACTIVE 文本、
  58 REVIEW 文本、343 废弃未动。

---

## 6. 测试与门禁

| 层 | 覆盖 |
|---|---|
| `tests/services/test_flow_graph.py` | 摘要/拓扑/编译（含条件、嵌套 and、循环）/渲染解析表/同步/规则/C1-C12 |
| `tests/services/test_flow_acceptance.py` | §8.3 验收 1-6 的离线部分（三视图一致、单句改动、unmapped 修复、证据门禁、失败定位、往返稳定） |
| `tests/services/test_flow_service.py` | 保存/乐观锁/历史回滚/评审门禁/同步/干跑/结果映射 |
| `tests/api/test_case_flow_api.py` | 全部端点（含 409/422、分支流程拒绝结构变更） |
| 引擎接线 | `tests/engine/test_flow_engine_wiring.py`（设备注入/run_when/丢弃项命名/断言接线） |
| 导入导出/迁移 | `tests/services/test_testcase_io_flow.py`、`tests/scripts/test_flow_migrate.py` |
| 前端 | `web/unit/flow*.spec.ts`（helper/HTTP/payload 纯函数） |

门禁：`scripts/atip check`、`scripts/atip unit`、`scripts/atip front all`。
2026-12-01 实测：check pass；unit 3036 passed / 0 failed / 31 skipped（3067）；
front all pass（unit/type/build）。
真机验收（§8.3 第 1 项）：TC-SCN-001 spec（exec 308）与 flow 版（exec 310）各跑 1 次，
均 PASSED，10/10 步骤名与状态一致，3 条断言（含 optional cdr）全部 passed；§8.3 第 2/3/6 项
用真实 UI/API 验收（拖拽/三视图同步/回滚、文本导入 unmapped 修复、导出→导入→导出 digest 不变、
纯文本不覆盖 flow）。证据
`docs/testing/sessions/2026-12-01-flow-v1-implementation.md` §5 与
`docs/testing/sessions/flow-acceptance-evidence/`。真机暴露并修复两处差距：
`evidence.optional` 丢失（FUNC-038）、结果按 description 反查节点（FUNC-039）。

---

## 7. 回滚与开关

- 单个用例：`POST /flow/revert`（保存点）或后台把 `steps/test_steps/spec_review_status`
  恢复为迁移前备份（`scripts/flow_migrate.py apply` 会打印备份目录）。
- 全量：从迁移备份恢复 `test_cases` 表。
- 运行期节点：删除/关闭 `IPPBX_FLOW_RUN_WHEN` 即回到纯静态执行（含运行期节点的流程
  会被校验阻断，不会半执行）。
