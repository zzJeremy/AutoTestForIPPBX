---
last_updated: 2026-12-05
milestone: v3.2 — 用例编写 v3 + 证据完整性修复（2026-12-05 批次实施中）
schema_version: 1
---

# 开发计划

## P0 — 测试用例模板对齐（✅ 全部完成）

### 后端（已完成）

| 状态 | 任务 | 说明 |
|------|------|------|
| ✅ | TestCase 模型扩展至 32 字段 | B-101, B-102 |
| ✅ | Priority 枚举值迁移 P0/P1/P2/P3 | B-103 |
| ✅ | Alembic 迁移脚本（含数据迁移） | B-201, B-202 |
| ✅ | Schema 全量补齐（Create/Update/Response） | B-401, B-403, B-404 |
| ✅ | API 端点：/template, /import, /export, /validate, /dropdowns | B-501~B-505, B-510 |
| ✅ | API 端点：/by-case-id, /batch-status | B-506, B-507 |
| ✅ | 复合筛选：module/status/case_type/device_model/protocol | B-508 |
| ✅ | 5 条示例用例导入成功 | TC-CALL-001, TC-SUP-001, TC-TRK-001, TC-MGT-001, TC-ALM-001 |
| ✅ | 后端单元测试 28/28 通过 | B-901, B-902, B-903 |
| ✅ | StepParser 服务（编号文本→步骤解析） | B-601 |
| ✅ | TestExecutor 改造（StepParser 集成） | B-602 |
| ✅ | VerifyService 验证服务 | B-603 |
| ✅ | SIP 信令验证器 | B-604 |
| ✅ | CDR 话单验证器 | B-605 |
| ✅ | RTP 媒体验证器 | B-606 |
| ✅ | SSH 命令验证器 | B-607 |
| ✅ | Web 页面验证器 | B-608 |
| ✅ | 告警验证器 | B-609 |
| ✅ | WebPagePlugin 增强 (logout/check_menu/check_alarm_list) | B-703 |
| ✅ | SshPlugin 远程命令插件 | B-704 |
| ✅ | E1TrunkPlugin 告警注入插件 | B-705 |
| ✅ | SipTrunkPlugin 中继模拟插件 | B-706 |
| ✅ | PluginRegistry 域映射扩展 | B-707 |
| ✅ | 并发执行支持 | B-610 |
| ✅ | 重试支持 | B-611 |
| ✅ | 抓包支持 | B-612 |
| ✅ | 超时强制执行 | B-613 |
| ✅ | 用例详情页（32字段展示） | F-401~F-405 |
| ✅ | SipTerminalPlugin 前转动作 | B-701 |
| ✅ | 场景模板（基本呼叫/前转） | B-801, B-802 |
| ✅ | SipTrunk 出局呼叫场景 | B-803 |
| ✅ | Web 登录场景 | B-804 |
| ✅ | E1 告警场景 | B-805 |
| ✅ | 执行器模板兼容性测试 | B-905 |

### 前端（已完成）

| 状态 | 任务 | 说明 |
|------|------|------|
| ✅ | API 客户端补齐（dropdowns/validate/template/export/import） | F-501~F-505 |
| ✅ | 类型定义 TestCase 接口（32 字段） | F-601 |
| ✅ | 下拉选项配置文件 | F-603 |
| ✅ | 表格列重构（12 列展示） | F-101 |
| ✅ | 下拉选项动态加载 | F-103 |
| ✅ | 表单字段全量补齐（32 字段） | F-201 |
| ✅ | test_steps 编辑器改为编号文本 | F-204 |
| ✅ | 表单提交前校验 | F-209 |
| ✅ | Excel 导入/导出 UI | F-301, F-302 |

## P1 — SIP 协议栈（已完成）

| 状态 | 任务 |
|------|------|
| ✅ | SipUserAgent 呼叫控制方法恢复 |
| ✅ | SipUserAgent 专用单线程 executor |
| ✅ | SipUserAgent Endpoint 生命周期（destroy_endpoint） |
| ✅ | SipClient IPC 异常处理（超时/断线/非法 JSON） |
| ✅ | SipManager 白名单修复（_validate_to_uri 精确匹配） |
| ✅ | SipManager 连接限流 + 超时保护 |
| ✅ | SipManager transfer 白名单检查 |
| ✅ | SipTerminalPlugin 全动作测试 |
| ✅ | Unix Socket 权限 0o600 |

## P2 — 基础设施（已完成）

| 状态 | 任务 |
|------|------|
| ✅ | 数据库 Repository 层（6 个 Repository） |
| ✅ | Redis PubSub 事件总线 |
| ✅ | 数据库集成 — API 端点接入 |
| ✅ | TestExecutor 数据库集成 |
| ✅ | WebSocket 事件桥接 |
| ✅ | 硬编码密码移除 |
| ✅ | CORS 配置可配置化 |
| ✅ | Assistant 工具链 |
| ✅ | 跨会话过程管理方案 |

## P3 — 真实协议栈（部分完成）

| 状态 | 任务 | 阻塞原因 |
|------|------|----------|
| ✅ | 编译 PJSIP pjsua2 SWIG 绑定 | 从 pjproject-2.17.tar.gz 编译 |
| ✅ | PJSIP Account 子类（onRegState/onIncomingCall） | 已实现并验证 |
| ✅ | PJSIP 2.17 API 适配 | libCreate/authCreds/shutdown/libStopWorkerThreads |
| ✅ | PJSIP 注册到真实 PBX | 7634999@198.51.100.1:5060 注册成功 (200 OK) |
| ✅ | 双向呼叫集成测试 | 5/5 通过（注册/呼叫/来电/完整流程/注销） |
| ✅ | 纯 Python SIP UDP 客户端 | 零依赖，支持 REGISTER/INVITE/BYE |
| ✅ | 基本呼叫 E2E 测试（P2P + PBX 注册） | 通过真实 IPPBX 设备验证 |
| ✅ | SipUdpClient P2P 模式 | 直接 SIP P2P 呼叫 |

## P3.5 — PJSIP 客户端模块化重构（ADR-003，已完成 Sprint A–F）

> 详细设计见 `docs/design/pjsip-client-design.md`。Sprint A/B/C/D 编排见设计文档末尾。

### Sprint A — Endpoint + Account + 事件桥接（P0，✅ 完成）

| 状态 | 任务 | 说明 |
|------|------|------|
| ✅ | T-M1-1..8 | M1 Endpoint 生命周期（解 OCR blocker #1） |
| ✅ | T-M2-1..8 | M2 Account 管理（解 OCR blocker #2） |
| ✅ | T-M7-1..8 | M7 事件桥接（补 sip_manager.py TODO） |
| ✅ | T-X-1..3 | OCR blocker #1/#2/#3 回归 |

### Sprint B — Call + DTMF + 媒体（P0，✅ 完成）

| 状态 | 任务 | 说明 |
|------|------|------|
| ✅ | T-M3-1..11 | M3 Call 控制（make/answer/hangup/hold/transfer/reinvite） |
| ✅ | T-M5-1..8 | M5 DTMF（RFC2833/SIP INFO/INBAND 三模式，F016） |
| ✅ | T-M6-1..9 | M6 媒体引擎（RTP 统计/视频/T.38，F015/F105/F106） |

### Sprint C — 补充业务 + UA 容器（P1）

| 状态 | 任务 | 说明 |
|------|------|------|
| ✅ | T-M4-1 | M4 补充业务骨架 + 功能码常量表 |
| ✅ | T-M4-2..9 | M4 补充业务实现 + SipManager IPC 注册 + 27 测试全绿 |
| ✅ | T-M8-1..10 | M8 UA 容器与状态聚合 + SipManager 重构 + 18 测试全绿 |

### Sprint D — 跨模块测试与 SipUdpClient 护栏（P1，✅ 完成）

| 状态 | 任务 | 说明 |
|------|------|------|
| ✅ | T-X-4 | OCR should-fix #4：_execute_udp 5 支持分支 + 1 不支持分支单测 |
| ✅ | T-X-5 | OCR should-fix #5：send_dtmf hasattr 改 NotImplementedError |
| ✅ | T-X-6 | OCR should-fix #8：INVITE 407 retry 复用 from_tag |
| ✅ | T-X-7 | 双模式契约测试（mock + real，7 mock 测试全绿） |
| ✅ | T-X-7 | 双模式契约测试（mock + real） |
| ✅ | T-X-10 | SipUdpClient 方案 B 落地：4 动作护栏 + 移除硬编码 + 埋点统计 |

### Sprint E — SIP 协议合规性与异常处理（P1，✅ 完成）

| 状态 | 任务 | 说明 |
|------|------|------|
| ✅ | T-X-11 | PJSIP 客户端异常消息处理增强（RFC 3261 合规） |
| ✅ | T-X-12 | SIP 协议合规性测试套件（25 个测试用例） |
| ✅ | T-X-13 | SIP 消息异常测试套件（37 个测试用例） |
| ✅ | T-X-14 | SIP 字段异常测试套件（71 个测试用例） |
| ✅ | T-X-15 | SIP 协议知识文档化（RFC 3261 + 中国移动 PBX 规范） |

**Sprint E 详细说明：**

1. **PJSIP 客户端异常消息处理增强** (`sip_udp_client.py`)：
   - 新增 `_get_reason_phrase()` 方法：支持所有 SIP 状态码的原因短语（RFC 3261）
   - 新增 `_handle_options()` 方法：处理 OPTIONS 请求（保活）
   - 新增 `_handle_cancel()` 方法：处理 CANCEL 请求
   - 新增 `_handle_bye()` 方法：处理 BYE 请求（远程挂机）
   - 增强 `invite()` 方法：支持 1xx/2xx/3xx/4xx/5xx/6xx 全部响应码处理
   - 增强 `_handle_message()` 方法：支持 OPTIONS/CANCEL/BYE 消息路由

2. **SIP 协议合规性测试套件** (`test_sip_protocol_compliance.py`)：
   - 正常呼叫流程测试（INVITE -> 100 -> 180 -> 200 -> ACK -> BYE -> 200）
   - 注册流程测试（REGISTER -> 401 -> REGISTER+Auth -> 200）
   - 取消流程测试（INVITE -> 100 -> CANCEL -> 200 -> 487）
   - 重定向流程测试（INVITE -> 302 -> ACK）
   - OPTIONS 保活测试（OPTIONS -> 200）
   - 原因短语测试（所有 RFC 3261 状态码）
   - 对话管理测试
   - 头部解析测试
   - 消息路由测试

3. **SIP 消息异常测试套件** (`test_sip_message_anomalies.py`)：
   - 缺少必需头部测试（Via/From/To/Call-ID/CSeq）
   - 头部格式错误测试（缺少参数、格式错误）
   - SIP 版本异常测试（错误版本、缺少版本）
   - 状态码异常测试（无效状态码、非数字、超出范围）
   - 消息顺序异常测试（重复响应、乱序响应）
   - 超时异常测试（响应超时、部分响应）
   - 内容异常测试（空体、错误 Content-Length）
   - 头部注入测试（CRLF 注入、头部溢出）
   - 编码异常测试（UTF-8、Latin-1）
   - 协议违规测试（多个状态行、缺少空行）

4. **SIP 字段异常测试套件** (`test_sip_field_anomalies.py`)：
   - Via 字段异常测试（缺少 branch/rport、错误协议/传输）
   - From 字段异常测试（缺少 tag、显示名称、URI 参数）
   - To 字段异常测试（缺少 tag、显示名称、URI 参数）
   - CSeq 字段异常测试（缺少方法、错误方法、大序列号）
   - Call-ID 字段异常测试（带主机名、空值、特殊字符）
   - Contact 字段异常测试（缺少 URI、显示名称、通配符）
   - Content 字段异常测试（缺少 Content-Type、错误 Content-Length）
   - Max-Forwards 字段异常测试（零值、大值、负数）
   - User-Agent 字段异常测试（缺失、空值、长值）
   - Allow 字段异常测试（缺失、单个方法、多个方法）
   - Expires 字段异常测试（缺失、零值、大值）
   - 字段一致性测试（Call-ID/CSeq/tag 一致性）
   - 字段编码测试（特殊字符、Unicode、引号字符串）
   - 字段组合异常测试（重复头部、冲突头部）

5. **SIP 协议知识文档化** (`docs/sip_protocol_knowledge.md`)：
   - RFC 3261 SIP 协议标准（中文翻译）
   - 中国移动 PBX 设备规范（QB-C-005-2011）
   - 中国移动 PBX 测试规范（QB-C-006-2011）
   - PJSIP 客户端异常处理建议

## P4 — 增强功能（部分完成）

| 状态 | 任务 |
|------|------|
| ✅ | 性能优化（PJSUA_MAX_ACC=1024，批量注册 100 UA 成功） |
| 📋 | 单元测试覆盖率 > 80%（当前以 `atip unit` 实跑为准，未单独复核覆盖率） |
| ✅ | CI/CD 集成（CNB / GitHub，`atip check/unit/front` 接入） |
| ✅ | 前端 E2E 测试（Playwright 安全子集，2026-12-04 为 93 项） |

## P5 — 自测脚本适配（2026-07-10，✅ 完成）

> 代码持续演进导致测试脚本与实际实现不匹配，本次全面修复使其适配当前代码。

| 状态 | 文件 | 问题 | 修复方式 |
|------|------|------|----------|
| ✅ | `tests/capabilities/test_sip_terminal_plugin.py` | `_hangup()` 调用 `_send()` 但 mock 缺少该方法 | fixture 添加 `_send = AsyncMock(return_value={})` |
| ✅ | `tests/acceptance/test_e2e_basic_call.py` | 函数参数无对应 pytest fixture，collect 报错 | 转为 `@pytest.mark.acceptance` + 环境变量配置 + 设备可达性检测 |
| ✅ | `tests/integration/test_pjsip_account.py` | 访问不存在的类属性 `_mock_mode` / `_ep` | 改为实例属性 `agent.mock_mode` / `agent._endpoint` |
| ✅ | `tests/minimal_closed_loop.py` | `ScenarioResult` 字段与 dataclass 定义不匹配 | 对齐 `name`/`stages`/`duration` 字段 |
| ✅ | `tests/protocol/sip/test_sip_anomaly_behavior.py` | `_on_incoming_call` 依赖 `_sip_account` + `_MyCall` C++ 构造挂起 | patch `_MyCall` + `await asyncio.sleep(0)` |
| ✅ | `tests/protocol/sip/test_sip_manager.py` | `AsyncMock(spec=)` 缺少 `_calls` 等实例属性 | fixture 补充 `_calls`/`_default_call_id`/`_call_id`/`_sip_call`/`calls` |
| ✅ | `tests/test_case_api.py` | 依赖运行中的 API 服务但无检测 | 添加可达性检测，不可达时自动跳过 |

**配置更新：**

| 文件 | 变更 |
|------|------|
| `pytest.ini` | 注册 5 个 markers: `acceptance`/`integration`/`device`/`real_sip`/`unit` |
| `tests/acceptance/conftest.py` | 新建，自动注入 `acceptance`/`device`/`asyncio` markers |
| `tests/integration/conftest.py` | 添加 `integration` marker 自动注入 |
| `scripts/run-all-tests.sh` | 更新测试分层，支持可选验收/E2E（环境变量控制） |
| `scripts/ci-pipeline.sh` | 单元测试命令排除独立脚本（closed_loop/e2e/benchmark） |

**测试结果：608 passed, 0 failed**（单元测试，22s）

### OCR 代码审查 Low 问题修复（2026-07-10，✅ 完成）

> OCR 代码审查发现 4 个 Low 优先级问题，全部修复。

| 状态 | ID | 问题 | 修复方式 |
|------|-----|------|----------|
| ✅ | Low-1 | `test_ipc_integration.py` 4 个类重复定义 `socket_path`/`manager` fixtures | 提取到 `conftest.py`（5 个共享 fixtures + `_shared_state` 可变容器解决 pytest conftest 导入隔离） |
| ✅ | Low-2 | 7 个测试文件共 82 处 f-string 日志调用 | 全部转为 `%`-style 惰性格式化（`logger.info("text %s", var)`） |
| ✅ | Low-3 | acceptance 测试缺少流程注释 | `test_e2e_basic_call.py` 增加完整前置条件、测试模式、步骤注释 |
| ✅ | Low-4 | 代码风格不统一 | `black` 格式化 39 个测试文件 |

## 决策日志

| 日期 | 决策 | 理由 |
|------|------|------|
| 2026-06-24 | Unix Socket IPC | 低延迟，权限可控，无端口管理 |
| 2026-07-10 | conftest 共享状态用可变容器 | pytest conftest 导入隔离导致 `global` 变量在 `import` 路径下指向不同模块实例 |
| 2026-07-10 | 日志统一用 `%`-style | 惰性求值避免禁用日志级别时的字符串格式化开销 |
| 2026-06-24 | Mock 模式降级 | pjsua2 可选，CI 友好 |
| 2026-06-24 | 专用单线程 executor | PJSIP 线程安全要求 |
| 2026-06-25 | Redis PubSub 事件 | Celery 已依赖 Redis |
| 2026-06-25 | Repository 模式 | 解耦数据库 |
| 2026-06-29 | 32 字段测试用例模板 | 对齐 IPPBX 测试用例模板标准 |
| 2026-06-29 | Priority 枚举 P0/P1/P2/P3 | 简化优先级命名 |
| 2026-06-29 | SipUdpClient 作为 SIP 回退 | pjsua2 C++ 层 Segfault，C 库正常；P2P 直连模式可靠 |
| 2026-06-30 | PJSIP 客户端模块化（ADR-003） | 8 模块拆分 + 单线程 PJSIP 调度统一入口；解 OCR 评审 blocker |
| 2026-06-30 | Sprint A 完成 | M1 Endpoint + M2 Account + M7 事件桥接 + OCR blocker #1/#2/#3 修复；363 测试全绿 |
| 2026-06-30 | SipUdpClient 降级为信令探针（方案 B） | 仅 4 动作支持（register/call/hangup/answer），硬编码移除，埋点统计；退场条件见 ADR-003 |
| 2026-06-30 | Sprint C 完成 | M4 补充业务 + M8 UA 容器 + SipManager 重构；248 测试全绿 |
| 2026-06-30 | Sprint D 完成 | T-X-7 双模式契约测试 + T-X-10 SipUdpClient 方案 B + v1.0 验收；254 测试全绿 |
| 2026-06-30 | ADR-003 验收补漏完成 | 4 项修复：(1) unregister 支持 + 测试 (2) M8 双写一致性断言 + 测试 (3) IPC 测试 @pytest.mark.skip + 风险登记 (4) 白名单模块级函数复用；409 测试全绿 |
| 2026-06-30 | 验收测试修复 | 修复 invite() 参数错误 (caller_number→caller_account)；更新 SipTerminalPlugin 测试以匹配回退行为；5 项验收测试全绿 |
| 2026-06-30 | Re-INVITE 处理 | 添加 caller/callee 双侧 Re-INVITE 响应；修复 CSeq 空间同步；解决 PBX CDR 临时故障释放原因 |
| 2026-06-30 | Re-INVITE 测试 | 添加 13 项 SIP Re-INVITE 处理测试：caller/callee 侧响应、stale Re-INVITE 处理、CSeq 同步、消息路由、集成测试 |
| 2026-07-10 | 自测脚本适配 | 修复 7 个测试文件与应用代码不匹配问题；更新 pytest.ini 注册 5 个 markers；608 单元测试全部通过 |

## 风险登记

| 风险 | 可能性 | 影响 | 缓解措施 |
|------|--------|------|----------|
| ~~PJSIP 编译失败~~ | 已解决 | — | pjproject-2.17 编译成功，SWIG 绑定可用 |
| Memory 格式不一致 | 低 | 中 | YAML Front Matter + 校验脚本 |
| CodeGraph 索引过期 | 中 | 低 | session-init 时自动检查 |
| ~~前端 Playwright 测试因 UI 改造失败~~ | 已解决 | — | 9/9 通过 |
| ~~后端测试因枚举变更失败~~ | 已解决 | — | 92/92 通过 |
| PJSIP 客户端模块化延期 | 中 | 高 | 70+ 子任务按 Sprint A/B/C/D 编排，每 Sprint 跑全量测试 |
| pjsua2 SWIG 在 Python 3.12 偶发 GIL 问题 | 中 | 高 | M1 SipEndpoint 加异常隔离与 worker 重启 |

### Sprint F — 补充业务前转集成测试（P1，已完成）

| 状态 | 任务 | 说明 |
|------|------|------|
| ✅ | T-F-1 | DeviceDb 工具：query_num_business / is_forward_enabled 查 num_business 表（business_id 15/16/17） |
| ✅ | T-F-2 | 网管前转开通封装 forwarding_config：号码业务勾选 + 号码配置填转移号码 + 一键应用 |
| ✅ | T-F-3 | 前转集成测试 test_forwarding_services.py：无条件/无应答/遇忙前转（@pytest.mark.device） |
| ✅ | T-F-4 | conftest 补充 device_db / ippbx_web fixtures 与前转测试账号配置 |
| ✅ | T-F-5 | DeviceDb 单元测试（mock aiomysql，8 项全绿） |

**2026-07-14 新增前转集成测试**：依据 J06 设备手册，A/C/D 为 IP 用户、B=661020 为 FXS 话机；网管开通"应用"后查 num_business 表校验 enable+value，再真实 SIP 呼叫验证前转发生。

| 2026-07-14 | 前转集成测试 | 新增 DeviceDb + 网管开通封装 + 3 个设备侧前转用例；8 单元 + 27 补充业务单测全绿 |

---

## Sprint G — 全项目综合审核修复（2026-07-22 启动，P0/P1）

> 来源：`docs/design/comprehensive-audit-2026-07-22.md`（3 并行子 agent 全项目审核报告）
> 目标：修复 P0 安全缺陷 + P1 严重功能缺陷，使核心需求 F015/F017/F202-F209/FA02/F003 可用

### Sprint G-P0 — 安全债务修复（P0，已完成）

| 状态 | 任务 | 说明 | 关联缺陷 |
|------|------|------|----------|
| ✅ | T-G-SEC-1 | 引入 passlib[bcrypt]，Device 模型加 password_hash 列 + 迁移回填 + 加解密工具 | SEC-003 / N017 |
| ✅ | T-G-SEC-2 | 引入 python-jose JWT 中间件，所有 /api/* 强制鉴权（除 /health 和 /auth/login） | SEC-002 |
| ✅ | T-G-SEC-3 | config.py CORS 默认改空列表，settings.yaml 显式配置 | SEC-006 |
| ✅ | T-G-SEC-4 | ssh_plugin.py 删除 username="admin" password="ExampleSipPass01" 默认值，必填缺失即 ValueError | SEC-013 |
| ✅ | T-G-SEC-5 | sip_udp_client.py random.random() → secrets.token_hex(8) | SEC-009 |
| ✅ | T-G-SEC-6 | config.py sip_socket_path 改 /run/sipp/manager.sock，systemd 加 RuntimeDirectory=sipp | SEC-007 |
| ✅ | T-G-SEC-7 | 全局异常中间件统一返回 {"detail":"internal error"}，禁止 str(e) 回传 | SEC-008 |
| ✅ | T-G-SEC-8 | ws_api.py 加 token query param 鉴权 + max_message_size=1MB + 慢连接踢出 | SEC-010 |
| ✅ | T-G-SEC-9 | case_api.py import_cases 加 MAX_UPLOAD_SIZE=10MB + 流式读取 | SEC-011 |
| ✅ | T-G-SEC-10 | sip_udp_client.py register() 修复消毒不一致（用 self._account 替代原始 account） | SEC-012 / BUG-A3 |
| ✅ | T-G-SEC-11 | requirements.txt 补全 asyncssh/openpyxl/passlib[bcrypt]/python-jose/cryptography | INFRA |
| ✅ | T-G-SEC-12 | settings.yaml 凭证移除，改从 env 读取，提供 .env.example | INFRA |

### Sprint G-P1 — 严重功能缺陷修复（P1，已完成）

| 状态 | 任务 | 说明 | 关联缺陷 |
|------|------|------|----------|
| ✅ | T-G-FUNC-1 | sip_user_agent.py 接入 SipSupplementary：__init__ 添加 _sip_supplementary 字段，register() 后实例化 | BUG-A1 / F202-F209 |
| ✅ | T-G-FUNC-2 | sip_call.py 接入 SipMedia：添加 _sip_media 字段，_handle_media_state 委托，F017 路径调用 get_stats() | BUG-A2 / F015/F017 |
| ✅ | T-G-FUNC-3 | test_execution.py device_config 改 JSONB，test_api.py 改 json.dumps | FUNC-017 |
| ✅ | T-G-FUNC-4 | plugin_registry.py _register_builtin_plugins 末尾追加 SignalingTracePlugin | 功能性 |
| ✅ | T-G-FUNC-5 | report_api.py N+1 改 selectinload（get_report_detail / get_domain_stats） | PERF-001 |
| ✅ | T-G-FUNC-6 | repositories/base.py 移除内部 commit，由 service 层控制事务 | DEBT-002 |
| ✅ | T-G-FUNC-7 | test_tasks.py 复用全局 async_engine，不再每次 create_async_engine | FUNC-014 |
| ✅ | T-G-FUNC-8 | 新建 alembic 迁移为 test_results.execution_id / signaling_traces.execution_id 等 FK 列建索引 | PERF |
| ✅ | T-G-FUNC-9 | report_api.py FA02 PDF 导出实现（weasyprint 或 reportlab） | FA02 |
| ✅ | T-G-FUNC-10 | device_api.py health-check 实现 ICMP ping + SIP OPTIONS + HTTP 探测 | 功能性 |
| ✅ | T-G-FUNC-11 | 新增 GET/PUT /api/settings 接口 + 前端 SystemSettings 持久化 | F003 |
| ✅ | T-G-FUNC-12 | Dashboard.vue 趋势图改用 reportApi.trend 真实数据 | FA04 |
| ✅ | T-G-FUNC-13 | plugin_registry.py _global_registry 加 threading.Lock 双重检查锁；删除重复 BasePlugin 改为从 capabilities/base_plugin.py 导入 | FUNC-015 |
| ✅ | T-G-FUNC-14 | TestExecution 加 last_step_index/checkpoint_at 字段，test_tasks 每步持久化，重启时从 checkpoint 恢复 | N007 |

### Sprint G-P2 — 功能补齐（P2，已完成）

| 状态 | 任务 | 说明 |
|------|------|------|
| ✅ | T-G-FUNC-15 | 实现 F210 闹钟服务（*55*HHMM#）、F211 遇忙回叫（*59#）、F217 指定代接（*11*DN#）、F218 同组代接（*11#）DTMF 功能码 |
| ✅ | T-G-FUNC-16 | 新增 IVR 菜单检测插件，覆盖 F701-F704 自动总机测试 |
| ✅ | T-G-FUNC-17 | ssh_plugin.py 封装 ntpq/ping action，覆盖 F901/F902 系统工具测试 |
| ✅ | T-G-FUNC-18 | 新增 security_audit_plugin.py，覆盖 F601-F604 安全配置核查 |
| ✅ | T-G-FUNC-19 | executor.py _execute_default/_execute_single 按 action 拆分 handler，dispatch 表替代长 if-elif（关联 DEBT-004/DEBT-007） |
| ✅ | T-G-FUNC-20 | web/src/api/client.ts any 替换为具体接口类型（关联 DEBT-006） |
| ✅ | T-G-FUNC-21 | 移除 sip_user_agent.py _MyAccount/_MyCall 死代码（关联 BUG-A11） |
| ✅ | T-G-FUNC-22 | 编写 docs/user_manual.md 用户手册（关联 N009） |

### Sprint G-P3 — 部署运维（P3，已完成）

| 状态 | 任务 | 说明 |
|------|------|------|
| ✅ | T-G-OPS-1 | 补齐 Dockerfile（多阶段构建：pjsua2 编译层 + 运行层） |
| ✅ | T-G-OPS-2 | 补齐 docker-compose.yaml（api/sip/worker/scheduler/postgres/redis 6 服务） |
| ✅ | T-G-OPS-3 | 4 个 systemd 服务统一非 root 用户（ippbx:ippbx）+ 加固指令 |
| ✅ | T-G-OPS-4 | scheduler 服务补 EnvironmentFile |
| ✅ | T-G-OPS-5 | nginx 增加limit_req + WS 透传 + upstream 端口对齐 8003 |
| ✅ | T-G-OPS-6 | ci-pipeline.sh 落地为 .github/workflows/ci.yml |

### Sprint G-P4 — 文档治理（P4，已完成）

| 状态 | 任务 | 说明 |
|------|------|------|
| ✅ | T-G-DOC-1 | ADR-003 状态 Proposed → Adopted，补实现验证附录 |
| ✅ | T-G-DOC-2 | bug_tracker.md 更新 FUNC-018 为已修复，新增 BUG-A1~A12 条目 |
| ✅ | T-G-DOC-3 | README 端口统一（建议 8003） |
| ✅ | T-G-DOC-4 | project_status.md 新增"安全债务"与"未实现需求"章节 |

---

## Sprint H — 全模块重构、优化与补全（2026-07-22 启动，P0/P1）

> 来源：`docs/design/sprint-h-refactor-plan-2026-07-22.md`（基于综合审核报告第五章优化建议）
> 目标：实现 F201/F212-F224/F302-F307/F407-F411/F503/FB03/N014 全部需求，修复 BUG-A4~A12，完成 PERF/FUNC/SEC 收尾

### Sprint H-A — SIP 协议栈深度补全（P0，已完成）

| 状态 | 任务 | 说明 | 关联缺陷 |
|------|------|------|----------|
| ✅ | T-H-A-1 | sip_dtmf.py INBAND DTMF 真实实现 | BUG-A4 |
| ✅ | T-H-A-2 | sip_media.py 视频通话真实实现（F105） | BUG-A5 |
| ✅ | T-H-A-3 | sip_media.py T.38 传真真实实现（F106） | BUG-A6 |
| ✅ | T-H-A-4 | sip_media.py play_dtmf_tone 实现 | BUG-A7 |
| ✅ | T-H-A-5 | sip_manager.py 三方通话去除 MagicMock | BUG-A8 |
| ✅ | T-H-A-6 | sip_call.py _bridge 退化路径告警日志 | BUG-A10 |
| ✅ | T-H-A-7 | sip_account.py 死导入移除 | BUG-A12 |

### Sprint H-B — 补充业务全面补齐（P0，已完成）

| 状态 | 任务 | 说明 |
|------|------|------|
| ✅ | T-H-B-1 | F201 来电显示实现 |
| ✅ | T-H-B-2 | F212 呼出限制（*54*KSSSS#） |
| ✅ | T-H-B-3 | F213 缩位拨号（*51*MN*TN#） |
| ✅ | T-H-B-4 | F214 延时热线（*52*DN#） |
| ✅ | T-H-B-5 | F215 立即热线 |
| ✅ | T-H-B-6 | F216 缺席用户服务（*50#） |
| ✅ | T-H-B-7 | F219 秘书服务（*13*） |
| ✅ | T-H-B-8 | F220 禁止呼出 |
| ✅ | T-H-B-9 | F221 撤销所有补充业务（#22*SSSS#） |
| ✅ | T-H-B-10 | F222 修改业务密码（*77*） |
| ✅ | T-H-B-11 | F223 号码查询 + F224 振铃查号 |

### Sprint H-C — 中继路由与设备管理补齐（P0，已完成）

> **本期不进行数字中继信令仿真（SS7/PRI/R2/FXO）**，F302-F305 通过 SipTerminal 拨打字冠占用中继测试正常/异常流程（拨打空号、振铃中途挂机等未正常接续场景）。被测 IPPBX 与配合设备实际对接数字中继后，测试平台通过 SipTerminal 拨打对应字冠占用中继，验证正常接续与异常流程。

| 状态 | 任务 | 说明 |
|------|------|------|
| ✅ | T-H-C-1 | F302 SS7 数字中继 — 通过 SipTerminal 拨打字冠占用中继测试正常/异常流程（不仿真信令） |
| ✅ | T-H-C-2 | F303 PRI 数字中继 — 通过 SipTerminal 拨打字冠占用中继测试正常/异常流程（不仿真信令） |
| ✅ | T-H-C-3 | F304 中国1号 — 通过 SipTerminal 拨打字冠占用中继测试正常/异常流程（不仿真信令） |
| ✅ | T-H-C-4 | F305 FXO 环路中继 — 通过 SipTerminal 拨打字冠占用中继测试正常/异常流程（不仿真信令） |
| ✅ | T-H-C-5 | F306 路由配置 |
| ✅ | T-H-C-6 | F307 信令网关配置 |
| ✅ | T-H-C-7 | F407 系统参数配置 |
| ✅ | T-H-C-8 | F408 程序更新 |
| ✅ | T-H-C-9 | F409 恢复出厂设置 |
| ✅ | T-H-C-10 | F410 镜像功能 |
| ✅ | T-H-C-11 | F411 自动备份 |

### Sprint H-D — 报告导出与系统功能（P1，已完成）

| 状态 | 任务 | 说明 |
|------|------|------|
| ✅ | T-H-D-1 | F503 操作日志 xlsx 导出 |
| ✅ | T-H-D-2 | FB03 邮件发送 |
| ✅ | T-H-D-3 | N014 性能基准测试套件 |
| ✅ | T-H-D-4 | PERF-002 report_api 分页 |
| ✅ | T-H-D-5 | FUNC-016 case_api 响应类型统一 |
| ✅ | T-H-D-6 | ssh_plugin known_hosts 修复 |
| ✅ | T-H-D-7 | N018 安全回归测试套件 |

### Sprint H-E — 文档治理与状态同步（P2，已完成）

| 状态 | 任务 | 说明 |
|------|------|------|
| ✅ | T-H-E-1 | dev_plan Sprint G 状态同步 + Sprint H 添加 |
| ✅ | T-H-E-2 | 需求文档实现状态更新 |
| ✅ | T-H-E-3 | 详细设计文档更新 |
| ✅ | T-H-E-4 | project_status 更新 |
| ✅ | T-H-E-5 | bug_tracker 更新 |
## P6 — 用例设备核对待办（2026-07-22 新增前转用例）

> `case-supp-agent` 在 `cases.json` 补充业务模块新增 4 条前转用例（TC-SUP-025~028）并入库（106 成功）。
> 以下为设备侧待核对项，**禁止臆造实值**，需派发 `case-supp-agent` 结合设备 `def_business` / `num_associated.fxs_port` 核对。

| 状态 | 关联用例 | 待核对项 | 当前暂填 | 核对依据 |
|------|---------|---------|---------|---------|
| 📋 | TC-SUP-025/026 | 不可及前转服务码 `*59*`/`#59#` | 暂拟值 | 设备 `def_business`（业务18） |
| 📋 | TC-SUP-025~028 | `fxs_port` 实值 | `"1"`（占位，导入时被过滤） | `num_associated.fxs_port` |
| 📋 | TC-SUP-026 | A 不可及状态构造方式（断电/离线/网络不可达） | 人工构造 | 设备实际行为 |
| 📋 | TC-SUP-027 | 无条件前转出局路由（字冠 9→中继、去 9 变换）及外线 9633888 可达性 | 沿用 SAMPLE 体系 | 设备中继配置 |
| 📋 | TC-SUP-028 | 前转目标忙处理策略（直接回忙 / 二次前转 / 语音提示） | 未定 | 设备 `def_business` |
| 📋 | TC-SUP-025~028 | 需求/业务编号映射（F218/F206、业务18/15） | 暂标 | 《需求文档》 |
| 📋 | TC-SUP-001~003,027,028 | 前转服务码 `*57*`/`#57#`/`*40*`/`*41*` 实值 | 沿用 SAMPLE | 设备侧确认 |

**注**：TC-SUP-026 第 2 步「构造 A 不可及」为人工设备状态构造，StepParser 判为 `unknown` 动作（预期内，不阻塞入库）。

---

## 2026-11-24 全量验证与修复

- [x] 后端 CI、覆盖率、前端 CI 与安全 E2E。
- [x] 运行时鉴权、强口令、JWT 轮换、settings 静态加密。
- [x] 验证器 fail-open、CDR/告警时间隔离、默认链假通过。
- [x] K-1～K-5、web_sub、自呼叫保护。
- [x] F011 暂停/继续、F012 单例重试、N007 混合并发恢复。
- [x] FB01 真实 PCAP、FB02 日志查看、FB03 RBAC。
- [x] 本地 Asterisk/SIPp 真实冒烟与线上临时数据冒烟。
- [x] 真实 IPPBX 真机验收：198.51.100.6 已完成多轮真机验收（2026-11-26 acceptance 13 passed、2026-12-01 flow 对照）；198.51.100.1 全账号 403，故障切换未复测。
- [ ] F104、完整视频/T.38、数字中继硬件信令（T.38 仅 SDP 协商；数字信令只能经外部 PEERGW 矩阵；状态见 bug_tracker §4）。
- [ ] 24 小时稳定性与 100 路真实并发（24h soak 历史 PASS；100 路上限 85/100，未本轮重跑）。
- [x] 设备表凭据加密与执行入口设备配置选择（VAL-SEC-004 Fernet 加密列；VAL-FUNC-011 `device_id` 选择）。

---

## 2026-11-28 用例场景化重设计（P0 + 试点）

- [x] 方案文档 `docs/design/case-scenario-redesign-20261128.md` + ADR-004
- [x] P0：容量语义隔离（capacity_guard）+ resolver 阻断，TC-PBXTRK-022 不再假绿
- [x] P0：INCONCLUSIVE 状态 + 证据门禁 + suite 汇总（`inconclusive_count`）
- [x] 场景模板 DSL（schema + CATALOG + `call.ip_to_ip` / `sup.call_forward` / `trunk.sip_outbound`）
- [x] case-spec-v2 编译服务 + resolver 分支 0 + `result_evidence` 证据落库
- [x] 2026-11-29 续修：`result_evidence` 读 API + 报告页判据证据弹窗
- [x] AI 拆分规则包 `docs/design/ai-case-planning-kit/`（prompt/schema/模板清单/validate CLI）
- [x] 迁移脚本 `scripts/migrate_cases_to_spec.py` + 10 条场景化试点用例（TC-SCN-001~010）
- [x] 真机验证：6 PASSED（基本呼叫/前转）、3 FAILED（中继路由未配置，失败有证据）、每条有 result_evidence
- [x] P1：case-spec API（templates/plan/preview/apply/approve/spec）+ 详情页场景编排（动态槽位、只读步骤预览、审批激活）+ 列表场景/评审筛选（2026-11-30）
- [x] P1：case-spec Excel/JSON 导入导出（显式 include_spec，默认兼容旧模板）+ 逐句覆盖率展示 + 导入审批/快照门禁（2026-11-30）
- [x] P1：AssertionEngine 完整执行 case-spec assertions（SIP 有序序列/响应码、话机/DTMF、CDR、设备配置、告警/Web/SSH；required/optional 门禁；SIPp 路径注入有序 sip_tokens/final_status）（2026-11-30）
- [ ] P1：ACTIVE 109 条逐条迁移（现有 ACTIVE 多为验收描述/物理话机操作，需人工重写而非自动拆分）
- [ ] P2：capacity 模板接 SippPlugin；legacy 文本解析退役（`IPPBX_LEGACY_TEXT_PARSER=off`）

---

## 2026-11-28 SIP 协议一致性与对接兼容性用例设计

- [x] 配合局参数核对 `docs/design/local-lab-peer-parameters-20261128.md`（两款 IMS / Siphon / TGW / PEERGW）
- [x] 用例设计 `docs/design/sip-protocol-interop-test-design-20261128.md`（A 组 18 + C 组 12）
- [x] 用例清单 `testcase_template/cases_sip_protocol_interop.json`（30 条，校验 0 错误）
- [x] 场景模板草案 `docs/design/scenario-templates-draft/`（5 个）
- [x] SIPp 场景资产 `docs/design/sipp-scenarios/`（8 个，来源 /opt/sipp-repo）
- [x] P1：新增 `sipp` 动作（step_flow/resolver）与 `sip`/`interop` category（已落地，见 2026-11-28 A 组试点；原条目未同步勾选）
- [ ] P1：配合局配置表 `peer_exchanges` + API + 设备详情页
- [ ] P1：A 组 18 条 + C 组 11 条真机执行（IMS-133 blocked）
- [ ] P2：数字中继 6U E1 → PEERGW 61-65 用例

### 2026-11-28 SIP A 组（协议一致性）试点

- [x] 新增 `sipp` 动作（step_flow/resolver/SippPlugin 数值收敛）与 `sip`/`interop` category
- [x] 模板 `sip.register` / `sip.call_basic` / `sip.options`
- [x] SIPp 结果判定接入 `_collect_sipp_evidence`，不再因无设备侧 SignalingTrace 而 INCONCLUSIVE
- [x] 2026-11-29 续修：SIPp 不再绕过非 SIP verifier；反向用例按预期状态码/超时判定；显式步骤 DTMF 完整序列门禁
- [x] 参数化场景 `register_auth_param.xml` / `uac_basic_auth_param.xml` / `uac_options.xml`（`test_scenarios/sipp/`）
- [x] 真机通过：`TC-SIP-002` Digest 注册（401→200）、`TC-SIP-008` OPTIONS（200，Allow 12 方法）
- [ ] INVITE 407 循环待查：SIPp Proxy-Authorization 的 uri 已对齐，仍需核对 6U 对 INVITE 的鉴权配置/账号
- [x] 注销（register_unreg_param）、重注册（register_rereg_param）、错误密码（expect_failure 反向判定）真机 PASSED
- [x] A 组已 PASSED 12 条：TC-SIP-001~009、TC-SIP-013、016、017（注册/鉴权/注销/重注册/错误密码/基本呼叫/CANCEL/OPTIONS/PRACK/Session Timer/SDP/DTMF）
- [x] FUNC-036 已修复：DTMF 收号三层丢失（插件透传/UA 级留存/验证链透传），TC-SIP-017 真机 PASSED
- [x] 6U CSU 扩展透传确认：183 带 `Require: 100rel` + `RSeq`（PRACK 必须）；`Supported: precondition,100rel,timer,path,replaces`；Session Timer Min-SE=180
- [x] DTMF（TC-SIP-017）：SipTerminal 双 UA（489999/489995 注册→呼叫→应答→RFC2833 发送），pjsua2 onDtmfDigit 收号验证通过
- [x] TC-SIP-016 SDP 协商（183 SDP：PCMA + telephone-event/101）PASSED
- [x] TC-SIP-010~012（2026-11-29 真机复测，`scripts/verify_sip_error_codes.py` + 6U tcpdump）：010 **INCONCLUSIVE**（6U 不代答 486，INVITE 原样转发忙线终端；pjsua2 单 call 无法模拟忙线应答）；011 **FAILED 规范偏差**（未分配 489998 → 183 放音非 404）；012 **FAILED 规范偏差**（489994 无应答完全静默不释放，较 489995 的 183 放音更严重）
- [x] TC-SIP-018（`scripts/verify_sip_anomalous.py`）：5/6 符合标准（400/415/488/420+Unsupported/481 全正确，无 500）；**PUBLISH→200 OK 偏差**（应 405/501）；INVITE Require:100rel 被 420 拒（CSU 只主动加不接受）
- [x] TC-SIP-015：rport 回填 PASS；CSU proxy 模式不插入 Record-Route（判据不适用）
- [ ] TC-SIP-014 **INCONCLUSIVE 配置缺口**：route 344 `SIPpeergw_65` → gateway 19 `SIPpeergw` used=0 且对端 198.51.100.13 与配置表不符，拨 656800004 无出局 INVITE（详见 local-lab-peer-parameters §5 缺口 2）；需设备侧启用后复测
- [x] IMS-133 采集结果：主机 198.51.100.24 离线、TGW used=0/无路由/无账号，C 组 INT-IMS-004 继续 blocked
- [ ] 多 Contact 场景（REG-006）
- [ ] CALL-001 改用 `call.ip_to_ip`（SipTerminal）：6U 的 48xxxx 由 CSU/`internal_csu` 处理，SIPp 直连 5060 会 407 或走 CSU 路由，不等价
- [ ] CANCEL/Session Timer/DTMF/PAI/Route/SDP 场景派生（需先定工具：SIPp 对 PTP 中继 or SipTerminal）
- [ ] C 组待 IMS-133 参数


---

## 已完成但此前未登记（2026-12-05 核对）

> 这些能力已在代码/门禁/真机中落地，但旧版计划未登记或未勾选。补登记不代表本次新做，证据指向已有文档/提交。

- [x] **flow-v1**：`flow_graph` IR + 编译断言 + `case_flow` API + 执行引擎 9 处接线 + 导入导出 + `atip flow` + Vue Flow 三视图编辑器；49 条 structured 迁移，`atip flow verify 49/49`（2026-12-01，见 `docs/design/flow-v1-implementation.md`）。
- [x] **测试方案（TestPlan）**：`test_plan_service` + `plan_api` + `/plans`、`/plans/:planId` 两页；静态用例包 + 动态筛选 + 执行溯源；真实 API/UI 闭环。
- [x] **PBX 设备日志**：4 张表 + `app/services/pbx_log/` 解析/状态机/ES 查询/验证器 + `/pbx-logs`、`/pbx-log-switch` 两页 + receiver service（只读消费设备侧 relay/ES）。
- [x] **环回测试台（analog_loop）**：rig + 验证器 + CLI + 用例；P0/P1/P2/P3 真机 12/12、40/40、10 口并发、PRI/SIP 出入局；通话中 DTMF/三方拍叉 blocked。
- [x] **case-spec-v2 P1**：模板/plan/preview/apply/approve API + 详情页场景编排 + Excel/JSON 导入导出 + AssertionEngine 全量断言（2026-11-30）。
- [x] **SIPp 动作与 A 组试点**：`sipp` 动作、参数化场景、`_collect_sipp_evidence`、TC-SIP 真机 12 条 PASSED（2026-11-29）。

---

## 2026-12-05 修复批次（已落地）

> 来源：`docs/reports/2026-12-04-project-review.md` §5 P0。目标不是加功能，而是收敛证据可信度与用例可执行口径。
> 2026-12-05 已落地并通过 `atip check` / `atip unit` / `atip front all`。

| # | 工作流 | 内容 | 状态 |
|---|--------|------|------|
| 1 | 证据完整性 | 注册失败→FAILED（不再 PASSED/SKIPPED）；`mark_registered` 仅在 `registered=True`；`_default_status_check` 检查返回；补单测 | ✅ 已完成 |
| 2 | 动作契约统一 | 动作表下沉 `app/engine/actions.py` 单一来源，`step_resolver`/`step_flow`/前端调色板派生；锁定两表相等 | ✅ 已完成 |
| 3 | 验证方式契约 | `/api/case/dropdowns` 下发 `verify_method`（后端单一来源）；前端去静态 8 项副本；契约测试 | ✅ 已完成 |
| 4 | 用例编写 v3 | flow-v1 作为规范格式；从 `verify_method`+`expected_result` 批量派生 assertion 候选（49 条） | ✅ 已完成 |
| 5 | 用例工作台 | `/workbench`：批量派生断言 / 机器检查 / 审批激活；无断言禁止 REVIEW→ACTIVE | ✅ 已完成 |
| 6 | 文档事实源 | README / project_status / 需求 §4 / bug_tracker / dev_plan / user_manual 与当前版本对齐 | ✅ 本批次产物 |

**验收结果**：注册失败用例该步为 FAILED；动作/验证方式单一来源契约测试通过；73 条「模拟线路」编辑可见/保存/回读不变；49 条 flow 自动补 126 断言，4 条激活、53 条待批；`atip check`/`unit`/`front all` 全过。
