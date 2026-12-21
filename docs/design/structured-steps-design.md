# 结构化步骤编排设计（structured-v1）

> 改进点 2：给测试用例提供一种**结构化步骤格式**，作为 `test_steps` 文本解析之外
> 的可靠编排方式。设计者：opencode（子会话）；日期：2026-11-26。
> 代码：`app/engine/step_flow.py`（纯变换）、`tests/test_step_flow.py`、API 接线见 §6。

## 1. 背景与痛点

现状：用例的执行编排来自 `test_cases.test_steps` 中文编号文本
（如 `1.主叫摘机;2.拨号633001;3.被叫应答;`），由 `app/services/step_parser.py`
正则识别动作，`app/engine/step_resolver.py` 的 `ACTION_PLUGIN_MAP` 映射到
(插件, action)，`build_step_params` 补齐参数后由 `app/engine/executor.py` 逐步执行。

痛点：

1. **文本解析无法表达步骤间数据传递**（前一步结果存变量、后续引用）；
2. 无法表达**条件分支**（如"撤销已登记才执行"）与**重复执行**（重拨、轮询）；
3. `web:子动作` 与普通动作是两套语法，语义割裂；
4. 正则解析存在不确定性（同一文本的动作识别依赖关键词先后顺序）。

## 2. 目标 / 非目标

**目标（v1）**：显式 action 词汇表、显式 params、变量捕获与替换、
条件跳过（`when`）、重复（`times`/`interval`）。

**非目标（明确不做）**：列表循环（for-each over list）、并行分支、嵌套子流程、
宏/模板系统、Response 链路透传（见 §7）、数据库加列（见 §5）。

**词汇表（16 个，与 step_parser 动作名一致）**：
`register / call / answer / hangup / dtmf / transfer / forward / cancel_forward /
wait / web_sub / ssh / expect_timeout / expect_4xx / expect_busy / expect_status / verify`

## 3. Schema v1

### 3.1 顶层包装（存储形态）

```json
{"format": "structured-v1", "steps": [ <step>, <step>, ... ]}
```

API 请求字段 `steps_structured` 是**裸数组** `list[dict]`（无包装）；
存储时由 `case_service.merge_steps_structured` 包上 `format` 写入 `steps` JSON 列。
`step_flow.validate_steps_structured / expand_steps` 两种形态都接受。

### 3.2 步骤字段

| 字段 | 类型 | 必填 | 语义 |
|---|---|---|---|
| `action` | str | ✅ | 必须在词汇表内；未知 action 直接校验失败（显式化，不做静默跳过） |
| `name` | str | ❌ | 步骤标识（唯一性校验）；缺省自动命名 `{action}_{序号}` |
| `description` | str | ❌ | 人类可读描述；支持 `${var}`；缺省用 action 名 |
| `params` | object | ❌ | 传给插件的显式参数；值支持 `${var}`（含嵌套 dict/list，键不替换） |
| `when` | str | ❌ | 条件跳过表达式，False 时整步跳过（见 3.3） |
| `times` | int ≥1 | ❌ | 重复次数，默认 1 |
| `interval` | number ≥0 | ❌ | 相邻两次重复之间的等待秒数；>0 时自动插入 builtin `wait` 步骤 |
| `capture` | object | ❌ | 变量捕获：`{变量名: 路径}`，路径须为 `params.*` 或 `result.*`（见 3.4） |

未知字段一律报错（拦住 `param` 这类手误，显式编排的意义就在于可校验）。
`times` 显式拒绝 bool（Python `True` 是 `int` 子类）。

### 3.3 when 条件（白名单语法，禁止 eval）

```
expr   := ['not'] term
term   := exists <path>                     存在且非 None
        | <path> (== | !=) <值>             值可加单/双引号（求值时去除）；支持 ${var}
        | <path> in <值[,值...]>            逗号分隔列表成员判断
        | <path> (> | >= | < | <=) <数字>   数值比较，右值必须是数字字面量
path   := 变量名，支持点路径访问嵌套 dict（如 cfg.enabled）
```

求值语义（`evaluate_when`）：

- **未定义（或缺省 None）变量**参与比较/in/数值比较时整个条件为 **False**（保守跳过）；
  需要显式区分"未定义"用 `exists` / `not exists`；`not` 前缀对最终结果取反；
- `==`/`!=` 先尝试**数值比较**（`"200"` 与 `200` 相等），失败回退文本比较；
  bool 序列化为 `true`/`false`；
- 数值比较左值不可解析为数字时按未定义处理（False）；
- `in` 的每个元素同样去引号，并支持数值等值回退。

### 3.4 变量：捕获与替换

- **初始变量**：调用方注入（建议来源 `test_case.parameters`，引擎集成见 §8）。
- **替换**：`${var}` / `${a.b}` 出现在 `description`、`name`、`params`（递归）、
  `when` 值中；**未定义的引用原样保留**（不报错，见 §10 风险）。
- **捕获（展开期，params.\*）**：`expand_steps` 顺序处理步骤；某步 `capture` 中
  `params.*` 路径在**变量替换之后**求值，结果写入后续步骤可见的变量表。
  即"把前一步配置/计算出的值存变量、后面引用"在纯展开期即可闭环。
- **捕获（执行期，result.\*）**：执行器才能知道的值（如呼叫应答码、结果 data）。
  展开期**不求值**，但该步骤展开结果携带 `capture` 键透传，由执行器集成消费（§8.3）。

### 3.5 plugin/action 映射（step_flow 自包含副本）

`step_flow.ACTION_PLUGIN_MAP` 与 `step_resolver.ACTION_PLUGIN_MAP` 同语义：

| action | plugin | plugin_action |
|---|---|---|
| register / call / answer / hangup / dtmf / transfer | SipTerminal | 同名 |
| forward | SipTerminal | register_forward |
| cancel_forward | SipTerminal | cancel_forward |
| wait | builtin | wait（params.duration 秒） |
| web_sub | PBXWeb | 按 `params.sub_action` 经 `WEB_SUB_ACTION_MAP` 动态映射；未命中回退 `pbx_call_page_method` |
| ssh | SshPlugin | execute |
| expect_timeout / expect_4xx / expect_busy / expect_status / verify | builtin | 同名（expected_status/expected_end_reason 由 params 显式给出，如 `{"expected_status":"486","expected_end_reason":"BUSY"}`） |

`step_flow.WEB_SUB_ACTION_MAP` 为 `step_parser.WEB_SUB_ACTION_MAP` 的同步副本
（分层约束所致，见 §10）。

### 3.6 展开（expand_steps）

- 逐条：`when` 求值（False 跳过）→ 变量替换 → 按 `times` 复制；
  `times>1` 时描述追加 `（第k次/共N次）`、name 追加 `_k`；
  `interval>0` 时在相邻两次之间插入合成步骤
  `{"plugin":"builtin","action":"wait","params":{"duration":interval}}`；
- **每份重复的 params 是独立深拷贝**——执行器会就地修改 params（补参），不能共享引用；
- 结构非法（未知 action、when 语法错、times<1 等）→ `ValueError`，调用方应先
  `validate_steps_structured` 校验并把错误回显给用户；
- 输出：执行器可消费的步骤字典列表
  `{"name","description","plugin","action","params"}`（带 `capture` 时附加该键）。

## 4. 与 test_steps 文本格式的优先级关系

**设计语义（引擎接线完成后）**：`steps` 列中存在合法 structured-v1 包装时
**优先于** `test_steps` 文本；文本继续保留为人类可读的说明与兜底。
structured 校验失败时**显式报错**，不静默回退文本（防止"看起来配了、实际跑的是文本"）。

**当前状态（本轮）**：`StepResolver.resolve_steps` 尚未接线（属于主会话的引擎侧
改动，见 §8），执行顺序仍是 文本 → 旧 JSON steps。因此**本轮已保存 structured
步骤的用例，实际执行不会用到它**——但存在一个必须与集成同版本发布的风险（§10 R1）。

## 5. 存储方案（本轮不加数据库列）

- 复用现有 `test_cases.steps` JSON 列（模型注释为"旧字段"，当前内容为 null 或
  旧格式列表），存 `{"format":"structured-v1","steps":[...]}`；
- `prepare_case_data` 按模型列过滤关键字参数，`steps` 是合法列，直接可写；
- 优点：零迁移、零停机；代价：`steps` 列的"旧字段"语义与新格式混存，读取方必须
  先判 `format`。

**后续 alembic 路径（不在本轮）**：

1. 新增独立列 `steps_structured JSONB NULL`；
2. 数据迁移：`UPDATE ... SET steps_structured = steps->'steps' WHERE steps->>'format'='structured-v1'`；
3. `resolve_steps` 改读新列（兼容旧包装形态读取一个版本）；
4. 视情况把 `steps` 列归还旧格式语义或废弃。

## 6. API / 前端接线（本轮已落地）

| 文件 | 改动 |
|---|---|
| `app/api/schemas.py` | `TestCaseCreate.steps_structured: Optional[list[dict]]`、`TestCaseUpdate` 同名可选字段 |
| `app/api/routers/case_crud.py` | create/update 前调 `step_flow.validate_steps_structured` 深度校验（失败 → `success=false` + errors，不写库）；通过后 `merge_steps_structured` 把字段包装写入 `steps`，不动 `test_steps` |
| `app/services/case_service.py` | `merge_steps_structured()`（包装写入）、`validate_steps_structured_field()`（浅校验，services 层不 import engine）；`validate_case_fields` 纳入浅校验 |
| `web/src/types/case.ts` | `TestCase` / `TestCaseCreate` 增加可选 `steps_structured?: Array<Record<string, unknown>>`（仅类型） |

语义细节：

- update 为 `exclude_unset`：**不传字段 = 不动现有 structured 步骤**；
  `steps_structured: []` = 显式清空（存空 steps 包装，执行回退文本/默认链）；
  `null` 不清空；
- **Response 透传为后续项**：`case_to_dict`/`TestCaseResponse` 未包含
  `steps`/`steps_structured`，前端本轮无编辑 UI；导入导出（case_import_export）暂不透传。

## 7. executor 集成契约（需主会话在引擎侧落地）

### 7.1 挂载点：`StepResolver.resolve_steps`（app/engine/step_resolver.py）

在现有 `test_steps` 文本分支**之前**插入：

```python
# 0) 结构化步骤优先（structured-v1）
stored = test_case.steps
if isinstance(stored, dict) and stored.get("format") == "structured-v1":
    from app.engine.step_flow import expand_steps, validate_steps_structured
    errors = validate_steps_structured(stored)
    if errors:
        raise ValueError(
            f"用例『{test_case.case_id}』结构化步骤无效: {'; '.join(errors)}"
        )
    return expand_steps(stored, variables=dict(test_case.parameters or {}))
```

注意：插入点必须在 `if test_case.test_steps:` 分支之前，才能实现 §4 的
"structured 优先"；`test_case.steps` 为 dict（而非 list）这一形态本身即可作为
"是否 structured"的快速判据（旧 JSON steps 是 list）。

### 7.2 参数补齐（可选增强）

结构化 params 是显式的，v1 依赖执行器现有兜底：`inject_missing_params`
（Web/SSH 缺参注入）与 UA 自动注册。若要复用 `build_step_params` 的
register/call 补齐（registrar/password/from_ua），可在挂载点把每个展开步骤包成
轻量 StepDef shim 后调用——注意 shim 需带 `description`（报错文案依赖它），
并保留 `capture` 键不被补齐逻辑丢弃。列为可选项，非必须。

### 7.3 执行期变量捕获（result.\*）

`_run_step`（app/engine/executor.py）在步骤执行成功后：

```python
capture = step.get("capture") or {}
if capture:
    last = state.step_results[-1] if state.step_results else {}
    for var, path in capture.items():
        if path.startswith("result."):
            value = executor._walk(last, path[len("result."):])  # result.data / result.status ...
            if value is not None:
                runtime_variables[var] = value
```

注意 `step_results` 元素形态为
`{"step","status","duration","params","data"/"error"}`（builtin 无 data），故
`result.data.xxx` 是最常见的捕获路径。

### 7.4 未解析 `${var}` 告警（可选）

expand 期未定义引用原样保留；集成时可在 `_run_step` 前检测 params/description 中
残留 `${...}` 并打 warn 日志，帮助发现变量名笔误。

## 8. 真实用例的结构化改写示例

来源：`testcase_template/cases.json` 的 **TC-SUP-003 无应答前转登记/撤销**
（A=489997 拨 `*41*489998#` 登记无应答前转；C 用 481000 呼 A 且 A 不应答；
30s 后转 B；`#41#` 撤销）。原文本：
`A拨*41*489998#登记无应答前转(触发30s)；C用481000呼叫A且A不应答；验证30s后转B；#41#撤销。`

```json
{
  "format": "structured-v1",
  "steps": [
    {"name": "register_a", "action": "register",
     "description": "主叫A(489997)注册", "params": {"extension": "489997"}},
    {"name": "register_b", "action": "register",
     "description": "被叫B(489998)注册", "params": {"extension": "489998"}},
    {"name": "register_fwd_code", "action": "dtmf",
     "description": "A拨*41*489998#登记无应答前转",
     "params": {"ua_id": "489997", "digits": "*41*489998#"}},
    {"name": "settle", "action": "wait",
     "description": "等待登记生效", "params": {"duration": 2}},
    {"name": "c_calls_a", "action": "call",
     "description": "C(481000)呼叫A(489997)",
     "params": {"from_ua": "481000", "callee": "489997"},
     "capture": {"c_number": "params.from_ua"}},
    {"name": "wait_no_answer", "action": "expect_timeout",
     "description": "A不应答，等30s触发无应答前转",
     "params": {"ua_id": "489997", "timeout": 30, "expected_end_reason": "TIMEOUT"}},
    {"name": "verify_fwd_to_b", "action": "verify",
     "description": "验证30s后前转至B(489998)振铃（SIP信令/CDR，C=${c_number}）"},
    {"name": "cancel_fwd_code", "action": "dtmf",
     "description": "A拨#41#撤销无应答前转",
     "params": {"ua_id": "489997", "digits": "#41#"},
     "when": "cancel_after_verify == 'yes'"},
    {"name": "recheck_call", "action": "call",
     "description": "C再次呼叫A，验证撤销后不触发前转",
     "params": {"from_ua": "${c_number}", "callee": "489997"},
     "when": "cancel_after_verify == 'yes'"},
    {"name": "wait_release", "action": "expect_timeout",
     "description": "撤销后应走久叫无应答60s释放",
     "params": {"timeout": 60, "expected_end_reason": "TIMEOUT"},
     "when": "cancel_after_verify == 'yes'"}
  ]
}
```

要点：`c_calls_a` 用 `capture` 把 C 的主叫号码存入 `c_number`，撤销复验步骤用
`${c_number}` 引用；末尾三个步骤用 `when` 受初始变量
`test_case.parameters = {"cancel_after_verify": "yes"}` 控制——把参数置 `no`
即得到"只登记不撤销"的派生分支，无需改步骤本体。

重复示例（重拨场景）：

```json
{"name": "redial_b", "action": "call", "description": "重拨B(489998)",
 "params": {"callee": "489998"}, "times": 2, "interval": 5}
```

展开为：call（第1次/共2次）→ builtin wait 5s → call（第2次/共2次）。

## 9. 测试与验证

- `tests/test_step_flow.py`（85 例，纯单元，不依赖 DB/插件/真机）：
  validate 合法/非法输入（容器、未知字段/动作、when 语法、times/interval/capture、
  重复 name）；expand 的映射、变量替换（含嵌套/未定义保留/非字符串）、when 命中与
  不命中（==/!=/in/exists/数值/not/未定义）、capture（params.\* 展开、result.\* 透传）、
  times/interval 展开（含 params 独立副本）、未知 action/非法包装的 ValueError、
  空 steps。
- 实测：`venv/bin/python -m pytest tests/test_step_flow.py tests/test_step_parser.py
  tests/test_case_api.py -q` → 121 passed, 22 skipped（skip 为 DB 未起，
  `tests/architecture` 7 passed 确认 services→engine 分层未破坏）。

## 10. 非目标、风险与同步要求

| # | 风险/约束 | 说明与对策 |
|---|---|---|
| R1 | **执行引擎未接线前，structured-only 用例会被旧 JSON 回退路径误读** | `resolve_steps` 的旧回退直接 `for step in test_case.steps`，遇到包装 dict 会迭代其键（str.get → AttributeError）。对策：**API 接线与引擎集成必须同版本发布**；集成落地前不要给存量用例启用 structured（本轮交付含集成清单，主会话收口） |
| R2 | 双源同步：`ACTION_PLUGIN_MAP`、`WEB_SUB_ACTION_MAP` 在 step_flow 为副本 | 分层约束（services 不许 import engine）+ 与改进点 1 并行改动解耦的要求所致。引擎侧映射变更时需同步 step_flow；建议后续把映射表收敛到单一来源（如 engine 常量模块）再让双方引用 |
| R3 | `${var}` 未解析静默保留 | 变量名笔误不会在展开期报错（初始变量由调用方注入，展开期无法判定"该不该有"）。对策：§7.4 的执行期告警；文档明示 |
| R4 | `result.*` 捕获在引擎集成前静默不生效 | 展开期无法求值执行期数据；步骤仍携带 `capture` 键，集成后自动生效 |
| R5 | times 重复与用例 `retry_count` 语义叠加 | `retry_count` 是用例级整体重试（executor 既有），`times` 是步骤内重复，两者正交；重复步骤失败同样中断用例（无 per-step 重试） |
| R6 | 导入/导出与 Response 未透传 | Excel 模板与 `case_to_dict` 不含该字段；透传列入后续项 |
| 非目标 | 列表循环 / 并行分支 / 嵌套子流程 / 宏 | v1 明确不做；schema 未预留嵌套结构，未来扩展需新版本号（structured-v2） |
