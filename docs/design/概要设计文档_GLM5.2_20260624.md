
# 文档内容
IPPBX 自动化测试平台 — 概要设计文档 v2.0

## Linux服务器 + Web网管架构

══════════════════════════════════════════════════════════════════
  版本:  v2.0 (架构重构)
  变更:  迁移至Linux服务器, 新增Web网管层, 更名为概要设计文档
  日期:  2026-06-24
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
10. E1/SIP中继测试 (保留)
11. 信令跟踪集成 (保留)
12. 部署架构
13. 实施路线图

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
    ├─ Web网管平台 (Nginx + Vue): 仪表盘, 用例管理, 执行监控, 报告中心, 系统管理
    ├─ API服务层: 测试API, 用例API, 设备API, 报告API, 系统API + WebSocket服务
    ├─ 测试引擎层: 测试调度器, 执行器池, 结果收集器, 能力插件注册表(8个)
    ├─ 协议与驱动层: PJSIP 2.17引擎 + SipUdpClient回退, Playwright, REST Client
    └─ 数据层: PostgreSQL(主库) + IPPBX MySQL(CDR话单), Redis, 本地FS
      │
      ▼
  [被测环境] IPPBX (SIP Server:5060, Web管理:80/443, E1/SIP中继接口) -> 被测话机/配合局/ITSP

### 2.2 核心设计原则
  1. 服务化运行: 所有组件作为Linux系统服务常驻, 无需人工启停。
  2. Web驱动一切: 测试用例的管理、执行、监控、报告全部通过Web网管完成。
  3. API优先: Web前端和产线MES通过同一套REST API操作。
  4. 实时可见: WebSocket推送测试执行过程中的每一步状态变化。
  5. PJSIP原生集成: Linux编译PJSIP 2.17, Python通过pjsua2 SWIG绑定调用, 性能最优。保留SipUdpClient作为降级回退。
  6. 数据持久化: 测试用例/执行/结果入PostgreSQL, CDR话单直连IPPBX MySQL, 文件存本地FS, 支持历史回溯和趋势分析。

---

## 3. Linux服务器层

### 3.1 服务进程模型

Linux Server (Ubuntu 22.04 / CentOS 9)
systemd 管理的服务单元:
  - ippbx-test-api.service: FastAPI应用 (uvicorn workers=4) 端口8000, 职责REST API+WebSocket
  - ippbx-test-worker.service: Celery Worker (concurrency=4), 职责异步测试执行、长时间任务
  - ippbx-test-scheduler.service: Celery Beat, 职责定时任务、周期性回归测试
  - ippbx-test-sip.service: SIP终端管理进程, 管理多个PJSIP UA实例生命周期, 通过Unix Socket通信
  - nginx.service: 反向代理+静态文件服务 端口80/443
基础服务: postgresql(5432), redis(6379), chrony(NTP时间同步)

### 3.2 目录结构

/opt/ippbx-test/
├── app/                           # 主应用 (main.py, config.py)
│   ├── api/                       # REST API路由
│   ├── models/                    # 数据模型
│   ├── services/                  # 业务逻辑
│   ├── engine/                    # 测试引擎
│   ├── protocol/                  # 协议层
│   ├── capabilities/              # 能力插件 (14个)
│   ├── assertions/                # 断言引擎
│   ├── scenarios/                 # 场景定义
│   └── workers/                   # Celery任务
├── web/                           # 前端
├── tests/                         # 测试用例定义
├── config/                        # 配置文件
├── migrations/                    # 数据库迁移
├── scripts/                       # 运维脚本
└── docker/                        # 可选Docker部署

### 3.3 PJSIP Linux编译与集成
- 通过 scripts/pjsip_build.sh 在Linux上编译PJSIP 2.17，启用视频/SRTP/OPUS/T.38传真。
- Python通过pjsua2 SWIG绑定调用PJSIP，零中间层开销。
- SIP协议栈采用8模块架构（M1-M8）：SipEndpoint（单例生命周期）、SipAccount（注册管理）、SipCall（呼叫控制）、SipSupplementary（补充业务）、SipDtmf（DTMF三模式）、SipMedia（媒体引擎）、SipEventBridge（事件桥接）、SipUaRegistry（UA容器）。
- 保留SipUdpClient（纯Python UDP SIP）作为降级回退路径，仅支持5个基础动作。

---

## 4. Web网管平台

### 4.1 功能模块
  - 仪表盘: 总览统计、通过率趋势、设备状态、实时告警
  - 用例管理: 用例列表、编辑、导入、标签分组、优先级
  - 执行中心: 快速/批量执行、定时任务、实时监控、进度追踪
  - 报告中心: 执行报告、历史对比、失败分析、导出PDF、信令详情
  - 设备管理: 测试床配置、IPPBX/配合局配置、DUT注册、健康检查
  - 信令监控: 实时信令流、回放、协议解析、告警、导出PCAP
  - 系统设置: 用户/权限管理、通知、备份恢复、系统日志

### 4.2 页面原型概要
  - 仪表盘: 展示总用例、今日执行、通过率趋势图及最近执行列表。
  - 实时执行监控: 总进度条、功能域进度、实时日志输出、SIP事件流实时推送。
  - 测试用例管理: 支持多条件筛选、批量执行、状态及耗时展示。
  - 信令跟踪实时监控: SIP侧与SS7信令侧消息对照展示，及消息详细字段解析。

### 4.3 Web前端技术选型
  框架: Vue 3 + TypeScript
  构建: Vite
  UI库: Naive UI
  状态: Pinia
  路由: Vue Router
  HTTP: Axios
  WS: 原生 WebSocket (封装为 composables)
  图表: ECharts
  代码编辑: Monaco Editor

---

## 5. SIP终端引擎 (Linux PJSIP 2.17)

### 5.1 SIP管理进程
  - 核心类 SipManager 作为独立服务进程运行，通过SipUaRegistry管理所有PJSIP UA实例的生命周期。
  - 架构: FastAPI ──Unix Socket(JSON-line)──► SipManager ──► SipUaRegistry ──► SipUserAgent × N
  - 支持的IPC命令: create_ua, destroy_ua, create_ua_batch, destroy_ua_batch, make_call, hangup, answer, send_dtmf, hold, unhold, transfer, register_forward, cancel_forward, enable/disable call_waiting, enable/disable dnd, start_three_party, start_conference, leave_conference, get_signal_events, list_uas, ping
  - 安全机制: registrar/target白名单验证、命令队列高水位保护（5000）、连接限流（100客户端）、空闲超时（30s）
  - 事件桥接: SipEventBridge将PJSIP回调推送到本地订阅者和Redis PubSub

### 5.2 FastAPI与SIP进程通信
  - SipClient 类存在于FastAPI进程中，通过 asyncio.open_unix_connection 与 SipManager 通信。
  - SipClientPool 提供连接池（轮询调度、健康检查、自动重连）。
  - 协议: JSON-line，request_id多路复用，30s超时，指数退避重连。

### 5.3 SIP双模式
  - PJSIP模式（主路径）: 通过SipManager → SipUserAgent → pjsua2实现完整SIP功能。
  - UDP探针模式（降级回退）: SipUdpClient纯Python实现，零外部依赖，仅支持register/call/hangup/answer/unregister。
  - SipTerminalPlugin自动选择模式：优先SipClient，SipClient不可用时回退到SipUdpClient。

---

(注：为保证精简与可读性，部分冗长代码及已失效的排版符已在此概要文档中做结构化提炼，详细代码实现将在《详细设计文档》中展开。)
"""
