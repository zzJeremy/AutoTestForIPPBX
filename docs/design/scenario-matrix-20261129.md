# IPPBX 固定场景映射表

> 日期：2026-11-29
> 状态：V1 已实现（机器目录 + 映射器 + 覆盖报告 + AI Plan 坐标）
> 输入：用户提出的“路径 × 流程 × 观察点”设想，《PBX 测试方案 V1.5》#61~77、#205~207、#219~228
> 机器源：`app/scenario_matrix/matrix.yaml`

## 1. 目标

把“用例自然语言”拆成可复用的固定坐标，而不是每条用例重新写步骤：

```text
呼叫路径（谁通过什么接口呼叫谁）
  × 呼叫流程（正常/异常、谁挂机、为什么失败）
  × 观察点（振铃、显号、媒体、保持、释放、话单）
  + 信令场景（协议方向、汇接、同抢、释放方式）
  + 路由场景（选路、号码变换、溢出、权限）
```

一条 V1.5 大用例通常同时覆盖多个流程，因此映射结果可以是多个矩阵单元格；`needs_split=true` 表示应拆成原子用例后再执行。

## 2. 正交维度

### 2.1 呼叫路径（17）

| 路径 ID | 主叫 | 被叫 | 方向/范围 | 重点释放资源 |
|---|---|---|---|---|
| `local.fxs_fxs.same_board` | FXS | FXS | 本局/板内 | 媒体、用户状态 |
| `local.fxs_fxs.cross_board` | FXS | FXS | 本局/板间 | 媒体、用户状态 |
| `local.ip_ip` | IP | IP | 本局 | 媒体、SIP 会话、用户状态 |
| `local.fxs_ip` | FXS | IP | 本局 | 媒体、SIP 会话、用户状态 |
| `local.ip_fxs` | IP | FXS | 本局 | 媒体、SIP 会话、用户状态 |
| `trunk.fxs_digital.outbound` | FXS | 数字中继 | 出局 | 媒体、电路、用户状态 |
| `trunk.digital_fxs.inbound` | 数字中继 | FXS | 入局 | 媒体、电路、用户状态 |
| `trunk.ip_digital.outbound` | IP | 数字中继 | 出局 | 媒体、电路、SIP 会话 |
| `trunk.digital_ip.inbound` | 数字中继 | IP | 入局 | 媒体、电路、SIP 会话 |
| `trunk.fxs_sip.outbound` | FXS | SIP 中继 | 出局 | 媒体、SIP 会话、用户状态 |
| `trunk.sip_fxs.inbound` | SIP 中继 | FXS | 入局 | 媒体、SIP 会话、用户状态 |
| `trunk.ip_sip.outbound` | IP | SIP 中继 | 出局 | 媒体、SIP 会话 |
| `trunk.sip_ip.inbound` | SIP 中继 | IP | 入局 | 媒体、SIP 会话 |
| `trunk.fxs_fxo.outbound` | FXS | FXO | 出局 | 媒体、电路、用户状态 |
| `trunk.fxo_fxs.inbound` | FXO | FXS | 入局 | 媒体、电路、用户状态 |
| `transit.sip_digital` | SIP 中继 | 数字中继 | 汇接 | 媒体、电路、SIP 会话 |
| `transit.digital_sip` | 数字中继 | SIP 中继 | 汇接 | 媒体、电路、SIP 会话 |

映射规则：

- `trunk_direction` 为出局/入局时，优先用“本端接口 + protocol”推断远端，避免语料把远端也写成 FXS。
- FXS-FXS 本局必须区分板内/板间；原文无法区分时返回两个候选并 `needs_review=true`。
- 汇接必须区分 SIP→数字与数字→SIP，不能只写“汇接正常”。

### 2.2 呼叫流程（13）

| 流程 ID | 结果 | 必需观察重点 |
|---|---|---|
| `normal.caller_hangup` | 接通后主叫挂机 | 振铃、显号、媒体、释放、话单 |
| `normal.callee_hangup` | 接通后被叫挂机 | 振铃、显号、媒体、释放、话单 |
| `abnormal.caller_cancel_ringing` | 振铃中主叫取消 | CANCEL/487 或 PSTN 释放、无残留 |
| `abnormal.caller_abort_dialing` | 拨号中主叫挂机/久不拨号 | 停止接续、释放、用户状态 |
| `abnormal.callee_unallocated` | 空号/未分配 | 失败原因、提示音、释放 |
| `abnormal.callee_busy` | 被叫忙 | 486/忙原因、电路释放 |
| `abnormal.callee_no_answer` | 久叫不应/超时不摘机 | 振铃、定时器、释放 |
| `abnormal.callee_reject` | 被叫拒接 | 失败原因、释放 |
| `abnormal.callee_dnd` | 免打扰 | 拒绝/前转策略、释放 |
| `abnormal.callee_unregistered` | 未注册 | 不可达、无假接通 |
| `abnormal.callee_absent` | 缺席 | 业务策略、释放 |
| `abnormal.callee_blocked` | 封锁 | 不可达、恢复开放后成功 |
| `abnormal.call_restricted` | 呼叫受限 | 权限拒绝、不占中继 |

正常流程与异常流程不会互相覆盖：出现“振铃时主叫挂机”时，不再因为包含“主叫挂机”而误判为正常主叫挂机。

### 2.3 观察点（11）

| 观察点 | 判定内容 |
|---|---|
| `ringing` | 回铃音、被叫振铃态、180/ALERTING/ACM 一致 |
| `calling_line_id` | 主叫显号/限制、入出局号码、CDR 一致 |
| `media` | 双向 RTP、编解码、无单向无声 |
| `hold` | 保持/恢复的媒体与电路策略 |
| `release_media` | RTP 停止、媒体端口/会话回收 |
| `release_circuit` | 数字时隙/话路释放、无双占 |
| `release_sip` | BYE/200、CANCEL/487、SIP 会话回收 |
| `user_state` | 主被叫/端口状态恢复空闲 |
| `cdr` | 主被叫、路由、原因、时长、计费信 |
| `signaling_flow` | 消息顺序、方向、地址、号码、原因值 |
| `alarm` | 异常告警/报告与恢复 |

路径与流程的观察点自动求并集，并按路径能力过滤：本局不会要求“电路时隙释放”，纯数字中继不会要求“SIP 会话释放”。

## 3. 信令场景（9）

| 场景 ID | 场景 | 关键判据 |
|---|---|---|
| `sig.digital.outbound` | 数字信令出局 | 建立/地址/应答/释放流程、电路回收 |
| `sig.digital.inbound` | 数字信令入局 | 建立/地址/应答/释放流程、电路回收 |
| `sig.transit.sip_to_digital` | SIP 入局→数字出局 | 两侧信令、号码映射、双向资源释放 |
| `sig.transit.digital_to_sip` | 数字入局→SIP 出局 | 两侧信令、号码映射、双向资源释放 |
| `sig.double_grab.bidirectional` | 双向电路同抢 | 只一侧占用、另一侧忙/释放、无交叉接通/双占 |
| `sig.release.caller_control` | 主叫控制释放 | 挂机顺序、重摘机、90s 行为 |
| `sig.release.callee_control` | 被叫控制释放 | 挂机顺序、重摘机、90s 行为 |
| `sig.release.mutual` | 互不控制释放 | 任一方挂机立即释放 |
| `sig.link.changeover` | 链路倒换 | COO/COA、话务迁移、不丢不重不乱序 |

同抢是独立场景，不从普通“出入局正常”推导出来；必须显式构造双向电路同时选中同一时隙。

## 4. 路由与号码变换场景（9）

| 场景 ID | 操作 | 关键判据 |
|---|---|---|
| `route.prefix.select` | 字冠选路/局向 | 命中预期局向，信令与 CDR 一致 |
| `route.number.delete_prefix` | 删除前缀 | 主/被叫方向、位数、保存生效 |
| `route.number.delete_suffix` | 删除后缀 | 主/被叫方向、位数、长度校验 |
| `route.number.add_prefix` | 添加前缀 | 主/被叫方向、超长处理 |
| `route.number.add_suffix` | 添加后缀 | 主/被叫方向、超长处理 |
| `route.number.match_priority` | 规则优先级 | 88XXX3/880023 等命中顺序正确 |
| `route.overflow` | 溢出/迂回 | 主局向满/封后按序迂回 |
| `route.load_share` | 负荷分担 | 比例/轮选与统计一致 |
| `route.permission` | 呼叫权限 | 未授权不占中继 |

号码变换必须同时核对“线上信令实际值”和“CDR/呼叫记录值”，不能只验证网管保存成功。

## 5. 映射示例

### 5.1 V1.5#62 IMS 呼叫大用例

原文包含：

- 本局用户作主叫/被叫；
- 分别主叫挂机、被叫挂机；
- 主叫振铃中途挂机、拨号中途挂机；
- 被叫无应答、缺席、封锁、未注册、正在通话、拒接、DND、呼叫受限；
- 空号；
- 通话中切换/插拔/断网。

映射结果：

```json
{
  "paths": ["local.fxs_ip", "local.ip_fxs", "trunk.fxs_sip.outbound", "trunk.sip_fxs.inbound"],
  "flows": [
    "normal.caller_hangup",
    "normal.callee_hangup",
    "abnormal.caller_cancel_ringing",
    "abnormal.caller_abort_dialing",
    "abnormal.callee_unallocated",
    "abnormal.callee_busy",
    "abnormal.callee_no_answer",
    "abnormal.callee_reject",
    "abnormal.callee_dnd",
    "abnormal.callee_unregistered",
    "abnormal.callee_absent",
    "abnormal.callee_blocked",
    "abnormal.call_restricted"
  ],
  "needs_split": true,
  "needs_review": true
}
```

这条用例不能再作为“一个 call 模板”执行；应先按路径和流程拆成原子用例，再为每个原子用例选执行模板。

### 5.2 同抢

```json
{
  "family": "signaling",
  "signaling": ["sig.double_grab.bidirectional"],
  "observations": ["signaling_flow", "release_circuit", "user_state", "cdr", "alarm"],
  "needs_split": false
}
```

### 5.3 号码变换

```json
{
  "family": "routing",
  "paths": ["trunk.fxs_sip.outbound"],
  "routing": ["route.prefix.select", "route.number.delete_prefix", "route.number.add_suffix"],
  "needs_split": true
}
```

## 6. 覆盖报告

```bash
python3 scripts/scenario_matrix.py validate
python3 scripts/scenario_matrix.py map --cases testcase_template/cases_PBX.json --out /tmp/matrix-map.json
python3 scripts/scenario_matrix.py coverage \
  --cases testcase_template/cases_PBX.json \
  --cases testcase_template/cases_scenario_matrix_atomic.json \
  --format markdown
```

报告包含：

- 呼叫单元格覆盖数/总数；
- 缺失的 `path_id × flow_id` 单元格；
- 缺失信令场景、缺失路由场景；
- 未映射用例；
- 命中多个路径/流程、需要拆分的用例；
- 每个单元格的必需/推荐观察点。

V1 矩阵共 **17 路径 × 13 流程**，按被叫类型过滤后为 **211 个呼叫单元格**，另有 **9 个信令场景**、**9 个路由场景**。合并 `cases_PBX.json` 与原子补缺库 `cases_scenario_matrix_atomic.json` 后，169 条用例覆盖 **92/211 呼叫单元格（43.6%）**，信令场景 **9/9**、路由场景 **9/9**；其中入局与同抢已完成原子用例设计，真机执行状态单独记录，不以“已设计”冒充“已通过”。

## 7. 与现有 CaseSpec 的衔接

AI Plan 新增可选 `matrix` 坐标：

```json
{
  "matrix": {
    "path_id": "local.ip_ip",
    "flow_ids": ["normal.caller_hangup"],
    "signaling_ids": [],
    "routing_ids": []
  }
}
```

- `validate_plan()` 校验坐标是否由用例原文识别到；不一致返回 `matrix_mismatch`。
- `build_case_spec()` 保留矩阵坐标，便于回归覆盖统计。
- 矩阵只负责“分类与拆分”，不替代 `scenario_id` 和编译后的 `compiled.steps`。
- 矩阵命中但无执行模板时，Plan 仍为 `manual`，并保留坐标记录能力缺口。
- 前端 `/scenario-matrix` 提供目录浏览、单例映射和上传用例库覆盖分析；后端接口为 `/api/scenario/*`。

## 8. 验收规则

1. 矩阵 YAML 必须通过结构/引用校验，错误时启动或 CLI 失败。
2. 每条呼叫用例至少映射到一个路径和一个流程，否则进入人工复核。
3. 多路径/多流程必须标记拆分，禁止压成单次执行。
4. 正常/异常流程不得互相误判；振铃取消不能算正常挂机。
5. 本局/数字/SIP 的释放观察点必须按路径过滤。
6. 同抢、汇接方向、号码变换必须显式命中独立场景。
7. 覆盖报告以矩阵单元格为单位，不以“用例总数”冒充场景覆盖。
