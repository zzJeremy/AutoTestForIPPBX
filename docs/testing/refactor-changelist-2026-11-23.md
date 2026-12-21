# AutoTestForIPPBX 重构修改清单（2026-11-23）

> 对应计划：`docs/design/refactor-plan-2026-11-23.md`；详细测试步骤：`docs/testing/refactor-test-guide-2026-11-23.md`；逐项勾选：`docs/testing/refactor-test-checklist-2026-11-23.md`。
>
> **状态：全部未经 pytest / 真机验证。** 开发机（Windows）无法运行 pytest、ruff、npm、git，只做了语法/AST 检查、架构分层测试（7/7 通过）和新旧实现随机对比。所有模块统一在 Linux 环境验证。

基线提交：`a11a7e0`（`origin/master`）。本次为一个提交，共 **143 个文件**（修改 66、删除 16、新增 61），完整列表见文末附录。

---

## 一、按批次的模块清单

### 第一批：清理与基础（R0、R1、F-1、M1、M14、M2）

| 模块 | 内容 | 主要文件 |
|------|------|----------|
| R0-1 | 删除与 `routers/*` 重复的死代码 `case_api.py` | 删 `app/api/case_api.py`；`tasks.json`、`tests/security/test_security_regression.py` |
| R0-2 | 用例模板 IO 合并为一份；设备型号新增 2U/3U/4U 统一网关、其他 | `app/services/testcase_io.py`、`app/models/test_case.py`、迁移 `e8f9a0b1c2d3`、`testcase_template/build_cases.py`；删 `testcase_template/testcase_io.py`、`cases.json.bak` |
| R0-3 | 根目录文档移到 `docs/design`、`docs/reports`；`verify_fix.py` → `scripts/` | 见附录"删除/新增"中的文档 |
| R0-4 | 前端下拉选项与后端枚举对齐 | `web/src/constants/caseOptions.ts` |
| R1-1 | 数据库会话移到 `app/db/session.py`；禁止导入 `app.main` | `app/db/`、`app/main.py`、`ruff.toml` |
| R1-2 | 插件通过注入的查找器协作，拆掉 web↔engine 7 模块导入环 | `app/capabilities/base_plugin.py` 及 IVR / 安全审计 / PBX 网管插件、`app/engine/plugin_registry.py`、`app/web/apply_verifier.py`、`app/web/session.py` |
| F-1 | 只执行「已激活」用例，其余记 SKIPPED（可配置） | `app/config.py`、`app/workers/test_tasks.py` |
| M1 | 设备密码处理移到 `app/security/device_credentials.py`；架构分层测试 | `app/models/device.py`、`tests/architecture/test_layering.py` |
| M14 | 报告统计重写（跳过数、错误数、通过率口径、功能域图）；首页接真实数据；前端 Vitest | `app/services/report_stats.py`、`app/api/report_api.py`、`app/api/schemas.py`、`web/src/views/*.vue`、`web/src/utils/reportView.ts` |
| M2 | 运行时导入环清零：`sip_validators`、`login_flow` 拆出，`sipp_runner` 下沉到 protocol | `app/protocol/sip/sip_validators.py`、`app/web/login_flow.py`、`app/protocol/sipp_runner.py`（删 `app/engine/sipp_runner.py`） |

### 第二批：工程化与异常体系（M3、M16、M17、M4、M5）

| 模块 | 内容 | 主要文件 |
|------|------|----------|
| M3 | ruff 新规则 B / BLE / C901 先只报告 | `ruff.toml` |
| M16 | CI 阻断化，GitHub Actions 与 CNB 共用脚本 | `scripts/ci/*.sh`、`.github/workflows/ci.yml`、`.cnb.yml`、`requirements-dev.txt`、`.gitattributes`、`requirements.txt`（bcrypt 4.x） |
| M17 | 覆盖率基线；重构模块 90% 门槛 | `.coveragerc`、`scripts/ci/backend-checks.sh` |
| M4 | 领域异常体系；API 边界统一映射状态码 | `app/core/errors.py`、`app/web/exceptions.py`、`app/api/exceptions.py` |
| M5 | 插件注册表声明式；修复重复注册替换实例的 bug | `app/engine/plugin_registry.py` |

### 第三批：配置与大函数拆分（M15、M6、M7、M9）

| 模块 | 内容 | 主要文件 |
|------|------|----------|
| M15 | 硬编码默认凭据移到 12 个配置项（默认值不变） | `app/config.py` 及约 30 处调用点 |
| M6 | 验证执行按步骤拆分；验证方式支持多种分隔符 | `app/services/verify_methods.py`、`app/engine/verification.py` |
| M7 | 步骤解析 / 参数构建 / 补参改为表驱动 | `app/services/step_parser.py`、`app/engine/step_resolver.py` |
| M9 | worker 执行流程拆分；缺失用例计为 error | `app/workers/test_tasks.py` |

### 第四批：高风险拆分（M8、M10、M12）

| 模块 | 内容 | 主要文件 |
|------|------|----------|
| M8 | 执行器流水线化；executor 边界接入 M4 | `app/engine/executor.py` |
| M10 | 服务层：用例校验/转换、执行提交/重试 | `app/services/case_service.py`、`app/services/execution_service.py`、`app/api/test_api.py`、`app/api/routers/case_*.py` |
| M12 | SIP 终端 / SSH / 网管插件拆分 | `app/capabilities/sip_terminal_plugin.py`、`ssh_plugin.py`、`ssh_parsers.py`（新）、`web_page_plugin.py` |

### 第五批：SIP 协议层（M11 精简版）

| 模块 | 内容 | 主要文件 |
|------|------|----------|
| M11 | UDP 客户端同类内拆分（不拆文件）；SipManager 创建 UA 去重；3 处静默吞异常改日志 | `app/protocol/sip/sip_udp_client.py`、`sip_manager.py`、`sip_user_agent.py` |

---

## 二、开发机上做过的验证

| 模块 | 方式 | 规模 / 结果 |
|------|------|-------------|
| 全部 | 语法 / AST、未定义名称、未使用导入 | 通过 |
| 架构 | `tests/architecture/test_layering.py` 在开发机执行 | 7/7 |
| M6 | 新旧 `verify` 随机对比 | 3000 组，差异均为修复 |
| M7 | 真实用例 + 随机描述对比 | 304 条用例、859 步骤、20000 条描述，零差异 |
| M9 | 新旧 worker 对比 | 4000 组，差异均为修复 |
| M8 | 新旧执行器对比 | 4000 组，69 组差异均为 domain 修复 |
| M12 | 新旧插件对比 | SIP 20000 / SSH 8000 / 网管 8000 组，一致 |
| M11 | 模拟 UDP 收发对比 | UDP 客户端 15000 组、SipManager 10000 组；差异仅新增 warning 日志；新测试 33 例按新代码跑通 |

**对比覆盖不到的**：真实数据库、Celery/Redis、pjsua2、Playwright、真实网络时序——这些只能在 Linux 上验证。

---

## 三、对外行为变化（汇总）

| 批次 | 变化 |
|------|------|
| 一 | 只执行「已激活」用例，其余 SKIPPED；全部跳过时批次 FAILED（`IPPBX_EXECUTE_ONLY_ACTIVE_CASES=false` 可关闭）。**`cases.json` 202 条全是「草稿」，上线前须先批量激活或关闭该开关** |
| 一 | 通过率分母改为「总数 − 跳过」；统计新增 errors / skipped；功能域统计按 module 分组；首页改为真实数据 |
| 一 | `Device.set_password/verify_password` 移除，改用 `app.security.device_credentials`；`app.engine.sipp_runner` → `app.protocol.sipp_runner` |
| 一 | 未注册的插件不再回退查全局注册表 |
| 二 | CI 由"永不失败"改为阻断；`requirements.txt` 新增 `bcrypt>=4.0,<5.0` |
| 二 | 路由中的领域异常返回对应状态码（如网管失败 502、重启超时 504），5xx 不暴露内部消息 |
| 二 | `auto_discover` 不再替换已注册插件、不再改写域归属 |
| 三 | 验证方式支持 `, ; 、 / ，；` 分隔；`device_config=None` 不再导致验证异常 |
| 三 | 部分用例 ID 不存在时计为 error、计入总数（原先静默丢弃） |
| 三 | 新增 12 个凭据配置项，默认值不变 |
| 四 | 只有旧 domain 字段、无步骤的用例不再崩溃 |
| 四 | 依赖不可用（`DependencyUnavailableError`）记 SKIPPED、不重试 |
| 四 | `POST /api/test/run` 投递失败 500 → **503**；`/api/test/sipp/*` 插件不可用 500 → **400** |
| 五 | 3 处原先静默吞掉的异常改为 warning 日志（流程不变） |

---

## 四、已知问题（未修改，待决策）

| ID | 问题 |
|----|------|
| K-1 | 「第三方C(631000)呼叫A(634997)」被叫解析成 C，呼叫方向相反；`cases.json` 29 个呼叫步骤受影响（有 strict xfail 守着） |
| K-2 | 重试批次时投递给 worker 的 `device_config` 为 None |
| K-3 | `SshPlugin.supported_actions` 缺 3 个已实现动作 |
| K-4 | 网管运维流程（升级、恢复出厂、端口镜像）打开的页面不关闭 |
| K-5 | `SipUdpClient.invite` P2P 模式的 Request-URI 用 registrar 地址（当前无调用方） |

---

## 附录：完整文件列表

### 修改（66）

```
.cnb.yml
.github/workflows/ci.yml
app/api/deps.py
app/api/exceptions.py
app/api/report_api.py
app/api/routers/case_crud.py
app/api/routers/case_import_export.py
app/api/schemas.py
app/api/test_api.py
app/api/ws_api.py
app/capabilities/base_plugin.py
app/capabilities/forwarding_config.py
app/capabilities/ivr_plugin.py
app/capabilities/routing_plugin.py
app/capabilities/security_audit_plugin.py
app/capabilities/sip_terminal_plugin.py
app/capabilities/sipp_plugin.py
app/capabilities/ssh_plugin.py
app/capabilities/pbx_web_plugin.py
app/capabilities/web_page_plugin.py
app/config.py
app/engine/executor.py
app/engine/plugin_registry.py
app/engine/step_resolver.py
app/engine/ua_lifecycle.py
app/engine/verification.py
app/main.py
app/models/device.py
app/models/test_case.py
app/protocol/sip/sip_manager.py
app/protocol/sip/sip_ua_registry.py
app/protocol/sip/sip_udp_client.py
app/protocol/sip/sip_user_agent.py
app/scenarios/sip_trunk_outbound_scenario.py
app/scenarios/sip_trunk_scenario.py
app/services/alarm_collector.py
app/services/cdr_collector.py
app/services/device_db.py
app/services/step_parser.py
app/services/testcase_io.py
app/services/verify_service.py
app/web/apply_verifier.py
app/web/exceptions.py
app/web/page_base.py
app/web/pages/login_page.py
app/web/pages/user_config/number_config_page.py
app/web/scenarios.py
app/web/session.py
app/workers/test_tasks.py
docs/adr/003-pjsip-client-modular-design.md
docs/design/sprint-h-refactor-plan-2026-07-22.md
docs/user_manual.md
requirements.txt
ruff.toml
tasks.json
testcase_template/REFACTOR_TODO.md
testcase_template/build_cases.py
tests/protocol/sip/test_concurrent_registration.py
tests/security/test_security_regression.py
web/package.json
web/src/constants/caseOptions.ts
web/src/views/Dashboard.vue
web/src/views/ExecutionMonitor.vue
web/src/views/ReportDetail.vue
web/src/views/execution/ExecutionDetailPanel.vue
web/tests/execution-monitor.spec.ts
```

### 删除（16）

```
AutoTestForIPPBX优化实施总结报告.md
AutoTestForIPPBX开发模式与实践总结.md
PJSIP并发_进程级隔离_完整设计文档.md
app/api/case_api.py
app/engine/sipp_runner.py
testcase_template/cases.json.bak
testcase_template/testcase_io.py
tests/minimal_closed_loop_report.md
tests/qa_report.md
tests/team_fix_plan.md
tests/test_loop_evaluation.md
tests/最小闭环验证_Prompt.md
verify_fix.py
架构设计 V2_MiMo-V2.5-Pro-UltraSpeed_20260624.txt
概要设计文档_GLM5.2_20260624.md
详细设计文档_GLM5.2_20260624.md
```

### 新增（61）

```
.coveragerc
.gitattributes
alembic/versions/e8f9a0b1c2d3_add_device_model_unified_gateway.py
app/capabilities/ssh_parsers.py
app/core/__init__.py
app/core/errors.py
app/db/__init__.py
app/db/session.py
app/protocol/sip/__init__.py
app/protocol/sip/sip_validators.py
app/protocol/sipp_runner.py
app/security/device_credentials.py
app/services/case_service.py
app/services/execution_service.py
app/services/report_stats.py
app/services/verify_methods.py
app/web/login_flow.py
docs/design/PJSIP并发_进程级隔离_完整设计文档.md
docs/design/refactor-plan-2026-11-23.md
docs/design/架构设计 V2_MiMo-V2.5-Pro-UltraSpeed_20260624.txt
docs/design/概要设计文档_GLM5.2_20260624.md
docs/design/详细设计文档_GLM5.2_20260624.md
docs/reports/AutoTestForIPPBX优化实施总结报告.md
docs/reports/AutoTestForIPPBX开发模式与实践总结.md
docs/reports/minimal_closed_loop_report.md
docs/reports/qa_report.md
docs/reports/team_fix_plan.md
docs/reports/test_loop_evaluation.md
docs/reports/最小闭环验证_Prompt.md
docs/testing/refactor-changelist-2026-11-23.md
docs/testing/refactor-test-checklist-2026-11-23.md
docs/testing/refactor-test-guide-2026-11-23.md
requirements-dev.txt
scripts/ci/backend-checks.sh
scripts/ci/frontend-checks.sh
scripts/verify_fix.py
tests/api/test_report_api.py
tests/api/test_test_api.py
tests/architecture/test_layering.py
tests/capabilities/test_plugin_lookup.py
tests/capabilities/test_plugin_split.py
tests/core/test_errors.py
tests/engine/test_executor_steps.py
tests/engine/test_plugin_registry.py
tests/engine/test_verification_steps.py
tests/protocol/sip/test_sip_layer_split.py
tests/protocol/sip/test_sip_validators.py
tests/repositories/test_device_repo.py
tests/security/test_default_credentials.py
tests/security/test_device_credentials.py
tests/services/test_case_service.py
tests/services/test_execution_service.py
tests/services/test_report_stats.py
tests/services/test_step_parser_extractors.py
tests/services/test_verify_methods.py
tests/web/test_login_flow.py
tests/workers/test_active_case_filter.py
tests/workers/test_suite_execution.py
web/src/utils/reportView.ts
web/unit/reportView.spec.ts
web/vitest.config.ts
```

