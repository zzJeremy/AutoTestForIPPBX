# PBX 设备日志模块设计

> 状态：已实现并部署（2026-11-29）
> 目标：用例执行中用 PBX 单板日志直接判定呼叫流程；失败时自动固定证据并分析。

## 1. 结论与架构

采用**混合采集**，优先复用局域网现有开源栈，不重复造轮子：

```text
PBX 单板 [Logger] disp=2
    │ UDP 5514（单板背板源 IP）
    ▼
CSU ippbx_relay.js（注入 BOARD[ip]，主备双跳）
    │ UDP 5514
    ▼
181 Vector:5514 ───────────────► Elasticsearch: ippbx_logs-YYYY.MM.DD
    │                                  │
    │                                  ├─ pbx-session-aggregator.service
    │                                  ▼
    │                            ippbx_call_sessions
    │                                  │
    └─ 可选 Vector sink ───────► 平台接收端:5515（独立 spool）
                                       │
用例执行器 ─ start/stop session ───────┤
                                       ▼
                          时间窗/板位/关联键切片
                                       │
                    ┌──────────────────┴──────────────────┐
                    ▼                                     ▼
           gzip + sha256 证据归档               PostgreSQL 事件/结论
                    │                                     │
                    └──────────────┬──────────────────────┘
                                   ▼
                         PBX日志验证器 / API / 报告
```

### 采集优先级

1. **既有 Vector→ES（默认）**：`ippbx_call_sessions` 做流程摘要，`ippbx_logs-*` 按 UUID 拉原始行。
2. **平台内置接收端（可选增强）**：5515 UDP 接收并 spool，保留 UDP 包边界，适合高价值用例/ES 不可用时。
3. **单板文件（`disp=1`）**：会话收尾时经 SSH 读取 `[Logger] file`（仅 `/examplevendor/` 路径、`tail -c` 限长），补进证据；适合网络 syslog 截断严重、需要完整字段的取证场景。
4. **CLI/标准输出（`disp=0`）**：9003 是 `[Board] cli_port`，不是日志专用端口；当前 .66 `telnet_num=0`，需先开安全配置，风险高，不作为默认。

> **重要实测限制**：设备 `disp=2` 网络日志存在长行截断（ES 样本中大量正文在 80~90 字节处结束），完整排障应补 `disp=1` 文件或 CLI 全文。

## 2. 板位选择（不能只取主控）

| 业务/问题 | 必看板位 | 说明 |
|---|---|---|
| SIP 信令、PRI/SS7 呼叫控制 | CSU 主用（必要时备用） | `SCM` / `DSS1_FSM` / `SS7_FSM` 在 CSU |
| E1 链路层 | 拥有该 E1 的 CSU 或 TEU | `MTP2_IFC` / `DL_FSM` / `PRI_IFC` |
| FXS 用户线 | SIU / MIU / TEU / CSU（按实际端口） | 四类板均可带 `SLIC_FSM` |
| FXO 模拟中继 | MIU | `SLIC_FSM` |
| 媒体/编解码 | CSU + 对应用户板 | `DSP`（默认不开，降噪） |

### 身份判据

- 权威：`atca-get-board-type`、`atca-get-board-id`（0-based，物理板位 = id + 1）。
- 日志身份：`BOARD[ip]` 标签；源 IP 是中继地址时不可信。
- **不可信**：`/examplevendor/etc/*.conf` 的 `[Board] slot=`，实测四份 conf 全部与实际不符。
- 6U 背板尾号：`.101` CSU 主用(slot1)、`.102` CSU 备用(slot2)、`.104` TEU、`.105` SIU、`.106` MIU。
- **接口板 SSH 管理网随主控槽位变化**（2026-11-29 实测）：
  - 主控 slot1：接口板 `198.51.100.4~106`，syslog `addr=198.51.100.16`；
  - 主控 slot2：接口板 `198.51.100.5~106`，syslog `addr=198.51.100.17`。
  - 背板 syslog 源网段不能当 SSH 管理地址；日志必须经主控跳板。
- 平台探测读取 `atca-get-board-id` 动态选择；不再写死 `.66` 或 `.104~106`：在主控上扫描 `x.101~x.112`，用 `atca-get-board-type/id` 识别实际板位，支持 6U/3U/1U 多设备。
- `disp=2` 默认落点：主控→测试平台接收端；接口板→主控背板 relay（再汇入平台 ES）。只有用户显式填 `addr` 时才按配置 IP 发送。

实现中用例的 `board_type/caller_interface/callee_interface/protocol` 只用于**优先级说明**，不缩小证据范围；实际关注全部已发现板。

## 3. 日志配置

`/examplevendor/etc/{csu,teu,siu,miu}.conf`：

| 字段 | 语义 |
|---|---|
| `disp=0` | 关闭；可走标准输出/CLI（需先开 telnet/串口） |
| `disp=1` | 写 `file`，SSH 读取 |
| `disp=2` | syslog 外送 `addr:port` |
| `addr` | **留空自动**：主控 CSU 直送测试平台 `pbx_log_platform_host:pbx_log_receiver_port`（默认 `198.51.100.3:5515`）；接口板无 30.x 路由，自动送主控背板 relay（如 `198.51.100.16:5514`）→ Vector→ES。显式填 IP 则按配置值发送。**主控直连平台时不要填 127.0.0.1**（经 relay 会变 board unknown） |
| `port` | 1024~65535，不能是 514 |

默认档位：

- `minimal`：只开协议关键模块；
- `normal`：SCM/CLM/CRM/CMM/DSS1/SS7/MTP2/PRI/DL/RCTN/SLIC；
- `signaling`：SCM + PRI/SS7/E1 控制，适合中继/信令用例；
- `user_line`：SLIC_FSM + SLM（实测摘挂机/按键由 SLM 打印）；
- `media`：DSP（仅短窗，噪声大）；
- `diag`：额外 DEV/DSP/MDM/SLM（仅排障窗口）。

**写配置是热生效的：实测修改 `[Logger]` 后无需重启单板守护进程**（2026-11-28 实测 SCM 立即按新 `disp/file` 输出）。写操作仍必须有 lease + 备份 + 校验；模块提供 dry-run/写入/回滚 API。写前：

```bash
scripts/atip lease <device> acquire --restore-plan <方案>
```

## 4. 数据模型

迁移：`b8c9d0e1f2a3_add_pbx_log_tables.py`（down revision `c3d4e5f6a7b8`）。

| 表 | 用途 |
|---|---|
| `pbx_log_boards` | 单板日志配置快照（板型/板位/conf/[Logger]/可达性） |
| `pbx_log_sessions` | 用例级采集会话（时间窗、板位、关联键、状态、归档哈希） |
| `pbx_log_events` | 会话内逐行日志（原文 + 解析字段 + 包边界） |
| `pbx_log_findings` | 规则/流程结论（OK/FAIL/INCOMPLETE/SUSPECT + 事件序号区间） |

证据归档：`data/pbx_log/evidence/<session_key>.jsonl.gz`，数据库保存相对路径与 SHA256。原始 spool 按天轮转，证据归档不参与自动清理。

## 5. 解析与关联

保留原文，确定性提取：

- 时间戳 `[MMDD HH:MM:SS'mmm]`：按设备时区补年并转 UTC；
- `BOARD[ip]` / `DEV[model]` / `[D|I|W|E|F]`；
- 模块 `SCM/SLIC_FSM/DSS1_FSM/SS7_FSM/...`；
- SIP：`INVITE/200/BYE`、`on_call_state_disconnect`、`local recv bye, status_code #200`；
- PRI：UUID + `E1/channel/cr` + setup/connect/release；
- SS7：`isup/tup` + `call_id/cic/UUID` + `isup_call_free/tup_call_free`；
- NO1：`Line[N]`、`open_channel/active_rtp/close_channel`、MFC 后向 digit、失败音；
- FXS：`Line[N]`、摘挂机/振铃/DTMF。

关联键优先级：

1. UUID（跨 SIP/PRI/SS7 多板同 UUID 必须合为一条呼叫链）；
2. SIP Call-ID；
3. PRI `E1 + cr`（cr 会回绕，超过 90 秒复用需切段）；
4. SS7 CIC；
5. 接口板 `Line[N] / PcmTs[N]` + ±3 秒时间窗：把 TEU/SIU/MIU 媒体/用户线日志挂到 CSU UUID/call_id。

精确筛选：`pbx_log_events` 独立保存 uuid/call_id/cr/e1/channel/cic/line_no，
API 支持这些字段 + keyword + PostgreSQL regex；场景规则目录见
`docs/design/pbx-log-scenario-matrix.md` 与 `GET /api/pbx-log/rules`。

去重：同一毫秒 + 剥离时间戳/BOARD/DEV 标签后的正文；relay 双发只差标签。

## 6. 判定口径

| verdict | 含义 | 验证器行为 |
|---|---|---|
| OK | 有建立 + 正常终局，无失败标记 | 通过 |
| FAIL | SIP 4xx/5xx/6xx、PRI/SS7 非正常 cause、CDR EndReason 非正常、NO1 失败音 | 失败；负向用例命中期望值则通过 |
| INCOMPLETE | 缺必选/未接通即中断/窗口截断 | 不确定（inconclusive），不直接判产品失败 |
| SUSPECT | 通用 `has_fail` 文本、私有 cause、矛盾 | 不确定（inconclusive） |

硬规则：

- 先按日志时间排序再判流程；中继回灌历史积压导致的乱序不是业务乱序；
- timer expired 记 warn（症状），不直接判 FAIL；
- 窗口开头非 start → info；已接通无终局 → info；未接通断链才 warn；
- SS7 终局以 `*_call_free` 为硬证据；
- NO1 后向 digit 6 只有全程无 `active_rtp` 才判 FAIL；
- 没有日志 = 不确定，不能判通过。

## 7. 用例接入

1. 用例 `验证方式` 增加 `PBX日志`（`testcase_io.VERIFY_METHODS` / `atip/case_gate.py` 同步）。
2. 执行器 `_execute_single` 开始建会话，结束在验证前 `finalize_session()`。
3. `VerificationRunner` 注入 `pbx_log_summary`。
4. `VERIFIER_MAP["PBX日志"]` → `UgLogVerifier`。
5. 验证明细通过现有 `result_evidence` 机制落库；证据路径/哈希在 details 中可追溯。

自动采集：呼叫相关用例（SIP/CDR/RTP/话机状态）默认建会话；显式 `PBX日志` 必须采集。采集失败不阻断执行，但显式 PBX 验证返回 inconclusive。

## 8. API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/pbx-log/health` | 接收端状态文件 + ES 健康 |
| GET | `/api/pbx-log/boards?device_id=` | 板位/配置快照 |
| POST | `/api/pbx-log/probe` | 只读 SSH 探测（经主控跳板） |
| GET | `/api/pbx-log/sessions` | 会话列表（execution/case/device/status 过滤） |
| GET | `/api/pbx-log/sessions/{key}` | 会话摘要 + findings |
| GET | `/api/pbx-log/sessions/{key}/events` | 事件分页（board/protocol/call_key） |
| GET | `/api/pbx-log/sessions/{key}/findings` | 分析结论 |
| POST | `/api/pbx-log/sessions/{key}/finalize` | 手动收尾异常会话 |
| GET | `/api/pbx-log/sessions/{key}/export` | 下载 gzip 证据 |
| POST | `/api/pbx-log/boards/{id}/logger` | 单板 `[Logger]` 热更新（默认 dry-run，`confirm=true` 落盘；要求有效 lease） |

前端页面：`web/src/views/UgLogSessions.vue`（`/pbx-logs`，会话/证据）与 `web/src/views/UgLogSwitch.vue`（`/pbx-log-switch`，板位日志开关，默认 dry-run）。

热更新示例（先 dry-run，确认后 `confirm=true`；必须持 lease）：

```bash
curl -s -X POST http://127.0.0.1:8003/api/pbx-log/boards/1/logger \
  -H 'Content-Type: application/json' \
  -d '{"profile":"signaling","disp":2,"addr":"198.51.100.16","port":5514,"dry_run":true}'
```

档位：`off / minimal / signaling / user_line / media / normal / diag`。

## 9. 部署

- 新服务：`scripts/systemd/ippbx-test-pbx-log-receiver.service`
- 默认 UDP 5515（既有 Vector 5514 不动）
- `scripts/deploy.sh` 自动创建 `data/pbx_log/{spool,evidence}`、部署并拉起服务
- 环境变量：`IPPBX_PBX_LOG_RECEIVER_HOST/PORT`、`IPPBX_PBX_LOG_DIR`、`IPPBX_PBX_LOG_SPOOL_RETENTION_DAYS`
- 接收端状态：`data/pbx_log/receiver_state.json`（原子更新，API 检查 60 秒新鲜度）

### 可选 Vector 双写

现有 `/opt/ippbx-elk/vector-conf/vector.toml` 可增加一个 HTTP/NDJSON sink 指向平台接收端；本仓库不直接修改共享 ELK 配置，避免影响既有分析链路。平台 5515 接收端可接受原始 UDP，也可由后续 HTTP ingest 适配器转换。

## 10. 已知边界与后续

- .66 当前四类板 `[Logger] disp=0`、`addr=0.0.0.0`、模块全 0（仅 DEV=1），真机端到端前必须 lease + 备份后热更新开启（无需重启）。
- ES 索引最新数据至 2026-10-09，不能假定 .66 当前实时在采；ES 不可达/无会话时返回不确定。
- `disp=2` 长行截断：完整字段排障需补文件/CLI。
- 设备日志无年份、可能回灌历史日期：按设备时区补年 + 时间窗过滤 + 原始接收时间双保留。
- 前端页面：`/pbx-logs`（会话列表、健康状态、分析结论、事件检索、gzip 证据下载）已实现。
- 场景对照与正则：`docs/design/pbx-log-scenario-matrix.md`；`GET /api/pbx-log/rules`。
- `disp=0` CLI 读取未实现：`.66` `[Secure] telnet_num=0`、9003 未监听，且需要设备 CLI 协议；当前以 `disp=2` + ES 为主，`disp=1` 文件已支持。
- 热更新 API 已提供，写前仍需 lease/备份；其他设备若固件不支持热生效，需要单独验证。
