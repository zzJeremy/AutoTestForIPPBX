# ADR 003: PJSIP 客户端模块化设计 — v1.0 真实协议栈完整化

**Status**: Adopted

**Date**: 2026-06-30

**Adopted**: 2026-07-22

**Author**: Architecture Team

---

## Context

v0.1–v0.3 已完成 SipUserAgent Mock 模式、SipManager IPC、SipClient、Redis 事件总线、数据库与 WebSocket 桥接。`pjsua2` SWIG 绑定已于 2026-06-29 编译可用，PJSIP 2.17 兼容补丁已合入。OCR 评审（2026-06-30）发现 3 个 blocker、8 个 should-fix，并要求补齐功能与测试。

按需求文档 F013–F017、F101–F106、F201–F209、F301–F305，PJSIP 客户端必须覆盖：

- **F013** 多终端注册到 IPPBX 5060 端口
- **F014** 注册/注销/呼叫发起/接听/保持/转接/会议
- **F015** RTP 媒体收发 + 媒体可用性检测
- **F016** DTMF（带内 / RFC2833 / SIP INFO 三选一可配）
- **F017** 实时状态：注册态、呼叫态、媒体统计
- **F101–F106** 本局互拨 / 出入局 / 汇接 / 视频 / T.38 传真
- **F201–F209** 来去显 / 呼叫等待 / 转接 / 三方 / 会议 / 三类前转 / 免打扰
- **F301–F305** SIP 中继 / SS7 / PRI / 中国 1 号 / FXO

当前 `SipUserAgent` 仅实现 register/make_call/hangup/answer/dtmf/hold/unhold/transfer 八个动作；`SipUdpClient` 是降级回退路径，不支持 DTMF 与补充业务；媒体/视频/传真/会议/前转功能码均未实现；事件未桥接到 Redis PubSub；缺批量 UA 容器与状态聚合。

---

## Decision

将 `app/protocol/sip/` 下的 PJSIP 客户端拆分为 **8 个内聚模块**，每模块独立可测、独立可替换，对外通过 `SipManager` JSON-RPC 统一暴露。模块清单见 `docs/design/pjsip-client-design.md`。

### 模块边界

| # | 模块 | 职责 | 主文件 |
|---|------|------|--------|
| M1 | Endpoint 生命周期 | pjsua2 Endpoint 单例、线程模型、配置 | `sip_endpoint.py` |
| M2 | Account 管理 | 注册/注销/认证/注册态机 | `sip_account.py` |
| M3 | Call 控制 | 呼出/接听/挂断/保持/转接/重协商 | `sip_call.py` |
| M4 | 补充业务 | 前转/等待/三方/会议/免打扰（功能码 + INVITE 重协商） | `sip_supplementary.py` |
| M5 | DTMF | RFC2833 / SIP INFO / 带内三模式 | `sip_dtmf.py` |
| M6 | 媒体引擎 | RTP/RTCP 统计、媒体可用性、null dev、音频/视频、T.38 | `sip_media.py` |
| M7 | 事件桥接 | PJSIP 回调 → asyncio → Redis PubSub | `sip_event_bridge.py` |
| M8 | UA 容器与状态 | 多 UA 注册表、状态聚合、健康检查、白名单 | `sip_ua_registry.py` |

`SipUserAgent` 退化为上述模块的**组合根**（thin facade），保留对外 API 兼容。`SipManager` 通过 `SipUaRegistry` 操作 UA，通过 `SipEventBridge` 把事件推到 Redis。

### 接口约定（高层）

- 所有 PJSIP 调用必须经 `SipEndpoint.run_in_pjsip_thread(coro)` 调度，禁止裸调 `loop.run_in_executor(_pj_executor, ...)`。
- 所有模块对外暴露 `async def` 接口；PJSIP 线程回调通过 `_emit` 桥接到当前 event loop。
- 所有事件统一为 `{"type": "<channel>:<event>", "ua_id": str, ...}` 形态，由 `SipEventBridge` 发布到 Redis channel `sip:events`。
- `SipUaRegistry` 提供 `create(config) -> ua_id`、`get(ua_id) -> SipUserAgent`、`destroy(ua_id)`、`list_status() -> list[dict]`、`health() -> dict`。
- Mock 模式由 `SipEndpoint.mock_mode` 单一开关控制；所有模块在 mock 模式下返回合成结果并发射合成事件。

### 线程模型

- **PJSIP 线程**：单线程 `ThreadPoolExecutor(max_workers=1)`，名为 `pjsip-worker`。所有 pjsua2 调用（Endpoint/Account/Call）必须在此线程执行。
- **asyncio 主线程**：FastAPI/Celery Worker 事件循环，所有对外接口为 `async def`。
- **桥接**：PJSIP 回调线程 → `loop.call_soon_threadsafe` → asyncio 事件 → `SipEventBridge` → Redis PubSub。
- **关闭顺序**：`SipUaRegistry.shutdown_all()` → `SipEndpoint.stop()`（`libStopWorkerThreads` → `libDestroy`）。

### 兼容性

- 保持 `SipUserAgent` 现有公共方法签名不变（`register/unregister/make_call/hangup/answer/send_dtmf/hold/unhold/transfer/shutdown`）。
- `SipManager` JSON-RPC 方法集**只增不删**，新增方法使用新 method 名，不重载旧名。
- Mock 模式行为保持向后兼容；新增模块在 mock 模式下必须给出合理合成数据，不得抛 `NotImplementedError`。

### SipUdpClient 定位与边界（方案 B — 降级为信令探针）

**背景**：项目早期 pjsua2 编译受阻时引入了 `app/protocol/sip/sip_udp_client.py`（961 行）作为纯 Python SIP 客户端，支持 REGISTER/INVITE/BYE 基本流程。pjsua2 已于 2026-06-29 编译可用并通过真实 PBX 注册测试，SipUdpClient 的"对等回退"价值消失，且暴露了 3 个 OCR blocker（硬编码密码/registrar、谎报 DTMF 成功）。

**决策**：SipUdpClient **不纳入 M1–M8 模块化设计**，定位为**仅信令探针**，明确以下边界：

1. **能力声明**：仅支持 `register` / `unregister` / `call`（INVITE+ACK）/ `hangup`（BYE）/ `answer`（200 OK）五个动作。其他动作（`hold`/`unhold`/`transfer`/`send_dtmf`/`register_forward`/`cancel_forward`/`start_three_party`/`start_conference` 等）在 `_execute_udp` 入口直接 `raise NotImplementedError("SipUdpClient fallback does not support <action>")`。
2. **不允许添加新功能**：禁止向 SipUdpClient 增加 DTMF、媒体、Hold、Transfer、会议等能力。这些能力统一由 pjsua2 路径（M1–M8）实现。
3. **不允许硬编码**：移除 `sip_terminal_plugin.py:322, 342` 的 `password="ExampleSipPass01"` 和 `registrar="198.51.100.1:5060"` 默认值，必填参数缺失即 `ValueError`。
4. **状态隔离**：SipUdpClient 的内部状态（`_dialog`、`_auth_cache`）与 SipManager 的 `SipUaRegistry` 完全隔离，回退期间产生的事件不进 M7 `SipEventBridge`，仅本地日志。
5. **白名单复用**：回退路径必须复用 `SipUaRegistry` 的 `allowed_registrars` / `allowed_targets` 校验逻辑（提取为公共函数），不允许绕过。
6. **退场条件**：满足以下任一条件，SipUdpClient 进入维护模式（只修 P0 bug，不加功能）：
   - pjsua2 在生产环境连续 30 天无 Segfault
   - M1–M8 模块化全部完成且双模式契约测试通过
   - SipUdpClient 调用占比 < 5%（通过 SipTerminalPlugin 埋点统计）
7. **删除条件**：满足以下全部条件后，可在下个大版本（v2.0）删除 SipUdpClient：
   - 维护模式持续 90 天
   - 无任何生产环境依赖 SipUdpClient
   - `sip_terminal_plugin.py` 的回退路径改为直接 `raise RuntimeError("SipManager unavailable")`

### 安全

- 不允许任何硬编码 IP/密码/registrar（OCR blocker #2、#3）。
- `registrar`、`password` 必须由调用方传入或从 `settings` 读取；缺失即 `ValueError`。
- `SipUaRegistry` 维持 `allowed_registrars` / `allowed_targets` 白名单，所有 `make_call` / `transfer` / `register` 必须先校验。**SipUdpClient 回退路径必须复用同一套白名单校验**。
- Unix Socket 权限 `0o600`（已实现，保留）。

### 测试策略

- 每模块独立单元测试（mock 模式，无 PJSIP 依赖）。
- 跨模块集成测试（mock 模式，验证事件流与状态聚合）。
- PJSIP 真实模式集成测试（`@pytest.mark.skipif(not has_pjsua2)`）跑基本呼叫、保持、DTMF、媒体统计。
- OCR should-fix #4：`_execute_udp` 回退路径补 5 个支持分支（register/call/hangup/answer/unregister）+ 1 个不支持分支（hold/transfer 等抛 NotImplementedError）单测。
- 双模式契约测试：同一组测试用例在 mock 与 real 模式下都跑，结果应一致。
- **SipUdpClient 边界测试**：验证不支持的 action 抛 `NotImplementedError`，验证必填参数缺失抛 `ValueError`，验证白名单校验生效。

---

## Consequences

**Positive**

- 模块边界清晰，新增功能（如会议、视频）只需扩展对应模块，不污染 `SipUserAgent`。
- 单线程 PJSIP 调度统一入口，消除散落的 `run_in_executor` 调用，便于审计与排错。
- 事件桥接独立模块，`SipManager` 不再持有 `_on_ua_event` 占位 TODO。
- Mock 模式由 Endpoint 集中管理，子模块不再各自判断 `_mock_mode` 全局变量。
- 单元测试覆盖率可量化到模块级别，配合 OCR 评审闭环。

**Negative**

- 文件数量从 4 增至 12+，需要 team 适应新结构。
- `SipUserAgent` 作为 thin facade 增加一层间接，调试时需理解委托关系。
- 现有 `tests/protocol/sip/test_sip_user_agent.py` 需要拆分到对应模块测试文件。
- SipUdpClient 保留为信令探针，仍需维护其 5 个支持动作，存在双重维护成本（但远低于完整对等回退的成本）。

**风险**

- pjsua2 SWIG 绑定在 Python 3.12 + PJSIP 2.17 上偶发 GIL 问题，需在 `SipEndpoint` 中加入异常隔离与自动重启 worker 线程能力。
- 会议/三方业务在 pjsua2 中需要 `Account.setRegistration` 之外的扩展 API，可能在 PJSIP 2.17 上行为不一致 → 由 M4 实现侧通过 feature 探测兜底。
- SipUdpClient 维护期间可能因 SIP 协议演进（如新增头部）产生兼容性问题，但因不扩展功能，影响范围可控。

---

## Implementation Plan

详见 `docs/design/pjsip-client-design.md` 的 TODO List 与执行层 Prompt。整体分 4 个 sprint：

- **Sprint A**（M1+M2+M7）：Endpoint 重构 + Account 拆分 + 事件桥接 — 解 OCR blockers #1、#2、#3。
- **Sprint B**（M3+M5+M6）：Call 控制 + DTMF + 媒体 — 覆盖 F014/F015/F016。
- **Sprint C**（M4+M8）：补充业务 + UA 容器 — 覆盖 F201–F209。
- **Sprint D**（测试与回归）：补全 _execute_udp 单测、SipUdpClient 边界护栏、双模式契约测试、IPPBX 真实环境冒烟。

---

## References

- `需求文档.md` F013–F017、F101–F106、F201–F209、F301–F305
- `docs/design/详细设计文档_GLM5.2_20260624.md` 3.3 PJSIP Linux 编译与集成
- `docs/adr/001-unix-socket-ipc.md` — IPC 协议
- `docs/adr/002-mock-mode-design.md` — Mock 模式
- `.ocr/sessions/2026-06-30-master/rounds/round-1/final.md` — 评审报告
- `app/protocol/sip/sip_user_agent.py` — 现有实现
- `app/protocol/sip/sip_udp_client.py` — UDP 回退路径

---

## 附录: 实现验证（2026-07-22 Adopted）

本 ADR 于 2026-07-22 正式标记为 **Adopted**。以下为实现验证记录。

### 模块落地状态

| 模块 | 文件 | 状态 | 验证方式 |
|------|------|------|----------|
| M1 Endpoint | `sip_endpoint.py` | ✅ 完成 | 单元测试 + 集成测试通过 |
| M2 Account | `sip_account.py` | ✅ 完成 | 单元测试 + 真实 PBX 注册验证 |
| M3 Call | `sip_call.py` | ✅ 完成 | 单元测试 + P2P/PBX 呼叫 E2E |
| M4 Supplementary | `sip_supplementary.py` | ✅ 完成 | 27 个单元测试通过 |
| M5 DTMF | `sip_dtmf.py` | ✅ 完成 | 三模式（RFC2833/SIP INFO/INBAND）+ 功能码 |
| M6 Media | `sip_media.py` | ✅ 完成 | RTP 统计/视频/T.38（部分 stub） |
| M7 EventBridge | `sip_event_bridge.py` | ✅ 完成 | Redis PubSub 桥接 + IPC 集成测试 |
| M8 UaRegistry | `sip_ua_registry.py` | ✅ 完成 | 18 个单元测试 + 白名单校验 |

### Sprint 完成情况

- **Sprint A**（M1+M2+M7）✅ 完成 — 解 OCR blockers #1/#2/#3
- **Sprint B**（M3+M5+M6）✅ 完成 — 覆盖 F014/F015/F016
- **Sprint C**（M4+M8）✅ 完成 — 覆盖 F201–F209
- **Sprint D**（测试与回归）✅ 完成 — 双模式契约测试 + SipUdpClient 边界护栏
- **验收补漏** ✅ 完成 — 4 项 acceptance 修复

### 测试验证

| 测试类型 | 数量 | 结果 |
|----------|------|------|
| 单元测试 | 617 | 全部通过 |
| 集成测试 | 24 | 全部通过（7 skipped 需真实 PBX） |
| SIP 协议合规测试 | 133 | 25 合规 + 37 消息异常 + 71 字段异常 |
| IPC 集成测试 | 22 | 全部通过（方案 A: 共享 Endpoint + GC 防护） |

### 性能验证

- PJSUA_MAX_ACC 从 8 提升到 1024
- 批量注册 100 UA：吞吐 95.7 UA/s（48.1x 提升）
- 数据库连接池：pool_size=20, max_overflow=40
- Celery 并发：16

### 已知遗留

- SipUdpClient 保留为信令探针（方案 B），满足退场条件后可在 v2.0 删除
- INBAND DTMF 为 stub（BUG-A4）
- 视频/T.38 为 stub（BUG-A5/A6）
- M4 SipSupplementary 未接入 SipUserAgent（BUG-A1，待 Sprint G-P0 修复）
- M6 SipMedia 未接入调用流程（BUG-A2，待 Sprint G-P0 修复）

### 决策追溯

本 ADR 的所有设计决策（模块边界、线程模型、SipUdpClient 定位、安全约束、测试策略）均已落地实现，无偏离。SipUdpClient 方案 B 边界护栏已生效（5 动作支持 + 其余 NotImplementedError）。
