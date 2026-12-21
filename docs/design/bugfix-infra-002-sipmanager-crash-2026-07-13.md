# Plan: INFRA-002 SipManager pjsua2 线程断言崩溃修复

> **用途**: 修复 SipManager 偶发 pjsua2 线程断言崩溃（core-dump），根源是 pjsua2 C++ 对象在 pjlib 未知线程上被析构/访问。

---

## 一、Plan 基本信息

| 字段 | 内容 |
|------|------|
| **Plan 名称** | bugfix-infra-002-sipmanager-crash |
| **创建日期** | 2026-07-13 |
| **创建者** | Assistant |
| **优先级** | P0 |
| **状态** | 审批中 |

---

## 二、目标与背景

### 2.1 目标

消除 SipManager 进程的 pjsua2 线程断言崩溃（SIGABRT / core-dump），使 7 用例批次在并发 UA 创建/销毁峰值下稳定全绿。

### 2.2 背景

批次执行期间 SipManager 偶发崩溃，journalctl 记录两类断言（Jul 10 → Jul 13 反复出现）：

1. `os_core_unix.c:975 pj_thread_this: Assertion 'Calling pjlib from unknown/external thread...'`
2. `pjsua_call.c:2739 pjsua_call_set_user_data: Assertion call_id>=0`

崩溃后 systemd 自动重启（`RestartSec=5`），但已执行的用例丢失，后续用例因 `SipManager not available` → UDP fallback → `registrar is required` 失败。

**根因（已通过本地复现确认）**：

| pjsua2 C++ 对象 | 是否有 `thisown=0` / `__del__` 保护 | 结果 |
|---|---|---|
| `SipEndpoint._ep` | ✅ 有 (`sip_endpoint.py:157,296`) | 安全 |
| `SipAccount._pjsua_account` | ✅ 有 (`sip_account.py:110`) | 安全 |
| `SipCall._pjsip_call` (`_PjsipCall`) | ❌ **无** | **崩溃** |
| `SipUserAgent._MyCall` / `_MyAccount` | ❌ **无** | **崩溃** |

- `SipCall._cleanup` (`sip_call.py:672-674`) 仅 `self._pjsip_call = None`，SWIG 包装的 C++ `pjsua2::Call` 由 **Python GC 在任意线程（通常是 asyncio 事件循环线程）上析构**。pjlib 不认识该线程 → 析构函数调用 `pjsua_call_set_user_data`/`delete` → `call_id>=0` 断言 → SIGABRT。
- `SipEndpoint.stop()` (`sip_endpoint.py:280-308`) 调用 `libDestroy` 后立刻 `_cleanup_thread_registration()` 清空 `_registered_thread_ids`。**仍在排队的回调**（IPPBX 侧迟到的 `onRegState`/`onCallState`）在 pjsip-worker 线程上触发时已变为 "unknown" 线程 → `pj_thread_this` 断言。04:45:47 崩溃前日志正是 `Event callback error: call_state - no running event loop`。
- 触发窗口：**并发 `create_ua`/`destroy_ua` 峰值**（`RTP socket bind() ... Address already in use` 端口 4000/4002 冲突）。

### 2.3 成功标准

| 标准 | 验证方法 |
|------|----------|
| SipCall C++ 对象在 pjsip 线程上销毁，asyncio 线程 GC 不触发 pjlib | 新增单元测试模拟 GC 于非注册线程，断言无 abort |
| `stop()` 后迟到回调为 no-op，不再触发 `pj_thread_this` | 单元测试：stop 后调用回调处理器不抛断言 |
| 真实批次 7 用例全绿，journalctl 无断言/core-dump | `systemctl restart ippbx-test-sip` + 重跑批次，检查 `journalctl -u ippbx-test-sip` |
| 现有 SIP 单测/集成测全过 | `pytest` |

---

## 三、架构与技术方案

### 3.1 架构设计

保持现有"单 pjsip-worker 线程 + asyncio 事件循环"架构，仅补齐 **对象生命周期的线程归属** 与 **teardown 临界区** 两个缺口：

- **确定性析构**：Call/Account 的 C++ 对象在 `run_in_pjsip_thread` 内显式销毁（`del` + `thisown=0`），而非依赖 GC 在未知线程上释放。
- **回调线程守卫**：pjsua2 回调进入 Python 层时，先检查 endpoint 是否仍 RUNNING 且线程已注册；否则降级为 no-op（不调用 pjlib）。
- **teardown 排空**：`stop()` 先标记 `_stopping`，等待 pjsip 线程队列排空（短暂 `await`），再 `libDestroy`，最后才清空线程注册表。

### 3.2 技术栈

| 技术 | 用途 | 版本 |
|------|------|------|
| Python | 后端 | 3.12 |
| pjsua2 (SWIG) | SIP 栈绑定 | 2.17（venv 内） |
| pytest | 测试 | 现行 |

### 3.3 关键决策

| 决策 | 理由 | 替代方案 |
|------|------|----------|
| Call/Account C++ 对象由 `run_in_pjsip_thread` 显式销毁 | GC 在 asyncio 线程析构是崩溃根因，确定性销毁可根除 | 仅加 `thisown=0`（不够：迟到的线程仍可能触碰 pjlib） |
| `stop()` 先排空再清注册表 | 避免迟到回调在 "unknown" 线程调 pjlib | 直接 `libDestroy`（当前崩溃路径） |
| 回调入口加 endpoint 存活守卫 | 即使泄出也能 no-op，不 abort | 依赖 `_bridge` 捕获（当前仍会进 pjlib） |

---

## 四、任务分解

### 4.1 任务列表

| 任务ID | 任务描述 | 优先级 | 依赖 | 预计时间 | 状态 |
|--------|----------|--------|------|----------|------|
| T-001 | SipCall: `_cleanup` 改为在 pjsip 线程上显式销毁 `_pjsip_call` 并 `thisown=0`；`_PjsipCall` 加 `__del__` 守卫 | P0 | 无 | - | 待开始 |
| T-002 | SipUserAgent: `_MyCall`/`_MyAccount` 加 `thisown=0` 守卫；`shutdown` 在 pjsip 线程上释放 pjsua2 对象 | P0 | T-001 | - | 待开始 |
| T-003 | SipEndpoint: `stop()` 排空 in-flight 回调后再清注册表；`_ensure_thread_registered` 增加存活/重注册容错 | P0 | 无 | - | 待开始 |
| T-004 | 回调入口（sip_call/sip_user_agent/sip_account）加 endpoint 存活守卫，stop 后 no-op | P0 | T-003 | - | 待开始 |
| T-005 | 新增 TDD 测试：GC 于非注册线程不崩溃、stop 后回调 no-op、Call 在 pjsip 线程销毁 | P0 | T-001~T-004 | - | 待开始 |
| T-006 | 重启 SipManager，重跑 7 用例批次，确认全绿且 journalctl 无断言 | P0 | T-005 | - | 待开始 |

### 4.2 TDD 步骤

#### T-001: SipCall 确定性析构

**红**:
```python
async def test_call_cleanup_on_pjsip_thread():
    # 构造 SipCall + 真实 _pjsip_call，强制在 asyncio 线程 GC
    # 断言：不抛 pjlib 断言（无 abort），且对象已释放
    ...
```

**绿**:
```python
async def _cleanup(self):
    call = self._pjsip_call
    self._pjsip_call = None
    if call is not None and self._endpoint is not None and not self._endpoint.mock_mode:
        try:
            await self._endpoint.run_in_pjsip_thread(self._safe_del_call, call)
        except Exception:
            pass

@staticmethod
def _safe_del_call(call):
    try:
        call.thisown = 0
    except Exception:
        pass
    # 显式释放，由 pjsip 线程执行，避免 GC 在 asyncio 线程析构
    del call
```

**重构**: 统一 `_PjsipCall.__del__` 守卫。

#### T-003: SipEndpoint teardown 排空

**红**:
```python
async def test_stop_drains_callbacks_before_clearing_threads():
    # stop() 后调用迟到回调不应触发 pj_thread_this 断言
```

**绿**: `stop()` 中 `libDestroy` 之前增加 `await asyncio.sleep(小窗口)` 或显式排空 executor（`await asyncio.get_event_loop().run_in_executor` 完成），`libDestroy` 成功后再 `_cleanup_thread_registration()`。

---

## 五、文件清单

### 5.1 新增文件

| 文件路径 | 用途 | 负责人 |
|----------|------|--------|
| `tests/protocol/sip/test_infra002_gc_safety.py` | INFRA-002 回归测试 | Assistant |

### 5.2 修改文件

| 文件路径 | 修改内容 | 负责人 |
|----------|----------|--------|
| `app/protocol/sip/sip_call.py` | `_cleanup` 确定性析构；`_PjsipCall` 加 `__del__` 守卫 | Assistant |
| `app/protocol/sip/sip_user_agent.py` | `_MyCall`/`_MyAccount` `thisown=0` 守卫；`shutdown` 在 pjsip 线程释放 | Assistant |
| `app/protocol/sip/sip_endpoint.py` | `stop()` 排空后再清注册表；`_ensure_thread_registered` 容错 | Assistant |
| `app/protocol/sip/sip_account.py` / `sip_call.py` / `sip_user_agent.py` | 回调入口加 endpoint 存活守卫 | Assistant |
| `docs/bug_tracker.md` | INFRA-002 状态流转：待修复 → 修复中 → 已修复 | Assistant |

---

## 六、验证标准

### 6.1 功能验证

| 验证项 | 验证方法 | 预期结果 |
|--------|----------|----------|
| GC 安全 | `test_call_cleanup_on_pjsip_thread` 等 | 不 abort，对象释放 |
| 迟到回调 | `test_stop_drains_callbacks_before_clearing_threads` | no-op，无断言 |
| 现有测试 | `pytest tests/protocol/sip` | 全过 |
| 真实批次 | 重启 SipManager + 重跑 7 用例 | 全绿 |

### 6.2 性能验证

| 指标 | 目标值 | 验证方法 |
|------|--------|----------|
| 并发 UA churn 下 SipManager 存活 | 无重启 | journalctl 无 core-dump |

### 6.3 安全验证

| 验证项 | 验证方法 | 预期结果 |
|--------|----------|----------|
| 无进程级崩溃 | `systemctl status ippbx-test-sip` | active (running)，无 core-dump |

---

## 七、风险评估

### 7.1 技术风险

| 风险 | 可能性 | 影响 | 缓解措施 |
|------|--------|------|----------|
| 排空窗口导致 `stop()` 变慢 | 中 | 低 | 窗口控制在亚秒级，仅 teardown 路径 |
| `thisown=0` 后对象被双重释放 | 低 | 中 | 仅置 0 且显式 `del`，不在他处再释放 |
| 守卫遗漏某条回调路径 | 低 | 中 | 三条回调入口统一守卫宏/helper |

### 7.2 进度风险

| 风险 | 可能性 | 影响 | 缓解措施 |
|------|--------|------|----------|
| 需真实设备联调 | 中 | 中 | 先用单测覆盖 GC/teardown，再真实批次验证 |

---

## 八、审批流程

### 8.1 审批人

| 角色 | 姓名 | 审批状态 |
|------|------|----------|
| 技术负责人 | 待定 | 待审批 |

### 8.2 审批记录

| 日期 | 审批人 | 审批意见 | 审批状态 |
|------|--------|----------|----------|
| 2026-07-13 | - | 用户已确认"需要"修复（会话内口头批准） | 通过 |

---

## 九、执行记录

### 9.1 任务执行状态

| 任务ID | 开始时间 | 完成时间 | 执行者 | 状态 |
|--------|----------|----------|--------|------|
| T-001 | - | - | - | 待开始 |
| T-002 | - | - | - | 待开始 |
| T-003 | - | - | - | 待开始 |
| T-004 | - | - | - | 待开始 |
| T-005 | - | - | - | 待开始 |
| T-006 | - | - | - | 待开始 |

### 9.2 问题记录

| 问题 | 发现时间 | 解决时间 | 解决方案 |
|------|----------|----------|----------|
| - | - | - | - |

---

## 十、总结与复盘

### 10.1 成果

- （待执行后填写）

### 10.2 经验教训

- pjsua2 的 `thisown=0` 保护必须覆盖**所有**持有 C++ 对象的 Python 包装类（Call/Account/Endpoint），而非仅 Account/Endpoint。
- teardown 临界区：清空线程注册表必须晚于 `libDestroy` 且晚于回调排空。

### 10.3 改进建议

- 在 CI 中增加"并发 UA churn + 强制 GC"压测，提前暴露线程归属问题。
- 统一 pjsua2 安装来源（当前存在 2.14.1 / 2.17 egg 与 venv 内 vendored 三套，SWIG 签名不一致是历史 `libRegisterThread` 4-arg 报错根源）。

---

## 十一、Follow-on 复盘（2026-07-14）：INFRA-003 回调线程归属修正

### 11.1 执行结果

- 初版修复（本章第二~八节）跑整批 7 用例时仍失败：① 注册 200 OK 已到达但状态机停留 REGISTERING → 10s 超时；② 进入呼叫流程后 `pj/lock.c:279: grp_lock_unset_owner_thread: Assertion glock->owner == pj_thread_this()` 断言崩溃（ABRT / core-dump）。

### 11.2 关键认知修正（重要）

> **pjsua2 的 `onRegState` / `onIncomingCall` / `onCallState` / `onTsxState` / `onMediaState` 回调，由 pjsua2 库内部的 SIP 工作线程触发，该线程 NOT 在本进程的 `_registered_thread_ids` 集合中，也 NOT 是 `run_in_pjsip_thread` 用的单线程 executor。**

- 原修复给回调入口加的 `_is_endpoint_alive()` 守卫要求 `_is_registered_pjsip_thread()` → **错误丢弃了合法的 200 OK 注册回调** → 注册永远超时。
- 试图"在守卫内对 pjsua2 内部线程 `libRegisterThread`" → 破坏 pjsua2 内部 `grp_lock` 的线程归属跟踪 → `grp_lock_unset_owner_thread` 断言崩溃。**对 pjsua2 内部线程调用 libRegisterThread 是禁区。**

### 11.3 最终修正

- `sip_account.py:_handle_reg_state` 与 `sip_user_agent.py` / `sip_call.py` 的 `_is_endpoint_alive()` 守卫**只判断 `Endpoint.state == RUNNING`**，不再要求/不再对回调线程调用 `libRegisterThread`。
- 回调内仅读取 `prm.code`/`prm.reason`（纯值，任意线程安全），并通过 `loop.call_soon_threadsafe` 桥接回 asyncio 线程；pjsua2 C++ 对象构造（如 `_MyCall`）由 pjsua2 自身保证线程安全（历史代码即如此运行）。
- GC 析构路径仍由 `__del__` 中 `thisown=0` 保护（不触碰 pjlib），与回调路径互不干扰。

### 11.4 验证

- 整批 7 用例全绿（execution 81：`passed=7 failed=0`），SipManager 全程 `active` 无 assert/abort/core-dump。
- `tests/protocol/sip/` 461 passed（含 `test_infra002_gc_safety.py` 7 passed）。
- 已登记 `INFRA-003`（见 `docs/bug_tracker.md`）。
