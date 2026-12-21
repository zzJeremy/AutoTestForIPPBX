# 待修复缺陷修复方案 — 2026-07-01

> **范围**：本文档为规划层产物，针对 `docs/bug_tracker.md` 待修复列的 7 个缺陷给出详细解决方案、影响分析与执行 Prompt，不含代码实现。
> **依据**：bug_tracker.md 2026-07-01 版本 + 代码审计 + 运行时日志验证。

---

## B-1 【High】Celery worker DB URL 配置不一致

### 根因分析

- `scripts/systemd/ippbx-test-worker.service:13` 和 `ippbx-test-api.service:13` 都硬编码了 `IPPBX_DATABASE_URL=postgresql+asyncpg://example_db_user:ExampleDbPass01@localhost:5432/ippbx_test`
- PostgreSQL 中 `example_db_user` 角色不存在（实际角色只有 `postgres` 和 `voxera`）
- 当前能工作是因为 `pg_hba.conf` 的 `host all all 127.0.0.1/32 trust` 允许任意用户 TCP 连接，但这是**安全隐患**且不是设计意图
- DB 有两个实例：5432（外部监听）和 5433（本地监听），数据相同
- Worker 日志显示 `Redis publish error: Event loop is closed`，这是 Celery `run_async` 模式下 `event_bus` 持有已关闭 loop 的引用导致的 — 与 DB URL 无关但加剧了"任务永久 pending"的表象

### 解决方案

1. **统一 DB URL 到 `.env` 文件**：在 `/opt/AutoTestForIPPBX/.env` 写入 `IPPBX_DATABASE_URL=postgresql+asyncpg://voxera@localhost:5432/ippbx_test`（trust 模式无需密码；生产环境应改用 scram-sha-256 + 密码）
2. **systemd service 改用 `EnvironmentFile`**：三个 service（api/worker/sip）删除 `Environment="IPPBX_DATABASE_URL=..."` 行，改为 `EnvironmentFile=/opt/AutoTestForIPPBX/.env`
3. **清理遗留 RUNNING/PENDING 执行记录**：在 DB 中把 status=RUNNING 的记录标为 FAILED（`UPDATE test_executions SET status='FAILED', end_time=NOW() WHERE status='RUNNING'`），PENDING 的标为 ERROR
4. **修复 Redis event_bus loop 问题**：在 `app/workers/test_tasks.py` 的 `_execute_test_suite_async` 中，在 `session.close()` 之前先 `await event_bus.disconnect()`，或在 `run_async` 中创建 event_bus 时绑定当前 loop

### 影响分析

- 3 个 systemd service 文件需修改
- 1 个 `.env` 文件需创建
- 1 个 Python 文件（test_tasks.py）需修复 event_bus loop 绑定
- 需要 `systemctl daemon-reload && systemctl restart ippbx-test-api ippbx-test-worker`

### 执行 Prompt

```
任务：修复 Celery worker DB URL 配置不一致（bug_tracker B-1）。

步骤：
1. 创建 /opt/AutoTestForIPPBX/.env 文件，内容：
   IPPBX_DATABASE_URL=postgresql+asyncpg://voxera@localhost:5432/ippbx_test
   IPPBX_REDIS_URL=redis://localhost:6379/0

2. 修改 scripts/systemd/ippbx-test-api.service、ippbx-test-worker.service、ippbx-test-sip.service：
   - 删除 Environment="IPPBX_DATABASE_URL=..." 行
   - 在 [Service] 段添加 EnvironmentFile=/opt/AutoTestForIPPBX/.env

3. 修复 app/workers/test_tasks.py 的 event_bus loop 问题：
   - 在 _execute_test_suite_async 的 finally 块中，session.close() 之前，加：
     try:
       from app.events.event_bus import get_event_bus
       bus = get_event_bus()
       if bus._redis:
         await bus.disconnect()
     except Exception: pass
   - 这样确保 event_bus 在每次任务结束时释放 Redis 连接，不会持有已关闭 loop 的引用

4. 清理遗留数据：
   sudo -u postgres psql -d ippbx_test -c "UPDATE test_executions SET status='FAILED', end_time=NOW() WHERE status='RUNNING';"
   sudo -u postgres psql -d ippbx_test -c "UPDATE test_executions SET status='ERROR', end_time=NOW() WHERE status='PENDING';"

5. 验证：
   - python3 -c "from app.config import get_settings; s=get_settings(); print(s.database_url)"
   - 应输出 postgresql+asyncpg://voxera@localhost:5432/ippbx_test
   - 跑 pytest tests/protocol/sip/test_sip_manager.py -xvs 确保不破坏

6. 更新 docs/bug_tracker.md：把 B-1 从"待修复"移到"已修复"
```

---

## B-2 【High】pjsua2 单实例无法处理 B2BUA 被叫侧来电

### 根因分析

- `SipUserAgent` 只跟踪**单个** call：`self._call: SipCall | None`（`sip_user_agent.py:99`）
- 当 PBX 转发 INVITE 到被叫 UA 时，`_on_incoming_call` 回调创建新 `_MyCall` 并直接覆盖 `self._call`（`sip_user_agent.py:163`）
- 如果 UA 已有一个活跃 call，旧 call 引用丢失，PJSIP 内部状态混乱 → 返回 500
- B2BUA 测试场景需要：主叫 UA 和被叫 UA **同时**各自维护一个活跃 call，当前架构不支持
- PJSIP 本身支持单 Account 多并发 call，是 `SipUserAgent` 的封装层限制了能力

### 解决方案

1. **`SipUserAgent` 改为多 call 字典**：`self._calls: dict[str, SipCall]` 替代 `self._call`
2. **`_on_incoming_call` 把新 call 加入字典**，不覆盖
3. **`make_call` 返回的 call_id 作为 key**
4. **`hangup`/`answer`/`hold` 等方法增加 `call_id` 参数**，从字典取对应 call（保持向后兼容：无 call_id 时操作默认/唯一 call）
5. **SipManager IPC 方法增加 `call_id` 参数**：`hangup_call`/`answer_call`/`hold_call`/`unhold_call`/`send_dtmf` 都增加可选 `call_id`
6. **SipTerminalPlugin 的 action 参数同步增加 `call_id`**

### 影响分析

- `app/protocol/sip/sip_user_agent.py`：核心改动，`self._call` → `self._calls`
- `app/protocol/sip/sip_call.py`：无改动（SipCall 本身已独立）
- `app/protocol/sip/sip_manager.py`：`_handle_*` 方法增加 `call_id` 透传
- `app/protocol/sip/sip_client.py`：IPC 方法签名增加 `call_id`
- `app/capabilities/sip_terminal_plugin.py`：action handler 增加 `call_id` 透传
- `tests/protocol/sip/test_sip_user_agent.py`：需更新断言
- **向后兼容**：所有 `call_id` 参数默认 `None`，无 `call_id` 时操作唯一活跃 call（兼容现有单 call 场景）

### 执行 Prompt

```
任务：修复 pjsua2 单实例无法处理 B2BUA 被叫侧来电（bug_tracker B-2）。

步骤：
1. 修改 app/protocol/sip/sip_user_agent.py：
   - 把 self._call: SipCall | None 改为 self._calls: dict[str, SipCall] = {}
   - 把 self._call_id 改为 self._default_call_id: str | None = None
   - _on_incoming_call：把新 call 存入 self._calls[call_id]，设置 _default_call_id
   - make_call：把新 call 存入 self._calls[call_id]，设置 _default_call_id，返回 call_id
   - hangup(answer/hold/unhold/transfer/send_dtmf)：增加 call_id: str | None = None 参数，
     从 self._calls 取对应 call；call_id 为 None 时用 _default_call_id；
     操作完成后从字典删除（hangup/transfer）
   - call_id 属性改为返回 _default_call_id
   - 新增 calls 属性返回 self._calls 的只读视图

2. 修改 app/protocol/sip/sip_manager.py 的 _handle_* 方法：
   - hangup_call/answer_call/hold_call/unhold_call/transfer_call/send_dtmf：
     从 params 取 call_id（可选），传给 SipUserAgent 对应方法

3. 修改 app/protocol/sip/sip_client.py：
   - hangup/answer/hold/unhold/transfer/send_dtmf 方法增加 call_id: str | None = None 参数
   - IPC 请求 params 中增加 call_id 字段（仅非 None 时包含）

4. 修改 app/capabilities/sip_terminal_plugin.py：
   - _hangup/_answer/_hold/_unhold/_transfer/_dtmf：从 kwargs 取 call_id 透传

5. 更新 tests/protocol/sip/test_sip_user_agent.py：
   - 现有断言改为通过 _default_call_id 兼容
   - 新增 test_concurrent_calls：同时 make_call 和收到 incoming_call，断言两个 call 都在 self._calls 中

6. 验证：
   - pytest tests/protocol/sip/ -xvs
   - pytest tests/capabilities/ -xvs

7. 更新 docs/bug_tracker.md：把 B-2 从"待修复"移到"已修复"
```

---

## B-3 【Medium】报告中心前端显示空数据

### 根因分析

- 前端 `ReportDetail.vue:225` 调用 `reportApi.history({ days: ... })`
- 前端检查 `Array.isArray(resp.data)`（行 226）
- 后端 `/api/report/history` 返回 `{ success: true, data: { items: [...], total, page, page_size } }`
- `resp.data` 是**对象**不是**数组**，`Array.isArray` 返回 false → `history.value` 不被赋值
- 同样问题出现在 `loadSummary()`（行 182）和 `loadHistory()`（行 226）

### 解决方案

前端改用 `resp.data.items`：

```typescript
// loadSummary
const items = resp.data.items || []

// loadHistory  
if (resp.success && resp.data?.items) {
  history.value = resp.data.items
}
```

### 影响分析

- 仅 `web/src/views/ReportDetail.vue` 改 3 处（loadSummary、loadHistory、可能 loadTrend）
- 无后端改动
- 无测试改动

### 执行 Prompt

```
任务：修复报告中心前端显示空数据（bug_tracker B-3）。

修改 web/src/views/ReportDetail.vue：

1. loadSummary()（约 179 行）：
   把 const items = resp.data 改为 const items = resp.data?.items || []

2. loadHistory()（约 225 行）：
   把 if (resp.success && Array.isArray(resp.data)) 改为 if (resp.success && resp.data?.items)
   把 history.value = resp.data 改为 history.value = resp.data.items

3. 检查 loadTrend() 和 loadDomainStats()：
   这两个接口返回的 data 本身是数组，不需改；但如果也出现空数据，同样检查 resp.data 结构

4. 验证：cd web && npx vue-tsc --noEmit && npx vite build

5. 更新 docs/bug_tracker.md：把 B-3 从"待修复"移到"已修复"
```

---

## B-4 【Medium】执行监控页无 WebSocket 实时进度

### 根因分析

- `ExecutionMonitor.vue` 已有 WebSocket 代码（之前 Sprint 修复），但仅在 `route.query.batch_id` 存在时才连接
- 用户直接点击侧边栏"执行监控"菜单 → URL 是 `/execution`（无 query 参数）→ `currentBatch` 为空 → 显示 `n-alert` 提示语
- 即使从用例管理页跳转过来带 `batch_id`，如果 Celery worker 的 event_bus loop 已关闭（B-1 的连带问题），WebSocket 也收不到事件

### 解决方案

1. **无 batch_id 时自动拉取最近运行中的批次**：`onMounted` 时如果没有 `batch_id`，调 `testApi.list({ status: 'running', page: 1, page_size: 1 })`，如果找到则自动选中
2. **无 running 批次时拉取最近完成的批次**：如果没有 running，调 `testApi.list({ page: 1, page_size: 1 })` 取最近一条，让用户能看到最近执行结果
3. **增加"手动输入 batch_id"入口**：在 `n-alert` 下方加一个 `n-input` + `n-button`，让用户手动粘贴 batch_id 查看

### 影响分析

- 仅 `web/src/views/ExecutionMonitor.vue` 改 `onMounted` 逻辑
- 依赖 B-1 修复后 event_bus loop 正常，WebSocket 才能收到事件

### 执行 Prompt

```
任务：修复执行监控页无 WebSocket 实时进度展示（bug_tracker B-4）。

修改 web/src/views/ExecutionMonitor.vue：

1. 在 onMounted 中，如果 route.query.batch_id 为空，自动拉取最近运行中批次：
   onMounted(async () => {
     const q = route.query.batch_id
     if (q && typeof q === 'string') {
       currentBatch.value = q
       appendLog(`开始监控批次 ${q}`)
       return
     }
     // 自动拉取最近 running 批次
     try {
       const resp: any = await testApi.list({ status: 'running', page: 1, page_size: 1 })
       if (resp.success && resp.data?.items?.length > 0) {
         currentBatch.value = resp.data.items[0].batch_id
         appendLog(`自动监控运行中批次 ${currentBatch.value}`)
         return
       }
       // 没有 running，拉取最近一条
       const resp2: any = await testApi.list({ page: 1, page_size: 1 })
       if (resp2.success && resp2.data?.items?.length > 0) {
         currentBatch.value = resp2.data.items[0].batch_id
         appendLog(`显示最近批次 ${currentBatch.value}`)
       }
     } catch (e) {
       console.warn('Failed to auto-select batch:', e)
     }
   })

2. 在 n-alert 下方加手动输入入口：
   <n-space>
     <n-input v-model:value="manualBatchId" placeholder="输入批次号..." style="width: 300px" />
     <n-button type="primary" @click="handleManualBatch">监控</n-button>
   </n-space>
   
   加 const manualBatchId = ref('')
   加 function handleManualBatch() {
     if (manualBatchId.value) {
       currentBatch.value = manualBatchId.value
       appendLog(`开始监控批次 ${manualBatchId.value}`)
     }
   }

3. 验证：cd web && npx vue-tsc --noEmit && npx vite build

4. 更新 docs/bug_tracker.md：把 B-4 从"待修复"移到"已修复"
```

---

## B-5 【Medium】StepParser 优先匹配 expect_4xx 而非 call

### 根因分析

- `app/services/step_parser.py:37` 的 `expect_4xx` 模式 `(?:404|空号|not\s*found|4xx)` 在 `call` 模式（行 51）之前
- 步骤文本"拨号空号9999999"同时匹配"空号"（expect_4xx）和"拨号"（call）
- 按顺序匹配，先命中 `expect_4xx`，永远不会到 `call`
- 结果：该步骤被解析为"期望 4xx"而非"拨号"，实际不发送 INVITE

### 解决方案

把 `call` 模式提到 `expect_4xx` 之前，并在 `expect_4xx` 模式中排除"拨号"上下文：

```
# 修改 ACTION_PATTERNS 顺序：
# 1. DTMF（最高优先级）
# 2. 拨号/call（提到 expect_* 之前，因为"拨号空号"应先识别为 call）
# 3. 异常分支 expect_*
# 4. 其他

# 同时给 expect_4xx 增加负向先行断言，排除"拨号"前缀：
(r'(?<!拨)(?:404|空号|not\s*found|4xx)', 'expect_4xx'),
```

或更简洁的方案：保持顺序不变，但 `expect_4xx` 模式要求"空号"前**不**有"拨"字：

```
(r'(?:404|not\s*found|4xx|(?<!拨)空号)', 'expect_4xx'),
```

### 影响分析

- 仅 `app/services/step_parser.py` 改 1 行
- 需新增测试用例验证"拨号空号9999999"解析为 `call` 而非 `expect_4xx`
- 不影响纯"验证空号404"步骤的解析

### 执行 Prompt

```
任务：修复 StepParser 优先匹配 expect_4xx 而非 call（bug_tracker B-5）。

修改 app/services/step_parser.py：

1. 把 call 模式（行 51）移到 expect_4xx（行 37）之前：
   ACTION_PATTERNS 顺序改为：
   - DTMF
   - 拨号/call  ← 移到前面
   - 异常分支（expect_timeout/expect_4xx/expect_busy/cancel）
   - 期望状态码
   - 挂机
   - 通话/等待
   - 其他

2. 给 expect_4xx 的"空号"加负向先行断言，排除"拨号"上下文：
   (r'(?:404|not\s*found|4xx|(?<!拨)空号)', 'expect_4xx')
   
   这样"拨号空号"先匹配 call（因为 call 在前面），"验证空号"匹配 expect_4xx

3. 在 tests/test_step_parser.py 新增测试：
   - test_dial_empty_number_parsed_as_call：输入"拨号空号9999999"，断言 action=='call'，callee=='9999999'
   - test_verify_empty_number_parsed_as_expect_4xx：输入"验证空号404"，断言 action=='expect_4xx'

4. 跑 pytest tests/test_step_parser.py -xvs

5. 更新 docs/bug_tracker.md：把 B-5 从"待修复"移到"已修复"
```

---

## B-6 【Medium】Playwright 测试无法加载

### 根因分析（2026-07-01 实际调查）

- **原始描述**（2026-06-25）：Naive UI select 选择器、API 端点验证
- **实际根因**：从项目根目录 `/opt/AutoTestForIPPBX` 运行 `npx playwright test` 时，`npx` 使用 `/root/.npm/_npx/` 下的缓存副本（`@playwright/test@1.61.1`），与 `web/node_modules/` 中的本地副本形成两个不同的模块单例，导致 `_TestTypeImpl._currentSuite` 检测到跨版本调用
- **错误表现**：`Playwright Test did not expect test.describe() to be called here` + "two different versions of @playwright/test"
- **验证**：`web/node_modules/.bin/playwright test --list` 从 `web/` 目录运行时正常列出全部 96 个测试

### 解决方案（已实施）

1. **根因是从错误目录运行**：`cd web && npx playwright test` 即可正常工作
2. **添加根 `package.json`**：提供 `npm run test:e2e` 便捷脚本，内部 `cd web && npx playwright test`
3. **npx 缓存**：`/root/.npm/_npx/420ff84f11983ee5/` 包含冲突副本（清理需 `rm -rf`，受沙箱限制未执行）

### 影响分析

- 仅 `web/tests/` 目录
- 无后端改动
- 无代码改动，仅运行方式修正

---

## B-7 【Low】DOMAIN_TO_MODULE 反向查询失败

### 根因分析

- `app/models/test_case.py:146` 定义 `DOMAIN_TO_MODULE = {"basic_call": "基本呼叫", ...}`（domain→module）
- `app/engine/executor.py:843` 调用 `DOMAIN_TO_MODULE.get(test_case.module.value, ...)` — 用 module 的 value（"基本呼叫"）去查 domain→module 映射的 **key**
- "基本呼叫"不是 key 而是 value，`.get()` 返回默认值（也是 "基本呼叫"）
- 结果 `domain = "基本呼叫"`，传给 `registry.get_for_domain("基本呼叫")`
- 但 plugin 的 `supported_domains` 是 `["basic_call", ...]`（英文），匹配失败
- `get_for_domain` 返回 None → 用例被 SKIPPED

### 解决方案

创建反向映射 `MODULE_TO_DOMAIN`，executor 用反向映射：

```python
# app/models/test_case.py 末尾
MODULE_TO_DOMAIN = {v: k for k, v in DOMAIN_TO_MODULE.items()}

# app/engine/executor.py:843
domain = MODULE_TO_DOMAIN.get(test_case.module.value, test_case.module.value)
```

### 影响分析

- `app/models/test_case.py`：加 1 行 `MODULE_TO_DOMAIN`
- `app/engine/executor.py`：改 1 行 import + 1 行调用
- 新增测试验证反向映射

### 执行 Prompt

```
任务：修复 DOMAIN_TO_MODULE 反向查询失败（bug_tracker B-7）。

1. 在 app/models/test_case.py 的 DOMAIN_TO_MODULE 定义后加：
   MODULE_TO_DOMAIN = {v: k for k, v in DOMAIN_TO_MODULE.items()}

2. 修改 app/engine/executor.py:
   - import 行改为：from app.models.test_case import TestCase, YesNo, Module, DOMAIN_TO_MODULE, MODULE_TO_DOMAIN
   - 第 843 行改为：domain = MODULE_TO_DOMAIN.get(test_case.module.value, test_case.module.value)

3. 在 tests/test_executor_template_compat.py 新增测试：
   test_module_to_domain_reverse_mapping：
   - 构造一个 test_case，module=Module.BASIC_CALL
   - 调用 _execute_default
   - 断言 registry.get_for_domain 被调用时参数是 "basic_call" 而非 "基本呼叫"

4. 跑 pytest tests/test_executor_template_compat.py -xvs

5. 更新 docs/bug_tracker.md：把 B-7 从"待修复"移到"已修复"
```

---

## 执行顺序建议

按依赖关系与优先级：

1. **B-1**（High）→ 先修，B-4 依赖 event_bus 正常
2. **B-7**（Low）→ 独立，快速修
3. **B-5**（Medium）→ 独立，快速修
4. **B-3**（Medium）→ 独立，前端改动
5. **B-4**（Medium）→ 依赖 B-1 修复后才能验证 WebSocket
6. **B-2**（High）→ 改动最大，放最后
7. **B-6**（Medium）→ 需实跑确认，可能已自动关闭

---

## 验收标准

- 7 个 bug 全部从"待修复"移到"已修复"
- `pytest tests/ --ignore=tests/integration --ignore=tests/protocol/sip/test_ipc_integration.py -q` 全绿
- `cd web && npx vue-tsc --noEmit && npx vite build` 通过
- Celery worker 重启后能正常处理任务并更新 DB 状态
- 报告中心页面显示执行历史数据
- 执行监控页能自动选中运行中批次
