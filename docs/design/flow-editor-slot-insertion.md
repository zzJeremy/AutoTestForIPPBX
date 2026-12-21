# flow-v1 编辑器借鉴 q-pbx 的 slot 插入交互（增量设计）

> 状态：实施中（2026-12-07）
> 相关：`flowchart-steps-design.md`（flow-v1 方案）、`flow-v1-implementation.md`（已落地实现）、`case-authoring-v3.md`（单一事实源）
> 参考对象：https://github.com/qfiber/q-pbx —— **AGPL v3，只借鉴交互思路，不复制任何代码/文案/样式**

## 1. 背景与边界

q-pbx 的“拖拽搭呼叫流程”不是节点画布，而是**服务端渲染的缩进树 + slot 投放点 + 少量原生 HTML5 拖拽**：

- 数据层是纯函数投影，流程不单独落库；
- 每个可插入位置是一个 slot，slot 用 ref 字符串寻址；
- 拖拽只传 `{slot, dest}`，写入走与表单页相同的领域函数；
- 另有点击“先选动作、再点 slot”的两步兜底，触屏/键盘可用；
- 面板可搜索，空 slot 显示“Drop here”。

本项目**已经落地** flow-v1 图编辑器（`CaseFlowEditor.vue` + `web/src/components/flow/*`），因此本设计**不新建 StepBuilder、不替换 Vue Flow、不改 flow-v1 IR/后端契约**，只把 q-pbx 中仍然缺失且高价值的交互补进来。

### 1.1 现状核对

| q-pbx 思路 | 本项目现状 | 结论 |
|---|---|---|
| 缩进树 + slot 投放点 | 图视图（Vue Flow）+ 列表视图 + NL 视图已存在 | 保留三视图；只补列表行间 slot |
| slot ref 字符串寻址 | flow-v1 用节点 id + 边，后端 `validate_steps_structured`/`flow_graph` 校验 | **不引入 ref 双寻址**，沿用节点 id/边 |
| 拖拽到 slot | 调色板可拖到画布任意位置；列表只能“追加到末尾 + 上移/下移” | **补列表行间拖放插入** |
| 两步点击兜底 | 调色板点击只会追加到末尾 | **补“点 slot 激活 → 点动作插入”** |
| 可搜索调色板 | 只有分组折叠，无搜索 | **补搜索框** |
| 只读投影 | 列表/NL 已是 IR 的投影 | 已具备，不重复做 |
| 每次 drop 全量重取 | 前端本地 IR + 显式保存，无逐次网络请求 | 不照搬其重渲染模式 |

### 1.2 为什么不做“新 StepBuilder”

- `TestCaseList.vue` 的 textarea 是**旧 text/structured 用例**的编辑入口；flow-v1 用例的编辑入口是 `/cases/:id/flow`（`CaseFlowEditor.vue`）。
- 现有编辑器已有调色板、画布拖放、列表内联编辑、断言/条件/循环、校验、预览、保存、撤销/重做、评审、导入导出，重做会丢弃已验收能力。
- 真正缺的是**列表中的“精确插入位置”**与**触屏/键盘友好的插入方式**，而不是再写一套画布。

## 2. 本次目标（P0）

1. **列表行间插入点（slot）**
   - 在列表首行前、每行之间、末行后渲染细条插入点；
   - 支持从调色板拖入插入点，插入到该位置；
   - 空插入点显示“+ 插入步骤”，hover/拖入高亮。
2. **两步点击兜底**
   - 点击插入点激活（蓝色高亮）；
   - 再点击调色板动作/节点，插入到该位置；
   - 未激活插入点时，调色板点击保持原行为：追加到末尾。
3. **调色板搜索**
   - 支持按中文标签、动作名、分组过滤；
   - 搜索结果自动展开匹配分组。
4. **不改变现有行为**
   - 图视图拖放、列表上移/下移/删除、NL 同步、保存/校验/撤销/重做全部保持；
   - 新增操作统一走 `applyLocal`，进入撤销栈。

## 3. 交互设计

### 3.1 插入点位置

列表行来自 `listRows(flow)`（不含 `start`/`end`）：

```
[插入点 index=0]
[第 1 行]
[插入点 index=1]
[第 2 行]
[插入点 index=2]
...
[插入点 index=rows.length]
```

`index` 语义：插入后成为第 `index + 1` 行。

- `index = 0` → 插到 `start` 之后；
- `index = i` → 插到第 `i` 行之后（`i` 从 1 开始）；
- `index = rows.length` → 插到 `end` 之前。

### 3.2 拖放

- 调色板 `dragstart` 写入 `application/flow-node`（现有格式不变）；
- 插入点 `dragover.prevent` 高亮，`drop` 解析 payload 并发出 `insert-at`；
- 插入后选中新节点，滚动到可见位置（列表由浏览器自然滚动，不强制）。

### 3.3 两步点击

- 点击插入点 → `activeInsertIndex = index`，插入点文案变为“已选插入点：点击左侧动作插入”；
- 点击调色板项：
  - `activeInsertIndex != null` → 插入到该位置并清空激活态；
  - 否则 → 追加到末尾（保持旧行为）。
- 切换 Tab、重新加载、保存成功后清空激活态，避免“隐形插入点”造成误操作。

### 3.4 调色板搜索

- 顶部 `n-input`，`clearable`，placeholder“搜索动作/节点”；
- 过滤字段：`label`、`action`、`group`，大小写不敏感；
- 无匹配时显示“没有匹配的动作”；
- 搜索时自动展开所有匹配分组。

## 4. 数据与实现

### 4.1 纯函数（`web/src/utils/flow.ts`）

```ts
/** 在列表行之间插入节点：index 0 = 第一行之前，rows.length = 最后一行之后 */
export function insertNodeAtRowIndex(flow: FlowIR, node: FlowNode, index: number): FlowIR

/** 按关键词过滤调色板分组（空关键词返回全部） */
export function filterPaletteGroups(keyword: string): Array<{ group: ActionGroup; items: PaletteItem[] }>
```

实现要点：

- `insertNodeAtRowIndex` 复用现有 `listRows` + `insertNode(afterId)`，不新造链重建逻辑；
- `index` 先 clamp 到 `[0, rows.length]`；
- `index = 0` 时 `afterId = 'start'`；否则 `afterId = rows[index - 1].id`；
- `filterPaletteGroups` 只做展示过滤，不改变 `PALETTE_GROUPS` 源数据。

### 4.2 组件

| 文件 | 改动 |
|---|---|
| `web/src/components/flow/FlowInsertSlot.vue` | 新增：细条插入点，接收拖放/点击，发出 `activate` / `insert` |
| `web/src/components/flow/FlowListView.vue` | 由 `n-data-table` 改为纵向行列表，行间渲染 `FlowInsertSlot`；保留内联描述/参数编辑与上移/下移/删除 |
| `web/src/components/flow/FlowPalette.vue` | 新增搜索框；按 `filterPaletteGroups` 渲染；点击行为不变（由父组件决定追加/插入） |
| `web/src/views/CaseFlowEditor.vue` | 新增 `activeInsertIndex`；调色板点击优先插入激活 slot；接收列表 `insert-at`；Tab/加载/保存清空 |

### 4.3 事件流

```
FlowPalette --dragstart(application/flow-node)--> FlowInsertSlot --insert--> FlowListView --insert-at--> CaseFlowEditor
FlowPalette --add(item)--------------------------> CaseFlowEditor（有 activeInsertIndex 则插入，否则追加）
FlowInsertSlot --activate(index)-----------------> FlowListView --activate-insert--> CaseFlowEditor
```

### 4.4 插入位置与图坐标

- 列表插入只决定链序；节点 `position` 用 `chainPosition(index + 1)` 给一个合理初值；
- 图视图仍可用“自动布局”整理；
- `position` 不参与 `ir_digest`，不影响保存/编译。

## 5. 性能

- 全部为前端本地 IR 操作，无新增网络请求；
- 插入 = 一次 `chainOrder` + 一次 `rebuildChain`，O(n)，n 为节点数（编辑器场景通常 < 100）；
- 调色板元数据静态，搜索为内存过滤；
- 不采用 q-pbx “每次 drop 拉全表 + 整树重渲染”的服务端模式。

## 6. 测试与验收

### 6.1 单元测试（`web/unit/flow.spec.ts`）

- `insertNodeAtRowIndex`：首行前、行间、末行后、越界 clamp、空列表；
- `filterPaletteGroups`：中文标签、动作名、分组、无匹配、空关键词。

### 6.2 门禁

```bash
cd web
npx vitest run
npx vue-tsc --noEmit
npm run build
```

必要时运行 `scripts/atip front all`。

### 6.3 手工验收

1. 列表 Tab：首行前/行间/末行后出现插入点；
2. 从调色板拖动作到中间插入点，顺序正确、图/NL 同步；
3. 点击插入点后再点调色板动作，插入到该位置；
4. 未激活插入点时点调色板，仍追加到末尾；
5. 搜索“注册”“web”“zzz”分别得到预期结果；
6. 撤销/重做可回退插入；
7. 保存后重新打开，顺序保持。

## 7. 非目标

- 不替换 Vue Flow，不删除图/列表/NL 任一视图；
- 不改变 flow-v1 IR、后端校验、编译/执行链路；
- 不新增数据库表/字段；
- 不复制 q-pbx 的代码、文案、CSS 或 ref 寻址模型（AGPL v3 合规）。

## 8. 落地清单

- [ ] `docs/design/flow-editor-slot-insertion.md`（本文）
- [ ] `web/src/utils/flow.ts`：`insertNodeAtRowIndex`、`filterPaletteGroups`
- [ ] `web/src/components/flow/FlowInsertSlot.vue`
- [ ] `web/src/components/flow/FlowListView.vue`
- [ ] `web/src/components/flow/FlowPalette.vue`
- [ ] `web/src/views/CaseFlowEditor.vue`
- [ ] `web/unit/flow.spec.ts`
- [ ] `docs/README.md` 登记
