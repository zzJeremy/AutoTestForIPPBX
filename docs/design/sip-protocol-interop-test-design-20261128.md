# SIP 协议一致性与对接兼容性用例设计

> 日期：2026-11-28
> 范围：A 组 SIP 协议一致性（RFC + 工信部标准）、C 组对接兼容性（TGW / Siphon / IMS）
> 前置：`docs/design/local-lab-peer-parameters-20261128.md`（配合局参数核对）
> 执行方式：SIPp 场景为主、SipTerminal 为辅；协议级断言以抓包/报文对账为准

## 1. 目标与边界

### 1.1 目标

1. 用可复现的 SIPp 场景验证被测设备（PBX-6U 为主）在标准 SIP 消息序列下的行为；
2. 验证与局域网内 TGW、Siphon、IMS-181 的互操作，包括字冠、扣码、认证、传输、编解码、DTMF；
3. 所有 PASS 必须绑定证据：SIPp 报文日志 + 设备侧抓包 + CDR/注册状态。

### 1.2 非目标

- 不覆盖容量/呼损（见 capacity 模板与 SIPp 压测通道）；
- 不覆盖媒体质量 MOS/视频/T.38；
- 不覆盖 PEERGW 内部信令细节（仅从 6U 侧验证 E1 出局/入局）。

## 2. 环境与配合局参数

### 2.1 被测设备

| 项 | 值 |
|---|---|
| PBX-6U | 198.51.100.6（SIP 5060/UDP）；点对点中继 198.51.100.20 |
| 号段 | 48xxxx（模拟 481-486，IP 489） |
| 已验证 IP 账号 | 489501 / 489502（ExampleSipPass01） |
| 数字中继 | E1 board 1-4；SS1 出 135 / 入 136；PRI-USR 出 104 / 入 197；PRI-NET 出 231；ISUP 组 2；TUP 252 |

### 2.2 配合局

| 局向 | 地址 | 端口 | 传输 | 字冠/扣码 | 认证 | 状态 |
|---|---|---|---|---|---|---|
| PEERGW（6局） | 198.51.100.13；SIP 注册 198.51.100.10:5060 | 5060 | UDP | 6U→6局 61 TUP/62 ISUP/63 PRI-USR/64 NO.1/65 SIP；6局→6U 31/32/33/34/35 | — | 已开通 |
| TGW | 198.51.100.27 | 5181（6U）、5281（IMS）、5283（Siphon 出局） | UDP | 98 扣码（6U→TGW）；35 扣 2 位（6U PTP） | 6U Digest；IMS IP 白名单 | 已开通 |
| Siphon | 198.51.100.33（198.51.100.34） | 35060 | UDP+TCP | 1375 不扣码（TGW→Siphon） | 无 | 已开通 |
| IMS-181 | 198.51.100.9:25060（注册）、:25090（中继） | 25060/25090 | UDP+TCP | 86 扣 2 位、181 不扣（环回） | Digest（终端）/ IP 白名单（中继） | 已开通 |
| IMS-133（第二套） | 198.51.100.24 | 5054（TGW 侧本端 5090） | 未登记 | 待定 | 未登记 | **已决策启用，字冠/号码/认证待补** |

## 3. 用例清单

### 3.1 A 组：SIP 协议一致性（18 条）

| ID | 用例 | 关键消息/头域 | SIPp 场景 | 判据 |
|---|---|---|---|---|
| SIP-REG-001 | 基本注册 | REGISTER → 200 | `register/register.xml` | 200 + Contact 有效期 |
| SIP-REG-002 | Digest 鉴权注册 | REGISTER → 401 → REGISTER(auth) → 200 | `register/register_auth.xml` | 401 挑战 + 第二次 200 |
| SIP-REG-003 | 注销 | REGISTER(Expires:0) → 200 | `register/register_unreg.xml` | 注册列表消失 |
| SIP-REG-004 | 重注册续期 | REGISTER → 200 → 刷新 | `register/register_86400.xml` | 到期时间前延 |
| SIP-REG-005 | 错误密码 | REGISTER(错误 Digest) | `register/register_auth.xml`（改密码） | 401/403，无 200 |
| SIP-REG-006 | 多 Contact | 两个 Contact 注册 | `register/register_contact5060.xml` + 5080 | 两 Contact 均可达 |
| SIP-CALL-001 | 基本呼叫 | INVITE→100→180→200→ACK→BYE→200 | `uac/uac_basic.xml` + `uas/uas_answer.xml` | 信令序列完整 |
| SIP-CALL-002 | 183+PRACK | INVITE→183(100rel)→PRACK→200→180→200 | `uac/uac_early_offer_*.xml` | RAck/RSeq 正确 |
| SIP-CALL-003 | Session Timer | INVITE(Session-Expires) → UPDATE/re-INVITE | 派生 `uac_session_timer.xml` | 定时器刷新成功 |
| SIP-CALL-004 | CANCEL | INVITE→180→CANCEL→200(CANCEL)→487(INVITE) | `uac/uac_cancel_after183.xml` | 487 + ACK |
| SIP-CALL-005 | 被叫忙 | INVITE → 486 | `uas/uas_486_busy.xml` | 486 + ACK |
| SIP-CALL-006 | 被叫不存在 | INVITE → 404 | `uas/uas_404_notfound.xml` | 404 |
| SIP-CALL-007 | 被叫无应答 | INVITE → 480/408 | `uas/uas_480_temp_unavailable.xml` | 480/408 |
| SIP-CALL-008 | OPTIONS | OPTIONS → 200 | 派生 `uac_options.xml` | Allow/Supported/Accept |
| SIP-HDR-001 | PAI/Privacy | INVITE(P-Asserted-Identity/Privacy) | `uac/uac_g711a_pai.xml` | PAI 透传/脱敏 |
| SIP-HDR-002 | Route/rport | INVITE(Route/Record-Route/rport) | `uac/uac_g711a_route.xml` | 路由集与源端口正确 |
| SIP-HDR-003 | SDP 协商 | G711A/G729 offer/answer | `uac/uac_g711a.xml` / `uac_amr.xml` | 编解码一致、方向正确 |
| SIP-HDR-004 | DTMF | RFC4733 / SIP INFO | 派生 `uac_dtmf_rfc4733.xml` | 收号与方式一致 |
| SIP-ERR-001 | 异常响应抽样 | 400/405/415/488/491 | `uas/uas_*.xml` 组合 | 响应码与 Reason 正确 |

### 3.2 C 组：对接兼容性（12 条）

| ID | 用例 | 路径 | SIPp 场景 | 判据 |
|---|---|---|---|---|
| INT-TGW-001 | 6U→TGW 98 字冠 | 6U 489999 → 98+5181xxxx → TGW | `uac/uac_g711a.xml`（出局到 198.51.100.27:5181） | TGW 收到 98 前缀、扣码后落地 |
| INT-TGW-002 | 6U→TGW PTP 35 | 6U → 35+号码 → TGW DD@ | `uac/uac_basic.xml` | TGW 侧剥 2 位 |
| INT-TGW-003 | TGW→6U 入局 | TGW 35 字冠 → 6U 489xxx | `uac/uac_from_TGW.xml` | 6U 收到 INVITE 并应答 |
| INT-TGW-004 | 6局→TGW 105（407 专项） | 6局 → 105 → TGW | `uac/uac_basic.xml` | 407 是否复现及挑战头 |
| INT-TGW-005 | 6局→TGW 其余字冠 | 106/107/51/53/55/56/57 | 参数化 | 落地 198.51.100.26:5080 |
| INT-SIPHON-001 | TGW 1375→Siphon UDP | TGW 1375 → 198.51.100.33:35060 | `by-device/sipon/uac_sipon.xml` | Siphon trunk-out 日志 + UAS 5072 收到 |
| INT-SIPHON-002 | Siphon TCP | 同上，TCP | `uac_sipon.xml`（-t t1） | TCP 建链 + INVITE |
| INT-SIPHON-003 | Siphon hold/bye | 通话中 hold/bye | `uac_sipon_hold.xml` / `uac_sipon_bye.xml` | re-INVITE/BYE 正常 |
| INT-IMS-001 | IMS-181 终端注册 | 13800138001 → 198.51.100.9:25060 | 派生 `register/register_auth.xml` | 200 + S-CSCF SAR success |
| INT-IMS-002 | IMS 86 字冠出局 | 86+1392808xxxx → TGW 5281 | `by-device/ims/ims_uac_sample.xml` | S-CSCF 扣 2 位、TGW 收到 |
| INT-IMS-003 | IMS 181 环回 | 181+号码 → TGW 剥 181 回送 | `ims_uac_sample.xml`（改前缀） | 环回收敛、无自环 |
| INT-IMS-004 | IMS-133 第二套 | 198.51.100.24:5054 | **待补参数** | 已决策启用；需补路由/字冠/号码/认证 |

## 4. 场景模板设计

### 4.1 新增动作

现有 `SippPlugin.run_scenario` 已支持 `scenario_file/target_ip/target_port/max_calls/call_rate`。新增 structured 动作：

```yaml
- name: sipp_run
  action: sipp
  params:
    scenario_file: sipp/register_auth.xml
    target_ip: "${slots.peer.ip}"
    target_port: "${slots.peer.port}"
    local_ip: "${slots.local_ip}"
    max_calls: 1
    call_rate: 1
    timeout: 60
  capture: {verdict: result.verdict, calls: result.calls_attempted}
```

映射：`sipp` → `SIPp.run_scenario`；`step_flow.ACTIONS` 增加 `sipp`。

### 4.2 模板清单

| 模板 | 参数 | 断言 |
|---|---|---|
| `sip.register` | local(ip/account/password/realm), peer, expires, expect(200/401) | 注册状态、捕获 REGISTER 序列 |
| `sip.call_basic` | caller/callee/peer, codec, talk_duration | INVITE/180/200/ACK/BYE |
| `sip.call_cancel` | caller/callee/peer, cancel_after | 487 + ACK |
| `sip.call_error` | caller/callee, expected_status(486/404/480/488/491) | 响应码 |
| `sip.options` | peer | Allow/Supported |
| `sip.session_timer` | caller/callee, session_expires, refresher | UPDATE/re-INVITE |
| `sip.dtmf` | caller/callee, mode(rfc4733/info), digits | 收号 |
| `interop.sip_trunk` | local, peer, dial_prefix, strip_digits, transport, auth, codec | 对端收到号码 + CDR |
| `interop.ims_register` | imsi/msisdn/ki, pcscf | 200 + SAR |

### 4.3 断言类型

- `sip_sequence`：报文序列（SIPp msg.log 解析）
- `sip_header`：指定头域存在/等值/正则
- `sip_status`：最终响应码
- `cdr`：主被叫/时长/EndReason
- `registration`：注册列表/expires
- `rtp`：双向包数（媒体用例）
- `external_log`：Siphon/TGW/IMS 侧日志关键字（可选）

## 5. 执行链路

```
TestCase(case-spec-v2) → StepResolver → SippPlugin.run_scenario
  → /opt/sipp/sipp -sf <xml> -i <local_ip> -p <local_port>
      -r <rate> -m <calls> -trace_msg -message_file <log>
  → SIPPp 返回 {verdict, calls_attempted, calls_completed, calls_failed}
  → 解析 msg.log 生成 sip_sequence/sip_header 证据
  → 设备侧抓包（tcpdump/tshark）交叉验证
  → result_evidence（assertion 逐条）
```

SIPp 场景资产来源（复用优先）：
- `/opt/sipp-repo/scenarios/{register,uac,uas,by-device}`
- 项目内 `references/experts/sipp-expert/skills/sipp-toolkit/templates/`
- 现有 `test_scenarios/*.xml`

## 6. 配合局配置（设备管理/系统设置）

### 6.1 数据模型

新表 `peer_exchanges`（系统设置级，跨设备共用）：

| 字段 | 说明 |
|---|---|
| id / name / peer_type | PEERGW / IMS / TGW / SIPHON / IAD / ITSP |
| vendor / model | 厂商/型号 |
| ip / port / transport | SIP 地址与 UDP/TCP/TLS |
| realm / domain | SIP 域 |
| auth_mode | none / digest / ip_whitelist |
| username / password_encrypted | Digest 账号（加密存储） |
| outbound_prefix / inbound_prefix / strip_digits | 字冠与扣码 |
| codec / dtmf_mode | 编解码与 DTMF |
| enabled / status / last_probe_at | 启用与连通性 |
| notes | 备注 |

设备绑定：`device_peer_bindings(device_id, peer_id, role)`，一台被测设备可绑定多个配合局。

### 6.2 归属

- **系统设置 → 配合局管理**：维护公共参数（跨设备复用）；
- **设备管理 → 设备详情 → 对接局向**：选择该设备使用哪些配合局并覆盖字冠/端口；
- 用例 slots 通过 `peer_id` 引用，执行时解析地址/字冠/认证。

### 6.3 API

`GET/POST/PUT/DELETE /api/peer-exchanges`、`POST /api/peer-exchanges/{id}/probe`（OPTIONS 连通性）、`GET/PUT /api/devices/{id}/peers`。

## 7. 分阶段实施

### P0（本轮）
- 参数核对文档 + 用例清单
- 新增 `sipp` 动作与 `sip.*`/`interop.*` 模板（5 个）
- 复制/参数化 10 个 SIPp 场景到 `app/scenario_templates/sipp/`
- 试点：SIP-REG-002、SIP-CALL-001、SIP-CALL-004、INT-TGW-001、INT-SIPHON-001

### P1
- 配合局配置表 + API + 前端
- 补齐 A 组 18 条、C 组 12 条（IMS-133 待补参数）
- 断言解析器（msg.log → sip_sequence/header）

### P2
- IMS-133 补字冠/号码/认证后执行 INT-IMS-004
- 数字中继用例（6U E1 → PEERGW 61-65）接入
- 报告页展示 SIP 报文序列与证据

## 8. 风险与依赖

| 风险 | 影响 | 应对 |
|---|---|---|
| IMS-133 已决策启用，但仍缺字冠/号码/认证、TGW used=0 | 第二套 IMS 暂不可执行 | 先补参数并把 TGW used 改 1、加路由；用例保持待执行 |
| Siphon 原记录 137/102 与实际 1375 并存 | 用例路径不确定 | 原记录保留，SIP 中继表新增 1375 实际记录；用例按 1375 |
| SIPp XML 版本差异（3.7.5/3.7.7） | 结果不可比 | 固定 sipp 版本并记录 |
| 6U E1 板时隙冲突 | 数字中继用例互相干扰 | 用例级 CIC 分组 + 串行执行 |

## 9. 实测偏差与工具选型（2026-11-28）

### 9.1 6U CSU 对异常呼叫的处理

| 场景 | 标准期望 | 6U 实测 | 结论 |
|---|---|---|---|
| 拨未分配号码 489998 | 404 Not Found | 100 → 183（本地放音） | 设备策略偏差，非缺陷 |
| 拨存在但不应答 489995 | 180 后 480/408 | 100 → 183，无 480/408 | 本地放音策略，无超时释放 |
| 拨存在但不应答 489994（2026-11-29 抓包复核） | 180 后 480/408 | 407→INVITE→100 后**完全静默**，无 180/183/480/408，20s 不释放，CANCEL 后 487 | 无应答无任何提示且不释放，规范偏差 |
| 被叫忙 486 | 486 Busy Here | 6U 把第二路 INVITE 原样转发给忙线终端注册地址（`INVITE ...;ob`），**不代答 486**；忙线检测由终端自行完成（RFC 3261 语义） | 平台 pjsua2 UA 单 call 无法让忙线终端回应 → TC-SIP-010 判 INCONCLUSIVE（测试端局限），非设备缺陷 |

对应 A 组：
- `TC-SIP-011`（404）、`TC-SIP-012`（480/408）按标准判 **FAILED/规范偏差**，不强行改判通过；
- `TC-SIP-010`（486）复测结论：6U 不代答 486（INVITE 原样转发忙线终端），平台 pjsua2 单 call 无法模拟忙线应答 → **INCONCLUSIVE**；
- `TC-SIP-012` 复核（2026-11-29）：拨 489994 无应答为**完全静默**（无 180/183/480/408，20s 不释放），比 489995 的 183 放音更严重，规范偏差成立。

### 9.3 A 组头域/异常响应实测（2026-11-29）

| 用例 | 实测 | 结论 |
|---|---|---|
| TC-SIP-018 异常响应抽样 | 400/415/488/420/481 全部正确且 Reason 可读（`scripts/verify_sip_anomalous.py`，5/6）；**PUBLISH → 200 OK**（应为 405/501） | 基本达标；PUBLISH 假接受为设备规范偏差；无 500。另观察：INVITE `Require: 100rel` 被 420 拒（Unsupported 列出 100rel）——CSU 主动加 100rel 但不接受 Require 100rel |
| TC-SIP-015 Route/rport | 响应 Via 正确回填 `rport=<源端口>`；CSU proxy 模式**不插入 Record-Route** | rport 判据 PASS；Record-Route 判据不适用（无对话锚定的 proxy 行为） |
| TC-SIP-014 PAI/Privacy | 拨 656800004（字冠 65）仅 183 本地放音，**无出局 INVITE**（6U tcpdump 证实）。根因：route 344 `SIPpeergw_65`→gateway 19 `SIPpeergw` **used=0 未启用**，对端 198.51.100.13 与配置表不一致 | **INCONCLUSIVE（配置缺口）**；需设备侧启用 SIPpeergw 并核对对端 IP 后复测。扣码 DD@（剥 65）语义正确 |
| TC-SIP-012 附加发现 | CSU 对 INVITE 鉴权重发严格执行 RFC 3261 merge 检测（同 Call-ID/tag/CSeq 不同 branch → 482 Request merged） | 测试脚本需 CSeq+1 鉴权重发（已实现） |

### 9.2 工具选型

| 用例 | 工具 | 原因 |
|---|---|---|
| REGISTER/OPTIONS/PRACK/Session Timer/SDP | SIPp | 信令层可控，183/200 可断言 |
| 基本呼叫 200/ACK/BYE | SipTerminal（`call.ip_to_ip`） | 6U 的 48xxxx 由 CSU 处理，SIPp 无法让被叫应答 |
| CANCEL | SIPp（PTP 中继 5090） | 183 后 CANCEL 可回 487 |
| DTMF | SipTerminal 双 UA | 需要真实 RTP 通道与被叫应答 |
| 486 忙 | SipTerminal 保持通话 + SIPp 第二路 | 需构造忙线 |

| 协议用例判定依赖抓包 | 无抓包则无法判 | SIPp msg.log 为主，抓包为交叉验证 |
