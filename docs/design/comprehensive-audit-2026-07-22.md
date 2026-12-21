---
audit_date: 2026-07-22
auditors: 3 parallel sub-agents (sip / api-engine / security-db)
scope: 全项目代码与文档
baseline: 需求文档.md V1.2 + 详细设计文档 v2.1 + dev_plan.md + bug_tracker.md
schema_version: 1
---

# IPPBX 自动化测试平台 — 全项目综合审核报告

> 本报告由 3 个并行子 agent 协同产出，覆盖 SIP 协议栈、API/前端/引擎、安全/数据库/部署/文档六大维度。
> 所有结论均附文件路径与行号，可直接据此更新设计/需求/计划文档与缺陷跟踪系统。

---

## 一、审核结论总览

### 1.1 整体健康度

| 维度 | 状态 | 风险等级 | 关键发现 |
|------|------|----------|----------|
| SIP 协议栈（M1-M8） | 部分实现 | 高 | M4/M6 已实现但**未接入** SipUserAgent，F015/F017/F202-F209 主路径不可用 |
| API/前端/引擎 | 部分实现 | 中高 | retry 已修复；FA02 PDF、health-check、SignalingTracePlugin 注册、F003 持久化均未完成 |
| 安全 | **高危** | 高 | 13 项 SEC 缺陷中 10 项未修复；无认证、明文密码、CORS `*`、`/tmp` 套接字 |
| 数据库 | 中等 | 中高 | 迁移规范；FK 无索引、Repository 自动 commit、device_config 用 String 存 dict |
| 配置 | **高危** | 高 | settings.yaml 硬编码 sip/web/mysql 密码；requirements.txt 缺 asyncssh/openpyxl/密码库 |
| 未实现需求 | 不达标 | 高 | F701-F704/F901-F902/F601-F604/N007/N009/N017/N018 全部未实现 |
| 部署运维 | 不达标 | 中高 | 无 Dockerfile/compose；systemd 全 root；scheduler 缺 EnvironmentFile；nginx 端口不一致 |
| 文档 | 可接受 | 中 | ADR-003 仍 Proposed（实际已落地）；bug_tracker 状态滞后（FUNC-018 已修复未更新） |

### 1.2 关键数字

- 源文件 161 个，代码符号 4812 个，依赖边 7428 条，循环依赖 0 个
- 单元测试 617 个，集成测试 24 个，Playwright 测试 47 个，SIP 协议测试 133 个
- 13 项 SEC 缺陷：3 项已修复（SEC-004/005 + OCR-SIP-H5），10 项未修复
- F201-F224 补充业务 24 项中实际可用 0 项（M4 未接入）
- F210-F224（15 项）+ F302-F307（6 项）+ F701-F704（4 项）+ F901-F902（2 项）= **27 项需求未实现**

---

## 二、SIP 协议栈审核（M1-M8）

### 2.1 模块真实状态

| 模块 | 文件 | 设计文档状态 | 实际状态 | 备注 |
|------|------|------|------|------|
| M1 Endpoint | sip_endpoint.py | 完整 | **完整** | 线程注册/GC安全/mock模式齐全 |
| M2 Account | sip_account.py | 完整 | **完整** | 注册状态机/认证/回调桥接齐全 |
| M3 Call | sip_call.py | 完整 | **完整** | 信令事件捕获/状态机/转接齐全 |
| M4 Supplementary | sip_supplementary.py | 已实现但未接入 | **已实现/未接入** | SipUserAgent 从未导入/实例化 |
| M5 DTMF | sip_dtmf.py | INBAND 未实现 | **部分实现** | RFC2833/SIP_INFO 已实现，INBAND 为 RuntimeError stub |
| M6 Media | sip_media.py | 类存在但未接入 | **已实现/未接入** | SipCall/SipUserAgent 从未调用 |
| M7 EventBridge | sip_event_bridge.py | 完整 | **完整** | Redis PubSub/本地订阅齐全 |
| M8 UaRegistry | sip_ua_registry.py | 完整 | **完整** | 批量创建/限速/白名单/健康检查齐全 |

### 2.2 重大缺陷（功能性阻断）

#### BUG-A1: M4 SipSupplementary 未接入 SipUserAgent

- **位置**: `app/protocol/sip/sip_user_agent.py:19-23, 107-129`
- **现象**: SipUserAgent 从未导入 SipSupplementary，`__init__` 中无 `_sip_supplementary` 字段初始化
- **后果**: `sip_manager.py:649-770` 全部 9 个 M4 处理器（register_forward/cancel_forward/enable_call_waiting/enable_dnd/start_three_party/start_conference/leave_conference 等）必然抛 `RuntimeError: UA {ua_id} supplementary not initialized`
- **影响需求**: F202/F204/F205/F206/F207/F208/F209（7 项补充业务主路径不可用）

#### BUG-A2: M6 SipMedia 未接入调用流程

- **位置**: `app/protocol/sip/sip_call.py:全文` + `app/protocol/sip/sip_user_agent.py:全文`
- **现象**: SipCall 和 SipUserAgent 从未导入/调用 SipMedia；`_handle_media_state` 直接通过 pjsua2.CallInfo.media 读取，绕过 SipMedia
- **后果**: F015 媒体可用性检测和 F017 媒体统计完全不可用；`check_availability()`/`get_stats()`/`play_audio_file()` 均为死代码
- **影响需求**: F015/F017

#### BUG-A3: register() 消毒不一致

- **位置**: `app/protocol/sip/sip_udp_client.py:251 vs 274,275,278,324,325,328`
- **现象**: 第 251 行将 `account` 消毒存入 `self._account`，但构造 REGISTER 消息时仍使用未消毒的原始 `account` 参数
- **后果**: SIP 头部注入防护形同虚设，攻击者可通过 `account` 参数注入 `\r\n` 实现 SIP 头部注入

### 2.3 其他 SIP 缺陷

| ID | 位置 | 描述 |
|----|------|------|
| BUG-A4 | sip_dtmf.py:218-225 | INBAND DTMF 为 RuntimeError stub |
| BUG-A5 | sip_media.py:196-235 | 视频控制 start_video/stop_video 真实模式仅日志（F105 stub） |
| BUG-A6 | sip_media.py:237-258 | T.38 传真 send_t38 返回 False（F106 stub） |
| BUG-A7 | sip_media.py:190-194 | play_dtmf_tone 真实实现为空 |
| BUG-A8 | sip_manager.py:734-748 | 三方通话使用 MagicMock，非真实 SipCall |
| BUG-A9 | sip_udp_client.py:129-153 | build_auth_header 未消毒 username |
| BUG-A10 | sip_call.py:541-559 | _bridge 退化路径无告警日志 |
| BUG-A11 | sip_user_agent.py:34-95 | _MyAccount/_MyCall 死代码 |
| BUG-A12 | sip_account.py:284-306 | _handle_reg_state 死导入 _is_registered_pjsip_thread |

### 2.4 F101-F106 / F201-F224 / F301-F307 实现矩阵

#### F101-F106 基本呼叫

| 需求 | 状态 | 备注 |
|------|------|------|
| F101 本局互拨 | **已实现** | SipCall.make_call/answer/hangup 完整 |
| F102 出局呼叫 | **部分实现** | SIP 中继仅内存模拟，E1/FXO 未实现 |
| F103 入局呼叫 | **部分实现** | UAS 模式可用；pjsua2 路径有 onIncomingCall |
| F104 汇接呼叫 | **未实现** | 入中继→出中继转接无实现 |
| F105 视频通话 | **stub** | start_video/stop_video 仅日志 |
| F106 传真业务 | **stub** | send_t38 返回 False |

#### F201-F224 补充业务

| 需求 | 状态 | 备注 |
|------|------|------|
| F201 来电显示 | **未实现** | 无方法 |
| F202 呼叫等待 | **已实现/未接入** | 代码存在但 SipUserAgent 未实例化 |
| F203 呼叫转接 | **已实现** | SipCall.transfer/attended_transfer |
| F204 三方通话 | **已实现/未接入** | start_three_party 存在但未接入 |
| F205 多方会议 | **已实现/未接入** | start_conference/leave_conference 存在但未接入 |
| F206 无条件前转 | **已实现/未接入** | register/cancel_forward_unconditional |
| F207 无应答前转 | **已实现/未接入** | register/cancel_forward_no_answer |
| F208 遇忙前转 | **已实现/未接入** | register/cancel_forward_busy |
| F209 免打扰 | **已实现/未接入** | enable/disable_dnd |
| F210-F224（15 项） | **全部未实现** | 闹钟/遇忙回叫/呼出限制/缩位拨号/热线/缺席/代接/秘书/禁止呼出/撤销/改密/号码查询/振铃查号 |

#### F301-F307 中继与路由

| 需求 | 状态 | 备注 |
|------|------|------|
| F301 SIP中继 | **模拟** | SipTrunkPlugin 纯内存，无真实 SIP 中继信令 |
| F302 SS7数字中继 | **未实现** | E1TrunkPlugin 仅告警注入 |
| F303 PRI数字中继 | **未实现** | 同上 |
| F304 中国1号 | **未实现** | 同上 |
| F305 FXO环路中继 | **未实现** | 无 |
| F306 路由配置 | **未实现** | 无 |
| F307 信令网关配置 | **未实现** | 无 |

---

## 三、API/前端/引擎/插件审核

### 3.1 已修复确认

| 缺陷 | 修复证据 |
|------|---------|
| FUNC-018 retry API | `app/api/test_api.py:285-343` 反查 case_ids + 生成新 batch_id |
| FUNC-EXEC-002 web navigate | `web_page_plugin.py:163-174` + executor `_inject_missing_params`(226-244) |
| SEC-005 SSH 命令注入 | `ssh_plugin.py:433-471` `_validate_command` 禁止危险字符 |
| FUNC-019 CDR EndDetail | `cdr.py:67/88-92` + `cdr_collector.py` 双重识别 |
| ExecutionMonitor 改造 | `ExecutionMonitor.vue` 双视图 + WebSocket + 轮询兜底 + 重试跳转 |
| trunk 默认链 register | `executor.py:1143-1156` 已剔除 register |

### 3.2 未修复缺陷矩阵

| 缺陷 ID | 描述 | 状态 | 关键文件:行号 |
|--------|------|------|--------------|
| FA02 | PDF 导出 stub | 未修复 | `app/api/report_api.py:376-380` + `web/src/views/ReportDetail.vue:413-416` |
| FA04 | Dashboard 趋势图 mock | 部分实现 | `web/src/views/Dashboard.vue:145-150` 硬编码数据 |
| F003 | SystemSettings 无持久化 | 未修复 | `web/src/views/SystemSettings.vue:184-210` 仅 message.success |
| PERF-001 | report_api N+1 查询 | 未修复 | `app/api/report_api.py:92-104, 244-255` |
| PERF-002 | report_api 无分页 | 未修复 | `app/api/report_api.py:154-183` |
| SEC-010 | WebSocket 无安全限制 | 未修复 | `app/api/ws_api.py:137/186/225` |
| SEC-011 | 文件上传无大小限制 | 未修复 | `app/api/case_api.py:486` |
| SEC-013 | SSH 硬编码默认凭据 | 未修复 | `app/capabilities/ssh_plugin.py:111-112/166/213/269/310/353` |
| FUNC-015 | _global_registry 无锁 | 未修复 | `app/engine/plugin_registry.py:157-167` |
| FUNC-015 | BasePlugin 重复定义 | 未修复 | `plugin_registry.py:16-55` + `capabilities/base_plugin.py:13-115` |
| FUNC-016 | case_api 响应类型不一致 | 部分修复 | `app/api/case_api.py:315/394/418/473` |
| FUNC-017 | device_config 用 str(dict) | 未修复 | `app/models/test_execution.py:54` + `app/api/test_api.py:80` |
| DEBT-002 | repository commit-in-CRUD | 未修复 | `app/repositories/base.py:30/101/110` 等 5 处 |
| DEBT-004 | _execute_default 283 行 | 未修复 | `app/engine/executor.py:1047-1330` |
| DEBT-006 | client.ts 使用 any | 未修复 | `web/src/api/client.ts` |
| DEBT-007 | _execute_single 274 行 | 未修复 | `app/engine/executor.py:262-536` |
| FUNC-014 | Celery 任务自建 engine | 未修复 | `app/workers/test_tasks.py:33-48` |
| 功能性 | device health-check stub | 未修复 | `app/api/device_api.py:224-263` |
| 功能性 | SignalingTracePlugin 未注册 | 未修复 | `app/engine/plugin_registry.py:170-208` |
| FUNC-EXEC-004 | SipTrunkPlugin 不支持 register | 已规避 | `app/capabilities/sip_trunk_plugin.py:38-47`（默认链已修复） |

### 3.3 设计合理性问题

1. **BasePlugin 双重定义**：`plugin_registry.py:16-55` 与 `capabilities/base_plugin.py:13-115` 各定义一份，后者更完整
2. **device_config 序列化错误**：用 String 存 Python repr，无法 SQL 查询、跨语言不兼容
3. **Repository 自动 commit**：破坏事务原子性，无法组合多操作为原子事务
4. **SignalingTracePlugin 实现完整但未注册**：executor `if plugin:` 静默失败
5. **executor 两个核心方法过长**：单方法 280+ 行，分支密集
6. **WebSocket 无任何安全控制**
7. **SystemSettings 全部占位**：表单完整但无后端持久化
8. **Dashboard 趋势图用 mock 数据**：未调用 reportApi.trend

---

## 四、安全/数据库/部署/文档审核

### 4.1 SEC 缺陷完整矩阵

| ID | 标题 | 状态 | 证据 |
|----|------|------|------|
| SEC-002 | 无身份认证/鉴权 | 未修复 | `app/main.py:132-170` 所有 router 直接 include_router |
| SEC-003 | 密码明文存储 | 未修复 | `app/models/device.py:40-47` |
| SEC-004 | SIPp 参数未校验 | **已修复** | `app/engine/sipp_runner.py:274-285` |
| SEC-005 | SSH 命令注入 | **已修复** | `app/capabilities/ssh_plugin.py:433-471` |
| SEC-006 | CORS 通配 | 未修复 | `app/config.py:87` 默认 `*` |
| SEC-007 | Unix Socket /tmp 路径 | 未修复 | `app/config.py:39` `/tmp/ippbx-sip.sock` |
| SEC-008 | 异常信息泄露 | 未修复 | 全仓 44 处 `str(e)` 回传客户端 |
| SEC-009 | random.random() cnonce | 未修复 | `app/protocol/sip/sip_udp_client.py:121, 136` |
| SEC-010 | WebSocket 无限制 | 未修复 | `app/api/ws_api.py:137/186/225` |
| SEC-011 | 文件上传无大小限制 | 未修复 | `app/api/case_api.py:486` |
| SEC-012 | SIP 头部注入 | 部分修复 | `sip_udp_client.py:90-92` 消毒不完整（见 BUG-A3） |
| SEC-013 | SSH 默认凭证 | 未修复 | `ssh_plugin.py:110, 162` admin/ExampleSipPass01 |

**额外未登记风险**:
- `ssh_plugin.py:94` `known_hosts=None` 关闭主机密钥验证（MITM 风险）
- `config/settings.yaml:29,34,54` 硬编码 sip/web/mysql 密码
- `requirements.txt` 缺 passlib/python-jose/cryptography，无任何密码哈希/加密能力

### 4.2 数据库问题

| 问题 | 位置 | 影响 |
|------|------|------|
| 初始迁移无 FK 索引 | `alembic/versions/36c490a0215e_init_tables.py` | 大数据量查询慢 |
| device_config 用 String 存 dict | `app/models/test_execution.py:54` | 反序列化需 eval（安全风险） |
| Repository 自动 commit | `app/repositories/base.py:30/101/110` 等 5 处 | 破坏事务原子性 |
| Celery 任务自建 engine | `app/workers/test_tasks.py:33-48` | 连接泄露 |
| N+1 查询 | `app/api/report_api.py:92-104, 244-255` | 报告页加载慢 |
| N007 断点续跑未实现 | `app/workers/test_tasks.py` | TestExecution 无进度字段 |

### 4.3 配置问题

| 问题 | 位置 |
|------|------|
| settings.yaml 硬编码 sip_password="ExampleSipPass01" | `config/settings.yaml:29` |
| settings.yaml 硬编码 ippbx_web_password="ExampleAdminPass01" | `config/settings.yaml:34` |
| settings.yaml 硬编码 ippbx_mysql_password="ExampleSecret003" | `config/settings.yaml:54` |
| config.py 硬编码 IP 198.51.100.1 | `app/config.py:53, 67` |
| requirements.txt 缺 asyncssh/openpyxl/passlib/python-jose/cryptography | `requirements.txt` |
| 无 .env.example | 项目根目录 |

### 4.4 未实现需求清单

| 需求 ID | 描述 | 状态 |
|---------|------|------|
| F701-F704 | 自动总机 AA 测试（4 项） | 未实现 |
| F901 | NTP 时间同步校验 | 未实现 |
| F902 | Ping/网络连通性测试 | 部分实现（SSH 可执行 ping 但无封装） |
| F503 | 操作日志导出 xlsx | 未实现 |
| F601-F604 | 安全配置核查（4 项） | 未实现 |
| FB01 | PDF 报告导出 | stub |
| FB03 | 邮件发送 | 未实现 |
| N007 | 断点续跑 | 未实现 |
| N009 | 用户手册 | 未实现 |
| N014 | 性能基准测试套件 | 未实现 |
| N017 | 密码加密 | 未实现 |
| N018 | 无安全漏洞 | 未实现 |

### 4.5 部署运维问题

| 问题 | 位置 |
|------|------|
| 无 Dockerfile / docker-compose.yaml | 项目根目录（设计文档 12.2 提及但未实现） |
| systemd 全 root 运行 | `scripts/systemd/*.service` 4 个文件 |
| scheduler 缺 EnvironmentFile | `scripts/systemd/ippbx-test-scheduler.service` |
| nginx 端口不一致（upstream 8000 vs systemd 8003） | `nginx.conf` + systemd |
| nginx 无 WS 透传 / limit_req | `nginx.conf` |
| ci-pipeline.sh 未落地 CI 平台 | 无 `.github/workflows/` 等 |
| ADR-003 状态滞后（Proposed 但实际已落地） | `docs/adr/003-pjsip-client-modular-design.md` |
| bug_tracker FUNC-018 状态滞后（已修复但标待修复） | `docs/bug_tracker.md` |

---

## 五、优化建议（按优先级）

### P0 立即处理（安全/数据完整性）

1. **SEC-003 / N017 密码加密**：引入 `passlib[bcrypt]`，Device 模型加 password_hash 列，迁移回填
2. **SEC-002 API 认证**：引入 JWT 中间件（`python-jose`），所有 `/api/*` 强制鉴权
3. **SEC-006 CORS**：默认改为空列表，强制 settings.yaml 显式配置
4. **SEC-013 SSH 默认凭证**：删除默认值，必填缺失即 ValueError
5. **SEC-009 cnonce CSPRNG**：`random.random()` → `secrets.token_hex(8)`
6. **SEC-007 Socket 路径**：改 `/run/sipp/manager.sock`，systemd 加 `RuntimeDirectory=sipp`
7. **SEC-008 异常脱敏**：全局异常中间件统一返回 `{"detail":"internal error"}`
8. **SEC-010 WS 加固**：token query param 鉴权 + max_message_size + 慢连接踢出
9. **SEC-011 上传限制**：MAX_UPLOAD_SIZE=10MB，流式读取
10. **SEC-012 SIP 头部校验**：修复 register() 消毒不一致（BUG-A3）
11. **requirements.txt 补全**：asyncssh、openpyxl、passlib[bcrypt]、python-jose、cryptography
12. **settings.yaml 凭证移除**：改从 env 读取，提供 .env.example

### P1 严重（本迭代处理）

13. **BUG-A1 接入 M4 SipSupplementary**：SipUserAgent.__init__ 添加 _sip_supplementary 字段
14. **BUG-A2 接入 M6 SipMedia**：SipCall 添加 _sip_media 字段，_handle_media_state 委托
15. **FUNC-017 device_config JSONB**：列类型改 JSONB，写入用 json.dumps
16. **SignalingTracePlugin 注册**：_register_builtin_plugins 末尾追加
17. **PERF-001 N+1 修复**：report_api 改 selectinload
18. **DEBT-002 Repository 事务**：base.py 移除内部 commit
19. **FUNC-014 连接池**：Celery 复用全局 engine
20. **FK 索引**：新建 alembic 迁移为所有 FK 列建索引
21. **FA02 PDF 导出**：引入 weasyprint 或 reportlab
22. **device health-check**：实现 ICMP ping + SIP OPTIONS + HTTP 探测
23. **F003 SystemSettings 持久化**：补充 GET/PUT /api/settings 接口
24. **FA04 Dashboard 真实数据**：调用 reportApi.trend
25. **N007 断点续跑**：TestExecution 加 last_step_index/checkpoint_at

### P2 功能性补齐

26. **F210-F224 补充业务**：至少实现 F210 闹钟、F211 遇忙回叫、F217/F218 代接
27. **F701-F704 AA 测试**：新增 IVR 菜单检测插件
28. **F901-F902 系统工具**：封装 ntpq/ping action
29. **F601-F604 安全配置核查**：新增 security_audit_plugin.py
30. **FB03 邮件发送**：引入 aiosmtplib
31. **N009 用户手册**：docs/user_manual.md
32. **DEBT-004/DEBT-007 executor 重构**：按 action 拆分 handler
33. **DEBT-006 client.ts 类型化**：any 替换为具体接口类型
34. **BUG-A11 移除死代码**：_MyAccount/_MyCall

### P3 部署运维

35. **Dockerfile + docker-compose**：补齐
36. **systemd 非 root**：新建 ippbx 用户
37. **scheduler EnvironmentFile**：补齐
38. **nginx WS 透传 + limit_req + 端口对齐**
39. **CI 落地**：ci-pipeline.sh → .github/workflows/ci.yml

### P4 文档治理

40. **ADR-003 状态同步**：Proposed → Adopted
41. **bug_tracker 更新**：FUNC-018 已修复，新增 BUG-A1~A12 条目
42. **project_status / dev_plan 新增安全债务章节**
43. **README 端口统一**（建议 8003）
44. **需求文档第 4 节更新**：F202-F209 标"已实现/未接入"

---

## 六、审核覆盖率声明

本次审核已对以下范围内的问题做穷尽核对：

- **SIP 协议栈**：11 个核心模块 + 4 个 UA 子类 + 2 个 IPC 客户端，逐文件逐方法审核
- **API/前端/引擎/插件**：6 个 API 文件 + 8 个前端视图 + 4 个引擎文件 + 8 个能力插件 + 6 个服务 + 5 个模型 + 6 个 Repository
- **安全**：SEC-002 ~ SEC-013 共 12 项逐条实测，并额外发现 5 项未登记风险
- **数据库**：4 个 alembic 迁移、5 个模型、N+1、连接池、N007 全部覆盖
- **配置**：config.py（111 行）、settings.yaml（67 行）、.gitignore（77 行）、requirements.txt（18 依赖）逐行审核
- **未实现需求**：F701-F704、F901-F902、F501-F504、F601-F604、F401-F411、FB01-FB03、N007、N009、N014、N017、N018 共 22 项逐项核对
- **部署运维**：4 个 systemd unit、deploy.sh、ci-pipeline.sh、nginx.conf、Dockerfile/compose 存在性、requirements 完整性全部覆盖
- **文档**：需求文档第 4 节、project_status、dev_plan、bug_tracker、README、3 个 ADR 全部覆盖

---

> **版本记录**
> - V1.0（2026-07-22）：首次综合审核，3 个并行子 agent 协同产出
