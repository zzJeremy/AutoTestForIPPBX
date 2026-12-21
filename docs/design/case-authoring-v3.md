# 用例工作台与 flow-v1 单一事实源（case-authoring v3）

> 状态：已实施（后端服务/API + 前端工作台 + 单测）
> 日期：2026-12-05｜范围：用例作者/评审链路，不改执行引擎
> 相关：`flow-v1-implementation.md`（IR/编译/执行接线）、`2026-12-04-project-review.md` §2.2 F-01/F-02、§5 P0-5

## 1. 问题

用例库同时存在 4 种步骤格式，作者和评审各自维护判据：

| 格式 | DB 数量（2026-12-04） | 作者/执行事实源 | 主要问题 |
|---|---|---|---|
| `flow-v1` | 61（全部 REVIEW） | `steps` IR + `compiled` | 49 条有 `verify_method` 但无断言节点，C8 阻断，不能激活 |
| `case-spec-v2` | 22（18 ACTIVE） | 模板 + 槽位 + `compiled` | 与 flow 双份可编辑结构；改结构要先派生 |
| `structured-v1` | 73（73 ACTIVE） | `steps` 列表 | 无断言节点；执行/编译另一套词表 |
| `text` | 461（60 ACTIVE） | 自然语言 `test_steps` | 60 条 ACTIVE 共 307 条 warn（unknown_action 262），无法机器证明 |

同时评审靠人工逐条看图：`review_action("approve")` 已有 C1–C12 阻断门禁，但没有
"批量机器检查 + 只批准零阻断"的工作台，49 条缺口只能人工逐条补。

## 2. 目标模型

**flow-v1 是唯一作者/执行 IR；其余格式只做导入适配器或只读投影。**

```text
Excel/文本/结构化/场景模板 ──导入/派生──▶ flow-v1 IR（steps）
                                              │
                                    compile_flow（唯一编译入口）
                                              ▼
                                 compiled.steps / assertions / evidence
                                              │
                                       executor / AssertionEngine
```

- `flow-v1`：唯一可编辑结构（图/列表/NL 三视图同源），保存时服务端重编译。
- `case-spec-v2`：保留为**模板/槽位投影**，改结构走 `POST /{id}/flow/derive`
  （已实现），不再新增二者并行的编辑能力。
- `structured-v1` / `text`：保留为**导入器输入与只读投影**，不整体迁移
  （理由见 §5）；新用例只允许 flow-v1。
- 断言/证据只认 `compiled.assertions` + `compiled.evidence`，激活门禁不变：
  `spec_review_status == approved` 且 `evidence.required` 非空（C8）。

## 3. 机器门禁 + 例外评审

1. **机器检查**（`bulk_machine_check`）：对每条 flow 用例重新编译并跑 C1–C12，
   返回 block/warn 与 `approvable`。`approvable = block == 0 且 assertion_count > 0`。
2. **批量批准**（`bulk_approve`）：只处理 `approvable` 用例；先按最新 IR 重编译落库
   （同步 `compiled`/`test_steps`），再调用 `flow_service.review_action("approve")`，
   与单条审批同一门禁。任何阻断/无断言用例逐条返回原因，不影响其他用例。
3. **例外评审**：`warn` 不阻断批准，但保留在工作台 `blocked`/`ready` 行的
   block/warn 计数中；`suggest` 不参与门禁。

## 4. 作者队列与批量操作

`GET /api/case/authoring/summary` 按 7 个桶返回全量计数 + 每桶限量条目：

| 桶 | 判定 | 典型动作 |
|---|---|---|
| `needs_migration` | 非 flow、未标注人工 | 文本/结构化导入为 flow（人工确认） |
| `manual` | 非 flow，且 `parameters.case_kind=manual` 或 `parameters.blocked=true` | 只读；按 `blocked_reason` 人工执行，禁止自动迁移生成假流程 |
| `needs_assertion` | flow 且 0 断言节点 | 补断言（预览→落库） |
| `blocked` | flow 且存在 block | 打开流程图修结构/参数/变量 |
| `ready` | flow、0 block、有断言、未批准 | 机器检查 → 批量批准 |
| `active` | 状态已激活（含已批准 flow） | 进入方案/执行 |
| `deprecated` | 状态已废弃 | 只读，不迁移 |

`manual` 桶的条目在响应里带 `blocked_reason`，前端「说明」列直接展示。
历史迁移补丁把不可自动化原因写在 `parameters.blocked_reason`（硬件插拔、
外部 PEERGW/IMS、协议一致性、长时保持等）；工作台不再把它们计入
`needs_migration`，避免反复自动迁移产生“看起来可执行”的假证据。

批量操作：

- `POST /api/case/authoring/derive-assertions` `{case_ids, apply}`
  - `apply=false`（默认）纯预览，不写 `steps/test_steps/评审状态`；
  - `apply=true` 逐条追加断言并落库为 `ai_draft`/评审中，**不自动批准**；
  - 单条失败（非 flow、无 verify_method、无可补类型）只影响该条。
- `POST /api/case/authoring/machine-check` `{case_ids}`
- `POST /api/case/authoring/approve` `{case_ids}`
- `POST /api/case/{id}/flow/derive-assertions` `{apply}`：单条同语义。

### 4.1 断言派生规则（确定性，不做"智能推断"）

`verify_method` → 断言类型：

| 验证方式 | 断言类型 | 生成判据 |
|---|---|---|
| SIP信令 | `sip_signal` | 预期结果含 3 位 4xx/5xx/6xx → `require.response:[code]`；否则 `require_sequence:["INVITE","BYE"]` |
| CDR话单 | `cdr` | `require.min_records = 1` |
| RTP媒体 | `rtp` | `require.min_packets_sent = 1` |
| 话机状态 | `phone_status` | `require.registered = true` |
| Web网管 | `web` | `require.http_status = 200` |
| SSH命令 | `ssh` | `require.exit_code = 0` |
| 告警日志 | `alarm` | `require.min_records = 1` |
| 设备配置 | `device_config` | `require.registered = true` |
| PBX日志 / 模拟线路 | — | 跳过并在结果里返回原因（无对应断言语义） |

约束：

- 每个缺失类型生成 1 个节点，稳定 id `assert_<type>_<n>`（避开已有 id）；
- `required=true`，描述固定为 `断言：<验证方式>（自动生成，待复核）`；
- `source={origin:"auto", confidence:0.5, rule:"verify_method"}`；
- 负向/异常用例且预期结果无 SIP 码：保留 INVITE→BYE 序列，并在节点写
  `review_required=true` + `review_hint`，提示人工复核（confidence 仍为 0.5）；
- 已在流程中的断言类型不重复生成；多 end / 无入边等异常图安全跳过。

### 4.2 步骤结果断言（`step_result`，手工/图编辑）

`verify_method` 自动派生只覆盖证据采集类断言；配置页/通用页面方法的返回值需要逐步骤判定时，
作者可显式添加 `step_result` 断言节点（不参与自动派生）：

```json
{"type": "step_result", "step": "add_20", "action": "web_sub",
 "require": {"status": "passed", "fields": {"added": true},
             "contains": {"message": "成功"}, "min": {"count": 1}}}
```

- `step`：步骤名/节点 id/名称子串；`action`：动作过滤；
- `require.fields` 精确匹配（bool 归一化），`contains` 子串，`min`/`max` 数值；
- 无匹配步骤 → `inconclusive`（不伪造通过）；字段缺失/不匹配 → `failed`。

## 5. 迁移计划

1. **已完成**：61 条 flow 存在；`POST /flow/derive` 支持 case-spec → 可编辑 flow。
2. **本次**：49 条无断言 flow 可由工作台批量补候选断言（默认干跑），人工复核后
   批量批准至少 12 条（验收 P0-5）。
3. **后续（不在本次范围）**：
   - 60 条 ACTIVE text：先跑 `step_preview`，把 `unknown_action` 清零后再
     "文本 → flow" 导入（导入保留 unmapped 节点，C10 阻断，逼迫人工处理）；
   - 73 条 structured-v1：用 `scripts/flow_migrate.py` 单批迁移并 `atip flow verify`；
   - 22 条 case-spec：保留模板能力，仅在需要结构编辑时派生 flow，不批量改写。

**不整体迁移 text/structured 的原因**：461 条文本中大量历史/废弃内容，批量自动
解析会产生 unknown_action 与错误参数；把它们标成 flow 只会制造"看起来可执行"的
假证据。迁移必须以"解析 → 人工确认 → 机器门禁"为单位，而不是一次性格式转换。

> 2026-12-05 复核：58 条 text/REVIEW 已全部带 `parameters.blocked=true` +
> `blocked_reason`（硬件/外部设备/协议一致性/长时保持等），确认属 L4 人工用例。
> 工作台新增 `manual` 桶承接它们；处理脚本 `scripts/case_manual_mark.py`
> 逐条复核后补 `parameters.case_kind="manual"`，不生成 flow-v1。

## 6. API 清单

| 方法 | 路径 | 语义 |
|---|---|---|
| GET | `/api/case/authoring/summary?limit_per_bucket=50` | 队列分桶计数 + 限量条目 |
| POST | `/api/case/authoring/derive-assertions` | 批量补断言（`apply` 默认 false） |
| POST | `/api/case/authoring/machine-check` | 批量机器检查（block/warn/approvable） |
| POST | `/api/case/authoring/approve` | 批量批准（仅 0 block + 有断言） |
| POST | `/api/case/{id}/flow/derive-assertions` | 单条补断言（`apply` 默认 true） |

前端：`/workbench`（菜单「用例工作台」）→ `web/src/views/CaseWorkbench.vue`，
API 客户端 `web/src/api/authoring.ts`。

## 7. 非目标

- 不重写 `executor.py` / `step_resolver.py` / `ua_lifecycle.py`；
- 不新增数据库列或迁移；所有派生结果写回 `steps`/`test_steps`/评审列；
- 不改 C1–C12 判据，不放宽激活门禁；
- 不做"AI 自动写断言/自动批准"；启发式只生成 required 候选，人工复核是必经步骤；
- 不迁移文本/结构化全量，不删除历史格式的只读投影能力；
- 不在本次接入 typed API（F-08）与 RBAC（F-07）。

## 8. 残差风险

- 自动断言的参数是"最小可判定"值（如 `min_records=1`），对业务强度（通话时长、
  丢包率）不做推断，仍需人工按用例预期调整；
- 49 条中大量 Web/告警类用例的断言需要设备侧证据采集支持，补断言不等于可执行；
- `machine-check` 对每条 flow 重新编译，队列规模扩大后需缓存编译结果；
- 批量批准会写入 `review_log` 并重置/再审批，审计需按 `by="workbench"` 区分；
- 落库沿用 `_commit_flow` 的既有口径：`verify_method` 由 compiled 断言重算，
  因此被跳过的 PBX日志/模拟线路不会保留在 `verify_method`；如需长期保留非断言
  验证方式，应后续单独存字段而不是混入断言映射。
