# IPPBX 自动化测试平台 — 测试用例模板对齐改造 Todo List

> 生成日期：2026-06-29
> 依据：`app/services/testcase_io.py`（32 字段模板，唯一实现）+ `cases.json`（5 条示例用例）+ 现有 `app/` `web/` 代码
> 目标：使前后端实现与测试用例模板完全对齐，5 条示例用例可一键导入并通过校验

---

## 0. 差异分析摘要

### 0.1 字段覆盖差距（32 模板字段 vs `test_cases` 表）

| 模板字段 | 现状 | 差距 |
|---|---|---|
| case_id（TC-CALL-001） | case_id（TC_BASIC_001） | 格式校验规则不一致 |
| case_name | name | 字段名不一致 |
| module（中文枚举 12 项） | domain（英文枚举 11 项） | 枚举值/语言不一致，缺"路由呼叫/号码变换"语义 |
| sub_function | feature | 字段名/语义不一致 |
| req_product_id | — | **缺失** |
| req_test_id | — | **缺失** |
| priority（P0/P1/P2/P3） | priority（P0_CRITICAL…） | 枚举值不一致 |
| case_type | — | **缺失** |
| device_model | — | **缺失** |
| board_type | — | **缺失** |
| caller_interface | — | **缺失** |
| callee_interface | — | **缺失** |
| trunk_direction | — | **缺失** |
| protocol | — | **缺失**（仅 `signaling_traces` 表有） |
| access_mode | — | **缺失** |
| dtmf_mode | — | **缺失** |
| caller_number | 仅在 `parameters` JSON 内 | **缺失独立列** |
| callee_number | 仅在 `parameters` JSON 内 | **缺失独立列** |
| precondition | preconditions | 字段名不一致 |
| test_steps（编号文本） | steps（JSON list） | **格式不兼容** |
| expected_result | expected_result | ✓ |
| verify_points | — | **缺失** |
| verify_method | — | **缺失** |
| timeout_sec | timeout | 字段名不一致 |
| retry_count | retry_count | ✓ |
| is_concurrent | — | **缺失** |
| need_capture | — | **缺失** |
| status（草稿/评审中/已激活/已废弃） | — | **缺失**（前端硬编码 'active'） |
| designer | — | **缺失** |
| create_date | created_at | 类型不一致（date vs datetime） |
| update_date | updated_at | 类型不一致 |
| remark | — | **缺失** |

**统计**：32 个模板字段中，仅 3 个完全匹配，6 个改名/语义不一致，**23 个完全缺失**。

### 0.2 接口差距

| 接口能力 | 现状 | 差距 |
|---|---|---|
| Excel 模板下载 | — | **缺失** |
| Excel 导入（.xlsx） | case_api.py 注释"coming soon" | **未实现** |
| Excel 导出 | — | **缺失** |
| 用例校验 | testcase_io.py 有 validate 命令但无 API | **缺失** |
| 下拉选项字典 | `/case/domains` `/case/priorities` | 仅 2 组，模板有 12 组 |
| 复合筛选 | keyword/domain/priority | 缺 module/status/case_type/device_model/protocol |
| 用例详情按 case_id 查询 | 仅按 int id | 缺按字符串 case_id 查询 |

### 0.3 执行引擎差距

- `TestExecutor._execute_default` 仅识别 `basic_call/supplementary/trunk` 三个域的默认链
- `test_steps` 字段当前期望 JSON list，模板为编号文本（"1.主叫摘机;\n2.拨号xxx;"）→ 解析器缺失
- `verify_points` / `verify_method` → 无验证服务实现
- `is_concurrent` → 无并发执行支持
- `need_capture` → 无抓包触发逻辑
- 缺 Web/SSH/E1/DTMF 插件对应模板用例 TC-MGT-001 / TC-ALM-001

### 0.4 前端差距

- `TestCaseList.vue` 表格列仅 5 列，模板要求展示模块/优先级/状态/设备型号/设计者/更新日期等
- 创建/编辑表单仅 4 个字段，缺 28+ 字段
- 步骤编辑器为 `{name, plugin, action, paramsJson}` JSON 形态，与模板的编号文本不一致
- 无 Excel 模板下载/导入/导出/校验按钮
- 无用例详情页（`/cases/:id` 路由未注册）
- `domainOptions` / `priorityOptions` 硬编码，未与后端 `/case/dropdowns` 同步

---

## 1. 📁 前端 Todo

### 1.1 用例列表页改造（`web/src/views/TestCaseList.vue`）

| # | 任务 | 涉及文件/模块 | 优先级 |
|---|---|---|---|
| F-101 | 表格列重构：用例ID/名称/模块/子功能/优先级/用例类型/设备型号/协议/状态/设计者/更新日期/操作 | `TestCaseList.vue` columns 定义 | 高 |
| F-102 | 筛选栏扩展：增加 module/status/case_type/device_model/protocol 下拉筛选项 | `TestCaseList.vue` filters | 高 |
| F-103 | 下拉选项改为从 `/api/case/dropdowns` 动态加载（移除硬编码 domainOptions/priorityOptions） | `TestCaseList.vue` + `api/client.ts` | 高 |
| F-104 | 状态列改用 `n-tag` 彩色标签（草稿=灰、评审中=蓝、已激活=绿、已废弃=红） | `TestCaseList.vue` | 中 |
| F-105 | 优先级列彩色标签（P0=红、P1=橙、P2=蓝、P3=灰） | `TestCaseList.vue` | 中 |
| F-106 | 工具栏新增按钮：下载模板/导入Excel/导出Excel/校验/批量激活/批量废弃 | `TestCaseList.vue` 工具栏 | 高 |
| F-107 | 选中行后支持"批量执行"已存在，补充"仅执行已激活用例"开关 | `TestCaseList.vue` | 中 |
| F-108 | 分页响应字段对齐后端（itemCount/total） | `TestCaseList.vue` pagination | 中 |

### 1.2 用例表单（创建/编辑）改造

| # | 任务 | 涉及文件/模块 | 优先级 |
|---|---|---|---|
| F-201 | 表单字段全量补齐（32 字段）按模板分组：基本信息/需求追溯/分类标签/接口协议/号码/流程内容/执行配置/元数据 | `TestCaseList.vue` 创建/编辑 modal | 高 |
| F-202 | 用例 ID 输入框增加格式提示与校验（正则 `^TC-[A-Z]+-\d{3,}$`） | `TestCaseList.vue` | 高 |
| F-203 | module 选择联动 sub_function 候选（按模板的 12 个模块枚举） | `TestCaseList.vue` + 新建 `caseOptions.ts` | 中 |
| F-204 | test_steps 编辑器改为"编号文本多行 textarea"模式，保留 Alt+Enter 编号样式（与 Excel 一致） | `TestCaseList.vue` step editor | 高 |
| F-205 | verify_method 改为多选 checkbox（SIP信令/CDR话单/SSH命令/Web网管/RTP媒体/话机状态/告警日志） | `TestCaseList.vue` | 中 |
| F-206 | is_concurrent / need_capture 改为 `n-switch` | `TestCaseList.vue` | 低 |
| F-207 | timeout_sec / retry_count 数字输入（默认 30 / 1） | `TestCaseList.vue` | 中 |
| F-208 | create_date / update_date 改为日期选择器，新建时默认今天 | `TestCaseList.vue` | 低 |
| F-209 | 表单提交前调用 `/api/case/validate` 做一次校验，校验失败阻止提交并展示错误清单 | `TestCaseList.vue` + `api/client.ts` | 高 |
| F-210 | 编辑回填：保留现有 parameters JSON 兼容字段（from_extension 等迁移到 caller_number/callee_number），并提供数据迁移提示 | `TestCaseList.vue` openEditModal | 中 |

### 1.3 Excel 导入导出 UI

| # | 任务 | 涉及文件/模块 | 优先级 |
|---|---|---|---|
| F-301 | "下载模板"按钮：调用 `/api/case/template` 下载 `IPPBX测试用例模板.xlsx` | `TestCaseList.vue` + `api/client.ts` | 高 |
| F-302 | "导入 Excel"对话框：上传 `.xlsx`，调用 `/api/case/import`，展示导入结果（成功数/失败行/校验错误列表） | `TestCaseList.vue` import modal | 高 |
| F-303 | "导出 Excel"按钮：按当前筛选条件调用 `/api/case/export` 下载 | `TestCaseList.vue` + `api/client.ts` | 中 |
| F-304 | "校验"按钮：上传 Excel 调用 `/api/case/validate`，展示错误明细（行号+字段+原因） | `TestCaseList.vue` | 中 |

### 1.4 用例详情页（新增）

| # | 任务 | 涉及文件/模块 | 优先级 |
|---|---|---|---|
| F-401 | 新建 `web/src/views/TestCaseDetail.vue`，展示全部 32 字段（按 8 组卡片排版） | `views/TestCaseDetail.vue` | 中 |
| F-402 | 详情页内"执行历史"区块：展示该用例最近 N 次执行结果 | `TestCaseDetail.vue` + `api/client.ts` | 中 |
| F-403 | 详情页"关联需求"区块：展示 req_product_id / req_test_id 双追溯链接（外链到需求库） | `TestCaseDetail.vue` | 低 |
| F-404 | 路由注册 `/cases/:id` → `TestCaseDetail` | `web/src/router/index.ts` | 中 |
| F-405 | 列表行点击跳转详情页 | `TestCaseList.vue` | 中 |

### 1.5 API 客户端补齐（`web/src/api/client.ts`）

| # | 任务 | 涉及文件/模块 | 优先级 |
|---|---|---|---|
| F-501 | `caseApi.dropdowns()` → GET `/case/dropdowns` | `api/client.ts` | 高 |
| F-502 | `caseApi.validate(data)` → POST `/case/validate` | `api/client.ts` | 高 |
| F-503 | `caseApi.template()` → GET `/case/template`（blob 下载） | `api/client.ts` | 高 |
| F-504 | `caseApi.exportExcel(params)` → GET `/case/export`（blob 下载） | `api/client.ts` | 中 |
| F-505 | `caseApi.importExcel(file)` → POST `/case/import`（FormData） | `api/client.ts` | 高 |
| F-506 | `caseApi.detailByCaseId(caseId: string)` → GET `/case/by-case-id/:caseId` | `api/client.ts` | 中 |
| F-507 | `caseApi.batchUpdateStatus(ids, status)` → POST `/case/batch-status` | `api/client.ts` | 中 |

### 1.6 类型定义与下拉选项配置

| # | 任务 | 涉及文件/模块 | 优先级 |
|---|---|---|---|
| F-601 | 新建 `web/src/types/case.ts` 定义 TestCase 接口（32 字段） | `types/case.ts` | 高 |
| F-602 | 新建 `web/src/composables/useCaseDropdowns.ts` 缓存下拉选项 | `composables/useCaseDropdowns.ts` | 中 |
| F-603 | 新建 `web/src/constants/caseOptions.ts` 与后端枚举对齐（module/priority/case_type/device_model/board_type/interface/trunk_direction/protocol/access_mode/dtmf_mode/yesno/status） | `constants/caseOptions.ts` | 高 |

### 1.7 Playwright E2E 测试同步更新

| # | 任务 | 涉及文件/模块 | 优先级 |
|---|---|---|---|
| F-701 | `web/tests/test-case-list.spec.ts` 适配新表格列与筛选栏 | `tests/test-case-list.spec.ts` | 高 |
| F-702 | 新增 Excel 导入/导出 E2E 用例 | `tests/test-case-list.spec.ts` | 中 |
| F-703 | 新增用例详情页 E2E 用例 | `tests/test-case-detail.spec.ts` | 低 |

---

## 2. 📁 后端 Todo

### 2.1 数据模型扩展（`app/models/test_case.py`）

| # | 任务 | 涉及文件/模块 | 优先级 |
|---|---|---|---|
| B-101 | `TestCase` 模型新增 20+ 列：sub_function, req_product_id, req_test_id, case_type, device_model, board_type, caller_interface, callee_interface, trunk_direction, protocol, access_mode, dtmf_mode, caller_number, callee_number, verify_points, verify_method, is_concurrent, need_capture, status, designer, remark, create_date, update_date | `app/models/test_case.py` | 高 |
| B-102 | 新增枚举：`Module`(12 项中文枚举)、`CaseType`、`DeviceModel`、`BoardType`、`InterfaceType`、`TrunkDirection`、`ProtocolType`、`AccessMode`、`DtmfMode`、`YesNo`、`CaseStatus` | `app/models/test_case.py` | 高 |
| B-103 | `Priority` 枚举值改为 `P0/P1/P2/P3`（去掉 `_CRITICAL` 等后缀），并提供旧值兼容映射 | `app/models/test_case.py` | 高 |
| B-104 | `test_steps` 字段类型保持 `Text`（编号文本），新增 `steps_json` JSON 列存储解析后的可执行步骤（双写） | `app/models/test_case.py` | 中 |
| B-105 | 增加 `case_id` 格式约束（应用层正则 `^TC-[A-Z]+-\d{3,}$`） | `app/models/test_case.py` | 中 |

### 2.2 数据库迁移

| # | 任务 | 涉及文件/模块 | 优先级 |
|---|---|---|---|
| B-201 | 生成 Alembic 迁移脚本 `add_test_case_template_fields`：新增列 + 枚举扩展 + Priority 枚举值迁移 | `alembic/versions/xxx_add_test_case_template_fields.py` | 高 |
| B-202 | 迁移脚本内提供数据迁移逻辑：旧 `domain`（英文）→ `module`（中文）映射；`name` → `case_name`；`preconditions` → `precondition`；`timeout` → `timeout_sec` | 同上 | 高 |
| B-203 | 迁移完成后回填 5 条示例用例（来自 `cases.json`）作为系统初始化数据 | `scripts/seed_sample_cases.py` | 中 |
| B-204 | 在测试环境执行 `alembic upgrade head` 验证 | `test.db`（SQLite） + Postgres | 高 |

### 2.3 Repository 层（`app/repositories/test_case_repo.py`）

| # | 任务 | 涉及文件/模块 | 优先级 |
|---|---|---|---|
| B-301 | 新增 `list_by_module` / `list_by_status` / `list_by_case_type` / `list_by_device_model` | `test_case_repo.py` | 中 |
| B-302 | 新增 `get_by_case_id_str(case_id: str)` 按字符串 ID 查询 | `test_case_repo.py` | 中 |
| B-303 | `list()` 方法支持复合过滤（module/status/case_type/device_model/protocol） | `test_case_repo.py` + `base.py` | 高 |
| B-304 | 新增 `batch_update_status(ids: list[int], status: CaseStatus)` | `test_case_repo.py` | 中 |
| B-305 | 新增 `search(keyword)` 全字段模糊搜索（case_id/name/sub_function/verify_points 等） | `test_case_repo.py` | 中 |

### 2.4 Schema 层（`app/api/schemas.py`）

| # | 任务 | 涉及文件/模块 | 优先级 |
|---|---|---|---|
| B-401 | `TestCaseCreate` / `TestCaseUpdate` / `TestCaseResponse` 全量补齐 32 字段 | `app/api/schemas.py` | 高 |
| B-402 | 新增 `TestCaseValidateRequest` / `TestCaseValidateResponse`（含错误列表） | `app/api/schemas.py` | 高 |
| B-403 | 新增 `DropdownGroups` 响应模型（返回 12 组下拉选项） | `app/api/schemas.py` | 高 |
| B-404 | 新增 `ImportResult` 响应模型（success_count/failed_count/errors[]） | `app/api/schemas.py` | 高 |
| B-405 | `verify_method` 字段定义为 `list[str]`，入参时支持逗号分隔字符串自动拆分 | `app/api/schemas.py` | 中 |

### 2.5 case_api 端点扩展（`app/api/case_api.py`）

| # | 任务 | 涉及文件/模块 | 优先级 |
|---|---|---|---|
| B-501 | `GET /api/case/template` 下载 Excel 模板（复用 `testcase_io.generate_template`） | `case_api.py` + `testcase_io.py` | 高 |
| B-502 | `POST /api/case/import` 实现真正的 Excel 导入（调用 `testcase_io.import_excel` + `validate_cases`） | `case_api.py` | 高 |
| B-503 | `GET /api/case/export` 按筛选条件导出 Excel（调用 `testcase_io.export_excel`） | `case_api.py` | 中 |
| B-504 | `POST /api/case/validate` 接收 Excel/JSON 校验，返回错误清单 | `case_api.py` | 高 |
| B-505 | `GET /api/case/dropdowns` 返回全部 12 组下拉选项 | `case_api.py` | 高 |
| B-506 | `GET /api/case/by-case-id/{case_id}` 按字符串 case_id 查询 | `case_api.py` | 中 |
| B-507 | `POST /api/case/batch-status` 批量更新用例状态 | `case_api.py` | 中 |
| B-508 | `list_cases` 端点扩展过滤参数：module/status/case_type/device_model/protocol/board_type | `case_api.py` | 高 |
| B-509 | `import` 端点支持 `dry_run=1` 参数：仅校验不入库 | `case_api.py` | 中 |
| B-510 | 将 `testcase_io.py` 复制/软链到 `app/services/testcase_io.py` 作为后端服务模块 | `app/services/testcase_io.py` | 高 |

### 2.6 测试执行引擎（`app/engine/executor.py` + `app/services/`）

| # | 任务 | 涉及文件/模块 | 优先级 |
|---|---|---|---|
| B-601 | 新增 `StepParser` 服务：将模板的编号文本 `test_steps` 解析为 `list[StepDef]`（识别"摘机/拨号/挂机/拨 *57* 登记前转"等动作） | `app/services/step_parser.py` | 高 |
| B-602 | `TestExecutor.execute_test_case` 改造：优先使用 `steps_json`，回退到 `StepParser.parse(test_steps)` | `app/engine/executor.py` | 高 |
| B-603 | 新增 `VerifyService`：按 `verify_method` 分发到对应校验器（SIP信令/CDR/RTP/SSH/Web/告警） | `app/services/verify_service.py` | 高 |
| B-604 | 实现 `SipSignalVerifier`：检查 INVITE→100→180→200→ACK→BYE 完整性 | `app/services/verifiers/sip_signal.py` | 高 |
| B-605 | 实现 `CdrVerifier`：查询 IPPBX CDR 接口，校验主被叫/时长/EndReason | `app/services/verifiers/cdr.py` | 高 |
| B-606 | 实现 `RtpVerifier`：检查 RTP 包计数 > 0 | `app/services/verifiers/rtp.py` | 中 |
| B-607 | 实现 `SshVerifier`：执行远程命令并匹配关键字（用于 TC-ALM-001 LOS 告警） | `app/services/verifiers/ssh.py` | 高 |
| B-608 | 实现 `WebVerifier`：检查 HTTP 状态码、DOM 元素、Session（用于 TC-MGT-001） | `app/services/verifiers/web.py` | 中 |
| B-609 | 实现 `AlarmVerifier`：查询 Web 告警 API，匹配告警级别与时间戳 | `app/services/verifiers/alarm.py` | 中 |
| B-610 | `TestExecutor` 支持 `is_concurrent=true` 时并发执行（asyncio.gather） | `app/engine/executor.py` | 中 |
| B-611 | `TestExecutor` 支持 `retry_count` 自动重试（失败后递增重试） | `app/engine/executor.py` | 中 |
| B-612 | `TestExecutor` 支持 `need_capture=true` 时触发信令抓包（tcpdump/tshark 启停） | `app/engine/executor.py` + `app/services/capture_service.py` | 中 |
| B-613 | `TestExecutor` 严格遵守 `timeout_sec`（单用例超时取消） | `app/engine/executor.py` | 高 |

### 2.7 能力插件补齐（`app/capabilities/`）

| # | 任务 | 涉及文件/模块 | 优先级 |
|---|---|---|---|
| B-701 | `SipTerminalPlugin` 补充 `register_forward` / `cancel_forward` 动作（用于 TC-SUP-001 *57*/#57#） | `app/capabilities/sip_terminal_plugin.py` | 高 |
| B-702 | `SipTerminalPlugin` 补充 `send_dtmf` 动作（支持带内/RFC2833/SIP INFO） | 同上 | 中 |
| B-703 | 完善 `WebPagePlugin`：实现 `login` / `logout` / `check_menu` / `check_alarm_list` 动作 | `app/capabilities/web_page_plugin.py` | 高 |
| B-704 | 新增 `SshPlugin`：执行远程命令、查询告警状态 | `app/capabilities/ssh_plugin.py` | 高 |
| B-705 | 新增 `E1TrunkPlugin`：注入 LOS/RAI/AIS 告警、查询链路状态 | `app/capabilities/e1_trunk_plugin.py` | 中 |
| B-706 | 新增 `SipTrunkPlugin`：模拟对端中继响应（用于 TC-TRK-001 出局呼叫） | `app/capabilities/sip_trunk_plugin.py` | 中 |
| B-707 | `PluginRegistry.get_for_domain` 扩展：device_mgmt→WebPage、alarm→Ssh+E1Trunk、trunk→SipTrunk | `app/engine/plugin_registry.py` | 高 |

### 2.8 场景模板（`app/scenarios/`）

| # | 任务 | 涉及文件/模块 | 优先级 |
|---|---|---|---|
| B-801 | 新增 `basic_call_scenario.py`：TC-CALL-001 完整流程（注册→呼叫→通话→挂机→校验） | `app/scenarios/basic_call_scenario.py` | 高 |
| B-802 | 新增 `call_forward_scenario.py`：TC-SUP-001 前转登记→呼叫→撤销流程 | `app/scenarios/call_forward_scenario.py` | 高 |
| B-803 | 新增 `sip_trunk_outbound_scenario.py`：TC-TRK-001 出局呼叫（含号码变换校验） | `app/scenarios/sip_trunk_outbound_scenario.py` | 中 |
| B-804 | 新增 `web_login_scenario.py`：TC-MGT-001 Web 网管登录/注销 | `app/scenarios/web_login_scenario.py` | 中 |
| B-805 | 新增 `e1_alarm_scenario.py`：TC-ALM-001 LOS 告警注入与恢复 | `app/scenarios/e1_alarm_scenario.py` | 中 |

### 2.9 后端单元测试与集成测试（`tests/`）

| # | 任务 | 涉及文件/模块 | 优先级 |
|---|---|---|---|
| B-901 | `tests/test_testcase_io.py`：覆盖 generate/import/export/validate 四个子命令 | `tests/test_testcase_io.py` | 高 |
| B-902 | `tests/test_case_api.py`：覆盖 /template /import /export /validate /dropdowns /by-case-id 端点 | `tests/test_case_api.py` | 高 |
| B-903 | `tests/test_step_parser.py`：覆盖编号文本 → StepDef 转换（含 *57* / #57# 特殊字符） | `tests/test_step_parser.py` | 高 |
| B-904 | `tests/test_verify_service.py`：mock 各 verifier，覆盖 pass/fail 场景 | `tests/test_verify_service.py` | 中 |
| B-905 | `tests/test_executor_template_compat.py`：5 条示例用例端到端执行（mock 插件） | `tests/test_executor_template_compat.py` | 高 |
| B-906 | `tests/test_migration.py`：旧 schema → 新 schema 数据迁移正确性 | `tests/test_migration.py` | 中 |

---

## 3. 📁 联调 & 测试 Todo

### 3.1 数据流联调

| # | 任务 | 涉及范围 | 优先级 |
|---|---|---|---|
| T-101 | 验证"下载模板 → Excel 编辑 → 导入 → 列表展示"全链路 | 前端 + `/case/template` `/case/import` | 高 |
| T-102 | 验证"列表筛选 → 导出 Excel → 重新导入"闭环无字段丢失 | 前端 + `/case/export` | 高 |
| T-103 | 验证"创建用例 → 表单校验 → 提交 → 详情页展示 32 字段"完整流程 | 前端表单 + `/case/validate` `/case/create` | 高 |
| T-104 | 验证"批量激活 → 批量执行 → 仅已激活用例参与"业务规则 | 前端 + `/case/batch-status` + executor | 中 |
| T-105 | 验证旧数据迁移后字段映射正确（domain→module、name→case_name 等） | alembic 迁移脚本 | 高 |

### 3.2 5 条示例用例执行验证

| # | 任务 | 涉用例 | 优先级 |
|---|---|---|---|
| T-201 | TC-CALL-001 本局互拨：mock SIP UA，校验 SIP 信令序列 + CDR + RTP | SIP 终端插件 + CDR/RTP verifier | 高 |
| T-202 | TC-SUP-001 无条件前转：mock 三个 UA（A/B/C），校验 INVITE 改发 | SIP 终端插件 + SIP 信令 verifier | 高 |
| T-203 | TC-TRK-001 SIP 中继出局：mock 测试系统对端，校验号码变换（去 9） | SipTrunk 插件 + CDR verifier | 中 |
| T-204 | TC-MGT-001 Web 网管登录：mock IPPBX Web 服务，校验 Session/DOM | WebPage 插件 + Web verifier | 中 |
| T-205 | TC-ALM-001 E1 LOS 告警：mock SSH 输出 + Web 告警 API，校验告警关键字 | Ssh 插件 + Alarm verifier | 中 |

### 3.3 回归测试

| # | 任务 | 涉及范围 | 优先级 |
|---|---|---|---|
| T-301 | 既有 47 个 Playwright 用例全量回归（前端 UI 改造后） | `web/tests/*.spec.ts` | 高 |
| T-302 | 后端 pytest 全量回归（含数据库、API、executor） | `tests/` | 高 |
| T-303 | 性能验证：导入 1000 条用例 < 10s；列表分页 < 500ms | 前后端 | 中 |
| T-304 | 数据库迁移在空库/有数据两种场景下均通过 | alembic | 高 |

### 3.4 文档与配置同步

| # | 任务 | 涉及文件 | 优先级 |
|---|---|---|---|
| T-401 | 更新 `docs/dev_plan.md`：将本 Todo List 拆解为 P0/P1 任务条目 | `docs/dev_plan.md` | 中 |
| T-402 | 更新 `docs/project_status.md`：新增"测试用例模板对齐"里程碑 | `docs/project_status.md` | 中 |
| T-403 | 新增 ADR `docs/adr/000X-test-case-template-alignment.md`：记录字段扩展与迁移决策 | `docs/adr/` | 低 |
| T-404 | `app/ASSISTANT.md` 补充：测试用例 32 字段说明 + Excel 导入导出流程 | `ASSISTANT.md` | 低 |
| T-405 | `requirements.txt` 确认 `openpyxl` 已声明（testcase_io.py 依赖） | `requirements.txt` | 高 |

---

## 4. 优先级路线图

### P0（必须先做，阻塞示例用例导入）
- B-101, B-102, B-103（模型与枚举）
- B-201, B-202（迁移脚本）
- B-401, B-403, B-404（Schema）
- B-501, B-502, B-504, B-505, B-510（核心 API 端点）
- F-101, F-103, F-201, F-204, F-209, F-301, F-302, F-501, F-502, F-503, F-505, F-601, F-603（前端基础）
- T-101, T-103, T-201, T-202（联调核心闭环）

### P1（功能完整，5 条示例全跑通）
- B-301~B-305, B-402, B-405, B-503, B-506, B-507, B-508, B-509
- B-601~B-609, B-613（StepParser + VerifyService）
- B-701, B-703, B-704, B-707（插件补齐）
- B-801~B-805（场景模板）
- F-102, F-104, F-105, F-106, F-202, F-205, F-208, F-304, F-401~F-405
- T-202~T-205, T-301, T-302

### P2（增强与优化）
- B-104, B-105, B-610, B-611, B-612, B-705, B-706
- F-107, F-108, F-206, F-207, F-210, F-303, F-504, F-506, F-507, F-602
- T-103, T-204, T-205, T-303

### P3（文档与低优先级）
- F-203, F-403, F-703, B-906, T-401~T-405

---

## 5. 风险点

| 风险 | 影响 | 缓解 |
|---|---|---|
| Alembic 枚举值迁移在 Postgres 上需 `USING` 子句，操作不当会丢数据 | 高 | 迁移脚本先在 SQLite `test.db` 验证，再 Postgres；提供 downgrade |
| `test_steps` 文本格式与现有 JSON 步骤共存，executor 需双路径兼容 | 中 | 引入 `steps_json` 双写，老数据保留 JSON 直接执行，新数据走 StepParser |
| 前端 47 个 Playwright 用例可能因 UI 改造大批量失败 | 中 | 改造前先快照当前用例，改造后逐个修复；优先保证列表/创建/导入三处 |
| `verify_method` 多选与单个 verifier 实现耦合较深 | 中 | VerifyService 采用策略模式，每个 verifier 独立可测试 |
| 现有 `parameters` JSON 内的 from_extension/to_extension 与新 caller_number/callee_number 语义重叠 | 中 | 迁移脚本回填 caller_number/callee_number，executor 兼容读取两者 |

---

## 6. 验收标准

1. ✅ `python testcase_io.py validate -i IPPBX测试用例模板.xlsx` 通过
2. ✅ Web 端"下载模板"按钮下载的 xlsx 与 `testcase_template/IPPBX测试用例模板.xlsx` 一致
3. ✅ 上传 `cases.json` 或 Excel 后，5 条示例用例全部入库且列表展示 32 字段
4. ✅ 5 条示例用例中至少 TC-CALL-001 在 mock 模式下端到端执行通过（含 SIP 信令 + CDR + RTP 校验）
5. ✅ 现有 47 个 Playwright 用例 + 后端 pytest 全量绿
6. ✅ Alembic 迁移在空库和有数据两种场景下均通过，downgrade 可回退
