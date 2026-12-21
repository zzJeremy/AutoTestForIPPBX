# 用例级设备绑定与多设备对呼对测设计

- 日期：2026-11-26
- 状态：已实现（本轮）
- 上游约束：用例级设备绑定（用户决策）；多台设备未指定时明确报错，不静默回退（沿用上一轮"不静默回退"原则）

## 1. 背景

上一轮把架构收紧为"单设备"：只允许配置一台被测设备、执行强制解析唯一设备。实际测试环境存在**多台被测设备对呼对测**场景：设备 A 上的主叫分机呼叫设备 B 上的被叫分机（经 A 的出局路由送至 B），需要重构支持多设备。

用户决策：

1. **用例级设备绑定**（而非执行级双端选择）：每条用例绑定主叫/被叫设备 ID，同批次可混跑不同设备组合。
2. 执行请求未指定设备且库里有多台设备 → **明确报错要求选择**。

## 2. 数据模型

`test_cases` 新增两列（Alembic `b3c4d5e6f7a8`，head 之上）：

| 列 | 含义 |
|---|---|
| `caller_device_id` | 主叫侧被测设备 ID（devices.id）；空 = 执行级设备 / 唯一设备 |
| `callee_device_id` | 被叫侧被测设备 ID；空或等于主叫设备 = 本机对呼（历史行为） |

两列均可空、无外键（与现有用例表风格一致）；绑定不存在设备由 API 校验 + 执行期解析兜底。

## 3. device_config 契约（核心）

顶层扁平字段**始终是主叫侧设备**（完全向后兼容，引擎既有读取不变）；跨机对呼时被叫侧设备在嵌套键下：

```jsonc
{
  "device_id": 7, "sip_registrar": "198.51.100.22:5060", "sip_password": "…",  // 主叫侧（原样）
  "callee_device": {                       // 仅跨机对呼时存在
    "device_id": 8, "sip_registrar": "198.51.100.23:5060", "sip_password": "…"
  }
}
```

### 3.1 解析优先级（`resolve_case_device_config`）

1. 用例 `caller_device_id` 绑定 → 从 DB 解析（忽略执行级显式覆盖）；
2. 未绑定 → 执行级 `device_config` 原样（提交时已解析）；
3. 都没有 → 唯一设备自动解析；0 台报错、多台报错（要求选择）。

被叫侧：`callee_device_id` 非空且 ≠ 主叫设备 → 解析进嵌套 `callee_device`；否则本机对呼。

放置：`app/engine/case_devices.py` 是 engine 侧门面（分层规则 workers ↛ services，engine → services 合法）；`app/services/device_config.py` 保留单设备解析与 `callee_device_config` / `resolve_role_registrar` 助手。

## 4. 引擎行为

| 环节 | 行为 |
|---|---|
| 主叫 register | 主叫侧 registrar + 密码（不变） |
| 被叫 register（显式步骤） | `extension == callee_number` 且存在 callee_device → 对端 registrar/密码；步骤显式参数优先 |
| 被叫自动注册（`SipUaSession`） | call 前自动注册被叫：跨机用对端 registrar/密码；本机与主叫共用（历史行为）。主叫步骤显式 `password` 不代表对端凭据，跨机时被叫显式值只认 `to_password` |
| call to_uri | 默认**主叫侧域**（INVITE 交给主叫设备出局路由到对端——被测行为是主叫设备的路由）；用例 `parameters.callee_registrar` 可显式改指对端（直连对接场景） |
| 默认链 basic_call | `register_callee` 用对端 registrar + 对端密码（`to_password` 参数优先） |
| expected_status/expected_end_reason | 写入**用例级** device_config（`_StepRunState.device_config`），不再写共享上下文 |
| UA 回退解析（`_resolve_step_ua`） | 优先 `state.device_config.ua_id`，回退 context（兼容旧构造） |

## 5. 执行编排（worker）

`_execute_test_suite_async` 在号码自愈后、租约前逐用例解析（`_resolve_case_device_configs`）：

- 解析失败（绑定设备不存在 / 多台未指定 / 零设备）→ 该用例记 **SKIPPED（device_unresolved）**，不阻断批次；
- `_lease_resources` 扩展：用例级绑定的主叫侧 + 嵌套被叫侧设备键全部纳入设备租约，防两批次并发打同一台设备；
- `_run_sequential` / `_run_concurrent` 把 `case_device_configs[case.id]` 作为 `device_config` 传入 `executor.execute_test_case`，用例间配置隔离（并发安全）。

retry/resume 复制执行级 `device_config`，用例级绑定在执行期重解析——绑定变更后重试即时生效。

## 6. API 与导入导出

- `TestCaseCreate/Update/Response` 增加两字段；`case_crud` 创建/更新校验设备存在（`_validate_device_bindings`）。
- Excel 模板新增可选列 **主叫设备 / 被叫设备**（按设备名称匹配）：导入经 `case_service.attach_device_bindings` 解析为 ID（JSON 导入同路径，已带 ID 的校验存在性）；导出时 id→name 反查填列。

## 7. 前端

- 设备管理：放开单设备限制（可添加多台），保留加载态改进。
- 用例列表：恢复"默认执行设备"下拉（唯一设备自动选中，多台默认选第一台可改选）；用例表单号码区新增 **主叫设备 / 被叫设备** 选择（被叫留空 = 本机对呼）。
- `buildExecutionRequest` 仍要求默认设备 ID（未绑定用例的执行对象），凭据不落前端。

## 8. 验证

- 后端：`atip unit` 2249 例 2222 passed / 0 failed / 28 skipped（新增设备绑定、角色注册、用例级解析、租约扩展、worker 隔离等回归）。
- 架构门禁：`atip check` ruff 0 + 分层 7/7（engine→services 方向合法，workers 经 engine 门面）。
- 前端：`atip front all` vitest 73 passed / vue-tsc 0 错 / build 成功。
- Playwright e2e（device-manage / execution-device-selection）按多设备语义更新；实机回归待 lease 预约后执行。
