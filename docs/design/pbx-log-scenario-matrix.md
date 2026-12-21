# PBX 日志场景映射与跨板聚合规则（全量开关真机探索）

> 日期：2026-11-29
> 设备：PBX-6U 198.51.100.6（CSU 主/备、TEU、SIU、MIU）
> 方法：持 lease，临时打开 **5 块板全部 `[Logger]` 模块**，`disp=1` 写本地文件；执行 SIP/ISUP/TUP/PRI/NO1/高并发场景后读取日志，恢复全部 conf 并释放 lease。
> 证据：CSU 12020 行（873KB）、TEU 257 行（21KB）、CSU 备 273 行；SIU/MIU 无物理用户线活动，日志为 0。

## 1. 场景对照表

| 场景 | 实际呼叫/操作 | 主要板/模块 | 关键日志样例 | 关联键 | 建议档位 |
|---|---|---|---|---|---|
| SIP 正常建立（鉴权+振铃+应答） | 489502→489501（.66 注册用户） | CSU：SCM、CRM、DSP | `407 Proxy Authentication Required` → `100/180/200`；`scm_remote_invite# uuid ... caller #489502 callee #489501` | UUID、call_id、caller/callee | minimal/signaling |
| SIP 消息不兼容/ACK 异常 | 同一 SIP 呼叫，200 后出现 `400 Bad To Header` | CSU：SCM | `SIP/2.0 400 Bad To Header`（UAS 拒绝后续 ACK/请求） | Call-ID、UUID、CSeq | signaling |
| SIP 编码不兼容/媒体失败 | UAC/UAS 使用 G.729 | CSU：SCM、CRM、DSP | `DoSecondRoute ... NORMAL_TEMPORARY_FAILURE`；`scm_local_respond code #503 param:34` | UUID、call_id、caller/callee | media + signaling |
| ISUP 正常流程 | `21@`→PEERGW `6801025` | CSU：SS7_IFC、SS7_FSM、SCM、CMM | `SS7_IFC receive isup iam(cic:134)` → `send isup acm` → `rel/rlc`；`isup_call_free` | UUID、call_id、CIC、caller/callee | signaling |
| ISUP 失败 cause | `21+216801025`（多号/异常号码） | CSU：SS7_IFC、SS7_FSM、SCM | `SS7_FSM ... isup_type:[REL] cause:34`；SIP `503` | UUID、call_id、CIC、callee_num | signaling |
| TUP 入局流程 | PEERGW→PBX，caller `606801025`，callee `670099/481004` | CSU：SS7_IFC、SS7_FSM；TEU：DSP | `SS7_IFC send tup iai` → `clf/rlg` → `tup_call_free`；TEU `app_dcm_cmd_open_channel Line[165]` | UUID、CIC、Line、时间窗 | signaling + media |
| PRI-USR 流程 | `25@`→PEERGW `6801025` | CSU：DSS1_FSM、PRI_IFC、SCM | `DSS1_FSM send setup ... E1:2,channel:2` → `pri(...cr:32771) receive setup` → `PRI ALERTING` → `release complete(cause:16)` | UUID、call_id、E1、channel、CR | signaling |
| 电路分配失败（高并发） | 70 路并发 ISUP，只有 60 空闲 CIC | CSU：CMM、SS7_FSM、SCM | `app_cmm_ss7_alloc_cic ... idle_cic:0`；`CIC RES ... cic:7168,result:0`；`code #503 param:34` | UUID、call_id、direction、CIC | signaling + CMM |
| DSP/媒体资源耗尽（高并发） | 入局 TUP/ISUP 并发 | CSU：SS7_FSM；TEU：DSP | `DSP RES ... result:0,codec:0,rtp_port:39996`；TEU `app_dcm_cmd_open/close_channel Line[N]` | UUID、Line、devno、rtp_port | media（短窗） |
| FXS/FXO 摘挂机/按键 | 需真实话机操作 | SIU/MIU/TEU/CSU：SLM、SLIC_FSM | `app_slm_offhook/onhook/key`；`SLIC_FSM[N] Sxx=>Syy` | Line[N]、时间窗 | user_line |
| NO.1/R2 | `33@` 网关 station135/136；拨号后等待≥20s | CSU：SS1_FSM、DL_FSM、SLM | `ss1_fsm_send_line_seizure` → 逐位 `ss1_fsm_send_dsp_mfc_forward digit:N` → `DSP RECV MFC BACKWARDF digit:1/3` → `SIP 183` → `LINE RECOVER`；实测 183 在拨完后约 7~8s，对端未答 | UUID、call_id、Line、station、时间窗 | signaling + user_line |
| TEU E1 链路事件 | 需 TEU E1 实际承载 | TEU：MTP2_IFC、PRI_IFC、DL_FSM | 本次仅媒体 open/close；TEU E1 未承载测试呼叫 | board、E1、slot、时间 | signaling |

## 2. 跨板聚合：同一呼叫跨 CSU + TEU

实测样例：

```text
# CSU（控制面，有 UUID/Line）
[1129 18:10:12'052] SS7_FSM[122] CALLID[-1] UUID[4010AF9066E8371F]:
  S03=>S03: DSP RES (devno:3, Line[165], result:0, codec:0, rtp_port:39996)

# TEU（媒体面，无 UUID，只有 Line）
[1129 18:10:10'258] app_dcm_cmd_open_channel: PcmTs[165] DspTs[1083] Connected
[1129 18:10:10'906] app_dcm_cmd_close_channel: Line[165] Channel[#1] Closed
```

聚合策略：

1. **强键**：UUID > SIP Call-ID > PRI(E1,CR) > SS7 CIC。
2. **桥接键**：`Line[N]` / `PcmTs[N]` + ±3 秒时间窗。
3. CSU 记录先按 UUID/call_id 建组，接口板 Line 记录挂到时间最近且 Line 相同的组。
4. 无强键/无 Line 的记录保留独立，不强行猜测。
5. 同一 UUID 跨 SIP/PRI/SS7 多板段仍合为一条呼叫链。

实现：`app/services/pbx_log/aggregate.py`；解析器对所有协议统一提取 `Line/PcmTs`。

## 3. 精确筛选字段

`pbx_log_events` 已增加独立列（迁移 `d0e1f2a3c4b5`）：

- `uuid`
- `call_id`
- `cr`
- `e1`
- `channel`
- `cic`
- `line_no`
- `call_key`
- `caller / callee`
- `board / protocol / module / level`
- `line` 原文

API 事件查询支持上述字段 + `keyword` + PostgreSQL `regex`：

```text
GET /api/pbx-log/sessions/{key}/events
    ?call_id=466
    &uuid=0007AF8FF9E31931
    &line_no=165
    &cic=7168
    &regex=app_cmm_ss7_alloc_cic.*idle_cic:0
```

## 4. 场景正则规则目录

代码：`app/services/pbx_log/rules.py`；API：`GET /api/pbx-log/rules`。

包含规则（部分）：

| 规则 ID | 用途 |
|---|---|
| `sip.invite / progress / success / failure_4xx / failure_5xx / teardown` | SIP 全流程与失败码 |
| `pri.setup / alerting / release` | PRI Q.931 |
| `isup.iam / acm / release / call_free` | ISUP |
| `tup.iai / release` | TUP |
| `no1.flow` | NO.1/R2 |
| `circuit.alloc_fail` | `idle_cic:0` / `CIC RES result:0` |
| `media.dsp_alloc_fail` | `DSP RES result:0` |
| `media.channel` | 接口板媒体通道 open/close |
| `fxs.hook / slic` | FXS/FXO 用户线 |
| `number.multi_digit` | E1 长号码/多号 |
| `signal.incompatible` | Bad To / cause34 / NORMAL_TEMPORARY_FAILURE |
| `crossboard.line` | Line/PcmTs 跨板关联 |

前端会话详情的“日志”页已支持：`call_id / UUID / Line / CIC / call_key / keyword / 场景规则 / 自定义正则`。

## 5. 分级开关建议（基于本次全量探索）

| 场景 | 推荐档位/模块 | 理由 |
|---|---|---|
| SIP 基本呼叫 | `minimal` 或 `signaling`（SCM + 必要 CRM） | SCM 足够判 INVITE/180/200/BYE/失败码 |
| PRI/SS7/TUP | `signaling`（DSS1/SS7_IFC/SS7_FSM/PRI_IFC/CMM） | 控制面完整；不需要 DEV/MDM/SLM |
| 电路分配/高并发 | `signaling` + `CMM` + `DSP`（短窗） | 必须同时看 CIC 与媒体资源 |
| FXS/FXO | `user_line`（SLM + SLIC_FSM） | SLM 才是摘挂机/按键主证据 |
| 媒体/编解码 | `media`（DSP）+ `SCM`（短窗） | DSP 噪声大，只开媒体即可 |
| 深调试/未知问题 | `diag` 或全部模块（限时） | 本次证明全量日志可定位资源耗尽，但 12k 行/短场景，长期开启不可取 |

## 6. 局限

- SIU/MIU 无真实话机摘挂机，未获得 FXS/FXO 实测行；需现场话机配合补采。
- TEU E1 未承载测试呼叫，未获得 MTP2/DL_FSM 状态变化样本。
- NO.1 接续慢：拨号按位 MFC 发送约 7s，183 在拨完后约 7~8s；**振铃/摘机判定等待至少 20~30s**，不能沿用 SIP 的 1~3s 窗口。
- 高并发场景已产生 `idle_cic:0`、`DSP RES result:0`，测试后全部呼叫已 `hupall` 清理。


## 7. TEU E1 实配与状态（2026-12-01 只读查询 + 临时日志补采）

设备库 ippbx 实配（与用户记忆一致）：

| 局向/station | 类型 | CIC 段 | 承载板位/E1 | 信令链路 |
|---|---|---|---|---|
| station1 | ISUP | 130~191（组30/31） | 主控板位4（TEU）E1-2 / E1-3 | trunk_ss7_link group2 slc1 board4 E1-3 ts16 |
| station252 | TUP | 98~127（组29） | TEU E1-1 | 同 group2（slc0 board1 E1-0 / slc1 board4 E1-3） |
| station135/136 | NO.1 | 30 CIC | 主控板位2 E1-1 / E1-2 | state_ss1_link=0，CIC 全空闲 |
| station104/197 | PRI-USR | — | CSU board1 E1-2 / E1-3 | state_pri_link=0 |

关键结论（2026-12-01 修正）：

- **TEU 只承载 E1 物理层/话务时隙**（CIC 130~191、98~127 确实在 slot4 TEU），
  `MTP2_IFC/DL_FSM/PRI_IFC` 才是 TEU 侧可采集的 E1 链路日志；
  **SS7 状态机与 `SS7_FSM/SS7_IFC` 消息日志在主控 CSU**，TEU 上本来就不会有 `SS7_IFC/SS7_FSM`，
  不能以「TEU 无 SS7 日志」判断链路故障。
- 早前「TEU 日志为 0 + CSU `SS7_IFC ERROR` = group2 链路故障」的归因**不成立**：
  实际是空局向 97/98（`ZH_No7_1/2`）及其字冠路由 45/46（`61@/62@`）按路由组 `seq` 遮蔽了
  252(TUP)/153(ISUP) 的同字冠路由（45 seq25 < 340 seq40；46 seq26 < 341 seq42），
  呼叫被送到没有中继配置的 97/98，CSU 报 `SS7_IFC ERROR`、FS 报 `Invalid Gateway`，CDR `EndDetail=658`。
- 2026-12-01 已删除 97/98 网关、45/46 路由及路由组绑定，并清理 `external_csu` 下陈旧 XML、
  `reloadxml` + `sofia profile external_csu restart`。复核：FS 不再有 ZH_No7 网关；
  `61@` 唯一命中 route340→252，`62@` 唯一命中 route341→153。
- 真实 FXS 拨 `616800112` 复核：CDR `DirOut=252`、`EndDetail=3`。**`DirOut=252` 只证明路由已正确选到 252，
  不证明链路可用**：12-02 开启 CSU 日志复测，`SS7_IFC` 报 `No siganlling link available sending message!`
  / `Unable to send IAI to DPC: 65793`，`state_ss7_link` group2 仍为 3（UI 映射：0=工作/1=断开/2=缺席/3=故障/4=测试），
  即 IAI 根本没发出去，`EndDetail=3` 是 CSU 本地「无可用信令链路」返回，不是 PEERGW 的对端原因。
  用历史已知可用的 `616800004` 复测同样 `EndDetail=3`，可排除「被叫号码 6800112 未开通」的可能。
- TEU E1 日志补采仍需在 TEU 实际承载呼叫时抓 `MTP2_IFC/DL_FSM/PRI_IFC`（与 SS7 FSM 分开看）。
- NO.1 链路正常但接续慢：MFC 逐位约 7s，SIP 183 在拨完后 7~8s；12s/30s 等待均未收到对端应答，需 PEERGW 侧真实摘机配合。
