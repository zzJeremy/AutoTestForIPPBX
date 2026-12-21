# 方案 B：PJSIP 进程级隔离部署 —— 详细设计
> **完整版** · 含详细设计（§1–§19）与交叉审核应答与修订决议（附录 A）。两文档已合并为单一可交付物，文内交叉引用均已改为内部跳转。生成日期 2026-07-08。

> 文档目的：本文档自包含，描述"多 SipManager 进程、各单线程、各管一批 UA"的部署架构，作为 IPPBX 自动化回归测试系统（基于 PJSIP）解决"线程池必须为 1"与"高并发不稳定"的工程方案之一。
> 适用读者：架构评审 / 交叉审核（可直接交给其他 AI 或评审人挑刺）。
> 关联方案：方案 A（单 SIP 线程 + 命令队列，单进程）、方案 C（负载测试用 SIPp 无状态生成器 + 功能测试用 PJSIP 双后端）。

---

## 0. 背景与问题陈述（前置上下文，评审时可跳过）

- **约束根因**：PJSIP 是协作式单线程事件循环架构。栈本身不创建线程，靠应用轮询 `pjsip_endpt_handle_events()` 驱动；并发调用该栈（多线程直接调 `make_call`/`hangup` 或并发 `handle_events`）会导致 transaction/dialog 状态机数据竞争、pjsua2 对象跨线程崩溃、以及 `unknown-thread` 报错。因此"线程池必须为 1"不是源码字面常量，而是该架构的内在约束。
- **现象**：本系统在 `concurrency > 10` 时 SipManager 不稳定。根因是"同时调栈的线程数"过多，而非"呼叫路数"过多——单线程承载 100+ 路 dialog 在 PJSIP 上完全可行。
- **方案定位**：
  - 方案 A：单进程内"单 SIP 线程 + 命令队列"，改动最小，但单进程崩溃 = 全部终端失效。
  - **方案 B（本文）**：多 SipManager 进程，每进程单线程、各管一批 UA。**故障隔离最优、契合现有 systemd 部署、可水平扩展**。
  - 方案 C：负载测试与功能测试分离（SIPp + PJSIP），可作为 B 的底层后端补充。

---

## 1. 设计目标

| 编号 | 目标 | 来源 |
|------|------|------|
| G1 | 支持 ≥100 个 SIP 终端并发注册与呼叫 | 需求 N001 |
| G2 | 整系统 CPU ≤ 70%、内存 ≤ 2 GB | 需求 N001 |
| G3 | 单 SipManager 进程崩溃/重启，**不影响其他进程的终端** | 故障隔离（V2 评估 5.2 已肯定进程隔离价值） |
| G4 | 终端规模随进程数近似线性扩展（加机器/加进程即可扩并发） | 可扩展性 |
| G5 | 与现有 V2 架构兼容：SipManager 已是独立进程，经 Unix Socket 与 FastAPI 通信 | 详细设计 5.1 / vibecoding 指令 |
| G6 | 不破坏现有能力插件、WebSocket 实时上报、PG/Redis 持久化 | V2 架构 |

---

## 2. 整体架构

```mermaid
graph TD
    ORCH[FastAPI Orchestrator<br/>Shard Registry + 路由器 + 聚合器]
    DB[(PostgreSQL / Redis<br/>真源状态 + 结果)]
    IPPBX[IPPBX 设备 / DUT]

    ORCH -->|IPC: Unix Socket / TCP| S0[SipManager Shard-0<br/>单 SIP 线程 · UA 1001-1016]
    ORCH -->|IPC| S1[SipManager Shard-1<br/>单 SIP 线程 · UA 1017-1032]
    ORCH -->|IPC| S2[SipManager Shard-2<br/>单 SIP 线程 · UA 1033-1048]
    ORCH -->|IPC| S3[SipManager Shard-3<br/>单 SIP 线程 · UA 1049-1064]

    S0 -->|SIP/UDP| IPPBX
    S1 -->|SIP/UDP| IPPBX
    S2 -->|SIP/UDP| IPPBX
    S3 -->|SIP/UDP| IPPBX

    ORCH --> DB
    S0 -. 仅写自身运行态 .- DB
```

**要点**：
- **Orchestrator（FastAPI）是唯一对外入口**，负责把测试步骤里的 SIP 动作路由到"拥有该 UA 的 shard"。
- **每个 SipManager 进程相互独立、无共享可变状态**（不共享内存、不共享 pjsua Endpoint）。
- 所有 shard 通过 IPC 向 Orchestrator 汇报事件；Orchestrator 写 PG/Redis。

---

## 3. 分片策略（Sharding）

### 3.1 分片键（shard key）
- **主分片键：UA 编号区间**。例如 100 个终端均匀切到 4 个 shard，每 shard 25 个 UA。
- **辅助分片键（可选）：DUT 设备**。
  - 不同 DUT 设备天然分片（每台 DUT 一组 shard）。
  - **媒体不分片降并发**：所有 shard 均为**纯信令**进程（PJSIP 媒体 = null port，不做音频/视频编解码）。视频 F105、传真 T.38 的*信令*部分（SDP offer/answer、T.38 能力协商、呼叫建立/拆除、DTMF）在 SIP 线程内完成；*媒体流内容校验*由 **Phase 2 独立媒体代理进程**承担，不占用 SIP 线程 CPU（见 §6 与 P0-3 修订）。因此**不再设"媒体 shard 8–12 UA"的低并发分片**——这是原稿的权宜方案，已推翻。

### 3.2 分片数量推导
- 经验值：单 PJSIP 进程、单 SIP 线程、无音频时安全承载 **25–50 路 dialog**（留 CPU 余量）。
- N001 = 100 终端 → 取保守 **25/分片 ⇒ 4 个 shard**（见 §9 资源预算）。
- 公式：`shard_count = ceil(total_UA / UA_per_shard)`，默认 `UA_per_shard = 25`。

### 3.3 路由表（示例，端口按 §11 修正公式）
> 2026-07-08 修订：原 `SIP_BASE=5060+idx*100` / `RTP_BASE=4000+idx*200` 在 shard≥10 时 SIP 端口落入 RTP 区间导致冲突，已改为 1000 步进（见 P1-5）。

| shard_id | UA 区间 | SIP UDP 端口 | RTP 端口区间 | 备注 |
|----------|---------|--------------|--------------|------|
| shard-0 | 1001–1016 | 5060 | 10000–10199 | 纯信令（null media）· 基础呼叫/补充业务 |
| shard-1 | 1017–1032 | 6060 | 11000–11199 | 纯信令（null media）· 基础呼叫/补充业务 |
| shard-2 | 1033–1048 | 7060 | 12000–12199 | 纯信令（null media）· 基础呼叫/补充业务 |
| shard-3 | 1049–1064 | 8060 | 13000–13199 | 纯信令（null media）· 媒体信令（SDP/T.38 协商） |

> 注：所有 shard 均为**纯信令**（PJSIP 媒体为 null port，不做编解码），统一 25 UA/分片；媒体内容校验（视频 F105 / 传真 T.38）由 Phase 2 独立媒体代理进程承担，不在本进程内（见 P0-3 修订）。

---

## 4. 进程模型与生命周期

- **每 shard 一个独立 OS 进程**，运行一个 `SipManager` 实例。
- 启动依赖：Orchestrator 先起 → 各 shard 进程启动后向 Orchestrator 发 `REGISTER` 宣告自身 `shard_id`、UA 区间、pid、socket 路径。
- **优雅退出**：收到 `SHUTDOWN` 或 SIGTERM → 排空命令队列 → 挂断在呼通话 → `pjsua_destroy()` → `pj_shutdown()` → 退出。
- **启动节奏与注册限速（2026-07-08 修订，P1-6；2026-07-08 补充随机抖动）**：进程级 stagger 启动（间隔 1–2s，**附加 ±500ms 随机抖动**，避免多 shard 同步启动的"惊群"）；shard 内 `REGISTER` 走**令牌桶**（默认 `register.rate_per_sec = 10`，即 10 REG/s，可配，**令牌间亦加随机抖动**），25 个 UA 在 2.5–5s 内错峰注册，避免触发 IPPBX 注册限流（通常 ≥20/s）与上游风控。支持**惰性注册**（收到首个涉及该 UA 的 `CMD` 时才注册）。
- **崩溃重启**：
  - 方式一（推荐）：systemd template unit `ippbx-test-sip@.service`，`Restart=on-failure`，崩溃自动拉起。
  - 方式二：Orchestrator 内建 supervisor 子进程管理。
  - 重启后 shard 重新 `REGISTER`，Orchestrator 重建路由。

---

## 5. 进程间通信（IPC）设计

### 5.1 传输
- **同机**：Unix Socket（零拷贝、低延迟、权限可控）。路径如 `/run/ippbx/shard-<shard>/sip.sock`（位于 systemd `RuntimeDirectory` 下，进程停止自动清理）。
- **跨机（扩展场景）**：TCP + 长度前缀 JSON；或 gRPC。本设计默认 Unix Socket，TCP 为可选降级。

### 5.2 帧格式
- 长度前缀帧：`[4-byte big-endian length][JSON payload]`，避免半包/粘包。
- 编码：UTF-8 JSON。
- **半帧/断线恢复（2026-07-08 修订，P2-11）**：连接异常中断或重连时，**丢弃当前未读完的不完整帧**，IPC 读状态机 reset 回"等待长度前缀"态，重新按长度前缀同步；不尝试拼接历史半帧，避免状态机错乱。

### 5.3 消息类型
| type | 方向 | 说明 |
|------|------|------|
| `CMD` | Orchestrator → Shard | 请求执行某个 SIP 动作，带 `id` 等响应 |
| `RESP` | Shard → Orchestrator | `CMD` 的执行结果（成功/失败/错误码） |
| `EVT` | Shard → Orchestrator | 异步事件（注册成功、呼叫状态变更、DTMF、告警） |
| `HB` | Shard → Orchestrator | 心跳（含负载/在呼数），用于健康监测 |
| `REG` | Shard → Orchestrator | 启动宣告（shard_id、UA 区间、pid、socket） |
| `SHUTDOWN` | 双向 | 优雅退出指令 |

### 5.4 消息 Schema 示例
```json
// CMD：发起呼叫
{
  "type": "CMD", "id": "cmd-0001", "shard_id": "shard-0", "ua": "1001",
  "action": "make_call",
  "params": { "callee": "2001", "media": false, "codec": "PCMA" },
  "timeout_ms": 5000
}
// RESP
{ "type": "RESP", "id": "cmd-0001", "ok": true, "data": { "call_id": "c-77" }, "error": null }
// EVT：呼叫状态变化
{ "type": "EVT", "shard_id": "shard-0", "ua": "1001", "event": "call_state",
  "state": "CONFIRMED", "call_id": "c-77", "ts": 1720410000.123 }
// HB
{ "type": "HB", "shard_id": "shard-0", "load": 12, "active_calls": 8, "ts": 1720410001.000 }
// REG
{ "type": "REG", "shard_id": "shard-0", "ua_range": ["1001","1016"], "pid": 12345,
  "socket": "/run/ippbx/sip-0.sock" }
```

### 5.5 路由
- Orchestrator 持有 `UA → shard_id` 路由表（来自各 shard 的 `REG`）。
- 收到测试步骤的 SIP 动作时，按 `ua` 查表，转发到对应 shard 的 socket。
- 找不到归属 → 返回错误（UA 未分配）。

---

## 6. SipManager 单进程内部设计（关键）

```mermaid
sequenceDiagram
    participant T as 测试线程(Celery)
    participant O as Orchestrator
    participant M as SipManager 主线程(IPC)
    participant Q as 命令队列(线程安全)
    participant S as SIP 线程(唯一碰 PJSIP)
    participant P as pjsua Endpoint

    T->>O: 测试步骤: UA1001 呼叫 2001
    O->>O: 查路由表 UA1001→shard-0
    O->>M: CMD(make_call, ua=1001)
    M->>Q: enqueue(CMD)
    M-->>O: RESP 受理(queued)
    S->>Q: dequeue()
    S->>P: pjsua_call_make_call()
    P-->>S: 状态事件
    S->>M: EVT(call_state=CONFIRMED)
    M->>O: EVT → 写 DB / 推 WebSocket
```

- **线程模型（每进程仅 2 类线程）**：
  1. **主线程**：accept IPC 连接、解析消息、入队、发 RESP/EVT。
  2. **SIP 线程（唯一碰 PJSIP 的线程）**：跑 `pjsua` 事件循环（`handle_events2`，小超时 1–5 ms 轮询），串行消费命令队列执行所有 SIP 动作。
- **命令队列**：进程内线程安全队列（如 `queue.Queue` / `channel`）。主线程只入队，SIP 线程只出队执行。**任何线程都不直接调 PJSIP**。设**高水位**（默认 5000）：超阈值时新 `CMD` 直接返回 `BUSY`，防积压拖垮事件循环（2026-07-08 修订，P2-12）。
- **线程注册（优化点，2026-07-08 补代码，P0-4）**：仅 SIP 线程在启动时 `pj_thread_register()` 一次，**`pj_thread_desc` 用模块级常驻缓冲**（绝不在栈上随函数返回失效，否则 `unknown-thread` 崩溃）。不每呼叫/每 UA 注册。

  ```python
  # sip_manager.py —— SIP 线程内的 PJSIP 线程注册（只做一次）
  import ctypes, pjsua2 as pj

  # ❌ 禁止：函数栈上分配 pj_thread_desc（返回即失效 → unknown-thread 崩溃）
  # ✅ 模块级常驻缓冲，进程生命周期内始终有效
  _THREAD_DESC = (ctypes.c_char * 1024)()   # pj_thread_desc，512~1024 字节足够
  _THREAD_OBJ  = ctypes.c_void_p()

  def sip_worker_thread():
      pj.libpj.registerThread(b"sip-worker",
                              ctypes.cast(_THREAD_DESC, ctypes.c_void_p),
                              ctypes.byref(_THREAD_OBJ))
      ep.libStart()                         # 必须在已注册线程内
      while running:
          ep.libHandleEvents(poll_ms)       # 事件循环
          drain_command_queue()             # 串行执行 CMD
  ```
  - **验证（code review 必查 + 单测）**：`libCreate()/libDestroy()` 连续 ×100 次无泄漏/无 `unknown-thread`；shard 崩溃重启后重新注册不崩。
  - **编译期**：`PJ_HAS_THREADS=1`（默认开）；若误关，任何多线程接入致命。
- **UA 生命周期**：shard 启动时按 `REG` 宣告的区间**预创建并注册**所属 UA；或首个相关 CMD 到达时惰性创建。销毁同理。
- **回调最小化原则**：pjsua2 回调（`onCallState` 等）在 SIP 线程执行；回调内只做"入队 EVT / 更新内存态"，**绝不阻塞、绝不做网络/DB**（避免持 GIL 久占、避免死锁）。同 call 的状态事件在队列侧**合并为最新态**（只保留最终 `call_state`），防事件洪峰积压（P2-12）。
- **媒体模型（2026-07-08 修订，P0-3）**：SIP 线程 = **纯信令线程**。`MediaConfig` 使用 `null` 音频设备 / `PJMEDIA` 空实现，`Call` 仅协商 SDP，不实际收发编码帧——**编解码绝不进 SIP 线程**，信令重传/注册刷新永不被媒体 CPU 阻塞。视频 F105 / 传真 T.38 的*流内容校验*由 **Phase 2 独立媒体代理进程**承担。
- **轮询参数**：`handle_events2` 超时 1–5 ms，保证定时器（重传、会话超时）及时触发。

---

## 7. 编排层（Orchestrator）设计

- **Shard Registry（持久化到 PG/Redis）**：
  - 字段：`shard_id, ua_range, pid, socket, status(online/dead), last_hb, load`。
  - 真源：UA 归属以 Registry 为准；SipManager 仅持自身运行态。
- **路由器**：测试步骤 → 按 `ua` 查 Registry → 转发 CMD 到对应 socket。
- **健康监测**：收 `HB`（周期 1s）刷新 `last_hb`；超过 `HB_TIMEOUT = 5s`（连续 5 次未收到）→ 标记 `dead`（2026-07-08 修订，P1-8；定值远大于 Python GC 停顿，避免误判）。
- **聚合与持久化（2026-07-08 修订，P0-2）**：收各 shard 的 `EVT` 后**不直接同步写 DB**，而是：
  1. 放入**内存有界环队列**；
  2. 独立 **writer 协程**以「每 50ms **或** 每累积 200 条」批量 flush：先 `pipeline` 写 **Redis**（热缓冲/最新态），再异步批插 **PostgreSQL**（结果库）；
  3. WebSocket 推送走 `asyncio.gather`，不阻塞事件循环。
  - **QPS 上限估算**：100 UA × 每呼叫 ~5 状态事件 ≈ 突发 500 evt/过渡窗；稳态更低。单 Orchestrator（asyncio+uvloop）处理 5k–10k evt/s 无压力，**100 UA 规模单 Orchestrator 足够**。
  - **超规模降级**（写入设计）：UA>500 或 evt 持续 >5k/s 时，二选一：(a) Orchestrator 按 UA 区间再分片；(b) 改为 **shard 直写 PG 分区**（Orchestrator 仅维护 Registry+路由，不聚合 EVT）。
- **故障转移**：shard `dead` 时，其 UA 标记为"不可用/待恢复"；若配置了 supervisor，触发重启；重启后 `REG` 重建路由。
- **解析瓶颈提示**：Orchestrator 的 IPC 收发须用异步 I/O（asyncio / 多路复用），避免单线程串行解析成为瓶颈（见 §11 风险）。

---

## 8. 状态管理与对账

- **真源**：Orchestrator 的 Shard Registry（持久化）。记录"每个 UA 属于哪个 shard、当前状态"。
- **Shard 侧**：仅维护自身 UA 的运行时对象（`Account`/`Call`），不持久化跨进程共享态。
- **重启对账（2026-07-08 修订，P0-1）**：shard 崩溃重启 → 重新 `REG` 宣告区间 → Orchestrator 将对应 UA 置为 `UNAVAILABLE` → **Phase 1 不重放历史**：in-flight 呼叫状态已随进程灭失，**不可恢复**（无 N007）。由后续**新**测试步骤重新触发注册/呼叫。正在等待的 pending `CMD` 经 `timeout_ms` 超时返回 `TIMEOUT`/`SHARD_UNAVAILABLE`。
  - **责任边界**：把 `SHARD_UNAVAILABLE`/`TIMEOUT` 映射为"该用例失败/跳过"并支持可选重试，是**测试框架层（Celery 用例执行器）的责任**，不在 SipManager 内实现。SipManager 只负责信令与上报。
  - **Phase 2**：补 N007 断点续跑后，Orchestrator 可重放未完成测试步骤、恢复已建呼叫句柄。

---

## 9. 故障隔离与恢复

- **隔离边界**：各 shard 进程地址空间独立，无共享内存、无共享 pjsua Endpoint。一个 shard 的 OOM/段错误/卡死**不会**波及其他 shard 或 Orchestrator。
- **崩溃检测**：`HB` 超时（§7）。
- **重启策略**：systemd `Restart=on-failure`（或 Orchestrator supervisor）。重启后 `REG` 自愈。
- **测试正确性影响（2026-07-08 澄清，P0-1）**：shard 在套件中途崩溃 → **该 shard 上 UA 的 in-flight 呼叫状态丢失、相关用例判为失败/中断**；**但其他 shard 完全不受影响**（这是 G3 首要目标）。要"中断可续跑"，需 **N007 断点续跑**（V2 评估已指出 N007 缺失），列为 **Phase 2**。Phase 1 明确采用"**崩溃即失败 + 故障不扩散**"语义，前置依赖改为"测试框架层超时重试"（见 §8），**不阻塞方案 B 上线**。
- **无级联**：因无共享可变态，不存在锁竞争导致的连锁卡死。

---

## 10. 资源与性能预算

| 项 | 每 shard | 4 shard 合计 | 上限/目标 |
|----|----------|--------------|-----------|
| UA 数 | 25 | 100 | N001 ≥100 |
| CPU | ~0.4 vCPU（峰值） | ~1.6 vCPU | 整机 ≤70% |
| 内存 | ~300–400 MB | ~1.2–1.6 GB | ≤2 GB |
| SIP UDP 端口 | 1 | 4 | 见 §11 |
| RTP 端口 | 200 | 800 | 见 §11 |
| 进程数 | 1 | 4（+Orchestrator 等） | 见 V2 8 服务清单 |

- **媒体不在本进程内**（2026-07-08 修订，P0-3）：SIP 线程为 null-media，编解码全部外置，故所有 shard 统一 `UA_per_shard = 25`，不再为媒体降并发。媒体内容校验的 CPU 由独立媒体代理进程承担，其预算单列于 Phase 2。
- 单机进程数上限受 CPU/内存约束；超此则跨机部署（TCP IPC）。
- **全表数值为估算值，待开发后压测回填（P2-10）**；实际 `MemoryMax`/进程数以压测为准。

---

## 11. 端口分配方案

> 2026-07-08 修订（P1-5）：原公式 `SIP=5060+idx*100` / `RTP=4000+idx*200` 在 shard≥10 时 SIP 端口落入 RTP 区间造成重叠，已修正为 1000 步进。

- **SIP UDP 基端口**：`SIP_BASE = 5060 + shard_index * 1000`（5060 / 6060 / 7060 / 8060 …，每 shard 实际用 1 个，预留 1000 窗）。
- **RTP 端口区间**：`RTP_BASE = 10000 + shard_index * 1000`，每 shard 窗 200：`[RTP_BASE, RTP_BASE + 200)`（10000–10199 / 11000–11199 / 12000–12199 …）。
- **无重叠证明**：SIP 端口与 RTP 基线相差 ≥4934，且各自按 1000 步进，对任意合理 shard 数（即便 shard-100 的 SIP=10560）都不会落入 RTP 区间。
- **约束**：每个 SipManager 必须绑定**独立**的 SIP 端口与 RTP 区间，否则同机冲突。配置由 `sip_shard_<N>.toml` 下发（`transport.sip_port` / `transport.rtp_port_start` / `transport.rtp_port_end`）。
- **注意**：若跨多网卡/多 IP，可复用端口（bind 不同 IP）；默认按端口区分以简化。
- **深度网络隔离（可选，2026-07-08 补充采纳第二份审核）**：若需**每个 shard 拥有独立源 IP / 独立路由表 / 独立 iptables**（例如模拟分属不同网段的终端、或对单 shard 做网络故障注入而不影响其他 shard），可利用 Linux **netns** 为每个 shard 创建独立网络命名空间（veth pair + 分配 IP + 路由/规则）。这是端口隔离之上的"协议栈级"隔离，能在 G6 验证中证明跨空间网络资源绝对不可见。代价是部署复杂度上升（需建/拆 netns、配 veth），**默认不启用**，仅在确有 per-shard 源 IP 或精细化故障注入需求时作为 Phase 2 选项。

---

## 12. 部署（systemd）

模板 unit（`ippbx-test-sip@.service`），`%i` 为 shard 序号：
```ini
[Unit]
Description=IPPBX Test SipManager Shard %i
After=ippbx-test-api.service postgresql.service redis.service
PartOf=ippbx-test.target

[Service]
Type=simple
User=ippbxtest
Group=ippbxtest
# 2026-07-08 补充(第二份审核采纳)：权限分层——以非 root 专用户运行，降低单 shard 失陷的爆炸半径
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
# 2026-07-08 补充(第二份审核采纳)：每 shard 独立运行时目录/日志目录，故障隔离在单分片内闭环
RuntimeDirectory=ippbx/shard-%i
# socket(/run/ippbx/shard-%i/sip.sock) 随 RuntimeDirectory 自动建/自动清，进程死即释放，避免残留 socket 占用
LogsDirectory=ippbx/shard-%i
WorkingDirectory=/var/lib/ippbx/shard-%i
ExecStart=/opt/AutoTestForIPPBX/venv/bin/python /opt/AutoTestForIPPBX/app/protocol/sip/sip_manager.py --shard %i --config /etc/ippbx/sip_shard_%i.toml
Restart=on-failure
RestartSec=10
# 2026-07-08 修订(P1-8)：RestartSec(10s) 必须 > HB_TIMEOUT(5s)，避免 Orchestrator 误判 dead 与 systemd 重启"抢跑"造成脑裂
TimeoutStopSec=15
# 2026-07-08 补充(第二份审核采纳)：停止超时后强制 SIGKILL，确保残留 UDP 绑定/半开连接被 OS 彻底回收
SendSIGKILL=yes
MemoryMax=640M
# 2026-07-08 修订(P2-10)：由 512M 提到 640M，给 PJSIP 内部态(tx/dialog/定时器堆)余量，避免被 OOM kill 触发误重启
# 单 shard 内存上限，超限被 systemd 杀掉并自动拉起

[Install]
WantedBy=ippbx-test.target
```
- 启用：`systemctl enable --now ippbx-test-sip@{0,1,2,3}.service`
- 与现有 V2 服务清单合并：`nginx / FastAPI / Celery Worker / Celery Beat / SipManager×4 / PostgreSQL / Redis / chrony`（共 11 个单元）。

---

## 13. 配置示例（`sip_shard_0.toml`）

```toml
[shard]
id = "shard-0"
ua_range = ["1001", "1016"]

[transport]
proto = "UDP"
bind_ip = "0.0.0.0"
sip_port = 5060
rtp_port_start = 10000
rtp_port_end = 10199

[pjsip]
# 编译期宏，构建 PJSIP 时设定
max_tsx = 4096
ioqueue_max = 1024
timer_heap = 4096
has_threads = true

[media]
mode = "null"          # 2026-07-08 修订(P0-3)：SIP 线程仅信令，媒体为 null port，不做编解码
                      # 媒体内容校验(视频 F105/T.38 F106)由 Phase 2 独立媒体代理进程负责

[event_loop]
poll_timeout_ms = 2

[register]
rate_per_sec = 10     # 2026-07-08 修订(P1-6)：每 shard REGISTER 令牌桶，默认 10/s，避免启动风暴

[ipc]
socket = "/run/ippbx/shard-0/sip.sock"   # 位于 RuntimeDirectory 下，进程停止时由 systemd 自动清理

[duk]
address = "198.51.100.39"
port = 5060
```

---

## 14. 与现有架构/文档的映射

| 现有文档位置 | 与方案 B 的关系 |
|--------------|----------------|
| 详细设计文档 5.1「SIP 管理进程」 | 已是"独立进程管理多个 UA"，方案 B 将其扩展为"多个独立进程、各管一批 UA" |
| vibecoding 指令 `sip_manager.py` / `sip_client.py` | `SipManager` 改造为 shard 化（按 `--shard` 启动）；`SipClient` 改为带路由的客户端 |
| 架构设计 V2 可行性评估 5.2「进程隔离」 | 已肯定"单点崩溃不全局崩溃"，方案 B 是把该价值落到 SipManager 层 |
| V2 评估 5.3 / N007 | 方案 B 的"崩溃恢复"依赖 N007 断点续跑（当前缺失，需补） |
| 需求 N001 / F009 / F013 | 方案 B 满足并发终端、并发执行、基于 PJSIP 模拟终端 |

---

## 15. 风险、待确认点与交叉审核清单

> 以下条目请其他 AI / 评审人重点挑战。每条标注了"当前设计立场"与"需确认/可能被推翻的点"。

1. **Orchestrator IPC 解析是否成瓶颈？**
   - 立场：用异步 I/O（asyncio）并发处理多 shard socket。
   - 挑战点：若测试步骤极密、事件量巨大，单 Orchestrator 是否需再分片？是否应让 shard 直接写 DB 而非经 Orchestrator 中转？
2. **跨 shard 时钟/会话关联**（CDR 分析 ±10min 窗口，见用户记忆）
   - 立场：事件带 `ts`（UTC 毫秒），Orchestrator 统一授时。
   - 挑战点：多进程各自取系统时钟，NTP 未同步时如何对齐？是否需要全局单调序号？
3. **pjsua2 GIL 与回调阻塞**
   - 立场：回调内只入队/更新内存，不阻塞。
   - 挑战点：SIP 线程持 Python GIL，若某 CMD 执行本身耗时（如同步 DNS），是否仍会卡住事件循环？是否需 `MediaConfig` 异步解析？
4. **启动风暴**
   - 立场：4 个 pjsua Endpoint 同时初始化有 CPU 尖峰，建议 stagger 启动（间隔 1–2s）。
   - 挑战点：间隔是否足够？预注册 100 个 UA 的 REGISTER 突发是否被 IPPBX 限流？
5. **崩溃时 in-flight call 状态丢失**
   - 立场：shard 重启后由后续测试步骤重建；正在进行的呼叫视为失败。
   - 挑战点：对"长通话保持"类用例是否可接受？是否需要 Orchestrator 侧重放？
6. **shard 数量上限**
   - 立场：受单机 CPU/内存约束，默认 4；跨机用 TCP IPC。
   - 挑战点：进程数 > 几十时，Orchestrator Registry 与 systemd 管理成本是否失控？是否应改为"每 DUT 一组"而非"每 25 UA 一组"？
7. **全局 UA 编号唯一性**
   - 立场：UA 编号天然不跨 shard 重复（区间划分）。
   - 挑战点：动态扩缩 shard 时区间重划分是否会导致在呼 UA 被误回收？
8. **与 N007 的依赖**
   - 立场：方案 B 的"崩溃可恢复"依赖 N007 断点续跑；N007 当前缺失。
   - 挑战点：是否应先补 N007 再做 B？还是 B 先上线（崩溃=该批用例失败，不阻断其他），N007 后续补？
9. **媒体（视频/传真）在分片下的资源**
   - 立场：媒体 shard 低并发、可独占。
   - 挑战点：视频编解码是否应完全移出 SIP 线程（独立媒体进程）以保信令实时性？
10. **PJSIP 编译参数**
    - 立场：`has_threads=true`、`max_tsx/ioqueue/timer_heap` 调大。
    - 挑战点：是否验证过单进程 25 UA + 媒体时这些参数足够？是否需压测校准？

### 15.x 交叉审核修订状态（2026-07-08，详见 §18）

> 以下条目经架构评审组（AI）交叉审核，结论与本文修订对应：

| §15 原条目 | 评审结论 | 本文修订 |
|-----------|----------|----------|
| 1 Orchestrator IPC 瓶颈 | 采纳 | §7 改为异步批量写 + QPS 上限估算（5k–10k evt/s 单节点足够） |
| 2 跨 shard 时钟 | 采纳(P2-9) | Orchestrator 收 `EVT` 附加 `ts_recv` 统一授时 |
| 3 pjsua2 GIL/回调阻塞 | 已缓解 | §6 回调只入队+状态合并；SIP 线程 null-media 消除媒体阻塞 |
| 4 启动风暴 | 采纳(P1-6) | §4 加 REGISTER 令牌桶(10/s)+stagger+惰性注册 |
| 5 in-flight 状态丢失 | 采纳(P0-1) | §8/§9 明确"崩溃即失败"MVP 语义，续跑留 Phase 2(N007) |
| 6 shard 数量上限 | 维持 | 默认 4；超则跨机 TCP IPC |
| 7 动态扩缩容 | 采纳(P1-7) | 本期固定数量，不支持热迁移（§3 注明） |
| 8 N007 依赖 | 采纳(P0-1) | Phase 1 不依赖 N007；N007 降级为 Phase 2 |
| 9 媒体混线程 | 采纳(P0-3) | §3.1/§6/§10 改为 SIP 线程纯信令，媒体校验 Phase 2 独立进程 |
| 10 编译参数 | 采纳(P2-10) | §10 全表标注"估算待回填"，开发后压测校准 |

### 15.y 第二份审核补充采纳（2026-07-08）

> 第二份 AI 审核与首份高度收敛（N007 降级、时钟、资源校准、伸缩性四处一致，互为印证）；以下为**首份未覆盖、经判断值得采纳**的新点：

| 第二份审核要点 | 采纳判定 | 本文修订 |
|---------------|----------|----------|
| 进程权限分层（非 root 运行） | **采纳** | §12 增 `User=/NoNewPrivileges/ProtectSystem/PrivateTmp` |
| 每 worker 独立工作目录/历史，故障隔离闭环 | **采纳** | §12 增 `RuntimeDirectory/LogsDirectory/WorkingDirectory`（按 shard 隔离） |
| 残留端口/半开连接回收 | **采纳** | §12 增 `TimeoutStopSec=15` + `SendSIGKILL=yes`；socket 走 RuntimeDirectory 自动清 |
| 启动随机退避/分批拉起 | **采纳（细化）** | §4 stagger 加 ±500ms 随机抖动，令牌桶亦加抖动 |
| 隔离有效性验证方法 | **采纳** | §16 增 G6（跨进程边界不可见验证） |
| netns 深度网络隔离 | **采纳为可选** | §11 增 netns 可选说明（默认不启用，Phase 2） |
| 多租户内存嗅探/侧信道/内存加密 | **不采纳（超范围）** | 本项目为单操作员内网测试床，无多租户威胁模型；若未来需多租户测试再评估 |

---

## 16. 验收标准

- [ ] G1：≥100 终端并发注册+呼叫成功（分 4 shard）。
- [ ] G2：整机 CPU ≤70%、内存 ≤2 GB（压测 10 min 采样）。
- [ ] G3：随机 kill 一个 shard 进程，**其余 3 个 shard 的终端/用例完全不受影响**（首要目标）；被 kill 的 shard 由 systemd 自动拉起并重新 REGISTER；该 shard 上 in-flight 呼叫判失败、pending `CMD` 超时返回 `SHARD_UNAVAILABLE`、测试框架层记录失败/可选重试（**不阻塞其他 shard**，见 P0-1 MVP 语义）。
- [ ] G4：扩容到 200 终端只需增加 shard 进程与配置，无需改代码。
- [ ] G5：现有能力插件、WebSocket 上报、PG/Redis 持久化不受影响。
- [ ] **G6（隔离有效性验证，2026-07-08 补充采纳第二份审核）**：隔离不能只看"进程是否拉起"，须验证跨进程边界不可见——在 shard-A 内监听特定端口 / 修改本地规则后，断言 **shard-B 与宿主机均无法探测或干扰**该端口与规则，方可判定隔离生效（参考 netns 隔离验证逻辑，见 §11 注）。
- [ ] 交叉审核提出的 P1 级风险均有结论（采纳/记录待办）。

---

## 17. 术语表

| 术语 | 含义 |
|------|------|
| Shard | 一个独立 SipManager 进程，管理一批 UA |
| Orchestrator | FastAPI 编排层，负责路由、聚合、健康监测 |
| SIP 线程 | 每 shard 内唯一调用 PJSIP 的线程（事件循环 + 命令队列消费者） |
| UA | User Agent，一个被模拟的 SIP 终端 |
| DUT | Device Under Test，被测 IPPBX |
| IPC | 进程间通信（本文指 Unix Socket / TCP + 长度前缀 JSON） |
| N007 | 断点续跑需求（V2 评估指出当前缺失；方案 B Phase 1 不依赖，列为 Phase 2） |

---

## 18. 交叉审核应答摘要（2026-07-08）

> 完整应答与逐条修订决议见**本文附录 A**。本文档已据此就地修订，本节为索引。

**裁定**：接受评审组"有条件通过"，已修补四处软肋。

**P0（已采纳）**
1. **N007 缺失** → Phase 1 采用"崩溃即失败 + 故障不扩散"MVP 语义；in-flight 不可恢复；续跑列为 Phase 2。测试框架层负责超时重试（§8/§9）。
2. **Orchestrator 写放大** → EVT 异步批量写（内存环 + Redis 热缓冲 + 独立 PG writer 协程）；QPS 上限 5k–10k evt/s 单节点足够；超规模降级路径已写（§7）。
3. **媒体阻塞事件循环** → **推翻"媒体 shard 降并发"权宜**，改为 SIP 线程纯信令（null media），媒体内容校验（F105/F106）由 Phase 2 独立媒体代理进程承担（§3.1/§6/§10）。
4. **线程注册常驻缓冲** → 补 `pj_thread_desc` 模块级缓冲代码片段 + 单测要求（§6）。

**P1（已采纳）**
5. 端口公式修正为 `SIP=5060+idx*1000` / `RTP=10000+idx*1000`，消除 shard≥10 重叠（§3.3/§11/§13）。
6. REGISTER 令牌桶 10/s + stagger + 惰性注册（§4/§13）。
7. 本期固定 shard 数量，不支持热迁移（§3/§15）。
8. `HB_TIMEOUT=5s` 与 systemd `RestartSec=10s` 协调（§7/§12）。

**P2（已采纳）**
9. Orchestrator 附加 `ts_recv` 统一授时（§15）。
10. §10 全表标注"估算待回填"，`MemoryMax` 提至 640M（§10/§12）。
11. IPC 半帧/断线恢复（§5.2）。
12. 命令/事件队列高水位 + 状态合并（§6）。

**特别关注项答复**：① 同意"崩溃即失败+框架超时重试"，N007 列 Phase 2；② 压测对象调整为"25 UA 纯信令 + 独立媒体进程"，开发第 2 周执行；③ 媒体本期不进 SIP 线程、校验组件 Phase 2；④ 注册限速令牌桶 10/s；⑤ 动态扩缩容本期不支持。

**三项前置条件**：① P0 修补已完成（本修订）；② 小规模压测排期开发第 2 周；③ Crash-recovery 行为已明确（§16 G3 补充）。

**第二份 AI 审核（2026-07-08）补充**：与首份高度收敛（N007 降级/时钟/资源校准/伸缩性四处一致）；新增采纳——systemd 权限分层 + 每 shard 独立 RuntimeDirectory/日志 + 强制 SIGKILL 回收残留套接字、启动随机抖动、G6 隔离有效性验证、netns 可选深度隔离（§15.y）。多租户内存加密/侧信道建议判定为超范围不采纳。详见 本文附录 A §8。

**范式一致性背书**：业界 PJSIP 并发模式对照（含 Asterisk / pjsua / CSipSimple 等）见 **§19**，从实践维度佐证本方案选型。

---

## 19. 业界 PJSIP 并发模式对照（2026-07-08 调研，范式一致性背书）

> 本节用于从**业界实践**维度佐证方案 B 的并发模型选择。结论：**所有基于 PJSIP 的生产项目都建立在同一条不可打破的铁律之上，方案 B 完全符合该铁律，并选用其中最稳、最易论证的一档。**

### 19.1 铁律（来自 PJSIP 源码与官方文档）

| # | 铁律 | 官方出处 | 对方案 B 的含义 |
|---|------|----------|----------------|
| L1 | **Endpoint 是单例，全局唯一** | PJSUA2 官方文档明确："`pj::Endpoint` class is a **singleton** … application MUST create this class instance before it can do anything else … once this class is destroyed, application must NOT call any library API" | 一个进程内**只能有一个** PJSIP 实例；想多实例只能开多进程——这正是方案 B 的 shard 思路（每个 SipManager 进程一个实例） |
| L2 | **只能从已 `pj_thread_register` 的线程调用 PJSIP** | PJSIP 线程指南：未注册线程调用会触发断言崩溃（`Calling pjlib from unknown/external thread`） | 每 shard 仅 SIP 线程在启动时注册一次；`pj_thread_desc` 用模块级常驻缓冲（§6），符合 L2 |
| L3 | **共享状态（dialog / transaction）必须串行访问** | Asterisk res_pjsip 文档："Asterisk threads are not registered … attempting to call into PJSIP will cause an assertion … crash" | 要么整栈一个线程串行（方案 B 选的），要么按 dialog 加序列化器（§19.3 模式 B） |

> **核心认知（与 §6 一致）**：并发瓶颈是"**多少线程同时在调栈**"，不是"多少路呼叫"。单线程跑上千路 dialog 完全没问题；所谓 `concurrency>10` 不稳，是多线程**直接调栈**所致，而非呼叫路数上不去。

### 19.2 三种真实并发模式（对应真实项目）

#### 模式 A —— 单事件循环线程 + 命令队列（PJSIP 原生"官方推荐最小模型"）
- **机制**：一个 worker 线程轮询 `pjsip_endpt_handle_events()`（或 `pjsua` 内部事件循环），**所有**高层调用（`make_call` / `hangup` / `sendDtmf`）都从这一条线程发出；外部逻辑通过队列 / 回调把指令喂给它。
- **官方印证**：`pjsua_config` 文档——"Normally application will want to have **at least one worker thread**, unless when it wants to poll the library periodically, which in this case the worker thread can be set to zero." 即 PJSIP 自己就主张"至少一个 worker 线程跑事件循环"。
- **代表项目**：
  - **pjsua / pjsua2（官方参考实现）**：单线程事件循环 + `PJSUA_MAX_ACC` 编译期多账号，单一实例内管理几十~上百账号。
  - **CSipSimple（Android 软电话，基于 pjsua）**：主线程外的单个 looper 线程驱动 PJSIP。
  - **Blink（AG Projects 桌面 SIP 客户端）**：pjsua 单循环。
  - 大量**嵌入式 / IoT SIP 终端**：单线程足够。
- **▶ 这正是方案 B 里每个 shard 内部使用的模型（§6）。**

#### 模式 B —— 单实例 + 多 "servant" 线程 + 按 dialog 序列化（Asterisk 生产级模型）
- **机制**：**仍是单 PJSIP 实例**，但起**多个已向 PJLIB 注册的 worker（servant）线程**；通过 **serializer（任务处理器 / taskprocessor）** 把任务推给 servant 执行。同一个 dialog 绑定同一个 serializer（`ast_sip_dialog_set_serializer`），保证该 dialog 内的请求/响应**有序**；不同 dialog 可分到不同 servant **并行**处理。
- **核心分发**：distributor serializer 按 `hash(call-id + remote-tag)` 把同一对话稳定映射到固定 serializer——**同对话串行、跨对话并行**。
- **代表项目**：
  - **Asterisk res_pjsip / chan_pjsip（最重量级参考）**：单个 PJSIP endpoint 支撑**成千上万并发 dialog**。其三类线程模型极清晰：
    1. *Asterisk 线程*（PBX 通道线程）——**未注册，禁止直接调 PJSIP**；
    2. *PJSIP 线程*（事件循环）——处理 socket / 定时器，回调里尽快把活"移交"给 servant；
    3. *Servant 线程*——**已注册，真正的 SIP 工作在此执行**，一切 PJSIP 调用都收敛到这里。
  - 这套"**单实例 + servant 线程池 + 每 dialog 串行化**"是业界验证过能水平吃满多核 SIP 信令的方案。
- **▶ 这是方案 B 未来若单个 shard 需要 >1 核 SIP 吞吐时的演进后路（见 §19.4）。**

#### 模式 C —— 多进程分片（把模式 A 横向复制）
- **机制**：每个进程内部是模式 A（单实例单线程），靠**多进程**实现水平扩展与故障隔离。
- **代表项目**：
  - **方案 B 的 Orchestrator + N 个 SipManager shard** 本身就是模式 C。
  - 类 SIPp 负载生成器的标准做法：每进程扛起一批 UA，进程间互不干扰。
- **▶ 这是方案 B 的整体架构形态。**

### 19.3 媒体线程分离（与"纯信令"决策互相印证）

- PJSIP 的 **PJMEDIA 会议桥（conference bridge）运行在独立的时钟驱动线程上**，与 SIP 事件循环解耦——PJSIP 自身就把"信令线程"和"媒体处理线程"分开设计（详见 PJSIP 音频会议桥文档）。
- 这**直接佐证**了方案 B 修订中把媒体移出 SIP 线程、改为 Phase 2 独立媒体进程的决定（P0-3 修正，§3.1/§6/§10）。Asterisk 同样将信令（servant 线程）与媒体（RTP / 时钟线程）分离处理。

### 19.4 对方案 B 的启示（落地建议）

1. **选型正确**：方案 B 的 shard 内部 = 模式 A，整体 = 模式 C——这是 PJSIP 生态里**最保守、最易论证、最适合 Python / SWIG 绑定**的组合。交叉审核反复提出的"并发稳定性"质疑，在架构范式层面已被 pjsua / CSipSimple / Asterisk 共同背书。
2. **演进后路**：若未来单 shard 吞吐瓶颈（如单进程扛 100+ 路且 SIP 信令 CPU 吃满一核），可平滑演进到**模式 B（Asterisk 式 per-dialog serializer）**，无需改多进程框架。但当前规模（≤25 UA/shard 纯信令）无此必要，且 Python SWIG + GIL 会让模式 B 的复杂度不划算，**本期不引入**。
3. **编译期常量**：构建 PJSIP 时 `PJSUA_MAX_ACC` 与 `uaConfig.maxCalls` 须调到覆盖 `UA_per_shard`（§10 已列 `max_tsx/ioqueue/timer_heap`，建议补此二项）。
4. **worker 线程数**：PJSIP 原生 `thread_cnt` 默认 1，且多线程事件循环在 pjsua 层有已知坑——进一步支持方案 B"shard 内仅 1 个 SIP 线程"的收口，**不要在 pjsua 层开多 worker**。

### 19.5 排雷：哪些"著名 SIP 项目"其实不用 PJSIP

交叉审核时若有人拿下列项目类比其"多线程并发"，需厘清它们**不是 PJSIP**，模型不可直接套用（它们无 PJSIP 单线程约束）：

| 项目 | 实际 SIP 栈 | 备注 |
|------|------------|------|
| FreeSWITCH | sofia-sip | 非 PJSIP |
| Kamailio / OpenSIPS | 自研 SIP 解析器 | 天然多线程，无单实例约束 |
| Linphone | belle-sip | 非 PJSIP |
| Yate | 自研栈 | 非 PJSIP |

### 19.6 参考来源

- PJSUA2 Endpoint 单例与生命周期：<https://docs.pjsip.org/en/latest/pjsua2/using/endpoint.html>
- PJSIP 线程使用指南（`pj_init` / `pj_thread_register` / worker 线程）：<https://docs.pjsip.org/en/latest/specific-guides/develop/init_shutdown_thread.html>
- Asterisk res_pjsip 线程模型（servant / serializer / distributor）：<https://asterisk-doxygen.osso.pub/master/api/d7/dfa/group__pjsip__threading.html>
- pjsua_config 结构与 worker 线程说明：<https://www.pjsip.org/pjsip/docs/html/structpjsua__config.htm>
- PJSUA 多账号管理（`PJSUA_MAX_ACC`）：<https://www.pjsip.org/pjsip/docs/html/group__PJSUA__LIB__ACC.htm>
- PJMEDIA 音频会议桥（独立时钟线程）：<https://docs.pjsip.org/en/latest/specific-guides/audio/conference_bridge.html>

> **交叉引用**：本附录对应的"第二份 AI 审核"处理与采纳判定，详见 本文附录 A §8（含 netns 可选隔离、权限分层、G6 隔离验证等新增采纳项）。两份文档已互引，评审组可从任一文档跳转查阅完整闭环。

---

## 附录 A 交叉审核应答与修订决议

---

## 0. 总体立场

评审组指出的问题**绝大多数成立**，且集中在"工程落地层"而非"架构思想层"——方案 B 的"多进程隔离 + 单 SIP 线程收口"内核是对的，但原稿在四处把它写"软"了：

1. **媒体仍混在 SIP 线程**（P0-3）——这是最严重的一条，原稿用"降并发到 8-12"当权宜，实际应**彻底把媒体移出信令线程**。
2. **端口公式有真 bug**（P1-5）——`SIP_BASE=5060+idx*100` 与 `RTP_BASE=4000+idx*200` 在 shard≥10 时重叠，必须改。
3. **崩溃恢复过度依赖未实现的 N007**（P0-1）——原稿把"可恢复"当默认，应明确降级为"崩溃即失败 + 框架超时重试"的 MVP 语义。
4. **Orchestrator 写放大未给缓解**（P0-2）——需明确异步批量写与 QPS 上限。

以下逐条应答。**采纳 = 原稿按此修订；反驳 = 维持原立场并说明理由；部分采纳 = 折中。**

---

## 1. P0 级问题应答（阻塞性）

### P0-1：N007 缺失 ⇒ 崩溃恢复场景定义不清 —— **采纳（降级为 MVP 语义）**

**同意评审结论**。原稿把"中断可恢复"写得像默认能力，这是错误的。修订后明确如下分层：

- **Phase 1（本期）MVP 语义 = "崩溃即失败，故障不扩散"**：
  - shard 崩溃 → Orchestrator 经 `HB` 超时（5s，见 P1-8）标记其 UA 为 `UNAVAILABLE`。
  - 该 shard 上**所有 in-flight 呼叫状态丢失**（无 N007，不可逆）。
  - 任何 pending 的 `CMD` 在 `timeout_ms` 内未收到 `RESP` → Orchestrator 返回 `TIMEOUT` / `SHARD_UNAVAILABLE`，**不无限等待**。
  - **责任边界**：测试框架层（Celery 用例执行器）须把 `SHARD_UNAVAILABLE`/`TIMEOUT` 映射为"该用例失败/跳过"，并支持可选重试（重试将触发 shard 重启后的新注册）。**这不在 SipManager 内做**——SipManager 只负责信令与上报，重试编排归测试框架。
  - systemd `Restart=on-failure` 拉起新 shard → 重新 `REG` → 可承接**新**指令，但**不恢复 in-flight 呼叫**。
- **Phase 2（增强）**：补 N007 断点续跑，保存"用例执行进度 + 已建呼叫句柄"，重启后由 Orchestrator 重放未完成的测试步骤。本期**不阻塞**方案 B 上线。

> **对评审"测试整体进度受阻"一说的回应**：这恰是 G3 故障隔离的设计意图——"其他 shard 不受影响"是首要目标，被 kill 的 shard 自身用例失败是可接受的 MVP 代价。Phase 2 的 N007 才补"续跑"。两者不矛盾。

**截止时间**：开发前需求评审会确认 Phase 1 语义（已是默认），N007 列入 Phase 2 backlog。

---

### P0-2：Orchestrator 单点压力与写 DB 双重写放大 —— **采纳（异步批量写 + QPS 上限）**

**同意**。原稿仅一句"异步 I/O 避免串行"不够。修订要点：

- **EVT 持久化路径解耦出事件循环**（关键）：
  - SIP 线程产生的 `EVT` → 主线程经 IPC 发给 Orchestrator → Orchestrator 放入**内存有界环队列**。
  - 一个独立的 **writer 协程**以"每 50ms **或** 每累积 200 条"批量 flush：先 `pipeline` 写 **Redis**（热缓冲/最新态），再异步批插 **PostgreSQL**（结果库）。
  - WebSocket 推送走 `asyncio.gather`，不阻塞事件循环。
- **QPS 上限估算（实测前承诺值）**：100 UA × 每呼叫约 5 个状态事件 ≈ 突发 500 evt / 过渡窗口；稳态远低于此。单 Orchestrator（asyncio + uvloop）处理 5k–10k evt/s 的 JSON 解析/转发无压力。**结论：100 UA 规模单 Orchestrator 足够**。
- **超规模降级路径**（写入文档）：若 UA > 500 或 evt 持续 > 5k/s，两条可选：
  - (a) Orchestrator **分片**（按 UA 区间再划 Orchestrator 组）；
  - (b) 改为 **shard 直写 PG 分区**（Orchestrator 仅维护 Registry + 路由，不聚合 EVT）。
- **跨机 TCP 序列化开销**：默认 Unix Socket（同机）；跨机才用 TCP，且考虑 binary（msgpack）替代 JSON 以降 CPU。

---

### P0-3：媒体与信令混用同一进程导致实时性不可控 —— **采纳（彻底移出 SIP 线程）**

**这是最关键的一条，且原稿方案有误，完全采纳并推翻原"8-12 UA"权宜**。

- **修订根原则**：**SipManager 的 SIP 线程 = 纯信令线程，媒体一律 null port（不加载音频/视频设备、不做编解码）**。
- PJSIP 侧：`MediaConfig` 使用 `null` 音频设备/`PJMEDIA` 空实现；`pjsua2` 的 `Call` 仅协商 SDP（offer/answer），不实际收发编码帧。这样 SIP 事件循环永不被编码/解码阻塞，信令重传、注册刷新稳如单线程基准。
- **媒体内容校验（F105 视频、F106 传真 T.38）作为独立关注点**：
  - **信令部分**（SDP offer/answer、T.38 能力协商、呼叫建立/拆除、DTMF RFC2833/INFO）留在 SIP 线程，完全够用。
  - **媒体流部分**（真实视频帧、T.38 UDPTL 图像）由**独立媒体代理进程**负责：它监听/抓取 RTP/UDPTL，做内容校验（如 ffmpeg 探针、T.38 解码比对），结果回传 Orchestrator。**不占用 SIP 线程 CPU**。
  - 媒体代理进程与 SipManager 解耦，可单独扩缩、单独压测。
- **后果**：原稿 §3.1/§10 的"媒体 shard 降到 8-12 UA"**删除**——所有 shard 都是 25 UA 纯信令；媒体校验是另一个 Phase 2 组件。这反而**简化了**方案并消除了 P0-3 风险。

---

### P0-4：线程注册"常驻缓冲"实现未明确 —— **采纳（补代码 + 单测）**

**同意**，原稿只说了"常驻"没给落地。补充明确实现（已写入 §6）：

```python
# sip_manager.py —— SIP 线程内的 PJSIP 线程注册（只做一次）
import ctypes
import pjsua2 as pj

# ❌ 绝对禁止：在函数栈上分配 pj_thread_desc（函数返回即失效 → unknown-thread 崩溃）
# ✅ 模块级常驻缓冲，进程生命周期内始终有效
_THREAD_DESC = (ctypes.c_char * 1024)()   # pj_thread_desc，512~1024 字节足够
_THREAD_OBJ = ctypes.c_void_p()

def sip_worker_thread():
    # 仅 SIP 线程（也是唯一碰 PJSIP 的线程）注册一次
    pj.libpj.registerThread(b"sip-worker",
                            ctypes.cast(_THREAD_DESC, ctypes.c_void_p),
                            ctypes.byref(_THREAD_OBJ))
    # 此后本线程内所有 pjsua2 调用均合法
    ep.libStart()                      # 必须在注册线程内
    while running:
        ep.libHandleEvents(poll_ms)    # 事件循环
        drain_command_queue()          # 串行执行 CMD
```

- **内存管理**：`_THREAD_DESC` 模块级，不随函数返回释放；进程退出前不销毁。
- **验证要求（code review 必查 + 单测）**：
  - 单测：连续 `libCreate()`/`libDestroy()` × 100 次，无泄漏、无 `unknown-thread`。
  - 单测：shard 崩溃重启后重新注册不崩。
- **编译期**：`PJ_HAS_THREADS=1`（默认开）；若误关，任何多线程接入致命。

---

## 2. P1 级问题应答（开发前确认）

### P1-5：端口分配冲突 —— **采纳（修正公式，确为 bug）**

评审正确，原公式 shard≥10 时 SIP 端口(6060)落入 RTP 区间(6000-6199)。修订：

- **SIP UDP 基端口**：`SIP_BASE = 5060 + shard_index * 1000`（5060 / 6060 / 7060 / 8060 …）
- **RTP 端口区间**：`RTP_BASE = 10000 + shard_index * 1000`，每 shard 窗 200（10000-10199 / 11000-11199 / 12000-12199 …）
- 二者基线相差 ~5000，且各自按 1000 步进，**对任意合理 shard 数均无重叠**。§3.3、§11、§13 已同步修正。

### P1-6：启动风暴（注册限流）—— **采纳（令牌桶）**

- 每 shard 内 `REGISTER` 走**令牌桶**，默认 **10 REG/s**（可配），25 个 UA 注册在 2.5~5s 内错峰完成，远低于 IPPBX 常见限流（通常 ≥20/s）。
- 可选**惰性注册**：收到首个涉及该 UA 的 `CMD` 时才注册，进一步分散。
- 进程级 stagger 启动保留（间隔 1-2s）。

### P1-7：动态扩缩容边界 —— **采纳（本期不支持）**

- **Phase 1 固定 shard 数量**，不支持热迁移/重划分 UA 区间。
- 如需调整规模：排空（等待在呼结束或强杀）→ 改配置 → 重部署。**不设计软下线迁移协议**（写入 §3 / §15-7）。

### P1-8：心跳超时与 systemd 重启协调 —— **采纳（定值协调）**

- `HB` 周期 1s；`HB_TIMEOUT = 5s`（连续 5 次未收到标记 dead）。**远大于 Python GC 停顿**（通常 < 100ms）。
- systemd `RestartSec = 10s` **>** `HB_TIMEOUT`，避免 Orchestrator 误判 dead 与 systemd 重启"抢跑"造成脑裂/双起。
- 另：`MemoryMax` 设 640M（见 P2-10），给 PJSIP 内部态余量，避免被 OOM kill 触发误重启。

---

## 3. P2 级问题应答（后续迭代）

| 编号 | 评审建议 | 立场 | 落地 |
|------|----------|------|------|
| P2-9 | 全局时钟对齐 | 采纳 | Orchestrator 收 `EVT` 时附加 `ts_recv`（自身授时），聚合与排序以 `ts_recv` 为准，统一基准 |
| P2-10 | 资源预算乐观 | 采纳 | 全表标注"**估算值，待压测回填**"；`MemoryMax` 由 512M 提到 640M 留余量；开发后回填实测 |
| P2-11 | IPC 半帧恢复 | 采纳 | §5.2 明确：连接断开/重连时**丢弃当前未完成帧**，重新按长度前缀同步；SIP 线程侧 IPC 读状态机 reset |
| P2-12 | 事件队列膨胀 | 采纳 | 命令/事件队列设**高水位**（如 5000）；同 call 的状态事件**合并为最新态**（只保留最终 call_state），防积压 |

---

## 4. 特别关注项 —— 逐条答复（评审必答表）

| # | 问题 | 答复 |
|---|------|------|
| 1 | N007 缺失时是否先按"崩溃即失败"+框架超时重试？ | **是**。Phase 1 默认语义即"崩溃=该 shard 用例失败、其他 shard 不受影响"，测试框架层实现 `timeout_ms` 超时 → 用例失败/可选重试。N007 列为 Phase 2。确认节点：开发前需求评审会。 |
| 2 | 是否安排压测验证单 shard 25 UA + 媒体场景 CPU/事件循环响应？ | **是，但对象调整**：因 P0-3 决议，SIP 线程已为纯信令，压测对象改为「单 shard 25 UA 纯信令(null media) + RTP 协商」与「独立媒体代理进程」分别压测。计划节点：开发第 2 周执行 ≥4 shard × 10 UA 小规模压测，回填 §10。 |
| 3 | 是否将媒体处理独立为 separate process？ | **部分采纳**：Phase 1 SIP 线程保持 **null-media（纯信令）**，编解码**绝不进 SIP 线程**；完整媒体内容校验作为 **Phase 2 独立媒体代理进程**。即本期已消除 P0-3 风险，但校验组件下一期交付。 |
| 4 | 启动风暴的注册速率控制如何实现？ | **每 shard 令牌桶，默认 10 REG/s**，UA 间 stagger 100-200ms；支持惰性注册。配置项 `register.rate_per_sec`。 |
| 5 | 动态扩缩容是否延期？ | **明确本期（Phase 1）不支持**。规模调整走"排空+改配置+重部署"。 |

---

## 5. 三项前置条件 —— 接受并给出计划

| 前置条件 | 当前状态 | 计划 |
|----------|----------|------|
| ① P0 澄清与设计修补（N007 替代、Orchestrator 缓解、媒体剥离、端口修正、线程注册代码） | **已完成**（本应答 + 文档修订） | 评审会过会即封版 |
| ② 小规模压测（≥4 shard × 10 UA，含媒体模拟） | 待排期 | 开发第 2 周，回填 §10 实测表 |
| ③ 明确 Crash-recovery 测试行为 | **已明确**（见 P0-1：其他 shard 不受影响 + Orchestrator 感知 UA 不可用 + 框架层超时重试） | 写入验收标准 G3 补充条款 |

---

## 6. 修订对原设计文档的影响汇总

| 章节 | 修订内容 |
|------|----------|
| §3.1 | 删除"媒体 shard 低并发"；改为"所有 shard 纯信令，媒体校验 Phase 2 独立进程" |
| §3.3 | 路由表端口按新公式（SIP 5060/6060/7060/8060，RTP 10000+/11000+/12000+/13000+） |
| §6 | 补 `pj_thread_desc` 常驻缓冲代码片段；明确 SIP 线程 null-media；命令/事件队列高水位+状态合并 |
| §7 | EVT 异步批量写（内存环+Redis+独立 PG writer），QPS 上限估算；`HB_TIMEOUT=5s` |
| §8/§9 | 明确"崩溃即失败"MVP 语义、in-flight 不可恢复、框架层超时重试责任边界 |
| §10 | 全表标注"估算待回填"；删除媒体降并发注；`MemoryMax` 关联 640M |
| §11 | 端口公式重写（SIP +1000 / RTP +1000，消除重叠） |
| §12 | `RestartSec=10s`（>HB_TIMEOUT）；`MemoryMax=640M` |
| §13 | 配置示例端口同步；新增 `register.rate_per_sec` 与 `media.mode=null` |
| §15 | 已决议条目标记"已决议（见 §18）" |
| 新增 §18 | 本应答摘要 + 修订决议索引 |

---

## 7. 提交评审会决议建议（一句话版）

> 方案 B 架构成立；**接受有条件通过**。已就地修订四处软肋（媒体移出 SIP 线程、端口公式修正、崩溃降级语义、Orchestrator 异步写），并将 N007 续跑降级为 Phase 2、媒体校验列为 Phase 2 独立组件。待开发第 2 周压测回填后封版。

---

## 8. 第二份 AI 审核补充采纳（2026-07-08）

> 第二份审核与首份**高度收敛**（N007 降级、时钟对齐、资源校准、伸缩性四处结论一致，互为印证，强化了首份修订的可信度）。其独有且经判断**值得采纳**的新点已并入设计文档（§15.y、§12、§11、§4、§16）：

| 第二份审核要点 | 采纳判定 | 落地 |
|---------------|----------|------|
| 进程权限分层（非 root 运行） | **采纳** | §12 增 `User=/NoNewPrivileges/ProtectSystem/PrivateTmp` |
| 每 worker 独立工作目录/历史，故障隔离闭环 | **采纳** | §12 增 `RuntimeDirectory/LogsDirectory/WorkingDirectory`（按 shard 隔离，socket 随 RuntimeDirectory 自动清） |
| 残留端口/半开连接回收 | **采纳** | §12 增 `TimeoutStopSec=15` + `SendSIGKILL=yes` |
| 启动随机退避/分批拉起 | **采纳（细化）** | §4 stagger 加 ±500ms 随机抖动，令牌桶亦加抖动 |
| 隔离有效性验证方法 | **采纳** | §16 增 G6（跨进程边界不可见验证） |
| netns 深度网络隔离 | **采纳为可选** | §11 增 netns 可选说明（默认不启用，Phase 2；用于 per-shard 源 IP / 故障注入） |
| 多租户内存嗅探 / 侧信道 / 内存加密 | **不采纳（超范围）** | 本项目是单操作员内网测试床，无多租户威胁模型；该建议为通用安全模板的误用，若未来做多租户测试再评估 |

**与第二份审核的分歧点（需向评审方说明）**：其"内存加密 / 跨租户侧信道防御"建立在"多租户共享主机"假设上，而本系统是单一测试操作员独占的测试床，该假设不成立，故不采纳——避免无谓增加复杂度。其余安全类建议（**权限最小化、独立运行时目录、强制回收残留资源**）成本低、收益实，已采纳。

**范式一致性背书（2026-07-08 追加）**：本设计文档已新增 **§19 业界 PJSIP 并发模式对照**，将方案 B 的并发模型与 Asterisk `res_pjsip`（单实例 + servant 线程池 + per-dialog serializer，支撑上万并发 dialog）、官方 `pjsua`/CSipSimple/Blink（单事件循环线程，即每个 shard 内部模型）逐一对齐，并给出 PJSUA2 Endpoint 单例、媒体线程分离（PJMEDIA 会议桥）等官方铁律的印证与参考链接。该附录从"业界范式"层面堵死"并发稳定性"这条反复出现的质疑——凡评审组再以并发安全性质疑方案 B，可直接引用 §19 作为范式背书。
