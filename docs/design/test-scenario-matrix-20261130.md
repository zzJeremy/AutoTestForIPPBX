# IPPBX 测试场景矩阵（v1.0）

> 生成日期：2026-11-30  
> 数据源：`app/scenario_matrix/matrix.yaml`（v1）、`testcase_template/cases_PBX.json`、`cases_scenario_matrix_atomic.json`、`cases_sip_protocol_interop.json`、`cases_WEB.json`  
> 配套明细：`testcase_template/test_scenario_matrix_20261130.xlsx`（17 个工作表，含 211 个原子单元格逐行拆分 + 169 条用例逐坐标拆分）  
> 状态：**待审核**

## 0. 审核说明

这份文档把过去几天梳理的场景收敛成一张可核对的矩阵，Excel 是逐条拆分版。审核时建议按以下顺序：

1. **路径是否有遗漏**：6 类端点（FXS/IP/E1数字/SIP中继/FXO/IMS）两两组合是否覆盖实际组网；当前 17 条路径。
2. **流程是否有遗漏**：13 个正常/异常流程是否覆盖验收要求；尤其关注未注册、缺席、封锁、呼叫受限。
3. **观察点是否足够**：11 个观察点是否覆盖信令、媒体、释放、用户状态、话单、告警。
4. **缺口是否在范围内**：119 个未设计单元格是“暂不需要”还是“漏了”；Excel `05_呼叫矩阵211` 与 `15_待确认清单` 可直接筛选。
5. **拆分是否正确**：120 条用例被识别为多路径/多流程（需拆分，其中 55 条为呼叫类），是否应按 Excel 的建议拆成原子用例。
6. **真机状态是否如实**：只有有会话证据的单元格才标“已真机通过/部分通过”，其余一律“未执行”，不把设计覆盖当执行通过。

## 1. 场景模型与坐标

```text
场景族（call / signaling / routing / protocol / supplementary / web / capacity）
  └─ 呼叫路径（谁通过什么接口呼叫谁，17 条）
       └─ 呼叫流程（正常/异常、谁挂机、为什么失败，13 个）
            └─ 观察点/判据（振铃、显号、媒体、保持、释放、用户状态、CDR、信令、告警，11 个）
                 └─ 执行模板 / 原子用例（call.ip_to_ip、sip.*、trunk.sip_outbound、sup.call_forward 等）
```

矩阵坐标：`path_id × flow_id`；一条大用例命中多个坐标时必须拆分，禁止压成一次执行。

## 2. 总览

| 维度 | 数量 | 说明 |
|---|---:|---|
| 端点类型 | 6 | FXS / IP / E1数字 / SIP中继 / FXO / IMS |
| 呼叫路径 | 17 | 本局 5、数字中继 6、SIP 中继 4、FXO 2、汇接 2（路径有交叉计数） |
| 呼叫流程 | 13 | 正常 2、异常 11 |
| 观察点 | 11 | 信令/媒体/保持/释放/用户状态/CDR/告警 |
| 呼叫单元格 | **211** | 17×13 按被叫类型过滤后 |
| 信令场景 | 9 | 出入局、汇接、同抢、释放方式、链路倒换 |
| 路由场景 | 9 | 选路、号码变换、优先级、溢出、负荷分担、权限 |
| 官方覆盖用例 | 169 | `cases_PBX.json` 167 + 原子补缺 2 |
| 名义映射单元格 | 92 | 关键词命中即算，含大用例捆绑映射 |
| 原子映射单元格 | 2 | 仅计只命中 1 个坐标的用例 |
| 零映射路径 | 8 | local.fxs_ip、local.ip_fxs、trunk.digital_fxs.inbound、trunk.fxo_fxs.inbound、trunk.fxs_fxo.outbound、trunk.ip_digital.outbound、trunk.sip_fxs.inbound、trunk.sip_ip.inbound |

**覆盖结论（务必区分两个口径）**：

- **名义覆盖**：**92/211（43.6%）**，缺口 **119**。这个数字包含大量“一条大用例命中十几个坐标”的捆绑映射，只能作为设计线索，不能作为验收覆盖。
- **原子覆盖**：**2/211（0.9%）**。仅 TC-PBXCALL-001、TC-PBXAUX-042 是单坐标用例；另有 **90** 个单元格只能靠需拆分的捆绑用例命中。
- 信令场景：**9/9**；路由场景：**9/9**。
- 真机口径：211 格中已通过 **5** 格、部分通过 **4** 格；其余无通过证据。

> 注意：名义覆盖 ≠ 原子覆盖 ≠ 真机通过。官方库命中的 2 条单坐标用例也不是严格呼叫流程用例：TC-PBXCALL-001 实为注册容量用例，TC-PBXAUX-042 是媒体并发用例（“封锁”指 E1 话路封锁，被关键词误命中）。严格意义的原子呼叫流程覆盖接近 0，而不是 43.6%。

## 3. 呼叫场景矩阵

### 3.1 呼叫路径（17）

| # | 路径 ID | 主叫 | 被叫 | 方向 | 协议 | 必需观察点 | 推荐 | 来源 |
|---:|---|---|---|---|---|---|---|---|
| 1 | `local.fxs_fxs.same_board` | FXS模拟用户 | FXS模拟用户 | 本局 | 不适用 | ringing、calling_line_id、media、release_media、user_state、cdr | hold | V1.5#61、V1.5#75 |
| 2 | `local.fxs_fxs.cross_board` | FXS模拟用户 | FXS模拟用户 | 本局 | 不适用 | ringing、calling_line_id、media、release_media、user_state、cdr | hold | V1.5#61、V1.5#75 |
| 3 | `local.ip_ip` | IP用户(SIP) | IP用户(SIP) | 本局 | SIP | ringing、calling_line_id、media、release_media、release_sip、user_state、cdr | hold | V1.5#61 |
| 4 | `local.fxs_ip` | FXS模拟用户 | IP用户(SIP) | 本局 | SIP | ringing、calling_line_id、media、release_media、release_sip、user_state、cdr | hold | V1.5#61 |
| 5 | `local.ip_fxs` | IP用户(SIP) | FXS模拟用户 | 本局 | SIP | ringing、calling_line_id、media、release_media、release_sip、user_state、cdr | hold | V1.5#61 |
| 6 | `trunk.fxs_digital.outbound` | FXS模拟用户 | E1数字中继 | 出局 | SS7(ISUP/TUP)、PRI(DSS1)、中国1号 | ringing、calling_line_id、media、release_media、release_circuit、user_state、cdr、signaling_flow | hold、alarm | V1.5#64、V1.5#65、V1.5#219-228 |
| 7 | `trunk.digital_fxs.inbound` | E1数字中继 | FXS模拟用户 | 入局 | SS7(ISUP/TUP)、PRI(DSS1)、中国1号 | ringing、calling_line_id、media、release_media、release_circuit、user_state、cdr、signaling_flow | hold、alarm | V1.5#64、V1.5#65、V1.5#219-228 |
| 8 | `trunk.ip_digital.outbound` | IP用户(SIP) | E1数字中继 | 出局 | SS7(ISUP/TUP)、PRI(DSS1)、中国1号 | ringing、calling_line_id、media、release_media、release_circuit、release_sip、user_state、cdr、signaling_flow | hold、alarm | V1.5#64、V1.5#65、V1.5#67 |
| 9 | `trunk.digital_ip.inbound` | E1数字中继 | IP用户(SIP) | 入局 | SS7(ISUP/TUP)、PRI(DSS1)、中国1号 | ringing、calling_line_id、media、release_media、release_circuit、release_sip、user_state、cdr、signaling_flow | hold、alarm | V1.5#64、V1.5#65、V1.5#67 |
| 10 | `trunk.fxs_sip.outbound` | FXS模拟用户 | SIP中继 | 出局 | SIP | ringing、calling_line_id、media、release_media、release_sip、user_state、cdr、signaling_flow | hold、alarm | V1.5#63 |
| 11 | `trunk.sip_fxs.inbound` | SIP中继 | FXS模拟用户 | 入局 | SIP | ringing、calling_line_id、media、release_media、release_sip、user_state、cdr、signaling_flow | hold、alarm | V1.5#63 |
| 12 | `trunk.ip_sip.outbound` | IP用户(SIP) | SIP中继 | 出局 | SIP | ringing、calling_line_id、media、release_media、release_sip、user_state、cdr、signaling_flow | hold、alarm | V1.5#63 |
| 13 | `trunk.sip_ip.inbound` | SIP中继 | IP用户(SIP) | 入局 | SIP | ringing、calling_line_id、media、release_media、release_sip、user_state、cdr、signaling_flow | hold、alarm | V1.5#63 |
| 14 | `trunk.fxs_fxo.outbound` | FXS模拟用户 | FXO中继 | 出局 | 不适用 | ringing、calling_line_id、media、release_media、release_circuit、user_state、cdr | hold | V1.5#66 |
| 15 | `trunk.fxo_fxs.inbound` | FXO中继 | FXS模拟用户 | 入局 | 不适用 | ringing、calling_line_id、media、release_media、release_circuit、user_state、cdr | hold | V1.5#66 |
| 16 | `transit.sip_digital` | SIP中继 | E1数字中继 | 汇接 | SIP、SS7(ISUP/TUP)、PRI(DSS1)、中国1号 | ringing、calling_line_id、media、release_media、release_circuit、release_sip、cdr、signaling_flow | hold、alarm | V1.5#67、V1.5#222 |
| 17 | `transit.digital_sip` | E1数字中继 | SIP中继 | 汇接 | SIP、SS7(ISUP/TUP)、PRI(DSS1)、中国1号 | ringing、calling_line_id、media、release_media、release_circuit、release_sip、cdr、signaling_flow | hold、alarm | V1.5#67、V1.5#222 |

### 3.2 呼叫流程（13）

| # | 流程 ID | 名称 | 结果 | 终止方 | 适用被叫 | 期望 | 必需观察点 |
|---:|---|---|---|---|---|---|---|
| 1 | `normal.caller_hangup` | 正常-主叫挂机 | connected | caller | 全部 | 正常建立通话后主叫挂机，双方按释放策略正确释放，资源恢复空闲。 | ringing、calling_line_id、media、release_media、user_state、cdr |
| 2 | `normal.callee_hangup` | 正常-被叫挂机 | connected | callee | 全部 | 正常建立通话后被叫挂机，双方按释放策略正确释放，资源恢复空闲。 | ringing、calling_line_id、media、release_media、user_state、cdr |
| 3 | `abnormal.caller_cancel_ringing` | 异常-振铃中主叫取消 | not_connected | - | 全部 | 振铃阶段主叫取消，被叫停止振铃，SIP CANCEL/487 或 PSTN 释放流程完整，无残留会话/电路。 | signaling_flow、release_media、release_sip、release_circuit、user_state、cdr |
| 4 | `abnormal.caller_abort_dialing` | 异常-拨号中主叫中止 | not_connected | - | 全部 | 拨号阶段主叫挂机/超时，呼叫停止，播放/告警与释放流程正确，无残留资源。 | signaling_flow、release_media、release_sip、release_circuit、user_state、cdr |
| 5 | `abnormal.callee_unallocated` | 异常-被叫空号 | not_connected | - | 全部 | 未分配/空号按协议与配置返回预期失败原因，听提示音并正确释放。 | signaling_flow、release_media、release_sip、release_circuit、user_state、cdr |
| 6 | `abnormal.callee_busy` | 异常-被叫忙 | not_connected | - | 全部 | 被叫忙时返回忙/486 或对应 PSTN 原因，主叫听忙音，资源释放。 | signaling_flow、release_media、release_sip、release_circuit、user_state、cdr |
| 7 | `abnormal.callee_no_answer` | 异常-被叫无应答 | not_connected | - | 全部 | 被叫振铃超时不摘机，按定时器失败释放，主叫听提示/忙音，资源恢复。 | ringing、signaling_flow、release_media、release_sip、release_circuit、user_state、cdr |
| 8 | `abnormal.callee_reject` | 异常-被叫拒接 | not_connected | - | 全部 | 被叫主动拒接，失败原因值正确，主被叫状态与资源正确恢复。 | signaling_flow、release_media、release_sip、release_circuit、user_state、cdr |
| 9 | `abnormal.callee_dnd` | 异常-被叫免打扰 | not_connected | - | 全部 | DND 触发时按业务配置拒绝/前转，信令原因、提示音和释放正确。 | signaling_flow、release_media、release_sip、release_circuit、user_state、cdr |
| 10 | `abnormal.callee_unregistered` | 异常-被叫未注册 | not_connected | - | IP用户(SIP)、SIP中继、IMS中继 | 未注册终端不可达，返回协议预期失败原因，不产生假接通。 | signaling_flow、release_media、release_sip、user_state、cdr |
| 11 | `abnormal.callee_absent` | 异常-被叫缺席 | not_connected | - | 全部 | 缺席业务按配置触发，接续结果、提示音和释放正确。 | signaling_flow、release_media、release_sip、release_circuit、user_state、cdr |
| 12 | `abnormal.callee_blocked` | 异常-被叫封锁 | not_connected | - | 全部 | 封锁用户不可达，失败原因与释放正确；恢复开放后再次呼叫成功。 | signaling_flow、release_media、release_sip、release_circuit、user_state、cdr、alarm |
| 13 | `abnormal.call_restricted` | 异常-呼叫受限 | not_connected | - | 全部 | 无权限呼叫被拒绝，原因值/提示音正确，不占用中继话路。 | signaling_flow、release_media、release_sip、release_circuit、user_state、cdr |

### 3.3 观察点（11）

| 观察点 | 名称 | 判定内容 | 证据 |
|---|---|---|---|
| `ringing` | 被叫振铃 | 主叫侧听到回铃音，被叫侧进入振铃态；SIP 180/ALERTING 或 PSTN ACM 与真实振铃一致。 | 信令跟踪、话机状态、用户端口状态 |
| `calling_line_id` | 显号 | 主叫号码按配置显示/限制，入局与出局均核对主叫号码、显示位和隐私限制。 | 信令请求中的主叫号码、被叫终端显示、CDR |
| `media` | 媒体语音 | 应答后双向 RTP 存在，编解码协商正确，无单向无声、异常静音或明显回声。 | RTP/RTCP、getStreamStat、音频质量/MOS |
| `hold` | 通话保持 | 保持后媒体按策略暂停/改向，恢复后继续双向媒体，电路与用户状态保持正确。 | 保持信令、RTP变化、用户状态、电路状态 |
| `release_media` | 媒体资源释放 | 挂机/失败后 RTP 停止，媒体端口与会话资源返回空闲，无残留媒体会话。 | RTP停止、媒体端口/会话计数、资源快照差 |
| `release_circuit` | 电路资源释放 | 数字中继时隙/话路释放，主被叫方向均回到空闲，无忙时隙残留或双占。 | 电路状态、话务统计、时隙占用差 |
| `release_sip` | SIP会话释放 | BYE/200 或 CANCEL/487 完整，SIP 会话与注册状态按预期恢复。 | SIP消息跟踪、SIP会话状态 |
| `user_state` | 用户状态恢复 | 主被叫摘挂机/振铃/通话状态与真实话机一致，结束后回到空闲。 | 话机状态、用户端口状态 |
| `cdr` | 话单与结果 | CDR 主被叫、路由、释放原因、时长和计费信正确；失败呼叫有对应原因。 | CDR、呼叫记录、计费信 |
| `signaling_flow` | 信令流程 | 呼叫各阶段消息顺序、方向、地址/号码/原因值符合协议与场景预期。 | SIPp消息、SIP跟踪、PSTN信令跟踪、抓包 |
| `alarm` | 告警与报告 | 异常场景产生预期告警/报告，恢复后告警清除，无伪告警或漏报。 | 告警日志、系统报告 |

### 3.4 覆盖网格（17 路径 × 13 流程）

图例：✅ 已真机通过；🟡 部分通过；⬜ 仅设计覆盖（官方 169 条用例映射）；❌ 无设计且无执行证据；— 该流程不适用于此路径。真机证据可来自非官方用例库（如 GROUP_A 的 TC-CALL 系列），因此会出现“真机通过但官方库未设计”的单元格。

| 路径 \ 流程 | F01 | F02 | F03 | F04 | F05 | F06 | F07 | F08 | F09 | F10 | F11 | F12 | F13 | 名义/总数 | 真机通过 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---:|---:|
| `local.fxs_fxs.same_board` | 🟡 | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | — | ⬜ | ⬜ | ⬜ | 12/12 | 0 |
| `local.fxs_fxs.cross_board` | 🟡 | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | — | ⬜ | ⬜ | ⬜ | 12/12 | 0 |
| `local.ip_ip` | ✅ | ✅ | 🟡 | ⬜ | ✅ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | 13/13 | 3 |
| `local.fxs_ip` | ✅ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | 0/13 | 1 |
| `local.ip_fxs` | ✅ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | — | ❌ | ❌ | ❌ | 0/12 | 1 |
| `trunk.fxs_digital.outbound` | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | — | ⬜ | ⬜ | ⬜ | 12/12 | 0 |
| `trunk.digital_fxs.inbound` | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | — | ❌ | ❌ | ❌ | 0/12 | 0 |
| `trunk.ip_digital.outbound` | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | — | ❌ | ❌ | ❌ | 0/12 | 0 |
| `trunk.digital_ip.inbound` | 🟡 | ⬜ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | 2/13 | 0 |
| `trunk.fxs_sip.outbound` | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | 13/13 | 0 |
| `trunk.sip_fxs.inbound` | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | — | ❌ | ❌ | ❌ | 0/12 | 0 |
| `trunk.ip_sip.outbound` | ❌ | ❌ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | 11/13 | 0 |
| `trunk.sip_ip.inbound` | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | 0/13 | 0 |
| `trunk.fxs_fxo.outbound` | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | — | ❌ | ❌ | ❌ | 0/12 | 0 |
| `trunk.fxo_fxs.inbound` | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | — | ❌ | ❌ | ❌ | 0/12 | 0 |
| `transit.sip_digital` | ❌ | ❌ | ⬜ | ⬜ | ⬜ | ❌ | ⬜ | ❌ | ❌ | — | ❌ | ❌ | ❌ | 4/12 | 0 |
| `transit.digital_sip` | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | ⬜ | 13/13 | 0 |

流程编号：

- F01 = `normal.caller_hangup`（正常-主叫挂机）
- F02 = `normal.callee_hangup`（正常-被叫挂机）
- F03 = `abnormal.caller_cancel_ringing`（异常-振铃中主叫取消）
- F04 = `abnormal.caller_abort_dialing`（异常-拨号中主叫中止）
- F05 = `abnormal.callee_unallocated`（异常-被叫空号）
- F06 = `abnormal.callee_busy`（异常-被叫忙）
- F07 = `abnormal.callee_no_answer`（异常-被叫无应答）
- F08 = `abnormal.callee_reject`（异常-被叫拒接）
- F09 = `abnormal.callee_dnd`（异常-被叫免打扰）
- F10 = `abnormal.callee_unregistered`（异常-被叫未注册）
- F11 = `abnormal.callee_absent`（异常-被叫缺席）
- F12 = `abnormal.callee_blocked`（异常-被叫封锁）
- F13 = `abnormal.call_restricted`（异常-呼叫受限）

### 3.5 覆盖缺口汇总

| 路径 | 流程总数 | 名义映射 | 原子映射 | 仅捆绑 | 未映射 | 未映射流程 |
|---|---:|---:|---:|---:|---:|---|
| `local.fxs_fxs.same_board` | 12 | 12 | 0 | 12 | 0 | 无 |
| `local.fxs_fxs.cross_board` | 12 | 12 | 0 | 12 | 0 | 无 |
| `local.ip_ip` | 13 | 13 | 1 | 12 | 0 | 无 |
| `local.fxs_ip` | 13 | 0 | 0 | 0 | 13 | normal.caller_hangup、normal.callee_hangup、abnormal.caller_cancel_ringing、abnormal.caller_abort_dialing、abnormal.callee_unallocated、abnormal.callee_busy、abnormal.callee_no_answer、abnormal.callee_reject、abnormal.callee_dnd、abnormal.callee_unregistered、abnormal.callee_absent、abnormal.callee_blocked、abnormal.call_restricted |
| `local.ip_fxs` | 12 | 0 | 0 | 0 | 12 | normal.caller_hangup、normal.callee_hangup、abnormal.caller_cancel_ringing、abnormal.caller_abort_dialing、abnormal.callee_unallocated、abnormal.callee_busy、abnormal.callee_no_answer、abnormal.callee_reject、abnormal.callee_dnd、abnormal.callee_absent、abnormal.callee_blocked、abnormal.call_restricted |
| `trunk.fxs_digital.outbound` | 12 | 12 | 1 | 11 | 0 | 无 |
| `trunk.digital_fxs.inbound` | 12 | 0 | 0 | 0 | 12 | normal.caller_hangup、normal.callee_hangup、abnormal.caller_cancel_ringing、abnormal.caller_abort_dialing、abnormal.callee_unallocated、abnormal.callee_busy、abnormal.callee_no_answer、abnormal.callee_reject、abnormal.callee_dnd、abnormal.callee_absent、abnormal.callee_blocked、abnormal.call_restricted |
| `trunk.ip_digital.outbound` | 12 | 0 | 0 | 0 | 12 | normal.caller_hangup、normal.callee_hangup、abnormal.caller_cancel_ringing、abnormal.caller_abort_dialing、abnormal.callee_unallocated、abnormal.callee_busy、abnormal.callee_no_answer、abnormal.callee_reject、abnormal.callee_dnd、abnormal.callee_absent、abnormal.callee_blocked、abnormal.call_restricted |
| `trunk.digital_ip.inbound` | 13 | 2 | 0 | 2 | 11 | abnormal.caller_cancel_ringing、abnormal.caller_abort_dialing、abnormal.callee_unallocated、abnormal.callee_busy、abnormal.callee_no_answer、abnormal.callee_reject、abnormal.callee_dnd、abnormal.callee_unregistered、abnormal.callee_absent、abnormal.callee_blocked、abnormal.call_restricted |
| `trunk.fxs_sip.outbound` | 13 | 13 | 0 | 13 | 0 | 无 |
| `trunk.sip_fxs.inbound` | 12 | 0 | 0 | 0 | 12 | normal.caller_hangup、normal.callee_hangup、abnormal.caller_cancel_ringing、abnormal.caller_abort_dialing、abnormal.callee_unallocated、abnormal.callee_busy、abnormal.callee_no_answer、abnormal.callee_reject、abnormal.callee_dnd、abnormal.callee_absent、abnormal.callee_blocked、abnormal.call_restricted |
| `trunk.ip_sip.outbound` | 13 | 11 | 0 | 11 | 2 | normal.caller_hangup、normal.callee_hangup |
| `trunk.sip_ip.inbound` | 13 | 0 | 0 | 0 | 13 | normal.caller_hangup、normal.callee_hangup、abnormal.caller_cancel_ringing、abnormal.caller_abort_dialing、abnormal.callee_unallocated、abnormal.callee_busy、abnormal.callee_no_answer、abnormal.callee_reject、abnormal.callee_dnd、abnormal.callee_unregistered、abnormal.callee_absent、abnormal.callee_blocked、abnormal.call_restricted |
| `trunk.fxs_fxo.outbound` | 12 | 0 | 0 | 0 | 12 | normal.caller_hangup、normal.callee_hangup、abnormal.caller_cancel_ringing、abnormal.caller_abort_dialing、abnormal.callee_unallocated、abnormal.callee_busy、abnormal.callee_no_answer、abnormal.callee_reject、abnormal.callee_dnd、abnormal.callee_absent、abnormal.callee_blocked、abnormal.call_restricted |
| `trunk.fxo_fxs.inbound` | 12 | 0 | 0 | 0 | 12 | normal.caller_hangup、normal.callee_hangup、abnormal.caller_cancel_ringing、abnormal.caller_abort_dialing、abnormal.callee_unallocated、abnormal.callee_busy、abnormal.callee_no_answer、abnormal.callee_reject、abnormal.callee_dnd、abnormal.callee_absent、abnormal.callee_blocked、abnormal.call_restricted |
| `transit.sip_digital` | 12 | 4 | 0 | 4 | 8 | normal.caller_hangup、normal.callee_hangup、abnormal.callee_busy、abnormal.callee_reject、abnormal.callee_dnd、abnormal.callee_absent、abnormal.callee_blocked、abnormal.call_restricted |
| `transit.digital_sip` | 13 | 13 | 0 | 13 | 0 | 无 |

未设计单元格的完整列表见 Excel `05_呼叫矩阵211`（筛选“设计覆盖=未覆盖”）与 `15_待确认清单`。

## 4. 信令场景矩阵（9）

| # | 场景 ID | 名称 | 协议 | 方向 | 关键判据 | 必需观察点 | 设计覆盖用例 | 真机状态 |
|---:|---|---|---|---|---|---|---|---|
| 1 | `sig.digital.outbound` | 数字信令出局 | SS7(ISUP/TUP)、PRI(DSS1)、中国1号 | 出局 | 信令序列：呼叫建立 → 地址/号码 → 应答 → 释放 | signaling_flow、release_circuit | TC-PBXCALL-014、TC-PBXCALL-015、TC-PBXAUX-041、TC-PBXAUX-042、TC-PBXTRK-014、TC-PBXTRK-015、TC-PBXTRK-016、TC-PBXTRK-017、TC-PBXTRK-018、TC-PBXTRK-019、TC-PBXTRK-020、TC-PBXTRK-021、TC-PBXTRK-022、TC-PBXTRK-023、TC-PBXTRK-024 | 未执行 |
| 2 | `sig.digital.inbound` | 数字信令入局 | SS7(ISUP/TUP)、PRI(DSS1)、中国1号 | 入局 | 信令序列：呼叫建立 → 地址/号码 → 应答 → 释放 | signaling_flow、release_circuit | TC-PBXTRK-101 | 部分通过（TC-PBXTRK-101 数字入局（2026-11-29，tag=digital_inbound_20261129_135555）；被叫挂机/保持未验） |
| 3 | `sig.transit.sip_to_digital` | SIP 入局→数字出局（汇接） | SIP、SS7(ISUP/TUP)、PRI(DSS1)、中国1号 | 汇接 | 信令序列：SIP入局 → PSTN出局 → 号码映射 → 释放 | signaling_flow、release_media、release_circuit、release_sip | TC-PBXTRK-018、TC-PBXTRK-023 | 未执行 |
| 4 | `sig.transit.digital_to_sip` | 数字入局→SIP 出局（汇接） | SIP、SS7(ISUP/TUP)、PRI(DSS1)、中国1号 | 汇接 | 信令序列：PSTN入局 → SIP出局 → 号码映射 → 释放 | signaling_flow、release_media、release_circuit、release_sip | TC-PBXCALL-017、TC-PBXTRK-018、TC-PBXTRK-023 | 未执行 |
| 5 | `sig.double_grab.bidirectional` | 双向电路同抢 | SS7(ISUP/TUP)、PRI(DSS1)、中国1号 | 双向 | 双向电路同时被出局和入局选中时，只允许一侧成功占用；失败侧返回忙/释放，禁止交叉接通、双占或资源泄漏。 | signaling_flow、release_circuit、user_state、cdr、alarm | TC-PBXTRK-102 | 已真机通过（TC-PBXTRK-102（2026-11-30，tag=double_grab_occupied252_ring_20261130_010043）：117/120 占用，7 次真实同抢均重选成功，无双重占用） |
| 6 | `sig.release.caller_control` | 主叫控制释放 | 中国1号 | 出局 | 主叫控制释放方式下，主被叫挂机顺序与重摘机行为符合配置。 | signaling_flow、release_circuit、user_state、cdr | TC-PBXTRK-015 | 未执行（中国一号信令释放方式用例已设计（TC-PBXTRK-015），未真机执行） |
| 7 | `sig.release.callee_control` | 被叫控制释放 | 中国1号 | 出局 | 被叫控制释放方式下，主被叫挂机顺序与重摘机行为符合配置。 | signaling_flow、release_circuit、user_state、cdr | TC-PBXTRK-016 | 未执行（TC-PBXTRK-016 已设计，未真机执行） |
| 8 | `sig.release.mutual` | 互不控制释放 | 中国1号 | 出局 | 任一方挂机后双方立即释放，电路与用户状态恢复。 | signaling_flow、release_circuit、user_state、cdr | TC-PBXTRK-017 | 未执行（TC-PBXTRK-017 已设计，未真机执行） |
| 9 | `sig.link.changeover` | 链路倒换（COO/COA） | SS7(ISUP/TUP) | 入局 | 封锁/断开链路后 COO/COA 与话务迁移正确，原话务不丢、不重、不乱序。 | signaling_flow、alarm、release_circuit | TC-PBXTRK-007 | 未执行（TC-PBXTRK-007/008 已设计，未真机执行） |

## 5. 路由与号码变换矩阵（9）

| # | 场景 ID | 名称 | 操作 | 关键判据 | 必需观察点 | 设计覆盖用例 | 真机状态 |
|---:|---|---|---|---|---|---|---|
| 1 | `route.prefix.select` | 字冠选路/局向 | select_route | 被叫字冠命中预期路由/局向，信令与 CDR 的目的地一致。 | signaling_flow、cdr、release_circuit | TC-PBXTRK-002、TC-PBXTRK-003、TC-PBXTRK-004、TC-PBXMGT-053、TC-PBXMGT-056、TC-PBXMGT-061、TC-PBXMGT-066、TC-PBXROUTE-002、TC-PBXTRK-019、TC-PBXTRK-020、TC-PBXTRK-101 | 未执行（配置读取/用例设计为主） |
| 2 | `route.number.delete_prefix` | 删除前缀 | delete_prefix | 仅删除配置的主/被叫号码前缀，保存生效与未保存回退行为正确。 | signaling_flow、cdr | TC-PBXTRK-001 | 未执行（配置读取/用例设计为主） |
| 3 | `route.number.delete_suffix` | 删除后缀 | delete_suffix | 仅删除配置的主/被叫号码后缀，长度校验与出局方向正确。 | signaling_flow、cdr | TC-PBXTRK-001 | 未执行（配置读取/用例设计为主） |
| 4 | `route.number.add_prefix` | 添加前缀 | add_prefix | 主/被叫号码按规则添加前缀，超长与未保存场景处理正确。 | signaling_flow、cdr | TC-PBXTRK-001 | 未执行（配置读取/用例设计为主） |
| 5 | `route.number.add_suffix` | 添加后缀 | add_suffix | 主/被叫号码按规则添加后缀，超长与未保存场景处理正确。 | signaling_flow、cdr | TC-PBXTRK-001 | 未执行（配置读取/用例设计为主） |
| 6 | `route.number.match_priority` | 规则优先级/最长匹配 | match_priority | 多条规则命中时按配置优先级/最长匹配选择，禁止随意匹配。 | signaling_flow、cdr | TC-PBXTRK-001 | 未执行（配置读取/用例设计为主） |
| 7 | `route.overflow` | 溢出/迂回路由 | overflow | 主局向不可用/满时按顺序溢出到迂回局向，全部不可用时正确失败。 | signaling_flow、cdr、release_circuit | TC-PBXTRK-003、TC-PBXTRK-004、TC-PBXROUTE-001、TC-PBXAUX-057 | 未执行（配置读取/用例设计为主） |
| 8 | `route.load_share` | 负荷分担/轮选 | load_share | 多局向按配置比例/轮选分担，统计与目的地一致。 | signaling_flow、cdr、release_circuit | TC-PBXTRK-004 | 未执行（配置读取/用例设计为主） |
| 9 | `route.permission` | 呼叫权限 | permission | 用户/路由组/时间计划权限正确，未授权呼叫不占用中继。 | signaling_flow、cdr、release_circuit | TC-PBXTRK-005、TC-PBXMGT-066、TC-PBXMGT-077、TC-PBXROUTE-002、TC-PBXROUTE-003、TC-PBXATND-002 | 未执行（配置读取/用例设计为主） |

## 6. SIP 协议与网间互通矩阵（30）

| 类别 | 数量 | 已真机通过 | 未执行 | 说明 |
|---|---:|---:|---:|---|
| SIP 协议一致性 | 18 | 12 | 6 | 注册/鉴权/注销/呼叫/PRACK/Session Timer/CANCEL/OPTIONS/SDP/DTMF |
| 网间互通（TGW/Siphon/IMS） | 12 | 0 | 12 | 需 TGW/IMS/Siphon 对端配合，含 TC-INT-012 前置未满足 |

SIP 协议用例明细：

| 用例 ID | 名称 | 状态 | 真机状态 | 证据/备注 |
|---|---|---|---|---|
| `TC-SIP-001` | SIP 基本注册（REGISTER→200） | 草稿 | 已真机通过 | 2026-11-30 execution 291/292 |
| `TC-SIP-002` | SIP Digest 鉴权注册（401→200） | 草稿 | 已真机通过 | 2026-11-30 execution 291/292 |
| `TC-SIP-003` | SIP 注销（Expires=0） | 草稿 | 已真机通过 | 2026-11-30 execution 291/292 |
| `TC-SIP-004` | SIP 重注册续期 | 草稿 | 已真机通过 | 2026-11-30 execution 291/292 |
| `TC-SIP-005` | SIP 错误密码鉴权失败 | 草稿 | 已真机通过 | 2026-11-30 execution 291/292 |
| `TC-SIP-006` | SIP 基本呼叫信令序列 | 草稿 | 已真机通过 | 模板修正为 INVITE/200/ACK/BYE 后 4/4（execution 292） |
| `TC-SIP-007` | SIP 183 早期媒体与 PRACK | 草稿 | 已真机通过 | 2026-11-30 execution 291/292 |
| `TC-SIP-008` | SIP Session Timer 刷新 | 草稿 | 已真机通过 | 2026-11-30 execution 291/292 |
| `TC-SIP-009` | SIP CANCEL 取消呼叫 | 草稿 | 已真机通过 | 2026-11-30 execution 291/292 |
| `TC-SIP-010` | SIP 被叫忙 486 | 草稿 | 未执行 | 486 忙未纳入本轮 12 条 |
| `TC-SIP-011` | SIP 被叫不存在 404 | 草稿 | 未执行 | 404 未纳入本轮 12 条 |
| `TC-SIP-012` | SIP 被叫无应答 480/408 | 草稿 | 未执行 | 480/408 未纳入本轮 12 条 |
| `TC-SIP-013` | SIP OPTIONS 能力查询 | 草稿 | 已真机通过 | 2026-11-30 execution 291/292 |
| `TC-SIP-014` | SIP PAI/Privacy 头域 | 草稿 | 未执行 | PAI/Privacy 未纳入本轮 12 条 |
| `TC-SIP-015` | SIP Route/rport 与源端口 | 草稿 | 未执行 | Route/rport 未纳入本轮 12 条 |
| `TC-SIP-016` | SIP SDP 编解码协商 | 草稿 | 已真机通过 | SDP/PCMA 1/1（execution 293） |
| `TC-SIP-017` | SIP DTMF 收发 | 草稿 | 已真机通过 | 2026-11-30 execution 291/292 |
| `TC-SIP-018` | SIP 异常响应抽样 | 草稿 | 未执行 | 异常响应抽样未纳入本轮 12 条 |

网间互通用例明细（全部未真机执行）：

| 用例 ID | 名称 | 预期 | 前置/备注 |
|---|---|---|---|
| `TC-INT-001` | 6U→TGW 98 字冠出局 | TGW 收到 98 前缀，落地号码正确。 | PBX-6U 198.51.100.6 运行正常；配合局参数见 docs/design/local-lab-peer-parameters-20261128.md。 |
| `TC-INT-002` | 6U→TGW PTP 35 字冠 | TGW 收到剥码后的号码。 | PBX-6U 198.51.100.6 运行正常；配合局参数见 docs/design/local-lab-peer-parameters-20261128.md。 |
| `TC-INT-003` | TGW→6U 入局 | 6U 正确接续并生成 CDR。 | PBX-6U 198.51.100.6 运行正常；配合局参数见 docs/design/local-lab-peer-parameters-20261128.md。 |
| `TC-INT-004` | 6局→TGW 105 字冠 407 专项 | 407 可复现且挑战头完整，或修复后 200。 | PBX-6U 198.51.100.6 运行正常；配合局参数见 docs/design/local-lab-peer-parameters-20261128.md。 |
| `TC-INT-005` | 6局→TGW 其余字冠 | 各字冠均可通，落地号码正确。 | PBX-6U 198.51.100.6 运行正常；配合局参数见 docs/design/local-lab-peer-parameters-20261128.md。 |
| `TC-INT-006` | TGW 1375→Siphon UDP | Siphon 日志 trunk-out，UAS 收到完整号码。 | PBX-6U 198.51.100.6 运行正常；配合局参数见 docs/design/local-lab-peer-parameters-20261128.md。 |
| `TC-INT-007` | Siphon TCP 接入 | TCP 建链成功，呼叫正常。 | PBX-6U 198.51.100.6 运行正常；配合局参数见 docs/design/local-lab-peer-parameters-20261128.md。 |
| `TC-INT-008` | Siphon hold/bye | hold/恢复/BYE 均正常。 | PBX-6U 198.51.100.6 运行正常；配合局参数见 docs/design/local-lab-peer-parameters-20261128.md。 |
| `TC-INT-009` | IMS-181 终端注册 | 200 OK，S-CSCF SAR success。 | PBX-6U 198.51.100.6 运行正常；配合局参数见 docs/design/local-lab-peer-parameters-20261128.md。 |
| `TC-INT-010` | IMS 86 字冠出局 | TGW 收到扣码后号码。 | PBX-6U 198.51.100.6 运行正常；配合局参数见 docs/design/local-lab-peer-parameters-20261128.md。 |
| `TC-INT-011` | IMS 181 字冠环回 | 环回收敛，Route 已清空。 | PBX-6U 198.51.100.6 运行正常；配合局参数见 docs/design/local-lab-peer-parameters-20261128.md。 |
| `TC-INT-012` | IMS-133 第二套 IMS 对接 | 已决策启用；需补字冠/号码/认证，并把 TGW 网关 133 的 used 改为 1 后执行。 | TGW 198.51.100.41 call_gateway 133 used 需改为 1 并补路由；IMS-133 198.51.100.24:5054 realm examplevendor.com。 |

## 7. 补充业务与增值业务矩阵

补充业务 17 条 + 增值业务 8 条。当前只有无条件前转有 `sup.call_forward` 场景模板；其余以人工/半自动为主。

| 用例 ID | 名称 | 场景模板/实施方式 | 真机状态 |
|---|---|---|---|
| `TC-PBXSUP-001` | 缩位拨号-M | 待建/人工 | 未执行（仅设计/试点） |
| `TC-PBXSUP-002` | 热线服务-M | 待建/人工 | 未执行（仅设计/试点） |
| `TC-PBXSUP-003` | 修改密码-L | 待建/人工 | 未执行（仅设计/试点） |
| `TC-PBXSUP-004` | 闹钟服务-M | 待建/人工 | 未执行（仅设计/试点） |
| `TC-PBXSUP-005` | 免打扰-M | 待建/人工 | 未执行（仅设计/试点） |
| `TC-PBXSUP-006` | 无条件呼叫前转-M | sup.call_forward | 未执行（仅设计/试点） |
| `TC-PBXSUP-007` | 遇忙呼叫前转-M | sup.call_forward | 未执行（仅设计/试点） |
| `TC-PBXSUP-008` | 无应答呼叫前转-M | sup.call_forward | 未执行（仅设计/试点） |
| `TC-PBXSUP-009` | 呼叫等待-H | 待建/人工 | 未执行（仅设计/试点） |
| `TC-PBXSUP-011` | 缺席用户-L | 待建/人工 | 未执行（仅设计/试点） |
| `TC-PBXSUP-012` | 三方通话-M | 待建/人工 | 未执行（仅设计/试点） |
| `TC-PBXSUP-013` | 会议电话-L | 待建/人工 | 未执行（仅设计/试点） |
| `TC-PBXSUP-014` | 呼叫转接-M | 待建/人工 | 未执行（仅设计/试点） |
| `TC-PBXSUP-015` | 号码显示与限制-H | 待建/人工 | 未执行（仅设计/试点） |
| `TC-PBXSUP-016` | 呼叫保持-H | 待建/人工 | 未执行（仅设计/试点） |
| `TC-PBXSUP-017` | 撤销所有服务-L | 待建/人工 | 未执行（仅设计/试点） |
| `TC-PBXVAS-001` | 号码查询-H | 待建/人工 | 未执行（仅设计/试点） |
| `TC-PBXVAS-002` | 短号互拨-M | 待建/人工 | 未执行（仅设计/试点） |
| `TC-PBXVAS-003` | 指定代答-M | 待建/人工 | 未执行（仅设计/试点） |
| `TC-PBXVAS-004` | 同组代答-M | 待建/人工 | 未执行（仅设计/试点） |
| `TC-PBXVAS-005` | 一号通-M | 待建/人工 | 未执行（仅设计/试点） |
| `TC-PBXVAS-006` | 一机多号-M | 待建/人工 | 未执行（仅设计/试点） |
| `TC-PBXVAS-007` | 秘书服务-M | 待建/人工 | 未执行（仅设计/试点） |
| `TC-PBXVAS-008` | 黑白名单-M | 待建/人工 | 未执行（仅设计/试点） |
| `TC-PBXSUP-018` | 验证设备支持拍叉/摘挂机确认时长可配置功能 | 待建/人工 | 未执行（仅设计/试点） |

## 8. Web 网管矩阵

- 用例：`cases_WEB.json` 93 条，覆盖 WF01–WF133 共 82/82 功能需求、50/50 页面。
- 当前状态：设计覆盖 100%，真机仅验证了“保存即写库 + 应用通知 CSU + 一键应用”机制（.33，2026-11-27），未批量执行 93 条。
- 阻断项：登录图形验证码（需免验证码测试账号或 OCR）、写操作需 lease + 闲时窗口。
- 明细见 Excel `10_Web网管`。

## 9. 容量与稳定性矩阵

| 用例 ID | 名称 | 指标/判据 | 当前状态 |
|---|---|---|---|
| `TC-PBXMGT-007` | CSU单板 接口状态监测-H | 1. 所有用户端子空闲显示正确？<br>2. 网管页面配置/状态回读与下发一致，保存应用成功<br>3. 验收判据达标：摘机不拨号10~20s，位间不拨号10s，久叫不应60s，催挂音60s，忙音40s，拍叉时长80~300ms可配 | 未执行/部分（见执行证据） |
| `TC-PBXMGT-020` | TEU单板 接口状态监测-H | 1. 所有用户端子空闲显示正确？<br>2. 网管页面配置/状态回读与下发一致，保存应用成功<br>3. 验收判据达标：摘机不拨号10~20s，位间不拨号10s，久叫不应60s，催挂音60s，忙音40s，拍叉时长80~300ms可配 | 未执行/部分（见执行证据） |
| `TC-PBXAUX-019` | 媒体并发处理能力-H | 1. CDR记录完整<br>2. 网管页面配置/状态回读与下发一致，保存应用成功<br>3. 告警/日志生成、存储、显示与模拟场景一致<br>4. 验收判据达标：IP媒体并发最低：G711≥100路，G729/GSM/AMR各≥50路 | 未执行/部分（见执行证据） |
| `TC-PBXAUX-020` | 呼叫处理能力-H | 1. 通话记录正确<br>2. 网管页面配置/状态回读与下发一致，保存应用成功<br>3. 告警/日志生成、存储、显示与模拟场景一致<br>4. 验收判据达标：BHSA≥36万次(100次/秒)，平均时延<20ms；100对100 SIP中继每小时≥1.2万次、24h呼损<0.04% | 未执行/部分（见执行证据） |
| `TC-PBXAUX-021` | 会议处理能力-L | 1. 验证系统会议处理能力；<br>2. 网管页面配置/状态回读与下发一致，保存应用成功<br>3. 告警/日志生成、存储、显示与模拟场景一致<br>4. 验收判据达标：会议资源≥60方，单会议室最多60方，最多10个会议室 | 未执行/部分（见执行证据） |
| `TC-PBXAUX-022` | 语音特性指标-H | 1. 验证系统语音特性指标；<br>2. 网管页面配置/状态回读与下发一致，保存应用成功<br>3. 验收判据达标：摘机不拨号10~20s，位间不拨号10s，久叫不应60s，催挂音60s，忙音40s，拍叉时长80~300ms可配 | 未执行/部分（见执行证据） |
| `TC-PBXAUX-023` | 并发注册-H | 1. 抓包协议流程正确<br>2. 网管页面配置/状态回读与下发一致，保存应用成功<br>3. 告警/日志生成、存储、显示与模拟场景一致<br>4. 验收判据达标：并发注册成功且号码可正常接续 | 未执行/部分（见执行证据） |
| `TC-PBXAUX-024` | 局内呼叫建立时间-M | 1. 呼叫建立时间应＜2s<br>2. 网管页面配置/状态回读与下发一致，保存应用成功<br>3. 验收判据达标：局内呼叫建立时间<2s | 未执行/部分（见执行证据） |
| `TC-PBXAUX-028` | 稳定运行-H | 1. 各接口正常<br>2. 网管页面配置/状态回读与下发一致，保存应用成功<br>3. 验收判据达标：核心单板MTBF≥10000小时，主控/电源冗余 | 未执行/部分（见执行证据） |
| `TC-PBXAUX-029` | 网管支持的并发访问-L | 1. 可以正常操作<br>2. 网管页面配置/状态回读与下发一致，保存应用成功<br>3. 验收判据达标：网管并发访问下操作成功且配置数据一致 | 未执行/部分（见执行证据） |
| `TC-PBXAUX-030` | 话路并发能力-H | 1. 通话记录正确<br>2. 网管页面配置/状态回读与下发一致，保存应用成功 | 未执行/部分（见执行证据） |
| `TC-PBXAUX-031` | 媒体并发能力-H | 1. 通话记录正确<br>2. 网管页面配置/状态回读与下发一致，保存应用成功<br>3. 告警/日志生成、存储、显示与模拟场景一致<br>4. 验收判据达标：IP媒体并发最低：G711≥100路，G729/GSM/AMR各≥50路 | 未执行/部分（见执行证据） |
| `TC-PBXAUX-040` | 信令链路数和链路组数-H | 1. 可以正常对接<br>2. 网管页面配置/状态回读与下发一致，保存应用成功 | 未执行/部分（见执行证据） |
| `TC-PBXAUX-041` | 单块中继媒体并发-H | 1. 通话保持2分钟<br>2. 网管页面配置/状态回读与下发一致，保存应用成功<br>3. 告警/日志生成、存储、显示与模拟场景一致<br>4. 验收判据达标：IP媒体并发最低：G711≥100路，G729/GSM/AMR各≥50路 | 未执行/部分（见执行证据） |
| `TC-PBXAUX-042` | 系统中继媒体并发-H | 1. 每16个号码拨打通过一块CSU/TEU的4个E1<br>2. 网管页面配置/状态回读与下发一致，保存应用成功<br>3. 告警/日志生成、存储、显示与模拟场景一致<br>4. 验收判据达标：IP媒体并发最低：G711≥100路，G729/GSM/AMR各≥50路 | 未执行/部分（见执行证据） |
| `TC-PBXTRK-022` | 验证中国一号信令大话务量呼叫 | 1. 局间通过一号信令呼叫2W次<br>2. CDR 生成且主被叫/时长字段正确<br>3. 验收判据达标：BHSA≥36万次(100次/秒)，平均时延<20ms；100对100 SIP中继每小时≥1.2万次、24h呼损<0.04% | 未执行/部分（见执行证据） |

已有真机容量证据：

- station252 80+80 路纯呼叫：峰值 117/120 电路占用，7 次真实同抢全部重选成功，结束后 120 路空闲。
- station1 30+30 长通话：60/60 占用，出局全偶数 CIC、入局全奇数 CIC，同 CIC=0。
- 注意：这是中继电路容量与同抢证据，不等同于 SIP 注册/媒体并发、BHSA/BHCA 指标。

## 10. 执行状态与证据

| 日期 | 范围 | 用例 | 结果 | 证据 | 未验证 |
|---|---|---|---|---|---|
| 2026-11-27 | 单设备基本呼叫 10 例 | TC-CALL-001/003/005/006/007/008/011/012/013/014 | 连续 3 轮 10/10（EXEC-219/220/221） | docs/testing/sessions/2026-11-27-0045-opencode-single-device-basic-call-10.md | TC-CALL-002/004 数据漂移；TC-CALL-015 被叫拒接能力缺失 |
| 2026-11-29 | 数字信令入局（ISUP） | TC-PBXTRK-101 | PASS（partial_live_pass） | tag=digital_inbound_20261129_135555；docs/testing/sessions/2026-11-29-opencode-scenario-matrix-live.md | 被叫挂机单独流程、通话保持 |
| 2026-11-30 | SS7 双向电路同抢 | TC-PBXTRK-102 | PASS_7_COLLISIONS_HANDLED | tag=double_grab_occupied252_ring_20261130_010043；同会话文档 | 无（当前配置方向隔离 + 7 次同抢处理均验证） |
| 2026-11-30 | AssertionEngine 12 条 SIP/case-spec 回归 | TC-SIP-001~009/013/016/017 及 TC-SCN-001~003 | 首跑 11/12（TC-SIP-006 180 误判）；修正后 4/4 | docs/testing/sessions/2026-11-30-assertion-engine-live.md | TC-SIP-010/011/012/014/015/018；TC-SCN-001 optional CDR 缺失 |
| 2026-11-30 | SDP/PCMA 事务级断言 | TC-SIP-016 | 1/1 PASSED（execution 293） | 同上 | 无 |
| 2026-11-30 | CDR 话单断言 | TC-SCN-001/002 | 2/2 PASSED，各匹配 1 条独立话单 | docs/testing/sessions/2026-11-30-tc-scn-001-cdr-triage.md | 无 |
| 2026-11-30 | RTP 双向/丢包断言 | 临时用例 TC-RTP-953607877206 | PASSED（33 发/23 收，丢包 0） | docs/testing/sessions/2026-11-30-rtp-assertion-live.md | jitter、SSRC、逐 UA 明细、pcap 交叉验证 |
| 2026-11-29 | 60 路双向 CIC 并发隔离 | TC-PBXTRK-102 探针 | 60/60 占用，出局全偶、入局全奇，同 CIC=0 | docs/testing/sessions/2026-11-29-opencode-scenario-matrix-live.md | 分配方式 0/1/2 均保持方向隔离；PEERGW SSH/DB 不可达 |

## 11. 待审核问题清单

### 11.1 明确缺口/已知问题

| # | 类别 | 对象 | 问题 | 建议 |
|---:|---|---|---|---|
| 1 | 用例数据 | `TC-CALL-002/004` | 用例名与 test_steps 语义错位（久叫无应答/遇忙实际为普通互拨） | 未纳入基本呼叫基线，待修数据 |
| 2 | 能力缺口 | `TC-CALL-015` | 平台无“被叫主动拒接”动作，实测为主叫 CANCEL(487) | 需产品/插件补 reject 能力 |
| 3 | 用例数据 | `TC-PBXMGT-009/010/012/014/022/023/025/027` | CSU/TEU 单板用例需要物理端口/话机/示波器，structured steps 为空且标记 BLOCKED | 保持 blocked，不导入执行 |
| 4 | 环境 | `TC-INT-012` | TGW 198.51.100.41 call_gateway 133 used=0 且缺路由/认证 | 需先在 TGW 侧补配置再执行 |
| 5 | 执行覆盖 | `TC-SIP-010/011/012/014/015/018` | 未纳入 2026-11-30 12 条真机回归 | 建议下一轮补齐 6 条异常/头域用例 |
| 6 | 执行覆盖 | `TC-PBXTRK-101` | 被叫挂机、通话保持未验证 | 补一条被叫挂机原子流程 |
| 7 | 执行覆盖 | `FXS 板内/板间` | TC-CALL-012 未区分板内/板间 | 需按物理板位拆分两条 |
| 8 | 覆盖口径 | `92/211 名义覆盖` | 关键词命中即计数，90 个单元格只能靠需拆分的大用例命中；官方 169 条中单坐标用例仅 2 条，且 TC-PBXCALL-001 是注册容量用例、TC-PBXAUX-042 是媒体并发用例被“封锁”关键词误命中，均非严格呼叫流程用例 | 先拆分 TC-PBXCALL-011/012/013 等大用例，再按原子用例重算覆盖率；同时修正关键词误命中（设备管理/容量类用例不应映射到呼叫流程） |
| 9 | 覆盖缺口 | `8 条路径零映射` | local.fxs_ip、local.ip_fxs、trunk.digital_fxs.inbound、trunk.fxs_fxo.outbound、trunk.fxo_fxs.inbound、trunk.ip_digital.outbound、trunk.sip_fxs.inbound、trunk.sip_ip.inbound 在官方 169 条中无任何映射 | 确认这些路径是否在本次验收范围；在范围内则补原子用例，不在则显式标注“不适用” |
| 10 | 覆盖缺口 | `FXS-FXS 板内/板间` | 名义 12/12，但原子映射为 0，全部来自 TC-PBXCALL-011 等捆绑用例；且用例未注明板内/板间 | 先补板内/板间两条原子用例，再覆盖正常与异常流程 |
| 11 | 覆盖缺口 | `119 个呼叫单元格` | 官方用例未映射（详见 Excel 05/15 页） | 按优先级补原子用例，不要用大用例冒充覆盖 |
| 12 | 真机状态 | `全部路由场景` | 路由/号码变换目前以配置读取和用例设计为主，未做端到端真机验收 | 需按 route.* 逐项构造呼叫并核对线上信令与 CDR |
| 13 | 真机状态 | `补充业务 17 条` | 除场景模板试点外未批量真机执行 | 先跑无条件前转模板，再扩展到遇忙/无应答 |

### 11.2 需要人工确认的语义问题

1. **FXS-FXS 板内/板间**：PBX 语料有大量 FXS 互拨用例未注明板内/板间，当前映射为两个候选路径并标 `needs_review`；需按物理板位决定是否拆两条。
2. **同一用例多流程**：如 TC-PBXCALL-011/012/013 同时包含正常挂机、振铃取消、空号、忙、无应答、DND、未注册、缺席、封锁、受限等十余个流程；必须拆成原子用例，不能整条执行后报“通过”。
3. **观察点能力**：本局 FXS 路径不会要求“电路时隙释放”，纯数字中继路径不会要求“SIP 会话释放”；Excel 已按路径能力过滤，请确认过滤规则是否符合验收口径。
4. **未注册流程**只适用于 IP/SIP/IMS 被叫；FXS 被叫不应生成该单元格，Excel 中已过滤。
5. **路由场景真机化**：`route.*` 目前只有设计覆盖，未见端到端“线上信令实际号码 + CDR 落地号码”双证据；建议列为下一轮 P0。
6. **SIP 异常分支**：TC-SIP-010/011/012/014/015/018 未执行；其中 486/404/480 是异常流程矩阵的关键判据，建议优先补。
7. **88 条未映射不都是漏测**：其中 设备管理 32、辅助功能 26、基本呼叫 8、中继对接 6、补充业务 3、安全配置 3、系统工具 3、告警验证 3、自动总机 2、增值功能 1、路由呼叫 1。基本呼叫里的 TC-PBXCALL-002/003/005 实际是注册/注销/鉴权/OPTIONS 类协议用例，不属于呼叫路径矩阵；应归入协议矩阵，而不是硬塞进 211 格。请按 Excel `13_用例映射` 的“映射状态”列逐条判定：补坐标、转协议/配置矩阵，或标不适用。

## 12. 文件与复现

```bash
# 重新生成文档与 Excel
./venv/bin/python scripts/generate_scenario_matrix_report.py

# 机器矩阵校验与覆盖报告
./venv/bin/python scripts/scenario_matrix.py validate
./venv/bin/python scripts/scenario_matrix.py coverage \
  --cases testcase_template/cases_PBX.json \
  --cases testcase_template/cases_scenario_matrix_atomic.json \
  --format markdown
```

| 文件 | 用途 |
|---|---|
| `app/scenario_matrix/matrix.yaml` | 机器可读的固定场景目录（唯一真相源） |
| `docs/design/scenario-matrix-20261129.md` | 矩阵 V1 设计与验收规则 |
| `docs/design/scenario-matrix-coverage-pbx-20261129.md` | 官方覆盖报告（169 条口径） |
| `docs/design/test-scenario-matrix-20261130.md` | 本文档（审核版） |
| `testcase_template/test_scenario_matrix_20261130.xlsx` | 详细拆分 Excel（17 个工作表） |
| `testcase_template/cases_scenario_matrix_atomic.json` | 数字入局/同抢原子补缺用例 |
