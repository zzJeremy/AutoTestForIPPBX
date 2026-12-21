# PJSIP 客户端模块化设计 — 详细设计 + TODO + 执行 Prompt

> **范围**：本文档为规划层产物，仅做结构设计、模块划分、接口约定与任务编排，**不含任何代码实现**。
> **依据**：ADR-003、需求文档 F013–F017/F101–F209/F301–F305、OCR 评审报告 2026-06-30、CodeGraph 现状。
> **目标**：每个 TODO 粒度足够细，对应的执行层 Prompt 可在独立会话内无歧义完成。

---

## 模块清单

| 模块 | 文件 | 依赖 | 优先级 |
|------|------|------|--------|
| M1 Endpoint 生命周期 | `app/protocol/sip/sip_endpoint.py` | pjsua2 | P0 |
| M2 Account 管理 | `app/protocol/sip/sip_account.py` | M1 | P0 |
| M3 Call 控制 | `app/protocol/sip/sip_call.py` | M1、M2 | P0 |
| M4 补充业务 | `app/protocol/sip/sip_supplementary.py` | M2、M3 | P1 |
| M5 DTMF | `app/protocol/sip/sip_dtmf.py` | M3 | P0 |
| M6 媒体引擎 | `app/protocol/sip/sip_media.py` | M1 | P1 |
| M7 事件桥接 | `app/protocol/sip/sip_event_bridge.py` | M2、M3 | P0 |
| M8 UA 容器与状态 | `app/protocol/sip/sip_ua_registry.py` | M1–M7 | P1 |

---

## M1 — Endpoint 生命周期

### 【功能描述】

封装 pjsua2 `Endpoint` 单例的创建、配置、销毁与线程调度。所有 PJSIP API 调用必须经此模块的 `run_in_pjsip_thread` 进入专用单线程 executor，保证 PJSIP 线程安全。提供 mock 模式开关，集中管理。

### 【详细设计】

**对外接口**

```
class SipEndpoint:
    @classmethod
    async def get_instance(cls) -> "SipEndpoint"
    @property
    def mock_mode(self) -> bool
    async def start(self, config: EndpointConfig) -> None
    async def stop(self) -> None
    async def run_in_pjsip_thread[T](self, fn: Callable[..., T], *args, **kwargs) -> T
    async def create_transport(self, kind: Literal["udp","tls"], port: int) -> int  # returns transport_id
```

**数据结构**

```
@dataclass
class EndpointConfig:
    log_level: int = 4
    log_console_level: int = 3
    clock_rate: int = 16000
    snd_clock_rate: int = 16000
    has_video: bool = False         # OCR blocker #1: 显式赋值
    null_audio_device: bool = True  # 服务器环境无音频设备
    udp_port: int = 0               # 0 = 随机
    tls_port: int | None = None
```

**状态机**

```
UNINITIALIZED ──start()──► STARTING ──libCreate+libInit+libStart──► RUNNING
                              │                                        │
                              └──fail──► ERROR                        stop()
                                                                       │
                                                                       ▼
                                                                    STOPPING ──libStopWorkerThreads+libDestroy──► STOPPED
```

**线程模型**

- 类变量 `_executor: ThreadPoolExecutor(max_workers=1, thread_name_prefix="pjsip-worker")`
- `run_in_pjsip_thread(fn, *args)` 内部：`loop.run_in_executor(self._executor, functools.partial(fn, *args))`
- PJSIP 回调线程 → `loop.call_soon_threadsafe` → asyncio 协程

**依赖关系**

- 输入：`EndpointConfig`（由 `SipManager.start` 从 `settings` 构造）
- 输出：`SipEndpoint` 单例供 M2/M3/M6 使用
- 外部：`pjsua2`（可选，ImportError 进入 mock 模式）

**Mock 模式行为**

- `mock_mode = True` 时不调用任何 pjsua2 API
- `run_in_pjsip_thread` 退化为 `loop.run_in_executor(None, fn, ...)`（用默认 executor）
- `start()` 立即返回，`stop()` 立即返回

### 【TODO List】

- **T-M1-1** 创建 `app/protocol/sip/sip_endpoint.py`，定义 `EndpointConfig` dataclass 与 `SipEndpoint` 类骨架。
- **T-M1-2** 实现 `SipEndpoint.start()`：libCreate → libInit → transportCreate → libStart → audDevManager().setNullDev，所有 pjsua2 调用通过 `run_in_pjsip_thread`。
- **T-M1-3** 实现 `SipEndpoint.stop()`：先 `libStopWorkerThreads` 再 `libDestroy`，幂等。
- **T-M1-4** 实现 `SipEndpoint.run_in_pjsip_thread()`：基于单线程 executor 调度，捕获 `pjsua2.Error` 转为 `RuntimeError`。
- **T-M1-5** 实现 `get_instance()` 单例 + `asyncio.Lock` 防止并发初始化。
- **T-M1-6** 实现 mock 模式：`import pjsua2` 失败时 `mock_mode=True`，所有方法返回合成结果。
- **T-M1-7** 编写单元测试 `tests/protocol/sip/test_sip_endpoint.py`：覆盖 mock 模式 start/stop/run_in_pjsip_thread、并发 get_instance、双 start 幂等、stop 未 start 不报错。
- **T-M1-8** 修改 `app/protocol/sip/sip_user_agent.py`：删除类级 `_ep`、`_ep_lock`、`_pj_executor`、`start()`、`destroy_endpoint()`，改为持有 `SipEndpoint` 实例引用。

### 【对应 Prompt】

**Prompt T-M1-1**（独立会话）：
> 任务：在 `/opt/AutoTestForIPPBX/app/protocol/sip/sip_endpoint.py` 创建新文件，定义 `EndpointConfig` dataclass 与 `SipEndpoint` 类骨架。要求：(1) `EndpointConfig` 字段按 ADR-003 M1 详细设计列出，所有字段有默认值；(2) `SipEndpoint` 类有 `mock_mode` 属性、`start/stop/run_in_pjsip_thread/get_instance` 方法签名（async，body 用 `raise NotImplementedError`）；(3) 类级 `_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pjsip-worker")`；(4) 顶部 docstring 引用 ADR-003。不写实现，只写骨架 + 类型注解。完成后跑 `python3 -c "import ast; ast.parse(open('app/protocol/sip/sip_endpoint.py').read())"` 验证语法。

**Prompt T-M1-2**：
> 任务：实现 `app/protocol/sip/sip_endpoint.py` 中 `SipEndpoint.start()` 方法。读取 ADR-003 M1 详细设计与现有 `app/protocol/sip/sip_user_agent.py:175-227` 的 `start()` 实现作为参考。要求：(1) 按 PJSIP 2.17 顺序 `libCreate → libInit(ep_cfg) → transportCreate(UDP) → 若 tls_port 则 transportCreate(TLS) → libStart → audDevManager().setNullDev()`；(2) 所有 pjsua2 调用通过 `self.run_in_pjsip_thread`；(3) `ep_cfg.mediaConfig.hasVideo = config.has_video`（显式赋值，OCR blocker #1）；(4) mock 模式下跳过所有 pjsua2 调用，仅记录状态；(5) 重复 start() 应幂等返回；(6) 失败时进入 ERROR 状态并抛 RuntimeError。完成后写一个 mock 模式单元测试验证不调用任何 pjsua2 API。

**Prompt T-M1-3**：
> 任务：实现 `SipEndpoint.stop()`。参考 `app/protocol/sip/sip_user_agent.py:234-250` 的 `destroy_endpoint()`。要求：(1) 状态非 RUNNING 时直接返回（幂等）；(2) RUNNING 时依次 `libStopWorkerThreads` → `libDestroy`，每步通过 `run_in_pjsip_thread`；(3) 异常时记录日志但不抛出（关闭路径必须完成）；(4) 最终将单例状态置为 STOPPED，清空类级 `_instance`；(5) mock 模式仅更新状态。完成后补充单元测试覆盖：未 start 直接 stop、start 后 stop、重复 stop、stop 中抛异常仍能完成状态转换。

**Prompt T-M1-4**：
> 任务：实现 `SipEndpoint.run_in_pjsip_thread(fn, *args, **kwargs)`。要求：(1) 通过 `asyncio.get_event_loop().run_in_executor(self._executor, functools.partial(fn, *args, **kwargs))`；(2) 捕获 `pjsua2.Error` 转为 `RuntimeError`，保留原异常 message；(3) mock 模式下使用默认 executor（`run_in_executor(None, ...)`）以避免依赖 pjsua2；(4) 提供 `run_in_pjsip_thread_coro(coro)` 变体支持传入协程（内部 `asyncio.run_coroutine_threadsafe`）。完成后写测试验证：传入同步函数返回结果；传入抛异常函数转换为 RuntimeError；mock 模式与真实模式行为路径都覆盖。

**Prompt T-M1-5**：
> 任务：实现 `SipEndpoint.get_instance()` 类方法。参考现有 `sip_user_agent.py:178-180` 的 `_ep_lock` 用法。要求：(1) 类级 `_instance: SipEndpoint | None` + `_instance_lock: asyncio.Lock`；(2) 首次调用创建实例并 `await start(config)`；(3) 后续调用返回同一实例；(4) 并发调用必须串行化（用 `async with cls._instance_lock`）；(5) 如果实例处于 STOPPED/ERROR 状态，重新创建。完成后写并发测试：用 `asyncio.gather` 同时调 10 次 `get_instance`，断言只创建 1 个实例。

**Prompt T-M1-6**：
> 任务：实现 mock 模式开关。要求：(1) 模块顶部 `try: import pjsua2; _HAS_PJSUA2 = True except ImportError: _HAS_PJSUA2 = False`；(2) `SipEndpoint.__init__` 中 `self._mock_mode = not _HAS_PJSUA2`；(3) 所有 pjsua2 调用前 `if self._mock_mode: return <合成值>`；(4) mock 模式下 `start/stop` 仅切换状态；(5) `mock_mode` 只读属性。完成后写测试：mock 模式下 `start()` 不抛异常、`run_in_pjsip_thread(lambda: 1/0)` 仍抛 ZeroDivisionError（不依赖 pjsua2）。

**Prompt T-M1-7**：
> 任务：创建 `tests/protocol/sip/test_sip_endpoint.py`。覆盖：(1) `EndpointConfig` 默认值与自定义值；(2) mock 模式 start/stop/run_in_pjsip_thread；(3) `get_instance` 单例 + 并发安全；(4) 双 start 幂等；(5) 未 start 直接 stop 不报错；(6) stop 后再次 get_instance 能重新创建。所有测试在 mock 模式下可跑（不依赖 pjsua2）。用 pytest-asyncio。

**Prompt T-M1-8**：
> 任务：重构 `app/protocol/sip/sip_user_agent.py`。删除：类级 `_ep`、`_ep_lock`、`_pj_executor`、`start()` 方法、`destroy_endpoint()` 类方法。改为在 `__init__` 中 `self._endpoint = await SipEndpoint.get_instance()`。所有原 `loop.run_in_executor(SipUserAgent._pj_executor, ...)` 调用替换为 `await self._endpoint.run_in_pjsip_thread(...)`。保留 `SipUserAgent` 公共 API 签名不变。完成后跑 `tests/protocol/sip/test_sip_user_agent.py`，所有现有测试应仍通过（如有失败，仅修复导入与调用方式，不修改测试断言）。

---

## M2 — Account 管理

### 【功能描述】

封装 pjsua2 `Account` 子类，负责 SIP 注册/注销/认证/注册态机。每个 `SipAccount` 对应一个 IPPBX 终端身份。注册状态变化通过 M7 `SipEventBridge` 发布到 Redis。

### 【详细设计】

**对外接口**

```
class SipAccount:
    def __init__(self, ua_id: str, config: AccountConfig, endpoint: SipEndpoint)
    async def register(self) -> None
    async def unregister(self) -> None
    @property
    def is_registered(self) -> bool
    @property
    def state(self) -> AccountState  # UNREGISTERED, REGISTERING, REGISTERED, FAILED, EXPIRED
    def on_state_change(self, callback: Callable[[AccountState, dict], None]) -> None
```

**数据结构**

```
@dataclass
class AccountConfig:
    ua_id: str
    registrar: str            # host[:port]
    username: str
    password: str             # 必填，OCR blocker #2
    display_name: str = ""
    local_port: int = 0
    use_tls: bool = False
    expires_seconds: int = 60
    refresh_before_seconds: int = 10
```

```
class AccountState(str, Enum):
    UNREGISTERED = "unregistered"
    REGISTERING = "registering"
    REGISTERED = "registered"
    FAILED = "failed"
    EXPIRED = "expired"
```

**状态机**

```
UNREGISTERED ──register()──► REGISTERING ──onRegState(200)──► REGISTERED
                                  │                              │
                                  ├──onRegState(4xx/5xx/6xx)──► FAILED
                                  └──onRegState(timeout)──────► FAILED
                                                                 │
                              unregister()                        │
                  ◄──────────────────────────────────────────────┘
                  ▼
              UNREGISTERED
```

**pjsua2 子类化**

- `_PjsipAccount(pjsua2.Account)` 持有 `SipAccount` 弱引用，`onRegState` 转发到 `SipAccount._handle_reg_state`。
- mock 模式下不创建 `_PjsipAccount`，`register()` 直接合成 `AccountState.REGISTERED` 并触发回调。

**依赖关系**

- 依赖 M1 `SipEndpoint`（用于 `run_in_pjsip_thread`）
- 被 M3 `SipCall`、M4 `SipSupplementary`、M8 `SipUaRegistry` 使用
- 输出事件给 M7 `SipEventBridge`（通过 callback）

### 【TODO List】

- **T-M2-1** 创建 `app/protocol/sip/sip_account.py`：`AccountConfig`、`AccountState`、`SipAccount` 骨架。
- **T-M2-2** 实现 `_PjsipAccount(pjsua2.Account)` 子类，转发 `onRegState` 回调。
- **T-M2-3** 实现 `SipAccount.register()`：构造 `AccountConfig`，通过 `endpoint.run_in_pjsip_thread` 调用 `account.create(acc_cfg)`，状态转为 REGISTERING。
- **T-M2-4** 实现 `SipAccount.unregister()`：通过 `endpoint.run_in_pjsip_thread` 调用 `account.shutdown()`，状态转为 UNREGISTERED。
- **T-M2-5** 实现 `_handle_reg_state(prm)`：按 `prm.code` 转换状态（200→REGISTERED，4xx/5xx/6xx→FAILED），触发回调。回调通过 `loop.call_soon_threadsafe` 桥接到 asyncio。
- **T-M2-6** 实现 mock 模式：`register()` 直接 `state = REGISTERED` 并异步触发回调；`unregister()` 对称处理。
- **T-M2-7** 单元测试 `tests/protocol/sip/test_sip_account.py`：覆盖 mock 模式注册成功/失败/注销、状态机转换、回调触发、并发 register 安全。
- **T-M2-8** 修改 `sip_user_agent.py`：`SipUserAgent.register/unregister` 委托给 `self._account: SipAccount`。

### 【对应 Prompt】

**Prompt T-M2-1**：
> 任务：创建 `app/protocol/sip/sip_account.py`。定义 `AccountConfig`（字段见 ADR-003 M2 详细设计，`password` 必填）、`AccountState` 枚举、`SipAccount` 类骨架（async 方法 `register/unregister`、属性 `is_registered/state`、`on_state_change` 回调注册）。骨架 body 用 `raise NotImplementedError`。顶部 docstring 引用 ADR-003 与 F014。验证语法。

**Prompt T-M2-2**：
> 任务：在 `sip_account.py` 内部定义 `_PjsipAccount(pjsua2.Account)` 子类。要求：(1) `__init__(self, owner: "SipAccount")` 调用 `super().__init__()`；(2) `onRegState(self, prm)` 调用 `self._owner._handle_reg_state(prm)`；(3) 整个类定义在 `try: import pjsua2 except ImportError: _PjsipAccount = None` 保护下；(4) mock 模式下该类不存在。完成后写测试验证 mock 模式不报错。

**Prompt T-M2-3**：
> 任务：实现 `SipAccount.register()`。参考 `sip_user_agent.py:252-282` 现有 `register()`。要求：(1) 校验 `config.password` 非空，否则 `ValueError`（OCR blocker #2）；(2) 校验 `config.registrar` 非空；(3) mock 模式下设置 `state=REGISTERING` → 立即 `state=REGISTERED` 并触发回调，返回；(4) 真实模式：构造 `pjsua2.AccountConfig`，设置 `idUri`、`regConfig.registrarUri`、`regConfig.timeoutSec`、`sipConfig.authCreds`，通过 `await endpoint.run_in_pjsip_thread(self._pjsua_account.create, acc_cfg)`；(5) 状态转为 REGISTERING，等回调更新为 REGISTERED/FAILED；(6) 重复 register() 在已注册状态下幂等返回。完成后写 mock 模式测试。

**Prompt T-M2-4**：
> 任务：实现 `SipAccount.unregister()`。要求：(1) 状态非 REGISTERED 时直接返回；(2) mock 模式下直接转 UNREGISTERED 并触发回调；(3) 真实模式通过 `endpoint.run_in_pjsip_thread(self._pjsua_account.shutdown)`；(4) 异常时记录日志但最终状态必须转 UNREGISTERED；(5) 触发回调。完成后写测试。

**Prompt T-M2-5**：
> 任务：实现 `SipAccount._handle_reg_state(prm)`。参考 `sip_user_agent.py:114-132`。要求：(1) `prm.code == 200` → `state = REGISTERED`；4xx/5xx/6xx → `FAILED`；超时 → `FAILED`；(2) 通过 `loop.call_soon_threadsafe` 把回调调度到 asyncio 线程；(3) 回调 payload 包含 `ua_id`、`code`、`reason`、`state`；(4) `asyncio.get_event_loop()` 失败时直接同步触发回调。完成后写测试模拟 `prm` 对象验证状态转换。

**Prompt T-M2-6**：
> 任务：完善 mock 模式分支。要求：(1) `register()` 用 `asyncio.get_event_loop().call_soon` 模拟异步回调；(2) `unregister()` 同上；(3) mock 模式下 `is_registered` 跟随 `state`；(4) `_PjsipAccount` 不被实例化。完成后写测试：mock 模式 register 触发回调且 `is_registered == True`。

**Prompt T-M2-7**：
> 任务：创建 `tests/protocol/sip/test_sip_account.py`。覆盖：(1) `AccountConfig` 必填字段缺失抛 ValueError；(2) mock 模式 register/unregister 状态转换；(3) 回调被触发且 payload 正确；(4) 重复 register 幂等；(5) 未注册直接 unregister 不报错；(6) 并发 register 串行化。所有测试在 mock 模式下跑。

**Prompt T-M2-8**：
> 任务：重构 `sip_user_agent.py` 的 `register/unregister`。删除现有实现，改为 `self._account = SipAccount(ua_id, account_config, endpoint); await self._account.register()`。`is_registered` 属性委托 `self._account.is_registered`。保留 `unregister()` 公共签名。完成后跑 `tests/protocol/sip/test_sip_user_agent.py`，所有测试应通过。

---

## M3 — Call 控制

### 【功能描述】

封装 pjsua2 `Call` 子类，提供呼出、接听、挂断、保持、取消保持、盲转、咨询转、重协商。每个 `SipCall` 对应一个活跃呼叫对话。状态变化通过 M7 发布。

### 【详细设计】

**对外接口**

```
class SipCall:
    def __init__(self, ua_id: str, call_id: str, endpoint: SipEndpoint, account: SipAccount)
    async def make_call(self, to_uri: str) -> str  # returns call_id
    async def answer(self, code: int = 200) -> None
    async def hangup(self, code: int = 200, reason: str = "") -> None
    async def hold(self) -> None
    async def unhold(self) -> None
    async def transfer(self, target: str) -> None   # 盲转
    async def attended_transfer(self, other_call: "SipCall") -> None  # 咨询转
    async def reinvite(self, sdp: str | None = None) -> None
    @property
    def state(self) -> CallState
    @property
    def duration(self) -> float
    def on_state_change(self, callback: Callable[[CallState, dict], None]) -> None
```

**数据结构**

```
@dataclass
class CallConfig:
    call_id: str
    from_ua: str
    to_uri: str
    max_duration_seconds: int = 0  # 0 = 不限制
    media_config: "MediaConfig | None" = None  # 来自 M6
```

```
class CallState(str, Enum):
    NULL = "null"
    CALLING = "calling"
    INCOMING = "incoming"
    EARLY = "early"
    CONNECTING = "connecting"
    CONFIRMED = "confirmed"
    DISCONNECTED = "disconnected"
    HOLD = "hold"
    ERROR = "error"
```

**状态机（基于 PJSIP `pjsip_inv_state`）**

```
NULL ──make_call()──► CALLING ──180──► EARLY ──200+ACK──► CONFIRMED ──BYE──► DISCONNECTED
        │                │                                  │
        └──onIncomingCall── INCOMING ──answer()──► CONNECTING ──► CONFIRMED
                                            │
                                            └──180──► EARLY

CONFIRMED ──hold()──► HOLD ──unhold()──► CONFIRMED
CONFIRMED ──transfer()──► DISCONNECTED (本_call)
```

**pjsua2 子类化**

- `_PjsipCall(pjsua2.Call)` 持有 `SipCall` 弱引用，`onCallState`、`onCallMediaState`、`onCallTransferStatus`、`onCallReplaceRequest` 转发。

**依赖关系**

- 依赖 M1 `SipEndpoint`、M2 `SipAccount`
- 被 M4 `SipSupplementary`、M5 `SipDtmf`、M6 `SipMedia` 使用
- 依赖 M6 获取 `MediaConfig`（可选）

### 【TODO List】

- **T-M3-1** 创建 `app/protocol/sip/sip_call.py`：`CallConfig`、`CallState`、`SipCall` 骨架。
- **T-M3-2** 实现 `_PjsipCall(pjsua2.Call)` 子类，转发 `onCallState/onCallMediaState/onCallTransferStatus` 回调。
- **T-M3-3** 实现 `SipCall.make_call(to_uri)`：通过 `endpoint.run_in_pjsip_thread(account.pjsua_account.makeCall, to_uri, CallOpParam())`。
- **T-M3-4** 实现 `SipCall.answer(code=200)` / `hangup(code=200, reason="")`。
- **T-M3-5** 实现 `SipCall.hold()` / `unhold()`：通过 `setHold` / `reinvite`。
- **T-M3-6** 实现 `SipCall.transfer(target)` 盲转 + `attended_transfer(other_call)` 咨询转（`xferReplaces`）。
- **T-M3-7** 实现 `SipCall.reinvite(sdp=None)` 用于媒体重协商。
- **T-M3-8** 实现 `_handle_call_state(prm)` / `_handle_media_state(prm)`：状态转换 + 回调桥接到 asyncio。
- **T-M3-9** 实现 mock 模式：所有动作合成 `CallState` 转换 + 触发回调，不创建 `_PjsipCall`。
- **T-M3-10** 单元测试 `tests/protocol/sip/test_sip_call.py`：mock 模式覆盖完整生命周期（make→early→confirmed→hold→unhold→transfer→disconnect）、状态机转换、回调触发、异常路径。
- **T-M3-11** 重构 `sip_user_agent.py`：`make_call/hangup/answer/hold/unhold/transfer` 委托给 `self._call: SipCall | None`。

### 【对应 Prompt】

**Prompt T-M3-1**：
> 任务：创建 `app/protocol/sip/sip_call.py`。定义 `CallConfig`、`CallState`（NULL/CALLING/INCOMING/EARLY/CONNECTING/CONFIRMED/DISCONNECTED/HOLD/ERROR）、`SipCall` 骨架（接口见 ADR-003 M3 详细设计）。骨架 body `raise NotImplementedError`。验证语法。

**Prompt T-M3-2**：
> 任务：在 `sip_call.py` 定义 `_PjsipCall(pjsua2.Call)` 子类。要求：(1) `__init__(self, owner: "SipCall", account, call_id=-1)` 调用 `super().__init__(account, call_id)`；(2) 转发 `onCallState/onCallMediaState/onCallTransferStatus/onCallReplaceRequest` 到 `self._owner._handle_*`；(3) `try/except ImportError` 保护；(4) mock 模式下类不存在。完成后写测试验证 mock 模式下 import 不报错。

**Prompt T-M3-3**：
> 任务：实现 `SipCall.make_call(to_uri)`。参考 `sip_user_agent.py:296-340`。要求：(1) 校验 `account.is_registered`，未注册抛 `RuntimeError`；(2) 校验 `to_uri` 非空；(3) mock 模式：生成 `uuid.uuid4().hex[:8]` 作为 call_id，状态 NULL→CALLING，触发回调，返回 call_id；(4) 真实模式：创建 `_PjsipCall`，通过 `await endpoint.run_in_pjsip_thread(call.makeCall, to_uri, CallOpParam())`，状态转 CALLING，等回调更新；(5) 异常时状态转 ERROR 并抛 RuntimeError。完成后写 mock 模式测试。

**Prompt T-M3-4**：
> 任务：实现 `SipCall.answer(code=200)` 与 `hangup(code=200, reason="")`。参考 `sip_user_agent.py:342-374`。要求：(1) `answer` 仅在 INCOMING/EARLY 状态有效，否则记 warning 并返回；(2) `hangup` 任何状态都可调用，已 DISCONNECTED 时幂等返回；(3) mock 模式触发回调 `state=CONFIRMED` 或 `state=DISCONNECTED`；(4) 真实模式通过 `endpoint.run_in_pjsip_thread(call.answer/hangup, CallOpParam())`；(5) hangup 后清空内部 call 引用。完成后写测试。

**Prompt T-M3-5**：
> 任务：实现 `SipCall.hold()` / `unhold()`。参考 `sip_user_agent.py:395-426`。要求：(1) hold 仅在 CONFIRMED 状态有效；(2) unhold 仅在 HOLD 状态有效；(3) mock 模式触发回调 `state=HOLD` 或 `state=CONFIRMED`；(4) 真实模式 hold 用 `call.setHold(CallOpParam())`，unhold 用 `call.reinvite(CallOpParam())`；(5) 异常时状态保持不变，记 error 日志。完成后写测试。

**Prompt T-M3-6**：
> 任务：实现 `SipCall.transfer(target)` 盲转 + `attended_transfer(other_call)` 咨询转。参考 `sip_user_agent.py:428-443`。要求：(1) 盲转用 `call.xferBlind(target, CallOpParam())`；(2) 咨询转用 `call.xferReplaces(other_call.pjsip_call, CallOpParam())`；(3) 校验 `target` 非空、`other_call` 非 None；(4) mock 模式触发回调 `state=DISCONNECTED, target=target`；(5) 异常时状态保持，记 error。完成后写测试。

**Prompt T-M3-7**：
> 任务：实现 `SipCall.reinvite(sdp=None)`。要求：(1) 仅 CONFIRMED/HOLD 状态有效；(2) mock 模式触发 `state=CONFIRMED`；(3) 真实模式构造 `CallOpParam`，如果 `sdp` 提供则设置 `sdp` 字段，调用 `call.reinvite(prm)`；(4) 异常时状态保持。完成后写测试。

**Prompt T-M3-8**：
> 任务：实现 `SipCall._handle_call_state(prm)` 与 `_handle_media_state(prm)`。参考 `sip_user_agent.py:154-173`。要求：(1) `_handle_call_state` 从 `call.getInfo()` 读 `state`，映射 PJSIP inv_state 到 `CallState` 枚举（NULL/EARLY/CONNECTING/CONFIRMED/DISCONNECTED）；(2) `_handle_media_state` 不直接改状态，仅触发 `media_state_change` 回调（供 M6 监听）；(3) 通过 `loop.call_soon_threadsafe` 桥接；(4) DISCONNECTED 时清理 call 引用。完成后写测试模拟 `prm`/`call.getInfo()` 验证状态映射。

**Prompt T-M3-9**：
> 任务：完善 mock 模式所有分支。要求：(1) make_call/answer/hangup/hold/unhold/transfer/attended_transfer/reinvite 在 mock 模式下都给出合理状态转换与回调；(2) mock 模式下 `duration` 属性基于 `time.monotonic` 计算；(3) mock 模式下 `state` 必须经过完整生命周期（CALLING→EARLY→CONFIRMED→DISCONNECTED）；(4) 所有回调异步触发。完成后写 mock 模式完整生命周期测试。

**Prompt T-M3-10**：
> 任务：创建 `tests/protocol/sip/test_sip_call.py`。覆盖：(1) 完整生命周期 make→early→confirmed→hold→unhold→hangup→disconnected；(2) 转移盲转/咨询转；(3) 状态机非法转换被拒绝；(4) 回调触发顺序与 payload；(5) 并发 make_call 安全；(6) 异常路径（make_call 时 account 未注册）；(7) mock 模式所有分支。用 pytest-asyncio。

**Prompt T-M3-11**：
> 任务：重构 `sip_user_agent.py` 的 `make_call/hangup/answer/hold/unhold/transfer`。删除现有实现，改为委托给 `self._call: SipCall | None`。`call_id` 属性委托 `self._call.call_id`。完成后跑 `tests/protocol/sip/test_sip_user_agent.py`，所有现有测试应通过。

---

## M4 — 补充业务

### 【功能描述】

实现需求 F201–F209 的补充业务：来电显示/去电显示、呼叫等待、呼叫转接（已在 M3）、三方通话、多方会议、无条件前转/无应答前转/遇忙前转、免打扰。这些业务通过 SIP 功能码（DTMF 拨号）+ INVITE 重协商 + 呼叫替换实现。

### 【详细设计】

**对外接口**

```
class SipSupplementary:
    def __init__(self, ua_id: str, account: SipAccount, call: SipCall | None, dtmf: SipDtmf)
    async def register_forward_unconditional(self, target: str) -> bool   # *57*DN#
    async def cancel_forward_unconditional(self) -> bool                   # #57#
    async def register_forward_no_answer(self, target: str, timeout: int = 15) -> bool  # *41*DN#
    async def cancel_forward_no_answer(self) -> bool                       # #41#
    async def register_forward_busy(self, target: str) -> bool              # *40*DN#
    async def cancel_forward_busy(self) -> bool                            # #40#
    async def enable_call_waiting(self) -> bool                            # *58#
    async def disable_call_waiting(self) -> bool                           # #58#
    async def enable_dnd(self) -> bool                                     # *56#
    async def disable_dnd(self) -> bool                                    # #56#
    async def start_three_party(self, third_call: SipCall) -> bool          # 按 3 键
    async def start_conference(self) -> bool                               # *6 召集会议
    async def leave_conference(self) -> bool
```

**功能码映射表**（F206–F209 + F202 + F205）

| 业务 | 登记 | 撤销 |
|------|------|------|
| 无条件前转 | `*57*DN#` | `#57#` |
| 无应答前转 | `*41*DN#` | `#41#` |
| 遇忙前转 | `*40*DN#` | `#40#` |
| 呼叫等待 | `*58#` | `#58#` |
| 免打扰 | `*56#` | `#56#` |
| 召集会议 | `*6`（通话中） | — |

**三方通话流程**（F204）

```
A↔B 通话中
  → A 拍叉（hook flash，对应 hold B）
  → A 拨 C 号码
  → A↔C 通话建立
  → A 按 3 键（DTMF "3"）→ 触发三方通话
  → A、B、C 三方混音
  → A 按 2 键切换 B/C，按 1 键终止与 C 通话
```

**多方会议流程**（F205）

```
A↔B 通话中
  → A 按 *6 → 把 B 拉入会议室
  → A 挂断，发起新呼叫 C
  → A↔C 通话中
  → A 按 *6 → 把 C 拉入同一会议室
  → A 可重复召集更多成员
```

**依赖关系**

- 依赖 M2 `SipAccount`、M3 `SipCall`、M5 `SipDtmf`
- 三方/会议依赖 pjsua2 `AudDevManager` 混音或服务器侧会议桥（取决于 IPPBX 实现）

### 【TODO List】

- **T-M4-1** 创建 `app/protocol/sip/sip_supplementary.py`：`SipSupplementary` 骨架 + 功能码常量表。
- **T-M4-2** 实现三类前转登记/撤销（通过 DTMF 拨号 `*57*DN#` 等）。
- **T-M4-3** 实现呼叫等待登记/撤销（`*58#` / `#58#`）。
- **T-M4-4** 实现免打扰登记/撤销（`*56#` / `#56#`）。
- **T-M4-5** 实现三方通话 `start_three_party(third_call)`：hold 当前 call → make_call 第三方 → 按 DTMF "3"。
- **T-M4-6** 实现会议召集 `start_conference()` / `leave_conference()`：通过 `*6` DTMF + 会议室逻辑。
- **T-M4-7** 实现 mock 模式：所有动作返回 `True` 并触发合成事件。
- **T-M4-8** 单元测试 `tests/protocol/sip/test_sip_supplementary.py`：覆盖每个功能码拨号序列、状态机、mock 模式。
- **T-M4-9** 在 `SipManager._dispatch` 注册新 method：`register_forward`、`cancel_forward`、`enable_call_waiting`、`enable_dnd`、`start_three_party`、`start_conference`。

### 【对应 Prompt】

**Prompt T-M4-1**：
> 任务：创建 `app/protocol/sip/sip_supplementary.py`。定义功能码常量表（按 ADR-003 M4 详细设计的映射表），定义 `SipSupplementary` 类骨架（接口见 ADR-003 M3 详细设计）。所有方法 body `raise NotImplementedError`。验证语法。

**Prompt T-M4-2**：
> 任务：实现三类前转登记/撤销：`register_forward_unconditional(target)` / `cancel_forward_unconditional()` / `register_forward_no_answer(target, timeout)` / `cancel_forward_no_answer()` / `register_forward_busy(target)` / `cancel_forward_busy()`。要求：(1) 内部通过 `self._dtmf.send(f"*57*{target}#")` 等拨号；(2) 校验 `target` 非空且为合法号码（数字+`*#+`）；(3) mock 模式返回 `True`；(4) 真实模式等待 200 OK 响应（通过监听 call_state 事件）；(5) 失败返回 `False` 并记 error。完成后写测试。

**Prompt T-M4-3**：
> 任务：实现 `enable_call_waiting()` / `disable_call_waiting()`。要求：(1) 通过 `dtmf.send("*58#")` / `dtmf.send("#58#")`；(2) mock 模式返回 `True`；(3) 真实模式等待响应；(4) 内部维护 `_call_waiting_enabled` 状态。完成后写测试。

**Prompt T-M4-4**：
> 任务：实现 `enable_dnd()` / `disable_dnd()`。要求：(1) 通过 `dtmf.send("*56#")` / `dtmf.send("#56#")`；(2) mock 模式返回 `True`；(3) 内部维护 `_dnd_enabled` 状态。完成后写测试。

**Prompt T-M4-5**：
> 任务：实现 `start_three_party(third_call)`。按 ADR-003 M4 三方通话流程。要求：(1) 当前 call 必须 CONFIRMED；(2) `await self._call.hold()` 暂停 B；(3) `await account.make_call(C)` 呼叫第三方；(4) `await dtmf.send("3")` 触发三方；(5) 内部记录 `_three_party_calls: list[SipCall]`；(6) mock 模式触发 `three_party_started` 事件。完成后写 mock 模式测试覆盖完整流程。

**Prompt T-M4-6**：
> 任务：实现 `start_conference()` / `leave_conference()`。按 ADR-003 M4 多方会议流程。要求：(1) `start_conference` 通过 `dtmf.send("*6")` 把当前 call 拉入会议；(2) `leave_conference` 通过挂断当前 call 实现；(3) 内部维护 `_conference_members: list[str]`；(4) mock 模式触发 `conference_started/conference_left` 事件。完成后写测试。

**Prompt T-M4-7**：
> 任务：完善 mock 模式。要求：(1) 所有方法返回 `True` 并触发合成事件到 `on_supplementary_event` 回调；(2) 状态字段（`_call_waiting_enabled` 等）正确切换；(3) 不依赖 pjsua2 或真实网络。完成后跑所有 M4 测试。

**Prompt T-M4-8**：
> 任务：创建 `tests/protocol/sip/test_sip_supplementary.py`。覆盖：(1) 每个功能码 DTMF 序列正确（mock DTMF 并断言发送的 digits）；(2) 前转登记/撤销状态；(3) 呼叫等待/免打扰状态切换；(4) 三方通话完整流程；(5) 会议召集/离开；(6) 非法状态调用被拒绝（如未通话时 start_three_party）。用 pytest-asyncio + mock。

**Prompt T-M4-9**：
> 任务：在 `app/protocol/sip/sip_manager.py` 的 `_dispatch` 注册新 method：`register_forward`、`cancel_forward`、`enable_call_waiting`、`disable_call_waiting`、`enable_dnd`、`disable_dnd`、`start_three_party`、`start_conference`、`leave_conference`。每个 handler 接收 `ua_id` + 业务参数，从 `self.uas[ua_id]` 取 `SipUserAgent`，调用其 `supplementary` 子对象。完成后写 IPC 集成测试（mock 模式）：通过 `SipClient` 调每个新 method，断言响应。

---

## M5 — DTMF

### 【功能描述】

实现 F016 要求的三种 DTMF 发送模式：RFC2833（RTP 电话事件）、SIP INFO、带内音。默认 RFC2833，可在 `CallConfig` 中指定。统一对外接口，对 M3/M4 透明。

### 【详细设计】

**对外接口**

```
class SipDtmf:
    def __init__(self, call: SipCall, endpoint: SipEndpoint, mode: DtmfMode = DtmfMode.RFC2833)
    async def send(self, digits: str, duration_ms: int = 200) -> None
    @property
    def mode(self) -> DtmfMode
```

```
class DtmfMode(str, Enum):
    RFC2833 = "rfc2833"
    SIP_INFO = "sip_info"
    INBAND = "inband"
```

**实现路径**

- **RFC2833**：`call.sendDtmf(CallSendDtmfParam(digits, method=RFC2833))` 通过 `endpoint.run_in_pjsip_thread`。
- **SIP INFO**：构造 `INFO` 消息 body `Signal=<digit>\r\nDuration=<ms>`，`Content-Type: application/dtmf-relay`，通过 `call.sendRequest`。
- **INBAND**：生成 PCM 音频样本写入媒体端口（需要 M6 媒体引擎配合）。

**依赖关系**

- 依赖 M1 `SipEndpoint`、M3 `SipCall`
- 被 M4 `SipSupplementary` 使用

### 【TODO List】

- **T-M5-1** 创建 `app/protocol/sip/sip_dtmf.py`：`DtmfMode` 枚举、`SipDtmf` 骨架。
- **T-M5-2** 实现 RFC2833 模式 `send(digits)`。
- **T-M5-3** 实现 SIP INFO 模式 `send(digits)`。
- **T-M5-4** 实现 INBAND 模式 `send(digits)`（依赖 M6，可先 stub）。
- **T-M5-5** 实现 mock 模式：发送的 digits 记录在 `sent_digits` 列表，触发 `dtmf_sent` 事件。
- **T-M5-6** 单元测试 `tests/protocol/sip/test_sip_dtmf.py`：三种模式发送、`digits` 仅包含合法字符（0-9, *, #, A-D）、mock 模式记录。
- **T-M5-7** 修改 `sip_user_agent.py`：`send_dtmf` 委托给 `self._dtmf: SipDtmf`，增加 `dtmf_mode` 参数。
- **T-M5-8** 修改 `SipManager` IPC：`send_dtmf` 方法增加 `mode` 字段（可选，默认 RFC2833）。

### 【对应 Prompt】

**Prompt T-M5-1**：
> 任务：创建 `app/protocol/sip/sip_dtmf.py`。定义 `DtmfMode` 枚举（RFC2833/SIP_INFO/INBAND）、`SipDtmf` 类骨架（接口见 ADR-003 M5 详细设计）。body `raise NotImplementedError`。验证语法。

**Prompt T-M5-2**：
> 任务：实现 RFC2833 模式 `send(digits, duration_ms=200)`。要求：(1) 校验 `digits` 仅含 `0-9*#A-D`；(2) 真实模式通过 `endpoint.run_in_pjsip_thread(call.pjsip_call.sendDtmf, CallSendDtmfParam)`；(3) `CallSendDtmfParam` 设置 `digits`、`duration_ms`、`method=pjsua2.DTMF_METHOD_RFC2833`；(4) 异常时记 error 并抛 RuntimeError。完成后写 mock 模式测试。

**Prompt T-M5-3**：
> 任务：实现 SIP INFO 模式。要求：(1) 对每个 digit 构造 `application/dtmf-relay` body；(2) 通过 `endpoint.run_in_pgsip_thread(call.pjsip_call.sendRequest, "INFO", body)`；(3) 异常处理同上。完成后写测试。

**Prompt T-M5-4**：
> 任务：实现 INBAND 模式骨架。要求：(1) 检测 M6 `SipMedia` 是否可用，不可用则抛 `RuntimeError("INBAND DTMF requires SipMedia")`；(2) 可用时调用 `media.play_dtmf_tone(digit, duration_ms)`；(3) 本任务只写 stub，M6 完成后再补实现。完成后写测试验证不可用时抛 RuntimeError。

**Prompt T-M5-5**：
> 任务：实现 mock 模式。要求：(1) `send(digits)` 把 digits 追加到 `self.sent_digits: list[str]`；(2) 触发 `on_dtmf_sent` 回调 payload `{ua_id, call_id, digits, mode}`；(3) 不依赖 pjsua2。完成后写测试。

**Prompt T-M5-6**：
> 任务：创建 `tests/protocol/sip/test_sip_dtmf.py`。覆盖：(1) 三种模式 send 调用正确路径；(2) 非法 digits（含字母 XYZ）抛 ValueError；(3) mock 模式 `sent_digits` 累积；(4) `mode` 属性只读；(5) empty digits 不发送且不报错。用 pytest-asyncio。

**Prompt T-M5-7**：
> 任务：重构 `sip_user_agent.py` 的 `send_dtmf`。改为委托 `self._dtmf: SipDtmf`，构造时传入 `dtmf_mode` 参数。保留原 `send_dtmf(digits)` 公共签名（默认 RFC2833）。完成后跑 `tests/protocol/sip/test_sip_user_agent.py`。

**Prompt T-M5-8**：
> 任务：修改 `SipManager` IPC `send_dtmf` handler。在 params 增加 `mode` 字段（可选，默认 `"rfc2833"`），传给 `SipUserAgent.send_dtmf(digits, mode=...)`。同时更新 `SipClient.send_dtmf` 签名增加 `mode` 参数。完成后写 IPC 集成测试覆盖三种 mode。

---

## M6 — 媒体引擎

### 【功能描述】

实现 F015 的 RTP 媒体收发与媒体可用性检测、F105 视频通话、F106 T.38 传真。提供媒体统计（收发字节数、丢包率、抖动）给 F017 状态监控。

### 【详细设计】

**对外接口**

```
class SipMedia:
    def __init__(self, call: SipCall, endpoint: SipEndpoint)
    async def get_stats(self) -> MediaStats
    async def check_availability(self) -> bool   # 检测 RTP 是否正常收发
    async def play_audio_file(self, path: str) -> None
    async def play_dtmf_tone(self, digit: str, duration_ms: int = 200) -> None  # 给 M5 INBAND 用
    async def start_video(self) -> None
    async def stop_video(self) -> None
    async def send_t38(self, data: bytes) -> bool
```

**数据结构**

```
@dataclass
class MediaStats:
    audio_rx_bytes: int
    audio_tx_bytes: int
    audio_rx_packets: int
    audio_tx_packets: int
    audio_loss_rate: float       # 0.0 ~ 1.0
    audio_jitter_ms: float
    audio_rx_ptime: int
    video_rx_bytes: int = 0
    video_tx_bytes: int = 0
    video_loss_rate: float = 0.0
    media_active: bool           # RTP 是否正常收发
```

**依赖关系**

- 依赖 M1 `SipEndpoint`（`audDevManager`、`Endpoint.mediaConfig`）
- 依赖 M3 `SipCall`（`call.getMediaStreamInfo`）
- 被 M5 `SipDtmf` INBAND 模式使用

### 【TODO List】

- **T-M6-1** 创建 `app/protocol/sip/sip_media.py`：`MediaStats`、`SipMedia` 骨架。
- **T-M6-2** 实现 `get_stats()`：通过 `endpoint.run_in_pjsip_thread(call.getInfo().mediaStatList)`。
- **T-M6-3** 实现 `check_availability()`：基于 stats 判断 RTP 是否在最近 N 秒内有收发。
- **T-M6-4** 实现 `play_audio_file(path)`：通过 `AudioMedia.playWav` 或等效 API。
- **T-M6-5** 实现 `play_dtmf_tone(digit, duration_ms)`：生成 PCM 样本写入 tone generator。
- **T-M6-6** 实现 `start_video()` / `stop_video()`：通过 `call.getVideoMedia` + `VideoWindow`。
- **T-M6-7** 实现 `send_t38(data)`：通过 pjsua2 T.38 API（`Call.sendUdpMedia` 或专用传真 API）。
- **T-M6-8** 实现 mock 模式：`get_stats` 返回合成数据，`check_availability` 返回 `True`。
- **T-M6-9** 单元测试 `tests/protocol/sip/test_sip_media.py`。

### 【对应 Prompt】

**Prompt T-M6-1**：
> 任务：创建 `app/protocol/sip/sip_media.py`。定义 `MediaStats` dataclass（字段见 ADR-003 M6 详细设计）与 `SipMedia` 骨架。body `raise NotImplementedError`。验证语法。

**Prompt T-M6-2**：
> 任务：实现 `SipMedia.get_stats()`。要求：(1) 真实模式通过 `endpoint.run_in_pjsip_thread(self._call.pjsip_call.getInfo)`，从 `info.mediaStatList` 提取 audio/video 统计；(2) 字段映射到 `MediaStats`；(3) mock 模式返回合成 `MediaStats(audio_rx_bytes=1024, ...)`；(4) 异常时返回 `MediaStats(... media_active=False)`。完成后写测试。

**Prompt T-M6-3**：
> 任务：实现 `SipMedia.check_availability()`。要求：(1) 调 `get_stats()`；(2) 判定 `audio_rx_packets > 0 and audio_tx_packets > 0 and audio_loss_rate < 0.3`；(3) mock 模式返回 `True`；(4) 失败时返回 `False` 不抛异常。完成后写测试。

**Prompt T-M6-4**：
> 任务：实现 `SipMedia.play_audio_file(path)`。要求：(1) 校验 `path` 存在且为 .wav；(2) 真实模式通过 `endpoint.run_in_pjsip_thread(aud_media.playWav, path)`；(3) mock 模式记日志返回；(4) 异常抛 RuntimeError。完成后写测试。

**Prompt T-M6-5**：
> 任务：实现 `SipMedia.play_dtmf_tone(digit, duration_ms=200)`。要求：(1) 校验 digit 合法；(2) 真实模式通过 pjsua2 tone generator 生成 PCM 写入媒体端口；(3) mock 模式记日志返回；(4) 异常抛 RuntimeError。完成后写测试。

**Prompt T-M6-6**：
> 任务：实现 `start_video()` / `stop_video()`。要求：(1) 真实模式：`start_video` 通过 `call.getVideoMedia` 启动视频窗口；`stop_video` 关闭；(2) mock 模式记日志返回；(3) 视频未启用时抛 RuntimeError。完成后写测试。

**Prompt T-M6-7**：
> 任务：实现 `send_t38(data)`。要求：(1) 真实模式通过 pjsua2 T.38 传真 API（具体 API 探测 pjsua2 文档）；2) mock 模式返回 `True`；(3) 数据超过 MTU 时分片。完成后写测试。如 pjsua2 不支持 T.38，标记为 `NotImplementedError` 并记录在 ADR 中。

**Prompt T-M6-8**：
> 任务：完善 mock 模式。要求：(1) `get_stats` 返回合理的合成数据（每次调用 audio_rx_packets 递增）；(2) `check_availability` 返回 `True`；(3) `play_audio_file/play_dtmf_tone/start_video/stop_video/send_t38` 记日志返回。完成后跑所有 M6 测试。

**Prompt T-M6-9**：
> 任务：创建 `tests/protocol/sip/test_sip_media.py`。覆盖：(1) mock 模式 get_stats 返回字段完整；(2) check_availability True；(3) play_audio_file 不存在的文件抛 RuntimeError；(4) play_dtmf_tone 非法 digit 抛 ValueError；(5) start_video/stop_video mock 模式正常；(6) send_t38 mock 模式返回 True。用 pytest-asyncio。

---

## M7 — 事件桥接

### 【功能描述】

把 PJSIP 回调（注册态、呼叫态、媒体态、DTMF）桥接到 asyncio 事件，再发布到 Redis PubSub channel `sip:events`。补全 `sip_manager.py:337-342` 的 TODO。

### 【详细设计】

**对外接口**

```
class SipEventBridge:
    def __init__(self, event_bus: RedisEventBus | None)
    async def start(self) -> None
    async def stop(self) -> None
    async def publish(self, event: SipEvent) -> None
    def subscribe(self, event_type: str, handler: Callable[[SipEvent], Awaitable[None]]) -> None
```

```
@dataclass
class SipEvent:
    type: str          # "sip:reg_state", "sip:call_state", "sip:media_state", "sip:dtmf"
    ua_id: str
    call_id: str | None = None
    timestamp: datetime
    payload: dict
```

**事件流**

```
PJSIP 回调线程 ─► SipAccount/SipCall._handle_* ─► loop.call_soon_threadsafe ─► SipEventBridge.publish
                                                                                       │
                                                                                       ├─► 本地订阅者（sync handlers）
                                                                                       └─► Redis PubSub channel "sip:events"
```

**依赖关系**

- 依赖 `app.events.event_bus.RedisEventBus`（已存在）
- 被 M2 `SipAccount`、M3 `SipCall`、M5 `SipDtmf`、M6 `SipMedia` 调用 publish
- 被 `SipManager` 持有，启动时 `start()`，停止时 `stop()`

### 【TODO List】

- **T-M7-1** 创建 `app/protocol/sip/sip_event_bridge.py`：`SipEvent` dataclass、`SipEventBridge` 骨架。
- **T-M7-2** 实现 `publish(event)`：本地订阅者调度 + Redis 发布（可选）。
- **T-M7-3** 实现 `subscribe(event_type, handler)` 与 `unsubscribe`。
- **T-M7-4** 实现 `start()` / `stop()`：连接 Redis（如果可用），失败时降级为仅本地分发。
- **T-M7-5** 实现 mock 模式：不连 Redis，仅本地分发。
- **T-M7-6** 单元测试 `tests/protocol/sip/test_sip_event_bridge.py`。
- **T-M7-7** 修改 `SipManager`：持有 `SipEventBridge` 实例，`_on_ua_event` 改为 `event_bridge.publish(...)`。
- **T-M7-8** 修改 `SipAccount/SipCall`：所有 `_handle_*` 通过 `event_bridge.publish` 而非直接回调。

### 【对应 Prompt】

**Prompt T-M7-1**：
> 任务：创建 `app/protocol/sip/sip_event_bridge.py`。定义 `SipEvent` dataclass（字段见 ADR-003 M7 详细设计）与 `SipEventBridge` 骨架。body `raise NotImplementedError`。验证语法。

**Prompt T-M7-2**：
> 任务：实现 `publish(event)`。要求：(1) 遍历 `self._subscribers[event.type]` 调用 handler，异常时记 error 不阻断；(2) 如果 `self._event_bus` 非 None，调 `await event_bus.publish("sip:events", asdict(event))`，异常时记 warning 不阻断；(3) 即使 Redis 不可用，本地订阅者仍被触发。完成后写测试：注册 subscriber、publish、断言 subscriber 收到。

**Prompt T-M7-3**：
> 任务：实现 `subscribe(event_type, handler)` 与 `unsubscribe(event_type, handler)`。要求：(1) `self._subscribers: dict[str, list[Callable]]`；(2) `event_type` 支持 `"sip:*"` 通配订阅所有事件；(3) 重复 subscribe 同一 handler 不重复添加；(4) unsubscribe 不存在的 handler 不报错。完成后写测试覆盖通配订阅。

**Prompt T-M7-4**：
> 任务：实现 `start()` / `stop()`。要求：(1) `start()`：如果 `event_bus` 非 None，调 `await event_bus.connect()`，失败时 `self._redis_available = False`；(2) `stop()`：如果 `event_bus` 非 None 且已连接，调 `await event_bus.disconnect()`；(3) 幂等。完成后写测试覆盖 Redis 不可用降级。

**Prompt T-M7-5**：
> 任务：完善 mock 模式。要求：(1) `SipEventBridge(None)` 构造时 `event_bus=None`，所有 publish 仅本地分发；(2) `start()/stop()` 立即返回；(3) 不依赖任何外部服务。完成后跑 M7 测试。

**Prompt T-M7-6**：
> 任务：创建 `tests/protocol/sip/test_sip_event_bridge.py`。覆盖：(1) publish 本地 subscriber 收到；(2) 通配 subscriber 收到所有事件；(3) Redis 不可用时降级；(4) subscriber 异常不阻断其他 subscriber；(5) start/stop 幂等；(6) unsubscribe 行为。用 pytest-asyncio + AsyncMock。

**Prompt T-M7-7**：
> 任务：修改 `app/protocol/sip/sip_manager.py`。在 `__init__` 接收 `event_bridge: SipEventBridge`；删除 `_on_ua_event` 占位 TODO；改为 `_on_ua_event(event_data)` 调用 `asyncio.create_task(self._event_bridge.publish(SipEvent(...)))`。`SipManager.start()` 中 `await self._event_bridge.start()`；`stop()` 中 `await self._event_bridge.stop()`。完成后写测试验证 SipManager 启动时 event_bridge 也启动。

**Prompt T-M7-8**：
> 任务：修改 `SipAccount` 与 `SipCall` 的 `_handle_*` 方法。要求：(1) 不再直接调用 `self._callback`；(2) 改为构造 `SipEvent` 并调用 `self._event_bridge.publish(event)`；(3) 保留同步 callback 接口作为兼容（内部转发到 event_bridge）。完成后跑 `tests/protocol/sip/test_sip_account.py` 与 `test_sip_call.py`。

---

## M8 — UA 容器与状态

### 【功能描述】

提供多 UA 注册表，管理 `SipUserAgent` 实例生命周期；聚合状态供 F017 监控；执行白名单校验（OCR blocker #3）；提供健康检查。

### 【详细设计】

**对外接口**

```
class SipUaRegistry:
    def __init__(self, endpoint: SipEndpoint, event_bridge: SipEventBridge, allowed_registrars: list[str], allowed_targets: list[str])
    async def create(self, config: AccountConfig) -> str  # returns ua_id
    async def destroy(self, ua_id: str) -> None
    def get(self, ua_id: str) -> SipUserAgent | None
    def list_status(self) -> list[UaStatus]
    async def health(self) -> RegistryHealth
    async def shutdown_all(self) -> None
```

```
@dataclass
class UaStatus:
    ua_id: str
    uri: str
    registered: bool
    call_id: str | None
    state: str
    last_event_at: datetime | None

@dataclass
class RegistryHealth:
    total: int
    registered: int
    in_call: int
    pjsip_endpoint_running: bool
    mock_mode: bool
```

**白名单校验**

- `create()` 时校验 `config.registrar` 在 `allowed_registrars`
- `make_call(to_uri)` 时校验 to_uri 的 host 在 `allowed_targets`
- `transfer(target)` 时同上
- 空白名单 = 允许所有（保持向后兼容）

**依赖关系**

- 依赖 M1 `SipEndpoint`、M7 `SipEventBridge`
- 被 `SipManager` 持有，替代当前 `self.uas: Dict[str, SipUserAgent]`

### 【TODO List】

- **T-M8-1** 创建 `app/protocol/sip/sip_ua_registry.py`：`UaStatus`、`RegistryHealth`、`SipUaRegistry` 骨架。
- **T-M8-2** 实现 `create(config)`：白名单校验 → 创建 `SipUserAgent` → register → 加入注册表 → 触发 `ua_created` 事件。
- **T-M8-3** 实现 `destroy(ua_id)`：shutdown UA → 从注册表删除 → 触发 `ua_destroyed` 事件。
- **T-M8-4** 实现 `list_status()`：遍历注册表，每个 UA 返回 `UaStatus`。
- **T-M8-5** 实现 `health()`：聚合统计 + endpoint 状态。
- **T-M8-6** 实现 `shutdown_all()`：并行 shutdown 所有 UA，最后 stop endpoint。
- **T-M8-7** 实现 mock 模式：所有操作在 mock 下正常工作。
- **T-M8-8** 单元测试 `tests/protocol/sip/test_sip_ua_registry.py`。
- **T-M8-9** 重构 `SipManager`：`self.uas` 替换为 `self._registry: SipUaRegistry`，所有 `_handle_*` 改为通过 registry。
- **T-M8-10** 新增 IPC method：`get_registry_health`、`list_ua_status`（替代 `list_uas` 增强版）。

### 【对应 Prompt】

**Prompt T-M8-1**：
> 任务：创建 `app/protocol/sip/sip_ua_registry.py`。定义 `UaStatus`、`RegistryHealth` dataclass 与 `SipUaRegistry` 骨架（接口见 ADR-003 M8 详细设计）。body `raise NotImplementedError`。验证语法。

**Prompt T-M8-2**：
> 任务：实现 `create(config)`。要求：(1) 校验 `config.ua_id` 非空、长度 ≤ 64；(2) 校验 `config.registrar` 在 `allowed_registrars`（空列表则跳过）；(3) 校验 `config.password` 非空（OCR blocker #2）；(4) 创建 `SipUserAgent` 并 `await ua.start()` + `await ua.register()`；(5) 加入 `self._uas: dict[str, SipUserAgent]`；(6) 触发 `ua_created` 事件到 event_bridge；(7) 重复 ua_id 抛 ValueError。完成后写测试。

**Prompt T-M8-3**：
> 任务：实现 `destroy(ua_id)`。要求：(1) ua_id 不存在抛 ValueError；(2) `await ua.shutdown()`；(3) 从注册表删除；(4) 触发 `ua_destroyed` 事件；(5) 异常时记 error 但仍从注册表删除（避免泄漏）。完成后写测试。

**Prompt T-M8-4**：
> 任务：实现 `list_status()`。遍历 `self._uas`，对每个 UA 构造 `UaStatus`：从 `SipUserAgent` 读 `ua_id/uri/is_registered/call_id`，从 event_bridge 最近事件读 `last_event_at`。完成后写测试。

**Prompt T-M8-5**：
> 任务：实现 `health()`。聚合：`total = len(uas)`、`registered = sum(1 for ua in uas if ua.is_registered)`、`in_call = sum(1 for ua in uas if ua.call_id)`、`pjsip_endpoint_running = endpoint.state == RUNNING`、`mock_mode = endpoint.mock_mode`。返回 `RegistryHealth`。完成后写测试。

**Prompt T-M8-6**：
> 任务：实现 `shutdown_all()`。要求：(1) 用 `asyncio.gather(*[ua.shutdown() for ua in uas.values()], return_exceptions=True)` 并行关闭；(2) 异常记 error 不阻断；(3) 清空 `_uas`；(4) 不调 `endpoint.stop()`（由 `SipManager.stop` 负责）。完成后写测试。

**Prompt T-M8-7**：
> 任务：完善 mock 模式。要求：(1) `create` 在 mock 模式下创建的 `SipUserAgent` 自动进入 mock 模式；(2) `list_status`/`health` 返回正确数据；(3) 不依赖 pjsua2。完成后跑 M8 测试。

**Prompt T-M8-8**：
> 任务：创建 `tests/protocol/sip/test_sip_ua_registry.py`。覆盖：(1) create + get + list_status + destroy 完整流程；(2) 重复 ua_id 抛错；(3) 白名单拒绝非法 registrar；(4) password 缺失抛错；(5) health 字段正确；(6) shutdown_all 并行关闭；(7) mock 模式全流程。用 pytest-asyncio。

**Prompt T-M8-9**：
> 任务：重构 `app/protocol/sip/sip_manager.py`。把 `self.uas: Dict[str, SipUserAgent]` 替换为 `self._registry: SipUaRegistry`。所有 `_handle_*` 方法改为通过 `self._registry.get(ua_id)` 取 UA，或调 `self._registry.create/destroy`。保留 `_dispatch` 的 method 名不变。完成后跑 `tests/protocol/sip/test_sip_manager.py` 与 `tests/protocol/sip/test_ipc_integration.py`。

**Prompt T-M8-10**：
> 任务：在 `SipManager._dispatch` 注册新 method：`get_registry_health`、`list_ua_status`。前者返回 `RegistryHealth`，后者返回 `list[UaStatus]`。同时在 `SipClient` 增加对应方法 `get_registry_health()` / `list_ua_status()`。完成后写 IPC 集成测试。

---

## 跨模块任务

### 【TODO List】

- **T-X-1** 修复 OCR blocker #1：`ep_cfg.medConfig.hasVideo = False` 显式赋值（在 T-M1-2 中已覆盖，本任务为回归测试）。
- **T-X-2** 修复 OCR blocker #2：移除 `sip_terminal_plugin.py:322` 的 `password="ExampleSipPass01"` 默认值（在 T-M2-3 中已覆盖，本任务为删除 plugin 层默认值）。
- **T-X-3** 修复 OCR blocker #3：移除 `sip_terminal_plugin.py:322, 342` 的 `registrar="198.51.100.1:5060"` 默认值。
- **T-X-4** 修复 OCR should-fix #4：补 `_execute_udp` 5 个支持分支（register/call/hangup/answer/unregister）+ 1 个不支持分支（hold/transfer 等抛 NotImplementedError）单测。
- **T-X-5** 修复 OCR should-fix #5：`hasattr(udp, 'send_dtmf')` 改为 `raise NotImplementedError`。
- **T-X-6** 修复 OCR should-fix #8：INVITE 407 auth retry 复用 `from_tag`。
- **T-X-7** 双模式契约测试：同一组测试用例在 mock 与 real 模式下都跑。
- **T-X-8** 更新 `docs/project_status.md` 与 `docs/dev_plan.md`：把 M1–M8 任务列入 P0/P1。
- **T-X-9** 更新 `docs/roadmap.md`：v1.0 标记为进行中，列出 M1–M8 进度。
- **T-X-10** SipUdpClient 边界护栏与退场准备（方案 B 落地）：限制 `_execute_udp` 仅支持 5 个动作，移除硬编码默认值，复用白名单校验，埋点统计调用占比，记录退场条件评估日志。

### 【对应 Prompt】

**Prompt T-X-1**：
> 任务：回归测试 OCR blocker #1。在 `tests/integration/test_pjsip_endpoint.py` 增加测试：`test_endpoint_disables_video_by_default`，断言 `EndpointConfig(has_video=False)` 后 `ep_cfg.mediaConfig.hasVideo == False`。mock 模式跳过。如果已通过 T-M1-2 修复，本测试应通过。

**Prompt T-X-2**：
> 任务：修复 OCR blocker #2。在 `app/capabilities/sip_terminal_plugin.py:322` 找到 `password = kwargs.get("password", "ExampleSipPass01")`，删除默认值 `"ExampleSipPass01"`，改为 `password = kwargs.get("password")`，如果 `password is None` 抛 `ValueError("password is required")`。完成后跑 plugin 测试。

**Prompt T-X-3**：
> 任务：修复 OCR blocker #3。在 `app/capabilities/sip_terminal_plugin.py:322, 342` 找到 `registrar = kwargs.get("registrar", "198.51.100.1:5060")`，删除默认值，改为 `registrar = kwargs.get("registrar")`，如果 `registrar is None` 抛 `ValueError("registrar is required")`。完成后跑 plugin 测试。

**Prompt T-X-4**：
> 任务：补全 `_execute_udp` 6 个分支单测。在 `tests/capabilities/test_sip_terminal_plugin.py` 增加测试类 `TestExecuteUdpFallback`，覆盖：register/call/hangup/answer/register_forward/cancel_forward 6 个 action + 不支持 action 抛 ValueError。用 AsyncMock 模拟 `SipUdpClient`。完成后跑测试。

**Prompt T-X-5**：
> 任务：修复 OCR should-fix #5。在 `sip_terminal_plugin.py:366-371` 把 `await udp.send_dtmf(...) if hasattr(udp, 'send_dtmf') else None` 改为：如果 `not hasattr(udp, 'send_dtmf')` 则 `raise NotImplementedError("SipUdpClient does not support send_dtmf")`。完成后跑测试。

**Prompt T-X-6**：
> 任务：修复 OCR should-fix #8。在 `app/protocol/sip/sip_udp_client.py:467` 附近找到 `from_tag = generate_tag()` 在 407 auth retry 路径的调用，改为复用初始 INVITE 的 `from_tag`（保存在 dialog/local state）。完成后写测试验证 retry 时 From header 的 tag 不变。

**Prompt T-X-7**：
> 任务：创建 `tests/integration/test_dual_mode_contract.py`。用 `@pytest.mark.parametrize("mode", ["mock", "real"])` 装饰测试用例，覆盖：register→make_call→hangup、send_dtmf、hold/unhold。real 模式用 `@pytest.mark.skipif(not has_pjsua2)` 跳过。同一断言在两种模式下都应通过。完成后跑 `pytest tests/integration/test_dual_mode_contract.py`。

**Prompt T-X-8**：
> 任务：更新 `docs/project_status.md` 与 `docs/dev_plan.md`。在 P0 增加条目：M1–M8 模块化重构（按 ADR-003），T-M1-1 到 T-M8-10 共 70+ 子任务。在 P1 增加：T-X-1 到 T-X-7 跨模块修复。完成后 commit。

**Prompt T-X-9**：
> 任务：更新 `docs/roadmap.md`。v1.0 标记为 🔄 进行中，列出 Sprint A/B/C/D 与 M1–M8 进度表。完成后 commit。

**Prompt T-X-10**（SipUdpClient 方案 B 落地）：
> 任务：按 ADR-003「SipUdpClient 定位与边界」章节执行方案 B，把 SipUdpClient 降级为仅信令探针。修改 `app/capabilities/sip_terminal_plugin.py` 的 `_execute_udp` 方法与相关代码，分 6 步：
>
> 1. **能力声明护栏**：在 `_execute_udp` 入口加白名单检查，仅允许 `{"register", "unregister", "call", "hangup", "answer"}` 5 个 action。其他 action（包括 `hold`/`unhold`/`transfer`/`register_forward`/`cancel_forward`/`dtmf` 等）直接 `raise NotImplementedError(f"SipUdpClient fallback does not support '{action}'. Supported: register/unregister/call/hangup/answer. Start SipManager to enable full SIP features.")`。删除现有的 `register_forward`/`cancel_forward` UDP 分支（行 362-372）。
> 2. **移除硬编码默认值**：删除 `password = kwargs.get("password", "ExampleSipPass01")` 的 `"ExampleSipPass01"` 默认值；删除 `registrar = kwargs.get("registrar", "198.51.100.1:5060")` 的 IP 默认值。两者改为 `kwargs.get("password")` / `kwargs.get("registrar")`，为 None 时 `raise ValueError("password is required for UDP fallback")` / `raise ValueError("registrar is required for UDP fallback")`。
> 3. **复用白名单校验**：从 `app/protocol/sip/sip_manager.py` 提取 `_validate_registrar` 和 `_validate_to_uri` 为模块级函数 `validate_registrar(registrar, allowed)` / `validate_to_uri(to_uri, allowed)`，在 SipManager 和 `SipTerminalPlugin._execute_udp` 都调用。SipTerminalPlugin 在 `setup()` 时从 settings 读取 `allowed_registrars` / `allowed_targets`（与 SipManager 一致的配置源），保存在 `self._allowed_registrars` / `self._allowed_targets`，回退路径必须先校验。
> 4. **埋点统计**：在 `_execute_udp` 入口与出口加日志 `logger.info("SipUdpClient fallback invoked: action=%s, ua_id=%s", action, kwargs.get("ua_id") or kwargs.get("extension"))`。在 `SipTerminalPlugin.setup()` 启动时记录 `self._udp_fallback_count = 0`，每次回退自增。`teardown()` 时如果 `_udp_fallback_count > 0`，输出 warning：`"SipUdpClient fallback was used N times during this session. Consider ensuring SipManager is running."`。
> 5. **退场条件评估**：在 `teardown()` 评估并日志记录：当前是否满足 ADR-003 退场条件（pjsua2 30 天无 Segfault、M1-M8 完成、回退占比 < 5%）。这些数据可能不完整，仅记录可观测的部分，剩余标记 `unknown`。
> 6. **更新文档**：在 `app/protocol/sip/sip_udp_client.py` 顶部 docstring 加段落：`"""DEPRECATED (方案 B): 本模块仅作为信令探针保留，不支持 DTMF/媒体/补充业务。新功能请勿在此添加，统一走 pjsua2 路径 (M1-M8)。退场条件见 ADR-003。"""`
>
> 完成后：
> - 跑 `pytest tests/capabilities/test_sip_terminal_plugin.py -xvs` 确保现有测试通过（如有测试依赖被删除的 register_forward UDP 分支，改为断言抛 NotImplementedError）。
> - 跑 `pytest tests/protocol/sip/ -xvs` 确保 SipManager 白名单提取未破坏现有测试。
> - 新增测试 `tests/capabilities/test_sip_udp_fallback_boundary.py`，覆盖：(a) 不支持的 action 抛 NotImplementedError 且消息包含 "Start SipManager"；(b) password/registrar 缺失抛 ValueError；(c) 白名单拒绝非法 registrar/to_uri；(d) 埋点计数正确递增；(e) 5 个支持的动作仍能正常调用（mock SipUdpClient）。
> - 在 `docs/dev_plan.md` 决策日志追加：`2026-06-30 SipUdpClient 降级为信令探针（方案 B），退场条件见 ADR-003`。

---

## Sprint 编排

| Sprint | 周期 | 模块 | 关键 TODO | 解 OCR blocker |
|--------|------|------|-----------|----------------|
| A | 1–2 周 | M1 + M2 + M7 | T-M1-1..8, T-M2-1..8, T-M7-1..8 | #1, #2, #3 |
| B | 2–3 周 | M3 + M5 + M6 | T-M3-1..11, T-M5-1..8, T-M6-1..9 | — |
| C | 1–2 周 | M4 + M8 | T-M4-1..9, T-M8-1..10 | — |
| D | 1 周 | 跨模块测试 + SipUdpClient 护栏 | T-X-1..10 | #4, #5, #6, #7, #8, 方案 B 落地 |

每个 Sprint 完成后跑全量测试，更新 `docs/project_status.md`。

---

## 验收标准

- 所有 80+ TODO 完成且测试通过
- OCR 评审的 3 个 blocker + 8 个 should-fix 全部修复
- SipUdpClient 方案 B 落地：仅 5 个动作支持，硬编码默认值移除，白名单复用，埋点统计生效
- 双模式契约测试通过（mock + real）
- IPPBX 真实环境冒烟：本局互拨、保持/转接、DTMF、媒体统计、前转/免打扰业务码
- `docs/project_status.md` v1.0 标记为 ✅
