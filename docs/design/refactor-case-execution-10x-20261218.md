# Plan：真机用例执行 10 倍加速重构（140 条 ACTIVE 整轮口径）

> 本文件按 `docs/design/plan-template.md` 结构撰写，拟上传 CNB 仓库
> `docs/design/refactor-case-execution-10x-20261218.md` 供交叉审核。
> 审核结论请回填 §8.2 / §11。未经评审拍板（尤其 §3.4 决策门）不进入实施。

---

## 一、Plan 基本信息

| 字段 | 内容 |
|------|------|
| **Plan 名称** | 真机用例执行速度 10 倍提升（AutoTestForIPPBX 平台 140 条 ACTIVE 整轮） |
| **创建日期** | 2026-12-18 |
| **创建者** | OpenCode（Plan 模式审计四路并行只读审计后汇总） |
| **优先级** | P0 |
| **状态** | 实施中（2026-12-18：Phase 0–3 离线代码/单测完成；T-004 门 C、T-005 181 真机验收/金丝雀待执行，见 §9 与 §12） |

**范围约定（已与需求方确认）**：
- 加速基线 = 真机 140 条 ACTIVE 一整轮墙钟（exec374/375 实跑 7820s/7592s），**不是** pytest 单测。
- 允许：① 同设备多端口并行；② SIP UA 常驻池、浏览器会话复用、SSH/ESL 连接复用、CDR 批量对账等常驻复用。
- 不允许：分层替代真机（协议类用例改走本地 FreeSWITCH/Asterisk 快层）；只优化平台开销而不改并发模型。
- 验收方式：在 Linux 181 部署改造后实测一轮 140 条，与基线逐条状态矩阵对齐。

---

## 二、目标与背景

### 2.1 目标

140 条 ACTIVE 真机用例一整轮墙钟从 ~7700s 降至 **≤760s（≥10 倍）**，且逐条 PASS/FAIL/ERROR 状态与基线矩阵对齐（见 §6.1 容差规则），证据链完整性不降低。

### 2.2 背景：审计结论（四路只读审计交叉验证）

基线证据：`docs/testing/sessions/2026-12-17-active-3x-live/summary.json`（round2 7820s、round3 7592s）；CURRENT.md 首节三轮实跑（126/140 三轮全 PASS，6 条持续失败，8 条偶发失败）。

**时间构成（代码推导量级与实测锚点交叉）**：

| # | 构成 | 量级 | 性质 | 关键证据 |
|---|------|------|------|----------|
| 1 | 容量 3 条（TC-PBXAUX-019/020/031 实测 546+1065+547s） | 2158s（27.6%） | 模板速率 10/s、编解码三腿串行、远端 runner 批时未明 | `app/scenario_templates/capacity_codec_matrix.yaml:16-43`、`scripts/capacity_sipp_load.py:211-218`、session md:37,83 |
| 2 | 模拟线路 71 条场景内等待（轮询早返照付、失败烧满、FXS-007 逐口串行、FXS-006 逐口串行收尾） | 1200–2000s | 混合偏平台 | `app/services/analog_loop/rig.py`（poll 0.2s、CDR 轮询、precheck 2239–2311、concurrent_talk 收尾 2105–2111） |
| 3 | 每例平台重建：rig 启停×71、前转浏览器+登录×2×35、UA 注册/销毁、双 cleanup 串行挂机 6.0s、逐步全页截图、tshark 同步阻塞解析、PBX 日志逐板 SSH | 900–1600s | 平台可消除 | `builtin_actions.py:161-172`、`analog_rig.py:25-32,60-66`、`rig.py:607-639`、`test_tasks.py:730-732`、`runtime_evidence.py:700-714`、`signaling_trace_plugin.py:231` |
| 4 | Web 46 条固定等待：每步 goto 硬烧 2s iframe 探针、通用登录等不存在弹层 5s、页面固定 sleep 成串、apply 验证 3s 网格 | 每 4 步例 12–20s | 平台可消除 | `app/web/page_base.py:171-179`（代码自述 iframe 已失效）、`web_page_plugin.py:294-301`、`apply_verifier.py:197,233` |
| 5 | `retry_count=2` 整条重跑失败条（每轮稳定失败 8–9 条 analog ×40–90s，含 FXS-007 timeout 900s） | 320–800s | 策略层可消除（不改判定） | `app/engine/executor.py:267-288`、`summary.json:26` |
| 6 | 真机物理下限（通话保持、NO.1 逐位拨号、无应答 60s 定时器、CDR 落库滞后、呼叫建立、容量速率下限） | 串行口径 1800–2600s | 下限；**并行下可重叠** | `analog_rig.yaml:50`（no_answer=60）、模板 talk_seconds |
| 7 | **结构性串行（放大器）**：整批单 Celery 任务、顺序/并发两阶段屏障、`is_concurrent` 默认 NO、整批设备租约冲突即整批 SKIPPED、SipManager 单连接串行分发+池未接线 | 有效并行度≈1.0；worker 16 并发槽闲置 15 | 平台结构 | `execution_service.py:352`、`test_tasks.py:405-406,1146-1162,1191-1205`、`test_case.py:242`、`sip_manager.py:263-293`、`sip_terminal_plugin.py:169-191` |

**已排除项（经查非瓶颈）**：11 个验证器本身零等待（纯内存判定，等待全在采集层）；DB/Redis/预检已优化（结果仅 flush 不逐条 commit，预检去重+30s 缓存，`<1.5%`）；SSH 插件连接已缓存；浏览器对 PBXWeb 主路径已是批次级复用。

**数据缺口（Phase 0 必补）**：仓库三份导出文件（summary/matrix/failures）丢弃了逐条 `duration`；逐条 P50/P90 与按验证方式分组耗时只能从 181 活 DB `test_results WHERE step_name='test_complete'` 聚合（`test_result.py:45-60` 有逐步落库，`verification_adapter.py:290-294` 写整条耗时）。模板文件（`testcase_template/cases_analog_rig.json`）与活 DB 已漂移（71 条 analog 模板全绑 `port=0`；TC-FXS-007 DB timeout 已 300→900s；容量模板 6 步占位与活 DB 三腿展开不一致），一切以活 DB 导出为准。

**关键算术约束**：10 倍目标预算 760s 内，容量 3 条现状实测 2158s 独占 2.8 倍预算；`max_concurrent_tests=20` 与 Celery 16 并发现均未被批量路径使用。结论：**墙钟 = Σ全部等待仅因串行；改造后墙钟 = max(各资源车道) + 关键路径**，10 倍靠「去固定开销 × 并行重叠 × 容量车道内部优化」三者乘积，任一单项不够。

### 2.3 成功标准

| 标准 | 验证方法 |
|------|----------|
| 两批并行墙钟 ≤760s：回归批 137 条 ≤760s（对 5662s 基线 ≥7.4 倍）、容量批 3 条 ≤760s（对 2158s 基线 ≥2.8 倍，Phase 0 分段拆解后按物理下限+固定开销另定阈值，决策门 C 拍板）；仅当两批并行重叠且 max≤760s 时称「整轮 10 倍」，否则分项如实报告倍数 | Linux 181 实测，execution 记录起止时间 |
| 状态矩阵对齐：126 条基线全绿必须全绿；6 条持续失败（FXS-002/006/007/030/033/036）与 8 条偶发失败集允许同集合内波动，超出即判调度污染回退 | `all_cases_matrix.csv` 逐条 diff |
| 无新增 BLOCKED/环境误判；证据项（截图/抓包/CDR/转场）字段与改造前同构 | 抽检报告证据完整性；`atip evidence` 门禁 |
| 崩溃恢复不丢不重：worker 中途杀死后恢复执行，已完成用例不重跑、未完成不跳过 | 演练：执行中 kill worker → 恢复 → 矩阵与不中断轮一致 |

---

## 三、架构与技术方案

### 3.1 总体设计：三车道 + 资源锁调度

改造后整轮墙钟 ≈ max(容量车道, analog 车道, Web/SIP 车道) + 尾部重试，其中：

- **调度模型**：保留单 Celery 套件任务（`test_tasks.py:209`）与断点语义，任务内由旧「顺序组先行→并发组 gather」两阶段屏障改为**流式资源调度器**：每用例从步骤参数派生资源键，槽位空闲且资源无冲突即启动。全局并发上限沿用 `max_concurrent_tests`（默认 20，实测下限先设 12 阶梯放量）。
- **资源键（锁）**：`device:capacity`（容量链路独占）、`device:rig-exclusive`（concurrent_talk/precheck 多口场景独占整 rig）、`device:analog-port:pN`（单口 analog 按分配端口）、`device:forward`（前转开通/关闭串行化于同一网管会话）、`device:web`（同一设备 Web 业务串行于单个 page，外车道仍可并行）、`ext:<号码>`（主/被叫号码全局互斥，沿用现租约号码键语义）。锁按字典序获取防死锁。
- **跨批**：DB 资源租约由「批级整设备+全号码、冲突整批 SKIPPED」细化为 `(device,资源)` 粒度、冲突改为排队等待；接线已实现未调用的 `renew`（`resource_lease_repo.py:205-232`，现 TTL 7200s 无续租）。
- **断点恢复（交叉审核必改，§11.2 核对成立）**：流式完成顺序≠提交顺序，checkpoint 指数切片不再适用；但以 `test_complete` 行存在性判 done 不成立——exec374 实测 140 条中 133 条有 `test_complete`、7 条终态为 `test_error`（`executor.py:621` 每 attempt 失败写一行），且 `retry_count=2` 时首 attempt 失败先写 `test_complete(FAILED)` 再重试，两 attempt 间被杀会误判已完成。终态集合经代码核对含：`test_complete`（`verification_adapter.py:293`）、`test_error`、`timeout_attempt_N`/`error_attempt_N`（`executor.py:297,322`）、`sip_manager_unavailable`（:314）、`preflight`（:407）、`case_no_executable_steps`（:436）、`step_resolution`（:504）、`case_number_unhealable`（`case_number_healing.py:50`）、`execution_cancelled`（`test_tasks.py:635`）、worker 侧 `case_not_active/device_unresolved/resource_busy/case_error/concurrent_error`，且 missing 用例无任何行。**修订设计**：新增唯一终态标记 `case_final`（`step_name='case_final'`、`step_index=-1`，每用例至多一行），由 worker 收敛点在 executor 全部重试耗尽后统一写入（正常完成、异常、skip 路径、missing、cancelled 剩余全部经此点）；恢复判据 = 存在 `case_final` 行，counts 按 `case_final.status` 重建。存量批次（无 `case_final`）回退旧 `_resume_point` 指数切片。补回归：重试中断、`test_error`、missing、取消 skip 四个场景各一。
- **并发上下文隔离（交叉审核补入）**：流式调度对原 `is_concurrent=NO` 用例必须照 `_run_concurrent` 模式逐用例独立 `case_session/Repositories/TestContext` 且 `device_config` 深拷贝，主 session 仅串行收敛 counts/checkpoint/`case_final`。现 `_run_sequential` 共用单个 session/context（`test_tasks.py:735-811`）不可直接并行化。
- **车道与预算（交叉审核修订）**：原「analog ≤350s」不成立（FWD 35 条活库实测 1799.1s、单条 51s 且内部结构写死，见 §3.4 决策门 D）。修订后预算以 Phase 0 实测重算：容量车道 ≤760s（门 C 分段后定阈值）、analog 车道（非 FWD 端口并行 + FWD 独立子车道并行）≤600s、Web/SIP 车道 ≤500s，**两批并行墙钟 ≈ max(车道) ≤760s 为目标，任一车道超预算即按 §11.2 分项倍数如实报告，不以整轮 10 倍宣称**。

### 3.2 Phase 1：去固定开销（不改变调度，串行亦生效）

| 项 | 改动 | 证据位置 | 保准确性方式 |
|----|------|----------|--------------|
| Web iframe 探针 | `wait_page_loaded` 的 iframe `wait_for_selector(2000)` 改即时查询（`query_selector` 无等待），不存在则直接主文档 | `page_base.py:171-179` | 内容判据仍是 content_card 选择器，等待方式变即时 |
| goto 网络空闲 | `networkidle` 超时 15000→5000，超时但 URL 已正确且非登录页直接采信 `direct_ok`，否则走原 domcontentloaded 回退 | `page_base.py:116-125` | 登录重定向兜底逻辑保留 |
| 通用登录弹层 | 等「确定」弹层 5s 改 0.1s×10 短轮询 + `count/is_visible` 即时判断（沿用 `login_flow.py:142-148` 已验证模式） | `web_page_plugin.py:294-301` | 弹层真出现时仍点击；主菜单判据不变 |
| 注册轮询网格 | PJSIP 账号注册内层轮询 0.5s→0.05s（进程内状态读，零 IPC） | `sip_account.py:275-284` | 超时上限 10s 不变 |
| CDR/告警细网格 | 重试间隔前密后疏（前 2s 用 0.25s、5s 内用 1s、之后原间隔），总等待窗口与原一致（attempts×interval） | `cdr_collector.py:350-366`、`alarm_collector.py:417-451` | 查询条件与条数判据不变，仅更早发现落库 |
| analog CDR 轮询 | `_cdr` 1s 固定间隔改前 5s 内 0.25s、之后 1s，15s 窗口不变 | `rig.py:691-710` | 同上 |
| tshark 阻塞 | `_parse_pcap` 的同步 `subprocess.run`、停抓包的同步 `wait` 改 `asyncio.to_thread`。**注意（交叉审核）**：`_process/_capture_files/_traces` 是 registry 单例字段，并行 SIP 用例会互相覆盖/误停，Phase 2 须先按 capture_id（用例标识）分区隔离 process/pcap/traces 再谈并行抓包；「start 时清空 `_traces`」不可行（会清掉他例证据），改分区后按区清理 | `signaling_trace_plugin.py:198-231,254-258` | 输出字节级不变；并行化前置修复 |
| 验证五路采集 | 话机状态仍先行（其刷新 `call_completion_proven` 是 CDR 跳过判据前置，顺序不可乱），其后 CDR+告警+信令+设备配置四路 `asyncio.gather`；`collect_signal_events_from_uas` 逐 UA 等待改 gather | `verification.py:509-542,1766-1772` | `return_exceptions` 后重抛首异常，失败语义不变；证据字段集合不变 |
| 截图时机 | 全页截图不变（证据口径），改后台任务、验证前统一收割，把单例证据时间与步骤关键路径重叠 | `runtime_evidence.py:680-714,734-751` | 文件内容与命名不变 |

### 3.3 Phase 2：会话复用（消除每例重建）

| 项 | 改动 | 证据位置 | 保准确性方式 |
|----|------|----------|--------------|
| analog 共享 rig | executor 路径照 CLI 已有模式（`scripts/analog_rig.py:190-302` 一次建 rig 循环复用全部场景），批次内复用 SSH/ESL/DB/10 UA；`builtin_actions` 按 (host,ssh用户) 缓存，套件末统一 stop | `builtin_actions.py:161-172`、`analog_rig.py:69-93`、`rig.py:158-231` | 每场景仍 start/stop_monitor 语义（见下条模式切换），清理标准不变 |
| rig 共享模式监控（交叉审核修订） | 现 `start_monitor()` 重置 `_transitions`（`rig.py:401-404`），多窗口并发必互覆盖。改 **append-only 全局历史 + 每场景独立窗口登记**：monitor rig 级常驻只启停一次，场景入口登记窗口（起止单调钟+端口两线），出口按窗切片（起点补 `[0.0, 窗前状态]`、终点补采，对齐现行 `stop_monitor` 补采逻辑 `rig.py:406-429`）；`analog_line` 验证器仅用状态子序列与末态空闲、不读时间戳，切片一致即等价。**必须覆盖三处直调路径**：`scenario_call_forward`（`rig.py:1071/1165`）、`scenario_trunk_inbound`（:1751/1769）、`_sip_inbound_via_uac`（:1956，且其 stop 在 cleanup 之后、又嵌在 `_run_scenario` 内双重 stop）——统一走窗口 API，各场景终态采样点顺序差异显式保留登记；非共享路径代码原样保留 | `rig.py:305-324,379-429,1071/1165,1751/1769,1956` | transitions 结构/语义不变；金丝雀逐条比对（§6.3） |
| analog 端口级清理与连接池 | 新增 `cleanup_port(p)`（只挂本口应答 UA、只等本口两线空闲）替换共享模式下全局 `cleanup()`/`hupall`（`rig.py:607-639`）；`precheck()` 逐口循环内的全局 `cleanup()` 同步改端口级（:2278,2311）再谈逐口 gather；`AnalogDb` 池 `maxsize=2`（`db.py:52-53`）扩至 8 并压测；并发 `_cdr` 的 `Caller IN(...) OR Callee IN(...)`（`db.py:137`）共享 caller 489992/489999 会互捞他口话单，须在证据层按（端口号码对 legs）预过滤、原始 records 不得混他口（逐场景核对 `_legs_between`/`_cdr_dir` 过滤口径）；ESL 单缓冲事件（`esl.py:154`）消费方按 dest 过滤、端口唯一可接受，列合金丝雀回归项。`cleanup()` 全空闲后置干净标记，`stop()` 不再无条件二次 cleanup | `rig.py:198-200,607-639,2278/2311`、`db.py:52-53,137`、`esl.py:154` | 清理后仍断言目标端口空闲才算干净 |
| 音频重叠 | `_duplex_tone` 上/下行两方向 `gather` 并行（现串行 1.5s+1.5s）；`scenario_inbound_answer` 的音频测量与 `talk_seconds` 睡眠重叠（任务并发） | `rig.py:326-339,743-747` | 录音时长/频点/判据不变，只是与通话保持同窗 |
| 前转会话与 FWD 车道（交叉审核修订，详见 §3.4 决策门 D） | `forwarding_config._start_number_session` 每次 open/close 都 launch+登录（`forwarding_config.py:261-276,306`），且每例 close-before-open+open+close 共 3 次 Web 操作、finally 还 `forward_api.stop()` 销毁会话（`rig.py:1156-1164`）。修订：共享 rig 下 FWD 会话改为按 FWD 车道常驻（page 不销毁、登录一次，rig 批次末统一 stop）；保留 close-before-open 幂等语义；rig 层前转操作锁防同车道页面争夺。仅复用浏览器而不消除重复登录不计入收益 | `analog_rig.py:17-66`、`forwarding_config.py:261-336`、`rig.py:1008-1014,1156-1164` | 网管开通路径（页面操作）不改，只改会话生命周期 |
| SIP UA 常驻池（交叉审核修订） | `teardown_case` 挂机后**轮询确认**：无活动呼叫（`call_id` 空）且仍 registered（0.1s 间隔、上限 5s）才返回池；挂机异常不再 debug 吞掉而走销毁重建；返回池前 `clear_signal_events(ua)`；`_create_terminal_idempotent` 复用分支增活动呼叫检查（非空闲销毁重建）；池设上限（默认 64）+空闲 TTL 淘汰、批次末 `teardown()` 全销毁保留。现 `_clear_case_signal_events` 仅清 DB caller/callee 与步骤参数 UA（`step_runner.py:292-318`），内部共享 UA 不在清理范围，常驻池自身清理不可省略。UDP 探针终端仍注销不驻留。开关 `sip_ua_resident_pool` 可回退 | `sip_terminal_plugin.py:996-1023,568-595`、`step_runner.py:292-318`、`test_tasks.py:730-732` | 补回归：挂机失败/残留 call/事件隔离/SipManager 重启重注册/同号码连续用例 CDR 时间窗串话 |
| IPC 并行 | 维持单连接 request_id 多路复用（现并发路径已证可行，`test_tasks.py:873-880` 注释），靠 UA 常驻消灭 create_ua 在 SipManager 分发循环内的长时间阻塞（`sip_manager.py:263-293,447-453`）。`SipClientPool` 接线留作后续项（现 `get_client` 轮询信号量只护选择、不护占用，直接启用收益有限） | `sip_client.py:115-146,401-548` | 不扩大改动面 |
| 采集池复用 | CDR/告警采集器、device_config 验证器的 DeviceDb 按批复用（现每例/每判据建池关池 2+N 次） | `cdr_collector.py:113-128`、`verifiers/device_config.py:98-121`、`device_access.py:49-61` | 查询逻辑不变 |

### 3.4 Phase 3：端口分片与容量车道（各有决策门，门未过自动降级）

**analog 端口分片与资源键（交叉审核修订）**：资源键必须从**场景有效参数**派生（建立「场景 → 资源键」单一表，以 rig 场景实现逐场景登记为准），禁止只按 DB `caller_number/callee_number` 派生——模拟线路实际占用每端口 FXS/应答号码与内部 UA/中继目标，DB 字段多为通用值，只按 DB 派生会漏锁（误并行）或全串行化。已知写死项：`scenario_call_forward` 固定 `p0=cfg.port(0)`、`p1=cfg.port(1)`（`rig.py:1041-1042`）、caller 489994、occupy 489993、ip 目标 489995（:1043-1050）；tandem/trunk 共享 6801200/6801601 与中继目标。单口场景轮转分配端口 0..7（`analog_shard_port_count`，默认 8；8/9 口为 254 局向默认排除）经 ContextVar 注入 `builtin_actions`；多口场景（concurrent_talk/precheck/tandem）不分片取 rig 独占锁。**同 rig 并发前提 = §3.3 切片监控（窗口 API 覆盖三处直调路径）+ `cleanup_port` 逐口清理 + CDR 证据预过滤**。

**FWD 独立车道（决策门 D，交叉审核新增）**：活库 exec374 实测 FWD 35 条合计 1799.1s、单条 51.0–54.1s，占 analog 约 40%；单条构成含 3 次 Web 操作（close-before-open/open/close）各 launch+登录、no_answer 模式 80s 等待窗（`rig.py:1122`）。原「前转串行子组 + analog ≤350s」预算不成立，删除。方案 A（本期推荐）：FWD 拆 ≤4 条独立子车道，每车道独占 {主体（FXS 端口号或 IP 号）、caller（489994 型）、occupy（489993 型，仅 busy）、目标（FXS 端口或 IP 号）}，号码从保留池（489975–993 与 486017–025）按车道分配，`scenario_call_forward` 改参数化（subject/target/caller/occupy 由 rig 按车道派生，不再写死 p0/p1 与 cfg 单例号），WebForward 会话按车道常驻（§3.3）。方案 B（降级）：A 的设备侧独立性金丝雀不过时，FWD 整组拆出单独批次/车道单独验收。**门 D 前置**：先以集成实测确认 FWD 单条在「会话常驻」下的真实耗时与车道独立性，再重算 analog/FWD 车道预算（以实测×车道数核算，不预设 350s）。

**容量车道（决策门 C，交叉审核修订：rate 不作核心杠杆）**：逐腿日志实测 G711A 100 呼 180s、G729 50 呼 183s、AMR 50 呼 183s（合计 546s 与 session 记录 546.4s 自洽）、020 用例 2000 呼 1063s；而并发受限下限分别为 20/10/10/200s。按 `max(ncalls/rate, ncalls×talk/concurrency)` 公式，rate 10→50 不改变并发受限下限（100 呼恒 20s、2000 呼恒 200s），每腿高出约 160s 是远端 runner 固定段（UAS READY 等待、sipp 启停、tcpdump/媒体门禁、CDR 查询、清理，`capacity_sipp_load.py:211` 远端 runner 本地不可见），且 ramp 提速有过载误报风险。**修订**：T-000 必增远端 runner 分阶段时间戳拆解（各段耗时落证据），未拆解前不以改 rate 为主方案（rate 参数化仅保留可选微调）；三编解码腿串行保持不变（并行改变单链路总负载）；拆批作为门 C 可选结论：容量 3 条拆出回归批——回归批 137 条 ≤760s（7.4×）、容量批单独按「物理下限+分段实测固定开销」定阈值（门 C 拍板时定数）单独验收；两批并行重叠时墙钟取 max。是否拆批须评审拍板，不由实施方自行决定。

**Web 并行（二期，Phase 4）**：同一设备 Web 业务先按 `device:web` 锁串行（单 page 结构），Phase 1 弹层/探针修复后单例已大幅下降；二期若需并行，改 per-device 单 page 为每车道 BrowserContext（`web/session.py:70-87`），以设备并发会话上限实测（2→4 阶梯）为门。

### 3.5 重试策略（不改判定）

`executor.py:267-288` 语义（retry_count=总尝试次数、PASSED/SKIPPED 提前返回、其余整条重跑）保持逐字不变。加速仅来自：失败烧满路径被 Phase 1/2 组件压缩（清信令与释放等待 gather、CDR 细网格早停）。**不实施「延迟重试车道」**（二轮执行会写两份 test_complete 行、改变报告聚合口径，风险不划算）；已知持续失败 6 条保留原 retry，但其单次成本由 Phase 3 的 precheck 逐口 gather 与逐口清理压缩（现 FXS-007 timeout 900s 为上限非典型值）。

### 3.6 关键决策表

| 决策 | 理由 | 替代方案（未采用原因） |
|------|------|------------------------|
| 流式资源调度 + `case_final` 唯一终态恢复 | 两阶段屏障与指数 checkpoint 是结构墙；以 `test_complete` 行判 done 有重试歧义且遗漏终态（交叉审核核实成立） | 保留组结构仅调顺序：容量组无论前后都全额计入；done-set 按行存在性：误跳次 attempt 失败条 |
| 容量走独立资源锁车道、三腿保持串行 | 锁使容量与其它车道重叠、三容量互串行不变；并行编解码会改变被测负载 | 三腿并行：改变 50 并发断言的物理含义 |
| 共享 rig 切片监控而非多 rig | 多 rig = 多 SSH/ESL 会话，撞设备 sshd MaxSessions 与 FS 单实例干扰面更大 | 每端口一 rig：连接数与设备侧会话不可控 |
| UA 常驻+空闲校验，不改 SipManager 分发模型 | 分发模型改动触及 pjsua2 线程契约，Windows 无法验证；常驻后长阻塞 handler 基本消失 | SipManager 按请求并发分发：需真机回归，列远期 |
| 不动 DB/Redis/预检层 | 审计证实 <1.5%，且现行 flush-not-commit 已优化 | — |

---

## 四、任务分解

### 4.1 任务列表

| 任务ID | 任务描述 | 优先级 | 依赖 | 预计时间 | 状态 |
|--------|----------|--------|------|----------|------|
| T-000 | Phase 0 度量：活 DB 逐条耗时聚合脚本（按最终终态去重，禁止按 `test_complete` 简单求和）+ 容量远端 runner 分阶段时间戳拆解 + FWD 单条耗时构成实测 + 活 DB 140 条参数导出，校准预算表 | P0 | 无 | 1–2d | 离线已实现（`scripts/ci/case_timing_report.py`、`scripts/capacity_sipp_load.py` 分阶段埋点；181 活库实测导出待执行） |
| T-001 | Phase 1 快速项：iframe 探针、goto 5s 门、登录弹层、注册 0.05s、CDR/告警/rig-CDR 细网格、tshark to_thread、验证 gather、截图后台化 | P0 | T-000 | 3–5d | 已实现（离线单测通过；rig-CDR 细网格在 T-002 共享 rig 中落地） |
| T-002 | Phase 2 会话复用：共享 rig+窗口监控（覆盖三处直调路径）+逐口清理+CDR 预过滤+单次清理、双向音频 gather、FWD 车道会话常驻+操作锁、UA 常驻池（空闲轮询校验+清事件+池上限/TTL）、抓包按 capture 分区隔离、采集池复用 | P0 | T-001 | 5–8d | 已实现（离线单测通过；真机 8 端口金丝雀待 T-005） |
| T-003 | Phase 3 调度：流式资源调度器（逐用例独立 session/context/配置深拷贝）、场景→资源键单一表、端口分片注入、`case_final` 唯一终态+恢复、租约细化+renew 接线（配置开关 + 金丝雀门） | P0 | T-002 | 5–8d | 已实现（离线单测通过；锁/分片开关默认开启，可逐项回退） |
| T-004 | 容量车道：仅 Phase 0 分段结论出来后定杠杆（rate 参数化仅可选微调）；决策门 C 拍板拆批与否及容量批阈值 | P1 | T-000 | 2–3d | 待决策门 C（分段埋点已就绪，未改 rate/未拆批） |
| T-005 | 回归与验收：unit 全量、golden 状态矩阵金丝雀（10 口同场景并发 vs 串行翻转比对）、Linux 181 实测一轮+崩溃恢复演练 | P0 | T-003,T-004 | 2–3d | 进行中：本机离线单测/回归子集已跑；Linux 181 真机实测与金丝雀待执行 |

### 4.2 TDD 步骤（每任务同构，此处给 T-003 示例，其余任务照此模式先红后绿）

**红**：
```python
# tests/workers/test_resource_scheduler.py（新增）
def test_done_set_resume_skips_completed_cases():
    # 已有 test_complete 行的用例不重跑；无终态行的用例（半截执行）必须重跑
    remaining = filter_done_cases(canonical_ids, done_ids={"test_complete": {102}})
    assert 102 not in remaining and 103 in remaining

def test_capacity_cases_serialize_on_lock_but_overlap_others():
    plan = case_resource_plan(capacity_case)
    assert plan.locks == {"cap:198.51.100.6"}  # 独占锁串行于彼此，与 SIP 车道无冲突键
```

**绿**：在 `app/workers/test_tasks.py` 落 `_case_resource_plan()`（纯函数：步骤 JSON 递归收集 action/scenario + case 字段派生锁键）与 `_filter_done_cases()`；调度器以 `asyncio` 任务池消费。

**重构**：
- [ ] 资源键派生逻辑与 executor 的动作表单一来源对齐（动作名以 `app/engine/actions.py` 为准，禁止在 worker 内另写动作名单）
- [ ] `_run_sequential/_run_concurrent` 保留为 `resource_scheduling_enabled=False` 回退路径，禁止删除以便回滚

---

## 五、文件清单

### 5.1 新增文件

| 文件路径 | 用途 |
|----------|------|
| `scripts/ci/case_timing_report.py` | Phase 0 度量脚本：按 execution 聚合逐条/逐步耗时（--json 输出） |
| `tests/workers/test_resource_scheduler.py` | 资源键派生 + done-set 恢复单测 |
| `tests/services/test_rig_shared_monitor.py` | 切片监控/逐口清理单测（fake states/esl） |
| `tests/capabilities/test_sip_ua_resident.py` | UA 常驻池 teardown 行为单测 |

### 5.2 修改文件

| 文件路径 | 修改内容 |
|----------|----------|
| `app/workers/test_tasks.py` | 流式调度器、done-set 恢复、租约细化、批次末 teardown 共享 rig |
| `app/config.py` | 新增开关：`resource_scheduling_enabled`、`analog_shared_rig`、`analog_port_sharding`、`analog_shard_port_count`、`sip_ua_resident_pool`（全部默认按 §3 设计，可逐项回退） |
| `app/engine/builtin_actions.py` | 共享 rig 缓存获取、端口分片 ContextVar 注入 |
| `app/services/analog_loop/rig.py` | 共享模式（常驻监控+时间窗切片）、`cleanup_port`、清理幂等标记、`_cdr` 细网格、`_duplex_tone` 双向 gather、precheck 逐口 gather |
| `app/capabilities/analog_rig.py` | `build_rig(shared=)` 透传、WebForward 会话复用+操作锁 |
| `app/capabilities/sip_terminal_plugin.py` |，常驻池 teardown（开关控制） |
| `app/capabilities/web_page_plugin.py` | 登录弹层短轮询 |
| `app/web/page_base.py` | iframe 即时探针、goto 5s 网络空闲门 |
| `app/protocol/sip/sip_account.py` | 注册轮询 0.5s→0.05s |
| `app/services/cdr_collector.py`、`app/services/alarm_collector.py` | 前密后疏重试间隔，总窗口不变 |
| `app/engine/verification.py` | 四路采集 gather、逐 UA 等待 gather |
| `app/engine/runtime_evidence.py` | 截图后台化（收割点不变） |
| `app/capabilities/signaling_trace_plugin.py` | tshark/停抓包 to_thread、traces 每启清空 |
| `app/scenario_templates/capacity_codec_matrix.yaml` | 仅当决策门 C 拍板后调整 `rate` 默认（10→50），并同步活 DB slots |

---

## 六、验证标准

### 6.1 功能验证

| 验证项 | 验证方法 | 预期结果 |
|--------|----------|----------|
| 状态矩阵对齐 | Linux 实测一轮后与 exec374/375 矩阵逐条 diff | 126 全绿不回归；失败集合 ⊆ 基线 14 条不稳定集 |
| done-set 恢复 | 执行中途 kill worker，恢复后比对矩阵与完整轮 | 已完成不重跑（无重复 test_complete 行）、半截用例重跑、无跳过 |
| 证据同构 | 抽检 analog/Web/SIP 各类证据字段 | transitions 结构、截图、抓包解析、CDR 对账与改造前同构 |
| 回退开关 | 逐项关闭新开关跑小批 | 旧顺序路径/旧每例建 rig/旧 UA 销毁行为逐项恢复 |

### 6.2 性能验证

| 指标 | 目标值 | 验证方法 |
|------|--------|----------|
| 整轮墙钟 | ≤760s | 181 实测 execution 起止 |
| analog 单例平台固定 | 非 FWD 场景级平台固定 ≤6s（共享 rig 后）；**FWD 单条基线 51s**（活库 exec374），车道化后以实测为准重算（门 D 前置实测，不预设 ≤10s） | `case_timing_report` 按最终终态去重聚合测 `analog_case` 步：建 rig 摊销应≈0、双 cleanup 与每例 Web 登录摊销消失、FWD 三次 Web 操作耗时分列 |
| Web 单步 goto 固定 | 2s 探针 + 5s 登录摊销 → ≈0 | 步骤级耗时抽样 |
| 容量分段耗时 | 远端 runner 各段（UAS 就绪/sipp 执行/抓包/媒体门禁/CDR/清理）时间戳齐全，每腿 160s+ 固定开销可定位归属 | Phase 0 分段记录（门 C 前置；未拆解前 rate 不作杠杆） |

### 6.3 安全验证

| 验证项 | 验证方法 | 预期结果 |
|--------|----------|----------|
| 并发隔离金丝雀 | 同一 analog 场景 8 端口并发 vs 串行基线结果比对（transitions/音频/CDR/判定全同） | 不一致即关端口分片开关回退单口 |
| 并发 UA 隔离 | 两用例同号码并发被拒绝路径保留（`_claim_terminal` 占用报错→该例 ERROR 可见，不静默串扰）| 冲突显式失败，不污染 |
| 租约安全 | 跨批同资源第二批排队等待不整批 SKIPPED；TTL 续租在 >2h 批次不失效 | 无互串、无假绿 |
| 真机边界合规 | 所有实测经 `atip lease` 预约，既有门控不变 | 不绕过 |

---

## 七、风险评估

### 7.1 技术风险

| 风险 | 可能性 | 影响 | 缓解措施 |
|------|----------|------|----------|
| 同 rig 并发时 ESL 事件订阅/通道查询串扰（`_find_channel_event` 按被叫号过滤，应为端口独立；`show channels count` precheck 假设无并发干扰） | 中 | analog 结果污染 | 金丝雀门（§6.3）；precheck/concurrency 取 rig 独占锁 |
| 切片监控边界（窗前状态补采、终态漏采）使 transitions 与串行不一致 | 中 | 证据误判 | 非共享路径保留；金丝雀逐条比对 transitions |
| done-set 恢复把半截用例误判已完成 | 低 | 漏跑 | done 定义严格（仅终态行）；半截用例必无 test_complete 行 |
| FWD 前转号码单例参数化若强行推进会串扰设备配置 | 高（若推进） | 配置互踩 | 本期不参数化，forward 锁串行整组；参数化列二期 |
| rate 10→50 改变容量过载形态致失败率虚增（过载爬坡过快） | 中 | 容量误报 FAIL | 决策门 C 前置；失败率异常可回滚参数，断言（完成数/成功率）不变 |
| Web 设备侧并发会话上限未知（<4 车道） | 中 | Web 用例误报 | 本期 web 锁串行整车道，二期以阶梯实测为门 |
| SipManager 单连接下长 handler（create_ua 10s 轮询）阻塞其它并发 RPC | 低（常驻后罕发） | 偶发超时 | UA 常驻消灭高频建号；保留 pool 接线为后续项 |
| Windows 本地无法验真机并发语义 | 高（已知） | 181 实测才暴露 | 全部并发项设开关+金丝雀，单项可回退 |

### 7.2 进度风险

| 风险 | 可能性 | 影响 | 缓解措施 |
|------|----------|------|----------|
| Phase 0 证实容量批时为设备必需等待，760s 整轮不可达 | 中 | 验收口径变更 | 决策门 C：拆批夜间跑，回归批 137 条单独验收（须评审拍板） |
| 活 DB 参数与模板漂移导致 T-000 结论推翻部分估算 | 中 | 预算重排 | 全部以 Phase 0 导出为准开工，估算仅作排序依据 |
| FXS 持续失败 6 条与 FXS-007 内部重试（rig 内 2 次整口+线测 3 次）仍烧时 | 高（已知） | analog 车道尾巴长 | precheck 逐口 gather 压缩；明确失败条保持证据口径，不为速度改判 |

---

## 八、审批流程

### 8.1 审批人

| 角色 | 姓名 | 审批状态 |
|------|------|----------|
| 技术负责人 | 待指定 | 待审批 |
| 交叉审核（真机/设备侧） | 待指定 | 待审批 |
| 交叉审核（平台/SIP 栈） | 待指定 | 待审批 |

### 8.2 审批记录

| 日期 | 审批人 | 审批意见 | 审批状态 |
|------|--------|----------|----------|
| 2026-12-18 | — | 交叉审核征集稿（本轮上传目的） | 草稿 |
| 2026-12-18 | OpenCode（交叉审核：平台/SIP 栈） | 方向合理，Phase 0/1/2 可推进；Phase 3 有 4 个 P0 设计缺口需补齐。重点项 1/4/5 现方案不成立，第 2 项不认可 rate 10→50 为核心杠杆（拆批原则同意但须明确验收口径），第 3 项可有条件等价。详见 §11 / §11.1。 | 有条件通过 |

**重点审查项（请审核人优先回复）**：
1. §3.1 done-set 恢复定义是否覆盖全部「已完成」判定（skip 路径行集合是否完备）？
2. §3.4 容量决策门 C：rate 10→50 是否可接受？若批时证实为设备必需等待，拆批（容量移出回归批、单独夜间口径）是否同意？
3. §3.3 共享 rig 切片监控的 transitions 语义与现 verifier 消费口径是否逐字等价？
4. §3.4 FWD 组本期串行（forward 锁）后 analog 车道预算是否成立，还是必须本期就参数化前转号码（需设备侧验证）？
5. UA 常驻池的空闲校验是否充分（残留 call/CDR 串话风险）？

---

## 九、执行记录

### 9.1 任务执行状态

| 任务ID | 开始时间 | 完成时间 | 执行者 | 状态 |
|--------|----------|----------|--------|------|
| T-000 | 2026-12-18 | 2026-12-18（离线） | OpenCode | 离线脚本+埋点完成；181 活库 `--execution-id` 导出与容量/FWD 真机分段实测待执行 |
| T-001 | 2026-12-18 | 2026-12-18 | OpenCode | 完成（含新增单测；rig-CDR 细网格随 T-002 落地） |
| T-002 | 2026-12-18 | 2026-12-18 | OpenCode | 完成（共享 rig/UA 常驻池/抓包分区/采集池复用；真机金丝雀待 T-005） |
| T-003 | 2026-12-18 | 2026-12-18 | OpenCode | 完成（流式调度+case_final+租约排队等待/续租+端口分片；默认开关可回退） |
| T-004 | — | — | — | 阻塞于决策门 C（未改 rate，未拆批） |
| T-005 | 2026-12-18 | — | OpenCode | Windows 离线单测/回归子集已跑；181 真机一轮 140 条、8 端口金丝雀、崩溃恢复演练待执行 |

### 9.2 问题记录

| 问题 | 发现时间 | 解决时间 | 解决方案 |
|------|----------|----------|----------|
| 逐条耗时在仓库导出中缺失 | 2026-12-18 | 2026-12-18 | `scripts/ci/case_timing_report.py`：支持 `--input` 离线聚合与 `--execution-id` 活库聚合（按 `case_final` 去重，旧批次回退最新终态行），`--export-cases` 导出用例参数 |
| 容量远端 runner 批时不可见（本地仓库） | 2026-12-18 | 2026-12-18 | `scripts/capacity_sipp_load.py` 在 stderr 输出机器可解析的 `phase=<name> ts=<epoch>` 阶段时间戳并在 JSON 输出 `timeline`（wrapper 段 + 远端带时间戳标记解析）；远端脚本内部分段仍需 181 原始日志实测 |
| 模板与活 DB 全面漂移（端口全 0、timeout/retry/capacity slots） | 2026-12-18 | — | Phase 0 以活 DB 导出为准（`--execution-id --export-cases`，待 181 执行） |
| Windows 本机环境无 ruff/playwright、asyncpg 轮子 DLL 加载失败、系统代码页 GBK 致部分旧脚本测试（lock/observability/rtp-live）失败 | 2026-12-18 | — | 与本次改动无关的本机环境差异；已装 celery/redis 以跑 worker 单测，新增/修改模块的离线单测全部通过 |

---

## 十、总结与复盘

### 10.1 成果

- 完成四路平行只读审计（引擎/插件验证器/用例分布/基础设施），量化基线与结构性根因（有效并行度≈1.0、每例重建、固定等待网格、容量批时黑盒）。
- 形成三阶段方案：去固定开销（串行即生效）→ 会话复用与资源调度（核心倍增）→ 端口分片与容量车道（各带决策门）。

### 10.2 经验教训

- 逐条耗时必须随执行结果一并导出，否则复盘只能靠代码推导量级。建议 `case_timing_report` 落为常设脚本。
- 模板文件（`testcase_template/`）与活 DB 漂移是系统性问题：容量 slots、analog 端口绑定均以 DB 为准，模板仅作结构参考。

### 10.3 改进建议

- 远期：SipManager 按请求并发分发 + `SipClientPool` 正确接线；Web per-device 多会话；FWD 号码逐口参数化（需设备侧独立性验证）；`atip unit` 4252 条单测串行执行可另行用 xdist 分片（不在本 Plan 口径内）。

---

## 十一、交叉审核回填区

| # | 审核人 | 日期 | 结论（通过/有条件通过/驳回） | 意见与修改要求 |
|---|--------|------|------------------------------|----------------|
| 1 | OpenCode（交叉审核：平台/SIP 栈） | 2026-12-18 | 有条件通过 | Phase 0/1/2 可按计划推进；Phase 3 暂不能直接实施。必改：① done-set 补齐全部终态并解决重试多 `test_complete` / 步骤行同名歧义；② 容量不把 rate 10→50 当核心杠杆，Phase 0 必须先拆解远端 runner 180s 固定耗时，拆批须明确 137 条验收口径；③ 共享 rig 切片需按场景窗口隔离、覆盖 3 处直接 monitor 路径，并清理全局 `hupall`/CDR 串扰/固定端口问题；④ FWD 35 条实测 1799.1s（51s/条）且写死 p0/p1/内部号码，analog 350s 预算不成立，须拆独立车道或本期改造；⑤ UA 常驻须等待空闲确认、失败销毁、清事件、设池上限。另补 P0：调度任务独立 session/context、抓包插件按 case 隔离、资源键从有效参数派生。详见 §11.1。 |
| 2 | | | | |
| 3 | | | | |

### 11.1 审核意见明细（OpenCode，2026-12-18）

> 审核基线：CNB `origin/master` `94f26d37`（本文档 320 行）；代码与 181 活库只读核对。结论：**有条件通过**。

#### 对五个重点审查项的回复

1. **§3.1 done-set 恢复：不完整且有重试歧义（必改）**
   - 遗漏终态：`test_error`、`timeout_attempt_N`/`error_attempt_N`、`sip_manager_unavailable`、`preflight`、`case_no_executable_steps`、`step_resolution`、`case_number_unhealable`、`execution_cancelled`；另 `missing` 用例无 result 行。exec374 实测 140 条中 133 条有 `test_complete`、7 条无（终态 `test_error`，16 行合计 1481.7s），按现方案恢复会重跑这 7 条。
   - `retry_count=2` 首次 attempt 失败会先写 `test_complete(FAILED)` 再重试；worker 在两次 attempt 间被杀时，“存在 test_complete 行即完成”会漏掉第二次尝试。且 `test_results` 同时存步骤行（`step_name` 为步骤描述/自定义名），存在同名碰撞与步骤级 SKIPPED 误判风险。
   - 要求：增加唯一终态标记（如 `case_final`）或严格按“最新终态 + 尝试耗尽”判定；补齐全部终态与 missing；按终态重建 counts；补“重试中断/`test_error`/missing/取消 skip”回归。

2. **§3.4 容量决策门 C：不认可 rate 10→50 为核心杠杆；拆批原则同意但须明确口径**
   - 容量日志实测：G711A 100 呼 180s、G729 50 呼 183s、AMR 50 呼 183s（理论下限 20/10/10s）；020 2000 呼 1063s（理论 200s）。固定高出的 160s+/腿不在爬坡速率。
   - 按本文公式，`rate 10→50` 不改变并发受限下限：100 呼 `max(100/rate, 100×10/50)` 恒为 20s；2000 呼 `max(2000/rate, 2000×5/50)` 仍为 200s（爬坡 200→40s 但并发 50 时限不变）。未查明远端 runner（UAS READY、sipp、tcpdump/媒体门禁、CDR 查询、清理）分阶段耗时前，不应以改 rate 作为主方案，且 ramp 50/s 增加过载误报风险。
   - 同意将“容量 3 条拆出回归批、单独验收”作为可选决策门结论，但须评审拍板并同步修改 §2.3/§6.2：回归批 137 条 ≤760s（对 5662s 基线约 7.4×），容量批单独以物理下限/独立阈值验收。T-000 必增远端 runner 分阶段时间戳。

3. **§3.3 共享 rig 切片 transitions：验证器口径可有条件等价，但现设计缺并发隔离**
   - `analog_line.py` 仅用状态序列做子序列匹配与 `must_idle` 末态检查，不读时间戳；切片序列一致即等价。
   - 但 monitor 为实例级单例，`start_monitor()` 重置 `_transitions`；多端口并发窗口会互相覆盖。须改 append-only 历史 + 每场景独立窗口/ContextVar，按端口两线切片。
   - 须覆盖 3 处直接 start/stop 路径：`scenario_call_forward`（1071/1165）、`scenario_trunk_inbound`（1751/1769）、`_sip_inbound_via_uac`（1956，嵌套双重 stop）；保持各场景终态采样点（先 stop_monitor 后 cleanup 与先 cleanup 后 stop_monitor 的现有差异）。
   - 同 rig 并发还需：`cleanup_port` 替换全局 `hupall`；`precheck()` 内部每口调用全局 `cleanup()`，其“逐口 gather”必须同步改端口级清理并验证 OAM/Web 并发；`AnalogDb` 连接池 maxsize=2 需扩容/压测；`EslClient` 事件缓冲共享需确认端口过滤；`cdr_window` 为 `Caller IN (...) OR Callee IN (...)`，多口共享 caller 489992/489999 会互捞 CDR，需独立号码/时间窗或明确证据口径。
   - FWD 写死 `p0=cfg.port(0)`/`p1=cfg.port(1)`，端口分片轮转须排除或固定占用 p0+p1，否则端口锁与 `cleanup_port` 对不上实际线路。

4. **§3.4 FWD 串行 + analog 350s：预算不成立（必改）**
   - 活库 exec374：35 条 FWD 合计 1799.1s，单条 51.0–54.1s；71 条模拟线路合计约 4459s（成功 2977.4s + 7 条 error 的 `test_error` 1481.7s），FWD 约占 40%。
   - 35 条全部共用固定端口 p0/p1、`forward_caller=489994`、`forward_occupy_caller=489993`、目标 489995/486017 等；`rig.py:1041-1046` 写死端口与号码。仅按 DB `caller_number/callee_number` 派生号码锁会漏锁内部 UA/端口并允许冲突并发，实际仍全组串行。
   - 350s 预算要求：全串行 ≤10s/条，或两车道（21 条最大车道）≤16.7s/条；现为 51s。且 `forwarding_config._start_number_session` 每次 open/close 都 `launch+login`，仅复用浏览器会话而不去掉重复登录无法消除主要开销；`WebForwardApi.stop()` 每例 finally 销毁会话也需调整。
   - 要求：二选一并写入任务/验收：① 将 FWD 拆出独立车道/时长预算并重算总墙钟；② 本期改造 `scenario_call_forward` 支持独立端口/主体/内部 caller 两路执行并补设备侧独立性验证；Phase 1/2 后必须以实测 FWD 单条耗时重新核算 350s。

5. **§3.3 UA 常驻池空闲校验：不充分（必改）**
   - `teardown_case()` 当前挂机异常只 debug 忽略；改为保留注册态后未等待挂机完成、未校验 `call_id`/`calls` 清空与仍 registered；`_create_terminal_idempotent()` 只查 registered 不查活动呼叫。
   - `_clear_case_signal_events()` 仅清主被叫与步骤参数 UA，内部共享 UA（489994/489993/489995、应答 UA 等）常驻后事件跨用例累积；池无上限/TTL、批次异常残留未处理。
   - 要求：teardown 挂机后轮询 status 确认无活动呼叫且仍 registered（超时失败则销毁重建）；复用前同样空闲校验；返回池前清 `signal_events`；设池上限/空闲淘汰/TTL；补挂机失败、残留 call、事件隔离、SipManager 重启重注册、同号码连续用例 CDR 串话回归。

#### 其他 P0 设计缺口（Phase 3 前必须补入文档与测试）

- **并发执行上下文隔离**：`_run_sequential` 共用单个 `repos/session/TestContext`，`_run_concurrent` 才为每任务建独立 `case_session`/`Repositories`/`TestContext` 并拷贝 `device_config`。流式调度跑原 `is_concurrent=NO` 用例必须采用每用例独立 session/context/配置深拷贝，结果与 `checkpoint.advance/counts` 由主 session 串行收敛，否则并发 flush/commit、计数与 checkpoint 竞态。
- **抓包插件共享态**：`SignalingTracePlugin` 的 `_process`/`_capture_files`/`_traces` 为 registry 单例字段；并行 SIP 用例会互相覆盖进程/停止错对象，计划中“每次 start 清空 `_traces`”会清掉其他用例证据。须按 `case_id` 隔离 pcap/process/traces，或将抓包用例串行化，并补并发隔离测试。
- **资源键基于有效执行参数**：FWD 固定 p0/p1 与内部 caller，模拟线路实际用每端口 fxs/answer 号码而 DB 是通用 489992/486016；trunk/tandem 还共享中继与目标号码。须建立“场景/有效参数 → 资源键”单一表，显式 pin 固定端口/固定号码场景，避免漏锁或把 71 条 analog 全串行化。
- **共享 rig 并发安全测试**：全局 `hupall`、CDR OR 共享 caller 串扰、`AnalogDb` 2 连接池、ESL 单连接事件缓冲、precheck 全局 cleanup 均需纳入 8 端口金丝雀与资源争用测试。

#### 核对通过的积极点

- 基线核对一致：exec374 133 条 `test_complete` 合计 6312.1s + 7 条失败 `test_error` 1481.7s ≈ 7820s；三轮 126 条全绿、6 条持续失败、14 条非全 PASS 与 `summary.json` 一致。
- 容量现状 546.4/1064.7/547.0s 与日志吻合；Phase 1/2 等待点有真实代码依据；开关回退、lease 门控、逐条矩阵对齐、金丝雀与 TDD 要求符合项目规范。
- 提醒：`test_results` 含步骤行与重试行，Phase 0 聚合耗时须按每条用例最终终态去重，不能直接按 `step_name='test_complete'` 简单求和。

### 11.2 作者核对结论（2026-12-18，逐条回代码验证后修订本 Plan）

核对基线：CNB `ca6e9636`（§11.1 审核回填）+ 本地工作树代码逐项复核 + 2026-12-18 经 Tailscale SSH 至 181 对活库（exec371/374/375）与 `data/logs/capacity/` 日志只读复核（审核人引用的全部活库数字逐位一致，见表内标注）。结论：**审核人五项必改全部成立，本 Plan 已按核对结果修订**（修订点见每条末尾）。

| # | 审核意见 | 核对结论 | 本地证据 | Plan 修订 |
|---|----------|----------|----------|-----------|
| 1 | done-set 终态不完整 + 重试歧义 | **成立** | 终态行：`test_complete`（`verification_adapter.py:293`）、`test_error`（`executor.py:621`，每 attempt 异常写一行）、`timeout_attempt_N`/`error_attempt_N`（:297,322）、`sip_manager_unavailable`（:314）、`preflight`（:407）、`case_no_executable_steps`（:436）、`step_resolution`（:504）、`case_number_unhealable`（`case_number_healing.py:50`）、`execution_cancelled`（`test_tasks.py:635`）；重试循环每 attempt 到达验证即写 `test_complete`（:280-288），首 attempt FAILED 与次 attempt 间被杀确会误判 | §3.1 改唯一终态标记 `case_final`（worker 收敛点写、重试耗尽后一行、counts 按其 status 重建、missing/cancelled 均经此点）；补四场景恢复回归测试 |
| 2 | 容量 rate 10→50 不是杠杆；每腿固定高出约 160s | **成立** | 算术：100 呼 `max(100/rate,100×10/50)=20s` 与 rate 无关（并发受限），2000 呼同理恒 200s；逐腿 180+183+183=546s 与 session 记录 546.4s 精确自洽。**181 已复核（2026-12-18 SSH 只读）**：`data/logs/capacity/` 对应日志存在且判定全 PASS，但日志内无时长字段，逐腿时长由文件名 epoch 差得出（1797499960→1797500140→1797500324，差 180/184s，末腿约 183s，合计与终态 546.4s 自洽）；每腿 stderr 有 17 次 `Could not stat /home/ippbx/.ssh` 警告（runner 向 UAC 主机多次 SSH 的残留噪声）。远端 runner（`capacity_sipp_load.py:211`）源码分段仍不在本地仓库，T-000 须在 181 上补分段计时 | §3.4 删除 rate 核心杠杆（仅保留可选微调）；T-000 增远端 runner 分阶段时间戳拆解为门 C 前置；拆批口径写入 §2.3（137 条 ≤760s=7.4×、容量批按分段实测另定阈值、并行墙钟取 max 才称 10×） |
| 3 | 共享 rig 切片缺并发隔离；三处直调 monitor；全局 hupall/CDR 串扰/池小 | **成立** | `start_monitor` 重置 transitions（`rig.py:401-404`）；三处直调行号与审核一致：call_forward :1071/1165、trunk_inbound :1751/1769、`_sip_inbound_via_uac` :1956（其 finally 先 cleanup 后 stop 且嵌在 `_run_scenario` 内确为双重 stop）；`cleanup()` 全局 hupall+全 UA hangup（:607-639）、precheck 逐口全局 cleanup（:2278,2311）；`AnalogDb maxsize=2`（`db.py:52-53`）；`cdr_window` 为 `Caller IN OR Callee IN`（`db.py:137`）；ESL 单缓冲 append（`esl.py:154`）；验证器只消费状态子序列与末态、不读时间戳（`analog_line.py`）——等价性判断成立 | §3.3 改 append-only 历史+窗口登记并覆盖三路径，各场景采样点顺序显式保留；新增 `cleanup_port`、Db 池扩 8、CDR 证据按号码对预过滤；全部纳入 8 端口金丝雀 |
| 4 | FWD 51s/条、写死 p0/p1 与内部号码，原 350s 预算不成立 | **成立** | 写死项逐行确认：`p0/p1`（`rig.py:1041-1042`）、caller/target/occupy 单例号（:1043-1058,1110）；每例 close-before-open+open+close 三次 Web 操作且 `forwarding_config._start_number_session` 每次 launch+登录（`forwarding_config.py:261-276`）；finally `forward_api.stop()` 每例销毁会话（`rig.py:1162`）；no_answer 等待窗 80s（:1122）。1799.1s 已于 181 活库逐位复核（2026-12-18）：35 条终态行（全 `test_complete/PASSED`）时长 min 51.0s/max 54.1s、合计 1799.1s，且几乎全部恰在 ~51s 级，指向场景内固定等待栈而非随机网络抖动——T-000 须对单条 FWD 做段级计时定位这 ~51s 的构成（三次 Web 操作、无应答等待窗、cleanup+CDR 轮询各占多少） | §3.4 新增决策门 D：FWD 独立车道方案 A（≤4 车道参数化：主体/caller/occupy/目标按车道独占、会话常驻）/方案 B（整组拆批降级）；删除 350s 预算，改为门 D 前置实测后重算；§6.2 标注 FWD 基线 51s/条 |
| 5 | UA 常驻空闲校验不充分 | **成立** | `teardown_case` 挂机异常 debug 忽略、无空闲轮询（`sip_terminal_plugin.py:982-1023`）；`_create_terminal_idempotent` 只查 registered（:578-595）；`_clear_case_signal_events` 仅清 DB caller/callee+步骤参数 UA（`step_runner.py:292-318`）；池无上限/TTL | §3.3 修订：挂机后轮询确认（无 call 且 registered、5s 上限、失败销毁）、复用前同校验、返回池前清信令、池上限 64+TTL、补五项回归 |
| 6 | 并发上下文隔离 P0 | **成立** | `_run_sequential` 共用单 session/context（`test_tasks.py:735-811`），独立 session 仅在 `_run_concurrent`（:850-906） | §3.1 新增条目：流式调度逐用例独立 session/context/配置深拷贝，主 session 串行收敛 |
| 7 | 抓包插件共享态 P0 | **成立** | `_process/_capture_files/_traces` 为单例字段（`signaling_trace_plugin.py:169-173,198-211,254-258`），原 Plan「start 清空 traces」确会误清他例 | §3.2/§3.3 修订：按 capture_id 分区隔离 process/pcap/traces 后才可并行；删除清空表述 |
| 8 | 资源键须从有效参数派生 P0 | **成立** | FWD 内部号与 p0/p1 写死（同第 4 条）；analog 各场景内 UA/端口/中继目标与 DB caller/callee 非一一对应 | §3.4 改「场景→资源键」单一表，逐场景登记后实施，不按 DB 单一派生 |
| 9 | 基线数字互洽（6312.1+1481.7≈7820 差 26s）；Phase 0 聚合须按终态去重 | **成立，已于 181 活库复核** | exec374 实际：`test_complete` 133 行/133 条合 6312.1s、`test_error` 16 行/9 条合 1481.7s（与审核数字逐位一致）；按每条最终行去重：133 complete（6312.1s）+7 error 终态（751.1s）=7063.2s，其余约 757s 为首 attempt 错误行（730.6s）等中途行，与整轮 7820s 闭环。exec371/375 duration 4020/7592s 亦与 session 记录一致（371 为 worker 重启恢复轮，墙钟另计恢复间隔）。`case_final` 落地后聚合天然去重 | §4 T-000 与 §6.2 已写入去重要求；聚合口径以「最终终态行」为准（全行求和仅作整轮对账） |

**修订后状态**：Phase 0/1 可按修订版直接推进；Phase 3 受门 C（容量分段拆解）与门 D（FWD 车道实测）约束，门未过不实施对应部分。

---

## 十二、实施记录（2026-12-18，OpenCode + 并行子 agent）

### 12.1 配置开关（`app/config.py`，默认开启、逐项可回退）

| 开关 | 默认 | 作用 |
|------|------|------|
| `resource_scheduling_enabled` | `True` | 流式资源调度器 + `case_final` 唯一终态恢复；`False` 回退旧顺序→并发两阶段路径 |
| `analog_shared_rig` | `True` | 批次内共享模拟线路 rig（SSH/ESL/DB/UA 复用，套件末 `cleanup_shared_rigs()` 统一 stop） |
| `analog_port_sharding` | `True` | 单口 analog 场景端口分片轮转（与 `analog_shared_rig` 同时开启才生效） |
| `analog_shard_port_count` | `8` | 分片端口数（0..7；8/9 为 254 局向默认排除） |
| `sip_ua_resident_pool` | `True` | SIP UA 常驻池；`False` 回退每例销毁重建 |

### 12.2 已实现内容与文件

- **T-000 Phase 0 度量**：`scripts/ci/case_timing_report.py`（`--input` 离线/`--execution-id` 活库按最终终态去重聚合、`--json`、`--export-cases`、`--capacity-log` 分阶段时间戳解析；新批次以 `case_final` 为准，旧批次回退最新终态行）；`scripts/capacity_sipp_load.py` 增加 `phase=<name> ts=<epoch>` stderr 埋点与 JSON `timeline`（wrapper 段 + 远端带时间戳阶段标记解析）；`rig.py` `scenario_call_forward` 证据增加 `phase_timings`（forward_close_before_open / forward_open / forward_db_verify / forward_prepare_call / forward_call_test / cleanup / cdr / total）供 FWD 段级实测。`tests/scripts/test_case_timing_report.py`、`tests/scripts/test_capacity_sipp_load.py` 覆盖。
- **T-001 Phase 1 去固定开销**：`app/web/page_base.py`（iframe 即时 `query_selector`、goto networkidle 5s + URL 命中直采信）、`app/capabilities/web_page_plugin.py`（登录后弹层 0.1s×10 短轮询）、`app/protocol/sip/sip_account.py`（注册轮询 0.05s，10s 上限不变）、`app/services/cdr_collector.py` / `alarm_collector.py`（前密后疏重试网格，总等待窗不变）、`app/engine/verification.py`（话机状态后 CDR/告警/信令/设备配置四路 gather + 逐 UA gather）、`app/engine/runtime_evidence.py`（用例收尾页面截图后台化，`_finalize_pbx_log` 统一收割）。
- **T-002 Phase 2 会话复用**：
  - 模拟线路：`app/services/analog_loop/rig.py`（共享模式 append-only 历史 + 场景窗口切片，覆盖 `scenario_call_forward` / `scenario_trunk_inbound` / `_sip_inbound_via_uac` 三处直调路径；`cleanup_port`/`cleanup_ports` 逐口清理；`AnalogDb` 连接池扩 8；CDR 按端口号码对预过滤；`_cdr` 5s 内 0.25s 细网格；双向音频 gather 与 `talk_seconds` 重叠；`precheck` 逐口 gather；ESL drain 加锁 + 事件按窗口/dest/通道过滤；`fxs_outbound_dial` 共享模式释放 `occupy_below` 占用低位端口并于调度侧锁 0..port 前缀）；`app/services/analog_loop/db.py`、`esl.py`；`app/capabilities/analog_rig.py` + `forwarding_config.py`（FWD 会话常驻 page/登录复用、操作锁、OAM reload `to_thread`，批次末 stop）；`app/engine/builtin_actions.py`（共享 rig 缓存、`CURRENT_ANALOG_PORT` ContextVar 注入、`cleanup_shared_rigs`）。
  - SIP/抓包：`app/capabilities/sip_terminal_plugin.py`（UA 常驻池：挂机后轮询 0.1s×5s 确认无活动呼叫且 registered、清 `signal_events`、失败销毁重建、池上限 64 + TTL 1800s、批次 teardown 全销毁、UDP 探针不驻留）；`app/capabilities/signaling_trace_plugin.py`（按 `case_id/capture_id` 分区隔离 process/pcap/traces，tshark/等待 `asyncio.to_thread`）。
  - 采集池复用：`app/services/evidence_pool.py` + `app/engine/evidence_scope.py`（批次级 ContextVar 池复用 CDR/告警采集器与 `DeviceDb`，worker 套件入口激活、finally 统一关闭；未激活时保持旧「谁创建谁关闭」）；`app/engine/verification.py`、`app/services/device_access.py` 接线。
- **T-003 Phase 3 调度**：`app/engine/case_resources.py`（场景→资源键单一表：容量 `device:capacity`、rig 独占/全部端口锁、`device:analog-port:N`、`device:forward`、`device:web`、`device:analog-trunk`、`ext:<号码>`；动作集合从 `app/engine/actions.py` 派生）；`app/workers/test_tasks.py`（`_run_resource_scheduled` 流式调度、逐用例独立 DB session/Repositories/TestContext + `device_config` 深拷贝、主协程串行收敛 counts/checkpoint/`case_final`、`_filter_done_cases`/`_load_case_final_map` done-set 恢复、旧批次无 `case_final` 回退指数切片、租约冲突排队等待 `_acquire_leases_waiting` + 后台续租 `_lease_renew_loop`/`_renew_leases_once`）；`app/engine/executor.py`（`TestContext.add_result` 支持可选 `step_index`）、`app/repositories/test_result_repo.py`（`list_case_finals` 只扫 `step_name='case_final' AND step_index=-1`）。
- **T-004 容量车道**：未实施（门 C 未拍板；未改 rate、未拆批），已补齐 Phase 0 分阶段埋点为门 C 提供数据。
- **T-005 回归与验收**：Windows 离线回归子集 **2007 passed / 1 deselected**（`tests/architecture tests/workers tests/engine tests/services tests/capabilities tests/web tests/scripts`，排除本机环境受限项；原始输出 `docs/testing/sessions/assets/2026-12-18-10x-impl-tests.log`，会话证据 `docs/testing/sessions/2026-12-18-case-execution-10x-impl.md` 经 `python -m atip evidence` pass）；181 真机一轮 140 条、8 端口金丝雀、崩溃恢复演练、租约跨批 >2h 续租实测待执行。

### 12.3 待 181 真机执行清单（T-004 / T-005）

1. 部署本批改动到 181 并运行 `python scripts/ci/case_timing_report.py --execution-id 374,375 --out ...` 复核基线聚合与 `--export-cases`（活库参数导出）。
2. 跑一轮 140 条 ACTIVE 实测，对照 exec374/375 矩阵；用 `case_timing_report` 输出逐条 P50/P90、车道耗时才设拆分验收。
3. 用 `--capacity-log` 对 `data/logs/capacity/` 原始日志运行 `parse_capacity_timeline`，补齐远端 runner 分阶段耗时（门 C 输入）；门 C 拍板拆批/阈值。
4. FWD 单条段级实测（三次 Web 操作、no_answer 等待窗、cleanup+CDR）校准门 D 与 FWD 车道预算；当前保留 `device:forward` 整组串行（不推进号码参数化）。
5. 8 端口模拟线路并发 vs 串行金丝雀（transitions/音频/CDR/判定逐条比对），不一致即关闭 `analog_port_sharding`/`analog_shared_rig` 回退。
6. worker 中途 kill 后恢复演练：已完成用例不重跑（无重复 `case_final`）、半截用例重跑、矩阵一致。


---

## 十三、2026-12-19 真机验收收口（T-004 门 C / T-005 回归与状态矩阵）

> 本节为 12 章实施记录之后的真机实测收口；执行环境：181 `/opt/AutoTestForIPPBX` → 6U 真机 `198.51.100.6`（lease 2026-12-19 15:41–20:45 UTC）与 TGW `198.51.100.25` / UAS `198.51.100.26` / UAC `198.51.100.40`。

### 13.1 本轮代码交付（工作区提交）

- **Web/FWD/模拟线路并发修复**：单管理员 Web 会话改逐动作进程级重入锁（`app/core/web_session.py`）；FWD 独立 5 车道与页面常驻（`forwarding_config.py`/`lanes.py`/`rig.py`）；DND/号码/黑白名单下发 2–3s 传播等待补齐，通知失败兜底与 `notifyAll` 校验（`pbx_web_plugin.py`/`service_manage_page.py`/`page_base.py`）；`SipMedia` 统计 `.last`、`SIP_HANDLE_SLOTS=6`、`SipTerminalPlugin._answer` 有界等待、precheck 重试（`sip_media.py`/`sip_manager.py`/`sip_terminal_plugin.py`/`rig.py`）。
- **调度/资源隔离**：`app/engine/case_resources.py` 新增 `device:analog-inbound` 串行锁（`pri_in` 全场景共享单锁；避免多路同时入局触发设备侧应答后立即 BYE）；共享 rig 窗口/逐口清理/端口分片与 `tests/workers/test_resource_scheduler.py` 同步（42 passed）。
- **容量门 C 工具修复**：
  - `/opt/sipp-repo/bin/pbx_relay_test.sh`（commit `8a56b7e`）：PBX CDR 按天分表日期改取 **PBX MySQL `DATE_FORMAT(NOW(),'%Y%m%d')`**，TGW SQLite 分表日期在 TGW 远端计算（修复编排机 UTC 与设备 CST 跨日界查错 `cdr_20261219` 导致 PBX/TGW CDR 0/0 误判）；同时保留 `PHASE_TRACE` 阶段埋点。
  - `scripts/capacity_sipp_load.py`：runner 子进程输出改用临时文件承接并只等直接子进程退出，修复 `ssh -f` 常驻 UAS/ControlMaster mux 继承 stdout/stderr 管道导致 `capture_output` 等 EOF 永久挂起（exec498 实测）。
- 035 诊断侧：`scenario_pri_in` 保留入局检铃后短稳定窗与 20ms 细轮询 `wait_inbound`（注释记录 FXO ACK 后 ~50ms BYE 现象）。

### 13.2 门 C：回归批 137 条（exec497）

- execution：**497** / `EXEC-20261219190504-27cadd`，19:05:04→19:16:10 UTC，**duration 665s ≤760s**（对 137 条基线 5662s 约 8.5×；对整轮 7592/7820s 约 11.4×/11.8×）。
- 终态统计按 `case_final` 137 行：**132 PASSED / 5 ERROR / 0 FAILED / 0 SKIPPED**。
- 非 PASS：`TC-FXS-036`、`TC-FXS-001`、`TC-FXS-030`、`TC-FXS-033`、`TC-FXS-007`——**全部属于基线 14 条不稳定集**；126 条基线全绿全部 PASS；目标用例 `TC-FXS-035` PASS（18.396s）、`TC-FXS-040` PASS（28.466s）。
- 证据：`docs/testing/sessions/assets/2026-12-19-10x-live-verification/exec497-summary.json`、`exec497-case-final.csv`。

### 13.3 门 C：容量批 3 条独立验收（exec499）

- execution：**499** / `EXEC-20261219194243-bb59e3`，19:42:43→19:52:02 UTC，**duration 558s ≤760s**，**3/3 PASS**：
  - `TC-PBXAUX-019`（g711a 100 呼）：77.956s；`PBX|g711a ... 100/100 | 100/100 | 87/87 | PASS`，sipp_run 32.6s、media_gate 1.16s、CDR 0.46s、final cleanup 1.07s；
  - `TC-PBXAUX-020`（g711a 2000 呼）：400.925s；`PBX|g711a ... 2000/2000 | 2000/2000 | 1987/1987 | PASS`，UAS cleanup/ready 1.05+1.07s、sipp_run 394.5s、media_gate 2.06s、CDR 0.59s、final cleanup 1.08s；
  - `TC-PBXAUX-031`（amr 50 呼）：78.105s；`PBX|amr ... 50/50 | 50/50 | 36/36 | PASS`，sipp_run 15.85s、media_gate 1.10s、CDR 0.46s、final cleanup 1.07s。
- 门 C 结论：容量 3 条拆出回归批独立验收成立；两批本次**顺序**执行（回归批 665s、容量批 558s，均 ≤760s），未同时重叠跑两批，故仅按分项如实报告，不宣称两批并行的整轮墙钟。容量固定开销已从 exec383 的每腿 ~20–40s 降到 ~1–2s（设备/服务恢复后）；rate 未改。
- 异常记录：exec498（修复前）019/020 因跨日界 CDR 表日期错判 FAIL，020 因 runner 后台 ssh 继承管道挂起被人工解除；修复 runner 与 wrapper 后 exec499 全绿。
- 证据：`docs/testing/sessions/assets/2026-12-19-10x-live-verification/exec499-summary.json`，原始日志 `data/logs/capacity/g711a_100_1797709843.log`、`g711a_2000_1797709442.log`、`amr_50_1797709901.log`（及其 g729 同期日志）。

### 13.4 测试与门禁

- `scripts/atip unit --json`：**4447 total / 4416 passed / 0 failed / 31 skipped**（exit 0）。
- `scripts/atip check`：pass（ruff_violations=0，architecture 8/8）。
- 定向：`pytest tests/workers/test_resource_scheduler.py -q` 42 passed；`pytest tests/scripts/test_capacity_sipp_load.py -q` 5 passed。
- 035 设备恢复与清理记录见会话文档 `docs/testing/sessions/2026-12-19-10x-live-verification.md` 续作节；真实设备主备 CSU/FS 恢复后端口全 0、动态 UA 已清、`resource_leases=0`、服务 active；simulator 临时路由循环/rc.local 块/log.conf 已还原。
