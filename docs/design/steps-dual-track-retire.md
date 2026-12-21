# 设计：测试用例 steps JSON 与 test_steps 双轨收敛（退役 JSON 轨道）

> **⚠ 已被取代（2026-12-01）**：本文 §3"test_steps 是唯一事实源、新写入一律不落 steps"的结论已被后续设计推翻——`steps` 列现在承载 `structured-v1`、`case-spec-v2`，并将承载 `flow-v1`。当前有效结论：
> - 步骤格式与解析优先级：`docs/design/structured-steps-design.md`、`docs/design/case-scenario-redesign-20261128.md`（ADR-004）
> - 三视图与 flow-v1：`docs/design/flowchart-steps-design.md`
> - 本文仍有效的部分：§2 数据摸底方法、`scripts/migrate_steps_json_to_text.py`、旧 JSON list 回退分支的退役计划（§8）
>
> 状态：本轮交付=迁移脚本 + 数据摸底 + 注释级弃用说明（纯增量，不改引擎行为）
> 日期：2026-11-26　作者：steps-migration subagent（改进点 4）

## 1. 双轨现状与痛点

`TestCase`（`app/models/test_case.py`）同时存在两条步骤轨道：

| 字段 | 类型 | 轨道地位 | 编辑入口 |
|---|---|---|---|
| `test_steps` | Text，编号文本 | **现行主轨道**（执行优先解析） | Web UI / 模板导入 |
| `steps` | JSON（旧执行步骤列表 `[{name,description,plugin,action,params}]`） | 兼容保留，`[旧] 测试步骤JSON → test_steps` | 无 UI 入口（仅历史数据/脚本写入） |

消费方 `app/engine/step_resolver.py::resolve_steps()`：

1. 优先 `StepParser.parse(test_steps)` → 转执行步骤；
2. `test_steps` 为空/解析失败 → **回退返回 `steps` JSON 原样**（executor 直接按
   `plugin/action/params` 执行）。

痛点：
- 双轨维护成本高：同一个用例的步骤语义存两份，改一处漏一处；
- JSON 轨道无 UI 编辑入口，内容不可见，只能靠 DB 观察；
- 回退语义隐蔽：`test_steps` 写坏时会静默落到 JSON 轨道执行，排查困难；
- 结构化编排（另一 agent 的改进点，写 `{"format":"structured-v1"}` 标记数据到 `steps`）
  与旧 JSON 格式混在同一字段，回退逻辑必须区分，否则误执行。

## 2. 数据摸底结果（2026-11-26 实测）

### 2.1 文件语料（只读扫描，未写任何语料文件）

| 文件 | 用例数 | 含非空 `steps` | steps 非空且 test_steps 空（真正依赖回退） | structured-v1 |
|---|---|---|---|---|
| testcase_template/cases.json | 202 | 0 | 0 | 0 |
| testcase_template/cases_generated.json | 102 | 0 | 0 | 0 |
| cases_imported_from_cm.json | 232 | 0 | 0 | 0 |
| testcase_template/cases_GROUP_{A..E}.json | 20+24+20+18+20 | 0 | 0 | 0 |

注：仓库根目录不存在 `cases.json`，实际语料为上表三个主文件；GROUP_A~E 一并纳入扫描。
结论：**文件语料层面没有任何用例携带 `steps` JSON 字段**，双轨问题只可能存在于
在线 DB 的历史行。

**2026-11-27 更新（前端网管用例扩充）**：`testcase_template/cases.json` 由 202 条扩充至
**268 条**（就地修订 27 条网管用案 + 新增 66 条 `TC-WEB-*`），并新增只读视图
`testcase_template/cases_WEB.json`（93 条网管用例）。`cases_generated.json`、
`cases_GROUP_{A..E}.json` 仍为上表的 102 条历史快照，未改动。扩充后步骤解析固定计数
`cases.json` 由 596 → 939，`tests/test_step_parser.py` 期望值已同步。详见
`docs/web_automation/07_前端网管测试用例设计与覆盖矩阵.md`。

### 2.2 在线 DB（平台开发库，非真机；只读查询）

- 总数 `test_cases`：**343**
- `steps` 非空：**0**
- steps 非空且 `test_steps` 为空（依赖回退）：**0**
- structured-v1 标记：**0**
- case_id 样本：无（不存在此类行）

结论：**当前库里没有任何 steps-only 行，JSON 轨道是"纯代码残留"而非"数据遗留"**。
退役的最大风险（存量 steps-only 用例被破坏）在数据上并不存在。

## 3. 收敛策略

- **`test_steps` 是唯一事实源**：执行、展示、评审全部以编号文本为准。
- **`steps` 字段标记 deprecated**：模型注释保持/强化"旧字段"语义（本轮不改模型，
  字段保留只读兼容）；新写入一律不落 `steps`。
- **结构化编排不属于旧 JSON 轨道**：`{"format":"structured-v1"}` 是另一改进点写入的
  新轨道数据，迁移与退役一律跳过它，两者井水不犯河水。
- **回退退役分两步走**：本轮不动 `step_resolver`（保持回退行为），先把数据面收敛到
  "回退永远无数据可回"的状态，下轮再删代码。

## 4. 分阶段计划

| 阶段 | 内容 | 负责轮次 | 状态 |
|---|---|---|---|
| P1（本轮） | 数据摸底 + 迁移脚本 `scripts/migrate_steps_json_to_text.py`（dry-run/--apply/备份/幂等/structured-v1 跳过）+ 单测 + 文档 | 本轮 | ✅ 完成 |
| P1（本轮） | 数据迁移执行 | 本轮 | ✅ 实际无可迁移行（0 行），无需 apply，见 §6 |
| P2（后续会话） | 移除 `resolve_steps()` 的 steps JSON 回退分支（test_steps 缺失 → 空步骤 + 明确告警） | 后续 | 待办 |
| P2（后续会话） | API 拒绝 steps-only 新建（`POST /cases` 等入口校验 `test_steps` 非空） | 后续 | 待办 |
| P3（更远） | 从模型/DB 删除 `steps` 列（需与导入导出、结构化编排写入方对齐） | 更远 | 待办 |

## 5. 迁移脚本说明

`scripts/migrate_steps_json_to_text.py`（纯增量新文件）：

- **模式**：默认 DB 模式（`app.config.get_settings()` 自取 `database_url`，异步驱动
  自动换同步驱动，绝不打印 URL）；`--file <json>` 处理本地文件（列表或
  `{"cases":[...]}`），`--file --apply` 必须配 `--output`（写副本，绝不改输入文件）。
- **默认 dry-run**：打印将改动的用例、每条生成文本预览与统计；`--apply` 才写库。
- **行级判定（幂等）**：只处理 `steps 非空 && test_steps 为空`；structured-v1 标记
  永不算候选；迁移后 `test_steps` 非空，重复执行零改动。
- **转换规则**：
  - 每步 `description` 优先 → `i.<description>` 换行拼接；
  - description 缺失 → `(plugin, action)` 映射表反查近似文本，文案均经 StepParser
    round-trip 验证（如 `呼叫633001`→call+callee、`等待5秒`→wait+duration、
    `SSH: <cmd>`→ssh+command、`打开页面 <url>`→web navigate）；
  - 映射不上/参数不足 → `i.[TODO 无法自动转换 plugin=<p> action=<a>]` 计 lossy；
    TODO 行中 plugin/action 值转**全角字符**，防止 `SshPlugin`/`WebPage` 等英文关键词
    被 StepParser 误识别成真实动作（否则 lossy 行会在执行时打到真实设备）；
    lossy>0 时 `--apply` 默认中止，需人工核对后 `--force-lossy` 才放行。
- **备份与回滚**：`--apply` 前强制把将改动的行完整 dump 到
  `/tmp/opencode/steps_backup_<ts>.json`（含 id/case_id/原 steps/原 test_steps）；
  写库按行事务；结束打印 `COUNT-CHECK: before=X after=Y` 核对。
- 退出码：0 成功 / 1 失败（含 lossy 中止）/ 3 用法或环境错误。

## 6. 本轮执行记录

- **DB dry-run（2026-11-26）**：`DB: test_cases 总数 343 / steps 非空: 0 /
  structured-v1: 0 / steps-only 候选: 0`，lossy=0，**无可迁移行 → 按约定不执行
  `--apply`**（备份路径因此未生成）。
- **功能验证（合成夹具，`/tmp/opencode/steps_migration_filemode_fixture.json`，
  非语料文件）**：5 条用例覆盖 description 齐全/参数映射/lossy/structured-v1/幂等，
  file dry-run → lossy 中止（exit 1）→ `--force-lossy` 写副本 → 迁移后文本经
  `parse_test_steps` round-trip 动作逐一还原（register/call/answer/wait/hangup）→
  重跑输出副本 0 候选（幂等成立）；输入文件确认未被改写。
- 因 DB 无 steps-only 行，本轮**没有产生任何写库操作**，`steps` 列数据面本来就是
  收敛状态；P2 可直接进入代码退役评审。

## 7. 风险与回滚

| 风险 | 缓解 |
|---|---|
| 迁移文本语义有损（lossy 行） | TODO 行显式标记、lossy>0 默认拒绝写库；TODO 行转全角防误执行 |
| 迁移写坏数据 | --apply 前强制备份 `/tmp/opencode/steps_backup_<ts>.json`；按行事务；回滚=用备份里的原值逐行 `UPDATE ... SET test_steps=<原值>, steps=<原值>` |
| 与结构化编排冲突 | structured-v1 在转换器、行判定、DB 统计三处全部显式跳过 |
| 回退移除破坏执行 | P2 前置条件见 §8；本轮引擎行为零改动 |

## 8. 后续移除回退的前置条件清单（供主会话判断）

1. **摸底为 0 的复核**：上线 P2 前重跑一次本脚本 dry-run，确认
   `steps-only 候选=0`（以及任何新增 steps-only 行已先跑 `--apply` 迁移）；
2. **API 写入面收敛**：`app/api/*` 用例创建/更新接口已拒绝或警告 steps-only
   提交（P2 的另一半，须在移除回退同批完成，否则新用例会静默变成空步骤）；
3. **导入链路确认**：用例导入/模板生成路径不再产出 steps-only 行
   （导入器仅写 test_steps 或同步双写时以 test_steps 为准）；
4. **回归测试**：`resolve_steps` 移除回退后，跑
   `tests/test_step_parser.py`、执行器相关回归（test_executor_template_compat 等）
   及一次无真机依赖的 L1 用例执行冒烟，确认无 steps-only 用例执行路径仍 PASS；
5. **日志观测**：移除回退前在 resolver 留"test_steps 缺失"的 warning（替代回退），
   观察一段时间无命中再彻底删除分支；
6. **本设计文档状态更新**：P2 完成后在本文档登记执行记录与 commit。

## 9. 本次变更文件（全部为新增，未触碰仓库既有源码）

- `docs/design/steps-dual-track-retire.md`（本文档）
- `scripts/migrate_steps_json_to_text.py`
- `tests/test_steps_migration.py`

## 10. 引擎侧收敛登记（主会话，2026-11-26）

按 §8 前置条件逐项推进，本轮落地：

| §8 条目 | 状态 |
|---|---|
| 1. steps-only=0 复核 | ✅ 已完成（本轮摸底 DB 343 行 / 全部语料文件均 0 行依赖回退） |
| 2. API 写入面收敛 | ✅ 天然满足：TestCaseCreate/Update 从未暴露 `steps` 输入字段；结构化写入走 `steps_structured`（structured-v1 dict 形态，与 list 回退互斥） |
| 3. 导入链路 | ✅ 导入器仅写 32 字段（不含 steps）；模板生成同 |
| 4. 回归 | ✅ 定向 556 passed（step_flow/parser/resolver/executor/preview/architecture），组合态见 handoff |
| 5. 日志观测 | ✅ 本轮落地：`StepResolver.resolve_steps_reported` 回退分支命中即 warning（"已弃用的旧 JSON steps 字段（双轨收敛观察期）"），分支保留、观察期后再删 |
| 6. 文档登记 | ✅ 即本节 |

引擎侧处置（commit 见 handoff）：
- `resolve_steps_reported` 优先级调整为 **structured-v1(dict) > test_steps 文本 > 旧 list 回退**；
  list 回退分支加弃用 warning，**未删除**（按 §8.5 观察期策略）；
- structured-v1 与旧 list 回退互斥（`isinstance(steps, dict)` 判定），P2 写入面的
  `{"format":"structured-v1","steps":[...]}` 不会落入回退路径。

后续（下一会话可做）：观察期确认无 warning 命中后删除 list 回退分支，并同步删除
`tests/engine/test_step_resolver.py` 中 JSON list 回退相关用例（改断言为"list steps 不再被执行"）。
