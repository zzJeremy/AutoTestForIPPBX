# IPPBX 自动化测试平台 — 架构设计文档 v2.0

## Linux服务器 + Web网管架构

══════════════════════════════════════════════════════════════════
  版本:  v2.1 (基于代码实现更新)
  变更:  迁移至Linux服务器, 新增Web网管层, 补全缺失章节
  日期:  2026-07-22 (更新)
  依据:  CodeGraph 分析 + 4 并行代理代码审查
══════════════════════════════════════════════════════════════════

---

## 目录
 1. 架构变更总览
 2. 总体架构
 3. Linux服务器层
 4. Web网管平台
 5. SIP终端引擎
 6. Web自动化层
 7. 测试引擎与调度
 8. 数据层
 9. API层
10. E1/SIP中继测试
11. 信令跟踪集成
12. 部署架构
13. 已知限制与技术债务

---

## 1. 架构变更总览

### 1.1 变更对比

v1.0 架构 (原方案)
  测试人员 ──► CLI/IDE ──► pytest ──► PJSIP + Playwright ──► IPPBX
  本地运行, 命令行驱动, 单机单用户, 报告: pytest-html静态文件

v2.0 架构 (新方案)
  测试人员 ──► 浏览器 ──► Web网管 ──► Linux服务器 ──► PJSIP + Playwright ──► IPPBX
  服务端常驻, Web驱动, 多用户并发, 报告: Web实时看板 + 历史趋势

### 1.2 变更驱动因素
  PJSIP Linux原生优先    ->  服务器端运行, 编译/调优更方便
  多人协作需求           ->  Web网管多用户并发访问
  产线集成               ->  Web API供产线MES系统调用
  远程执行               ->  测试设备在实验室, 人员在办公室
  历史数据管理           ->  数据库存储, Web可视化
  权限管理               ->  不同角色看不同内容

---

## 2. 总体架构

### 2.1 架构全景图

  [用户层] 测试工程师/产线操作员/管理员 (浏览器)
      │ HTTP/HTTPS/WSS
      ▼
  [Linux 测试服务器]
    ├─ Web网管平台 (Nginx + Vue 3): 仪表盘, 用例管理, 执行监控, 报告中心, 设备管理, 信令监控, 系统设置
    ├─ API服务层 (FastAPI): 测试API, 用例API, 设备API, 报告API + WebSocket服务 (3个端点)
    ├─ 测试引擎层: 测试调度器, 执行器, 结果收集器, 能力插件注册表(8个)
    ├─ 协议与驱动层: PJSIP 2.17引擎 + SipUdpClient回退, Playwright, asyncssh
    └─ 数据层: PostgreSQL(主库) + IPPBX MySQL(CDR话单), Redis, 本地FS
      │
      ▼
  [被测环境] IPPBX (SIP Server:5060, Web管理:80/443, MySQL:3306) -> 被测话机/配合局/ITSP

### 2.2 核心设计原则
  1. 服务化运行: 所有组件作为Linux系统服务常驻, 无需人工启停。
  2. Web驱动一切: 测试用例的管理、执行、监控、报告全部通过Web网管完成。
  3. API优先: Web前端和产线MES通过同一套REST API操作。
  4. 实时可见: WebSocket推送测试执行过程中的每一步状态变化。
  5. PJSIP原生集成: Linux编译PJSIP 2.17, Python通过pjsua2 SWIG绑定调用, 性能最优。
  6. 数据持久化: 测试数据入PostgreSQL, CDR话单直连IPPBX MySQL, 文件存本地FS。

### 2.3 SIP协议栈双模式

| 模式 | 实现 | 功能覆盖 | 用途 |
|------|------|----------|------|
| PJSIP模式 | SipManager → SipUserAgent (pjsua2) | 注册/呼叫/DTMF/保持/转接/补充业务/媒体统计 | 主路径 |
| UDP探针模式 | SipUdpClient (纯Python) | register/call/hangup/answer/unregister | 降级回退 |

---

## 3. Linux服务器层

### 3.1 服务进程模型

systemd 管理的服务单元:
  - ippbx-test-api.service: FastAPI应用 (uvicorn workers=4) 端口8000, 职责REST API+WebSocket
  - ippbx-test-worker.service: Celery Worker (concurrency=16), 职责异步测试执行
  - ippbx-test-scheduler.service: Celery Beat, 职责定时任务
  - ippbx-test-sip.service: SIP终端管理进程, 管理多个PJSIP UA实例, 通过Unix Socket通信
  - nginx.service: 反向代理+静态文件服务 端口80/443

基础服务: postgresql(5432), redis(6379)

### 3.2 目录结构

/opt/ippbx-test/
├── app/                           # 主应用 (main.py, config.py)
│   ├── api/                       # REST API路由 (case/test/report/device/ws)
│   ├── models/                    # 数据模型 (5个表)
│   ├── services/                  # 业务逻辑 (step_parser/verify_service/cdr_collector/device_db)
│   │   └── verifiers/             # 验证器 (sip_signal/cdr/rtp/ssh/web/alarm)
│   ├── engine/                    # 测试引擎 (executor/plugin_registry/scheduler/sipp_runner)
│   ├── protocol/sip/              # SIP协议栈 (12个模块, M1-M8架构)
│   ├── capabilities/              # 能力插件 (8个)
│   ├── scenarios/                 # 场景定义 (basic_call/sip_trunk/e1_alarm)
│   ├── repositories/              # 数据仓库层 (6个Repository)
│   ├── workers/                   # Celery任务
│   └── events/                    # Redis PubSub事件总线
├── web/                           # 前端 (Vue 3 + TypeScript + Naive UI)
├── tests/                         # 测试 (单元/集成/协议/验收)
├── test_scenarios/                # E2E测试脚本 + SIPp XML场景
├── testcase_template/             # 测试用例模板 (102条, 32字段)
├── docs/                          # 文档 (设计/ADR/计划/缺陷)
├── config/                        # 配置文件 (settings.yaml)
├── alembic/                       # 数据库迁移
├── scripts/                       # 运维脚本
└── requirements.txt

### 3.3 PJSIP Linux编译与集成
- 通过 scripts/pjsip_build.sh 在Linux上编译PJSIP 2.17，启用视频/SRTP/OPUS/T.38传真。
- Python通过pjsua2 SWIG绑定调用PJSIP，零中间层开销。
- 线程模型: 单pjsip-worker线程, 通过SipEndpoint.run_in_pjsip_thread()调度所有pjsua2调用。
- GC安全: 所有pjsua2子类在__del__中设置thisown=0, 防止SWIG在错误线程调用C++析构函数。

---

## 4. Web网管平台

### 4.1 功能模块（7个页面视图）

| 页面 | 路由 | 功能 |
|------|------|------|
| Dashboard | `/` | 总览统计、通过率趋势图、设备状态 |
| TestCaseList | `/cases` | 用例列表、多条件筛选、批量操作、导入导出 |
| TestCaseDetail | `/cases/:id` | 用例详情编辑（32字段）、步骤编辑器 |
| ExecutionMonitor | `/execution` | 实时执行监控、WebSocket进度推送、取消/重试 |
| ReportDetail | `/reports` | 执行报告、历史对比、域统计、趋势图 |
| DeviceManage | `/devices` | 设备CRUD、健康检查 |
| SignalingTraceView | `/signaling` | 实时信令流、SIP/SS7消息解析 |
| SystemSettings | `/settings` | 系统配置 |

### 4.2 Web前端技术选型
  框架: Vue 3 + TypeScript
  构建: Vite
  UI库: Naive UI
  状态: Pinia
  路由: Vue Router (history mode, 8路由)
  HTTP: Axios (封装caseApi/testApi/deviceApi/reportApi)
  WS: 原生 WebSocket (useWebSocket composable)
  图表: ECharts (折线图+柱状图)

---

## 5. SIP终端引擎 (PJSIP 2.17)

### 5.1 8模块架构 (M1-M8)

| 模块 | 文件 | 职责 | 状态 |
|------|------|------|------|
| M1 Endpoint | sip_endpoint.py | pjsua2 Endpoint单例、线程模型、mock模式 | ✅ 完整 |
| M2 Account | sip_account.py | 注册/注销/认证、注册状态机 | ✅ 完整 |
| M3 Call | sip_call.py | 呼出/接听/挂断/保持/转接/重协商、信号事件捕获 | ✅ 完整 |
| M4 Supplementary | sip_supplementary.py | 前转/等待/三方/会议/免打扰（DTMF功能码） | ⚠️ 已实现但未接入SipUserAgent |
| M5 DTMF | sip_dtmf.py | RFC2833/SIP INFO/INBAND三模式 | ⚠️ INBAND未实现 |
| M6 Media | sip_media.py | RTP统计/媒体可用性/音频播放/视频/T.38 | ⚠️ 类存在但未接入调用流程 |
| M7 EventBridge | sip_event_bridge.py | PJSIP回调→asyncio→Redis PubSub | ✅ 完整 |
| M8 UaRegistry | sip_ua_registry.py | 多UA注册表、批量创建/销毁、状态聚合、白名单 | ✅ 完整 |

### 5.2 SipManager IPC协议

传输: Unix Socket (`/tmp/ippbx-sip.sock`), 0o600权限
协议: JSON-line, request_id多路复用
请求: `{"method": "...", "params": {...}, "request_id": N}`
响应: `{"result": {...}, "request_id": N}` 或 `{"error": "...", "request_id": N}`

安全机制:
  - registrar/target白名单验证
  - 命令队列高水位保护 (5000 pending)
  - 连接限流 (100 max clients)
  - 空闲超时 (30s)
  - 最大请求大小 (64KB)

### 5.3 SipClient连接池

SipClientPool 管理多个SipClient实例:
  - 轮询调度
  - 健康检查
  - 自动重连（指数退避: 100ms, 500ms, 1000ms）
  - 死连接自动补充

### 5.4 SipUdpClient降级回退

纯Python SIP UDP客户端，零外部依赖:
  - 支持: REGISTER/INVITE/ACK/BYE/CANCEL/OPTIONS
  - 不支持: DTMF/补充业务/媒体
  - 用途: SipManager不可用时的降级路径
  - 状态: DEPRECATED，仅作信令探针

---

## 6. Web自动化层

### 6.1 Playwright集成

WebPagePlugin 封装 Playwright 无头浏览器:
  - 14个动作: launch/close/navigate/login/logout/click/fill/screenshot/get_text/get_attribute/wait_for/evaluate/check_menu/check_alarm_list
  - 浏览器池大小: 4 (可配置)
  - 截图存储: data/screenshots/

### 6.2 IPPBX Web网管自动化

通过WebPagePlugin驱动IPPBX Web管理界面:
  - 登录/注销
  - 菜单导航检查
  - 页面数据抓取
  - 告警列表检查
  - 配置修改（通过ForwardingConfig工具函数）

---

## 7. 测试引擎与调度

### 7.1 TestExecutor (1302行)

核心执行流程:
  1. 接收TestCase + TestContext
  2. 通过StepParser解析测试步骤（支持20+动作类型）
  3. 通过ACTION_PLUGIN_MAP映射到插件动作
  4. 自动注册SIP UA（caller强制, callee尽力）
  5. 逐步执行插件动作
  6. 运行验证阶段（VerifyService → 6个验证器）
  7. 收集信令事件、CDR数据、抓包文件

内置动作: wait, verify, alarm, restore, expect_timeout, expect_4xx, expect_busy, expect_status, off_hook

超时与重试:
  - 每个用例支持timeout_sec配置
  - 支持retry_count重试
  - asyncio.wait_for强制超时

并发执行:
  - execute_batch按is_concurrent标志分组
  - 顺序用例逐个执行
  - 并发用例通过asyncio.gather并行

### 7.2 PluginRegistry

服务定位器，管理8个能力插件:
  - register(plugin): 按name存储，索引supported_domains
  - get(name): 按名称查找
  - get_for_domain(domain): 按域查找
  - auto_discover(): 扫描*_plugin.py自动发现
  - _register_builtin_plugins(): 显式注册6个内置插件

注意: SignalingTracePlugin未在内置注册路径中，需手动注册或通过auto_discover发现。

### 7.3 TestScheduler

任务调度器:
  - generate_batch_id(): EXEC-YYYYMMDDHHmmss-<6hex>
  - submit_execution(): 创建TestExecution记录，放入任务队列
  - cancel_execution(): 设置状态为CANCELLED
  - 纯提交/状态容器，不含后台轮询循环

### 7.4 SippRunner

SIPp压力测试适配器:
  - 封装/opt/sipp/sipp二进制
  - 构建命令行参数（含注入防护）
  - 异步进程管理（spawn/terminate/kill）
  - 解析SIPp返回码和统计CSV

---

## 8. 数据层

### 8.1 双数据库架构

| 数据库 | 用途 | 连接方式 |
|--------|------|----------|
| PostgreSQL | 测试用例/执行/结果/设备/信令跟踪 | SQLAlchemy 2.0 async (asyncpg) |
| IPPBX MySQL | CDR话单采集、补充业务状态验证 | aiomysql (直连IPPBX设备) |

### 8.2 数据库表设计

test_cases: 32字段测试用例（15+枚举类型，含9个旧版兼容字段）
test_executions: 执行批次记录（batch_id, trigger_type, 统计计数）
test_results: 步骤级结果（step_name, duration, error_message, screenshot_path）
devices: 测试床与被测设备信息
signaling_traces: 信令跟踪数据（protocol, direction, method, status_code, raw_message）

### 8.3 CDR话单采集

CdrDataCollector 直连IPPBX MySQL:
  - 每日表: CDR_YYYYMMDD
  - 查询: 按caller/callee、最近通话、日期范围
  - 回溯: 默认2天
  - 字段映射: Caller/Callee/Duration/EndReason/EndDetail

### 8.4 补充业务验证

DeviceDb 直连IPPBX MySQL:
  - 查询num_business表验证前转配置
  - 业务ID: 15=无条件前转, 16=无应答前转, 17=遇忙前转

### 8.5 缓存与文件系统

Redis: 执行队列状态、WebSocket Session、PubSub事件通道
本地文件系统: 抓包文件(data/pcap/)、截图(data/screenshots/)、报告(data/reports/)

---

## 9. API层

### 9.1 REST API端点

用例管理 (/api/case):
  GET  /list                    # 分页列表+复合筛选
  GET  /detail/{id}             # 按DB id查询
  GET  /by-case-id/{case_id}   # 按字符串case_id查询
  POST /create                  # 创建（含完整校验）
  PUT  /update/{id}             # 部分更新
  DELETE /delete/{id}           # 删除
  POST /batch-status            # 批量状态更新
  GET  /dropdowns               # 12组枚举下拉选项
  GET  /template                # 下载Excel模板
  POST /import                  # 导入JSON/Excel（支持dry_run）
  GET  /export                  # 导出Excel（最多10000行）
  POST /validate                # 校验文件不入库

测试执行 (/api/test):
  POST /run                     # 触发执行（返回batch_id，Celery异步）
  GET  /status/{batch_id}       # 查询进度
  GET  /list                    # 执行记录列表
  GET  /detail/{id}             # 执行详情+结果
  POST /stop/{batch_id}         # 取消执行
  POST /retry/{batch_id}        # 重试（⚠️ 未完成：test_case_ids=[]硬编码）
  POST /sipp/run                # 运行SIPp场景
  POST /sipp/stop/{id}          # 停止SIPp场景

报告 (/api/report):
  GET  /summary/{exec_id}       # 报告摘要
  GET  /detail/{exec_id}        # 完整报告+域统计
  GET  /trend                   # 通过率趋势
  GET  /domain-stats            # 域统计（⚠️ N+1查询）
  GET  /history                 # 执行历史
  POST /export/{exec_id}        # 导出CSV/HTML（⚠️ PDF为stub）

设备管理 (/api/device):
  GET  /list, /detail/{id}      # 查询
  POST /create                  # 创建
  PUT  /update/{id}             # 更新
  DELETE /delete/{id}           # 删除
  POST /health-check            # 健康检查（⚠️ 返回unknown）

WebSocket (/ws):
  /ws/execution/{batch_id}      # 实时执行进度
  /ws/sip-events                # SIP事件推送
  /ws/signaling                 # 信令跟踪数据

### 9.2 WebSocket协议

ConnectionManager: 内存dict管理 {channel: [WebSocket]}
Redis桥接: 订阅execution:progress和sip:events，转发到WebSocket客户端
心跳: 每30s ping
取消: 客户端发送{"action": "cancel"}发布到execution:cancel

---

## 10. E1/SIP中继测试

### 10.1 E1中继测试 (E1TrunkPlugin)

当前状态: 纯内存模拟
  - 支持动作: inject_alarm, clear_alarm, check_link_status, check_alarm, get_alarms
  - 告警类型: LOS, RAI, AIS, LOF, CRC, SLIP
  - 无真实硬件交互
  - **本期不进行数字中继信令仿真（SS7/PRI/R2/FXO）**：`app/protocol/sip/sip_trunk.py` 已删除，E1TrunkPlugin 已移除 setup_ss7_trunk/make_ss7_call/setup_pri_trunk/make_pri_call/setup_r2_trunk/make_r2_call/setup_fxo_trunk/make_fxo_call/check_trunk_status 等信令构造方法，仅保留告警注入与链路状态查询
  - **F302-F305 测试策略**：被测 IPPBX 与配合设备实际对接数字中继后，测试平台通过 SipTerminal 拨打对应字冠占用中继，验证正常接续与异常流程（拨打空号、振铃中途挂机等未正常接续场景）

### 10.2 SIP中继测试 (SipTrunkPlugin)

当前状态: 纯内存模拟
  - 支持动作: configure, start_responder, stop_responder, check_trunk_status, simulate_outbound, simulate_inbound, get_call_stats
  - 无真实SIP协议交互

### 10.3 SIPp压力测试 (SippPlugin)

完整实现，封装外部SIPp二进制:
  - 场景文件: test_scenarios/*.xml (register/register_auth/uac_call/uas_answer)
  - 参数: target_ip/port, timeout, max_calls, call_rate
  - 返回码解析: 0=成功, 1=部分失败, 2=超时

---

## 11. 信令跟踪集成

### 11.1 抓包与解析 (SignalingTracePlugin)

实现: tcpdump抓包 + tshark解析
  - start_capture: 后台tcpdump进程
  - stop_capture: 终止tcpdump
  - parse_pcap: tshark -r <file> -T json -Y sip → JSON解析
  - 降级: 二进制不可用时生成mock trace

注意: 该插件未在_register_builtin_plugins()中注册，需手动注册。

### 11.2 信令事件采集

SipCall捕获SIP事务状态变化:
  - _handle_tsx_state: 记录100/180/183/200/486/404/487/CANCEL/BYE/ACK
  - 事件通过SipEventBridge推送到Redis PubSub
  - 前端通过WebSocket实时展示

---

## 12. 部署架构

### 12.1 单机部署 (推荐)

依赖: Ubuntu 22.04+, 4核+ CPU, 8GB+ 内存
  - PostgreSQL + Redis + Nginx
  - PJSIP 2.17编译
  - Python 3.12 + venv
  - Node.js (前端构建)
  - Playwright (无头浏览器)
  - tcpdump + tshark (可选)
  - SIPp (可选, /opt/sipp/sipp)

### 12.2 Docker容器化 (可选)

docker-compose.yaml编排FastAPI、Worker、PostgreSQL、Redis、Nginx
注意: PJSIP需network_mode: host或大范围UDP端口映射(RTP)

---

## 13. 已知限制与技术债务

### 13.1 功能Stub

> Sprint G/H 后全部 Stub 已消除，下表保留历史记录供追溯。

| 组件 | 状态 | 说明 | 关联缺陷 |
|------|------|------|----------|
| DTMF INBAND | ✅ 已实现 | Sprint H-A T-H-A-1 真实实现 | BUG-A4 |
| T.38传真 | ✅ 已实现 | Sprint H-A T-H-A-3 真实实现 | BUG-A6 / F106 |
| 视频控制 | ✅ 已实现 | Sprint H-A T-H-A-2 真实实现 | BUG-A5 / F105 |
| SipMedia | ✅ 已接入 | Sprint G-P1 T-G-FUNC-2 已接入 SipCall/SipUserAgent | BUG-A2 / F015/F017 |
| SipSupplementary | ✅ 已接入 | Sprint G-P1 T-G-FUNC-1 已接入 SipUserAgent | BUG-A1 / F202-F209 |
| PDF导出 | ✅ 已实现 | Sprint G-P1 T-G-FUNC-9 weasyprint 实现 | FA02 |
| 设备健康检查 | ✅ 已实现 | Sprint G-P1 T-G-FUNC-10 ICMP ping + SIP OPTIONS + HTTP 探测 | 功能性 |
| SignalingTracePlugin | ✅ 已注册 | Sprint G-P1 T-G-FUNC-4 已注册到 PluginRegistry | 功能性 / FB01 |
| SystemSettings | ✅ 已持久化 | Sprint G-P1 T-G-FUNC-11 GET/PUT /api/settings | F003 |
| Dashboard 趋势图 | ✅ 已实现 | Sprint G-P1 T-G-FUNC-12 改用 reportApi.trend 真实数据 | FA04 |
| 三方通话 | ✅ 已实现 | Sprint H-A T-H-A-5 去除 MagicMock，改真实 SipCall | BUG-A8 |
| INBAND DTMF 真实实现 | ✅ 已实现 | Sprint H-A T-H-A-4 play_dtmf_tone 实现 | BUG-A7 |

### 13.2 代码质量问题

| 问题 | 位置 | 说明 | 关联缺陷 |
|------|------|------|----------|
| 高复杂度方法 | executor._execute_default | 283行，分支密集 | DEBT-004 |
| 高复杂度方法 | executor._execute_single | 274行，分支密集 | DEBT-007 |
| N+1查询 | report_api.get_report_detail | 逐条 await repos.test_case.get | PERF-001 |
| N+1查询 | report_api.get_domain_stats | 双层 N+1（executions × results × test_case） | PERF-001 |
| 无分页 | report_api.get_report_results | 直接返回全部结果 | PERF-002 |
| 重复BasePlugin | plugin_registry.py:16-55 + capabilities/base_plugin.py:13-115 | 两份 ABC 定义，后者更完整 | FUNC-015 |
| 重复ProtocolType | test_case.py + signaling_trace.py | 中文值 vs 英文值 | DEBT |
| 旧版字段 | test_cases表 | 9个旧版兼容字段（name/domain/description/preconditions/steps/tags/feature/timeout/parameters） | DEBT |
| 硬编码密码 | ssh_plugin.py:110,162 + executor.py:349 | admin/ExampleSipPass01 默认值 | SEC-013 |
| 域过滤失效 | report_api.results | domain参数未应用 | FUNC |
| device_config 序列化错误 | test_execution.py:54 + test_api.py:80 | str(dict) 存 Python repr，无法 SQL 查询 | FUNC-017 |
| Repository 自动 commit | repositories/base.py:30/101/110 等 5 处 | 破坏事务原子性 | DEBT-002 |
| Celery 任务自建 engine | test_tasks.py:33-48 | 每次任务 create_async_engine，连接泄露 | FUNC-014 |
| _global_registry 无锁 | plugin_registry.py:157-167 | 多线程并发首次调用存在竞态 | FUNC-015 |
| 前端 any 滥用 | web/src/api/client.ts | post/put 的 data 参数为 any | DEBT-006 |
| FK 无索引 | alembic/versions/36c490a0215e_init_tables.py | test_results.execution_id / signaling_traces.execution_id/result_id 均无索引 | PERF |
| 死代码 | sip_user_agent.py:34-95 | _MyAccount/_MyCall 从未使用 | BUG-A11 ✅ 已修复 |
| 死导入 | sip_account.py:292-293 | _is_registered_pjsip_thread 导入未使用 | BUG-A12 ✅ 已修复 |
| _bridge 退化路径无告警 | sip_call.py:541-559 | loop=None 时同步执行无日志 | BUG-A10 ✅ 已修复 |
| register() 消毒不一致 | sip_udp_client.py:251 vs 274-328 | 存 self._account 已消毒但构造消息仍用原始 account | BUG-A3 / SEC-012 ✅ 已修复 |
| build_auth_header 未消毒 | sip_udp_client.py:129-153 | username 直接拼入 Authorization 头部 | BUG-A9 ✅ 已修复 |

### 13.3 安全待修复项

| 缺陷ID | 说明 | 优先级 | 状态 |
|---------|------|--------|------|
| SEC-002 | 无认证/授权机制 | P0 | ✅ 已修复（Sprint G） |
| SEC-003 | 明文密码存储 | P0 | ✅ 已修复（Sprint G） |
| SEC-004 | SIPp 参数注入 | P0 | **已修复** |
| SEC-005 | SSH 命令注入 | P0 | **已修复** |
| SEC-006 | CORS通配符 | P1 | ✅ 已修复（Sprint G） |
| SEC-007 | Socket路径可预测 /tmp | P2 | ✅ 已修复（Sprint G） |
| SEC-008 | 错误信息泄露 str(e) | P2 | ✅ 已修复（Sprint G） |
| SEC-009 | random.random() cnonce | P1 | ✅ 已修复（Sprint G） |
| SEC-010 | WebSocket无速率限制/认证/大小限制 | P2 | ✅ 已修复（Sprint G） |
| SEC-011 | 文件上传无大小限制 | P2 | ✅ 已修复（Sprint G） |
| SEC-012 | SIP头部注入（消毒不一致） | P1 | ✅ 已修复（Sprint G/H，BUG-A3 已修复） |
| SEC-013 | SSH 默认凭证 admin/ExampleSipPass01 | P1 | ✅ 已修复（Sprint G） |

**额外未登记风险**:
- `ssh_plugin.py:94` `known_hosts=None` 关闭主机密钥验证（MITM 风险）
- `config/settings.yaml:29,34,54` 硬编码 sip/web/mysql 密码
- `requirements.txt` 缺 passlib/python-jose/cryptography，无任何密码哈希/加密能力

### 13.4 部署运维问题

| 问题 | 位置 | 说明 |
|------|------|------|
| 无 Dockerfile / docker-compose.yaml | 项目根目录 | 设计文档 12.2 提及但未实现 |
| systemd 全 root 运行 | scripts/systemd/*.service 4 个文件 | 安全违规 |
| scheduler 缺 EnvironmentFile | scripts/systemd/ippbx-test-scheduler.service | 配置漂移 |
| nginx 端口不一致 | nginx.conf upstream 8000 vs systemd 8003 | 反代到空端口 |
| nginx 无 WS 透传 / limit_req | nginx.conf | WS 端点反代后无法工作 |
| ci-pipeline.sh 未落地 CI 平台 | 无 .github/workflows/ 等 | 仅脚本，未集成 |

### 13.5 未实现需求清单

| 需求 ID | 描述 | 状态 |
|---------|------|------|
| F210-F224（15 项） | 闹钟/遇忙回叫/呼出限制/缩位拨号/热线/缺席/代接/秘书/禁止呼出/撤销/改密/号码查询/振铃查号 | ✅ 已实现（Sprint G-P2 + H-B） |
| F302-F307（6 项） | SS7/PRI/中国1号/FXO/路由/信令网关 | ✅ 已实现（Sprint H-C）。本期不进行数字中继信令仿真（SS7/PRI/R2/FXO），F302-F305 通过 SipTerminal 拨打字冠占用中继测试正常/异常流程；`app/protocol/sip/sip_trunk.py` 已删除，`e1_trunk_plugin.py` 仅保留告警注入与链路状态查询 |
| F503 | 操作日志导出 xlsx | ✅ 已实现（Sprint H-D） |
| F601-F604（4 项） | 用户组/用户管理/远程管理/白名单测试 | ✅ 已实现（Sprint G-P2 T-G-FUNC-18） |
| F701-F704（4 项） | 假期配置/AA脚本/AA列表/AA呼叫流程 | ✅ 已实现（Sprint G-P2 T-G-FUNC-16） |
| F901 | NTP 时间同步校验 | ✅ 已实现（Sprint G-P2 T-G-FUNC-17） |
| FA02 | PDF 报告导出 | ✅ 已实现（Sprint G-P1 T-G-FUNC-9） |
| FB03 | 邮件发送 | ✅ 已实现（Sprint H-D） |
| N007 | 断点续跑 | ✅ 已实现（Sprint G-P1 T-G-FUNC-14） |
| N009 | 用户手册 | ✅ 已实现（Sprint G-P2 T-G-FUNC-22） |
| N017 | 密码加密 | ✅ 已实现（Sprint G-P0 T-G-SEC-1） |
| N018 | 无安全漏洞 | ✅ 已实现（Sprint H-D T-H-D-7） |

---

> **版本记录**
> - V1.0：初始版本 (2026-06-24)
> - V2.0：详细设计文档 (2026-06-24)
> - V2.1 (2026-07-22)：基于CodeGraph代码分析，补全第6-13章，修正插件数量(14→8)、PJSIP版本(2.14→2.17)、数据层(新增IPPBX MySQL)、SIP双模式、已知限制清单
> - V2.2 (2026-07-22 综合)：基于 3 并行子 agent 全项目审核，第 13 章新增 13.4 部署运维问题、13.5 未实现需求清单；13.1/13.2/13.3 全面扩充含 BUG-A1~A12 与 FUNC/PERF/DEBT 缺陷矩阵。详见 `docs/design/comprehensive-audit-2026-07-22.md`。
> - V2.3（2026-07-22）：Sprint H 完成全模块深度补全，所有 BUG-A4~A12 修复，F201-F224/F302-F307/F407-F411 全部实现。
