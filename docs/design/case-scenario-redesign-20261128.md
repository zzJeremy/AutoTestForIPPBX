# 用例管理模块重设计：场景模板 + AI 拆分 + 证据门禁

> 日期：2026-11-28
> 状态：设计定稿（P0 与试点实施中）
> 关联：`docs/testing/用例管理模块假绿根因与重设计输入-20261128.md`、ADR-004
> 范围：测试用例的建模、拆分、导入、执行与结果判定

## 1. 背景与根因

### 1.1 触发事件

执行批次 `EXEC-20261128055433-c8ee62`（execution_id=252）中，用例 `TC-PBXTRK-022`（TestCase id=626）出现两条假绿：

| TestResult | 步骤名 | 状态 | 耗时 |
|---|---|---|---|
| 26989 | 局间通过一号信令呼叫2W次，呼损应小于万分之四 | PASSED | 7.83s |
| 26990 | 局间通过一号信令开通30条话路，30路并发，呼叫2W次，呼损应小于万分之四 | PASSED | 0.30s |

7.83s / 0.30s 不可能完成 2 万次呼叫。同用例其余步骤 `step_3_unresolved` / `step_4_unresolved` 为 SKIPPED，`test_complete` 因 CDR 无证据 SKIPPED，但批次仍整体 PASSED。

### 1.2 根因链

```
验收散文（test_steps）
  → step_parser 正则「呼叫」命中 → action=call（语义类型丢失）
  → SipTerminal.call 单路呼叫（能力错配）
  → 单呼成功 → 步骤 PASSED（判据缺失）
  → 无证据验证 → SKIPPED（证据缺失）
  → suite all_ok = failed==0 and errors==0 and passed>0
  → 整体 PASSED（汇总失真）
```

| 层 | 代码位置 | 缺陷 |
|---|---|---|
| 解析 | `app/engine/step_resolver.py:221` `_CALL_INTENT_RE` | 「呼叫2W次」被当作单次呼叫 |
| 解析 | `app/engine/step_resolver.py:275` `_UNEXECUTABLE_STEP_RE` | 未覆盖容量/验收描述 |
| 能力 | `app/engine/step_resolver.py:82` `ACTION_PLUGIN_MAP` | `call` 只有单路语义，无并发/次数参数 |
| 判据 | `test_cases.verify_points` 纯文本 | 无类型化判据载体 |
| 证据 | `TestResult` 无 evidence 字段 | 验证明细不落库 |
| 汇总 | `app/workers/test_tasks.py:146` | SKIPPED 不计失败，任意 PASSED 即整体通过 |

### 1.3 存量风险

| 语料 | 总量 | test_steps 非可执行 | 含容量验收 |
|---|---|---|---|
| `cases.json` | 268 | 44% | 5 |
| `cases_WEB.json` | 93 | 68% | 4 |
| `cases_PBX.json` | 167 | 26% | 26 |
| DB `test_cases` | 510 | 90% 仅纯文本 | 未逐条统计 |

结论：这不是单条用例的偶然错误，而是**语义映射机制**的系统性缺陷。

## 2. 设计原则

1. **流程模板化**：IPPBX 业务动作序列高度固定（呼叫、补充业务登记/触发/撤销、中继出局、Web 配置），由平台维护模板，不由 AI 自由生成。
2. **AI 只做分类与填槽**：AI 输出 `{scenario_id, slots, coverage}`，不输出执行步骤。
3. **确定性编译**：模板 + 槽位 → structured-v1 步骤，纯函数、可复现、可校验。
4. **判据与步骤类型隔离**：`test_steps` 只保留可执行动作；容量/验收语句进 `assertions` 或 `capacity` 通道。
5. **无证据不通过**：PASSED 必须绑定可追溯证据；证据不足只能 INCONCLUSIVE / SKIPPED。
6. **回归基线稳定**：用例存编译快照（`compiled.steps`），执行不依赖模板当前版本。

## 3. 领域模型

### 3.1 实体

| 实体 | 存储 | 说明 |
|---|---|---|
| ScenarioMatrix | `app/scenario_matrix/matrix.yaml`（Git） | 上游固定场景坐标：呼叫路径 × 流程 × 观察点 + 信令 + 路由；用于拆分与覆盖，不替代执行模板 |
| ScenarioTemplate | `app/scenario_templates/*.yaml`（Git） | 平台维护的场景模板：`id/version/category/applicability/slots/steps/assertions/evidence` |
| ScenarioCatalog | `app/scenario_templates/__init__.py` | 加载、校验、按 module/接口匹配、版本索引 |
| CaseSpec | `test_cases.steps` 的 `format=case-spec-v2` | 用例侧的模板实例：`scenario_id/version/slots/assertions/source_text/coverage/review_status/compiled` |
| Assertion | CaseSpec + 模板默认判据 | 类型化判据 |
| Evidence | 新表 `result_evidence` | 每次执行的判据证据 |
| ActorBinding | CaseSpec.slots | 角色绑定：number / account / fxs_port / device_id / interface |

### 3.2 用例拆分状态机

`CaseStatus`（草稿/评审中/已激活/已废弃）保持原语义；新增 `spec_review_status`：

```
AI 产物 → ai_draft ──人工确认槽位──► confirmed ──评审──► approved ──► status=已激活
             │                          │
             │ needs_review=true        │ 校验失败
             ▼                          ▼
        needs_review ◄────────────── invalid
```

强制规则：
- `ai_draft / needs_review / invalid` 禁止 `status=已激活`；
- `approved` 是激活的必要条件；
- `legacy`（未拆分）允许激活，但执行时走降级证据门禁。

### 3.3 用例最终状态

```
所有 required assertion 有正向证据 → PASSED
任一 required assertion 反向证据   → FAILED
任一 required assertion 无证据     → INCONCLUSIVE
步骤未执行完 / 解析失败            → ERROR / SKIPPED
```

`INCONCLUSIVE` 不计入 `passed`，suite `all_ok=false`。

## 4. 模板 DSL

### 4.1 目录

```
app/scenario_templates/
  __init__.py        # CATALOG.load/get/versions/matches
  schema.py          # validate_template()，纯 stdlib
  call_ip_to_ip.yaml
  call_fxs_to_ip.yaml
  trunk_sip_outbound.yaml
  sup_call_forward.yaml
  sup_three_party.yaml
  web_config_generic.yaml
  capacity_sipp.yaml
  sipp/*.xml         # P1 容量场景
```

启动加载 + 校验，模板错误启动失败（模板是代码，不能带病运行）。

### 4.2 字段

| 字段 | 必填 | 说明 |
|---|---|---|
| `id` | ✅ | `{category}.{业务}`，全局唯一 |
| `version` | ✅ | 整数，修改模板必须 +1 |
| `category` | ✅ | call / supplementary / trunk / web / capacity |
| `display_name` | ✅ | 中文名 |
| `applicability` | ✅ | modules、interface_pairs、protocols、exclude_case_types、forbid_keywords |
| `slots` | ✅ | name/kind(actor/duration/literal/enum)/required/default/unit |
| `steps` | ✅ | structured-v1 动作数组，支持 `${slots.*}` |
| `assertions` | ✅ | 类型化判据 |
| `evidence` | ✅ | required/optional 判据 id |

### 4.3 示例一：IP-IP 基本呼叫

```yaml
id: call.ip_to_ip
version: 1
category: call
display_name: IP-IP 基本呼叫（同局）
applicability:
  modules: [基本呼叫]
  interface_pairs: [[IP用户(SIP), IP用户(SIP)]]
  protocols: [SIP]
  exclude_case_types: [性能测试, 可靠性测试]
  forbid_keywords: [并发, 呼损, BHSA, BHCA, 次/秒, 压力, 吞吐]
slots:
  - {name: caller, kind: actor, required: true}
  - {name: callee, kind: actor, required: true}
  - {name: talk_duration, kind: duration, required: false, default: 5, unit: s}
steps:
  - {name: register_caller, action: register, params: {extension: "${slots.caller.account}"}}
  - {name: register_callee, action: register, params: {extension: "${slots.callee.account}"}}
  - {name: off_hook, action: off_hook, params: {from_ua: "${slots.caller.number}"}}
  - {name: dial, action: call, params: {from_ua: "${slots.caller.number}", callee: "${slots.callee.number}"}}
  - {name: wait_ringing, action: wait, params: {duration: 1}}
  - {name: answer, action: answer, params: {ua_id: "${slots.callee.number}"}}
  - {name: talk, action: wait, params: {duration: "${slots.talk_duration}"}}
  - {name: hangup_caller, action: hangup, params: {ua_id: "${slots.caller.number}"}}
  - {name: hangup_callee, action: hangup, params: {ua_id: "${slots.callee.number}"}}
assertions:
  - {id: register_ok, type: phone_status, require: {registered: true}}
  - {id: signaling_complete, type: sip_signal, require_sequence: [INVITE, "180", "200", ACK, BYE]}
  - {id: cdr_exists, type: cdr, require: {caller: "${slots.caller.number}", callee: "${slots.callee.number}", min_records: 1}}
evidence:
  required: [register_ok, signaling_complete]
  optional: [cdr_exists]
```

### 4.4 示例二：FXS 模拟用户呼叫 IP 用户

差异点：
- `applicability.interface_pairs: [[FXS模拟用户, IP用户(SIP)]]`
- `caller` 是 FXS actor，槽位含 `fxs_port` 与 `number`（号码由 `num_associated.fxs_port` 反查）
- `off_hook` 使用 FXS 端口摘机（`builtin.off_hook` 记录话机状态）
- `assertions` 增加 `phone_status: {off_hook: true}`

```yaml
slots:
  - {name: caller, kind: actor, required: true}   # {number, fxs_port}
  - {name: callee, kind: actor, required: true}   # {number, account}
```

### 4.5 示例三：SIP 中继出局

```yaml
id: trunk.sip_outbound
version: 1
category: trunk
display_name: SIP 中继出局（含号码变换校验）
applicability:
  modules: [中继对接, 路由呼叫]
  interface_pairs: [[IP用户(SIP), SIP中继], [FXS模拟用户, SIP中继]]
  trunk_direction: 出局
slots:
  - {name: caller, kind: actor, required: true}
  - {name: dialed_number, kind: literal, required: true}        # 用户拨的号，如 9633888
  - {name: trunk_id, kind: literal, required: true}            # 中继/局向标识
  - {name: transformed_number, kind: literal, required: false} # 期望落地的号码，如 633888
steps:
  - {name: register_caller, action: register, params: {extension: "${slots.caller.account}"}}
  - {name: call_out, action: call,
     params: {from_ua: "${slots.caller.number}", callee: "${slots.dialed_number}", trunk_id: "${slots.trunk_id}"}}
  - {name: peer_answer, action: answer, params: {ua_id: "${slots.caller.number}"}}
  - {name: talk, action: wait, params: {duration: 3}}
  - {name: hangup, action: hangup, params: {ua_id: "${slots.caller.number}"}}
assertions:
  - {id: signaling_complete, type: sip_signal, require_sequence: [INVITE, "180", "200", ACK, BYE]}
  - {id: transformed_number_ok, type: sip_signal,
     require: {invite_request_uri_equals: "${slots.transformed_number}"}}
  - {id: cdr_exists, type: cdr,
     require: {caller: "${slots.caller.number}", callee: "${slots.transformed_number}", min_records: 1}}
evidence:
  required: [signaling_complete, transformed_number_ok]
  optional: [cdr_exists]
```

### 4.6 示例四：无条件前转（登记 → 触发 → 撤销 → 复核）

```yaml
id: sup.call_forward
version: 1
category: supplementary
display_name: 呼叫前转（无条件/遇忙/无应答，登记→触发→撤销）
applicability:
  modules: [补充业务]
  interface_pairs: [[IP用户(SIP), IP用户(SIP)], [FXS模拟用户, IP用户(SIP)]]
  exclude_case_types: [性能测试, 可靠性测试]
slots:
  - {name: a, kind: actor, required: true}       # 登记方
  - {name: b, kind: actor, required: true}       # 触发方
  - {name: c, kind: actor, required: true}       # 前转目标
  - {name: forward_type, kind: enum, values: [unconditional, busy, no_answer], required: true}
  - {name: register_code, kind: literal, required: true}   # 如 *57*486033#
  - {name: cancel_code, kind: literal, required: true}     # 如 #57#
  - {name: no_answer_timeout, kind: duration, required: false, default: 30, unit: s}
steps:
  - {name: register_a, action: register, params: {extension: "${slots.a.account}"}}
  - {name: register_b, action: register, params: {extension: "${slots.b.account}"}}
  - {name: register_c, action: register, params: {extension: "${slots.c.account}"}}
  - {name: enable_fwd, action: dtmf, params: {ua_id: "${slots.a.number}", digits: "${slots.register_code}"}}
  - {name: settle, action: wait, params: {duration: 2}}
  - {name: b_calls_a, action: call, params: {from_ua: "${slots.b.number}", callee: "${slots.a.number}"}}
  - {name: c_answers, action: answer, params: {ua_id: "${slots.c.number}"}}
  - {name: talk, action: wait, params: {duration: 3}}
  - {name: hangup_b, action: hangup, params: {ua_id: "${slots.b.number}"}}
  - {name: disable_fwd, action: dtmf,
     params: {ua_id: "${slots.a.number}", digits: "${slots.cancel_code}"},
     when: "review.confirm_cancel == 'yes'"}
assertions:
  - {id: forwarded_to_c, type: sip_signal,
     require: {invite_request_uri_equals: "${slots.c.number}"}}
  - {id: signaling_complete, type: sip_signal, require_sequence: [INVITE, "180", "200", ACK, BYE]}
  - {id: cdr_forwarded, type: cdr,
     require: {caller: "${slots.b.number}", callee: "${slots.c.number}", min_records: 1}}
evidence:
  required: [forwarded_to_c, signaling_complete]
  optional: [cdr_forwarded]
```

无应答前转把 `no_answer_timeout` 传给 `expect_timeout`；遇忙前转在 `b_calls_a` 前让 a 忙（`hold` 或并发呼叫占线），由模板内部 `when` 分支处理。

### 4.7 示例五：三方通话

```yaml
id: sup.three_party
version: 1
category: supplementary
display_name: 三方通话（A-B 通话中保持，呼 C，三方）
applicability:
  modules: [补充业务]
  require_keywords: [三方, 会议]
slots:
  - {name: a, kind: actor, required: true}
  - {name: b, kind: actor, required: true}
  - {name: c, kind: actor, required: true}
steps:
  - {name: register_a, action: register, params: {extension: "${slots.a.account}"}}
  - {name: register_b, action: register, params: {extension: "${slots.b.account}"}}
  - {name: register_c, action: register, params: {extension: "${slots.c.account}"}}
  - {name: a_calls_b, action: call, params: {from_ua: "${slots.a.number}", callee: "${slots.b.number}"}}
  - {name: b_answers, action: answer, params: {ua_id: "${slots.b.number}"}}
  - {name: talk_ab, action: wait, params: {duration: 2}}
  - {name: a_holds_b, action: hold, params: {ua_id: "${slots.a.number}"}}
  - {name: a_calls_c, action: call, params: {from_ua: "${slots.a.number}", callee: "${slots.c.number}"}}
  - {name: c_answers, action: answer, params: {ua_id: "${slots.c.number}"}}
  - {name: three_way, action: transfer, params: {ua_id: "${slots.a.number}", target: "${slots.c.number}"}}
  - {name: talk_abc, action: wait, params: {duration: 3}}
  - {name: hangup_a, action: hangup, params: {ua_id: "${slots.a.number}"}}
assertions:
  - {id: three_party_media, type: rtp, require: {min_packets: 1}}
  - {id: signaling_complete, type: sip_signal, require_sequence: [INVITE, "180", "200", ACK, BYE]}
evidence:
  required: [three_party_media, signaling_complete]
```

### 4.8 泛化规则

| 业务类别 | 固定骨架 | 变化量 |
|---|---|---|
| 基本呼叫 | 注册×2 → 摘机 → 拨号 → 振铃 → 应答 → 通话 → 挂机 | 接口类型（IP/FXS/FXO/E1/SIP中继）、主被叫号码/账号、通话时长 |
| 补充业务 | 注册 → DTMF 登记 → 触发呼叫 → 断言 → 撤销 | 业务码（*57*/*40*/*41*）、触发条件（应答/忙/超时） |
| 中继出局/入局 | 注册 → 呼叫 → 对端模拟应答 → 通话 → 挂机 | 局向、字冠、号码变换规则 |
| Web 网管 | 登录 → 导航 → 填写 → 提交 → 回读 → 注销 | 页面、字段、期望值 |
| 容量 | SIPp 场景（并发/次数）→ 统计 → 呼损断言 | 并发数、总次数、目标地址、呼损阈值 |

## 5. AI 拆分协议

### 5.1 输入 / 输出

输入：用例 32 字段（尤其 `test_steps / expected_result / verify_points / precondition / module / caller_interface / callee_interface / caller_number / callee_number`）+ 场景清单。

输出：

```json
{
  "case_id": "TC-PBXSUP-006",
  "case_kind": "functional",
  "scenario_id": "sup.call_forward",
  "scenario_version": 1,
  "slots": {
    "a": {"number": "486035", "account": "486035"},
    "b": {"number": "486034", "account": "486034"},
    "c": {"number": "486033", "account": "486033"},
    "forward_type": "unconditional",
    "register_code": "*57*486033#",
    "cancel_code": "#57#"
  },
  "assertions": [
    {"id": "forwarded_to_c", "type": "sip_signal"},
    {"id": "signaling_complete", "type": "sip_signal"}
  ],
  "coverage": [
    {"sentence": "1. 关闭无条件呼叫前转业务，P1用户拨打*57*DN#，观察是否提示登记失败", "covered_by": "manual:前置配置"},
    {"sentence": "2. 开启业务后登记", "covered_by": "step:enable_fwd"}
  ],
  "uncovered": [],
  "confidence": 0.92,
  "needs_review": false
}
```

### 5.2 AI 硬约束（写进 prompt）

1. 只能从给定模板清单选 `scenario_id`；无法匹配返回 `case_kind="manual"`。
2. 只填 slots，**禁止输出 steps**。
3. 每个槽位标注来源；原文片段必须能在输入中字面命中。
4. 每个原句必须 `covered_by` 或 `uncovered`，不得静默丢弃。
5. 出现「并发/呼损/BHSA/BHCA/次每秒/压力/吞吐/≥1000次/NW次」→ `case_kind="capacity"`，禁止套 call/supplementary 模板。
6. `confidence < 0.8` 或存在 uncovered → `needs_review=true`。
7. 「观察/验证/核对/是否」只能映射为 assertion 或 manual。

### 5.3 确定性校验 V1~V11

| # | 规则 | 失败码 |
|---|---|---|
| V1 | JSON Schema 结构 | schema_invalid |
| V2 | scenario_id 存在 | scenario_unknown |
| V3 | scenario_version 已发布 | scenario_version_unknown |
| V4 | module / interface_pairs 适用 | scenario_not_applicable |
| V5 | required slots 非空；actor 需 number + (account 或 fxs_port) | slot_missing |
| V6 | number 格式；代称解析为真实号码 | slot_invalid |
| V7 | 容量关键词硬拦截 | capacity_mismatch |
| V8 | exclude_case_types 拦截 | case_type_excluded |
| V9 | 原文覆盖率（逐句归属，<70% 需复核） | coverage_incomplete |
| V10 | 编译 + structured 校验 + 步骤预检 0 warn | compile_invalid |
| V11 | evidence.required 非空、assertion type 合法 | assertion_missing |

### 5.4 门禁

```
AI 产物 → V1~V11 → compile_spec → steps=case-spec-v2
        → spec_review_status=ai_draft → status=评审中
人工确认槽位 → confirmed → 评审 → approved → 可激活
```

## 6. 判据与证据

### 6.1 Assertion 类型

| type | 判定 | 复用 |
|---|---|---|
| sip_signal | 信令序列 / Request-URI / From | `verifiers/sip_signal.py` |
| cdr | 主被叫、时长、EndReason、条数 | `verifiers/cdr.py` |
| rtp | 双向包数 | `verifiers/rtp.py` |
| phone_status | 注册/摘机/振铃/应答 | `verifiers/phone_status.py` |
| web | 页面元素/文本/会话 | `verifiers/web.py` |
| ssh | 命令输出匹配 | `verifiers/ssh.py` |
| alarm | 告警出现/清除 | `verifiers/alarm.py` |
| device_config | 号码/业务生效 | `verifiers/device_config.py` |
| capacity | SIPp attempted/completed/loss_ratio | `SippPlugin.run_scenario` |

### 6.2 证据落库

新表 `result_evidence`：

`result_id, execution_id, test_case_id, assertion_id, assertion_type, status, source, payload(JSON), digest, step_index`

### 6.3 状态传播

- 全 required 有正向证据 → PASSED
- 任一 required 反向 → FAILED
- 任一 required 无证据 → INCONCLUSIVE
- suite：`all_ok = failed==0 and errors==0 and inconclusive==0 and passed>0`

## 7. 执行集成

### 7.1 解析优先级

```
0. steps.format == "case-spec-v2" → 读 compiled.steps（structured-v1）
1. steps.format == "structured-v1" → 现有 _expand_structured
2. test_steps 文本 → 仅 legacy（容量阻断 + 证据门禁）
3. 旧 steps list → deprecated
```

### 7.2 编译链

```
PlanResult + ScenarioTemplate → compile_spec()
  → 变量替换（slots.*）
  → step_flow.expand_steps()
  → structured-v1 步骤数组
  → 存入 CaseSpec.compiled.steps（快照）
执行：resolve 分支 0 直接读快照 → expand（无重编译）
```

### 7.3 需要扩展的动作

现有 structured-v1 `ACTIONS` 16 个，v2 增加：
`off_hook / hold / unhold / feature_code / capacity`

（`off_hook` 已存在于 `ACTION_PLUGIN_MAP`，只是不在 `step_flow.ACTIONS`。）

## 8. 数据模型 / API / 前端

### 8.1 数据模型

`test_cases` 新增：
- `scenario_id VARCHAR(80)`
- `scenario_version INTEGER`
- `spec_review_status VARCHAR(20)`
- 索引 `(scenario_id, scenario_version)`

`steps` 列存 `case-spec-v2`（复用，不重建）。

新表 `result_evidence`（见 6.2）。

### 8.2 API

| 方法 | 路径 | 作用 |
|---|---|---|
| GET | `/api/case/plan/templates` | 场景清单 |
| POST | `/api/case/{id}/plan` | AI 拆分（只返回，不落库） |
| POST | `/api/case/{id}/plan/apply` | 校验 + 编译 + 落库（ai_draft） |
| POST | `/api/case/{id}/plan/approve` | 人工评审通过 |
| GET | `/api/case/{id}/spec` | 读 case-spec + 编译产物 |
| POST | `/api/case/{id}/spec/preview` | 槽位改动实时预览 |

### 8.3 前端（P1）

- 用例表单新增「场景化」Tab：场景下拉 → 动态槽位表单 → 只读步骤预览 → 未覆盖句标注
- 列表新增 `spec_review_status` 筛选
- 详情页展示 assertions 与证据
- 报告页补 `inconclusive` 状态标签

## 9. 存量迁移策略

| 分级 | 范围 | 处理 |
|---|---|---|
| L1 | ACTIVE 109 条 | AI 预拆 → 人工复核 → approved；49 条已有 structured-v1 的优先转 case-spec |
| L2 | REVIEW 58 条 | 批量预拆，保持评审中，不激活 |
| L3 | DEPRECATED 343 条 | 只做容量/假绿防护，不迁移 |
| L4 | 无法套模板 | `case_kind=manual`，显式标注人工执行 |

迁移脚本 `scripts/migrate_cases_to_spec.py`：默认 dry-run，`--apply` 前备份，输出 `migration_report.json`。

## 10. 分期与验收

### P0（止血，本轮）
- 容量语义隔离（capacity_guard + resolver 阻断）
- INCONCLUSIVE 状态 + 证据门禁
- 单测 + 回归

验收：TC-PBXTRK-022 不再 PASSED；`pytest tests/engine -q` 全绿。

### P1（试点，本轮）
- 3 个模板（call.ip_to_ip / sup.call_forward / trunk.sip_outbound）
- case-spec 编译 + resolver 分支
- 10 条 ACTIVE 用例端到端

验收：10 条用例有 `result_evidence`、无假绿；模板编译 0 warn。

### P2（平台化，后续）
- AssertionEngine + 证据 API + 前端场景编排
- ACTIVE 109 条全量迁移
- 容量模板接 SippPlugin

### P3（治理，后续）
- 模板版本治理、覆盖率看板
- legacy 文本解析退役（`IPPBX_LEGACY_TEXT_PARSER=off`）

## 11. 风险与取舍

| 风险 | 缓解 |
|---|---|
| 模板爆炸 | 按「接口对 × 业务类别」建模板，`extends` 复用，上限 20 |
| 模板版本漂移 | 存 compiled 快照，执行不重编译；模板升级只影响新用例 |
| AI 误分类 | V7/V8 硬拦截 + ai_draft 门禁 + 人工 approve |
| legacy 兼容 | 保留文本解析 + 容量/证据门禁 |
| INCONCLUSIVE 初期增多 | 报告单列，1-2 周清零期；`IPPBX_STRICT_EVIDENCE` 可临时降级 |
| 前端复杂度 | P1 只做场景选择 + 槽位 + 只读预览，步骤不可手工编辑 |
