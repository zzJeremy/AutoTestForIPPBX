---
last_updated: 2026-12-05
version: v2.1
---

# IPPBX 自动化测试平台 — 用户手册

> 本手册面向测试工程师、系统管理员与二次开发者，介绍平台的功能、操作流程与常见问题排查。

---

## 1. 概述

IPPBX 自动化测试平台是一套面向 IPPBX（基于 SIP 协议的 IP 语音交换机）的自动化回归测试系统，覆盖以下能力域：

- SIP 信令测试（注册 / 呼叫 / DTMF / 补充业务 / 媒体）
- 中继对接测试（SIP 中继 / E1 中继）
- IVR 自动总机检测（F701-F704）
- 安全配置核查（F601-F604）
- CDR 话单校验
- SSH / Web 网管自动化
- 抓包与信令追踪
- 批量并发压测（SIPp）

### 1.1 技术栈

| 层 | 技术 |
|----|------|
| 后端 | Python 3.12 + FastAPI + SQLAlchemy 2.0（async） |
| 前端 | Vue 3 + TypeScript + Vite + Naive UI + ECharts + Vue Flow（流程图） |
| 任务队列 | Celery + Redis |
| SIP 协议栈 | PJSIP 2.17（pjsua2 SWIG 绑定），通过 Unix Socket IPC 通信 |
| 数据库 | PostgreSQL（asyncpg）+ IPPBX MySQL（CDR 话单采集，aiomysql） |
| Web 自动化 | Playwright（无头 Chromium） |

### 1.2 页面地图（16 条路由 / 19 个视图组件）

| 路由 | 页面 | 用途 |
|------|------|------|
| `/` | 仪表盘 | 概览与趋势 |
| `/cases` | 用例管理 | 列表、导入导出、批量执行 |
| `/cases/:id` | 用例详情 | 32 字段、步骤、验证点、派生入口 |
| `/cases/:id/flow` | 流程图编辑 | flow-v1 三视图编辑 |
| `/scenario-matrix` | 场景矩阵 | 路径×流程×观察点覆盖 |
| `/plans`、`/plans/:planId` | 测试方案 | 用例包/回归方案与执行 |
| `/execution` | 执行监控 | 实时进度、批次、重试 |
| `/reports` | 报告中心 | 统计、明细、导出 |
| `/devices` | 设备管理 | 设备、凭据、健康/能力检查 |
| `/signaling` | 信令监控 | 抓包与信令回放 |
| `/logs` | 系统日志 | 平台日志查看 |
| `/pbx-logs` | PBX 设备日志 | 日志会话/事件/结论（只读） |
| `/pbx-log-switch` | PBX 日志开关 | 按板位热更新 `[Logger]` |
| `/settings` | 系统设置 | 全局/SIP/插件状态 |
| `/login` | 登录 | 认证 |

### 1.3 架构概览

```
浏览器 ──HTTP/WSS──► Nginx ──► FastAPI :8003 ──Unix Socket──► SipManager (systemd)
                                    │                              │
                                    ├── Celery Worker (Redis)      └── SipUserAgent × N (pjsua2)
                                    ├── WebSocket (实时推送)              ├── SipAccount (注册)
                                    └── PostgreSQL + Redis               ├── SipCall (呼叫控制)
                                                                         ├── SipDtmf (DTMF 三模式)
                                                                         ├── SipSupplementary (补充业务)
                                                                         └── SipEventBridge (事件桥接)
```

后端默认监听 **8003** 端口（与 systemd / nginx upstream 保持一致）。

---

## 2. 安装部署

### 2.1 环境要求

- Linux（推荐 CentOS 7+ / Ubuntu 20.04+）
- Python 3.12+
- Node.js 18+（前端构建）
- PostgreSQL 14+
- Redis 6+
- PJSIP 2.17（pjsua2 SWIG 绑定，需手动编译）

### 2.2 安装步骤

```bash
# 1. 克隆代码
git clone <repo-url> /opt/AutoTestForIPPBX
cd /opt/AutoTestForIPPBX

# 2. 创建虚拟环境并安装依赖
python3.12 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

# 3. 编译 PJSIP 2.17（pjsua2 SWIG 绑定）
bash scripts/build_pjsua2.sh

# 4. 配置环境变量
cp .env.example .env
# 编辑 .env 填入数据库、Redis、IPPBX 等连接信息

# 5. 数据库迁移
alembic upgrade head

# 6. 构建前端
cd web && npm install && npm run build && cd ..

# 7. 安装 Playwright 浏览器
python -m playwright install chromium
```

### 2.3 systemd 服务部署

```bash
# 复制服务文件
sudo cp scripts/systemd/*.service /etc/systemd/system/

# 创建运行用户
sudo useradd -r -s /sbin/nologin ippbx

# 复制环境文件
sudo cp .env /etc/sysconfig/ippbx-test

# 启动服务（按依赖顺序）
sudo systemctl daemon-reload
sudo systemctl enable --now postgresql redis
sudo systemctl enable --now ippbx-test-sip
sudo systemctl enable --now ippbx-test-api
sudo systemctl enable --now ippbx-test-worker
sudo systemctl enable --now ippbx-test-scheduler

# 配置 nginx
sudo cp scripts/nginx.conf /etc/nginx/sites-available/ippbx-test
sudo ln -sf /etc/nginx/sites-available/ippbx-test /etc/nginx/sites-enabled/
sudo systemctl reload nginx
```

### 2.4 Docker 部署（可选）

```bash
docker compose up -d
```

详见 `docker-compose.yaml`。

---

## 3. 快速开始

### 3.1 启动开发环境

```bash
# 终端 1：启动 SIP 管理器
source venv/bin/activate
python -m app.protocol.sip.sip_manager

# 终端 2：启动后端 API
uvicorn app.main:app --reload --port 8003

# 终端 3：启动 Celery Worker
celery -A app.workers.celery_app worker --concurrency=4 -l info

# 终端 4：启动前端开发服务器
cd web && npm run dev
```

### 3.2 访问平台

- 前端界面：`http://<服务器IP>` （nginx 代理）或 `http://<服务器IP>:5173`（Vite 开发模式）
- API 文档：`http://<服务器IP>:8003/docs`
- 健康检查：`http://<服务器IP>:8003/health`

### 3.3 首次使用流程

1. **添加被测设备**：进入"设备管理"页面，添加被测 IPPBX 设备（IP、SIP 域、Web 网管地址、SSH 凭证）。支持配置多台设备（如 3U 与 6U 各一台）用于对呼对测
2. **导入用例**：进入"测试用例"页面，通过 Excel 模板导入或手动创建测试用例
3. **绑定设备（可选）**：在用例上绑定主叫/被叫设备——被叫设备选择另一台设备即为跨机对呼；不绑定时使用执行时的默认设备
4. **执行测试**：选择用例，点击"执行"，进入"执行监控"页面查看实时进度
5. **查看报告**：执行完成后，进入"报告中心"查看统计与明细

### 3.4 常见任务快速路径

| 我要做什么 | 操作路径 |
|-----------|----------|
| 跑一条/一批用例 | 用例管理 → 勾选用例 → 执行 → 执行监控 → 报告中心 |
| 建回归方案 | 测试方案 `/plans` → 新建方案（静态用例包 + 动态筛选）→ 预览 → 执行 |
| 改用例流程图 | 用例详情 `/cases/:id` → 流程图编辑 `/cases/:id/flow` → 保存草稿 → 评审/审批激活 |
| 给 flow 补断言 | 用例工作台 `/workbench` → 选 REVIEW flow → 批量派生断言 → 机器检查 → 审批（2026-12-05 已上线） |
| 评估覆盖缺口 | 场景矩阵 `/scenario-matrix` → 上传用例 JSON → 看已映射/缺失单元格 |
| 查 PBX 设备日志 | `/pbx-logs` 按执行 ID/用例编号查询 → 抽屉看事件/结论/证据下载 |
| 临时打开 PBX 日志 | `/pbx-log-switch` → 选板位 → 设档位（默认 dry-run）→ 预约 lease + 勾选确认落盘 → 执行 |
| 准备被测设备 | 设备管理 `/devices` → 添加设备 → 健康检查 / 查数据库 / 查 SSH |

---

## 4. 功能说明

> R-01 运维说明：SipManager 默认开启内存软阈值观测与空闲受控回收（`IPPBX_PJSUA2_MAX_KEEPALIVE`/`MAX_RSS_MB`/`RECYCLE_AFTER_CALLS`/`IDLE_RECYCLE_SECONDS`/`RECYCLE_CHECK_SECONDS`）；仅完全空闲时 `stop()` 排空并以 0 退出由 systemd 拉起，绝不淘汰单个 pjsua2 代理；回退设置 `IPPBX_PJSUA2_RECYCLE_ENABLED=false` 并重启 `ippbx-test-sip`。真机检查使用 `scripts/r01_keepalive_check.py` / `scripts/r01_soak_window.py`，两者均支持 `--dry-run`，真机运行需先持有 `atip lease`。

> 权限提示：开启鉴权（`IPPBX_AUTH_ENABLED=true`）后，业务写操作（执行触发/停止/暂停/恢复/重试/删除、设备变更、方案/用例/流程图写入、批量批准、导入、邮件发送等）要求 **admin** 角色；Operator 仅可读/预览/干跑（只读 POST 白名单）。鉴权关闭时保持开发/测试兼容。

### 4.1 测试用例管理

- **用例列表**：支持按用例编号、名称、模块、优先级、状态筛选与分页
- **用例详情**：32 字段分组展示（基础信息、设备配置、步骤、验证点、期望结果）
- **Excel 导入/导出**：支持 `.xlsx` 批量导入导出，模板见 `testcase_template/`
- **步骤解析**：自然语言步骤自动解析为可执行动作（StepParser）

### 4.2 测试执行

- **单用例执行**：从用例列表直接触发；未绑定设备的用例使用默认执行设备
- **批量执行**：选择多个用例组成批次，由 Celery Worker 异步并发执行；用例级设备绑定的用例按各自绑定设备执行（同批次可混跑不同设备组合）
- **断点续跑**：失败用例可单独重试；执行监控详情页提供「重试失败项（N）」一键仅重试原批次中最新结果为失败/错误/超时的用例（`POST /api/test/retry/{batch_id}?only_failed=true`），未传参数仍为整批重试
- **超时控制**：每个用例可配置 `timeout_sec`，超时自动标记失败
- **重试机制**：支持 `retry_count` 自动重试
- **号码自愈**：执行前校验本局号码的号码状态和 SIP 注册账号；缺失/停用号码按同接口类型、同长度从大到小替换，并在执行备注中记录原号码。无可用替换号码的用例跳过并写明原因
- **从设备填充号码**：勾选用例 → "从设备填充号码"，按目标被测设备 `ippbx` 库自动填入可注册主叫/被叫号码；中继/路由类用例被叫自动使用出局字冠（`route_list.dial_rule`）。换测另一台设备时对勾选用例重新填充（或编辑用例重选设备），无需手工修改用例号码
- **设备配置验证**：用例验证方式新增"设备配置"——自动校验主/被叫号码在设备侧已开通生效（`num_list`+账号）；verify_points 支持 `num_business(号码,业务ID[,期望值])` 机器判据（网管开通业务后验证落库生效）

### 4.3 执行监控

- **实时进度**：WebSocket 推送当前步骤、进度百分比、已通过/失败数（按用例级计数，不把步骤结果重复计数）；高频事件在 400ms 窗口内合并刷新，WebSocket 已连接时 HTTP 轮询降为 5s 兜底（页面隐藏时跳过）
- **批次列表**：展示最近执行批次及状态
- **步骤明细**：结果自动翻页拉全量（不再只显示前 20 条）；支持按状态（含「证据不足」）、用例编号、用例名称、模块筛选；状态接口返回当前活动用例 `current_case`
- **失败项重试**：详情页「重试失败项（N）」一键仅重试失败/错误/超时用例；「重新执行」整批重跑；结果行支持单用例重试
- **信令追踪**：实时显示 SIP 信令交互序列

### 4.4 报告中心

- **趋势统计**：按天/周/月展示通过率趋势
- **域分布**：按测试域统计通过/失败
- **历史记录**：执行历史列表，支持导出
- **PDF 导出**：生成 PDF 测试报告（weasyprint）

### 4.5 设备管理

- **设备列表**：管理多台被测 IPPBX 设备（ippbx/配合局/话机/E1 网关等类型）
- **健康检查**：ICMP ping + SIP OPTIONS + HTTP 探测
- **设备配置**：SIP 域、Web 网管 URL、SSH 主控凭证（`ssh_user/ssh_port/ssh_password`，检查配置生效）、设备 MySQL 凭证（`db_user/db_port/db_password`，生效判据与号码采集）；密码服务端加密存储、不回显
- **能力检查（卡片按钮）**：
  - **查数据库**：直连设备 `ippbx` 库，返回 `num_list`/`route_list`/`num_business` 行数与延迟
  - **查 SSH**：SSH 到主控执行只读探活命令（默认 `echo ok`，可自定义只读命令）
- **配置生效判据**：`POST /api/device/db/verify-business/{id}`，body `{number, business_id|forward_type, expected_enable, expected_value}`——查 `num_business` 实际开通状态与期望比对（15=无条件前转/16=无应答前转/17=遇忙前转），用于 WEB 网管修改后验证是否落库生效
- **号码/字冠采集**：`GET /api/device/db/numbers/{id}?fxs=&length=`（可注册号码）、`GET /api/device/db/prefixes/{id}`（出局字冠，`route_list.dial_rule`）
- **多设备对呼对测**：用例级绑定主叫/被叫设备（`caller_device_id`/`callee_device_id`）。被叫 UA 注册到对端设备、主叫 INVITE 经主叫设备出局路由送至对端；被叫设备为空或等于主叫设备即本机对呼（历史行为）
- **执行约束**：执行不再回退全局默认设备；未配置设备、或多台设备且未指定/未绑定时明确拒绝执行（不静默猜测）

### 4.6 信令追踪

- **实时抓包**：tcpdump + tshark 抓取 SIP/RTP 报文
- **信令回放**：按时间线展示 SIP 消息序列
- **过滤查询**：按 call-id、UA、方法过滤

### 4.7 系统设置

- **全局配置**：SIP registrar、并发数、超时等
- **SIP 配置**：测试平台自身的 SIP 终端配置（测试 UA 注册地址、测试号段、兜底密码），不是被测设备的注册配置；多设备时注册地址以用例绑定设备的 SIP 端口为准，此处仅作兜底
- **IPPBX 设备（旧版全局兜底）**：单台设备的 Web 网管兜底凭据，供旧场景脚本使用；多被测设备请在「设备管理」配置（含 SSH/数据库凭据），用例执行的默认执行设备列表同样来自设备管理
- **插件状态**：查看已注册插件及支持的动作

### 4.8 测试方案（/plans）

测试方案把用例组织成可复用的回归包，适合"按模块/优先级定期回归"。

- **列表页**：新建方案、按名称/编号/状态筛选。
- **新建方案**：填写方案名称、测试目标、执行设备；选择静态用例包，或设置动态筛选（模块、优先级、关键字）。动态筛选与静态包在预览/执行时**合并解析**；全部留空则只含静态包。
- **方案详情**：查看静态/动态合并结果、模块/优先级分布、告警与静态用例明细。
- **预览干跑**：只解析、不投递执行，用于确认选例范围。
- **执行**：可覆盖方案绑定设备；执行后跳转执行监控。支持对单条用例做校验执行。
- **注意**：动态筛选不修改用例本身；执行前的设备选择与用例级绑定共同决定实际执行设备。

### 4.9 流程图编辑（/cases/:id/flow）

flow-v1 用图形化流程描述测试步骤与断言，替代纯文本步骤。

- **入口**：用例详情 → "流程图编辑"；也可从场景模板"派生为 flow-v1"。
- **三视图**：图视图、列表视图、自然语言视图同级编辑、即时同步；保存时以服务端编译结果为准。
- **节点**：动作节点 + 断言节点。断言节点是激活的硬条件——**无断言不能从 REVIEW 进入 ACTIVE**。
- **派生**：case-spec-v2 用例可"派生为 flow-v1"，继承原有断言与证据 required/optional；派生后脱离模板、进入评审中，原只读图变为可编辑。
- **保存/回滚**：保存生成 flow-v1 草稿；支持保存点回滚。保存冲突会提示，需刷新后重做。
- **工作台搜索/分页**：用例工作台各桶支持关键词搜索（用例 ID/名称/验证方式/格式/说明）与服务端分页，显示“命中 N / 共 M”，大桶不再只显示前 50 条。
- **导入/导出**：支持文本/JSON 导入导出；导出→导入→导出应保持 `ir_digest` 不变，纯文本导入不覆盖已有 flow。
- **干跑预览**：不触碰设备的编译/校验预览，先看错误与告警。
- **现状**：61 条 flow 已全部有断言；4 条已激活、49 条待批量批准、8 条仍阻断（见 4.10）。

### 4.10 用例工作台（/workbench）

> **状态**：2026-12-05 已上线。

用于批量治理 REVIEW 用例，把"图形化投入"转成可执行用例：

1. 选择 REVIEW 状态的 flow-v1 用例（可按模块/缺口筛选）。
2. **批量派生断言**：从 `verify_method` + `expected_result` 生成 assertion 候选。
3. **机器检查**：运行 C8（有无断言）、C11（变量是否定义）等阻断项，列出缺口。
4. **人工确认**：候选断言需人工核对，不自动激活。
5. **审批激活**：通过检查后审批，用例从 REVIEW → ACTIVE。

注意：工作台只做"候选 + 审核"，不替代真机执行；激活后仍需按测试方案/批次实跑取证。

### 4.11 场景矩阵（/scenario-matrix）

场景矩阵按"呼叫路径 × 呼叫流程 × 观察点 + 信令 + 路由"组织覆盖视图。

- **刷新矩阵**：读取 `matrix.yaml` 固定场景目录。
- **覆盖分析**：上传用例 JSON（数组或含 `cases` 数组），统计已映射用例、呼叫单元格覆盖、信令/路由场景覆盖、需拆分用例，并列出缺失项。
- **单条用例映射**：查看某条用例映射到的场景族、路径、流程、信令、路由与原因。
- **注意**：矩阵主要用于**选例与覆盖评估**，不参与逐步骤执行；实际执行仍走 executor/flow。

### 4.12 PBX 设备日志（/pbx-logs、/pbx-log-switch）

**/pbx-logs（只读）**

- 按执行 ID、用例编号、状态筛选日志会话。
- 会话抽屉展示：状态、来源、事件数、结论数、板位、起止时间、证据下载。
- 事件检索：关键字/号码/UUID、`call_key`、`call_id`、UUID、Line/PcmTs、CIC、场景规则、自定义正则。
- 依赖设备侧 relay/ES；平台只读消费，不伪造日志。

**/pbx-log-switch（写操作，需预约）**

- 输入设备 ID 加载板位，按板位热更新 `[Logger]`。
- 可设档位（profile）、`disp`、`addr`、`port`、`file`。
- **默认 dry-run**；必须持有设备 lease 并勾选"确认落盘"才真正写入。
- 接口板默认经主控 relay 回传测试平台；`addr` 留空为自动。

---

## 5. SIP 测试能力

### 5.1 基本呼叫（F001-F011）

| 功能码 | 描述 | 实现状态 |
|--------|------|----------|
| F001 | 主叫摘机拨号 | ✅ |
| F002 | 被叫应答 | ✅ |
| F003 | 主叫挂机 | ✅ |
| F004 | 被叫挂机 | ✅ |
| F005 | 呼叫超时不应答 | ✅ |
| F006 | 呼叫空号 | ✅ |
| F007 | 呼叫忙线 | ✅ |

### 5.2 补充业务（F201-F218）

| 功能码 | 描述 | DTMF 码 |
|--------|------|---------|
| F201 | 无条件前转 | `*57*DN#` |
| F202 | 无应答前转 | `*41*DN#` |
| F203 | 遇忙前转 | `*40*DN#` |
| F204 | 呼叫等待 | `*58#` / `#58#` |
| F205 | 三方通话 | DTMF `3` |
| F206 | 免打扰 | `*56#` / `#56#` |
| F210 | 闹钟服务 | `*55*HHMM#` |
| F211 | 遇忙回叫 | `*59#` |
| F217 | 指定代接 | `*11*DN#` |
| F218 | 同组代接 | `*11#` |

### 5.3 DTMF 三模式（F014-F016）

| 模式 | 实现 | 说明 |
|------|------|------|
| RFC2833 | ✅ | 默认模式，通过 RTP 负载传输 |
| SIP INFO | ✅ | 通过 SIP INFO 消息传输 |
| INBAND | ✅ | 音频带内；已实现，实际可用性取决于媒体路径/设备支持 |

### 5.4 IVR 自动总机测试（F701-F704）

通过 `IvrPlugin` 插件实现：

| 功能码 | 描述 | 动作 |
|--------|------|------|
| F701 | 欢迎语检测 | `check_welcome` |
| F702 | DTMF 路由检测 | `check_dtmf_routing` |
| F703 | 超时处理检测 | `check_timeout` |
| F704 | 无效按键检测 | `check_invalid_key` |

### 5.5 安全配置核查（F601-F604）

通过 `SecurityAuditPlugin` 插件实现：

| 功能码 | 描述 | 动作 |
|--------|------|------|
| F601 | 弱密码检测 | `check_weak_password` |
| F602 | SIP 鉴权检测 | `check_sip_auth` |
| F603 | 端口暴露检测 | `check_port_exposure` |
| F604 | 管理员凭据检测 | `check_admin_credentials` |

### 5.6 系统工具（F901-F902）

通过 `SshPlugin` 插件实现：

| 功能码 | 描述 | 动作 |
|--------|------|------|
| F901 | NTP 同步检测 | `check_ntp` |
| F902 | 网络连通检测 | `check_ping` |

### 5.7 中继与传真能力边界

- **SIP 中继**：`SipTrunkPlugin` 为纯内存模拟，不能作为真实 SIP 中继证据；真实中继测试请用 SipTerminal 拨字冠走设备路由。
- **数字中继（E1/SS7/PRI/R2/FXO）**：平台不仿真信令；`E1TrunkPlugin` 只做告警注入/链路状态。真实数字信令需外部 PEERGW 矩阵验证。
- **T.38 传真**：平台只完成 SDP 协商；非空传真数据未实现（`app/protocol/sip/sip_media.py:618-641`），不能宣称端到端传真通过。

---

## 6. 插件系统

平台采用插件化架构，所有测试能力通过插件提供。

### 6.1 内置插件

| 插件 | 职责 | 域 |
|------|------|-----|
| SipTerminalPlugin | SIP 终端管理 | basic_call / supplementary / trunk |
| WebPagePlugin | Web 网管自动化 | device_mgmt |
| SshPlugin | SSH 远程命令 | alarm / system_tools |
| SipTrunkPlugin | SIP 中继模拟 | trunk |
| E1TrunkPlugin | E1 中继告警 | alarm |
| SignalingTracePlugin | 抓包与信令解析 | signaling |
| SippPlugin | SIPp 压测 | stress |
| IvrPlugin | IVR 自动总机检测 | ivr |
| SecurityAuditPlugin | 安全配置核查 | security_audit |
| RoutingPlugin | 路由/信令网关配置 | routing |

### 6.2 自定义插件开发

继承 `BasePlugin` 并实现抽象属性/方法：

```python
from app.capabilities.base_plugin import BasePlugin

class MyPlugin(BasePlugin):
    @property
    def name(self) -> str:
        return "MyPlugin"

    @property
    def description(self) -> str:
        return "自定义插件"

    @property
    def supported_domains(self) -> list[str]:
        return ["my_domain"]

    @property
    def supported_actions(self) -> list[str]:
        return ["my_action"]

    async def setup(self, **kwargs):
        pass

    async def teardown(self):
        pass

    async def execute(self, action: str, **kwargs):
        if action == "my_action":
            return {"status": "ok"}
        raise ValueError(f"Unsupported action: {action}")
```

插件放入 `app/capabilities/` 目录，文件名以 `_plugin.py` 结尾，注册表会自动发现。

---

## 7. 测试用例编写

### 7.1 步骤语法

测试用例的 `test_steps` 字段使用编号文本格式，由 StepParser 解析为可执行步骤：

```
1. 主叫 1001 注册到 198.51.100.14
2. 被叫 1002 注册到 198.51.100.14
3. 1001 呼叫 1002
4. 1002 应答
5. 等待 3 秒
6. 1001 挂机
```

### 7.2 验证点

`verify_points` 字段列出验证方法：

- `SIP信令`：校验 SIP 信令序列完整性
- `CDR`：校验话单字段
- `RTP`：校验媒体统计
- `SSH`：校验远程命令输出
- `Web`：校验页面状态
- `告警`：校验告警状态

### 7.3 异常分支

支持异常场景步骤：

```
1. 主叫 1001 注册到 198.51.100.14
2. 1001 呼叫 9999（空号）
3. 期望超时
```

异常动作关键字：`expect_timeout`、`expect_4xx`、`expect_busy`、`expect_status`。

---

## 8. 常见问题

### Q1：测试执行报 "SipManager not available"

**原因**：SipManager 服务未启动或 Unix Socket 不可达。

**解决**：
```bash
sudo systemctl status ippbx-test-sip
# 确认 socket 存在
ls -la /tmp/ippbx-sip.sock
```

### Q2：SIP 注册失败

**原因**：IPPBX 设备不可达，或分机号/密码错误。

**解决**：
- 检查设备管理中的 IP 和 SIP 域配置
- 确认分机已在 IPPBX 上创建
- 查看 SipManager 日志：`journalctl -u ippbx-test-sip -f`

### Q3：前端页面空白

**原因**：前端未构建或 nginx 配置错误。

**解决**：
```bash
cd web && npm run build
sudo nginx -t && sudo systemctl reload nginx
```

### Q4：执行监控无实时进度

**原因**：WebSocket 连接失败。

**解决**：
- 确认 nginx 已配置 WS 透传（`/ws/` location）
- 检查浏览器控制台 WS 连接错误

### Q5：报告中心数据为空

**原因**：无执行记录或数据库查询失败。

**解决**：
- 确认有已完成的执行批次
- 检查 PostgreSQL 连接配置

---

## 9. API 参考

完整 API 文档访问 `http://<服务器IP>:8003/docs`（Swagger UI）。

主要端点：

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/case/list` | GET | 用例列表 |
| `/api/case/create` | POST | 创建用例 |
| `/api/case/detail/{case_id}` | GET | 用例详情 |
| `/api/case/update/{case_id}` | PUT | 更新用例 |
| `/api/case/{case_id}/flow` | GET/PUT | 读取/保存 flow-v1 |
| `/api/case/{case_id}/flow/derive` | POST | 从场景模板派生 flow-v1 |
| `/api/case/{case_id}/flow/derive-assertions` | POST | 派生断言候选（批次 4） |
| `/api/case/{case_id}/flow/preview` | POST | 干跑预览 |
| `/api/case/{case_id}/flow/review` | POST | 评审/审批 |
| `/api/case/authoring/summary` | GET | 工作台概览（批次 5） |
| `/api/case/authoring/machine-check` | POST | 机器检查（批次 5） |
| `/api/case/authoring/approve` | POST | 批量审批（批次 5） |
| `/api/plan/create`、`/api/plan/list` | POST/GET | 测试方案创建/列表 |
| `/api/plan/preview`、`/api/plan/run` | POST | 方案解析预览/执行 |
| `/api/test/run` | POST | 触发执行 |
| `/api/test/list` | GET | 执行列表 |
| `/api/test/detail/{execution_id}` | GET | 执行详情 |
| `/api/test/retry/{batch_id}` | POST | 重试：默认整批；`test_case_id=` 单用例；`only_failed=true` 仅失败/错误/超时用例 |
| `/metrics` | GET | Prometheus 文本指标（HTTP 请求计数/耗时/进程信息；`IPPBX_METRICS_ENABLED`/`IPPBX_METRICS_PUBLIC` 可配） |
| OTLP 导出 | — | 可选 HTTP JSON 或 gRPC：`IPPBX_OTLP_PROTOCOL=http\|grpc`、`IPPBX_OTLP_TRACES_ENDPOINT`/`IPPBX_OTLP_METRICS_ENDPOINT`/`IPPBX_OTLP_LOGS_ENDPOINT` 或 `IPPBX_OTLP_GRPC_ENDPOINT`（默认 4317） |
| `/api/evidence/{evidence_id}/content` | GET | 读取判据证据原始内容（校验 sha256；缺失 404/损坏 409/存储不可用 503） |
| `/api/evidence/{evidence_id}/url` | GET | S3 证据预签名下载 URL（本地/内联证据返回 409） |
| `/api/evidence/upload` | POST | 流式上传证据原始内容（`execution_id/test_case_id/assertion_id/assertion_type/status` 等查询参数；上限 `IPPBX_EVIDENCE_MAX_UPLOAD_BYTES`） |
| `/api/evidence/assets/{execution_id}`、`/api/evidence/assets/{asset_id}/content` | GET | 查询执行证据资产（截图/PCAP/PBX归档/SIPp日志）元数据与读取内容（流式+sha256 校验） |
| `/api/auth/logout` | POST | 吊销当前 Bearer token 直至过期（别名 `/api/auth/revoke`；鉴权关闭时 no-op） |
| `/api/device/list`、`/api/device/create` | GET/POST | 设备列表/创建 |
| `/api/device/health/{device_id}` | GET | 设备健康检查（以实际路由为准） |
| `/api/report/...` | GET | 报告概览/历史/详情 |
| `/api/pbx-log/sessions` | GET | PBX 日志会话 |
| `/api/pbx-log/boards/{device_id}` | GET | PBX 日志板位 |
| `/ws/execution/{id}` | WS | 执行实时进度 |

> 完整、实时的路径以 `http://<服务器IP>:8003/openapi.json` 或 `/docs` 为准（运行态 103 条 path）。

---

## 10. 运维命令

```bash
# 查看服务状态
sudo systemctl status ippbx-test-{api,sip,worker,scheduler}

# 查看日志
sudo journalctl -u ippbx-test-api -f --since "10 min ago"

# 重启服务
sudo systemctl restart ippbx-test-api

# 运行测试
source venv/bin/activate
pytest tests/ -xvs

# 运行前端 E2E 测试
cd web && npx playwright test

# 数据库备份
pg_dump -U ippbx ippbx_test > backup_$(date +%Y%m%d).sql
```

---

## 11. 相关文档

- [需求文档](../需求文档.md)
- [概要设计](design/概要设计文档_GLM5.2_20260624.md)
- [详细设计](design/详细设计文档_GLM5.2_20260624.md)
- [架构决策记录](adr/)
- [开发计划](dev_plan.md)
- [项目状态](project_status.md)
- [缺陷跟踪](bug_tracker.md)
- [缺陷历史归档](bug_tracker_archive.md)
- [2026-12-04 全项目评审](reports/2026-12-04-project-review.md)
- [综合审核报告](design/comprehensive-audit-2026-07-22.md)
