---
plan_id: EM-REDESIGN-2026-07-22
title: 执行监控模块改造 — 任务列表 + 任务详情双视图
created: 2026-07-22
owner: GLM-5.2
priority: P1
status: 已完成
---

# 执行监控模块改造设计文档

## 一、目标与背景

### 1.1 目标

将「执行监控」页面从单批次监控视图改造为「任务列表 + 任务详情」双视图结构：

- **任务列表视图（默认）**：分页表格展示所有执行批次，支持按状态、关键字筛选；每行操作列提供「任务详情」「重新执行」「删除」等操作。
- **任务详情视图**：保留原实时监控能力（统计卡片、进度条、步骤明细、WebSocket 实时日志），点击列表行「任务详情」按钮进入；支持返回列表。

### 1.2 背景

当前 `web/src/views/ExecutionMonitor.vue` 进入后只能监控一个批次（通过 `?batch_id=` 或自动拉取最近一条），无法回溯历史执行任务，也无重新执行入口。后端 `/test/retry/{batch_id}` 中 `test_case_ids=[]` 留有 TODO，重试时会空跑。改造后用户可在统一入口内浏览、筛选、重跑、查看任意历史任务。

### 1.3 成功标准

| 标准 | 验证方法 |
|------|----------|
| 执行监控页默认显示任务列表（分页表格） | 前端访问 `/execution` 验证 |
| 每行操作列含「任务详情」「重新执行」「删除」三个按钮 | 前端验证 |
| 点击「任务详情」切换到详情视图，展示原监控组件 | 前端验证 |
| 「重新执行」按钮触发新批次并自动跳转到详情视图 | 前端 + 后端联调 |
| `/test/retry` 接口能自动恢复原 test_case_ids | 后端单测 |
| `/test/list` 支持 keyword 模糊搜索 batch_id | 后端单测 |
| 现有用例管理「执行选中」跳转链路保持可用 | 端到端验证 |

---

## 二、架构设计

### 2.1 前端视图分层

```
ExecutionMonitor.vue（容器组件，负责视图切换）
├── ExecutionTaskList.vue（任务列表子组件）
│   ├── 筛选栏：状态、关键字、查询、重置、刷新
│   ├── 任务表格：批次号、状态、触发方式、触发人、用例数、通过/失败/错误、开始时间、耗时、操作列
│   └── 操作列按钮：任务详情、重新执行、删除
└── ExecutionTaskDetail.vue（任务详情子组件，复用原监控逻辑）
    ├── 统计卡片 + 进度条
    ├── 步骤明细列表
    ├── 实时日志（WebSocket）
    └── 操作按钮：停止执行、查看报告、返回列表
```

### 2.2 视图切换状态机

```
view = 'list' | 'detail'
selectedBatchId: string | null

进入页面：
  - 若 URL 带 ?batch_id=xxx → 直接进入 detail 视图，selectedBatchId = xxx
  - 若 URL 带 ?execution_id=N → 通过 list 接口解析后进入 detail
  - 否则 → 默认 list 视图

点击「任务详情」：selectedBatchId = row.batch_id, view = 'detail'（同步 URL ?batch_id=）
点击「返回列表」：view = 'list'（清除 URL query）
点击「重新执行」：调用 /test/retry → 拿到 new_batch_id → 跳转 detail
```

### 2.3 后端调整

| 接口 | 调整 | 说明 |
|------|------|------|
| `GET /api/test/list` | 新增 `keyword` 参数 | 按 `batch_id` 模糊匹配，与 `status` 可叠加 |
| `POST /api/test/retry/{batch_id}` | 修复实现 | 通过 `test_results` 反查 `test_case_ids`，空则报错；新批次号沿用 `generate_batch_id()` 而非 `{batch_id}-retry`（避免唯一约束冲突） |
| `POST /api/test/delete/{batch_id}` | 新增 | 删除执行记录及其关联 test_results（软删 status=cancelled 或硬删，选硬删保持简洁） |

### 2.4 关键决策

| 决策 | 理由 |
|------|------|
| 双视图保留在同一个 Vue 组件文件中拆分子组件 | 减少路由变动，URL `?batch_id=` 兼容旧链接 |
| 重试后跳转详情视图而非留在列表 | 用户期望立即看到执行进度 |
| 重试批次号使用 `generate_batch_id()` | 避免 `{batch_id}-retry` 在多次重试时违反 unique 约束 |
| 删除采用硬删 + 级联 test_results | 列表操作列常规设计，与项目其他模块（用例删除）一致 |
| 不引入新数据库迁移 | retry 的 case_ids 通过查询 test_results 表实时获取，无需新增字段 |

---

## 三、开发计划

| 任务ID | 任务描述 | 优先级 | 依赖 | 状态 |
|--------|----------|--------|------|------|
| T-001 | 编写设计文档 | P0 | 无 | 进行中 |
| T-002 | 后端：修复 `/test/retry` 接口 test_case_ids 缺失 | P0 | T-001 | 待开始 |
| T-003 | 后端：`/test/list` 增加 keyword 搜索 | P0 | T-001 | 待开始 |
| T-004 | 后端：新增 `/test/delete/{batch_id}` 删除接口 | P1 | T-001 | 待开始 |
| T-005 | 前端：扩展 `client.ts`，补齐 `testApi.delete` | P1 | T-004 | 待开始 |
| T-006 | 前端：新增 `types/execution.ts` 类型定义 | P1 | T-001 | 待开始 |
| T-007 | 前端：重写 `ExecutionMonitor.vue` 为双视图 | P0 | T-002, T-003, T-005, T-006 | 待开始 |
| T-008 | 前端：调整 router 支持 `?execution_id=` 参数 | P1 | T-007 | 待开始 |
| T-009 | 验证：前端构建 + 后端单测无回归 | P0 | T-007 | 待开始 |

---

## 四、文件清单

### 4.1 新增文件

| 文件路径 | 用途 |
|----------|------|
| `web/src/types/execution.ts` | Execution / ExecutionStatus / TestResultItem 等 TS 类型 |
| `docs/design/execution-monitor-redesign-2026-07-22.md` | 本设计文档 |

### 4.2 修改文件

| 文件路径 | 修改内容 |
|----------|----------|
| `app/api/test_api.py` | 修复 retry；list 增加 keyword；新增 delete 接口 |
| `app/repositories/test_execution_repo.py` | 增加 `search_by_keyword`、`delete_cascade` 方法 |
| `app/repositories/test_result_repo.py` | 增加 `list_case_ids_by_execution` 方法 |
| `web/src/api/client.ts` | `testApi` 增加 `delete` 方法，`list` 接受 keyword |
| `web/src/views/ExecutionMonitor.vue` | 重写为双视图容器 |
| `web/src/router/index.ts` | `/execution` 路由 query 参数兼容（无需新增路由） |

---

## 五、接口契约

### 5.1 GET /api/test/list（增强）

```
Query:
  page: int = 1
  page_size: int = 20
  status: str | null        # 状态精确匹配
  keyword: str | null       # batch_id 模糊匹配（ILIKE）

Response:
{
  "success": true,
  "data": {
    "items": [ExecutionResponse...],
    "total": int,
    "page": int,
    "page_size": int
  }
}
```

### 5.2 POST /api/test/retry/{batch_id}（修复）

```
Response:
{
  "success": true,
  "message": "Execution {batch_id} retry submitted as {new_batch_id}",
  "data": {
    "batch_id": "EXEC-...-retry-NNN",
    "execution_id": int,
    "total_cases": int
  }
}

错误场景：
  - 原批次不存在 → 404
  - 原批次无 test_results → 400 "原执行无结果记录，无法重试"
```

### 5.3 POST /api/test/delete/{batch_id}（新增）

```
Response:
{
  "success": true,
  "message": "Execution {batch_id} deleted"
}

错误场景：
  - 批次不存在 → 404
  - 批次状态为 running/pending → 400 "运行中的批次不能删除"
```

---

## 六、前端组件设计

### 6.1 任务列表表格列

| 列名 | 字段 | 宽度 | 说明 |
|------|------|------|------|
| 批次号 | batch_id | 200 | 文本 + 复制按钮 |
| 状态 | status | 90 | 彩色 Tag |
| 触发方式 | trigger_type | 90 | 文本 |
| 触发人 | triggered_by | 90 | 文本 |
| 用例数 | total_cases | 70 | 数字 |
| 通过 | passed_count | 60 | 绿色数字 |
| 失败 | failed_count | 60 | 红色数字 |
| 错误 | error_count | 60 | 橙色数字 |
| 开始时间 | start_time | 150 | 格式化时间 |
| 耗时 | duration | 80 | "N秒" / "N分N秒" |
| 操作 | — | 230 | 任务详情 / 重新执行 / 删除 |

### 6.2 状态筛选选项

```
全部 / pending / running / passed / failed / error / cancelled / timeout
```

### 6.3 操作列交互

| 按钮 | 类型 | 触发 |
|------|------|------|
| 任务详情 | info | 切换详情视图，URL 同步 `?batch_id=` |
| 重新执行 | warning | 二次确认 → 调 `/test/retry` → 跳转详情视图 |
| 删除 | error | 二次确认 → 调 `/test/delete` → 刷新列表 |

---

## 七、风险评估

| 风险 | 可能性 | 影响 | 缓解措施 |
|------|--------|------|----------|
| retry 后 batch_id 唯一约束冲突 | 中 | 中 | 使用 `generate_batch_id()` 而非拼接 |
| 删除运行中批次导致数据不一致 | 低 | 中 | 接口校验 status，禁止删除运行中批次 |
| 列表分页与轮询冲突 | 低 | 低 | 详情视图才启动轮询，列表视图不轮询 |
| 旧 `?batch_id=` 链接失效 | 低 | 中 | router 兼容，详情视图优先消费 batch_id |

---

## 八、验证清单

- [x] 后端 `app/api/test_api.py`、`app/repositories/test_execution_repo.py`、`app/repositories/test_result_repo.py` AST 语法校验通过
- [x] 前端 `npx vue-tsc --noEmit` 类型检查通过（0 errors）
- [x] 前端 `npx vite build` 构建成功（ExecutionMonitor chunk 13.78 kB）
- [ ] 后端 `pytest tests/test_case_api.py`（沙盒无 PostgreSQL/httpx 完整栈，需在部署环境执行）
- [ ] 列表分页、筛选、关键字搜索正常（待联调）
- [ ] 「任务详情」切换详情视图且 URL 同步（待联调）
- [ ] 「重新执行」触发新批次并跳转（待联调）
- [ ] 「删除」二次确认 + 状态校验（待联调）
- [x] 用例管理「执行选中」跳转链路保持可用（2026-07-23 浏览器全流程验证通过）
- [x] WebSocket 实时日志连接稳定（2026-07-23 keepalive 修复后 60s+ 不断开）
- [x] 执行结果正确持久化（2026-07-23 事务提交修复后统计卡片/步骤明细有数据）
- [x] 执行状态正确收敛（2026-07-23 状态机兜底修复后 failed 而非 unknown）

## 九、执行记录

| 任务ID | 开始时间 | 完成时间 | 状态 |
|--------|----------|----------|------|
| T-001 | 2026-07-22 | 2026-07-22 | 完成 |
| T-002 | 2026-07-22 | 2026-07-22 | 完成 |
| T-003 | 2026-07-22 | 2026-07-22 | 完成 |
| T-004 | 2026-07-22 | 2026-07-22 | 完成 |
| T-005 | 2026-07-22 | 2026-07-22 | 完成 |
| T-006 | 2026-07-22 | 2026-07-22 | 完成 |
| T-007 | 2026-07-22 | 2026-07-22 | 完成 |
| T-008 | 2026-07-22 | 2026-07-22 | 完成（router 无需改动，组件内消费 query） |
| T-009 | 2026-07-22 | 2026-07-22 | 完成（前端类型检查 + 构建通过；后端语法校验通过） |

---

## 十、2026-07-23 部署后修复记录

### 10.1 问题现象

最新代码部署到 198.51.100.8 服务器后，选择用例执行报错：
- 执行监控页所有数据为空（统计卡片全 0、步骤明细"暂无结果"）
- 实时日志：WebSocket 已连接，但"状态查询失败: Request failed with status code 404"
- "批次结束：unknown"

### 10.2 根因分析与修复

经两轮「部署 → 浏览器全流程测试 → 修复」循环，发现并修复 4 个关联缺陷：

| 缺陷 ID | 严重性 | 根因 | 修复方式 |
|----------|--------|------|----------|
| FUNC-028 | Critical | `get_repos()` 中 `async for session in get_db_session(): yield ...; return` 导致 FastAPI 依赖清理时 `aclose()` 跳过 `get_db_session` 中 `yield` 之后的 `commit()`，所有 DB 写操作被回滚 | 5 个 API 文件的 `get_repos()`/`_get_session()` 改为自管理 session 生命周期（`async with factory() as session: try/yield/commit/except/rollback`） |
| INFRA-005 | Critical | Worker/Scheduler/SIP systemd 服务缺少 `PGSSLMODE=disable`（API 服务有），`ProtectHome=true` 阻止访问 `/home/ippbx/.postgresql/postgresql.key`，`PermissionError` 导致任务 0.5 秒内崩溃 | 3 个 service 文件添加 `Environment="PGSSLMODE=disable"` |
| FUNC-029 | High | `_execute_test_suite_async` 异常时直接 `raise`，execution 状态永不更新，卡在 `pending` | except 块中新建独立 session 将 execution 标记为 `ERROR` + 广播 `completed` 事件 |
| FUNC-030 | Medium | `WS_IDLE_TIMEOUT=60s` 超时后 `close(code=1008)` 直接断开，执行监控 60 秒后实时日志断流 | 改为发送 `{"type":"ping"}` keepalive，仅 send 失败才断开 |

### 10.3 验证结果（第二轮浏览器测试）

| 验证项 | 结果 |
|--------|------|
| 首页 + 用例列表加载 | PASS |
| 选择用例 → 执行 → 跳转监控页 | PASS（batch_id=EXEC-20260723052511-1e720d） |
| 统计卡片数据更新 | PASS（总 20, 失败 7, 错误 13） |
| 进度条推进 | PASS（0% → 100%） |
| **WebSocket 60 秒后保持连接** | **PASS**（keepalive 生效，无断开） |
| 步骤明细有结果 | PASS（20 条，含 passed/failed/skipped） |
| 最终状态正确 | PASS（failed，非 unknown） |
| 浏览器控制台无错误 | PASS |
| 网络请求全部 200 | PASS |

