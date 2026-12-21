# PBX/IPPBX `[Logger]` 模块开关 → 呼叫场景 → 实际日志矩阵

> 状态：只读探索结论（2026-11-28）
> 用途：为 PBX 日志采集档位、用例判定字段、证据切片提供“开关—场景—真实日志”对照。

## 0. 数据源与只读声明

| 项 | 值 |
|---|---|
| 数据源 | Elasticsearch `http://127.0.0.1:9200`（只读查询） |
| 日志索引 | `ippbx_logs-*`（含 `ippbx_logs-YYYY.MM.DD`、`ippbx_logs-`、`ippbx_logs-w3test-20260927`） |
| 会话索引 | `ippbx_call_sessions` |
| 真机时间窗 | 2026-08-12 ~ 2026-10-09（设备本地日期；`@timestamp` 为 UTC） |
| 日志文档量 | `ippbx_logs-*` 约 **1.66 亿**（查询时 166,359,413 条） |
| 会话文档量 | `ippbx_call_sessions` 约 **173 万**（查询时 1,731,148 条，索引仍在更新） |
| 代表性全日样本 | **2026-10-07**，9,815,490 条（CSU 主 6.31M / MIU 2.89M / CSU 备 0.37M / TEU 0.24M） |
| 模块聚合 | `logger_module` 共 **67** 个取值；**42.4%** 文档无 `logger_module`（2026-10-07 为 4,165,122 条） |
| 原始行样本 | 抽取 **60+** 条真实 `event.original` / `message`，覆盖 17 个模块中的 **14 个**有样本模块 |
| 设备分布 | PBX-6U 163.8M、PBX-3U 1.65M、PBX-1U 0.68M；板位 csu_master 117.0M、miu 39.9M、csu_backup 5.86M、teu 3.58M、siu 仅 5 条 |
| 补充样本 | `ippbx_logs-2026.11.28` 7 条 `BOARD[127.0.0.1]` 本地/回环样本，仅用于字段示例，不计入真机统计 |

**只读边界**：本次探索只执行 ES `_search/_count/_mapping` 查询；未写设备、未改 `[Logger]` conf、未发起呼叫、未修改其他文件、未 git commit。文中不含任何口令/token。

**口径说明**：

- `logger_module` 不是设备直接上报字段，而是 Logstash/ingest 从函数名或消息中的模块标记推断，**计数为近似值**。
- “量级”均指 **2026-10-07 单日文档数**（约 9.8M 条的全日样本），不是稳态均值。
- PRI 呼叫控制行大多没有 `logger_module`，用 `sig_proto=pri` + 消息前缀 `pri(...)` 归并；DSS1_FSM 与 PRI_IFC 的单日量无法按开关精确拆分。
- SS7 的 `SS7_FSM` 计数混入了 `app_cmm_ss7_*` 消息尾部的 `SS7_FSM[n]` 标记，真实 FSM 行需看 `ss7_fsm_*` / `*_call_free`。

---

## 1. 结论速览

1. **SCM 是 SIP 呼叫判定唯一稳定模块**：`scm_local_invite` / `scm_local_respond code #183/#200` / `scm_remote_state status_code #4xx` / `on_call_state_disconnect` / `scm_remote_bye` 均带 UUID + call_id，可直接判 INVITE→183→200→BYE 与失败码。
2. **PRI 判定价值集中在 CSU 的 PRI 行**：`pri(slot:0,E1:2,channel:N,cr:N) receive setup`、`send connect`、`receive release complete(cause:16/44/27/47)`；`cause=16` 为正常，`44/27/47` 为异常（样本中 44 占 995 条）。
3. **SS7 判定用两层**：`SS7_IFC send/receive isup iam/anm/rel` 给消息级轨迹；`isup_call_free` / `tup_call_free` 是硬终局证据。`SS7_IFC` 行本身**不带 cause**，不能单靠它判失败原因。
4. **42.4% 日志没有模块归属**，主体是 SS7/MTP3 的十六进制/`Network Indicator`/`OPC-DPC-SLS`/`std_test_send` 调试行（2026-10-07 约 4.16M 条）。这类内容只能归入 `diag`，常规档位必须避免。
5. **用户线摘挂机/按键实际由 SLM 打印，不是 SLIC_FSM**：`app_slm_onhook/offhook/key` 带 `Line[N]`，单日约 0.86M；SLIC_FSM 在样本中只有启动/停止行。`user_line` 档若只开 SLIC_FSM，可能采不到 FXS 事件。
6. **CLM / MDM / DL_FSM 在 ES 中零样本**；RCTN_FSM / SLIC_FSM / MTP2_IFC 只有生命周期或配置行。它们的“详细格式”不能凭本数据集下结论，需真机开开关后补采。
7. **`ippbx_call_sessions` 不能用于失败率**：1.73M 会话中 `has_invite=1` 仅 8 条、`has_fail=1` 仅 45 条、`has_cdr=1` 仅 3 条，SIP 标志基本未填充；判定应回原始日志。

---

## 2. 主矩阵

> 板型列：C=CSU，T=TEU，S=SIU，M=MIU；“C/T”表示两类板都可能打印，实际由拥有该 E1/端口的板打印。
> 量级列：2026-10-07 单日文档数；“≈0”表示稳态无输出，仅重启/配置时出现。

| 模块 | 板型 | 对应呼叫类型/阶段 | 实际打印示例（截断） | 关键字段 | 失败判定价值 | 建议档位 | 2026-10-07 量级 |
|---|---|---|---|---|---|---|---|
| **SCM** | C | SIP 入/出呼：INVITE、183、200、BYE、失败响应 | `scm_remote_state# uuid #[350B...], call_id #228, fsm_id #17, role:0, acc_id #977, status_code #183, re_cause:0` | UUID、call_id、fsm_id、status_code、re_cause、role | **高**：4xx/5xx + BYE + disconnect | minimal / signaling | ≈1.08M |
| **CLM** | C | 呼叫资源/许可管理（按命名推断） | ES 无样本；`CLM` 关键字 0 条 | 未知 | 未知 | 不建议默认开（待验证） | 0 |
| **CRM** | C | 呼叫开始：拨号计划/号码映射 | `app_crm_parser_dialplan: caller_orig_caller_id_number: 34081` | 主叫/被叫号码、dialplan 字段；**无 UUID** | 中：可核对号码变换，难单独关联呼叫 | 按需（signaling 可选，建议短窗） | ≈0.62M |
| **CMM** | C | SS7 CIC 分配/释放、电路群阻断 | `app_cmm_ss7_alloc_cic: direction:1, cic:130, SS7_FSM[104], idle_cic:56` | direction、cic、idle_cic、station | 中：CIC 耗尽/错配；不直接判呼叫失败 | signaling | ≈0.03M |
| **DSS1_FSM** | C | ISDN PRI 呼叫状态机（Q.931） | `sip_s01_invite: dss1_fsm_cic_req(DSS1_FSM[37]) !`（E）；`app_dss1_send_warning#station:104 index:0 link level 2 up`（W） | UUID、DSS1_FSM id、station、link level | 中高：链路 level 2/3 up/down；FSM warning 多为噪声 | signaling | 与 PRI 行合计 ≈0.11M |
| **SS7_FSM** | C | ISUP/TUP 呼叫状态机、CIC 生命周期 | `isup_call_free: UUID[000736CF2D157EA3],call_id:172, in_out:0, cic:180,modified:1`；`ss7_fsm_get_fsm# no find fsm (type:0x1503)`（W） | UUID、call_id、cic、in_out | **高**：`*_call_free` 为终局硬证据；`no find fsm` 为噪声 | signaling | ≈0.06M（含误归因） |
| **SS7_IFC** | C | SS7 网络层：ISUP/TUP 消息收发 | `SS7_IFC send isup rel(call_id:172, direction:1, cic:180,in_out:0,UUID[000736CF2D157EA3]) to fsm` | UUID、call_id、direction、cic、in_out、消息名 | 高：消息级轨迹；**无 cause** | signaling | ≈0.15M |
| **MTP2_IFC** | C/T | E1 MTP2 链路：配置、建链、开信令 | `mtp2 add link config (board:1 E1:3 slot:1,update_method:0)`；`MTP2 interface module started!`（S） | board、E1、slot、hdlc | 中：链路建立/停止；稳态无输出 | signaling（链路用例）；深调试 diag | ≈0（21 条全窗口） |
| **PRI_IFC** | C/T | E1 PRI 接口：SETUP/CONNECT/RELEASE、E1 通道 | `pri(slot:0,E1:2,channel:2,cr:44084) receive setup from fsm(callee:6800785,caller:634081,presentation_ind:0)` | UUID、E1、channel、cr、cause、presentation_ind | **高**：E1/通道/cr/cause 齐全 | signaling | 与 DSS1 合计 ≈0.11M |
| **DL_FSM** | C/T | E1 数据链路状态机（LAPD） | ES 无 `DL_FSM`/`LAPD`/`SAPI`/`TEI` 样本（0 条） | 未知 | 未知 | signaling 可保留，但预期稳态无输出 | 0 |
| **RCTN_FSM** | C | 链路重连/恢复 | `RCTN state machine initiated!` / `stopped!`（S，全窗口 2 条） | 仅生命周期 | 低：无重连细节 | 不建议单独开；diag 观察 | ≈0 |
| **SLIC_FSM** | C/T/S/M | FXS/FXO 用户线状态机 | `Slic State Machine started!` / `Slic Manage Module stopped!`（S，全窗口 6 条） | 仅生命周期 | 低：样本中无摘挂机细节 | user_line（需与 SLM 同开） | ≈0 |
| **SS1_FSM** | C | SS1/R2 随路信令：线路占用、站间链路 | `UUID[300DDEA5411176E8] dl_s01_line_seizure: ss1_fsm_cic_req(SS1_FSM[202]) !`（E） | UUID、SS1_FSM id、station、link | 高（R2 场景）：线路占用失败/链路 down | signaling（仅 SS1/R2 场景） | 6U 稳态 0；3U 全窗口 75k |
| **DSP** | C/T/S/M | 媒体：开/关通道、RTP 地址、放音、MFC、DTMF | `app_dcm_ac5033_active_rtp: Line[84], audio=[198.51.100.42:31406], fax=[0.0.0.0:0]`；`app_dcm_cmd_open_channel: Line[94] open channel[#87] SUCCESS` | Line、dsp_port、audio/fax 地址、tone type、codec | 中：可判媒体通道/RTP/放音；**噪声极大** | media（仅短窗） | ≈2.59M |
| **DEV** | C/T/S/M | 硬件/单板管理、FX 线状态同步、文件同步 | `app_dev_mgr_state_fx_line_set# Line[94] Type[1] State[1]`；`app_dev_board_notify_board_error: slot[1]`（E） | Line、Type、State、slot | 中低：`board_error` 有用；线状态与 SLM 重复 | diag（按需） | ≈0.25M |
| **MDM** | C/T/S/M | Modem/传真（按命名推断） | ES 无样本；`MDM`/`mdm_`/`modem` 均 0 条 | 未知 | 未知 | diag（待验证） | 0 |
| **SLM** | S/M（C/T 也可带） | 用户线：摘挂机、按键/DTMF、振铃、静音 | `app_slm_offhook# Line[94]`；`app_slm_key# Line[75] key 0`；`app_slm_stop_ringing# Line[72]` | Line、key、hook 状态 | **高（FXS/FXO）**：摘挂机/DTMF/振铃直接证据 | user_line | ≈0.86M |

---

## 3. 分模块真实样本与判定价值

### 3.1 SCM（SIP 信令，CSU）

```text
[D]scm_local_invite# uuid #[F00736D5DCFCE519], call_id #421, fsm_id #17, acc_id #969, cid #0, codec:51, caller_num #34073, callee_num #216800777
[D]scm_local_respond# uuid #[F00736D5DCFCE519], call_id #421, fsm_id #17, code #183, dsp_port #40012, dsp_slot #0, codec:51, param:0!
[D]scm_remote_state# uuid #[350B2EB36BB3FD00], call_id #228, fsm_id #17, role:0, acc_id #977, status_code #183, re_cause:0, remote_port:30198!
[D]scm_remote_state# uuid #[F50B2EA5F2055898], call_id #841, fsm_id #175, role:0, acc_id #982, status_code #487, re_cause:0, remote_port:30420!
[D]on_call_state_disconnect ## uuid #[350B2EADB8CFFE58], call_id #546, acc_id #984, local recv bye, status_code #200
[D]scm_remote_bye# uuid #[F50B2EACC35B3CB0], call_id #350, acc_id #973, re_cause:16, re_text:"NORMAL_CLEARING"!
```

- **可直接判**：`status_code` 的 200/183/180 为正常进展；480/486/487/503 为失败响应（2026-10 全月计数：487=3626、503=1033、486=186、480=34）。
- **可判终局**：`on_call_state_disconnect` 的 `local recv bye/local send bye` + `status_code #200`；`scm_remote_bye` 的 `re_cause:16` 为正常释放。
- **关联键**：`UUID` 跨 SCM/PRI/SS7 复用；`call_id` 只在单板/单进程内有意义。
- **注意**：`sip_code` 字段只覆盖部分行（`scm_local_respond code #183` 解析为 `sip_code=183`，部分 `scm_remote_state` 解析为 `sip_code=487`）；判定应以 `message` 中的 `code #` / `status_code #` 为准。

### 3.2 CRM（拨号计划，CSU）

```text
[D]app_crm_parser_dialplan: caller_orig_caller_id_number: 34081
[D]app_crm_parser_dialplan: caller_destination_number: 256800785
```

- **价值**：核对主叫号码、被叫号码、号首/前缀变换。
- **局限**：行内没有 UUID/call_id，不能单独关联呼叫；只能按时间窗 + 号码匹配。单日约 62 万条，长期开启性价比低。

### 3.3 CMM（SS7 CIC/电路管理，CSU）

```text
[D]app_cmm_ss7_set_lcgb# station[001] startcic[180] cnt[01] cgb[open], type:1[HW]!
[D]app_cmm_ss7_alloc_cic: direction:1, cic:130, SS7_FSM[104], idle_cic:56
[D]app_cmm_ss7_free_cic: direction:1, cic:180, SS7_FSM[100], idle_cic:55
```

- **价值**：CIC 分配/释放、空闲 CIC 数、电路群阻断（LCGB）。可用于 SS7 资源耗尽、CIC 错配、反复阻断的辅助判断。
- **注意**：`SS7_FSM[n]` 是 FSM 实例号，不是模块名；不要把该行误判为 `SS7_FSM` 模块日志。

### 3.4 DSS1_FSM（ISDN PRI 状态机，CSU）

```text
[E]UUID[10073EB69C144D70] sip_s01_invite: dss1_fsm_cic_req(DSS1_FSM[37]) !
[W]dss1_fsm_get_fsm# no find fsm (type:0x1325)
[W]app_dss1_send_warning#station:104 index:0 link level 2 up
[W]app_dss1_send_warning#station:104 index:0 link level 3 up
```

- **价值**：`link level 2/3 up/down` 可直接判 PRI 链路层/网络层通断；`dss1_fsm_cic_req` 表示呼叫建立时向 DSS1 申请 CIC。
- **噪声**：`dss1_fsm_get_fsm# no find fsm` 在 2026-10 有 14,210 条，常见于呼叫释放后消息到达，不能直接判产品失败。
- **PRI 呼叫本体**：SETUP/CONNECT/RELEASE 行不带 `logger_module`，见 3.8 PRI_IFC。

### 3.5 SS7_FSM（ISUP/TUP 状态机，CSU）

```text
[W]ss7_fsm_get_fsm# no find fsm (type:0x1503)
[D]isup_call_free: UUID[000736CF2D157EA3],call_id:172, in_out:0, cic:180,modified:1
[D]tup_call_free: UUID[F00736CF09EDCA02],call_id:140, in_out:0, cic:4,modified:1
```

- **价值**：`isup_call_free` / `tup_call_free` 是 SS7 呼叫释放的**硬终局证据**（设计文档已约定）；`cic` 可与 `SS7_IFC` 的 CIC 对齐。
- **噪声**：`ss7_fsm_get_fsm# no find fsm` 在 2026-10 有 105,015 条，约每呼一条，属释放后迟到消息，不能作为失败判据。
- **注意**：本数据集里 `SS7_FSM` 的 6 万/日计数主要来自 `app_cmm_ss7_*` 尾部标记，真实 FSM 行远少于该数。

### 3.6 SS7_IFC（SS7 消息接口，CSU）

```text
[D]SS7_IFC send isup rel(call_id:172, direction:1, cic:180,in_out:0,UUID[000736CF2D157EA3]) to fsm
[D]SS7_IFC receive isup iam(call_id:182, direction:1, cic:190,in_out:0,UUID[D00736D4234BB3E5], caller:634079, callee:6800783) from fsm
[D]SS7_IFC send tup anm(call_id:139, direction:252, cic:10,UUID[A00736D308BDA34A]) to fsm
[D]SS7_IFC receive tup clf(call_id:140, direction:252, cic:4,UUID[F00736CF09EDCA02]) from fsm
```

- **价值**：消息级轨迹（IAM/ACM/ANM/REL/RLG/CLF/CBK），可判“消息是否发出/收到”、CIC 是否正确、方向是否匹配。
- **局限**：**不带 cause code**；失败原因需结合 `isup_call_free`、DSS1/PRI cause、CDR EndReason 或业务侧结果。
- **量级**：单日约 15 万条；是 signaling 档中可接受的核心量。

### 3.7 MTP2_IFC（E1 MTP2 链路，CSU/TEU）

```text
[S]MTP2 interface module initiated!
[S]MTP2 interface module started!
[D]mtp2 add link config (board:1 E1:3 slot:1,update_method:0)
[D]mtp2 create link(board:1 hdlc:97,update:method:0)
[D]mtp2 open signaling E1:97 sucess
[S]MTP2 interface module stopped!
```

- **价值**：确认 MTP2 模块加载、E1 建链、信令打开；`stopped!` 可判链路/进程异常。
- **局限**：全窗口仅 21 条 MTP2 行，**没有稳态 LSSU/FISU/align/SaBits 等二层细节**；本数据集无法给出这些格式。
- **噪声关联**：无 `logger_module` 的 4.16M/日 MTP3 十六进制行（`Network Indicator` / `OPC-DPC-SLS` / `[ 81 ]` / `std_test_send`）与 SS7/MTP 调试相关，应归入 diag，不要与 `signaling` 混在一起。

### 3.8 PRI_IFC（E1 PRI 接口，CSU/TEU）

```text
[D]pri open signaling E1:2 sucess,fd:8
[D]pri(slot:0,E1:2,channel:2,cr:44084) receive setup from fsm(callee:6800785,caller:634081,presentation_ind:0)
[D]UUID[F00736D5DCFCE519],E1:2,channel:2,cr:44084,send alerting to fsm
[D]UUID[600736D1FAEC0155],E1:2,channel:1,cr:44083,send connect to fsm
[D]UUID[600736C85FACB53E],E1:2,channel:3,cr:44079,receive release complete(cause:16) from fsm
[D]UUID[D00736C5EF3A2B7F],E1:2,channel:3,cr:44077,send release(cause:44) to fsm
[D]pri call(UUID[...],E1:2,call index:2) free
```

- **价值**：**PRI 场景最高**。`E1/channel/cr` 是关联键，`cause` 是失败判据；`setup/alerting/connect/release/release complete` 构成完整呼叫流。
- **cause 分布（2026-10）**：16（正常释放）345,692；44（无可用电路/资源）995；27（目的不可达）10；47（资源不可用）10。
- **注意**：`cr` 会回绕，跨 90 秒复用需切段；`E1` 由拥有该 E1 的板打印（CSU 的 E1:2 与 TEU 的 E1:0 不要混）。

### 3.9 DL_FSM（E1 数据链路，CSU/TEU）

- **ES 证据**：`DL_FSM`、`LAPD`、`SAPI`、`TEI` 关键字均为 **0 条**；没有可引用的真实样本。
- **推断**：按命名应为 E1 LAPD 数据链路状态机，通常与 `MTP2_IFC`/`PRI_IFC` 成对出现；本数据集历史开关下未产生可识别日志。
- **建议**：`signaling` 档保留开关，但不要把它当作主要判据；需要 LAPD 细节时在维护窗口开 `diag` 并补采。

### 3.10 RCTN_FSM（链路重连，CSU）

```text
[S]RCTN state machine initiated!
[S]RCTN state machine stopped!
```

- **ES 证据**：全窗口仅 2 条，均为生命周期，没有重连过程、次数、原因。
- **价值**：只能确认模块加载/停止；不能判“重连是否成功”。重连判定应结合 `app_dss1_send_warning link level up/down`、`MTP2 interface module started/stopped` 与呼叫恢复情况。

### 3.11 SLIC_FSM（FXS/FXO 用户线状态机，CSU/TEU/SIU/MIU）

```text
[S]Slic State Machine initiated!
[S]Slic State Machine started!
[S]Slic Manage Module started!
[S]Slic State Machine stopped!
[S]Slic Manage Module stopped!
```

- **ES 证据**：全窗口仅 6 条，均为启动/停止；**没有摘挂机、振铃、DTMF 的 SLIC 明细**。
- **关键发现**：同一时间窗内，MIU 的摘挂机/按键事件实际由 `app_slm_*` 打印（见 3.17）。因此 `user_line` 档若只开 `SLIC_FSM`，在本数据集对应的设备版本上可能采不到用户线事件。
- **建议**：`user_line` = `SLIC_FSM` + `SLM`；若设备版本确实由 SLIC_FSM 打印明细，再按实测裁剪 SLM。

### 3.12 SS1_FSM（SS1/R2 随路信令，CSU）

```text
[E]UUID[300DDEA5411176E8] dl_s01_line_seizure: ss1_fsm_cic_req(SS1_FSM[202]) !
[W]app_ss1_send_warning#station:243 index:0 link  down
[W]app_ss1_send_warning#station:244 index:0 link  down
```

- **价值**：R2/SS1 场景的线路占用失败（`dl_s01_line_seizure`）与站间链路 down 可直接判异常。
- **局限**：只在 PBX-3U 样本中出现（2026-09-28/29），PBX-6U 稳态为 0；`SS1_FSM[202]` 是 FSM 实例号，不是模块名。
- **建议**：仅 SS1/R2 中继用例开；普通 SIP/PRI/SS7 回归不需要。

### 3.13 DSP（媒体/通道，CSU/TEU/SIU/MIU）

```text
[D]app_dcm_cmd_open_channel: Line[94] open channel[#87] SUCCESS
[D]app_dcm_cmd_open_channel: PcmTs[599] DspTs[1095] Connected
[D]app_dcm_ac5033_active_rtp: Line[84], audio=[198.51.100.42:31406], fax=[0.0.0.0:0]
[D]app_dcm_ac5033_active_rtp: Line[84], Success [#0, #10]
[D]app_dcm_switch_media_addr_1: ip_addr[198.51.100.42]
[D]app_dcm_cmd_play_tone: Line[94] tone type [130e]
[D]app_dcm_event_recv_mfc_backward: Line[162] recv MFC R2 BACKWARD digit[1]
```

补充（2026-11-28 本地/回环样本，`BOARD[127.0.0.1]`，仅字段示例）：

```text
[D]on_call_sdp_audio_created: call_id #242, dsp_codec:51, codec_u16:51, dsp_port:40012, unhold:1, rtp_tmp:198.51.100.42
[D]uuid #[E0070478D5890E53], call_id : 242
    remote_ip : 198.51.100.42:30028, audio_type : 4, audio_payload : 97, dtmf_payload : 101, dsp_port : 40012, media_dir : sendrecv
    AMR -> octet_align : 1
```

- **价值**：开/关通道成功失败、RTP 收发地址、DSP 端口、编解码/AMR octet-align、放音/MFC/DTMF。可判单通、无音、编解码协商、MFC 后向 digit。
- **噪声**：单日约 259 万条，是最大噪声源之一（`app_dcm_event_recv_cid_dtmf` 64.6 万、`play_tone` 46.6 万、`active_rtp` 42.3 万）。**只建议在媒体用例的短窗口开启**，不要与 `SLM`/`DEV` 长开叠加。
- **板型**：MIU 1.78M/日、CSU 主 0.30M、CSU 备 0.27M、TEU 0.24M；TEU/MIU 的 `Line[N]` 与用户线端口对应。

### 3.14 DEV（硬件/单板管理，全板型）

```text
[D]app_dev_mgr_state_fx_line_set# Line[94] Type[1] State[1]
[D]app_dev_syncdev_scan:765
[D]app_dev_rsync_run:167  rsync result:0
[E]app_dev_board_notify_board_error: slot[1]
[E]server_thread: slot[1] disconnected !
```

- **价值**：`board_notify_board_error` / `server_thread disconnected` 可判单板通信/硬件异常；`syncdev_scan`/`rsync` 可判同步任务。
- **噪声**：`app_dev_mgr_state_fx_line_set` 单日 24.9 万，与 `SLM` 的摘挂机状态重复；常规回归不建议开。
- **建议**：`diag` 或“硬件/链路故障”专项短窗。

### 3.15 MDM（Modem/传真）

- **ES 证据**：`MDM`、`mdm_`、`modem` 关键字均 **0 条**；没有真实样本。
- **唯一相关字段**：DSP 的 `active_rtp` 行有 `fax=[0.0.0.0:0]`，但这是媒体通道的传真地址字段，不代表 MDM 模块日志。
- **建议**：`diag` 中保留开关，待真机传真/Modem 用例补采后再定格式；当前不能作为判据。

### 3.16 SLM（用户线模块，SIU/MIU 为主）

```text
[D]app_slm_offhook# Line[94]
[D]app_slm_onhook# Line[72]
[D]app_slm_key# Line[75] key 0
[D]app_slm_stop_ringing# Line[72]
[D]app_slm_set_call_state# Line[88]
[D]app_slm_line_mute# Line[94]
```

- **价值**：`Line[N]` + 摘挂机/按键/振铃/静音，是 **FXS/FXO 用户线用例的最直接证据**；`key N` 可判 DTMF。
- **量级**：单日约 86.2 万，其中 `app_slm_key` 61.4 万（每次按键都打），是 user_line 档的主要噪声。
- **板型**：本数据集 99.99% 在 MIU；SIU 无业务（全窗口仅 5 条连接/错误），CSU/TEU 带 FXS 时理论也可打印，但无样本。

---

## 4. 分级开关建议

> 档位名沿用仓库 `app/services/pbx_log/logger_conf.py` 的 `PROFILE_MODULES`，但依据 ES 证据补充了“实际打印模块”和噪声提示。
> 量级为 2026-10-07 单日近似值，按 `logger_module` 前缀归并；不同业务日会波动。

### 4.1 档位定义

| 档位 | 开哪些模块（按板型） | 适用用例 | 单日量级（近似） | 噪声/注意 |
|---|---|---|---|---|
| **minimal** | CSU：`SCM` | 纯 SIP 呼叫：注册、INVITE/183/200/BYE、4xx/5xx 失败码 | ≈1.08M（CSU） | SCM 本身量大但不可省；不含 PRI/SS7/用户线 |
| **signaling** | CSU：`SCM` `DSS1_FSM` `PRI_IFC` `SS7_FSM` `SS7_IFC` `MTP2_IFC` `DL_FSM` `RCTN_FSM` `CMM`；TEU：`MTP2_IFC` `PRI_IFC` `DL_FSM` | PRI/SS7 中继、E1 链路、CIC 资源、呼叫失败原因 | ≈1.4M（不含 CRM）；含 CRM ≈2.0M | `CRM` 0.62M/日且无 UUID，建议按需短窗；`ss7_fsm_get_fsm` 噪声约 105k/月；MTP2 稳态几乎无输出 |
| **user_line** | CSU/TEU/SIU/MIU：`SLIC_FSM` + `SLM` | FXS/FXO 摘挂机、DTMF、振铃、端口故障 | ≈0.86M（活跃 MIU） | SLM 的 `app_slm_key` 占 61.4万/日；SLIC_FSM 在本数据集只有生命周期行，不能单独依赖 |
| **media** | CSU/TEU/SIU/MIU：`DSP` | 单通/无音、RTP 地址、编解码/AMR、放音、MFC | ≈2.59M | 最大噪声源之一；只开短窗，且尽量限定单板/单 Line |
| **diag** | 全模块：signaling + user_line + media + `DEV` `MDM` `CLM` + 未归因 MTP3 调试行 | 硬件/链路疑难、模块加载、深度协议、传真/Modem | ≈9.8M（全日总量） | 含 4.16M 未归因十六进制/`Network Indicator`/`std_test_send`；仅维护窗口，必须限时 |

### 4.2 用例 → 推荐档位

| 用例/问题 | 推荐档位 | 必看模块/字段 |
|---|---|---|
| SIP 呼叫不通、失败码分类 | `minimal` | `SCM`：`status_code #4xx/#5xx`、`on_call_state_disconnect`、`scm_remote_bye re_cause` |
| SIP 正常呼叫回归 | `minimal` | `SCM`：`local_invite`→`local_respond #183/#200`→`disconnect #200` |
| PRI/ISDN 中继异常 | `signaling` | `PRI_IFC`：`E1/channel/cr/cause`；`DSS1_FSM`：`link level 2/3 up/down` |
| SS7/ISUP 中继异常 | `signaling` | `SS7_IFC`：IAM/ANM/REL；`SS7_FSM`：`isup_call_free`；`CMM`：CIC |
| E1 链路故障（LOS/LOF/闪断） | `signaling` + 短窗 `diag` | `MTP2_IFC` started/stopped、`mtp2 add link config`；`RCTN_FSM` 生命周期；补 `diag` 看 MTP3 |
| FXS 摘挂机/DTMF/振铃 | `user_line` | `SLM`：`Line[N] onhook/offhook/key/stop_ringing` |
| FXO 模拟中继异常 | `user_line` | `SLM` 的 `Line[N]` 摘挂机/振铃；MIU 板 |
| 单通/无音/编解码 | `media` + `minimal` | `DSP`：`active_rtp audio/fax`、`open_channel`、`codec`；`SCM`：SDP/200 |
| 传真/Modem | `diag` | `MDM`（当前无样本，待验证）+ `DSP` 的 `fax=` 字段 |
| 单板/硬件/通信异常 | `diag` | `DEV`：`board_notify_board_error`、`server_thread disconnected` |
| 资源耗尽/CIC 泄漏 | `signaling` | `CMM`：`alloc_cic/free_cic/idle_cic`、`set_lcgb` |

### 4.3 与现有 profile 的差异建议

1. **`minimal`**：现有实现含 `DSS1_FSM`/`SS7_FSM`，更适合“信令最小集”；若严格定义为“SIP 呼叫”，可只保留 `SCM`，把 PRI/SS7 放到 `signaling`。
2. **`signaling`**：现有含 `CLM`/`CRM`。证据显示 `CRM` 单日 62 万且无 UUID，`CLM` 零样本；建议将 `CRM` 改为按需（或单独 `routing` 档），`CLM` 保留但标注“待验证”。
3. **`user_line`**：现有只有 `SLIC_FSM`。证据显示摘挂机/按键在 `SLM`，建议改为 `SLIC_FSM + SLM`，并提示 `app_slm_key` 噪声。
4. **`media`**：现有只有 `DSP`，方向正确；但 `DSP` 单日 259 万，建议在采集器中加“单板 + 时间窗 + Line 过滤”，不要全板长开。
5. **`diag`**：现有含 `DEV`/`MDM`/`SLM`，但未显式区分“未归因 MTP3 调试行”；建议在 diag 说明中标注这部分是最大噪声（4.16M/日），并限时。

---

## 5. 证据与局限

### 5.1 已确认的事实

- 2026-10-07 全日 9,815,490 条；`logger_module` 有值 5,650,368 条（57.6%），无值 4,165,122 条（42.4%）。
- 单日模块量（按前缀归并）：SCM 1,081,775；CRM 621,833；CMM 30,663；DSP 2,591,992；SLM 862,140；DEV 248,925；SS7_IFC 150,116；SS7_FSM 60,241；`sig_proto=pri` 113,324；`app_msg` 2,683。
- SIP 失败码（2026-10 全月）：487=3,626；503=1,033；486=186；480=34；200=2,296,656；183=578,608；180=217,787。
- PRI cause（2026-10 全月）：16=345,692；44=995；27=10；47=10。
- SS7 消息（2026-10 全月）：ISUP iam 108,831 / acm 108,887 / anm 108,945 / rel 108,950；TUP iam 104,994 / acm 105,043 / anm 105,073 / clf 105,002 / rlg 105,084；`isup_call_free` 108,862、`tup_call_free` 105,117。
- `ss7_fsm_get_fsm# no find fsm` 105,015 条；`dss1_fsm_get_fsm# no find fsm` 14,210 条（均为 W，释放后迟到消息，非直接失败判据）。
- 板位量级（2026-10-07）：csu_master 6.31M、miu 2.89M、csu_backup 0.37M、teu 0.24M、siu 0（全窗口仅 5 条连接/错误）。

### 5.2 限制与不能下的结论

1. **长行截断/多行拼接**：ES 中可见 `S7_FSM`、`S7_IFC`、`BOARD[...] DEV[...]` 被截断或重复拼接的样本（如 `S7_FSM` 是 `SS7_FSM` 被截断）。这会带来模块名误归因和字段丢失；本矩阵的“量级”只能作相对参考。
2. **`logger_module` 是推断字段**：42.4% 文档没有该字段；PRI、MTP2、SS7 底层十六进制行大量缺失。不能用“某模块 0 条”直接断言“该模块不打印”，只能说明“本数据集未捕获到可识别行”。
3. **历史数据不是受控实验**：2026-08/09/10 各阶段开关状态不同（例如 8 月 CSU 多模块开启、10 月部分关闭），同一模块在不同日期的量不可直接比较。
4. **CLM/MDM/DL_FSM 零样本**：无法给出真实格式、字段、失败判据；相关行在矩阵中明确标注“待验证”，不得当作已实现能力。
5. **`ippbx_call_sessions` 标志位基本未填充**：约 173 万条会话中 `has_invite=1` 仅 8 条、`has_200=0`、`has_bye=1` 33 条、`has_fail=1` 45 条、`has_cdr=1` 3 条、`end_reason` 仅 1 条。该索引只能用于 UUID/板位/CIC 分组，不能用于失败率或通过率。
6. **SIU 无业务样本**：全窗口仅 5 条（连接/断开/board error），没有用户线呼叫；SIU 的 SLIC/SLM 行为需另采。
7. **2026-11-28 的 7 条 `BOARD[127.0.0.1]` 是本地/回环样本**，不是 30.66 真机；仅用于展示 `on_call_sdp_audio_created`、`@@@@@ AUDIO @@@@@`、`res_pjsip_call_reinvite2` 等字段，不参与统计。
8. **真机当前状态未知**：设备 `[Logger]` 当前全关，ES 最新真机数据止于 2026-10-09；本矩阵不能代表“现在开开关后一定打印同样内容”，需按 `docs/design/pbx-log-module-design.md` 的维护窗口流程补采验证。
9. **时区**：设备日志行为本地时间（+8），`@timestamp` 为 UTC；本矩阵的时间窗按 `@timestamp` 统计，跨日边界可能与设备本地日期差 8 小时。
10. **隐私/凭据**：本次未读取、未输出任何密码/token；样本中的 IP、号码为实验室数据。

---

## 6. 建议的下一步（只读/低风险）

1. 在维护窗口按 `user_line`（`SLIC_FSM + SLM`）和 `signaling`（`SCM + PRI/DSS1 + SS7 + MTP2/DL + CMM`）各采一个短窗，重点补 **CLM、MDM、DL_FSM、RCTN_FSM、SLIC_FSM 明细**。
2. 对 `MTP2_IFC`/`DL_FSM` 单独做一次 E1 断链/恢复，确认是否产生 `LSSU/FISU/align/SaBits` 或 LAPD 帧日志；当前 ES 无此类样本。
3. 用同一 UUID 同时抓 `SCM` + `PRI_IFC` + `SS7_IFC` + `SS7_FSM`，验证跨模块 UUID 关联和 `isup_call_free` 终局判定。
4. 在采集器中按 `logger_module` 前缀 + `Line[N]`/`E1/channel/cr`/`cic` 做二次过滤，避免 `DSP`/`SLM`/未归因 MTP3 三类噪声淹没证据。

---

## 4. 主控槽位与接口板/日志目标 IP（2026-11-29 真机）

> 说明：接口板日志不能直接从 181 取，必须经主控 SSH 跳板；主控槽位变化时，
> 跳板可达的接口板管理网也变。以下为 30.66 机框实测（`atca-get-board-id` 0-based）。

| 主控槽位 | 主控 board id | 主控背板地址 | 接口板 SSH 管理网 | 接口板 syslog `[Logger] addr` |
|---|---|---|---|---|
| slot1（当前 active） | 0 | `198.51.100.16` | `198.51.100.4~106` | 统一 `198.51.100.16` |
| slot2（当前 backup） | 1 | `198.51.100.17` | `198.51.100.5~106` | 统一 `198.51.100.17` |

实测：
- slot1 主控 `30.66` 经跳板可 SSH `13.104/105/106`，`12.104/105/106` 不可达；
- slot2 备份经 `13.102` 跳板只能 SSH `12.104/105/106`，`13.104/105/106` 不可达；
- 板位：TEU id3→slot4、SIU id4→slot5、MIU id5→slot6（0-based id + 1）。
- **不要把背板 syslog 源网段当作 SSH 管理地址**：SSH 管理网与 syslog 源网段不同。

平台实现：`probe.line_card_hosts_for_slot(slot)` / `backplane_addr_for_slot(slot)`，
`probe_device` 读取主控 `atca-get-board-id` 后动态选择；`pbx_log_line_card_hosts` 仅作人工覆盖。

## 5. 6U→PEERGW 实际字冠与呼叫日志（2026-11-29 真机）

> 设备当前 `route_list` 与 `call_gateway` 实际值（与早期文档 61~65 不同，**以设备库为准**）。
> 呼叫由主控 FreeSWITCH `fs_cli originate` 发起，日志 `[Logger] disp=1` 采集，未重启守护进程。

| 方向/信令 | 实际字冠/路由 | 网关/station | 状态 | 实测日志 |
|---|---|---|---|---|
| 6U→PEERGW ISUP | `21@`（PEERGW_ISUP_出局） | station1 `isup_peergw_1` | used=1；60/120 CIC 空闲 | `SS7_IFC receive isup iam ... cic:130`；`send isup rel`；`isup_call_free`；`SS7_FSM S05=>S00 isup_type:[REL] cause:34`；SIP 侧 `503` |
| 6U→PEERGW TUP | `77@`（TUP_出局_PEERGW） | station252 `TUP_peergw_252` | used=1；120/120 CIC 空闲 | `SS7_IFC send tup iai ... callee=670099`（入局）；`send tup clf`；`tup_call_free` |
| 6U→PEERGW PRI-USR | `25@`（PRI出局-1） | station104 `PRI_USR_OUT_PEERGW_104` | used=1；board1 E1-2 state=0 | `DSS1_FSM[1] ... send setup ... slot:0,E1:2,channel:1`；`pri(...cr:32770) receive setup`；`PRI ALERTING`；`receive release complete(cause:16)` |
| 6U→PEERGW PR I-NET | 未测 | station230/231 | 231 board3/4 有故障 | — |
| 6U→PEERGW NO.1 | `33@`（NO.1出局_peergw） | station135 | used=1（链路未测） | — |
| 6U→PEERGW SIP | `65@`（历史）/ 网关19 | `SIPpeergw` | **used=0** | 当前不可用 |

**实测呼叫样例（脱敏）**：

```text
# ISUP 21+6801025：IAM→ACM→(取消)→REL/RLC
SS7_IFC receive isup iam(call_id:105, direction:1, cic:132,in_out:0,UUID[B0078E0D08599841], caller:481004, callee:6801025) from fsm
SS7_IFC send isup acm(call_id:105, direction:1, cic:132,in_out:0,UUID[B0078E0D08599841]) to fsm
SS7_FSM[5] CALLID[399] UUID[B0078E0D08599841]: S05=>S06: isup_type:[ACM], direction:1, cic:132

# PRI 25+6801025：SETUP→ALERTING→DISCONNECT/RELEASE COMPLETE cause16
DSS1_FSM[2] UUID[E0078E11B22C308F] send setup,caller num:481004,callee num:6801025,slot:0,E1:2,channel:2
UUID[E0078E11B22C308F],pri(slot:0,E1:2,channel:2,cr:32771) receive setup from fsm(callee:6801025,caller:481004)
DSS1_FSM[2] ... PRI ALERTING
UUID[E0078E11B22C308F],E1:2,channel:2,cr:32771,receive release complete(cause:16) from fsm
```

**判定价值**：
- ISUP：`SS7_IFC` 给消息轨迹（IAM/ACM/REL/RLC），`isup_call_free` 硬终局；`REL cause` 在 `SS7_FSM` 行。
- PRI：`DSS1_FSM` 给 SETUP/ALERTING/RELEASE 阶段，`pri(...)` 行给 E1/channel/cr/cause，二者同 UUID 关联。
- TUP：入局可见 `tup iai/clf/rlg`，`tup_call_free` 终局。
- 未接通/取消会产生 `SIP 487` + `REL cause:16/34` 等组合，验证器需按期望失败/正常释放区分。

## 6. PEERGW IP 账户注册（2026-11-29 真机，重要更正）

> 更正：PEERGW 不只支持 E1/SS7 中继，**也接受 SIP IP 账户注册**。早期矩阵把
> `SIPpeergw` 网关 19 `used=0` 当成“PEERGW IP 不可用”是错误结论；网关 19 只是
> PBX 侧的 SIP 中继配置，和 PEERGW 的 IP 账户注册是两件事。

| 项 | 实测值 |
|---|---|
| PEERGW SIP 注册服务器 | `198.51.100.10:5060`（UDP） |
| IP 用户号段 | `6801025-6802080`、`6804000-6804096` |
| 注册方式 | `REGISTER` → 401 挑战 → 带 Digest 的 `REGISTER` → 200 OK；Expires 86400 |
| 实测注册 | `6801025` 注册在 `198.51.100.43:5060`：`401 → 200` |
| 硬规则 | 注册号=被叫号；注册端口=接听端口；REGISTER 必须带目标地址 `198.51.100.10:5060` |

### 6.1 PBX→PEERGW→注册 IP 账户

PBX CSU 经 ISUP 呼叫 `6801025`（`sofia/gateway/isup_peergw_1/6801025`）：
- PBX 侧：`SS7_IFC receive isup iam(cic:134, callee:6801025)` → `send isup acm` → `REL/RLC`、`isup_call_free`。
- PEERGW 将 INVITE 投递到注册 Contact `198.51.100.43:5060`；SIPp UAS 收到 `INVITE sip:6801025@198.51.100.43:5060`，回 `180/200/ACK`。
- 结论：PEERGW IP 账户注册链路真实可用，可作为“无 E1 被叫”的 PEERGW 侧端点。

### 6.2 PEERGW 注册 IP 账户→PBX（入局）

注册账户 `6801025` 从 `198.51.100.43:5060` 拨 `32481004`（6局→6U ISUP 字冠 `32`）：
- PBX 侧命中入局 ISUP：`SS7_IFC send isup iam(call_id:107, direction:1, cic:131, in_out:1, caller=606801025, callee=481004)`；
- PBX 内 `scm_local_invite` / `scm_remote_invite` / `180` / `487`（测试 UAC 超时释放）；
- 证明 PEERGW IP 账户可作为入局主叫，产生 CSU SS7/SCM 日志。

### 6.3 结论更新

- PEERGW IP 账户注册可用于：无 E1 硬件时的 SIP 被叫/主叫、PEERGW 入局/出局日志生成。
- 6局→6U 入局字冠实测 `32`（ISUP）可用；`31`(TUP)/`34`(PRI)/`35`(PRI-NET) 待分别验证。
- `SIPpeergw` 网关 19 的 `used=0` 只影响 PBX 主动 SIP 中继出局，不影响 PEERGW 自身 IP 账户注册/呼叫。
