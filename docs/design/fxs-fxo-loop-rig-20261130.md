# FXS 模拟用户自动化测试方案（MIU 自带 FXO 环回）

> 日期：2026-11-30
> 被测设备：PBX-6U（198.51.100.6），MIU 位于 board 6
> 物理条件：MIU 的 FXO 0-9 口 ↔ 本板 FXS 16-25 口（10 对铜线直连）
> 状态：**P0 摸底 + P1 落地完成**（2026-11-30）；P0 报告见 `docs/testing/sessions/2026-11-30-fxs-fxo-loop-rig-p0.md`；
> P1 代码 `app/services/analog_loop/`、CLI `scripts/analog_rig.py`、验证器 `app/services/verifiers/analog_line.py`、用例 `testcase_template/cases_analog_rig.json`
> 相关：`docs/testing/TESTING_POLICY.md`、`docs/device_lease.md`、`references/experts/sipp-expert/`

---

## 0. 一句话方案

把 **FXO 口当"机器人话机"**：FXO 摘机=用户摘机、FXO 发 DTMF=用户按键拨号、FXO 对铃流摘机=用户应答、FXO 挂机=用户挂机；
把 **FXS 口当被测对象**：它看到的永远是"一部真实话机"。
再配一对 IP 侧测试 UA（SIPp / pjsua2），用 **两通互相耦合的呼叫** 把话路接起来——
第一通把呼叫送到/取自 FXS，第二通由 FXO/FXS 的物理动作触发、由测试 UA 应答。
这样"拨号→振铃→应答→通话→挂机"全链路可无人值守执行，且判定证据可落到 `state_line` + CDR + SIP 报文 + 音频能量四处。

---

## 1. 设备与模拟中继现状（2026-11-30 实测快照）

### 1.1 机框与单板

| 板位 | 类型 | 状态 | 说明 |
|---|---|---|---|
| 1、2 | CSU | 在位正常 | 主控，带 4×E1 + 96 FXS |
| 3 | TEU | **不在位** | |
| 4 | TEU | 在位 | |
| 5 | SIU | 在位 | 120 FXS |
| **6** | **MIU** | **在位正常**（MIU V1.1.0.14.20261010） | **16 FXO + 104 FXS** |
| 7-14 | N/A | 无板 | |

MIU 线路表 `state_line(board=6)` 共 120 行：`line 0-15` 为 **type=2（FXO）**，`line 16-119` 为 **type=1（FXS）**。
与产品手册一致：每块 MIU = 16 路 FXO 环路中继 + 104 路模拟用户。

### 1.2 模拟中继（FXO）配置

`trunk_fxo`（环路中继端口列表，16 行）+ `trunk_fxo_station`（局向，2 行）：

| FXO 板/线 | 局向 | 网关名 | 出局字冠 | 方向 | act_num（应答号码） | detect_pole | cid_mode | state_line |
|---|---|---|---|---|---|---|---|---|
| 6 / 0 | 16 | GW16（type=1，127.0.0.1:6116） | 76@（DD@） | 0 双向 | 661014 | **0 禁用** | 0 DTMF | 0 空闲 |
| 6 / 1-6 | 16 | 同上 | 76@（DD@） | 0 双向 | 670201 | 1 启用 | 0 DTMF | 0 空闲 |
| 6 / 7 | 16 | 同上 | 76@（DD@） | 0 双向 | 670201 | **0 禁用** | 0 DTMF | 0 空闲 |
| 6 / 8 | 254 | huanlu_2（type=1，127.0.0.1:6354） | 79@（DD@） | 0 双向 | 661014 | **0 禁用** | 0 DTMF | 0 空闲 |
| 6 / 9 | 254 | 同上 | 79@（DD@） | 0 双向 | 661014 | 1 启用 | **1 FSK** | 0 空闲 |
| 6 / 10-15 | 254 | 同上 | 79@（DD@） | 0 双向 | 661014 | 1 启用 | 1 FSK | **4 故障** |

> `state_line` 中 10-15 恒为"故障"，与"只接了 0-9 共 10 对线"完全吻合：FXO 无环流即判故障。
> 这也说明 **故障检测本身是可观测的**（拔线 → 4，插回 → 0）。

局向属性 `trunk_fxo_station`：16 与 254 均为 `signaling_direction=0`（**双向**，出局允许）。
`call_gateway`：16→`route_plan_id=2`、254→`route_plan_id=2`；`used=1`、`register=0`、`proxy/outbound_proxy=127.0.0.1`。

### 1.3 FXS 侧（被接的 10 个口）

关键映射公式（来自设备网管源码 `StateLineDao.js` 与 `csu` 内建 SQL，**已实测确认**）：

```
fxs_port = (board - 1) * 128 + line
```

board=6 → 基准 640；FXS line 16-25 → fxs_port 656-665 → 号码 **486016-486025**（短号 6016-6025）。

| FXS 6/线 | fxs_port | 号码 | fxs_cid_type | fxs_act_pole | num_detect_mode | 业务 1/2（来显/去显） | state |
|---|---|---|---|---|---|---|---|
| 16 | 656 | 486016 | 0 = DTMF | **0 禁用** | 1 | 启用 | 0 空闲 |
| 17 | 657 | 486017 | 0 | 0 | 1 | 启用 | 0 |
| 18-23 | 658-663 | 486018-486023 | 0 | 0 | 1 | 启用 | 0 |
| 24 | 664 | 486024 | 0 | 0 | 1 | 启用 | 0 |
| 25 | 665 | 486025 | 0 | 0 | 1 | 启用 | 0 |

- 10 个号码全部已在 `internal_csu`（127.0.0.1:5060）注册，Contact 为 `sip:4860xx@127.0.0.1:6060`，Agent `PJSIP v2.10`——即**每个 FXS 口在 FS 侧就是一个 SIP UA**，`user/4860xx` 可直接呼到。
- 号码均 `is_blockd=0`、`first/second_route_plan=1`（出局路由计划 → group 1）。
- board 6 其余 FXS（486026-486119）同样在线，可用于后续扩口/对照。

### 1.4 路由与选路

| route_id | 名称 | 字冠 | 网关 | 变换 | group1(出局) seq | group2(入局) seq |
|---|---|---|---|---|---|---|
| 38 | 环路中继 | 76@ | 16 GW16 | DD@（去前 2 位） | 21 | 17 |
| 37 | 环路中继2 | 79@ | 254 huanlu_2 | DD@ | 20 | 16 |
| 366 | 内部-48xxxx | 48@ | 0 本地 | @ | 64 | 46 |
| 1 | 内部 | @ | 0 本地 | @ | 65 | 50 |
| 354 | IMS_67 | 67@ | 67 IMS_67（**used=0**） | DD@ | — | 36 |

- 环路中继两条路由**同时挂在出局组和入局组**（正常，环路中继双向）。
- `76@/79@ + DD@` 的语义：主叫拨 `76XXXX` → 去前 2 位 → 向 FXO 网关送 `XXXX` → FXO 摘机后把 `XXXX` 以 DTMF 发到铜线 → FXS 口"拨" `XXXX` 接回本局。
- 本机号码分析：短号 1xxx/2xxx…6xxx、48xxxx 均为本地（gateway_id=0）路由。
- `act_num=670201` 会命中 67@（IMS_67，used=0）——**存量配置，若入局按 act_num 选路，存在误出局风险**，见 §1.7 P4/P5。

### 1.5 控制面（已实测）

| 通道 | 事实 |
|---|---|
| FXS UA | `internal_csu`（127.0.0.1:5060）注册表内 486016-486025，Contact `127.0.0.1:6060` |
| FXO 网关 | `external_csu::GW16` → `sip:FreeSWITCH@127.0.0.1:6116`；`external_csu::huanlu_2` → `127.0.0.1:6354`；NOREG |
| FreeSWITCH | 1.8.7；4 个 profile（external_csu / internal_csu / external / internal）RUNNING |
| ESL | `0.0.0.0/:: :8021`，口令为设备默认（见 `autoload_configs/event_socket.conf.xml`，**不入库**）。**LAN 直连被拒**（`Access Denied, go away`），`ssh -L` 隧道到 127.0.0.1:8021 可正常 `auth` + `api status` |
| OAM（网管→csu） | 设备内置"用户线测试"：`MSG_OAM_CMD_TEST_FXS_LINE=0x0584` / `RES=0x0595`，前端 WS `/userLineTest/outbound` |
| 设备自带外线测试实现 | `bgapi originate {origination_caller_id_number=%s,originate_timeout=60,sip_h_X-callType=6}user/%s &loop_playback('+3 %s')` |

### 1.6 定时器（`call_timer`，与本方案强相关）

| 项 | 值 | 用途 |
|---|---|---|
| 摘机不拨号超时 | 10 s | FXO 摘机后不送号 → 应催挂/释放 |
| 位间不拨号超时 | 5 s | 半截号码 → 应释放 |
| 反极检测超时 | **30 s** | FXO 出局无极性反转时的兜底应答 |
| 久叫无应答 | 60 s | FXS 被叫不应答 |
| 无应答前转触发 | 10 s | 业务 16 |
| 忙音超时 | 30 s | FXO 侧听忙音后释放 |

### 1.7 现状问题与风险（按优先级）

| 编号 | 问题 | 影响 | 建议 |
|---|---|---|---|
| P1 | FXO 10-15 `state=4`（未接线） | 当前只能覆盖 10 个 FXS 口（16-25）；FXO 满配 16 路 | 阶段二把 10-15 接到 FXS 26-31，扩到 16 对 |
| P2 | `fxs_act_pole=0`（FXS 不应答反极）+ line 0/7/8 `detect_pole=0` | 原本担心 FXO 出局要等 30s 反极超时；**P0 实测证伪**（开/关都 ~2.9s 应答），见 §2.4 | 已开 `fxs_act_pole=1` + `detect_pole=1`，保留作极性/计费用例 |
| P3 | line 9 `cid_mode=1(FSK)`，而 FXS `fxs_cid_type=0(DTMF)` | 端口 25（486025）来显解码制式不匹配 | 若测来显，把 line 9 改 0；或专门做 FSK/DTMF 双制式矩阵 |
| P4 | `act_num=661014/670201` 在本局无对应号码/路由 | FXO 入局呼叫很可能 404 → FXS 振铃永远无人应答，环路"应答"打不通 | 摸底确认 act_num 语义后，改成专用本地测试号（如 489996） |
| P5 | 76/79 同时挂出入局组，67@ 指向 used=0 的 IMS_67 | 入局选路易误命中存量路由 | 摸底抓 INVITE 看真实被叫号；必要时新增**专用**测试路由，不改存量 |
| P6 | ESL 只允许本机 | 测试机不能直连 8021 | SSH 隧道（`-L`）或设备侧常驻 robot |
| P7 | CDR 主表 `cdr` 为空，数据在 `cdr_YYYYMMDD` | 判定要查日表/窗口 | 复用 `cdr_collector` 的日表逻辑 |
| P8 | FXS 16-25 已"占用"为测试线 | 不能同时当普通话机分机用；换线需批次管理 | 在设备台账/预约中登记 |

---

## 2. 方案原理

### 2.1 角色映射

| 真实世界 | 本方案 |
|---|---|
| 用户摘机 | FXO 摘机（`originate` 到环路网关 / csu FXO-FSM 摘机） |
| 用户按键拨号 | FXO DSP 向铜线送 DTMF（号码=路由变换后的被叫号） |
| 用户听到拨号音 | FXS 检测到摘机后送拨号音，FXO 侧收到 |
| 用户挂机 | FXO 挂机（`uuid_kill` / 对端释放） |
| 用户应答来电 | FXO 检测铃流后摘机（= 平台应答 FXO 入局呼叫） |
| 话机振铃 | FXS 口送铃流，FXO 检测到铃流 |

产品《软件概要设计》对 FXO-FSM 的定义与本方案完全吻合：
- 出局：Call Server 发 INVITE → FXO 占电路+DSP → 厚膜模拟摘机 → DSP 送被叫号 → **检测到反极即回 200 进通话；长时间无极性则定时器超时兜底进通话**；
- 入局：厚膜检测铃流 → 占电路+DSP（0.5 s 内）→ DSP 收号（FSK/DTMF）→ 向 Call Server 起呼 → 收到 SIP 200 后摘机通话；**未携带号码时，第二次振铃后起呼**；
- 对端挂机：DSP 检忙音 → 挂机 → 发 BYE。

### 2.2 核心模型：两通互相耦合的呼叫

```
模型 A：FXS 作被叫
  UA-A(489995) ──INVITE 486016──► FS ──► FXS 6/16（振铃，state=2）
                                          │ 铃流
                                          ▼
                                   FXO 6/0（检铃 → 起呼）
                                          │ INVITE
                                          ▼
  UA-B(489996) ◄──FS 入局路由──────────────┘
  UA-B 应答 ► FXO 摘机 ► FXS 停止振铃并"应答"（state=3）► UA-A↔UA-B 通话

模型 B：FXS 作主叫
  UA-A(489995) ──拨 78 + XXXX──► FS ──路由──► FXO 网关(6/0) 摘机 + 送 DTMF XXXX
                                                  │ 铜线
                                                  ▼
                                          FXS 6/16（摘机 → 拨 XXXX）
                                                  │ INVITE（主叫 486016，被叫 XXXX）
                                                  ▼
  UA-B(489996) ◄────────── FS 本地路由 ──────────┘
  UA-B 应答 ► FXS 反极 ► FXO 回 200 ► UA-A↔UA-B 通话
```

要点：
1. **两通呼叫靠铜线耦合，FS 内部并无桥接**；媒体路径是 `UA-A ↔ FS ↔ FXS(D/A) ↔ 铜线 ↔ FXO(A/D) ↔ FS ↔ UA-B`。
2. **第一通的"应答"由第二通的应答触发**（模型 A 靠 FXO 摘机，模型 B 靠 FXS 反极）。所以"谁应答"= 控制第二通。
3. **挂机联动**同样双向：UA-B 挂 → FXO/FXS 挂 → 第一通释放；UA-A 挂 → FS 释放 FXS/FXO 腿 → 第二通收到 BYE/CANCEL。
4. 正因为媒体真的过了铜线，**音频能量判定才有意义**（见 §4.3）。

### 2.3 端口寻址（已实测）

"FXS 作被叫"天然可按端口寻址（直接呼 `4860xx`）。
"FXS 作主叫"由 FXO 网关选空闲线发起，**实测规律：最低空闲线优先**（单呼 3/3 落 line 0；3 并发依次 line 0→1→2），因此：

| 策略 | 结论 |
|---|---|
| S1 URI 选线 | 不需要（未发现选线参数也能测） |
| S2 空闲选线 + 运行时识别 | 可用：发起后观测 `state_line`，反查落点 |
| **S3 占位法（采用）** | **先用 N-1 路占位通话占住低位线，目标口即被选中**；已用 3 并发验证递增规律 |

> 结论：精确到口的自动化用 **S3**；批量覆盖用 S2 连续发起 + CDR 主叫号（4860xx）反查。
> 每个用例结束后必须 `hupall` + 轮询到全 0（≤10s），否则低位线会被残留占用而影响下一次选线。

### 2.4 应答检测（实测修正）

- **本环路的 FXO 不依赖 FXS 反极**：`fxs_act_pole` 开/关时，FS↔网关 A 腿都在摘机后 ~2.5s（实测 2.91/2.95s）收到 200，早于 FXS 侧 INVITE 应答。
- 因此"关反极要等 30s（反极检测超时）"的假设**不成立**，`call_timer` 的 30s 只作为极端兜底。
- `fxs_act_pole=1` 仍保留：用于反极/计费/极性检测类用例，不影响通话建立时延。
- 需要断言的时延改为：FXO 摘机 → 线路 200（~0.5s）、FXS 摘机 → INVITE（~2s）、FXS 状态 3 上报滞后（~2s）。

---

## 3. 控制面设计

### 3.1 两个层次

| 层 | 手段 | 能做什么 | 依赖 |
|---|---|---|---|
| L1（首选） | 一对 IP UA（pjsua2/SIPp） | 呼 FXS、被 FXS 呼、应答、挂机、发/收音频、DTMF | 路由配置 + UA 账号 |
| L2（增强） | ESL（`api`/`bgapi`/事件） | 直连网关拨任意号（含空号）、精确时刻应答/挂机、事件时间线、`uuid_record`、`show channels` | SSH 隧道或设备侧常驻 |

绝大多数功能用例用 L1 就够；L2 用于"摘机不拨号""直达网关拨号""精确抓时序""录音取证"。

### 3.2 ESL 接入（已验证）

```bash
# 测试机（181）上建立隧道，避免 8021 LAN ACL 拒绝
ssh -N -L 127.0.0.1:18021:127.0.0.1:8021 root@198.51.100.6
# 或复用设备运行层：gwroute 的 Dev.run 里跑 fs_cli
```

```
auth <ESL_PASS>            → +OK accepted
api status / sofia status  → 只读
events plain CHANNEL_CREATE CHANNEL_ANSWER CHANNEL_HANGUP_COMPLETE CHANNEL_STATE
```

### 3.3 动作原语（建议封装为 `AnalogRig` 接口）

| 原语 | L1 实现 | L2 实现（ESL） | 观测点 |
|---|---|---|---|
| `ring_fxs(num)` | UA-A `call(num)` | `originate user/<num>` | FXS `state 0→2`；FXO 入局 INVITE |
| `answer_loop()` | UA-B `answer` | `uuid_answer <fxo_leg_uuid>` | FXS `state→3`；FXO `state→3` |
| `seize_and_dial(gw, digits)` | UA-A 拨 `78/74 + digits` | `originate sofia/gateway/<gw>/<digits>` | FXO `state→1`；FXS INVITE(被叫=digits) |
| `hangup_all()` | UA 挂机 | `uuid_kill all` | state 回 0；CDR 落表 |
| `expect_state(board,line,state,timeout)` | — | 轮询 DB `state_line` | 转场时刻 |
| `record(uuid)` | UA 侧录音 | `uuid_record <uuid> /tmp/rig/<call>.wav start` | 音频能量 |
| `send_dtmf(uuid, digits)` | UA `dtmf` | `uuid_send_dtmf` | 对端 DTMF 事件 |

> 直连网关拨号的 A 腿必须**先被 FXO 应答**才有媒体（靠反极或 30 s 超时），因此 `seize_and_dial` 的时序断言要按 §2.4 的口径写。

### 3.4 状态机与并发

```
IDLE ──seize──► OFFHOOK ──dial──► DIALING ──answer──► TALKING ──hangup──► RELEASING ──► IDLE
                                     │                      │
                                     └──no answer/timeout───┴──► FAILED(释放原因)
```

- 单对线同一时刻只允许 1 通呼叫；10 对可并行（另需 2×10 个 UA 会话，FS 当前上限 400，实测峰值 228，余量足够）。
- 每个原语都要带超时与"失败清理"，避免残留半通呼叫把端口卡死。
- **清场（P0 实测）**：`hupall` → 轮询 `state_line` 至全 0；正常 1.5-5.5s 归零，偶发 FXO 状态滞后 ≤10s；仍不归零则对配对 FXS 口下发 `resetUserLine(board,line)`（FXS 立即 0，FXO 短暂 4 后回 0）。
- 选线是"最低空闲线"，**任何残留都会影响下一次选线**，所以清场必须成功后才能进入下一用例。

---

## 4. 判定面设计（证据链）

### 4.1 线路状态序列（主判据，DB 只读）

| 场景 | FXS 6/16 期望序列 | FXO 6/0 期望序列 |
|---|---|---|
| 被叫-应答-主叫先挂 | 0→2→3→0 | 0→1/3→0 |
| 主叫-拨号-应答-被叫先挂 | 1→3→0 | 1→3→0 |
| 被叫不应答（60 s） | 0→2→0 | 0→1→0（收到 CANCEL） |
| 摘机不拨号（10 s） | 1→0（催挂/释放） | 1→0 |
| 拔线 | 不变 | 0→4 |
| 复位用户（OAM 0x050A） | 任意→0 | — |

采样 200 ms，记录"状态+时间戳"序列，按**子序列**匹配（允许中间瞬态），并对关键转场做时延断言（振铃→应答、拨号→首响等）。

### 4.2 CDR 判据（必要）

- 表：`cdr_YYYYMMDD`（当日），按 `TrBeginDatetime` 窗口 + 主被叫过滤。
- 模型 A 应产生两条：`489995 → 486016`（CallType 本地）与 `<act_num 或空> → <应答端>`（入局）。
- 模型 B 应产生两条：`489995 → 网关出局`（TrunkOut=16/254）与 `486016 → XXXX`（本地）。
- 断言：主叫/被叫/方向/TrunkIn/TrunkOut/Duration（±2 s）/EndDetail（正常=16，失败码按 `def_hangup_reason`）。
- 已知坑：`Duration` 单位、日切窗口、`TrunkIn/Out` 为 NULL 的本地呼叫——沿用现有 CDR 验证器的容差策略。

### 4.3 音频能量判据（区分"信令通"和"话路通"）

方法：一端送 1 kHz 正弦（或 450 Hz），另一端录音 ≥2 s，对 WAV 做 Goertzel：

- 通带能量 `E_tone / E_total ≥ 阈值`（建议 ≥ 0.2，实测标定）；
- 双向各测一次（模型 A 用 UA-B 收、模型 A 用 UA-A 送；模型 B 反之）；
- 静音段能量低于阈值，避免"直通/旁路"假通过；
- 并发时每路用不同频率（1 kHz / 1.2 kHz / 1.5 kHz…）以检出**串音**。

这条是唯一能证明 **FXS D/A + 铜线 + FXO A/D** 真的通的判据；只查 CDR/state 无法覆盖。

### 4.4 SIP 判据

- UA 侧报文：INVITE/180/200/BYE/CANCEL 顺序、`From/To`、SDP 编码（PCMA）、DTMF（RFC2833）事件；
- 入局 INVITE 的 `From/To/Call-ID` 是摸底的关键产物（定 act_num 语义与选路）；
- 语音提示类失败（空号/忙）以"收到 4xx/6xx + 语音流"判定，不以"无 200"直接判失败。

### 4.5 与设备内置"用户线测试"互补

设备自带 `MSG_OAM_CMD_TEST_FXS_LINE`（0x0584，前端 `/userLineTest/outbound`，支持"按单板+线号"或"按号码"）是**硬件级**线路测试（馈电/铃流/收号），与本方案的**呼叫级**测试互补：

- P0 阶段先跑一遍内置测试，确认 10 个口硬件全绿（排除坏口）；
- 每轮回归前作为 precondition 快检；
- 内置测试通过但呼叫不通 → 归因平台/路由，而不是硬件。

---

## 5. 用例矩阵（可执行）

> 记号：P=端口（6/16-6/25），A=FXS 号码 4860xx，X=被叫号。除特别说明，均要求 §6 的配置变更已生效。

### 5.1 基本功（每口一轮）

| # | 用例 | 步骤 | 判据 |
|---|---|---|---|
| 1 | FXS 被叫-应答-主叫先挂 | UA-A 呼 A；UA-B 应答入局腿；5 s；UA-A 挂 | FXS 0→2→3→0；FXO 0→3→0；CDR×2；双向音频 |
| 2 | FXS 被叫-被叫先挂 | 同上，UA-B 先挂 | FXS→0；UA-A 收 BYE；CDR 正常释放 |
| 3 | FXS 主叫-拨号-应答 | UA-A 拨 `78+X`；UA-B 应答；5 s；挂机 | FXO 1→3；FXS 1→3→0；CDR：4860xx→X |
| 4 | FXS 主叫-被叫忙 | 先占住 X，再拨 | FXS 听忙音/提示；CDR EndDetail=忙；FXS 回 0 |
| 5 | 被叫不应答（60 s） | UA-A 呼 A；UA-B 不应答 | FXS 2 保持≈60 s→0；FXO 入局被 CANCEL；CDR 无应答 |
| 6 | 主叫取消（振铃中） | UA-A 呼 A，2 s 后 CANCEL | FXS 2→0；FXO 收到 CANCEL→IDLE |
| 7 | 双方向挂机对称性 | 用例 1/2 交替 10 次 | 无残留、无状态卡死 |

### 5.2 摘挂机/收号/定时器

| # | 用例 | 步骤 | 判据 |
|---|---|---|---|
| 8 | 摘机不拨号超时 | **P0 实测不可行**：空目的话不摘机 → 暂列 blocked；替代用位间超时（用例 9） | — |
| 9 | 位间超时 | FXS 拨 3 位后停 5 s | 5 s±1 释放；CDR 失败原因=收号超时 |
| 10 | 错号/空号 | 拨不存在的号 | FXS 听语音提示；CDR 失败码；释放 |
| 11 | 超长号码 | 16 位以上 | 超出位数被拒/截断，不崩溃 |
| 12 | DTMF 全键 | 拨含 0-9*# 的号码（用特性码） | 收号与按键一致 |
| 13 | 收号方式对照 | `num_detect_mode` 0/1 对比（Q23 脉冲 vs DTMF） | 仅 DTMF 应通过（默认 1） |

### 5.3 来显/反极/计费

| # | 用例 | 步骤 | 判据 |
|---|---|---|---|
| 14 | FXS 来显（DTMF） | UA-A(489995) 呼 486016 | FXO 入局腿的 CLI=489995（cid_mode 0） |
| 15 | FXS 来显（FSK） | 把某线 cid_mode 改 1 后重复 | FSK 解码成功（端口 25 需与 FXS cid_type 对齐） |
| 16 | 去电显示 | 模型 B，X 侧 UA 收到的 From=4860xx | 去显业务(2) 生效 |
| 17 | 反极应答检测 | `fxs_act_pole=1`+`detect_pole=1` | 应答→FXO 200 时延 <1 s；CDR 时长准确 |
| 18 | 反极关闭兜底 | `fxs_act_pole=0` | FXO 约 30 s 后才回 200（验证设计注明的计费不准风险） |

### 5.4 补充业务（用 FXS 当话机拨特性码）

| # | 用例 | 判据 |
|---|---|---|
| 19 | 立即热线（业务 5） | FXO 摘机不拨号 → FXS 自动呼热线号；CDR 主叫=4860xx |
| 20 | 呼出限制（9/21） | 指定号码被拒，听提示；其他号码正常 |
| 21 | 免打扰（10） | 呼入不应答/提示；撤销后恢复 |
| 22 | 无应答前转（16） | 10 s 后转目标；原/转两段 CDR |
| 23 | 遇忙前转（17） | 忙时转目标 |
| 24 | 闹钟（11） | 到点回呼 FXS → FXO 检铃 → 入局应答 |
| 25 | 三方/保持/拍叉 | 【待确认】FXO 是否支持拍叉（hook flash）——不支持则列 blocked |

### 5.5 并发、稳定、故障

| # | 用例 | 判据 |
|---|---|---|
| 26 | 10 对并发通话 60 s | 10 路 state 均 3；10 组不同频率无串音；20 条 CDR |
| 27 | 1 h / 8 h 保活 | 无掉话、无状态漂移、FS 会话数不泄漏、内存平稳 |
| 28 | 拔线故障 | `state_line` 0→4（≤5 s）；插回→0；告警可查 |
| 29 | 复位用户（OAM 0x050A） | 通话中复位 → 释放且可再次呼叫 |
| 30 | 端口轮换覆盖 | 10/16 对分批，覆盖到全部 104 个 FXS 口（见 §6.4） |

---

## 6. 需要落地的配置变更（精确到字段）

> 全部走「lease → 备份 → dry-run → 落库 → 重载生效 → 验证」，参考 `pbx-gateway-route-ops` 规范；真机写前必须 `scripts/atip lease`。

### 6.1 FXS 侧（`num_attribute`，号码 486016-486025）

| 字段 | 原值 | 现值 | 原因 |
|---|---|---|---|
| `fxs_act_pole` | 0 | **1（已应用）** | 反极/极性用例；P0 证实不影响通话建立 |
| `fxs_cid_type` | 0 | 0（保持） | 10 个 FXO 线除 line9 外均为 DTMF |
| 其他 | — | 不变 | |

### 6.2 FXO 侧（`trunk_fxo`，board 6 line 0-9）

| 字段 | 原值 | 现值 | 原因 |
|---|---|---|---|
| `detect_pole` | line 0/7/8=0，其余 1 | **全 1（已应用）** | 极性检测一致 |
| `cid_mode` | line 9=1，其余 0 | **全 0（已应用）** | 与 FXS `cid_type=0` 对齐 |
| `act_num` | 661014/670201 | **489980+i（每口专用，已应用）** | 入局被叫号=DNIS；每口一个独占应答 UA，既避免 AA 转接副作用，又能用 DNIS 定位端口 |

> `act_num` 语义已实测确认：**入局呼叫的被叫号（DNIS）**。P1 已改为每口专用应答 UA `489980+i`（`config/analog_rig.yaml` 的 `answer_number_start`），由 SipManager 注册并自动应答；不再使用 115（AA 会转接 489995 产生额外话单）。

### 6.4 号码独占（强制）

测试台独占号段 **489975-489993**（10 个应答 UA + 主叫 + 备用）与 FXS **486016-486025**，登记在 `config/analog_rig.yaml:reserved_numbers`，并在三处强制：

1. **用例号码自动填充**（`case_number_autofill`）：保留号并入 `used`，永不选中；
2. **号码自愈**（`case_number_healing`）：替换候选排除保留号；
3. **单元门禁**（`tests/services/test_analog_loop.py::test_reserved_numbers_never_used_by_case_libraries`）：`testcase_template/cases*.json` 出现保留号即失败。

> 结论：其它用例即使并发执行也不会拿到这 29 个号码；新增测试台或换号必须同步改 YAML（单一事实源）。

### 6.3 路由（建议新增，不动存量 76/79）

| 新增 | 名称 | 字冠 | 网关 | 变换 | 组 |
|---|---|---|---|---|---|
| 出局 | RIG_FXO_1 | `78@` | 16 GW16 | DD@ | group1 |
| 出局 | RIG_FXO_2 | `74@` | 254 huanlu_2 | DD@ | group1 |
| 入局 | RIG_FXO_IN | `66@`（或 act_num 全号@） | 0 本地 | `@`（必要时变换到应答端） | group2 |

理由：76/79 被现有用例引用，直接改会影响回归；78/74/66 当前空闲（已核对 `route_list`）。

### 6.4 端口覆盖策略

- 阶段一：10 对（FXO 0-9 ↔ FXS 16-25）。
- 阶段二：把 FXO 10-15 接到 FXS 26-31 → **16 对**（用满 MIU 全部 FXO）。
- 阶段三：104 个 FXS 分 7 批换线（每批 16 口），每批跑完 5.1/5.2 基本功 + 5.5 故障项；批次与线序记入设备台账。
- 换线后不需改配置：映射恒为 `fxs_port=(board-1)*128+line`，只需改"哪条 FXO 线接哪个 FXS 口"的台账。

---

## 7. 与 ATIP 平台集成

### 7.1 新增能力

| 层 | 落点 | 内容 |
|---|---|---|
| 拓扑配置 | `config/analog_rig.yaml` | board、FXO 线↔FXS 口↔号码↔网关/字冠、应答端 UA |
| 访问层 | `app/services/analog_loop/fs_esl.py` | ESL 客户端（SSH 隧道）、事件订阅、`api/bgapi` |
| 观测层 | `app/services/analog_loop/line_state.py` | `state_line` 轮询与状态序列记录 |
| 执行层 | `app/engine/executor.py` 新动作 | `fxs_ring` / `fxs_dial` / `fxs_answer` / `fxs_hangup` / `expect_line_state` |
| 判定层 | `app/services/verifiers/analog_line.py` | 新验证方式 **"模拟线路"**：状态序列 + 转场时延 + FXO/FXS 成对一致性 |
| 媒体层 | `app/services/verifiers/tone.py`（或扩 rtp） | 录音 → Goertzel 能量/频率判定 |
| 用例 | `testcase_template/cases_*.json` | 把 §5 矩阵落成 TC-FXS-*，`verify_methods` 至少含 模拟线路/CDR话单/SIP信令 |
| 门禁 | `atip gate case` | 检查新用例的验证点/判定方式是否可执行（禁止"人工听音"式判据） |

### 7.2 用例字段扩展（建议）

```
caller_interface / callee_interface 新增取值：FXS模拟用户(端口) / FXO环路中继(端口)
新增：rig_port (board,line)、rig_station、rig_prefix、rig_answer_ua
```

`testcase_io.py` 的 `INTERFACE_TYPES` / `VERIFY_METHODS` 需同步（现有已是 "FXS模拟用户/FXO环路中继"，新增验证方式 "模拟线路"）。

### 7.3 执行流程

```
lease .66 → precondition(线路空闲/内置线测通过) →
开始状态采样 → 建 UA-A/UA-B → 拨号/振铃 → 应答 → 通话(送 tone/DTMF) → 挂机 →
停止采样 → 汇总(state 序列 + CDR 窗口 + SIP 报文 + WAV) → 判定 → 证据落库 → release
```

失败/异常一律 `uuid_kill` 清场 + 状态回读，避免脏端口。

---

## 8. 实施路线

| 阶段 | 工作量 | 交付 |
|---|---|---|
| **P0 摸底**（✅ 2026-11-30 完成） | 0.5 d | 两向呼叫打通；act_num/选线/来显/取消/释放全部实测，见 `docs/testing/sessions/2026-11-30-fxs-fxo-loop-rig-p0.md` |
| **P1 最小闭环** | 2-3 d | 专用应答 UA + `AnalogRig`（L1+L2）、状态序列判定器、1 个口 4 条用例（§5.1 的 1/2/3/5）真机通过 |
| **P2 覆盖** | 3-5 d | §5.1-5.4 全量落成用例 + 验证器 + API/前端；10 口批量跑 |
| **P3 并发/稳定/扩展** | 2-4 d | 10 路并发、1 h/8 h 保活、16 对扩口、换线批次覆盖 |

P0 是硬门槛：**在 act_num/选线/反极三件事定下来之前，不要写大批用例**（判据会返工）。

---

## 9. 待确认清单（P0 已关闭，仅剩 U6 待 P1）

| 编号 | 结论 |
|---|---|
| U1 | `act_num` = **入局被叫号（DNIS）**；入局 INVITE dest=115 已复现 |
| U2 | 选线 = **最低空闲线优先**；3 并发依次 0→1→2，占位法可行 |
| U3 | `fxs_act_pole` **不影响**本环路应答时序（0/1 都 ~2.9s） |
| U4 | **空目的话不摘机**，"摘机不拨号"需替代手段（位间超时 / 裸 SIP INVITE） |
| U5 | 来显端到端可见：入局 CLI = 原始主叫（489995），DTMF 制式 |
| U6 | 拍叉/hook flash 未验证（P1 查网关能力，缺失则列 blocked） |
| U7 | 未见 loop 保护拦截，两通呼叫可独立建立 |
| U8 | 入局走 `public` 上下文 + group2，按 act_num 命中 115@→AA |
| U9 | 200ms 轮询可捕捉；FXS 状态 3 上报滞后约 2s，判定阈值需放宽 |

> P0 明细时间线、CDR 与清场数据见 `docs/testing/sessions/2026-11-30-fxs-fxo-loop-rig-p0.md`。

---

## 10. 附录：现状复核命令（只读）

```sql
-- 单板
select b.board,b.type,d.description from sys_board b left join def_board d on d.type=b.type;
-- FXO 配置
select * from trunk_fxo where board=6 order by line;
select * from trunk_fxo_station;
-- 网关
select station_id,name,gateway_type,ip_port,used,route_plan_id from call_gateway where gateway_type=1;
-- FXS 号码（fxs_port=(board-1)*128+line）
select number,fxs_port,abbr_number,fxs_cid_type,fxs_act_pole,num_detect_mode,is_blockd
from num_attribute where fxs_port between 656 and 665 order by fxs_port;
-- 线路状态
select board,line,type,state from state_line where board=6 order by line;
-- 路由
select e.*,r.route_name,r.dial_rule from route_list_entry e join route_list r on r.route_id=e.route_id
where e.gateway_id in (16,254);
-- 定时器
select * from call_timer;
```

```bash
# FS 侧（设备上执行，或经 gwroute Dev.run）
fs_cli -x 'sofia status' | grep -E 'GW16|huanlu|profile'
fs_cli -x 'sofia status profile internal_csu reg' | grep -A5 'User:.*486016'
fs_cli -x 'show channels'          # 是否有残留
```

---

## 11. 结论

- 现场条件（10 对 FXO↔FXS、两个环路局向、10 个已注册 FXS 号）**足以支撑本方案**，无需新增硬件。
- **P0 已真机打通两个方向**：模型 A（FXS 被叫：振铃→FXO 入局→应答→通话）与模型 B（FXS 主叫：FXO 摘机→DTMF→FXS 拨号→被叫应答）均一次成功，状态、CDR、来显、释放全部可观测。
- 方案的技术核心不是"脚本怎么拨号"，而是**两通耦合呼叫 + 联动应答/挂机**；判定核心是 **state_line 序列 + CDR + 音频能量** 三件套。
- 已落地的配置：`fxs_act_pole=1`、`detect_pole=1`、`cid_mode=0`、`act_num=115`（临时）。P1 需把 act_num 换成专用应答 UA 号，并补音频能量判定与业务用例。
- 遗留：拍叉能力待查；"摘机不拨号"需替代手段；内置用户线测试（OAM 0x0584）待接入 P1 作为前置快检。

---

## 12. P1 落地（2026-11-30，真机验收通过）

### 12.1 组成

| 层 | 落点 |
|---|---|
| 拓扑/独占 | `config/analog_rig.yaml`（10 对、应答 UA 489980+i、主叫 489992、保留号段） |
| 执行 | `app/services/analog_loop/{config,esl,db,rig,audio}.py` |
| 装配 | `app/capabilities/analog_rig.py`（SipClient + Rig；凭据由调用方注入） |
| 判定 | `app/services/verifiers/analog_line.py`（验证方式 `模拟线路`） |
| 集成 | `app/engine/executor.py` 内置动作 `analog_case`；`testcase_template/cases_analog_rig.json` |
| CLI | `scripts/analog_rig.py`：`selfcheck / run <scenario> --port N / suite --ports a,b,c / cleanup` |
| 单测 | `tests/services/test_analog_loop.py`（11 个） |

### 12.2 场景

| 场景 | 动作 | 硬判据 |
|---|---|---|
| `fxs_inbound_answer` | 呼 FXS → FXO 入局 → 应答端接听 → 主叫挂 | FXS 2→3→0、FXO 0→3→0、双向 1kHz |
| `fxs_inbound_callee_hangup` | 同上，被叫先挂 | FXS 2→3→0、FXO 0→3→0 |
| `fxs_outbound_dial` | 占位低位线 → 网关送号 → FXS 拨号 → 应答 → 挂 A 腿 | FXS 1→3→0、FXO 1→3→0、双向 1kHz |
| `caller_cancel` | 振铃中取消 | FXS 2→0、FXO 0、无入局呼叫 |
| `fxs_inbound_no_answer` | 振铃不应答 | FXS 2→0（60s±10s） |

### 12.3 必须知道的三个真机事实

1. **FXO 网关只接受 AMR**。FS `external_csu` 若保持 `inbound-late-negotiation=true`，会把 B 腿（PJSIP UA，PCMA）的 SDP 回给 FXO，FXO 在应答后 ~0.2s 主动 BYE（约 50% 概率）。必须关迟协商（`inbound-late-negotiation=false` + `inbound-zrtp-passthru=false`），让 FS 用 AMR 应答并转码。
2. **模型 B 的挂机方是 A 腿**（对端主叫）。只挂应答端不会让 FXO 挂机，FXS 会保持摘机；用例需挂 A 腿。
3. **CDR 落库 8–12s 且测试机与设备有 2–3s 时钟偏差**：查询窗口向前放宽 ≥15s；CDR 作为软证据，硬判据用状态序列 + 音频。

### 12.4 号码独占（强制）

保留号段 **489975-489993 + 486016-486025**（`config/analog_rig.yaml`）三处强制：自动填充排除、号码自愈排除、用例库单测门禁（环回用例库自身豁免）。

### 12.5 已知边界

- 只覆盖 10 对（FXO 0-9 ↔ FXS 16-25）；扩到 16 对需接线 FXO 10-15 ↔ FXS 26-31，配置天然支持（改 YAML `port_count`）。
- 拍叉未验证；久叫无应答为慢用例（~70s）；并发/长稳属 P3。

### 12.6 验收结果（2026-11-30）

| 范围 | 命令 | 结果 |
|---|---|---|
| 3 口 × 4 场景（含音频） | `suite --ports 0,1,2 --talk 2` | **12/12 PASS** |
| 10 口 × 4 场景 | `suite --ports 0..9 --talk 1 --no-audio` | **40/40 PASS** |
| 久叫无应答（慢） | `run fxs_inbound_no_answer --port 0` | PASS（67.8s 释放） |
| 单测 | `tests/services/test_analog_loop.py` 等 | 11 passed；services+engine+architecture 822 passed / 1 pre-existing fail（`test_case_to_dict_serializes_enums`，与本改动无关） |

证据：`docs/testing/sessions/ARCHIVE-INDEX.md（原 `suite-ports0-2-audio.json`，原始文件已归档）`、`suite-ports0-9.json`。

---

## 13. P2 三项补齐（2026-11-30）

### 13.1 10 路并发 + 串音

- 场景 `concurrent_talk`：10 个口依次建立模型 A 呼叫（每口最多重试 1 次），确认 10 路同时通话；
- 每口在 A 腿播不同频率（**1000-2800Hz，200Hz 间隔**；实测 500-900Hz 被 AMR/板卡滤除，不可用）；
- 同时录音配对 FXO 腿，做多频点 Goertzel：每口 `expected_ratio ≥ 0.2` 且 `leak_ratio < 0.15`（串扰比）；
- 真机：**10/10 同时通话，10 口 expected_ratio 0.35-0.47、串扰 0**。

工程坑（已固化在 `ring_fxs`/`seize`）：
1. **FS `sleep` 参数是毫秒**：`sleep(3600)` 只有 3.6s，会让 A 腿在并发建立过程中被拆；用 `playback(silence_stream://-1)` 持续供 RTP；
2. `park` 受默认停车位数量限制（约 8 个），10 路会抢位失败；
3. **`uuid_record` 只录到"读"媒体**：`sleep`/`playback`/`hold` 保持的 A 腿录不到下行音（文件 0.02s）；**单口音频场景 A 腿必须用 `park()`**，并发/占位用 playback（不录音）；
4. `tone_stream://%(on,off,freq)` 的 on 只有 1s 时，后续录音会录到静音；改为 `%(30000,0,freq)`。

### 13.2 通话中 DTMF / 来显

- **来显（硬判据）**：
  - 被叫场景：入局 INVITE 的 `Caller-Caller-ID-Number` 必须等于主叫 `489992`（FXS DTMF 来显 → FXO 解码 → 入局 CLI）；
  - 主叫场景：FXS 发起呼叫的主叫号必须等于 `4860xx`。
- **通话中 DTMF（blocked）**：`uuid_send_dtmf` 在 A 腿/入局腿均返回 `-ERR no reply`；A 腿播 DTMF 双音后对端无 DTMF 事件；应答 UA 发 RFC2833 后 FXS 侧也无事件。判定为**设备/拓扑不支持通话中 DTMF 透传**，`blocked=true`，验证器按 skipped 处理（不判产品失败），证据保留在 `evidence.dtmf_probe`。

### 13.3 内置用户线测试前置快检

- 通过网管 WS `ws://<device>:8888/userLineTest/outbound` 调用 OAM 0x0584（会话 Cookie + MD5 口令登录）；
- 实测语义：**空闲（FXO 挂机、环路开路）→ 线路断线**；**配对 FXO 摘机 → 线路繁忙**；
- 因此用作**连续性探针**：逐口建立模型 A 呼叫（精确到口），线测期望"线路繁忙"，仍报"断线"才判故障；
- `precheck` 另含逻辑检查：无残留通道、10 口空闲、应答 UA 注册、`fxs_port=(board-1)*128+line` 映射；
- 真机：10/10 `line_busy`（连续探针）；逻辑检查全绿。

### 13.4 命令与用例

```bash
python scripts/analog_rig.py precheck --ports 0..9 [--continuity]
python scripts/analog_rig.py concurrent --ports 0..9 --talk 3
python scripts/analog_rig.py dtmf --port 0
```

用例新增：`TC-FXS-006`（并发+串音）、`TC-FXS-007`（前置快检）、`TC-FXS-008`（DTMF 能力探测，blocked）。

---

## 14. P3 中继扩展（FXS 终端 → 数字中继 / SIP 中继，出入局）（2026-11-30）

> 范围：把 FXS 终端出入局从模拟环路扩展到 **数字中继（PRI/E1，USR station 104/197）** 与 **SIP 中继（gw255 AST_1181_15082 + 外部 SIP 5090）**。**不修改设备配置**：仅引用设备已存在的 `route_list`/`call_gateway` 与对端。

### 14.1 拓扑事实（只读核实）

| 项 | 事实 |
|---|---|
| CSU | `examplevendor/bin/csu`，是真正的 SIP 端点；FS `external_csu` profile 127.0.0.1:5080，各中继暴露 127.0.0.1:61xx；外部 SIP 中继监听 **WAN1 198.51.100.20:5090**（`external_sip_port=5090`，`external_sip_ip=wan1`）；**发往 198.51.100.9 时源 IP=198.51.100.20** |
| FXS 路由 | FXS `486016` `first/second_route_plan=1`；出局组 `route_group 1` + `route_plan 1` |
| SIP 中继出局 | `route_list 369 AST_87 dial_rule=87@` → `route_list_entry gateway_id=255 callee_transform=@ caller_transform=@`；`call_gateway 255 AST_1181_15082 gateway_type=3 used=1 outbound_proxy=198.51.100.9 ip_port=15082`；对端 Asterisk（`/opt/autotest-trunk-peer`, 198.51.100.9:15082）`from-dut _X. Answer+Echo`；身份 `trunk-pbx-6u match 198.51.100.20` |
| PRI 数字中继出局 | `route_list 4 PRI出局-1 dial_rule=25@` → `gateway 104`；`call_gateway 104 PRI_USR_OUT_PEERGW_104 gateway_type=2 used=1`；`trunk_pri_link station104 board1 E1=2 ts16 method=2 direction=2`；`state_pri_link state=0`；`callee_transform=DD@`（去前缀 2 位） |
| PRI 数字中继入局 | `call_gateway 197 PRI_USR_IN_PEERGW_197 gateway_type=2 used=1`；`trunk_pri_link station197 board1 E1=3 ts16 method=0 direction=1`；`state_pri_link state=0`；入局组 `route_group 2` + `route_plan 2`；对端 PEERGW→6U 字冠 31/32/33/34/35 |
| PRI 对端 | PEERGW `198.51.100.13` / SIP `198.51.100.10`；**本环境不可达**（ping/UDP 5060 无响应；PEERGW SSH/DB 不可达，见 test-scenario-matrix-20261130） |

### 14.2 场景

| scenario | 说明 | 状态判据 | 中继名 |
|---|---|---|---|
| `trunk_outbound` | FXS 终端拨 `<前缀>+<被叫>` → 中继出局（模型 B） | FXS 1→3→0；FXO 1→3→0；对端应答；CDR | `sip_out` / `pri_out` |
| `trunk_inbound` | 中继呼入 FXS 终端（模型 A） | FXS 2→3→0；FXO 2→3→0；应答端；CDR（中继腿 `DirIn=255`） | `sip_in` / `pri_in` |

中继配置：`config/analog_rig.yaml` `trunks:`（`RigTrunk`，`app/services/analog_loop/config.py`）。

- **SIP 出局 `sip_out`**：前缀 `87`，test_number `871001`，peer `198.51.100.9:15082`，`require_peer=true`。
- **SIP 入局 `sip_in`**：中继侧 SIP 终端（测试主机 Asterisk trunk peer，`peer_control=asterisk_trunk`）经 AMI Originate `PJSIP/<FXS 号码>@dut-in` → 设备 `198.51.100.20:5090`；`peer=198.51.100.9:15082`（gw255 的 outbound_proxy，设备据此识别中继对端），`caller_number=6801200`（外部主叫），`ami_*` 指向 `127.0.0.1:5038`，口令运行时读 `manager.conf`。裸 UAC（`peer_control=uac`）仅诊断用。
- **PRI 出局 `pri_out`**：前缀 `25`，test_number `6801601`（PEERGW 上注册的 IP 被叫，UAS 控制接听/挂机），peer `198.51.100.13`，`require_peer=true`。
- **PRI 入局 `pri_in`**：peer `198.51.100.13`，`require_peer=true`。

### 14.3 SIP 入局：中继侧 SIP 终端（不是裸 UAC）

SIP 中继入局的身份是**对端地址**：gw255 `AST_1181_15082` 的 `outbound_proxy=198.51.100.9:15082` 才是设备认可的中继对端。裸 UAC 从随机源端口打 `198.51.100.20:5090` 会被设备按 `public` 上下文兜底拒答（`183 X-FS-Local-Play:503` + `caller_limit.wav`，CSU 生成），**不是能力缺口**。

- `app/services/analog_loop/asterisk_peer.py`：最小 AMI 客户端（Login / Originate `PJSIP/<callee>@<endpoint>` / 跟踪 `Newstate=Up` / Hangup）。AMI 口令运行时从 `/opt/autotest-trunk-peer/conf/manager.conf` 读或 `ANALOG_RIG_AMI_SECRET` 注入，不入库。
- `scripts/trunk_peer_setup.sh`：幂等维护对端 `[dut-in]` endpoint + `[dut-in-aor]`（contact → 设备 5090），`pjsip reload` 后校验；`--check` 只校验。
- `app/services/analog_loop/sip_uac.py`：最小 `SipUac` 保留为诊断模式（`peer_control=uac`），命中 `X-FS-Local-Play` 时记 `blocked` 证据。

### 14.4 Blocked 语义

- `trunk_outbound`/`trunk_inbound` `preflight_trunk`：对端 IP（设备侧 `ping`）不可达 → `blocked=true`，不发起呼叫，验证器 `skipped`，**不判产品失败**；
- PRI 前置不满足 → **blocked**：`pri_out` 的 IP 被叫注册/UAS 在线失败，或 `state_pri_link` 非 0；`pri_in` 需 PEERGW 主动呼入（本环境不可编排）；
- PRI 入局对端不可控（无法编排 PEERGW 呼入）→ `pri_in` **blocked**（证据保留）；
- 对端可达但呼叫未建立 → `failed`（有证据）。

### 14.5 命令与用例

```bash
python scripts/analog_rig.py trunk sip_out --port 0 --no-audio
python scripts/analog_rig.py trunk sip_in  --port 0
python scripts/analog_rig.py trunk pri_out --port 0
python scripts/analog_rig.py trunk pri_in  --port 0
# 或 run trunk_outbound/trunk_inbound --trunk <name> --port 0
```

用例新增：`TC-FXS-009`（FXS→SIP 中继出局）、`TC-FXS-010`（SIP 中继入局→FXS）、`TC-FXS-011`（FXS→PRI 数字中继出局）、`TC-FXS-012`（PRI 数字中继入局→FXS，对端不可控→blocked）。

### 14.6 真机运行状态（2026-12-01 更新）

- 实现 + 单测完成；`tests/services`+`tests/engine`+`tests/architecture` **832 passed / 1 pre-existing**；`atip check` **pass**。
- **SIP 中继出局 `sip_out`：PASS**（FXS 拨 `87`+号码 → Asterisk 应答 → FXS 1→3→0，CDR `486016→87871001`）。
- **PRI 出局 `pri_out`：PASS（2026-12-01 修正）**。前置：测试侧在 PEERGW `198.51.100.10:5060` 注册 IP 被叫 `6801601`（SIPp UAS 在 `198.51.100.12:5391` 接听/挂机）。修正两处：①`run_register.sh` 已自带 `$REG_HOST:$REG_PORT` 位置参数，注册命令不得再追加（否则 sipp `remote_host given multiple times` 退出，注册静默失败）；②被叫 BYE 后 FXS 需经 FXO 释放检测才回空闲（实测 10-17s），`peer_hangup` 时限 25s。真机结果：FXS `0→1→3→0`、FXO 同序列，CDR `486016→6801601` `DirOut=104` `EndDetail=16` `Duration=16`。PRI 承载前置仍以 `state_pri_link` 为准（104/197 state=0；230/231 才是故障）；PRI 入局需 PEERGW 主动发起 → blocked。
- **SIP 中继入局 `sip_in`：PASS（2026-12-01 修正）**。此前 `183 X-FS-Local-Play:503` 被判"设备配置缺口"是错的：503 只是来源不被认作该中继对端时的 `public` 兜底放音。改由设备已配置的对端（`198.51.100.9:15082`，Asterisk trunk peer）经 AMI Originate 呼入后，设备按 gw255 入局收单：FXS 16 线 `0→2@1.01→3@5.04→0@12.9`、FXO 0 线同序列，CDR `6801200→486016` `DirIn=255` `EndDetail=16`，入局腿 `6801200→489980`；证据 `fxs-p3-evidence/analog-rig-20261201-070201.json`。裸 UAC 模式保留为诊断（判 blocked）。
- 预约 `opencode-executable-plan` 于 23:48 到期后由自动任务 `aut_22e9ba313001IXnCveov9vn6pV` 获取 `opencode-fxs-trunk` 并跑 `scripts/trunk_live_check.sh`，结束 `cleanup` + 释放 pass。
- 详细证据：`docs/testing/sessions/2026-11-30-fxs-trunk-p3.md` §7、`docs/testing/sessions/fxs-p3-evidence/`。
