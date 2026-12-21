# 全项目重构执行计划（2026-11-23，v2）

## 一、Plan 基本信息

| 字段 | 内容 |
|------|------|
| **Plan 名称** | AutoTestForIPPBX 分模块重构 |
| **创建日期** | 2026-11-23（v2 同日修订） |
| **创建者** | Robert Zhang / AWS Quick |
| **优先级** | P1 |
| **状态** | 执行中 |

### v2 修订（2026-11-23）

| 修订 | 内容 |
|------|------|
| 前端提前 | M14（执行监控/报告显示跳过信息、首页接真实数据）挪到第一个执行 |
| 安全提前 | M15（硬编码凭据、设备密码改可逆加密）挪到 M4 之后 |
| SIP 暂缓 | M11（SIP 协议层拆分）移入待办池，不排期 |
| 删除 | M13（页面类配置驱动）删除 |
| 新增 | M16 CI 门禁接入；M17 覆盖率基线 |
| 门禁 | 低/中风险模块连续执行，不单独设门禁；**高风险模块 M8、M12 前后各设门禁**；原 G0 并入 G1 |
| 依赖调整 | M9 不再依赖 M8（改依赖 M5）；M12 不再依赖 M11（改依赖 M10） |

---

## 二、目标与背景

### 2.1 目标

1. 依赖方向单向、可被测试守护：`api/main → workers → engine → scenarios/capabilities → protocol/web/services → repositories → models/security → config`。
2. 消除死代码与重复实现。
3. 把超长函数（>150 行）拆成可单测的小单元，减少 `except Exception` 吞异常。
4. **每个重构模块都有单元测试覆盖**，并通过回归。
5. CI 真正阻断：lint 和单测失败时合并请求不能通过。

### 2.2 背景

2026-11-23 静态分析结论（函数长度、模块依赖图、重复率、异常处理统计）：

- 死代码与重复：`app/api/case_api.py` 与 `routers/*` 完全重复；`testcase_io.py` 两份副本相似度 99.5%（且规则已分叉）。
- 循环依赖：`api → main`；web ↔ engine 7 模块大环；`sip_manager ↔ sip_ua_registry`；`page_base ↔ login_page`。
- 分层倒置：`models → security`；`capabilities/web → engine.plugin_registry`。
- 超长函数：`executor._execute_single` 288 行、`_execute_default` 251、`VerificationRunner.verify` 264、`test_tasks._execute_test_suite_async` 250+、`sip_udp_client.invite` 237、`step_resolver.build_step_params` 178、`step_parser._extract_params` 161。
- 大文件：`sip_udp_client.py` 1377 行、`sip_terminal_plugin.py` 1027、`ssh_plugin.py` 985、`sip_manager.py` 983、`sip_call.py` 920、`executor.py` 920。
- `except Exception` 热点：`sip_call` 21、`sip_supplementary` 21、`web_page_plugin` 20、`sip_user_agent` 18、`sip_media` 17、`sip_terminal_plugin` 15、`test_tasks` 15、`test_api` 14。
- CI 现状：`.github/workflows/ci.yml` 用 flake8/black/isort 且都以 `|| echo` 结尾（不阻断）；没有 ruff、没有覆盖率；`pytest-asyncio` 只在 CI 里临时安装，不在依赖文件中；前端只有 Playwright，没有单元测试框架。

> 更正（复核）：校验逻辑并非"四套重复"。`engine.VerificationRunner → services.VerifyService → services.verifiers/*` 分层合理；`web/apply_verifier.ConfigApplier` 负责配置下发是否生效，是另一件事。M6 只拆 `VerificationRunner.verify`，不合并。

### 2.3 成功标准

| 标准 | 验证方法 |
|------|----------|
| 分层规则被测试守护 | `tests/architecture/test_layering.py` 通过，违规即失败 |
| 运行时无循环导入 | 架构测试，排除 `TYPE_CHECKING` 后无环 |
| 单元测试全绿 | `pytest -m "not acceptance and not integration and not device and not real_sip"` |
| lint 通过 | `ruff check app tests` |
| CI 阻断 | M16 完成后，lint/单测失败则 CI 失败 |
| 每个模块有新增或更新的单元测试 | 见第四节"测试要求"列 |

---

## 三、执行规则

1. **门禁策略（v2）**：
   - 低/中风险模块连续执行，每个模块仍必须带单元测试，但不单独停下来等验证。
   - **G1**（M8 之前）：本地跑通此前全部改动（R0 起）的测试与 ruff，并跑绿 M8 的特征测试。
   - **G2**（M8 之后）、**G3**（M12 之前）、**G4**（M12 之后）：同上。
   - 门禁命令：
     ```bash
     ruff check app tests
     pytest -m "not acceptance and not integration and not device and not real_sip" -q
     cd web && npx vue-tsc --noEmit && npm run test:unit
     ```
2. **先测后改**：高风险模块（M8、M12）先写特征测试固定现有行为，在门禁处跑绿后再动实现。
3. **小步提交**：一个模块一个 commit（或 PR），message 引用模块 ID，例如 `refactor(M2): ...`。
4. **行为不变**：除非计划里写明是行为修正，否则不改变对外行为；行为变化登记在"执行记录"。
5. **限制说明**：AWS Quick 在这台机器上无法运行 pytest、ruff、npm（沙盒限制），只能做语法检查和静态检查；纯 AST 的架构测试可以在本机直接验证。M16 接入 CI 后，推送即可自动验证。
6. **风险提示（v2 门禁策略带来的）**：G1 之前会累积 M14～M7 共 10 个模块的改动，没有经过真实测试运行。G1 失败时，按模块逐个回退定位。

---

## 四、任务分解

### 4.1 已完成（在 G1 统一验证）

| ID | 内容 | 测试 |
|----|------|------|
| R0-1 | 删除死代码 `app/api/case_api.py`；SEC-011 测试改指向 `routers/case_import_export` | `tests/security -k sec_011` |
| R0-2 | `testcase_io` 合并为 `app/services/testcase_io.py` 唯一实现；`DeviceModel` 新增统一网关 + 迁移 `e8f9a0b1c2d3`；`build_cases.py` 输出 `cases_generated.json` | 云端校验 202+102 条用例 0 错误 |
| R0-3 | 文档迁到 `docs/`，脚本迁到 `scripts/` | — |
| R0-4 | 前端 `caseOptions.ts` 13 组选项与后端枚举对齐 | `web/tests/test-case-list.spec.ts` |
| R1-1 | 新建 `app/db/session.py`，解开 `api → main`；ruff `TID251` | `tests/security` |
| R1-2 | 插件查找器注入，拆开 web ↔ engine 7 模块环 | `tests/capabilities/test_plugin_lookup.py`（16 项） |
| F-1 | 仅「已激活」用例参与执行（开关 `execute_only_active_cases`） | `tests/workers/test_active_case_filter.py`（8 项） |
| M1 | 密码处理移出 models（`app/security/device_credentials.py`）；架构分层测试 | `test_device_credentials.py`（15）、`test_device_repo.py`（9）、`test_layering.py`（5，已在本机验证） |

### 4.2 执行顺序（v2）

| 序 | ID | 内容 | 测试要求 | 依赖 | 风险 | 门禁 | 状态 |
|----|----|------|----------|------|------|------|------|
| 1 | **M14** | 执行监控/报告页显示跳过数与跳过原因；Dashboard「功能域统计」「最近执行」接真实接口；前端引入 Vitest | 后端：新接口单测（mock repos）；前端：Vitest 测纯函数（数据转换、状态映射） | F-1 | 低 | — | **完成，待 G1** |
| 2 | M2 | 剩余循环与越层：`sip_manager ↔ sip_ua_registry`、`page_base ↔ login_page`；`engine/sipp_runner` 下沉；补 `app/protocol/sip/__init__.py` | 架构测试删除 KNOWN_EXCEPTIONS；新增"运行时无环"测试 | M1 | 低 | — | **完成，待 Linux 环境验证** |
| 3 | M3 | ruff 规则分阶段收紧：`B`、`BLE001`（先报告）、`C901`（阈值 15，旧代码 per-file-ignores 建基线） | `ruff check` 通过 | M2 | 低 | — | **完成**（B/BLE/C901 先只报告，见 ruff.toml） |
| 4 | **M16** | CI 门禁接入：ruff 替换 flake8/black/isort 且**去掉 `\|\| echo`**；单测阻断；新增 `requirements-dev.txt`（pytest、pytest-asyncio、pytest-cov、ruff）；前端 job 加 `vue-tsc` 阻断与 Vitest | CI 配置的 YAML 校验；在本地用 `act` 或推送验证 | M3 | 低 | — | **完成**（GitHub Actions + `.cnb.yml` 共用 `scripts/ci/*.sh`） |
| 5 | **M17** | 覆盖率基线：`pytest-cov` 报告；按当前数值设 `fail_under`（只升不降）；对本计划改动过的模块单独设更高阈值 | CI 中覆盖率达标 | M16 | 低 | — | **完成**（全局基线待首次 CI 后填入 `.coveragerc`） |
| 6 | M4 | 领域异常体系 `app/core/errors.py`（合并 `app/web/exceptions.py`）；executor/API 边界统一捕获 | 异常层级测试；边界映射测试（异常 → ResultStatus / HTTP 状态码） | M3 | 中 | — | **完成**（API 边界已接入；executor 边界在 M8 接入） |
| 7 | **M15** | 安全清理：硬编码默认凭据移到配置（默认值不变）。**用户决策：暂不改可逆加密** | 默认值不变、配置覆盖、静态守护 | M4 | 中 | — | **完成** |
| 8 | M5 | 插件注册表驱动化（`_register_builtin_plugins` 101 行）；排查 worker 里 `get_plugin_registry()` 之后又 `auto_discover()` 的重复注册 | 内置插件清单、域绑定、可选插件导入失败回退、不重复注册 | M4 | 中 | — | **完成**（确认并修复重复注册 bug） |
| 9 | M6 | `VerificationRunner.verify`（264 行）按验证方式拆分 | 先扩充 `tests/engine/test_verification*.py` 覆盖各分支 | M4 | 中 | — | **完成**（新旧 3000 组场景对比一致） |
| 10 | M7 | 步骤解析表驱动：`_extract_params`（161）、`build_step_params`（178）、`inject_missing_params`（106） | 参数化测试覆盖每种动作 | M6 | 中 | — | **完成**（真实用例 + 随机输入对比零差异） |
| 11 | M9 | worker `_execute_test_suite_async` 拆分：加载 / 状态过滤 / 顺序执行 / 并发执行 / 收尾；理顺断点续跑与并发顺序 | 复用 `test_active_case_filter.py`、`test_reaper.py`；补续跑测试 | M5 | 中 | — | **完成**（4000 组场景对比，除修复外一致） |
| — | **G1** | **门禁**：跑通 R0～M9 全部测试；跑绿 M8 特征测试 | 全量 | — | — | **G1** | **用户决策：跳过，与 G2～G4 合并到 Linux 环境统一执行** |
| 12 | **M8** | `executor._execute_single`（288）/ `_execute_default`（251）流水线化 | 特征测试（`test_executor_template_compat.py` + 新增）；每个阶段方法单测 | M7、G1 | **高** | G1→G2 | **完成**（4000 组场景对比，除修复外一致；executor 边界接入 M4） |
| — | **G2** | **门禁**：M8 之后全量回归 | 全量 | — | — | **G2** | 待执行 |
| 13 | M10 | 抽出服务层 `services/execution_service.py`、`case_service.py`；路由只做校验与响应 | 服务层单测（mock repos）；路由层 TestClient + dependency_overrides | M9、G2 | 中 | — | **完成**（用例校验/转换逻辑逐字迁移；修复 2 处状态码） |
| — | **G3** | **门禁**：M10 之后全量回归；跑绿 M12 特征测试 | 全量 | — | — | **G3** | 待执行 |
| 14 | **M12** | 能力插件拆分：`sip_terminal_plugin`（`_execute_udp` 126、`_register` 108）、`ssh_plugin`、`web_page_plugin` | 特征测试（`tests/capabilities/*`、`tests/test_plugins.py`）；拆出的模块补测 | M10、G3 | **高** | G3→G4 | **完成**（SIP 20000 / SSH 8000 / Web 8000 组场景对比一致） |
| — | **G4** | **门禁**：最终全量回归 + `tests/acceptance` 真机冒烟 | 全量 | — | — | **G4** | 待执行 |

### 4.3 待办池（不排期）

| ID | 内容 | 暂缓原因 |

### 4.5 已知问题（重构中发现、未修改行为，待决策）

| ID | 问题 | 影响 | 建议 |
|----|------|------|------|
| K-1 | 步骤「第三方C(631000)呼叫A(634997)」解析时，括号提取先于"呼叫后的号码"，被叫取成了主叫 C 的号码；执行时由 `caller_number`(A) 呼叫 C，方向相反 | 当前 `cases.json` 中 29 个呼叫步骤命中（多为补充业务：前转、呼叫等待等） | `call` 动作优先取"呼叫/拨打"之后的号码作被叫，并把前面括号里的号码作为 `from_ua`；已有 `xfail(strict=True)` 用例守着，修复后自动转为失败提醒删除 |
|----|------|----------|
| M11-B | `sip_udp_client.py` 拆为事务/UAC/UAS 多个模块 | 评估后用户选精简版（A）：约 146 个协议层测试直接引用私有方法，拆文件需同步改测试，收益（备用通道的文件结构）不抵风险。精简版已完成，见执行记录 |

| K-2 | 重试批次（`/api/test/retry`）时，原批次的 `device_config` 会写进新执行记录，但投递给 worker 的是 `None`，执行实际用的是全局配置 | 原批次指定了设备配置时，重试可能跑在不同的设备参数上 | 投递时改传 `execution.device_config`；`test_execution_service` 中有断言守着现状，修复时一并改 |
| K-3 | `SshPlugin.supported_actions` 只列 8 个动作，未包含已实现的 `capture_packets`、`configure_auto_backup`、`verify_backup_exists` | 依赖 `supported_actions` 判断的地方（如步骤校验、能力展示）看不到这 3 个动作 | 补进列表（需确认没有依赖"不在列表中"的逻辑） |
| K-5 | `SipUdpClient.invite` 的 P2P 模式下，INVITE/ACK 的 Request-URI 用的是 registrar 地址而不是 `p2p_target`（只有发送地址是被叫） | 目前插件不使用 P2P 模式，无实际影响 | 使用 P2P 前修正；`test_sip_layer_split` 中有断言守着现状 |
| K-4 | `WebPagePlugin` 的 F408/F409/F410 运维流程打开页面后不关闭（F409 只关闭验证页） | 长时间运行累积浏览器页面 | 在流程结束时 `_close(page_id)`；需真机确认关闭不影响重启后的检查 |

### 4.4 已删除

| ID | 内容 | 原因 |
|----|------|------|
| M13 | `web/pages` 约 50 个页面类改为配置驱动 | 收益不明确 |

---

## 五、关键决策

| 决策 | 理由 | 替代方案 |
|------|------|----------|
| 用 AST 扫描写架构测试 | ruff banned-api 无法表达"包 A 只能依赖哪些包"；测试能精确到行 | import-linter（需新增依赖） |
| 插件间用注入的查找器协作 | 下层不反向依赖 engine；测试可用隔离注册表 | 全局单例（原状） |
| 高风险模块先写特征测试 | AWS Quick 无法在本机运行测试，要靠门禁处跑绿的测试固定行为 | 直接重构 |
| CI（M16）提前到第 4 个 | v2 门禁减少，需要 CI 在每次推送时补上自动验证 | 等全部完成再接 CI |
| 前端单元测试用 Vitest | 与 Vite 同源、配置最少；只测纯函数，不做组件渲染测试 | Jest、@vue/test-utils 组件测试 |
| M15 暂不改可逆加密（用户决策） | 只把硬编码默认凭据移到配置、默认值不变，避免引入密钥管理 | 可逆加密（需要密钥来源与迁移，暂缓） |

---

## 六、风险评估

| 风险 | 可能性 | 影响 | 缓解措施 |
|------|--------|------|----------|
| G1～G3 跳过，全部 17 个模块（含高风险 M8/M12）首次真实运行在 Linux 统一测试时 | 中 | 高 | 每个拆分都做了新旧对比；CI 每次推送自动跑；失败时按批次/模块回退定位（每批一个提交） |
| `cases.json` 全为「草稿」，F-1 上线后执行全部被跳过 | 高 | 中 | 先批量激活，或设 `IPPBX_EXECUTE_ONLY_ACTIVE_CASES=false` |
| 设备密码仍为单向哈希、不可用于登录设备（M15 未改加密） | — | 中 | 维持现状；如需平台用库内凭据登录设备，再单独立项 |
| 引入 Vitest 需要 `npm install` 新增开发依赖 | 低 | 低 | 只加 devDependencies；版本与现有 Vite 5 匹配 |
| M11 暂缓，SIP 层的大文件和异常吞没问题继续存在 | — | 中 | 保留在待办池；M4 完成后重新评估 |

---

## 七、执行记录

| 日期 | 模块 | 结果 | 行为变化 |
|------|------|------|----------|
| 2026-11-23 | R0-1 ~ R0-4、R1-1 | 完成，待 G1 | 无 |
| 2026-11-23 | R1-2 | 完成，待 G1 | 未注册的插件不再回退查全局注册表 |
| 2026-11-23 | F-1 | 完成，待 G1 | 非「已激活」用例记 SKIPPED；全部跳过时批次为 FAILED |
| 2026-11-23 | M1 | 完成，架构测试已本机验证，其余待 G1 | `Device.set_password/verify_password` 移除，改用 `app.security.device_credentials` |
| 2026-11-23 | 计划 v2 | 调整顺序、门禁策略，新增 M16/M17，暂缓 M11，删除 M13 | — |
| 2026-11-23 | M14 | 完成，`report_stats` 逻辑已在本机按真实枚举验证（19/19），其余待 G1 | ① 通过率分母改为「总数 - 跳过数」（summary/detail/history/trend/首页/报告页）；② 功能域统计改按 `module` 分组（旧 `domain` 字符串经映射兼容），修复 `tc.domain.value` 崩溃；③ 统计新增 errors（原恒为 0）、skipped；timeout 计入 failed；④ 报告页功能域图修复（原只认数组，恒为空）；⑤ 执行监控「错误/跳过」拆为两张卡片，列表加「跳过」列；⑥ 首页 4 张卡片、功能域图、最近执行全部改为真实数据，「今日执行」改为「24 小时内执行」 |
| 2026-11-23 | M2 | 完成。`app/` 运行时导入环清零（架构测试 7/7 本机通过）；`test_sip_validators` 24/27、`test_login_flow` 11/14 本机通过，其余需真实包导入，待 Linux 环境；按用户要求先提交，统一在 Linux 部署后测试（见 `docs/testing/refactor-test-guide-2026-11-23.md`） | 无对外行为变化。`app.engine.sipp_runner` → `app.protocol.sipp_runner`（外部脚本如引用旧路径需改）；登录流程抽到 `app.web.login_flow.perform_login` |
| 2026-11-23 | M3、M16、M17 | 完成。CI 两边 YAML 解析通过；脚本为 LF；新增 `.gitattributes` | CI 由"永不失败"改为阻断；`requirements.txt` 新增 `bcrypt>=4.0,<5.0` |
| 2026-11-23 | M4、M5 | 完成。M4 本机 32/32 断言通过；M5 用真实插件名模拟注册与绑定通过；架构测试 7/7 | ① 路由中抛出的 `PBXWebError` 等领域异常由 500「internal error」改为对应状态码（如网管失败 502、重启超时 504），5xx 仍不暴露内部消息；② `auto_discover` 不再替换已注册插件、不再改写域归属（修复 bug）；③ 显式绑定的功能域不再被后注册的插件覆盖 |
| 2026-11-23 | M15 | 完成。静态守护：`app/` 无硬编码凭据默认值 | 无（默认值不变）；新增 12 个 `IPPBX_DEVICE_*` 等配置项可覆盖 |
| 2026-11-23 | M6 | 完成。新旧 verify 3000 组随机场景对比一致 | ① 验证方式按 `, ; 、 / ，；` 拆分（修复：分号分隔的用例能导入却在执行时判"未知验证方法"）；② `device_config=None` 不再导致"验证异常" |
| 2026-11-23 | M7 | 完成。304 条真实用例、859 个步骤×26 动作、20000 条随机描述，新旧零差异 | 无；发现已知问题 K-1（未修改） |
| 2026-11-23 | M9 | 完成。4000 组场景对比 | 部分用例找不到时计为 error 并推进断点（原先静默丢弃） |
| 2026-11-23 | G1 | 用户决策：跳过，与 G2～G4 一并在 Linux 环境执行 | — |
| 2026-11-23 | M8 | 完成。`_execute_single` 288 → 74 行 + 9 个步骤方法（`_StepRunState` 承载跨步骤状态）；`_execute_default` 251 → 95 行 + 6 个方法；4000 组随机场景新旧对比，69 组差异全部是下述修复 | ① 修复：用例无 `module`、只有旧 `domain` 字段且无步骤时，原先 `domain.value` 崩溃记为 test_error，现按 domain 选插件；② executor 边界接入 M4：抛 `DependencyUnavailableError` 的依赖故障与 SipManager 不可用一样记为 SKIPPED、不重试 |
| 2026-11-23 | M10 | 完成。新增 `app/services/case_service.py`（用例校验/转换/序列化，原函数逐字迁移；删除 `case_import_export` 中的两份副本）、`app/services/execution_service.py`（提交与重试）；架构测试 7/7 | ① `/api/test/run` 任务投递失败返回 503（原先被外层捕获成 500）；② `/api/test/sipp/*` 插件不可用返回 400（原先 500）；发现 K-2（未修改） |
| 2026-11-23 | M12 | 完成。`sip_terminal_plugin`：`execute` 101 → 22 行（+恢复/重试 2 个方法）、`_register` 109 → 44 行（+凭据解析/幂等创建/轮询，FXS 凭据解析与 UDP 回退共用）、`_execute_udp` 127 → 18 行（+5 个动作方法）；`ssh_plugin`：解析逻辑抽到 `ssh_parsers.py`、备份检查合并重复路径；`web_page_plugin`：登录与健康检查共用；三者 dispatch 表改为类常量。随机对比 SIP 20000 / SSH 8000 / Web 8000 组一致 | 无；发现 K-3、K-4（未修改） |
| 2026-11-23 | M11（精简版 A） | 完成。评估：协议层约 146 个测试直接调用私有方法，按原计划拆文件需同步改测试，用户选同类内拆分。`sip_udp_client`：`invite` 238 → 108 行（含 40 行文档；+目标解析/鉴权重发/200 应答/最终失败 4 个方法，4xx 消息改表）、`register` 120 → 49 行（+构造/鉴权重发）、`_uas_handle_invite` 145 → 44 行（+对话循环/Re-INVITE/BYE 应答）、`answer` 62 → 28 行（6 份手写响应合为 `_build_response`）、`_get_reason_phrase` 86 → 3 行（模块常量）；`sip_manager`：`create_ua` 66 → 39、`create_ua_batch` 67 → 25 行，共用 ua_id 校验/配置字段/注册确认。随机对比：UDP 客户端 15000 组（覆盖 15 种 INVITE 结局）、SipManager 10000 组；新测试 33 例在开发机按新代码跑通 | 3 处原先静默吞掉的异常改为 warning 日志（收包回调、挂机后清理队列、保存已结束呼叫的信令事件），流程不变；发现 K-5（未修改） |
