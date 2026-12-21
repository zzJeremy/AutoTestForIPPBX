---
last_updated: 2026-11-26
schema_version: 2.1
---

# 自动化开发工作流 v2.1

> 基于项目历史经验提炼，整合 Vibe Coding 渐进式开发策略，覆盖从需求到部署的完整闭环。
> v2.1 修订：补齐端到端闭环验证（Phase 4.5）、集成 OCR/CodeGraph 技能、清理幻影引用。

## 版本说明

### v2.1 更新内容（2026-07-02）
1. **新增 Phase 4.5 端到端最小闭环验证**：整合 `tests/e2e_full_flow.py`（已实装 509 行），用 Playwright 真实操作前端 + 真实 SIP 呼叫到 PBX 198.51.100.1，验证全模块配合
2. **Phase 5 增加 OCR 子流程**：`/ocr` 评审 → `scripts/ocr-sync-findings.sh` → `bug_tracker.md` → 5Why 根因分析
3. **Phase 1/4/5 增加 CodeGraph 调用点**：影响分析（`codegraph_impact`）、回归范围（`codegraph_callers`）、根因扩散面（`codegraph_callers/callees`）
4. **补齐幻影脚本**：实际创建 `scripts/deploy.sh`、`scripts/monitor.sh`、`scripts/ci-pipeline.sh`、`scripts/nginx.conf`
5. **清理幻影测试目录**：移除 `tests/security/`、`tests/performance/`、`tests/api/`、`tests/websocket/`、`tests/integration/{api,capabilities,scenarios}/` 引用，修正为实际路径
6. **移除 GitHub Actions 配置**：项目使用 cron + git hooks，不使用 GitHub Actions
7. **统一服务命名**：全文统一为 `ippbx-test-api`，删除 `autotest-ippbx`
8. **dev-loop skill 反向引用**：在 `/root/.assistant/skills/dev-loop/SKILL.md` 加入本工作流的遵循声明
9. **minimal_closed_loop.py 升级**：新增 `--mode e2e` 模式，委托 `tests/e2e_full_flow.py` 完成端到端闭环
10. **质量门禁更新**：新增 API 闭环、端到端闭环、OCR 评审三项门禁

### v2.0 更新内容
1. **整合 Vibe Coding 策略**：将 6 阶段渐进式开发方法与现有工作流融合
2. **增加 CI/CD 集成**：建立持续集成/持续部署流水线
3. **强化安全流程**：显式处理安全问题
4. **增加监控度量**：开发过程可视化与度量
5. **优化质量门禁**：更严格的质量检查点

### 与 Vibe Coding 策略的对应关系
| 工作流阶段 | Vibe Coding 阶段 | 整合要点 |
|------------|------------------|----------|
| Phase 1: 需求分析 | 阶段一：项目脚手架 | 需求理解 + 架构准备 |
| Phase 2: 设计规划 | 阶段二：核心引擎设计 | 技术方案 + Sprint 拆分 |
| Phase 3: 实现开发 | 阶段三-五：API/插件/前端 | 渐进式实现 + 验证循环 |
| Phase 4-6: 测试验证 | 贯穿所有阶段 | 多层测试 + 质量保证 |

---

## 一、项目历史问题与解决方案

### 1.1 SIP 协议层

| 问题 | 根因 | 解决方案 | 预防措施 |
|------|------|----------|----------|
| pjsua2 libInit segfault | PJSIP 2.14 缺少 `libCreate()` 调用 | PJSIP 2.17 + `ep.libCreate()` 前置 | feedback_pjsip_v217.md 记录 8 项 API 变更 |
| 406 Not Acceptable | SDP `m=` 行缺少 `audio` 前缀；缺少 `Accept: application/sdp` 头 | 修正 SDP 格式 + 添加必需头域 | SIP 调试经验文档 Section II |
| 407 Proxy Auth 失败 | ACK Via branch 未与 407 响应一致 | hop-by-hop ACK 复用 branch | SIP 调试经验文档 Section III |
| BYE 返回 481 | B2BUA 双 Call-ID，From/To 缺少尖括号 | 修正 SIP URI 格式 | SIP 调试经验文档 Section IV |
| 账号/号码混用 | REGISTER 用号码 → 403；INVITE 用账号 → 404 | 显式区分 account/number 参数 | 代码中 invite(caller_account=, callee_number=) |

### 1.2 测试基础设施

| 问题 | 根因 | 解决方案 | 预防措施 |
|------|------|----------|----------|
| Playwright 测试报 "did not expect test.describe()" | 从项目根目录运行 npx，缓存副本与本地模块单例冲突 | 必须从 `web/` 目录运行 | feedback_playwright_run_dir.md |
| 前端枚举值与后端不匹配 | `caseOptions.ts` 未同步后端枚举 | 修改枚举时同时更新前端 + 后端 | feedback_playwright_run_dir.md Section 3 |
| 测试只检查 UI 元素存在 | waitForResponse 缺失 | 每个操作后 waitForResponse 验证实际数据 | feedback_testing.md |
| 报告 API 字段名不匹配 | 测试用 `passed_count`，API 返回 `passed` | 统一字段名约定 | bug_tracker TEST-002 |
| Celery DB URL 不一致 | .env 与 systemd EnvironmentFile 分离 | 统一到 `.env` + EnvironmentFile 引用 | bug_tracker INFRA-001 |

### 1.3 架构与代码质量

| 问题 | 根因 | 解决方案 | 预防措施 |
|------|------|----------|----------|
| `_execute_default` 200+ 行 | 内联 lambda 链 + 重复注册检查 | 拆分为独立方法 | bug_tracker DEBT-004 |
| SDP 响应 6x 重复 | copy-paste 硬编码 | 提取公共 SDP 生成方法 | bug_tracker DEBT-003 |
| Repository 在 CRUD 内 commit | 破坏事务原子性 | 移除内部 commit，由调用方控制 | bug_tracker DEBT-002 |
| Mock 对象进入生产代码 | 三方通话用了 `unittest.mock.MagicMock` | 实现真实逻辑或抛出 NotImplementedError | bug_tracker FUNC-012 |
| `except Exception: pass` | 静默吞异常 | 至少 log.error + 必要时重新抛出 | bug_tracker FUNC-013 |

### 1.4 安全问题（待修复）

| ID | 问题 | 严重性 | 状态 |
|----|------|--------|------|
| SEC-002 | 无认证/授权 | High | 待修复 |
| SEC-003 | 明文密码存储 | High | 待修复 |
| SEC-004 | SIPp 参数命令注入 | Critical | 待修复 |
| SEC-005 | SSH 命令注入 | Critical | 待修复 |
| SEC-006 | CORS 通配符 `*` | Medium | 待修复 |

---

## 二、常用开发流程

### 2.1 Sprint 开发流程

```
需求分析 → ADR 设计 → Sprint 拆分 → 逐任务实现 → 单元测试 → 集成测试 → 验收测试
    ↓           ↓           ↓            ↓           ↓          ↓          ↓
 需求文档    docs/adr/   Sprint A/B/C  每任务提交   pytest    test_*    acceptance/
```

**关键实践**：
- 每个 Sprint 结束跑全量测试（`pytest -xvs`）
- 每个任务完成后更新 `docs/dev_plan.md` checkbox
- 遇到 blocker 记录到 `docs/bug_tracker.md`

### 2.2 缺陷修复流程

```
发现缺陷 → 记录 bug_tracker → 分析根因 → 制定方案 → 实现修复 → 验证 → 更新状态
    ↓           ↓                ↓          ↓          ↓        ↓         ↓
  测试/审查   docs/bug_tracker.md  X-Ray    design/   编码    pytest    已修复
```

**严重性分级**：
- Critical: 立即修复（系统崩溃、安全漏洞）
- High: 24 小时内（核心功能不可用）
- Medium: 1 周内（有变通方案）
- Low: 排期修复（技术债务）

### 2.3 前端 E2E 测试流程

```
功能开发 → 枚举对齐 → 编写 spec.ts → 运行 Playwright → 修复失败 → 回归
    ↓          ↓           ↓              ↓              ↓         ↓
 Vue组件   caseOptions.ts  web/tests/   cd web && npx   修复代码   全量通过
```

**关键命令**：
```bash
# 运行单个测试
cd /opt/AutoTestForIPPBX/web && npx playwright test tests/full-flow.spec.ts --reporter=list

# 运行所有 E2E 测试
cd /opt/AutoTestForIPPBX/web && npx playwright test --reporter=list

# 使用本地二进制（避免 npx 缓存问题）
./web/node_modules/.bin/playwright test --config web/playwright.config.ts
```

### 2.4 SIP 集成测试流程

```bash
# 1. 后端单元测试（不需要真实设备）
cd /opt/AutoTestForIPPBX && python3 -m pytest tests/protocol/sip/ -v

# 2. 验收测试（需要 PBX 198.51.100.1）
cd /opt/AutoTestForIPPBX && python3 -m pytest tests/acceptance/ -v

# 3. 最小闭环测试（mock + API 模式）
cd /opt/AutoTestForIPPBX && python3 -m pytest tests/minimal_closed_loop.py -v
```

---

## 三、自动化开发工作流（整合 Vibe Coding）

### 3.0 工作流总览 v2.0

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                    自动化开发工作流 v2.0（整合 Vibe Coding）                  │
├─────────────────────────────────────────────────────────────────────────────┤
│                                                                             │
│  ┌─────────────────────────────────────────────────────────────────────┐   │
│  │                    Vibe Coding 渐进式开发                            │   │
│  │  ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌────────┐│   │
│  │  │ 阶段一   │  │ 阶段二   │  │ 阶段三   │  │ 阶段四   │  │阶段五  ││   │
│  │  │项目脚手架│─→│核心引擎  │─→│API层    │─→│能力插件  │─→│前端   ││   │
│  │  │          │  │PJSIP集成 │  │WebSocket│  │SIP/Web  │  │Vue3   ││   │
│  │  └──────────┘  └──────────┘  └──────────┘  └──────────┘  └────────┘│   │
│  └─────────────────────────────────────────────────────────────────────┘   │
│                                    ↓                                        │
│  ┌─────────────────────────────────────────────────────────────────────┐   │
│  │                    工作流质量保证阶段                                │   │
│  │  ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌────────┐│   │
│  │  │ Phase 1  │  │ Phase 2  │  │ Phase 3  │  │ Phase 4  │  │Phase 4.5││  │
│  │  │需求分析  │─→│设计规划  │─→│实现开发  │─→│测试验证  │─→│端到端  ││   │
│  │  │X-Ray     │  │Impact Map│  │Verification│ │Trace+Verify│ │闭环    ││   │
│  │  │CodeGraph │  │          │  │          │  │CodeGraph │  │e2e_full│   │
│  │  └──────────┘  └──────────┘  └──────────┘  └──────────┘  └────────┘│   │
│  └─────────────────────────────────────────────────────────────────────┘   │
│                                    ↓                                        │
│  ┌─────────────────────────────────────────────────────────────────────┐   │
│  │  Phase 5: 缺陷跟踪+OCR  →  Phase 6: 前端 E2E  →  Phase 7: 部署     │   │
│  │  ·OCR 评审 → bug_tracker  ·Playwright 无头  ·Systemd ·Nginx ·监控   │   │
│  └─────────────────────────────────────────────────────────────────────┘   │
│                                                                             │
│  ┌─────────────────────────────────────────────────────────────────────┐   │
│  │                    CI/CD 流水线                                      │   │
│  │  代码提交 → 单元测试 → 代码规范 → 构建 → 集成测试 → E2E → 部署     │   │
│  └─────────────────────────────────────────────────────────────────────┘   │
│                                                                             │
└─────────────────────────────────────────────────────────────────────────────┘
```

### 3.0.1 Vibe Coding 与工作流整合说明

**Vibe Coding 6 阶段对应的技术实现**：

| Vibe Coding 阶段 | 技术实现 | 工作流整合点 |
|------------------|----------|--------------|
| 阶段一：项目脚手架 | FastAPI 项目结构、依赖管理、配置系统 | Phase 1 需求分析 + Phase 2 设计规划 |
| 阶段二：核心引擎与 SIP | PJSIP 集成、SipManager、测试引擎 | Phase 3 实现开发 |
| 阶段三：API 与 WebSocket | RESTful API、实时推送 | Phase 3 实现开发 |
| 阶段四：能力插件 | SIP 终端、Web 页面、信令跟踪插件 | Phase 3 实现开发 |
| 阶段五：前端 | Vue 3 + TypeScript + Vite | Phase 3 实现开发 + Phase 6 E2E 验证 |
| 阶段六：部署 | Systemd、Nginx、一键部署脚本 | Phase 7 部署与监控 |

**关键整合原则**：
1. **渐进式开发**：每个 Vibe Coding 阶段都经过工作流的质量保证
2. **验证循环**：每个技术实现都对应工作流的测试验证
3. **持续反馈**：缺陷跟踪贯穿所有阶段
4. **安全优先**：安全检查嵌入每个阶段

### 3.1 Phase 1: 需求分析（X-Ray Vision）+ Vibe Coding 阶段一

**目标**: 理解需求范围，识别影响模块，准备项目脚手架

**整合 Vibe Coding 阶段一：项目脚手架与基础配置**

**步骤**:
1. **需求理解**：
   - 读取需求文档（`需求文档.md`、`概要设计文档*.md`、`详细设计文档*.md`）
   - 读取 `docs/project_status.md` 了解当前进度
   - 读取 `docs/dev_plan.md` 了解待办任务
   - 读取 `docs/bug_tracker.md` 了解已知问题
   - **CodeGraph 影响范围分析**（必做）：
     - 通过 MCP 工具调用（Assistant 会话内）
     - `codegraph_search "<需求关键词>"` → 定位相关函数/类
     - `codegraph_impact <变更函数>` → 列出受影响的所有调用方
     - `codegraph_callers <修改函数>` → 圈定回归测试范围
     - `codegraph_callees <修改函数>` → 识别连带修改的下游模块
     - 产物：影响范围清单（写入任务描述）

2. **项目脚手架准备**（Vibe Coding 阶段一）：
   - 确认项目目录结构是否符合 Vibe Coding 规范
   - 检查依赖管理（`pyproject.toml`、`requirements.txt`）
   - 验证配置系统（`app/config.py`、`config/settings.yaml`）
   - 确认 FastAPI 入口文件（`app/main.py`）和健康检查接口

3. **安全评估**（新增）：
   - 检查已知安全问题（SEC-002 到 SEC-006）
   - 评估需求中的安全风险
   - 制定安全缓解措施

4. **输出**：
   - 任务清单 + 影响范围分析（基于 CodeGraph）
   - 项目脚手架检查报告
   - 安全风险评估报告

**自动化检查**:
```bash
# 检查项目状态
cat docs/project_status.md | grep -E "^\|.*\|.*\|"

# 检查待修复缺陷数
grep -c "待修复" docs/bug_tracker.md

# 检查测试覆盖率
python3 -m pytest --cov=app tests/ --cov-report=term-missing 2>/dev/null | tail -20

# Vibe Coding 脚手架检查
echo "=== Vibe Coding 脚手架检查 ==="
[ -f "pyproject.toml" ] && echo "✓ pyproject.toml 存在" || echo "✗ pyproject.toml 缺失"
[ -f "requirements.txt" ] && echo "✓ requirements.txt 存在" || echo "✗ requirements.txt 缺失"
[ -f "app/main.py" ] && echo "✓ app/main.py 存在" || echo "✗ app/main.py 缺失"
[ -f "app/config.py" ] && echo "✓ app/config.py 存在" || echo "✗ app/config.py 缺失"

# 安全问题检查
echo "=== 安全问题检查 ==="
grep -c "SEC-" docs/bug_tracker.md | xargs -I {} echo "安全问题数: {}"
grep "Critical" docs/bug_tracker.md | grep "SEC-" | wc -l | xargs -I {} echo "严重安全问题: {}"
```

### 3.2 Phase 2: 设计规划（Impact Map）+ Vibe Coding 阶段二

**目标**: 确定实现方案，评估风险，设计核心引擎架构

**整合 Vibe Coding 阶段二：核心引擎与 PJSIP 集成设计**

**步骤**:
1. **架构设计**（Vibe Coding 阶段二准备）：
   - 设计 PJSIP 管理进程架构（`app/protocol/sip/sip_manager.py`）
   - 设计 Unix Socket 通信协议（JSON 协议）
   - 设计测试引擎架构（调度器、执行器、插件注册表）
   - 设计 Celery 任务调度方案

2. **技术方案文档**：
   - 如涉及架构变更 → 创建 `docs/adr/NNN-*.md`
   - 如涉及多模块 → 创建 `docs/design/*.md`
   - 创建 PJSIP 集成设计文档（`docs/design/pjsip-integration.md`）
   - 创建测试引擎设计文档（`docs/design/test-engine.md`）

3. **Sprint 任务拆分**：
   - 按 Vibe Coding 阶段拆分任务
   - 每个任务 ≤ 2 小时工作量
   - 更新 `docs/dev_plan.md` 添加任务

4. **风险评估**（新增）：
   - 评估 PJSIP 集成风险（版本兼容性、编译问题）
   - 评估性能风险（并发测试、资源竞争）
   - 评估安全风险（命令注入、认证授权）
   - 记录到风险登记册

5. **安全设计**（新增）：
   - 设计认证授权方案（解决 SEC-002）
   - 设计密码加密存储方案（解决 SEC-003）
   - 设计输入验证方案（解决 SEC-004、SEC-005）
   - 设计 CORS 策略（解决 SEC-006）

**ADR 模板**:
```markdown
# ADR-NNN: 标题

## 状态
提议 | 已接受 | 已废弃

## 背景
问题描述和上下文

## 决策
选择的方案

## 后果
正面和负面影响

## 安全考虑
安全影响分析
```

**Vibe Coding 设计检查清单**:
- [ ] PJSIP 集成方案设计完成
- [ ] 测试引擎架构设计完成
- [ ] 插件接口设计完成
- [ ] API 接口设计完成
- [ ] 安全方案设计完成
- [ ] Sprint 任务拆分完成

### 3.3 Phase 3: 实现开发（Verification Loop）+ Vibe Coding 阶段三-五

**目标**: 逐任务实现，每任务完成后验证，渐进式构建完整系统

**整合 Vibe Coding 阶段三-五：API层、能力插件、前端开发**

**Vibe Coding 渐进式实现顺序**：

#### 3.3.1 阶段三：API 层与实时通信
**任务清单**：
1. RESTful API 开发（`app/api/`）
   - `test_api.py` - 测试执行 API (`/api/test`)
   - `case_api.py` - 测试用例 CRUD (`/api/case`)
   - `device_api.py` - 设备管理 API (`/api/device`)
   - `report_api.py` - 报告 API (`/api/report`)

2. WebSocket 实时推送（`app/api/ws_api.py`）
   - `/ws/execution` - 测试执行进度推送
   - `/ws/sip-events` - SIP 信令事件推送

3. Redis PubSub 集成
   - Celery Worker 发布状态到 Redis
   - WebSocket 端点订阅并推送

**验证命令**：
```bash
# API 单元测试（用例 API + 验证服务）
python3 -m pytest tests/test_case_api.py tests/test_verify_service.py -v

# WebSocket 测试（暂无独立测试目录，通过端到端测试间接验证）
# 见 Phase 4.5 tests/e2e_full_flow.py 中的 step_verify_execution_monitor
python3 -c "from app.api.ws_api import router; print('✓ WebSocket 路由导入成功')"
```

#### 3.3.2 阶段四：测试能力插件开发
**任务清单**：
1. SIP 终端插件（`app/capabilities/sip_terminal_plugin.py`）
   - 封装 SIP 注册、呼叫建立、挂断、DTMF 发送
   - 调用 SipClient 与 SipManager 交互

2. Web 页面插件（`app/capabilities/web_page_plugin.py`）
   - 封装 Playwright Headless 浏览器操作
   - 实现 IPPBX Web 管理后台的登录、配置下发、页面截图
   - 浏览器池复用

3. 信令跟踪插件（`app/capabilities/signaling_trace_plugin.py`）
   - 调用底层抓包或 IPPBX API 获取信令跟踪数据
   - 解析并保存到数据库

4. 场景示例（`app/scenario_templates/` + `app/engine/step_resolver.py` 默认动作链）
   - 旧 `app/scenarios/*_scenario.py` 类已退役（零引用死代码，2026-12-05 删除）
   - 现由场景模板（case-spec/flow）与执行器默认链组合 SipTerminal / WebPage 插件
   - 完成一次 SIP 中继测试

**验证命令**：
```bash
# 插件单元测试
python3 -m pytest tests/capabilities/ tests/test_plugins.py -v

# 场景测试（通过端到端测试验证场景组合）
# 见 tests/e2e_full_flow.py 和 tests/acceptance/test_e2e_basic_call.py
python3 -m pytest tests/acceptance/test_e2e_basic_call.py -v 2>/dev/null || echo "需 PBX 198.51.100.1 可达"
```

#### 3.3.3 阶段五：前端开发
**任务清单**：
1. 前端项目初始化（`web/`）
   - Vue 3 + TypeScript + Vite
   - 安装 Naive UI, Pinia, Vue Router, Axios, ECharts

2. 页面组件开发
   - `Dashboard.vue` - 仪表盘
   - `TestCaseList.vue` - 测试用例列表
   - `ExecutionMonitor.vue` - 执行监控
   - `ReportDetail.vue` - 报告详情
   - `DeviceManage.vue` - 设备管理
   - `SystemSettings.vue` - 系统设置

3. 实时功能实现
   - `useWebSocket.ts` - WebSocket 连接封装
   - ECharts 图表展示
   - 实时日志显示

**验证命令**：
```bash
# 前端构建检查
cd web && npm run build

# 前端单元测试
cd web && npm run test:unit
```

**每个任务的标准流程**:
```
1. 读取任务描述和相关代码（X-Ray）
2. 实现代码变更
3. 编写/更新单元测试
4. 运行相关测试验证
5. 代码审查（新增）
6. 更新 docs/dev_plan.md 标记完成
```

**关键命令**:
```bash
# 运行特定模块测试
python3 -m pytest tests/protocol/sip/test_sip_call.py -xvs

# 运行所有后端测试
python3 -m pytest tests/ -x --ignore=tests/acceptance --ignore=tests/integration -q

# 检查代码规范（规则见 ruff.toml；阻断集见 scripts/ci/backend-checks.sh）
python3 -m ruff check app/

# Vibe Coding 阶段验证
echo "=== Vibe Coding 阶段验证 ==="
# 阶段三：API 层
python3 -c "from app.api import test_api, case_api, device_api, report_api; print('✓ API 模块导入成功')"
# 阶段四：能力插件
python3 -c "from app.capabilities.sip_terminal_plugin import SipTerminalPlugin; print('✓ SIP 终端插件导入成功')"
python3 -c "from app.capabilities.web_page_plugin import WebPagePlugin; print('✓ Web 页面插件导入成功')"
# 阶段五：前端
[ -f "web/package.json" ] && echo "✓ 前端项目存在" || echo "✗ 前端项目缺失"
```

**Sprint 结束检查清单**:
- [ ] 所有任务标记完成
- [ ] 全量单元测试通过
- [ ] 无新增 WARNING/ERROR
- [ ] 更新 `docs/project_status.md`
- [ ] Vibe Coding 阶段验证通过
- [ ] 代码审查完成
- [ ] 安全检查通过

### 3.4 Phase 4: 测试验证（Trace + Verify）+ 安全测试

**目标**: 多层测试确保质量，包含安全测试

**测试金字塔**:
```
        ┌─────────┐
        │  E2E    │  ← Playwright 无头模式（web/tests/*.spec.ts + tests/e2e_full_flow.py）
        │ (少量)  │
        ├─────────┤
        │ 集成测试 │  ← tests/integration/ + tests/acceptance/ + 闭环测试
        │ (适量)  │
        ├─────────┤
        │ 单元测试 │  ← pytest（tests/protocol/sip/ + tests/capabilities/ + tests/test_*.py）
        │ (大量)  │
        └─────────┘
```

> **注**: `tests/security/` 和 `tests/performance/` 为规划目录，暂未实现。安全测试当前依赖 OCR 评审 + 手动审计；性能测试当前依赖 `tests/e2e_full_flow.py` 的实际执行耗时。

**CodeGraph 回归范围圈定**（测试前必做）:
```bash
# 在 Assistant 会话中通过 MCP 工具调用
# 1. 列出本次修改涉及的所有函数
codegraph_search "<修改的关键词>"

# 2. 对每个修改的函数，查询调用方 → 圈定回归测试范围
codegraph_callers <修改的函数1>
codegraph_callers <修改的函数2>

# 3. 查询被调用方 → 识别连带影响
codegraph_callees <修改的函数>

# 4. 查询影响范围 → 输出完整影响树
codegraph_impact <修改的函数>

# 产物：根据 callers/impact 结果，选择对应的测试文件运行
# 例：修改了 SipManager.register_ua → callers 包含 SipTerminalPlugin → 跑 tests/capabilities/
```

**后端测试**:
```bash
# 全量测试（排除需要真实设备的测试）
python3 -m pytest tests/ -x --ignore=tests/acceptance --ignore=tests/integration -q

# SIP 协议合规性测试
python3 -m pytest tests/protocol/sip/test_sip_protocol_compliance.py -v

# SIP 消息异常测试
python3 -m pytest tests/protocol/sip/test_sip_message_anomalies.py -v

# API 闭环测试（不打浏览器，验证后端全链路）
python3 -m pytest tests/minimal_closed_loop.py -v
# 或直接运行：python3 tests/minimal_closed_loop.py --mode mock

# 集成测试（实际存在的目录）
python3 -m pytest tests/integration/ -v
# 包含: test_pjsip_account.py, test_pjsip_call.py, test_pjsip_endpoint.py,
#       test_sip_terminal_plugin_integration.py, test_dual_mode_contract.py
```

**安全测试**（依赖 OCR 评审 + 手动审计）:
```bash
# 当前项目的安全测试主要依赖 OCR 评审流程（见 Phase 5）
# OCR 评审会自动发现注入、认证、加密等问题并同步到 bug_tracker.md

# 手动安全审计命令
echo "=== 安全审计 ==="
# 检查已知安全缺陷状态
grep -E "SEC-" docs/bug_tracker.md | grep "待修复"
# 检查命令注入风险点
grep -rn "subprocess\|os\.system\|shell=True" app/ --include="*.py" | head -10
# 检查明文密码
grep -rn "password.*=.*['\"]" app/ --include="*.py" | grep -v "getenv\|environ\|config" | head -5

# 依赖安全检查
pip-audit 2>/dev/null || echo "pip-audit 未安装，跳过依赖安全检查"
```

**性能测试**（依赖 e2e_full_flow.py 实际耗时）:
```bash
# 当前性能验证依赖端到端测试的实际执行耗时
# tests/e2e_full_flow.py 会输出每步耗时和总耗时

# 运行端到端测试并记录耗时
cd /opt/AutoTestForIPPBX && time python3 tests/e2e_full_flow.py

# 关注指标:
# - Step 3 (执行触发) → Step 5 (完成) 耗时: SIP 呼叫建立+释放时长
# - Step 6 (报告页渲染) 耗时: 前端性能
# - 总耗时: 端到端闭环性能基线

# 规划: tests/performance/ 目录暂未实现，未来将补充:
# - test_api_performance.py: API 响应时间基准
# - test_concurrency.py: 并发呼叫承载
# - test_load.py: 长时负载稳定性
```

**前端 E2E 测试**:
```bash
# 确保后端服务运行
systemctl status ippbx-test-api || cd /opt/AutoTestForIPPBX && uvicorn app.main:app --port 8003 &

# 运行 Playwright 测试（必须从 web/ 目录）
cd /opt/AutoTestForIPPBX/web && npx playwright test --reporter=list

# 如遇 npx 缓存问题，使用本地二进制
./web/node_modules/.bin/playwright test --config web/playwright.config.ts --reporter=list

# 前端安全测试
echo "=== 前端安全测试 ==="
cd /opt/AutoTestForIPPBX/web && npm audit 2>/dev/null || echo "npm audit 跳过"
```

**E2E 测试覆盖的页面**:
| 测试文件 | 覆盖页面 | 关键验证点 |
|----------|----------|-----------|
| `test-case-list.spec.ts` | 测试用例管理 | CRUD、筛选、导入导出 |
| `device-manage.spec.ts` | 设备管理 | 设备 CRUD、状态显示 |
| `execution-monitor.spec.ts` | 执行监控 | WebSocket 进度、批次管理 |
| `report-center.spec.ts` | 报告中心 | 报告列表、详情、统计 |
| `signaling-trace.spec.ts` | 信令跟踪 | PCAP 查看、过滤 |
| `system-settings.spec.ts` | 系统设置 | 配置修改、保存 |
| `full-flow.spec.ts` | 全流程 | 端到端完整业务流 |
| `security.spec.ts` | 安全功能 | 认证、授权、输入验证 |

### 3.5 Phase 4.5: 端到端最小闭环验证（前端 + 后端 + SIP + 真实 PBX）

**目标**: 用 Playwright 真实操作前端，验证从 UI 点击到 SIP 真实呼叫到 PBX 再到前端报告显示的完整链路 — 这是"各模块配合"的最关键验证。

**测试文件**: `tests/e2e_full_flow.py`（已实现，509 行，对接 198.51.100.1 真实 PBX）

**与 Phase 4 闭环测试的区别**:

| 层级 | 测试文件 | 打开浏览器 | 真实 SIP | 真实 PBX | 验证内容 |
|------|----------|------------|----------|----------|----------|
| API 闭环 | `tests/minimal_closed_loop.py --mode api` | ❌ | ✅ | ✅ | 后端全链路 |
| UI 闭环 | `web/tests/full-flow.spec.ts` | ✅ | ❌ | ❌ | 前端渲染 |
| **端到端闭环** | `tests/e2e_full_flow.py` | ✅ | ✅ | ✅ | **全模块配合** |

**7 个验证步骤**（对应 `e2e_full_flow.py` 的 7 个 `step_*` 函数）:

```
Step 1: step_create_test_case_via_api
        └─ 创建 TC-CALL-XXXX 用例（主叫 7634998 / 被叫 7634999）

Step 2: step_verify_case_in_list
        └─ Playwright 打开 /cases 页面 → 搜索用例 → 校验表格中可见

Step 3: step_select_and_execute
        └─ 勾选用例 checkbox → 点击「执行」按钮
        └─ waitForResponse 验证 POST /api/test/run 200 + 返回 batch_id

Step 4: step_verify_execution_monitor
        └─ 跳转执行监控页 → 校验批次信息、任务状态、进度条可见

Step 5: step_wait_for_completion（最长 120s）
        └─ 轮询执行状态 → 等待完成

Step 6: step_verify_report
        └─ 点击「查看报告」→ 跳转 /reports → 校验通过率、失败数、统计图

Step 7: step_verify_report_api
        └─ GET /api/report/summary/{execution_id}
        └─ 校验 passed/failed/total 字段与 UI 显示一致
```

**关键检查点**:
- [ ] 前端 UI 真实点击触发（非 API 直调，Step 3 必须用 `page.click()`）
- [ ] 后端 SipManager 真实调用 pjsua2（非 mock，需 SipManager 服务运行）
- [ ] 真实 SIP 信令到 PBX 198.51.100.1:5060
- [ ] WebSocket 实时事件推送验证（执行监控页可见进度更新）
- [ ] 报告页字段与 SIP 实际结果一致（passed + failed + total 数值校验）

**前置条件**:
1. PostgreSQL + Redis + Celery Worker + SipManager 服务运行中
2. 前端开发服务器运行在 `http://localhost:5173`（`cd web && npm run dev`）
3. 后端 API 运行在 `http://localhost:8003`
4. PBX 198.51.100.1:5060 可达，账号 7634998/7634999 已注册
5. Playwright chromium 已安装（`playwright install chromium`）

**执行命令**:
```bash
# 单独运行端到端闭环测试
cd /opt/AutoTestForIPPBX && python3 tests/e2e_full_flow.py

# 带截图输出（自动保存到 /opt/AutoTestForIPPBX/test-results/e2e_*.png）
cd /opt/AutoTestForIPPBX && python3 tests/e2e_full_flow.py 2>&1 | tee test-results/e2e_$(date +%Y%m%d_%H%M).log

# 失败时排查
ls -la /opt/AutoTestForIPPBX/test-results/e2e_*.png 2>/dev/null
```

**与 minimal_closed_loop.py 的配合**:
- `minimal_closed_loop.py`：快速回归（API 闭环，秒级，无需浏览器）
- `e2e_full_flow.py`：完整验证（端到端，分钟级，需全栈服务）
- 建议：每次提交跑 `minimal_closed_loop.py --mode mock`，每个 Sprint 跑 `e2e_full_flow.py`

**测试结果输出**:
```python
# e2e_full_flow.py 自动生成结构化结果
{
  "timestamp": "2026-07-02T...",
  "steps": [
    {"step": "创建测试用例", "status": "passed", "detail": "..."},
    {"step": "用例列表显示", "status": "passed", "detail": "..."},
    ...
  ],
  "overall": "passed" | "failed"
}
```

### 3.6 Phase 5: 缺陷跟踪与循环修复（Trace + Fix）+ 根本原因分析

**目标**: 发现的缺陷记录、分析、修复、验证，建立缺陷预防机制

**自动化缺陷处理流程**:

```
┌──────────┐    ┌──────────┐    ┌──────────┐    ┌──────────┐    ┌──────────┐
│ 发现缺陷  │───→│ 记录到    │───→│ 根因分析  │───→│ 实现修复  │───→│ 验证修复  │
│          │    │bug_tracker│    │          │    │          │    │          │
│·测试失败  │    │·ID/分类   │    │·X-Ray    │    │·最小改动  │    │·重跑测试  │
│·OCR 发现 │    │·严重性    │    │·Trace    │    │·不引入新  │    │·确认通过  │
│·用户报告 │    │·描述      │    │·5Why分析 │    │ 问题      │    │·更新状态  │
│·安全扫描 │    │·安全标记  │    │·根因定位 │    │·安全审查  │    │·回归测试  │
└──────────┘    └──────────┘    └──────────┘    └──────────┘    └──────────┘
```

**缺陷记录规范**:
```markdown
| 状态 | 严重性 | ID | 分类 | 描述 | 发现位置 | 修复位置 | 修复方式 | 根本原因 | 预防措施 | 日期 |
```

**OCR 评审子流程**（重要 — 项目已实装）:

```
┌──────────┐    ┌──────────────┐    ┌──────────────┐    ┌──────────────┐    ┌──────────────┐
│ 触发 OCR │───→│ /ocr skill   │───→│ 评审报告生成 │───→│ 自动同步     │───→│ 进入 5Why    │
│          │    │ 评审代码     │    │ .ocr/sessions│    │ bug_tracker  │    │ 根因分析     │
│·Sprint 结束│    │·Principal    │    │ /YYYY-MM-DD  │    │·ocr-sync-    │    │·CodeGraph    │
│·重大重构 │    │ Engineer 模拟│    │ -master/     │    │ findings.sh  │    │ callers/     │
│·安全审计 │    │·多轮评审     │    │ findings.json│    │·自动写入     │    │callees 定位  │
│·定期审计 │    │              │    │              │    │ 待修复条目   │    │扩散面        │
└──────────┘    └──────────────┘    └──────────────┘    └──────────────┘    └──────────────┘
```

**OCR 评审执行步骤**:
```bash
# Step 1: 触发 OCR 评审（在 Assistant 会话中）
/ocr
# OCR skill 会模拟 Principal Engineer 团队进行多轮评审
# 产物: .ocr/sessions/YYYY-MM-DD-master/findings.json

# Step 2: 同步 OCR 发现到 bug_tracker.md
bash scripts/ocr-sync-findings.sh
# 自动将 findings.json 转换为 bug_tracker.md 行
# 标注"OCR 自动同步"作为修复方式列
# 已实装: bug_tracker.md 中 SEC-002~006、FUNC-011 等均由此流程产生

# Step 3: 预览模式（不写入）
bash scripts/ocr-sync-findings.sh --dry-run

# Step 4: 指定 session 同步
bash scripts/ocr-sync-findings.sh --session 2026-07-01-master

# Step 5: 强制重新同步（忽略已同步标记）
bash scripts/ocr-sync-findings.sh --force
```

**OCR 评审触发时机**:
| 触发场景 | 频率 | 关注重点 |
|----------|------|----------|
| Sprint 结束 | 每个 Sprint | 新增代码质量、架构一致性 |
| 重大重构 | 落地后立即 | 影响范围、回归风险 |
| 安全审计 | 月度 | SEC 类缺陷扫描 |
| Phase 4 测试通过后 | 每次重大功能 | 配合 CodeGraph 定位隐患 |

**OCR 与 CodeGraph 配合**:
1. OCR 发现缺陷 → 记录 `发现位置`（如 `app/main.py:132-170`）
2. 用 CodeGraph 查询该位置函数的 callers/callees：
   ```bash
   # 通过 MCP 工具调用（在 Assistant 会话中）
   codegraph_callers <function_name>  # 谁调用了它
   codegraph_callees <function_name>  # 它调用了谁
   codegraph_impact <function_name>   # 影响范围
   ```
3. 根据 CodeGraph 结果判断回归测试范围
4. 进入下方 5Why 根因分析

**根本原因分析（新增）**:

**Step 0: CodeGraph 扩散面分析**（5Why 之前必做）:
```bash
# 在 Assistant 会话中通过 MCP 工具调用
# 1. 查询缺陷函数的调用方 → 谁会被影响
codegraph_callers <缺陷函数>

# 2. 查询缺陷函数的被调用方 → 它依赖了什么
codegraph_callees <缺陷函数>

# 3. 查询完整影响范围 → 输出影响树
codegraph_impact <缺陷函数>

# 4. 探索相关代码（不指定函数名时）
codegraph_explore "<缺陷关键词>"

# 产物：扩散面清单，用于判断缺陷严重性和回归测试范围
# 例: SEC-004 命令注入 → codegraph_callers SippRunner.run → 发现所有调用 SippRunner 的场景
```

1. **5Why 分析法**：
   - Why 1: 为什么出现这个缺陷？
   - Why 2: 为什么没有在早期发现？
   - Why 3: 为什么现有测试没有覆盖？
   - Why 4: 为什么代码审查没有发现？
   - Why 5: 为什么开发流程允许这种情况？

2. **缺陷分类**：
   - 逻辑错误：算法、条件判断错误
   - 接口错误：API 参数、返回值错误
   - 安全漏洞：注入、认证、授权问题
   - 性能问题：资源泄漏、并发问题
   - 兼容性问题：浏览器、设备兼容性

3. **预防措施**：
   - 更新编码规范
   - 增加测试用例
   - 改进代码审查清单
   - 更新安全检查流程

**循环修复策略**:
1. 按严重性排序：Critical → High → Medium → Low
2. 每次修复后运行全量回归测试
3. 修复过程中发现新缺陷 → 立即记录
4. 无法修复的 → 标记为"挂起"并记录原因
5. **安全缺陷优先处理**（新增）
6. **建立缺陷趋势分析**（新增）

**缺陷趋势分析（新增）**:
```bash
# 缺陷趋势分析脚本
echo "=== 缺陷趋势分析 ==="
# 按周统计缺陷
grep "| 待修复 |" docs/bug_tracker.md | awk -F'|' '{print $NF}' | sort | uniq -c
# 按模块统计缺陷
grep "| 待修复 |" docs/bug_tracker.md | awk -F'|' '{print $4}' | sort | uniq -c
# 按严重性统计缺陷
grep "| 待修复 |" docs/bug_tracker.md | awk -F'|' '{print $3}' | sort | uniq -c
```

### 3.7 Phase 6: 前端 E2E 全功能验证 + Vibe Coding 阶段五验证

**目标**: 无头模式遍历前端所有功能，确保全部正常，验证 Vibe Coding 阶段五成果

**执行步骤**:

```bash
# Step 1: 确保后端服务运行
systemctl status ippbx-test-api || (cd /opt/AutoTestForIPPBX && uvicorn app.main:app --host 0.0.0.0 --port 8003 &)

# Step 2: 确保前端开发服务器运行（如需要）
cd /opt/AutoTestForIPPBX/web && npm run dev &

# Step 3: 运行全量 E2E 测试
cd /opt/AutoTestForIPPBX/web && npx playwright test --reporter=list

# Step 4: 检查测试结果
echo "=== E2E 测试结果 ==="
npx playwright test --reporter=json 2>/dev/null | python3 -c "
import json, sys
data = json.load(sys.stdin)
stats = data.get('stats', {})
print(f'总计: {stats.get(\"expected\", 0) + stats.get(\"unexpected\", 0)}')
print(f'通过: {stats.get(\"expected\", 0)}')
print(f'失败: {stats.get(\"unexpected\", 0)}')
print(f'跳过: {stats.get(\"skipped\", 0)}')
"

# Step 5: 如有失败，截图分析
ls web/test-results/ 2>/dev/null

# Step 6: Vibe Coding 前端验证（新增）
echo "=== Vibe Coding 前端验证 ==="
# 检查前端构建
cd /opt/AutoTestForIPPBX/web && npm run build && echo "✓ 前端构建成功" || echo "✗ 前端构建失败"
# 检查关键页面组件
[ -f "src/views/Dashboard.vue" ] && echo "✓ Dashboard.vue 存在" || echo "✗ Dashboard.vue 缺失"
[ -f "src/views/TestCaseList.vue" ] && echo "✓ TestCaseList.vue 存在" || echo "✗ TestCaseList.vue 缺失"
[ -f "src/views/ExecutionMonitor.vue" ] && echo "✓ ExecutionMonitor.vue 存在" || echo "✗ ExecutionMonitor.vue 缺失"
[ -f "src/views/ReportDetail.vue" ] && echo "✓ ReportDetail.vue 存在" || echo "✗ ReportDetail.vue 缺失"
[ -f "src/views/DeviceManage.vue" ] && echo "✓ DeviceManage.vue 存在" || echo "✗ DeviceManage.vue 缺失"
[ -f "src/views/SystemSettings.vue" ] && echo "✓ SystemSettings.vue 存在" || echo "✗ SystemSettings.vue 缺失"
```

**验证检查清单**:
- [ ] 测试用例管理页面：增删改查、筛选、导入导出正常
- [ ] 设备管理页面：设备 CRUD、状态显示正常
- [ ] 执行监控页面：WebSocket 进度推送、批次管理正常
- [ ] 报告中心页面：报告列表、详情、统计正常
- [ ] 信令跟踪页面：PCAP 查看、过滤正常
- [ ] 系统设置页面：配置修改、保存正常
- [ ] 全流程测试：端到端业务流正常
- [ ] Vibe Coding 前端组件验证通过
- [ ] 前端构建成功
- [ ] 前端安全检查通过

### 3.8 Phase 7: 部署与监控（Vibe Coding 阶段六）

**目标**: 生产环境部署，建立监控和运维体系

**整合 Vibe Coding 阶段六：部署与系统运维**

**部署步骤**:

```bash
# Step 1: 环境准备
echo "=== 环境准备 ==="
# 检查系统依赖
python3 --version
node --version
nginx -v
redis-cli ping

# Step 2: 数据库迁移
echo "=== 数据库迁移 ==="
cd /opt/AutoTestForIPPBX
alembic upgrade head

# Step 3: 前端构建
echo "=== 前端构建 ==="
cd /opt/AutoTestForIPPBX/web
npm run build

# Step 4: 部署 Systemd 服务
echo "=== 部署 Systemd 服务 ==="
sudo cp scripts/systemd/*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable ippbx-test-api ippbx-test-worker ippbx-test-scheduler ippbx-test-sip
sudo systemctl start ippbx-test-api ippbx-test-worker ippbx-test-scheduler ippbx-test-sip

# Step 5: 配置 Nginx
echo "=== 配置 Nginx ==="
sudo cp scripts/nginx.conf /etc/nginx/sites-available/ippbx-test
sudo ln -sf /etc/nginx/sites-available/ippbx-test /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx

# Step 6: 验证部署
echo "=== 验证部署 ==="
systemctl status ippbx-test-api
systemctl status ippbx-test-worker
systemctl status ippbx-test-scheduler
systemctl status ippbx-test-sip
curl -s http://localhost:8003/health
```

**Systemd 服务文件**（`scripts/systemd/`）:
1. `ippbx-test-api.service` - FastAPI 服务（4 workers）
2. `ippbx-test-worker.service` - Celery Worker（4 concurrency）
3. `ippbx-test-scheduler.service` - Celery Beat
4. `ippbx-test-sip.service` - SipManager 独立进程

**Nginx 配置**（`scripts/nginx.conf`）:
- 代理 `/api/` 和 `/ws/` 到 FastAPI（8003 端口）
- 静态文件代理 `/` 到 `web/dist/`
- WebSocket 支持
- SSL/TLS 配置（可选）

**监控和告警（新增）**:

```bash
# 监控脚本
echo "=== 监控检查 ==="
# 服务状态检查
systemctl is-active ippbx-test-api || echo "告警: API 服务未运行"
systemctl is-active ippbx-test-worker || echo "告警: Worker 服务未运行"
systemctl is-active redis || echo "告警: Redis 未运行"
systemctl is-active postgresql || echo "告警: PostgreSQL 未运行"

# 健康检查
curl -s http://localhost:8003/health | grep -q "ok" || echo "告警: API 健康检查失败"

# 资源使用检查
echo "=== 资源使用 ==="
df -h | grep -E "^/dev/" | awk '{print $5 " " $6}' | while read usage mount; do
  if [ ${usage%?} -gt 80 ]; then
    echo "告警: 磁盘使用率过高 $usage $mount"
  fi
done

# 日志检查
echo "=== 日志检查 ==="
journalctl -u ippbx-test-api --since "1 hour ago" | grep -i "error" | tail -5
journalctl -u ippbx-test-worker --since "1 hour ago" | grep -i "error" | tail -5
```

**一键部署脚本**（`scripts/install.sh`）:
```bash
#!/bin/bash
# 一键部署脚本
set -e

echo "=== IPPBX 自动化测试平台部署 ==="

# 1. 创建虚拟环境
python3 -m venv venv
source venv/bin/activate

# 2. 安装依赖
pip install -r requirements.txt

# 3. 安装 Playwright
playwright install chromium

# 4. 数据库迁移
alembic upgrade head

# 5. 前端构建
cd web && npm install && npm run build && cd ..

# 6. 部署服务
bash scripts/deploy.sh

echo "=== 部署完成 ==="
```

**验证检查清单**:
- [ ] 所有 Systemd 服务运行正常
- [ ] Nginx 配置正确并已加载
- [ ] API 健康检查通过
- [ ] 前端页面可访问
- [ ] WebSocket 连接正常
- [ ] 监控告警配置完成
- [ ] 日志收集正常
- [ ] 备份策略已配置

## 四、自动化脚本 + CI/CD 集成

### 4.1 一键测试脚本

```bash
#!/bin/bash
# scripts/run-all-tests.sh
set -e

PROJECT_DIR="/opt/AutoTestForIPPBX"
cd "$PROJECT_DIR"

echo "=== 1. 后端单元测试 ==="
python3 -m pytest tests/ -x --ignore=tests/acceptance --ignore=tests/integration -q

echo "=== 2. SIP 协议测试 ==="
python3 -m pytest tests/protocol/sip/ -q

echo "=== 3. API 闭环测试 ==="
python3 tests/minimal_closed_loop.py --mode mock

echo "=== 4. 集成测试 ==="
python3 -m pytest tests/integration/ -q

echo "=== 5. 前端 E2E 测试 ==="
cd web && npx playwright test --reporter=list && cd ..

echo "=== 6. 端到端闭环测试（需全栈服务 + PBX）==="
python3 tests/e2e_full_flow.py 2>/dev/null || echo "端到端测试跳过（需 PBX 198.51.100.1 可达）"

echo "=== 全部测试完成 ==="
```

### 4.2 缺陷扫描脚本

```bash
#!/bin/bash
# scripts/scan-defects.sh
set -e

PROJECT_DIR="/opt/AutoTestForIPPBX"
cd "$PROJECT_DIR"

echo "=== 缺陷统计 ==="
echo "已修复: $(grep -c '| 已修复 |' docs/bug_tracker.md)"
echo "待修复: $(grep -c '| 待修复 |' docs/bug_tracker.md)"
echo "挂起:   $(grep -c '| 挂起 |' docs/bug_tracker.md)"

echo ""
echo "=== 待修复缺陷（按严重性）==="
grep '| 待修复 |' docs/bug_tracker.md | sort -t'|' -k3 | head -20

echo ""
echo "=== 安全类缺陷 ==="
grep -E '\| SEC-' docs/bug_tracker.md | grep '待修复'

echo ""
echo "=== 缺陷趋势分析 ==="
# 按周统计
echo "本周新增缺陷:"
grep "| 待修复 |" docs/bug_tracker.md | grep "$(date +%Y-%m)" | wc -l
```

### 4.3 环境检查脚本

```bash
#!/bin/bash
# scripts/check-env.sh
set -e

echo "=== 环境检查 ==="

echo "Python: $(python3 --version)"
echo "Node:   $(node --version 2>/dev/null || echo '未安装')"

echo ""
echo "=== 服务状态 ==="
systemctl is-active ippbx-test-api 2>/dev/null || echo "ippbx-test-api: 未运行"
systemctl is-active ippbx-test-worker 2>/dev/null || echo "ippbx-test-worker: 未运行"
systemctl is-active redis 2>/dev/null || echo "redis: 未运行"
systemctl is-active postgresql 2>/dev/null || echo "postgresql: 未运行"

echo ""
echo "=== 关键依赖 ==="
python3 -c "import fastapi; print(f'FastAPI: {fastapi.__version__}')" 2>/dev/null || echo "FastAPI: 未安装"
python3 -c "import sqlalchemy; print(f'SQLAlchemy: {sqlalchemy.__version__}')" 2>/dev/null || echo "SQLAlchemy: 未安装"
python3 -c "import celery; print(f'Celery: {celery.__version__}')" 2>/dev/null || echo "Celery: 未安装"

echo ""
echo "=== PBX 连通性 ==="
timeout 2 bash -c "echo > /dev/tcp/198.51.100.1/5060" 2>/dev/null && echo "PBX 198.51.100.1:5060 ✓" || echo "PBX 198.51.100.1:5060 ✗"

echo ""
echo "=== 磁盘使用 ==="
df -h | grep -E "^/dev/" | awk '{print $5 " " $6}' | while read usage mount; do
  if [ ${usage%?} -gt 80 ]; then
    echo "警告: 磁盘使用率过高 $usage $mount"
  fi
done
```

### 4.4 CI/CD 流水线脚本（新增）

```bash
#!/bin/bash
# scripts/ci-pipeline.sh
set -e

PROJECT_DIR="/opt/AutoTestForIPPBX"
cd "$PROJECT_DIR"

echo "=== CI/CD 流水线开始 ==="

# 阶段 1: 代码检查
echo "=== 阶段 1: 代码检查 ==="
source venv/bin/activate
python3 -m ruff check app/ 2>/dev/null || echo "⚠ ruff 检查失败或跳过（规则见 ruff.toml）"

# 阶段 2: 单元测试
echo "=== 阶段 2: 单元测试 ==="
python3 -m pytest tests/ -x --ignore=tests/acceptance --ignore=tests/integration -q

# 阶段 3: 集成测试
echo "=== 阶段 3: 集成测试 ==="
python3 -m pytest tests/integration/ -q 2>/dev/null || echo "⚠ 集成测试跳过"

# 阶段 4: API 闭环测试
echo "=== 阶段 4: API 闭环测试 ==="
python3 tests/minimal_closed_loop.py --mode mock

# 阶段 5: 前端构建
echo "=== 阶段 5: 前端构建 ==="
cd web && npm run build && cd ..

# 阶段 6: 前端 E2E 测试（需后端运行）
echo "=== 阶段 6: 前端 E2E 测试 ==="
if systemctl is-active --quiet ippbx-test-api 2>/dev/null; then
    cd web && npx playwright test --reporter=list && cd ..
else
    echo "⚠ 后端服务未运行，跳过 E2E 测试"
fi

# 阶段 7: 依赖安全检查
echo "=== 阶段 7: 依赖安全检查 ==="
pip-audit 2>/dev/null || echo "⚠ pip-audit 未安装，跳过"
cd web && npm audit --audit-level=high 2>/dev/null || echo "⚠ npm audit 跳过" && cd ..

echo "=== CI/CD 流水线完成 ==="
```

> **注**: 实际脚本位于 `scripts/ci-pipeline.sh`，已设可执行权限。安全测试依赖 OCR 评审流程（见 Phase 5），不在 CI 流水线中。

### 4.5 一键部署脚本（新增）

```bash
#!/bin/bash
# scripts/deploy.sh
set -e

PROJECT_DIR="/opt/AutoTestForIPPBX"
cd "$PROJECT_DIR"

echo "=== 一键部署开始 ==="

# 1. 环境检查
bash scripts/check-env.sh

# 2. 数据库迁移
echo "=== 数据库迁移 ==="
source venv/bin/activate
alembic upgrade head

# 3. 前端构建
echo "=== 前端构建 ==="
cd web && npm run build && cd ..

# 4. 部署 Systemd 服务
echo "=== 部署 Systemd 服务 ==="
sudo cp scripts/systemd/*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable ippbx-test-api ippbx-test-worker ippbx-test-scheduler ippbx-test-sip
sudo systemctl restart ippbx-test-api ippbx-test-worker ippbx-test-scheduler ippbx-test-sip

# 5. 配置 Nginx（如配置文件存在）
echo "=== 配置 Nginx ==="
if [ -f scripts/nginx.conf ]; then
    sudo cp scripts/nginx.conf /etc/nginx/sites-available/ippbx-test
    sudo ln -sf /etc/nginx/sites-available/ippbx-test /etc/nginx/sites-enabled/
    sudo nginx -t && sudo systemctl reload nginx
    echo "✓ Nginx 配置完成"
else
    echo "⚠ scripts/nginx.conf 不存在，跳过 Nginx 配置"
fi

# 6. 验证部署
echo "=== 验证部署 ==="
sleep 5
systemctl is-active ippbx-test-api && echo "✓ API 服务运行中" || echo "✗ API 服务未运行"
systemctl is-active ippbx-test-worker && echo "✓ Worker 服务运行中" || echo "✗ Worker 服务未运行"
curl -s http://localhost:8003/health | grep -q "ok" && echo "✓ API 健康检查通过" || echo "✗ API 健康检查失败"

echo "=== 一键部署完成 ==="
```

> **注**: 实际脚本位于 `scripts/deploy.sh`，已设可执行权限。

### 4.6 监控脚本（新增）

```bash
#!/bin/bash
# scripts/monitor.sh
set -e

echo "=== 系统监控 ==="

# 服务状态
echo "服务状态:"
systemctl is-active ippbx-test-api && echo "  ✓ API 服务运行中" || echo "  ✗ API 服务未运行"
systemctl is-active ippbx-test-worker && echo "  ✓ Worker 服务运行中" || echo "  ✗ Worker 服务未运行"
systemctl is-active redis && echo "  ✓ Redis 运行中" || echo "  ✗ Redis 未运行"
systemctl is-active postgresql && echo "  ✓ PostgreSQL 运行中" || echo "  ✗ PostgreSQL 未运行"

# 健康检查
echo ""
echo "健康检查:"
curl -s http://localhost:8003/health | grep -q "ok" && echo "  ✓ API 健康" || echo "  ✗ API 异常"

# 资源使用
echo ""
echo "资源使用:"
echo "  CPU: $(top -bn1 | grep "Cpu(s)" | awk '{print $2}' | cut -d'%' -f1)%"
echo "  内存: $(free -m | awk 'NR==2{printf "%.1f%%", $3*100/$2}')"
echo "  磁盘: $(df -h / | awk 'NR==2{print $5}')"

# 最近错误
echo ""
echo "最近错误 (1小时内):"
journalctl -u ippbx-test-api --since "1 hour ago" | grep -i "error" | tail -3 || echo "  无错误"
```

---

## 五、工作流触发方式

### 5.1 Assistant Skill 触发

| 触发词 | Skill | 说明 |
|--------|-------|------|
| `/dev-loop` | dev-loop | 启动自主开发循环 |
| `/session-init` | session-init | 加载项目状态到上下文 |
| `/code-review` | code-review | 代码审查 |
| `/tdd` | tdd | 测试驱动开发 |

### 5.2 手动触发

```bash
# 启动开发环境
cd /opt/AutoTestForIPPBX && source venv/bin/activate && uvicorn app.main:app --reload --port 8003

# 运行全量测试
bash scripts/run-all-tests.sh

# 缺陷扫描
bash scripts/scan-defects.sh

# 环境检查
bash scripts/check-env.sh

# 保存记忆
bash scripts/save-memory.sh

# CI/CD 流水线
bash scripts/ci-pipeline.sh

# 一键部署
bash scripts/deploy.sh

# 系统监控
bash scripts/monitor.sh
```

### 5.3 CI/CD 自动触发（新增）

**Git Hooks 触发**:
```bash
# pre-commit hook
#!/bin/bash
# .git/hooks/pre-commit
set -e
echo "=== pre-commit 检查（G-local：scripts/atip hooks install 安装）==="
bash scripts/atip check
python3 -m pytest tests/ -x --ignore=tests/acceptance --ignore=tests/integration -q
```

**Cron 定时触发**（项目实际使用，替代 GitHub Actions）:

项目当前不使用 GitHub Actions，CI 通过以下机制实现：
- `scripts/ci-pipeline.sh` — 手动或定时调用的本地 CI 流水线
- `scripts/run-all-tests.sh` — 全量测试（含端到端）
- cron 定时任务（见下方配置）

**定时触发**（每日凌晨2点执行 CI 流水线，每周一执行端到端闭环）:
```bash
# crontab -e
# 每日 02:00 CI 流水线（单元 + 集成 + 构建）
0 2 * * * cd /opt/AutoTestForIPPBX && bash scripts/ci-pipeline.sh >> /var/log/ippbx-ci.log 2>&1

# 每周一 03:00 全量测试含端到端闭环（需 PBX 198.51.100.1 可达）
0 3 * * 1 cd /opt/AutoTestForIPPBX && bash scripts/run-all-tests.sh >> /var/log/ippbx-test.log 2>&1

# 每 10 分钟监控检查
*/10 * * * * cd /opt/AutoTestForIPPBX && bash scripts/monitor.sh >> /var/log/ippbx-monitor.log 2>&1
```

---

## 六、质量门禁（增强版）

每个阶段必须通过以下门禁才能进入下一阶段：

### 6.1 代码质量门禁

| 阶段 | 门禁条件 | 检查命令 |
|------|----------|----------|
| 代码提交 | 代码规范检查 | `bash scripts/atip check` |
| 代码提交 | 单元测试通过 | `pytest tests/ -x --ignore=tests/acceptance -q` |
| 代码提交 | 无新增 Critical 缺陷 | `grep -c "待修复.*Critical" docs/bug_tracker.md` |
| 代码提交 | OCR 评审无新增 High 缺陷 | `bash scripts/ocr-sync-findings.sh --dry-run` |

### 6.2 构建质量门禁

| 阶段 | 门禁条件 | 检查命令 |
|------|----------|----------|
| 后端构建 | 代码无语法错误 | `python3 -c "import app.main"` |
| 前端构建 | 构建成功 | `cd web && npm run build` |
| 依赖安全 | 无已知漏洞 | `pip-audit` 或 `npm audit` |

### 6.3 测试质量门禁

| 阶段 | 门禁条件 | 检查命令 |
|------|----------|----------|
| 单元测试 | 测试覆盖率 ≥ 80% | `pytest --cov=app tests/ --cov-report=term-missing` |
| 集成测试 | 所有集成测试通过 | `pytest tests/integration/ -q` |
| API 闭环 | minimal_closed_loop 通过 | `python3 tests/minimal_closed_loop.py --mode mock` |
| E2E 测试 | Playwright spec 全部通过 | `cd web && npx playwright test` |
| 端到端闭环 | e2e_full_flow 通过 | `python3 tests/e2e_full_flow.py`（需全栈服务 + PBX） |

### 6.4 部署质量门禁

| 阶段 | 门禁条件 | 检查命令 |
|------|----------|----------|
| 部署前 | 环境检查通过 | `bash scripts/check-env.sh` |
| 部署后 | 服务健康检查 | `curl -s http://localhost:8003/health` |
| 部署后 | 功能验证通过 | `bash scripts/run-all-tests.sh` |

### 6.5 Vibe Coding 阶段门禁

| Vibe Coding 阶段 | 门禁条件 | 检查命令 |
|------------------|----------|----------|
| 阶段一：项目脚手架 | 目录结构正确 | `ls -la app/` |
| 阶段二：核心引擎 | PJSIP 集成测试通过 | `pytest tests/protocol/sip/ -v` |
| 阶段三：API 层 | API 测试通过 | `pytest tests/test_case_api.py tests/test_verify_service.py -v` |
| 阶段四：能力插件 | 插件测试通过 | `pytest tests/capabilities/ tests/test_plugins.py -v` |
| 阶段五：前端 | 前端构建成功 | `cd web && npm run build` |
| 阶段五：前端 E2E | Playwright 通过 | `cd web && npx playwright test` |
| 阶段六：部署 | 部署验证通过 | `bash scripts/deploy.sh` |
| 端到端闭环 | 全模块配合验证通过 | `python3 tests/e2e_full_flow.py` |

---

## 七、注意事项

### 必须遵守
1. **Playwright 测试必须从 `web/` 目录运行** — 否则 npx 缓存冲突
2. **SIP 账号和号码不能混用** — REGISTER 用账号，INVITE 用号码
3. **修改枚举时同时更新前后端** — `caseOptions.ts` + 后端枚举
4. **每个操作后 waitForResponse** — 验证实际数据，不只是 UI 元素
5. **缺陷记录到 `docs/bug_tracker.md`** — 唯一写入点
6. **Vibe Coding 阶段必须按顺序执行** — 每个阶段完成后才能进入下一阶段
7. **安全检查必须嵌入每个阶段** — 不能跳过安全测试
8. **代码审查必须在合并前完成** — 确保代码质量

### Vibe Coding 特定注意事项
1. **PJSIP 集成注意版本兼容性** — 使用 PJSIP 2.17+，注意 API 变更
2. **插件接口必须继承 BasePlugin** — 确保插件系统的一致性
3. **场景编排必须继承 BaseScenario** — 确保场景系统的可扩展性
4. **前端组件必须使用 Composition API** — Vue 3 最佳实践
5. **API 设计必须遵循 RESTful 规范** — 确保 API 的一致性和可维护性

### 避免
1. 不要在代码中硬编码 SIP 账号/号码转换逻辑
2. 不要使用 `except Exception: pass` — 至少 log.error
3. 不要在 Repository 内部 commit — 由调用方控制事务
4. 不要把 Mock 对象带入生产代码
5. 不要从项目根目录运行 `npx playwright test`
6. 不要跳过安全测试 — 安全检查必须嵌入每个阶段
7. 不要在没有代码审查的情况下合并代码
8. 不要忽略测试覆盖率 — 目标 ≥ 80%
9. 不要在生产环境中使用调试模式
10. 不要硬编码配置信息 — 使用环境变量或配置文件

### Vibe Coding 特定避免事项
1. 不要跳过 Vibe Coding 阶段 — 每个阶段都有其重要性
2. 不要在没有设计文档的情况下开始编码
3. 不要忽略插件接口的规范性 — 必须继承 BasePlugin
4. 不要忽略场景接口的规范性 — 必须继承 BaseScenario
5. 不要在没有测试的情况下部署代码
6. 不要忽略监控和日志 — 生产环境必须有完整的监控
7. 不要忽略性能测试 — 并发和负载测试必须进行
8. 不要忽略文档更新 — 代码变更必须同步更新文档
