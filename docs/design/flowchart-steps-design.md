# 测试步骤图形化 P1 完整方案

> 副标题：自然语言描述 / 执行步骤 / 流程图 三视图同级同步
> 状态：**P1 方案 v2（已实施：见 `flow-v1-implementation.md`）**
> 日期：2026-12-01｜作者：OpenCode（v1）、Assistant（v2 修订）｜适用仓库：AutoTestForIPPBX
> 关联：`docs/adr/004-case-scenario-template.md`、`docs/design/case-scenario-redesign-20261128.md`、`docs/design/structured-steps-design.md`
> 修订记录：v2 依据代码与 DB 核对结果修订，逐项变更见 §11。v1 的"NL 只读/提议、不自动同步"已按用户决定改为**三视图同级自动同步**。
> 实施记录：2026-12-01 落地，模块映射/实施口径差异/API/迁移与门禁见 `docs/design/flow-v1-implementation.md`。

---

## 0. 摘要

1. **图是第一编辑入口**：拖拽节点即可新建与编辑流程；自然语言（NL）、结构化列表、流程图是同一模型的三个同级视图，**任一视图编辑后自动同步另外两个**（同步规则见 §4.3）。
2. **单一事实源（SSOT）是 `flow-v1` IR**，图/列表/NL 都是投影。自动同步必须满足一个不变量：**IR → 文本 → IR 往返幂等**（黄金测试守护）。
3. **判据不降级**：flow-v1 必带类型化 `assertions` 与 `evidence`，复用 AssertionEngine 与 `result_evidence`。没有 required 证据的 flow 用例不能激活，避免回到"步骤全过即假绿"。
4. **与 ADR-004 的关系**：图同时是 case-spec-v2 的编辑/评审视图（改节点 = 改槽位）；模板覆盖不到的自由流程才落 flow-v1。49 条 structured-v1 的去向与 ADR-004 §9 L1 不冲突（§7.4）。
5. **执行链复用，但"P1 零引擎改动"不成立**：编译到 `structured-v1` 后，仍需 9 处接线级改动（§6.2），均为格式识别、门禁与旁路适配，不改变执行语义。
6. **运行期分支/循环用"静态展开 + 运行期守卫"**：循环按 `max_iterations` 预展开，每份带 `run_when`，在 `_run_step` 入口用现成 `evaluate_when` 求值。约 30-50 LOC，不需要 PC 解释器。
7. **自动补全**分三级（`auto` / `suggest` / `manual`），每个自动写入的字段带来源标注。
8. **工作量**：P1.0-P1.2 合计约 **57-78 人日**（单人 11-16 周，Agent 并行 5-8 周）；P1.3 运行期守卫另加 4-6 人日。
9. **最大风险**：NL 自动同步的误映射、复杂图可读性、受控环境的依赖安装、四轨认知负担。

---

## 1. 背景与现状

### 1.1 数据面（2026-12-01 只读统计，v2 已独立复核）

| 格式 | 数量 | 状态分布 | 评审状态 | 执行来源 | 编辑入口 |
|---|---|---|---|---|---|
| `case-spec-v2` | 22 | ACTIVE | approved | `compiled.steps` + assertions | 槽位编排/审批 |
| `structured-v1` | 49 | ACTIVE | **空（未经审批）** | 显式 action/params | **无前端入口**（API/脚本写入） |
| 纯文本 `test_steps` | 461 | 60 ACTIVE / 58 REVIEW / 343 DEPRECATED | 无 | `step_parser` 正则解析 | 文本域 |
| 合计 | 532 | — | — | — | — |

真正的假绿风险在 **ACTIVE 的 60 条文本 + 49 条 structured**，不在 343 条 DEPRECATED。

### 1.2 四条轨道

```
case-spec-v2  ← 场景模板 + 槽位编译快照（确定性、带 assertions/evidence）
flow-v1（本方案）← 图/列表/NL 三视图 → 编译为 structured-v1 + assertions
structured-v1 ← 显式步骤列表（无分支；有 when/times/capture）
test_steps    ← 正则解析（~40 条模式 → 20 个动作）
```

解析优先级：`case-spec-v2` → 容量守卫 → `structured-v1` → 文本 → 旧 JSON（`step_resolver.py:636-780`）。

### 1.3 痛点（用户视角）

1. 文本格式无约束：同一句话的解析结果依赖正则顺序，容易 unknown → SKIPPED；
2. 复杂流程（条件、重试、异常分支）文本表达不了；
3. 失败后不知道是哪一步、为什么，改起来靠猜；
4. 49 条 structured-v1 用例不可见、不可改，且绕过了审批门禁；
5. 场景用例"文本 vs 槽位"割裂，用户不理解"改了文本为什么执行不变"。

### 1.4 P1 需求（用户明确）

- **坚持做图**：拖拽新建与编辑；用于复杂流程的编辑、评审、失败定位；让用户"看得懂、改得动、改得对"。
- **三视图同级**：NL、步骤列表、图任一方式编辑后，自动同步另外两个。
- **尽量不动执行引擎**：做 `structured-v1` 适配；必要的接线改动如实列出。
- **不足的按经验自动补全或提示**，或人工审核修改。
- **导入导出同步适配**：flow 用例导出再导入不丢图、不降级。
- 参考其他 SIP 协议类开源成熟项目的流程编排实现。

### 1.5 约束

- 461 条文本用例与 22 条 spec 用例行为零回归；
- 现有执行/报告保持兼容；导入导出需扩展（§7.5）；
- 真实设备测试必须可审计、可回放、可定位；
- 不引入第二套运行时（如 Node/JS 执行器）。

---

## 2. 外部调研：SIP 开源项目的流程编排

### 2.1 SIP 服务/测试类项目

| 项目 | 编排方式 | 值得借鉴 | 不适用点 |
|---|---|---|---|
| **SIPp**（GPL-2.0） | XML 场景：`<send>/<recv>/<pause>` + `label` + `next`/`test` 条件跳转 + `ontimeout` + `optional` + 正则变量 | **标签/跳转/超时分支/可选接收** 是最小可用的控制流原语；GUI 只是它的编辑器 | 纯线性脚本+跳转，无类型/参数 schema；面向压测而非业务用例 |
| **Asterisk ARI**（GPL-2.0） | REST + WebSocket 事件驱动，Stasis 应用外部控制呼叫 | 控制面与媒体面分离；事件驱动；外部编排 | 需写代码，无内建流程模型 |
| **FreeSWITCH ESL / mod_lua**（MPL） | Event Socket 事件 + 脚本/dialplan | 事件钩子、dialplan 路由树 | 脚本化，非可视化；dialplan 不适合复杂业务编排 |
| **Kamailio**（GPL-2.0） | `request_route / failure_route / branch_route / onreply_route / event_route` 脚本 blocks | **按阶段/失败分支组织流程**；失败路由是原生概念 | 配置语言门槛高，无 UI |
| **OpenSIPS**（GPL-2.0） | 同上，route blocks + 模块 | 阶段化路由、失败处理 | 同上 |
| **jambonz**（MIT，verb-specifications） | JSON verbs 经 webhook/websocket 下发；`actionHook`/`verb:status` 回调 | **类型化 verb schema**、动作级回调、声明式执行 | 无图编辑器；面向 CPaaS 应用 |
| **Fonoster**（MIT） | Verb API/SDK（Answer/Say/Gather/Dial/Record/Stream） | 动词化、API-first、SDK | 以代码编排，未见官方可视化画布 |

### 2.2 可视化流程产品（商业参考，非开源）

| 产品 | 做法 | 可借鉴的 UX |
|---|---|---|
| **Twilio Studio** | Widgets + 连线 + 流程定义 JSON；执行事件 | 事件/执行日志与 widget 绑定；模板起步 |
| **SignalWire Call Flow Builder** | 可视化拖拽 → SWML 部署 | 低代码、部署到号码、流程与标记语言互转 |
| **Voximplant** | 画布 blocks + **测试模式实时高亮当前 block** | **执行回放高亮**（失败定位的关键交互） |

### 2.3 通用流程编辑器/引擎

| 项目 | 模型 | 可借鉴 | 不适用点 |
|---|---|---|---|
| Node-RED | 节点 + wires + 运行时 | 节点注册表（type/defaults/校验）、flows JSON、subflow、部署/校验分离 | 消息总线模型过重 |
| n8n | 节点图 + 多输出 + 表达式 | IF/Switch 多输出、节点级执行数据、便签、错误处理 | 表达式/凭据体系复杂；许可证非 OSI |
| bpmn-js / Camunda | BPMN 2.0 网关/事件 | 排他/并行网关与汇聚的形式化语义 | 符号/XML 学习成本高，对设备测试过重 |
| GraphWalker | 有向图 + 路径生成 | 可达性校验、点/边覆盖、生成器/停止条件 | 生成路径会重复执行，不适合设备动作 |
| XState | 状态图/状态机 | guard 条件、并行状态、可视化调试 | 引入 JS 运行时，与 Python 执行器集成成本 |
| Vue Flow（MIT，peer Vue 3） | Vue 3 图渲染 | 自定义节点/端口、缩放/小地图、自动布局 | 只是渲染库，校验/编译/执行仍需自研 |

### 2.4 调研结论

1. **成熟 SIP 项目没有一个"通用可视化流程标准"**：SIPp 用标签/跳转，Asterisk/FreeSWITCH 用事件/脚本，Kamailio/OpenSIPS 用阶段路由，jambonz/Fonoster 用类型化 verb。可视化是产品层能力，不是协议层标准。
2. **对测试用例最贴近的是 SIPp 的控制流原语**（label/jump/test/ontimeout/optional）——说明"图 → 线性指令 + 条件跳转"是经过验证的模型。
3. **jambonz 的 verb schema + actionHook** 与我们"动作节点 + 节点结果/回调"高度同构，可作为参数 schema 与节点结果的参考。
4. **Voximplant 的测试模式高亮** 直接对应"失败定位"需求，P1 可用"结果回放高亮"实现。
5. **BPMN 不适合**：为人工审批流程设计，令牌/网关语义过重，团队学习成本高。

---

## 3. 总体设计

### 3.1 单一事实源（SSOT）

```
                 ┌──────────────────────────────┐
                 │        flow-v1 (IR)          │  ← 唯一可写事实源
                 │ nodes / edges / assertions   │
                 └───────┬──────────┬───────────┘
       无损渲染/写回      │          │      增量解析/写回（自动，可见，可撤销）
                 ┌───────▼───┐ ┌────▼───────┐ ┌─▼──────────────┐
                 │  流程图   │ │  步骤列表  │ │ 自然语言描述    │
                 │ (Vue Flow)│ │ (表格/表单)│ │ (test_steps)   │
                 └───────────┘ └────────────┘ └────────────────┘
                                 │
                          compile │ (保存时快照，服务端重编译)
                                 ▼
                 ┌──────────────────────────────┐
                 │ structured-v1 compiled.steps │ + assertions
                 │       → 现有 executor / AssertionEngine
                 └──────────────────────────────┘
```

- **IR 是唯一事实源**；图、列表、NL 都是视图，三者同级。
- **图 ↔ 列表**：同一 IR 的两种渲染，编辑即写 IR，另一视图即时刷新（同一事务内）。
- **NL ↔ IR**：双向自动，规则见 §4.3。自动但不静默：每次同步产生**变更摘要**，可一键撤销。
- `test_steps` 列即 NL 的持久化形态，flow 模式下**恒等于**渲染文本，无例外。

### 3.2 为什么不是"图直接执行"

- 图是作者界面，执行需要确定性指令和参数补全；直接解释图会把 UI 语义带进引擎。
- 编译到 `structured-v1` 可复用现有校验/补参/执行/结果链。
- 编译快照让"当时执行的是什么"可审计（与 case-spec 的 `compiled` 一致）。

### 3.3 执行边界

| 能力 | P1 是否可执行 | 实现方式 |
|---|---|---|
| 线性动作序列 | ✅ | 编译为 structured-v1 步骤 |
| 静态条件（用例参数 / 设备配置） | ✅ | `when`（展开期求值；设备配置经白名单注入，§6.4） |
| 静态 if/else | ✅ | 两条互补守卫链（`x == y` / `not x == y`），汇合点无条件执行 |
| 重复 N 次/间隔 | ✅ | `times` / `interval` |
| 运行期条件（基于上一步结果，如 486/CDR） | P1.3 | `run_when` 运行期守卫（§6.5） |
| 有界循环/重试到成功 | P1.3 | 静态展开 N 份 + `run_when` |
| 并行分支 | ❌（P3） | 设备/UA 生命周期复杂 |

> P1.2 的图编辑器允许画出运行期节点，但激活/执行被阻断直到 P1.3 落地；不做静默降级。

---

## 4. 三视图同级同步（本方案核心）

### 4.1 映射模型

节点是 NL 句子的宿主：每个可执行节点的 `description` 就是它对应的那句 NL。

```json
{
  "id": "talk",
  "type": "action",
  "action": "wait",
  "params": {"duration": 30},
  "description": "双方通话30秒",
  "source": {"origin": "nl", "confidence": 0.95, "rule": "R-DUR-01"},
  "auto_fill": [{"field": "duration", "from": "nl", "rule": "R-DUR-01"}]
}
```

顶层只保存**无法派生**的信息：

```json
{
  "format": "flow-v1",
  "version": 2,
  "snapshot": {
    "imported_from": "text",
    "text": "1. 主叫489999摘机；2. 拨号489995；…",
    "at": "2026-12-01T00:00:00Z"
  },
  "ignored_sentences": [
    {"text": "验证话单正确", "reason": "判据已迁入 assertions: A-CDR-01", "by": "reviewer"}
  ]
}
```

v2 相对 v1 的精简（消除三处冗余，避免互相漂移）：

| v1 字段 | v2 处理 | 理由 |
|---|---|---|
| `sentence_map`（句子→节点） | **派生，不存储**：遍历节点 `source.sentence` 反推；未被引用且不在 `ignored_sentences` 的句子即"未覆盖" | 与 `source_ref` 互为反向映射，存两份必漂移 |
| `source_text` + `test_steps` | `test_steps` 即 NL；首次导入的原文存只读 `snapshot.text`，仅供审计/diff | v1 的"原文保留"例外让 C3 有了后门 |
| `source_ref.sentence` 序号 | 改为按节点在拓扑序中的位置**稳定编号**；重排只改编号不改映射 | 句号在编辑中易变 |

`auto_fill` / `source`：哪些字段是自动补的、依据哪条规则或配置；人工改过的字段 `source.origin` 置为 `manual`，规则不再覆盖。

### 4.2 一致性规则

| # | 规则 | 级别 |
|---|---|---|
| C1 | 图结构合法（唯一 start/可达/end 可达/P1 无环/条件两出口） | 阻断 |
| C2 | `compiled` 快照 digest == 当前 IR 重编译 digest（保存、激活、执行前各校验一次） | 阻断 |
| C3 | `test_steps` == 渲染文本（规范化后逐字一致，**无例外**） | 阻断 |
| C4 | 每条 NL 句子已覆盖、或列入 `ignored_sentences` 且带原因 | 阻断 |
| C5 | 每个可执行节点有 `description` | 阻断 |
| C6 | 句子中的号码/时长与节点参数一致（"通话30秒" vs `wait.duration=30`） | 并入 C8，作为规则 R-DUR-01 / R-NUM-01 |
| C7 | 必填参数齐全（callee、extension、target、command、duration…） | 阻断 |
| C8 | `evidence.required` 非空、每个 required 断言有对应 assertion 节点 | **阻断**（v2 新增，对齐 ADR-004 V11） |
| C9 | 经验规则（基本呼叫完整性、顺序、挂机、验证点） | 警告/建议 |
| C10 | 无 `unmapped` 节点；低置信度映射（<阈值）需人工确认 | 阻断 / 警告 |
| C11 | 节点 id 唯一、步骤 name 唯一、`${var}` 有定义 | 阻断 |
| C12 | 往返幂等：`parse(render(IR))` 的 digest == IR 的语义 digest | 阻断（单测 + 保存时） |

> C3 在 v1 中允许"原文保留"例外；v2 取消。flow 模式下 `test_steps` 由渲染器写入，不再接受外部直接修改（导入见 §7.5）。

### 4.3 同步规则

**图 → 列表 / 列表 → 图（无损，即时）**
1. 两视图读写同一 IR；节点的增删改、连线、顺序调整立即反映到另一视图；
2. 节点拖入画布：在连线中间/末端释放即创建节点并接边（自动补前驱/后继，保持单链结构）；
3. 列表行拖拽排序 = 改边；表格内联编辑 = 改节点 `params`/`description`。

**IR → NL（自动重排，措辞保留）**
1. 节点 `description` 按拓扑序编号输出为 `test_steps`；
2. 节点增删只增删对应句子；重排只改编号，**不重写其他句子的措辞**；
3. 新建节点（拖拽）自动生成规范句式描述，并标 `source.origin=auto`；
4. 条件/循环节点渲染为"如果〈条件〉则执行下一步"/"重复 N 次"。

**NL → IR（自动写回，增量，可见，可撤销）**
1. 用户在 NL 视图编辑并提交（失焦/保存）；
2. **逐句 diff**：未变化的句子保留原节点映射；被删除的句子删除对应节点；新增或改写的句子交给 `step_parser` 解析，**只替换该句对应的节点**；
3. 解析失败的句子生成 `unmapped` 节点（保留原文，画布标红），不丢弃；
4. 规则补全（注册、挂机等）以 `suggest` 形式出现在变更摘要中，不在 NL 同步时静默加入；
5. 变更摘要面板列出：新增/修改/删除节点（含置信度、来源），支持逐条撤销或整体回滚到上一个保存点；
6. 服务端执行 C12 往返校验；失败则拒绝本次同步并提示冲突句。

**为什么自动同步是安全的**：三道护栏——(a) 增量解析，未改动的句子不重新解释；(b) 变更摘要 + 撤销；(c) 激活前的阻断门禁（C2/C3/C4/C8/C10/C12）。同步可以自动，**激活永远需要人工评审**。

**规范句式集**：渲染器只用 `step_parser` 能 100% 还原的句式（附录 B）。用户自定义措辞若解析结果与节点动作/参数不一致（如把"通话30秒"改成"聊一会"），该句标警告并提供"规范化"一键修复；不一致句在 C12 下阻断激活，但不阻断编辑。

### 4.4 自动补全与经验规则

| 级别 | 含义 | 例子 |
|---|---|---|
| `auto` | 可从用例字段/设备配置**确定性推导**，可复算，不改变语义 | registrar/设备从设备配置补；`from_ua`/`ua_id` 默认主被叫；超时/重试从用例字段补 |
| `suggest` | 一键建议，需用户点击 | "检测到 call 但缺少 hangup，补一个？"；"文本 30 秒与参数 5 秒不一致，同步为 30？" |
| `manual` | 必须人工确认 | 号码变更、条件分支、**任何节点的增删**、低置信度映射 |

规则包（可版本化 JSON，`app/services/flow_rules/`；规则可开关、带版本号；冲突优先级 `manual > suggest > auto`，同级别按 `priority` 裁决）：

```json
{
  "id": "R-BASIC-01",
  "scope": {"module": "基本呼叫", "protocol": "SIP"},
  "detect": "flow has call but no hangup",
  "suggest": "add hangup for caller and callee",
  "level": "suggest",
  "confidence": 0.9,
  "source": "经验库 EXP-xxxx / 既有用例统计"
}
```

首批规则（P1）：基本呼叫完整性；号码一致性；时长一致性；中继/字冠；挂机/应答/断言缺失；低置信度映射；设备能力（DTMF、PRI/SIP 适用性）。

**规则与置信度校准**：附录 B 的置信度在 v1 中是人为常量。P1.0 需用 60 条 ACTIVE 文本用例 + 58 条 REVIEW 用例人工标注动作与参数，作为黄金集，统计每条解析规则的准确率后再定阈值；校准前阈值不生效（C10 只看 `unmapped`）。

### 4.5 人工审核流程

```
草稿（三视图可自由编辑，自动同步）
  → 一致性检查（阻断项清零）
  → 提交评审 → 评审人逐条看 三视图 diff 与变更摘要
  → 通过 → 已激活 → 可执行
```

- 评审状态复用 `test_cases.spec_review_status` 列（`ai_draft/confirmed/approved/invalid`）与既有 `case_spec_activation_blocked` 门禁（`case_crud.py:238`），**不另建 JSON 内嵌的 review 状态**，避免两套审批语义。
- 评审记录（评审人、时间、备注、逐节点评论、版本）存 `flow.review_log`（只追加的日志，不是状态源）。
- 含运行期节点的流程允许保存草稿与评审，阻断激活。
- 评审页三栏：NL | 步骤列表 | 图；点击任一视图元素三栏联动高亮。
- 通过后锁定流程，仅允许新建版本。

---

## 5. 图编辑器设计

### 5.1 交互布局

```
┌──────────────────────────────────────────────────────────────┐
│ 工具栏：校验 | 干跑 | 保存 | 自动布局 | 版本diff | 撤销/重做      │
├──────────┬──────────────────────────────────┬────────────────┤
│ 节点面板 │          画布（Vue Flow）         │ 属性/校验面板    │
│ 呼叫/媒体│  [开始]→[注册]→[拨号]→[应答]→…    │ 动作 schema      │
│ Web/SSH  │        ↘ [条件] → [失败分支]      │ 自动补全来源     │
│ 断言/流程│                                  │ 变更摘要(可撤销) │
├──────────┴──────────────────────────────────┴────────────────┤
│ 底部：NL 描述 | 结构化步骤列表（与画布联动，可切换主视图）        │
└──────────────────────────────────────────────────────────────┘
```

- **三视图联动**：点节点 → NL 句/步骤行高亮；点句子 → 节点高亮；编辑任一视图都走同一 IR 并同步另外两个。
- **拖拽新建**（P1.2）：从节点面板拖入画布创建节点；在连线上释放即插入；从节点端口拖出即连线；框选多节点可整体移动/删除（删除为 `manual` 级，需确认）。
- **模式**：`图编辑`（默认）/ `列表编辑`（键盘友好）/ `NL 编辑`。三个模式都是完整的编辑模式，只是主视图不同。
- **只读模式**：评审中的版本；`case-spec-v2` 显示编译步骤图（可通过改槽位编辑，见 §7.4）。

### 5.2 节点与边（P1）

| type | 用途 | 关键字段 |
|---|---|---|
| `start` / `end` | 入口/出口 | — |
| `action` | 显式动作 | `action` 白名单、`params`、`description` |
| `condition` | 静态条件（用例参数/设备配置，展开期 `when`）；运行期条件标 P1.3 | `expr`、两条出边 `true/false`、`scope: static \| runtime` |
| `assertion` | 类型化判据节点，编译进 `assertions` | `assertion`（类型同 case-spec：sip_sequence / response_code / cdr / phone_status / …）、`required: true/false` |
| `loop`（P1.3） | 有界循环 | `max_iterations`、`until` |
| `note` | 便签 | `text` |
| `unmapped` | NL 未能映射的句子 | `text`、`suggestion`、红色 |

边：`source/target/sourceHandle`；条件边带 `true/false`；可选 `label`。
**节点 id 稳定**（用于结果映射/评审 diff），改名不改 id。

> v1 的 `checkpoint` 节点（"只展示，不新增断言引擎"）在 v2 中替换为 `assertion` 节点：判据必须有类型、有证据，不能只是图上的提示。

### 5.3 保存前校验

1. 结构：唯一 start、可达、end 可达、P1 无环、条件两出口；
2. 动作：白名单、必填参数、类型/范围、`${var}` 定义；
3. 编译：`validate_steps_structured` + 断言类型合法性（复用 V11）；
4. 一致性：C3/C4/C12；
5. 经验：C9 规则；
6. 预览：`build_step_params` dry-run → 警告不阻断；
7. 结果：问题列表按 阻断/警告/建议 分组，点击定位到节点与句子。

### 5.4 评审模式

- 版本对比：当前 vs 上次保存（节点增删改、参数变化、句子变化）；
- 逐节点评论（存 `review_log`）；
- 审批人签名/备注；通过后锁定流程。

### 5.5 失败定位与回放（不改执行语义）

**以步骤 `name` 为键，不以 index 为键。** 原因：执行序列不等于 `compiled.steps` 序列——

| 现象 | 位置 | 后果 |
|---|---|---|
| 缺参步骤被丢弃 | `step_resolver.py:882-889` | 执行序列比编译序列短 |
| `times>1` 展开多份并插入 interval wait | `step_flow.py:487-495` | 执行序列比编译序列长，且多出无节点的 wait 步骤 |
| `when=False` 展开期跳过 | `step_flow.py:463-466` | 执行序列缺步骤 |

映射约定：
- 编译步骤 `name` == 节点 id（编译器保证）；
- 展开后的步骤名 `{name}_k` 归到节点 `{name}`；`{name}_interval_k` 归到同一节点并标记为间隔；
- `compiled.step_map` 存 `{step_name: node_id}`（不在 structured 步骤里加字段，避免触发未知字段校验 `step_flow.py:104-106`）；
- 执行结果按 `TestResult.step_name` 反查节点（`test_result.py:41`）；
- 被丢弃/跳过的条目同样携带 `name`（§6.2 第 8 项），在图上显示为黄色节点并带原因；
- 回放高亮按结果时间顺序逐节点点亮；失败节点红色，显示 NL 句子、参数、错误、证据。

---

## 6. 编译与执行适配

### 6.1 flow-v1 → structured-v1 + assertions

- 拓扑排序（P1 无环）；
- `action` 节点 → `{name: node.id, description, action, params}`；
- `condition`（静态）→ 后续分支节点的 `when`；if/else 编译为两条互补守卫链，汇合点无条件；
  - 注意：变量未定义时 `not x == y` 求值为 True（`step_flow.py:283-284`），即"条件变量缺失走 else 分支"。需补单测并在属性面板提示"请用 `exists x` 显式守卫"；
- `assertion` 节点 → 顶层 `assertions[]` 与 `evidence.required`（类型化，复用 case-spec 的断言 DSL）；
- 写入 `compiled.steps` + `compiled.step_map` + `compiled.assertions` 快照；`test_steps` 写渲染文本；
- 编译必须在**服务端**重做，导入的快照不可信。

### 6.2 P1 需要的引擎/旁路改动（v2 如实列出）

v1 称"P1 零引擎改动"，核对后不成立。以下 9 处均为接线级改动，不改变执行语义：

| # | 位置 | 改动 | 性质 |
|---|---|---|---|
| 1 | `step_resolver.resolve_steps_reported` | 新增 `flow-v1` 分支：读 `compiled.steps`，走 `_expand_structured` | 必需 |
| 2 | `step_resolver._expand_structured` | 把设备配置的**非凭据键**注入展开期 variables（§6.4） | 必需 |
| 3 | `capacity_guard.is_capacity_case` | flow-v1 的处理与 case-spec 对齐：由 `category` 决定；P1 图中禁止 `capacity/sipp` 节点 | 必需 |
| 4 | `verification.py:210` | 识别 flow-v1 的 `compiled.steps`，否则 verify 上下文收集不到已声明动作 | 必需 |
| 5 | `case_crud` | 激活门禁 + `steps_structured` 覆盖保护（对齐 `case_crud.py:213-217` 对 spec 的保护） | 必需 |
| 6 | `case_number_healing._TEXT_FIELDS` | flow 用例需同步替换 `nodes[].params` 中的号码并重渲染 `test_steps` | 必需 |
| 7 | `executor.py`（`assertions_to_verify_method` 与 AssertionEngine 调用处，约 1772/1830 行） | flow-v1 的 `compiled.assertions` 按 case-spec 同构路径执行并落 `result_evidence` | 必需 |
| 8 | `step_resolver._enrich_expanded` / `executor` dropped 条目 | 被丢弃/跳过的步骤携带 `name` | 必需（失败定位依赖） |
| 9 | `step_flow._VALID_STEP_KEYS` + `executor._run_step` | `run_when` 运行期守卫 | P1.3 |

### 6.3 复杂流程形态

| 形态 | P1 可执行？ | 方案 |
|---|---|---|
| 可选步骤（满足条件才做） | ✅ | `when` |
| 重试 N 次 | ✅ | `times` + `interval` |
| 静态 if/else | ✅ | 互补守卫链 |
| "若 486 则走失败分支，否则正常" | P1.3 | `run_when`；编写期已知的预期失败可用 `expect_status/expect_busy` 直接表达 |
| "轮询 CDR 直到出现/超时" | P1.3 | 静态展开 + `run_when` |
| 并行分支 | ❌ | P3 |

> 测试用例的预期结果在编写时已知，真正需要运行期分支的用例比生产工作流少得多。P1.0 需先统计 ACTIVE 用例中确需运行期分支的数量，再决定 P1.3 的优先级。

### 6.4 设备配置注入（采纳"注入"方案）

**结论：注入，而不是把静态条件限定为用例参数。** 理由："FXS 话机才执行摘机""中继场景才加字冠"这类设备自适应流程正是图的主要用途；不注入则图表达不了。

现状：`_expand_structured` 只注入 `caller/callee/parameters` 与 `params.*` 捕获（`step_resolver.py:796-800`），`device_config` 在展开**之后**才用于补参，`when` 看不到设备。

注入规则：

1. 注入点在**展开期**（`_expand_structured` 与 flow 分支），structured-v1 与 flow-v1 同时受益；**不进入编译快照**——快照必须与设备无关，case-spec 模板编译不注入；
2. 命名空间 `device.*`：`when: "device.device_type == 'FXS'"`，避免与用例参数重名，条件自解释；
3. **白名单键**：只注入 `step_flow.DEVICE_VAR_ALLOWLIST` 列出的非凭据键（设备型号、类型、板卡能力等）。`registrar`、`password`、`ua_id` 等凭据/标识键**禁止注入**——variables 会参与 `${var}` 替换并写入日志（`executor.py:1058` 打印 capture 值），注入凭据会泄露到步骤文本与报告；
4. 未定义键按现有语义求值为 False（`evaluate_when` 的保守约定）；属性面板对未白名单的 `device.*` 引用给阻断提示；
5. 补单测：白名单外的键不可引用；快照中不含 `device.*` 值。

### 6.5 运行期守卫 `run_when`（P1.3，替代 PC 解释器）

- 新增步骤字段 `run_when`（与 `when` 同语法）；`_VALID_STEP_KEYS` 放行；
- `executor._run_step` 入口：若步骤带 `run_when` 且 `evaluate_when(run_when, state.variables)` 为 False → 记一条 SKIPPED 结果（原因"运行期条件不满足"）并跳过；执行期变量与 `${var}` 替换已存在（`executor.py:1002-1058`）；
- 有界循环：`loop` 节点编译时按 `max_iterations` 静态展开 N 份，第 k 份带 `run_when: "attempt < k"` 及 `run_when: "not done"`，由循环体动作 `capture` 写入 `attempt`/`done`；
- 特性开关：`IPPBX_FLOW_RUN_WHEN`；关闭时含 `run_when` 的步骤拒绝激活；
- 代价：步骤数随 N 线性膨胀；未执行的迭代在报告中显示为 SKIPPED（审计上更诚实）；
- 规模：约 30-50 LOC + 单测 + 真机回归；仍为线性执行，不引入跳转。

### 6.6 文本投影

- 由节点 `description` 生成编号文本；条件/循环生成"如果…则…"/"重复 N 次"；
- `test_steps` 在 flow 模式下由渲染器写入，恒等于渲染文本（C3）；
- 导入/导出/报告见 §7.5。

---

## 7. 数据模型与 API

### 7.1 `flow-v1` Schema（存 `test_cases.steps`，不加列）

```json
{
  "format": "flow-v1",
  "version": 2,
  "snapshot": {"imported_from": "text", "text": "1. 主叫489999摘机；…", "at": "2026-12-01T00:00:00Z"},
  "ignored_sentences": [],
  "nodes": [
    {"id": "start", "type": "start", "position": {"x": 0, "y": 0}},
    {"id": "reg_caller", "type": "action", "action": "register", "params": {"extension": "489999"},
     "description": "注册489999",
     "source": {"origin": "auto", "confidence": 0.9, "rule": "R-REG-01"},
     "auto_fill": [{"field": "extension", "from": "case", "rule": "R-NUM-01"}]},
    {"id": "off_hook", "type": "action", "action": "off_hook", "params": {"from_ua": "489999"},
     "description": "主叫489999摘机", "source": {"origin": "nl", "confidence": 0.98}},
    {"id": "dial", "type": "action", "action": "call", "params": {"callee": "489995"},
     "description": "拨号489995", "source": {"origin": "nl", "confidence": 0.98}},
    {"id": "ring", "type": "action", "action": "wait", "params": {"duration": 1},
     "description": "等待1秒", "source": {"origin": "auto", "confidence": 0.8}},
    {"id": "answer", "type": "action", "action": "answer", "params": {"ua_id": "489995"},
     "description": "被叫489995应答", "source": {"origin": "nl", "confidence": 0.95}},
    {"id": "talk", "type": "action", "action": "wait", "params": {"duration": 30},
     "description": "双方通话30秒", "source": {"origin": "nl", "confidence": 0.95}},
    {"id": "hup_caller", "type": "action", "action": "hangup", "params": {"ua_id": "489999"},
     "description": "主叫489999挂机", "source": {"origin": "nl", "confidence": 0.9}},
    {"id": "hup_callee", "type": "action", "action": "hangup", "params": {"ua_id": "489995"},
     "description": "被叫489995挂机", "source": {"origin": "auto", "confidence": 0.7}},
    {"id": "a_cdr", "type": "assertion", "assertion": {"type": "cdr", "required": true,
      "expected": {"caller": "489999", "callee": "489995", "min_duration": 25}},
     "description": "话单显示主被叫通话不少于25秒", "source": {"origin": "manual"}},
    {"id": "end", "type": "end", "position": {"x": 0, "y": 800}}
  ],
  "edges": [
    {"id": "e1", "source": "start", "target": "reg_caller"},
    {"id": "e2", "source": "reg_caller", "target": "off_hook"}
  ],
  "compiled": {
    "format": "structured-v1",
    "compiled_at": "2026-12-01T00:00:00Z",
    "ir_digest": "sha256:…",
    "steps": [{"name": "reg_caller", "description": "注册489999", "action": "register", "params": {"extension": "489999"}}],
    "step_map": {"reg_caller": "reg_caller", "off_hook": "off_hook"},
    "assertions": [{"id": "a_cdr", "type": "cdr", "required": true, "expected": {}}],
    "evidence": {"required": ["a_cdr"]}
  },
  "review_log": [{"action": "submitted", "by": "reviewer", "at": "2026-12-01T02:00:00Z", "version": 1, "note": ""}]
}
```

- `position` 是视图状态，可由"自动布局"重算，不参与 `ir_digest`；
- `review_log` 只追加；评审**状态**在 `test_cases.spec_review_status` 列；
- `ir_digest` 覆盖 nodes（不含 position）/edges/assertions，C2 与 C12 用它比对。

### 7.2 解析优先级

`case-spec-v2` > `flow-v1` > `structured-v1` > 文本 > 旧 JSON（容量守卫不变）。

### 7.3 API

| 方法/路径 | 语义 |
|---|---|
| `GET /case/{id}/flow` | 读 flow + 编译快照 + 一致性问题 + 派生的句子覆盖 |
| `PUT /case/{id}/flow` | 校验 + 编译 + 落库（草稿）；服务端重算 `test_steps` 与 `ir_digest` |
| `POST /case/{id}/flow/derive` | case-spec-v2 → 可编辑 flow-v1（§7.4）：继承断言/证据，进入 `ai_draft`；非 spec/已是 flow/容量模板返回 409 |
| `POST /case/{id}/flow/validate` | 纯校验（结构/编译/一致性/规则） |
| `POST /case/{id}/flow/preview` | 干跑（`build_step_params`，不触设备） |
| `POST /case/{id}/flow/sync-text` | NL 编辑后的增量同步：输入新旧文本，返回变更摘要与新 IR（不落库） |
| `POST /case/{id}/flow/apply-sync` | 确认应用同步结果（落库）；支持 `base_digest` 乐观锁 |
| `POST /case/{id}/flow/revert` | 回滚到指定保存点 |
| `POST /case/{id}/flow/review` | 提交/通过/驳回（写 `spec_review_status` 与 `review_log`） |
| `POST /case/{id}/flow/render` | IR → 文本（前端本地也做，服务端为准） |

现有 `/case/update` 保持兼容：对 flow 用例，若请求携带 `test_steps` 且不等于当前渲染文本，按 NL 编辑处理（走 `sync-text` 语义），不得直接覆盖；携带 `steps_structured` 返回 409（对齐 spec 的保护）。

### 7.4 迁移与 case-spec 的关系

| 存量 | 处理 | 与 ADR-004 的关系 |
|---|---|---|
| 22 条 `case-spec-v2` | 图作为其编辑/评审视图：节点 = `compiled.steps`；改节点参数 = 改槽位，模板步骤本身不可改。NL 中改动槽位绑定的值 → 改槽位；改动模板结构 → 提示"从模板派生为 flow-v1"（继承 assertions），人工确认后转换 | 保持模板确定性（ADR-004 §2.3） |
| 49 条 `structured-v1` | 自动生成线性 flow（无损，全部标 `origin=auto`），**必须补 assertions 才能再次激活**；匹配到模板的仍优先转 case-spec | 与 ADR-004 §9 L1"优先转 case-spec"一致：flow 是其可编辑中间态 |
| 60 条 ACTIVE 文本 + 58 条 REVIEW | 按需"导入为图"（NL → IR 同步），优先于 DEPRECATED | 假绿风险主体 |
| 343 条 DEPRECATED | 不动 | — |

> 49 条 structured-v1 当前为 ACTIVE 且 `spec_review_status` 为空，未经审批即激活。迁移时统一进入 `ai_draft`，评审通过后再激活。

**「从模板派生」落地口径（2026-12-02）**：`POST /case/{id}/flow/derive` + 流程页只读横幅按钮。
派生规则：节点 = `compiled.steps`、断言节点 = `spec.assertions`；`evidence.required/optional`
原样继承（optional 不升级为 required）；`derived_from` 记录 `scenario_id/version/template_digest`，
`scenario_id` 列保留作溯源；`steps` 切换为 `flow-v1` 后进入 `ai_draft`/评审中，激活仍需人工审批。
容量/压测模板（`category=capacity`）拒绝派生（P1 图不承载 capacity/sipp 动作）。

### 7.5 导入导出同步适配（v2 新增）

v1 称"导入/导出/Excel 继续读 `test_steps`，零兼容问题"，核对不成立：`testcase_io.py:86` 的默认 32 列不含 `steps`，flow 用例导出再导入会退化为纯文本用例。规则：

1. **导出**：扩展列新增"flow JSON"列（完整 IR，不含 position），受现有 `include_spec` 开关控制（语义为"包含结构化扩展列"，参数名保持兼容）；默认模板仍写渲染文本到"测试步骤"列，导出 flow 用例且未开 `include_spec` 时在响应中给出**降级警告**；
2. **导入**：
   - 含 flow JSON 列 → 写入 IR，**服务端重编译**（忽略导入的 `compiled`），重算 `test_steps`，评审状态置 `ai_draft`；
   - 只含文本列、目标用例是 flow → 不直接覆盖，按 NL 编辑走 `sync-text`，由用户确认变更摘要；
   - 新建用例含文本且勾选"导入为图" → 走 NL → IR 同步；
3. **Excel/JSON/PDF 报告**：继续读 `test_steps`（= 渲染文本），零改动；
4. **号码修正**（`case_number_healing`）：flow 用例替换 `nodes[].params` 后重渲染 `test_steps`，保持 C3；
5. 往返测试：flow 用例 导出 → 导入 → 导出，`ir_digest` 不变。

---

## 8. 分阶段计划与工作量

### 8.1 阶段

| 阶段 | 内容 | 交付 |
|---|---|---|
| **P1.0**（1-1.5 周） | `flow-v1` schema、图校验、编译（steps + assertions）、文本投影与解析器、往返幂等黄金测试、一致性问题模型、设备配置注入、规则黄金集标注 | 后端纯模块，无 UI |
| **P1.1**（2-3 周） | 结构化列表编辑器、NL 增量同步与变更摘要、只读图、失败定位映射、导入导出扩展列、49 条 structured 导入 | 可用：列表 + NL（双向）+ 只读图 |
| **P1.2**（2.5-3.5 周） | Vue Flow 图编辑（拖拽新建/连线/插入）、属性面板、校验面板、评审/版本 diff、回放高亮、三视图联动 | 复杂流程可编辑/评审/定位 |
| **P1.3**（按需，约 1 周） | `run_when` 运行期守卫 + 循环静态展开 | 运行期条件可执行 |
| **P1.4**（可选） | 子流程/模板/并行 | 复用与规模化 |

**P1.0 前置**：Vue Flow 尚未安装（`web/package.json` 无任何图编辑库）；受控环境需走离线包流程，先完成依赖入库与许可证核对（MIT）。

### 8.2 估算（1 名熟悉仓库的全栈，含测试/文档）

| 工作项 | 人日 |
|---|---|
| IR/校验/编译/文本投影与解析/一致性/往返测试 | 9-12 |
| 后端 API/存储/预览/同步/撤销/导入导出 | 8-11 |
| 结构化列表编辑器 | 5-7 |
| 图编辑器（Vue Flow 拖拽/属性/校验/布局） | 12-16 |
| 评审/版本/回放高亮/失败定位 | 5-7 |
| 经验规则引擎 + 黄金集标注与校准 | 6-8 |
| 测试（单测/golden/E2E 真机/回归） | 9-12 |
| 文档/迁移/依赖入库/培训 | 3-5 |
| **P1.0-P1.2 合计** | **57-78 人日**（单人 11-16 周；Agent 并行 5-8 周） |
| P1.3 运行期守卫 | +4-6 人日 |

> 相对 v1（46-64 人日）增加的部分来自：三视图双向同步、断言节点接线、导入导出适配、规则校准。最易低估：三视图联动 UI、规则校准、§6.2 的旁路适配。

### 8.3 验收标准

1. TC-SCN-001 三视图一致；图执行结果与 spec 版一致（真机 1 次）；
2. 拖拽新建一条 5 节点流程，NL 与列表即时同步；在 NL 中改一句，仅对应节点变化，变更摘要可撤销；
3. 文本用例导入为图后，未识别句子以 `unmapped` 节点呈现，修正后执行 unknown/SKIPPED=0；
4. 保存/激活前阻断项清零；无 required 证据的 flow 用例不能激活；执行后 `result_evidence` 有记录，证据不足判 INCONCLUSIVE；
5. 执行失败能在图中定位到节点（含 `times>1` 与缺参被丢弃的情形），并显示 NL 句子/参数/错误/证据；
6. flow 用例导出 → 导入 → 导出，`ir_digest` 不变；仅文本导入不覆盖 flow 用例；
7. 461 条文本 + 22 条 spec 零回归；49 条 structured 可编辑并进入评审；
8. `atip check / front all / unit` 全绿。

---

## 9. 风险与对策

| 风险 | 影响 | 对策 |
|---|---|---|
| NL 自动同步误映射 | 用户改一句话，图被改错 | 增量解析只动变化的句子；变更摘要 + 撤销；往返幂等校验；激活前人工评审 |
| 三视图漂移 | 用户改了一处以为生效 | SSOT=IR；`test_steps` 恒等渲染文本；C2/C3/C12 阻断；执行用快照 |
| 判据缺失导致假绿 | 流程全过但无证据 | `assertion` 节点 + `evidence.required` 阻断激活；复用 AssertionEngine |
| 设备配置注入泄露凭据 | 密码进入步骤文本/报告 | 白名单非凭据键；单测守护；快照不注入 |
| 图可读性 | 复杂图比文本更难懂 | 自动布局/分组/折叠/便签/子流程；列表视图兜底 |
| 运行期分支范围膨胀 | P1 被拖长 | 先统计真实需求；`run_when` 而非解释器；feature flag |
| 评审成本 | 每改一步都要审 | 编辑自动同步不打断；只在**激活**时评审；低风险自动/建议 |
| 四轨认知负担 | 用户不知道用哪种 | UI 模式徽标 + 选择指引；新建用例默认引导用图 |
| 导出降级 | flow 用例变文本用例 | 扩展列 + 降级警告 + 文本导入不覆盖 flow |
| 设备副作用 | 循环/重试重复呼叫 | 有界循环；节点边界取消；先无状态节点试点 |
| 受控环境依赖 | Vue Flow 无法安装 | P1.0 前置完成离线入库 |

---

## 10. 待决事项

v1 §10 的 11 个问题在 v2 中已给出结论（§4.3、§6.4、§6.5、§7.4、§7.5）。剩余需技术负责人拍板：

1. **P1.3 是否并入 P1 首期**：取决于 P1.0 的需求统计（ACTIVE 用例中确需运行期分支的数量）；
2. **49 条 structured-v1 的审批**：迁移后统一进入 `ai_draft`，期间是否暂停其执行；
3. **Vue Flow 版本锁定**与离线包入库责任人；
4. **经验规则黄金集**的标注责任人（60 ACTIVE + 58 REVIEW 文本用例）。

---

## 附录 A：动作 → 参数 schema（P1 属性面板）

| action | 关键参数 | 自动补全/提示 |
|---|---|---|
| `register` | `extension` | 密码/registrar 按设备配置；被叫角色注册到对端 |
| `call` | `callee`/`to_uri`、`from_ua` | 缺被叫阻断；主叫默认用例主叫 |
| `off_hook` | `from_ua` | 默认主叫 |
| `answer`/`hangup` | `ua_id` | 默认主叫；应答需显式被叫 |
| `dtmf` | `digits`、`ua_id` | `*#` 串；设备不支持时警告 |
| `wait` | `duration` | 通话时长；与 NL 一致性检查 |
| `hold`/`unhold` | `ua_id` | — |
| `feature_code` | `code`/`feature_code` | 兼容旧码表 |
| `forward`/`cancel_forward` | `target`、`ua_id` | 前转目标必填 |
| `transfer` | `target`、`ua_id` | — |
| `web_sub` | `sub_action`、`page_name`/`method`/`params` | 子动作下拉；URL/设备自动补 |
| `ssh` | `command`、`host` | 只读命令白名单；设备自动补 |
| `expect_*` | `expected_status`/`expected_end_reason` | 异常分支节点 |
| `capacity`/`sipp` | — | **P1 禁止入图**（阻断），容量用例走 case-spec 的 capacity 模板 |

## 附录 B：NL ↔ 节点规范句式

渲染器只使用下表句式；"置信度"列在黄金集校准前仅为初值（见 §4.4）。

| 规范句式 | 动作 | 参数提取 | 初始置信度 |
|---|---|---|---|
| 主叫 X 摘机 | `off_hook` | `from_ua=X` | 0.98 |
| 拨号/呼叫 X | `call` | `callee=X` | 0.98 |
| 被叫振铃后应答 | `wait(1)` + `answer` | `ua_id=被叫` | 0.85（组合句） |
| 双方通话 N 秒 | `wait` | `duration=N` | 0.95 |
| 主叫挂机 / 被叫挂机 | `hangup` | `ua_id=主叫/被叫` | 0.95 |
| 注册 X | `register` | `extension=X` | 0.9 |
| 发送 DTMF *# | `dtmf` | `digits` | 0.9 |
| 如果〈静态条件〉则… | `condition` | `scope=static` | — |
| 如果收到 486… | `condition` | `scope=runtime`（P1.3） | 0.7 |
| 重试 N 次 | `times` | `times=N` | 0.8 |
| （无法识别） | `unmapped` | 保留原文 | 0 |

## 附录 C：经验规则示例

```json
[
  {"id": "R-REG-01", "level": "suggest", "detect": "call node exists but caller not registered",
   "fix": "add register(caller)", "source": "基本呼叫场景模板"},
  {"id": "R-HUP-01", "level": "suggest", "detect": "call node has no hangup on any leg",
   "fix": "add hangup(caller/callee)", "source": "经验库"},
  {"id": "R-DUR-01", "level": "suggest", "detect": "NL '通话 N 秒' != wait.duration",
   "fix": "set wait.duration=N", "source": "2026-12-01 TC-SCN-001 问题复盘"},
  {"id": "R-NUM-01", "level": "auto", "detect": "register.extension empty",
   "fix": "use case caller/callee", "source": "设备/用例字段"},
  {"id": "R-TRUNK-01", "level": "manual", "detect": "trunk outbound without prefix",
   "fix": "prompt prefix selection", "source": "路由/字冠经验"}
]
```

## 附录 D：TC-SCN-001 三视图示例

**NL（`test_steps`）**
```
1. 注册489999；
2. 注册489995；
3. 主叫489999摘机；
4. 拨号489995；
5. 等待1秒；
6. 被叫489995应答；
7. 双方通话30秒；
8. 主叫489999挂机；
9. 被叫489995挂机；
10. 话单显示主被叫通话不少于25秒。
```

**步骤（编译快照）**
```
register(489999) → register(489995) → off_hook(489999) → call(489995)
→ wait(1) → answer(489995) → wait(30) → hangup(489999) → hangup(489995)
+ assertion a_cdr(cdr, required)
```

**图**
```
[开始] → [注册主叫] → [注册被叫] → [主叫摘机] → [拨号] → [等待振铃]
      → [被叫应答] → [通话30秒] → [主叫挂机] → [被叫挂机] → [断言:话单] → [结束]
```

- 原文 5 句；导入时自动补全 4 个节点（注册主/被叫、等待振铃、被叫挂机），全部标 `origin=auto` 与来源规则；
- 断言节点来自经验规则 R-ASSERT-01（"呼叫类流程必须有 required 判据"），级别 `suggest`，用户确认后加入；
- 每个自动补全节点在图上标"自动补全（来源）"，评审可改/删。

## 附录 E：参考

- SIPp 场景：<https://sipp.readthedocs.io/en/latest/scenarios/ownscenarios.html>
- Asterisk ARI：<https://docs.asterisk.org/Configuration/Interfaces/Asterisk-REST-Interface-ARI/>
- FreeSWITCH ESL：<https://developer.signalwire.com/freeswitch/FreeSWITCH-Explained/Modules/mod_event_socket_1048924/>
- Kamailio 路由：<https://www.kamailio.org/wikidocs/>
- OpenSIPS 路由：<https://opensips.org/Documentation/>
- jambonz verbs：<https://docs.jambonz.org/verbs/verbs/overview> ｜ <https://github.com/jambonz/verb-specifications>
- Fonoster：<https://github.com/fonoster/fonoster>
- Twilio Studio：<https://www.twilio.com/en-us/serverless/studio>
- SignalWire Call Flow Builder：<https://signalwire.com/blog/call-flow-builder-beta-a-low-code-application-builder>
- Voximplant 可视化场景（测试模式高亮）：<https://naz.wtf/case-studies/voximplant>
- Node-RED / n8n / bpmn-js / GraphWalker / XState / Vue Flow（见 §2.2-2.3）

---

## 11. v1 → v2 修订记录

| # | v1 | v2 | 依据 |
|---|---|---|---|
| 1 | NL 只读/提议，不自动双向同步 | 三视图同级，任一编辑后自动同步；增量解析 + 变更摘要 + 撤销 | 用户决定 |
| 2 | 图主要用于编辑既有流程 | 拖拽新建与编辑为第一入口 | 用户决定 |
| 3 | `checkpoint` 只展示，不新增断言引擎 | `assertion` 节点 + `evidence.required` 阻断激活 | ADR-004"无证据不通过" |
| 4 | 22 条 spec 只读、不参与 flow 编辑 | 图作为 case-spec 的编辑视图（改槽位）；结构改动走"从模板派生" | ADR-004 §9 L1 与本方案 §7.4 原先冲突 |
| 5 | 导入导出"零兼容问题" | 扩展列 + 服务端重编译 + 降级警告 + 文本导入不覆盖 | `testcase_io.py:86` 默认列不含 steps |
| 6 | `step_map` 按步骤 index | 按步骤 `name` | `step_resolver.py:882-889`、`step_flow.py:463-495` |
| 7 | 静态条件"基于设备配置" | 展开期白名单注入 `device.*` | `step_resolver.py:796-800` 现状不注入 |
| 8 | "P1 零引擎改动" | 如实列出 9 处接线级改动 | §6.2 |
| 9 | P1.3 需 300-500 LOC 解释器 | `run_when` 运行期守卫，约 30-50 LOC | 执行期变量已存在 `executor.py:1002-1058` |
| 10 | `sentence_map`、`source_text`、C3"原文保留"例外 | 派生/只读快照/取消例外；新增 C12 往返幂等 | 消除三处冗余 |
| 11 | review 状态存 JSON | 复用 `spec_review_status` + `review_log` | 避免两套审批语义 |
| 12 | `capacity/sipp` 不建议入图 | P1 禁止（阻断） | `capacity_guard.py` 仅豁免 case-spec |
| 13 | 估算 46-64 人日 | 57-78 人日 | 范围增加 |
| 14 | 迁移不区分状态 | 优先 ACTIVE 60 文本 + 49 structured；不动 DEPRECATED | §1.1 |
