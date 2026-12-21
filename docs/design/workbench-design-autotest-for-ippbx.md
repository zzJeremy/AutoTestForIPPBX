# AutoTestForIPPBX 开发工作台设计规格 v1.1

- 日期：2026-11-26
- 状态：已评审修订（OpenCode 评审 2026-11-26；评审事实沉淀于 shared-knowledge-base `memory/ippbx-project-memory.md` §6，提交 09809df）
- 现状基线：master `0455c3ae`（v1.0 基线 1da037ca 之后多一条 handoff 文档提交）
- v1.1 修订摘要（相对 v1.0）：
  1. **P1-1** G-ci 边界收敛：CNB 容器只能跑 L0/L1+前端 unit/build，L2–L5 全部归 181（§3.2、§4.4）。
  2. **P1-2** 补强制层：跨 agent 强制点 = git hooks + CNB CI + atip 内建校验；OpenCode permissions/hooks 仅纵深防御（§3.2、附录 D）。
  3. **P1-3** 设备预约改为 181 本地原子锁（flock+TTL），markdown 降级为台账；预约范围含 soak/SIPp 压测（§4.8）。
  4. verdict schema 补字段、退出码补 error=4；任务卡改 YAML 机器可解析；度量口径收紧（§4.2、§4.3、§4.7、§3.5）。
  5. 新增 **§4.10 门禁固化流水线**：捕获→台账→固化→防漏→节奏，含三个元门禁；§3.5 新增"已转类别复发数"。
  6. 新增 **附录 D OpenCode 接线**；B6 覆盖 shell 直连路径；B10 状态更正（SEC-004/005 已修复）；Phase 0 补幻影引用清理；Phase 1 切片。
- 设计输入：
  - Lauren Tan（土豆姐）《All Code Is Slop (Except Mine)》，AI Engineer CODE Summit 2026-11-11（完整中文译稿）
  - Boris Cherny 2026-11-14 @Scale 会议及媒体报道片段（**转述性质，非逐字稿**，仅取其结构性判断，不引作原文）

---

## 0. 一句话定位

**这个工作台不是一套新软件，而是一组可执行的约定**：一个统一验证 CLI（`atip`）、一张门禁矩阵、一份持续更新的"问题类别消灭"清单、一套 loop 工程流程和一组信任度量。全部以 Git 仓库内文件存在，任何 Agent（DSH / Workbench / Assistant / OpenCode）都能驱动同一套入口。

设计要达到的终态，用土豆姐的话说：**往 agent 的环境里投资，让你确信它们会把每件事都做对**——不是相信模型足够聪明，而是通过工程措施**降低必须相信模型判断的程度**。用 Boris 的结构性判断说：工程师面对的界面从"编辑器"变成"多会话 agent 的状态与介入点"，且 **loop 的产物必须有机器可判的验证面**。

---

## 1. 设计原则（从两份材料收敛）

### 1.1 投入优先级 = 信任倒金字塔

工程资源优先投在下层（确定性强、可复现、agent 不需要"领悟意图"就能遵守）：

```
        ┌───────────────────────────────┐
        │ Prose 规则（AGENTS.md 等）      │  ← 最后手段，尽量薄
        ├───────────────────────────────┤
        │ 验证（运行时/形式化/属性测试）   │  ← agent 自主工作的前提
        ├───────────────────────────────┤
        │ 静态约束（类型/lint/架构测试）   │  ← 违反即在自动化流程中失败
        ├───────────────────────────────┤
        │ 代码库与架构（边界/默认路径）    │  ← 最值得投资：让错误做法难以表达
        └───────────────────────────────┘
```

### 1.2 六条硬性设计约束

| # | 约束 | 来源 | 本设计落点 |
|---|------|------|-----------|
| C1 | 验证入口必须是 agent 能自主调用的 CLI，输出结构化结果 | 土豆姐"自定义 CLI" | §3.1 `atip` 统一 CLI |
| C2 | Lint / 类型 / 架构边界优先于 AGENTS.md 文字规则；每修一次 agent 就转一条确定性检查 | 土豆姐核心论断 | §3.3 问题类别消灭 Backlog、§4.10 固化流水线 |
| C3 | 消灭"问题类别"：误用 API 直接禁用、目录边界用依赖检查拦截、注释用 lint 替代 | 土豆姐三条手段 | §4.5 / §4.9 |
| C4 | 审查从"逐行读代码"退化为"看验证产物"；人工只在 loop 卡住或方向错误时介入 | 土豆姐 + Boris | §4.6 artifact-first 复核、§4.7 loop 门禁 |
| C5 | Agent 生成 prompt/用例的 loop 也需要门禁，不能无限自治；规模化前提是信任基础设施 | Boris @Scale（转述） | §4.7 二级 loop 门禁 |
| C6 | 先修内循环再自动化；不以生成速度为第一优化目标 | 土豆姐收束立场 + Boris"100% AI 代码 problematic"（转述） | §5 路线图 Phase 0 起 |

### 1.3 总原则（本仓库版）

> **当你发现 agent 又犯了一个错，第一反应不是往 AGENTS.md 里加一行，而是问：能不能把它变成一条 lint 规则、一个类型约束、一条 `atip` 检查命令？**

仓库里已有正确先例——`ruff.toml` 中 `"app.main".msg = "禁止从 app 内部导入 app.main（循环依赖）；DB session 请使用 app.db.session"`，规则、根因、修复路径写在错误信息里。本设计把这一模式推广为全项目规范（§4.9），并用 §4.10 的流水线保证它持续发生而不是靠自觉。

**v1.1 补充原则（强制点归属）**：跨 agent 的强制必须落在**仓库层**——git hooks、CNB CI、atip 命令内建校验。任何单一 agent 平台的接线（OpenCode hooks/permissions、DSH 工作流）只是纵深防御，不能当作强制本体。理由：hooks 只保护本平台会话，其他 agent 不受约束。

---

## 2. 现状审计：地基盘点与缺口

### 2.1 已经做对的（不要推倒重来）

| 已有资产 | 证据 | 金字塔位置 |
|---|---|---|
| 测试分层 L0–L5 + 单条结果判据（PASS/FAIL/BLOCKED/SKIP/N/A 必须附证据） | docs/testing/TESTING_POLICY.md | 验证层 + 人工介入协议 |
| 分层禁令：`TID251` 禁止 app 内部导入 `app.main`，配套 tests/architecture/test_layering.py | ruff.toml、scripts/ci/backend-checks.sh | 静态约束 |
| 分阶段收紧机制（M3 模式）：B/BLE/C901 先 `--exit-zero` 报告，存量清零后转阻断 | scripts/ci/backend-checks.sh 注释 | 静态约束（渐进） |
| 重构模块 90% 覆盖率门槛 | backend-checks.sh `--fail-under=90` | 静态约束 |
| 真实设备禁 mock、写操作先备份/dry-run/可回滚、环境优先归因顺序 | AGENTS.md 硬性规则 1–6、TESTING_POLICY §1 | 架构约束（部分仍是 prose，见缺口 G3） |
| 多 Agent 协同：Git 事实源 + 181 受控执行（方案 A）、worktree 并行、handoff 机制 | COLLABORATION.md、docs/handoff/CURRENT.md | Loop 工程雏形 |
| 经验沉淀闭环：查重→脱敏→追加（/opt/workbench/experience/、shared-knowledge-base） | AGENTS.md §4、phone-test-capture 技能 | Prose→资产的转化通道 |
| 证据模板 + 会话记录制度 | TESTING_POLICY §5、docs/testing/sessions/ | 验证产物 |
| OCR 发现→bug_tracker 自动同步管道 | scripts/ocr-sync-findings.py | 捕获自动化的现成先例（§4.10 复用） |

**审计结论：金字塔下两层已有实质投资，真正的缺口在"入口统一、产物结构化、门禁闭环、loop 规则化、度量反馈"这五件事上。**

### 2.2 缺口清单

| # | 缺口 | 现状证据 | 影响 | 对策 |
|---|------|---------|------|------|
| G1 | 验证入口碎片化：check-env.sh / run-all-tests.sh / test-unit.sh / ci-pipeline.sh / verify_fix.py / verify_sip_manager.py / dev.sh 各自为政，agent 需记忆十几个入口和各自的环境门控变量 | scripts/ 目录 | agent 选择错误入口 → 假验证 | §3.1 `atip` |
| G2 | 结果非结构化：shell echo 人类可读，agent 判断对错靠解析自由文本 | 各脚本输出 | agent 无法可靠自判 → 依赖人读 | §4.2 JSON verdict |
| G3 | 历史坑未转检查：docs/automation_workflow.md §1 的历史问题表（SIP 协议 5 类、基础设施 5 类、架构 5 类）大多只留在文档里，同类错误可再发生 | automation_workflow.md §1.1–1.3 | 重复踩坑 | §4.5 Backlog + §4.10 固化流水线 |
| G4 | 部分硬规则仍是 prose：如"不高频查询远程设备（MaxSessions=1）"靠 agent 自觉 | AGENTS.md §3 规则 6 | 文字规则必然被违反 | §4.5 B6 |
| G5 | 证据模板靠自觉填写：sessions 文档无机器校验，字段缺失/证据路径失效发现不了 | docs/testing/sessions/ | 证据退化成仪式 | §4.2 `atip evidence` |
| G6 | Loop 无准入：docs/prompts/ 的五份提示词是静态模板，agent 生成的计划/用例直接进入执行，缺机器可判的准入检查 | docs/prompts/ | 方向错误的 loop 浪费整轮 | §4.7 |
| G7 | 真机是共享排他资源但无预约机制：两个 agent 并行时可能同时写 PBX/IPPBX 配置 | COLLABORATION.md §3 只管 git 工作副本 | 设备状态互相污染、回滚困难 | §4.8 设备预约（原子锁） |
| G8 | 无信任度量：回滚率、门禁通过率、AGENTS.md 膨胀速度都没有数字 | — | 无法知道信任基础设施是否在变好 | §3.5 |
| G9 | 注释/错误信息政策未成文：坑的"为什么"散落在注释与文档，下一个 agent 会把变通写法当既定模式复制 | 土豆姐"注释滚雪球"机制 | 补丁膨胀 | §4.9 |
| G10 | （v1.1 新增）文档幻影引用与漂移：AGENTS.md OCR 管理块指向不存在的 `.ocr/skills/SKILL.md`；automation_workflow.md 仍写 flake8 而 CI 实际用 ruff；bug_tracker 实际表结构无"预防措施"列（与 automation_workflow 规范不符） | 2026-11-26 评审核验 | 文档不可信，agent 按文档操作会落空 | Phase 0 清理 + B13 doc-lint |

---

## 3. 工作台总体架构

### 3.0 形态定义

```
┌─────────────────────────── Agent 控制台层（平台中立）────────────────────────────┐
│  人工介入点：loop 卡住 / 计划两次不过门禁 / 真机写操作确认                        │
│  多 Agent 并行：worktree 隔离 + CURRENT.md 占用登记 + 设备预约表                  │
│  复核方式：看验证产物（pcap/CDR/截图/soak jsonl/会话文档），不逐行读代码            │
├──────────────────────────────────────────────────────────────────────────────────┤
│  Loop 工程层：intake → 计划门禁 → 执行 → 逐级 gate → 证据 → 人工复核 → 合并 → 沉淀 │
│  二级 loop：agent 生成任务卡/提示词，同样过 atip gate prompt                       │
│  门禁固化流水线（§4.10）：捕获 → 台账 → 固化 → 防漏 → 节奏                        │
├──────────────────────────────────────────────────────────────────────────────────┤
│  统一验证层：atip CLI —— 唯一验证入口，--json 结构化 verdict，退出码即结论           │
├──────────────────────────────────────────────────────────────────────────────────┤
│  静态约束层：ruff 阻断集 / 架构测试 / import 禁令 / secret scan / 分阶段收紧        │
├──────────────────────────────────────────────────────────────────────────────────┤
│  代码库（花园）：模块边界 / API 设计 / 插件契约 / 问题类别持续消灭                  │
└──────────────────────────────────────────────────────────────────────────────────┘
```

五个子系统：**A 统一验证 CLI（atip）**、**B 门禁体系**、**C 代码园艺**、**D Loop 工程**、**E 信任度量**。

### 3.1 子系统 A：统一验证 CLI（`atip`）

目的：给所有 agent 一个共同语汇（C1）。**收编而非新建**——现有脚本变成 `atip` 的内部实现，旧入口保留为薄包装（过渡期），CI 脚本改为调用 `atip`。

关键设计点：

1. **每条命令输出统一 JSON verdict**（§4.2），退出码即机器可判结论（§4.3）。
2. **环境门控内建**：`IPPBX_RUN_LIVE_API_TESTS` / `IPPBX_RUN_LIVE_SIP_INTEGRATION` / `IPPBX_LOCAL_ASTERISK=181:15082` 等变量由 `atip env` 统一核验，live 类命令在环境不满足时返回 `blocked`（退出码 2），**绝不静默降级**——这符合仓库现有 SignalingTracePlugin "缺依赖明确失败，不伪造信令" 的原则。**CI 容器内（无服务/设备/密钥文件）live 类命令同样忠实报 blocked，不得崩溃或伪造 pass。**
3. **坑即封装**：例如"Playwright 必须从 web/ 目录运行"这一历史坑，`atip e2e` 直接封装正确路径，agent 不需要再知道这条规则。
4. **fail 必附首查指引**：每条失败输出带 `first_look` 字段，按 TESTING_POLICY §1.2 的"环境优先"顺序给出排查路径。
5. **密钥安全**：`atip` 从 `/etc/sysconfig/ippbx-test`（mode 600）读取凭据，任何子命令输出经脱敏检查。脱敏方法优先级：**已知密钥值精确匹配**（从密钥文件读值，扫描 verdict/artifacts 中是否出现该值）> 通用 regex 兜底（JWT/密码模式）。`secrets_scan` 字段报告扫描结果而非自报布尔（§4.2）。
6. **工具自身故障 ≠ 产品失败**：atip 崩溃/依赖缺失/输入非法分别落 error/blocked/invalid-input（§4.3），绝不混入 fail——否则违反环境优先原则。

实现形态（v1.1 定稿）：`scripts/atip`（bash 薄入口）+ 仓库根独立 `atip/` 包（Python，stdlib-only，避免污染 app 分层）。CI、pre-commit、Agent 工作流全部只调 `atip`。

### 3.2 子系统 B：门禁体系

把 TESTING_POLICY 的 L0–L5 落成**三级门禁**，每级都是一条 `atip` 命令（§4.4 矩阵）：

- **G-local（提交前，秒级～分钟级）**：`atip check` + 受影响范围的 `atip unit`。强制点 = **git hooks**（`core.hooksPath` 指向库内 `scripts/hooks/`，由 `atip hooks install` 统一安装——hooks 是 per-clone 的，每个 agent/每台机器/每个 worktree 来源都要装，含 Windows DSH 的本地 clone）。OpenCode 侧另加 `tool.hook("execute.before")` 拦截 `git commit/push` 要求新鲜 pass verdict，属纵深防御（附录 D）。
- **G-ci（push 后，CNB 流水线）**：`.cnb.yml` 两条流水线改为调 `atip check && atip unit --ci`（后端）与 `atip front all`（前端等价）；fail 即阻断合并。**能力边界（v1.1 P1-1）**：CNB 在 `python:3.12` / `node:22` 容器内执行，**无 Postgres/Redis/systemd 服务、无真实设备、无 `/etc/sysconfig/ippbx-test`**。因此 G-ci 只覆盖 **L0/L1 + 前端 unit/typecheck/build**；L2–L5 一律在 181 执行（systemd timer / OpenCode automation 夜间驱动，或人工），**不得**把 L2+ 排进 CNB 容器——那会永久 blocked，门禁被绕过（§6 风险 2）。未来若引入 self-hosted runner 再议。
- **G-human（真机/合并前，人工介入点）**：`atip live` / `atip e2e` / `atip soak` 的**产物复核** + 真机写操作确认。人只看产物和判据，不逐行读代码（C4）。

原则：**prose 规则只描述门禁怎么用，不重复门禁本身的内容**。门禁矩阵是唯一事实源，AGENTS.md 只保留指针。**强制点归属见 §1.3 补充原则：仓库层强制，平台接线兜底。**

### 3.3 子系统 C：代码园艺（问题类别消灭）

两个滚动机制：

1. **Backlog 滚动更新**（§4.5）：每一条历史坑、每一次 BUG 复盘、每一条被违反过的 AGENTS.md 硬规则，评估能否转成确定性检查；能转的进 Backlog，转不了的（需要真机判断、外部协调）才允许留在 prose。**入口与防漏由 §4.10 固化流水线保证**。
2. **分阶段收紧**（沿用现有 M3 模式）：新规则先 `--exit-zero` 报告统计 → 存量清零或建 noqa 基线 → 转阻断。不允许"一刀切新规则导致 CI 长期红"。**基线不是停车场**：基线条目必须挂修复任务或期限，`atip check` 输出基线燃尽（§4.10 元门禁 3）。

园丁职责（写给人的）：每次大变更合入前，扫一眼 agent 高频接触的目录（app/services/step_parser.py、app/capabilities/、web/tests/），把变通写法在下一个 agent 看到之前清除。

### 3.4 子系统 D：Loop 工程（agent 控制台工作流）

**一级 loop（agent 写代码）的标准节拍**：

```
1 intake      任务进入：引用需求项（F/N/CL）、范围、受影响模块
2 plan-gate   atip gate plan：任务卡完整性检查（§4.7），不过退回重写
3 isolate     git worktree 独立目录 + CURRENT.md 占用登记 + 设备预约（如涉真机/压测）
4 implement   编码；G-local 门禁随跑
5 verify      atip 逐级：check → unit → integration → (live/e2e 如适用)
6 evidence    会话文档 + 产物落 docs/testing/sessions/；atip evidence 校验
7 review      人工复核：只看 verdict + 产物；真机写操作需确认清理已完成
8 merge       Git 提交（COLLABORATION §6 约定）+ handoff 记录
9 compost     沉淀：bug_tracker / 经验库 / shared-knowledge-base / Backlog 候选
              ——必须产出"门禁评估"处置（§4.10），这是 compost 的强制出口
```

**二级 loop（agent 提示 agent）**：agent 生成的任务卡/提示词（docs/prompts/ 的产物）在进入执行前必须过 `atip gate prompt`——土豆姐的验证层咬住 Boris 的 loop 层（C5）。人退到"和协调者对话"的位置，但协调者的产出物有门禁。

**人工介入点收敛为三类**（其余情况一律看产物放行）：

| 介入点 | 触发条件 | 人做什么 |
|---|---|---|
| I1 loop 卡住 | 连续 N 次 BLOCKED 且排除路径已用尽 | 解除阻塞（设备/凭据/外部协调） |
| I2 方向分歧 | 计划门禁连续 2 次不过，或两 agent 结论冲突 | 裁决方向，改任务卡 |
| I3 真机写操作 | 任何对 PBX/IPPBX/TGW 的写 | 确认备份与恢复方案（G7 预约表联动） |

### 3.5 子系统 E：信任度量

| 指标 | 采集 | 目标 |
|---|---|---|
| 回滚率 | **口径（v1.1）**：git revert 提交数 + bug_tracker 中标记"回归"的修复数，÷ 合入数。只数 revert 会低估（fix-forward 不产生 revert），故两者并计 | <1%（土豆姐团队实测 0.5%，作为对标而非硬指标） |
| 门禁通过率趋势 | atip report 聚合 verdict JSON（不解析 markdown） | 随时间上升 |
| 问题类别消灭进度 | Backlog 完成数 / 总数 | 单调递增，新增坑 100% 评估转检查 |
| **已转类别复发数（v1.1 新增，最重要）** | 已转检查的问题类别再次出现同类事故 → 自动重开候选（§4.10 元门禁 2） | **0**。转化 100 条但同类坑还在踩，等于没转；此指标比转化总数更能说明信任基础设施是否有效 |
| AGENTS.md 膨胀速度 | **口径（v1.1）**：只数"硬性规则"节的条数 vs 转成检查的条数；资产索引/OCR 管理块等非规则内容不计入 | **每转一条，相应瘦身；膨胀即警报** |
| 证据覆盖率 | atip evidence 通过的 PASS 结论占比 | 100%（无证据不标 PASS 的机器化） |
| BLOCKED 中位时长 | sessions 记录 | 下降（环境问题在减少） |

---

## 4. 关键规格

### 4.1 `atip` 命令表（v1）

| 命令 | 对应层级 | 收编的现有入口 | 说明 |
|---|---|---|---|
| `atip env` | L0 前置 | scripts/check-env.sh | 服务/密钥文件/设备可达/固件版本体检；其余命令的前置依赖 |
| `atip check` | L0 | ruff 阻断集 + architecture tests + secret scan | 秒级静态门禁 |
| `atip audit` | L1 | pip-audit + secret scan + npm audit（best-effort） | 依赖/密钥门禁；工具或网络不可用→blocked，不伪造 pass（已落地 B16；`--web` 前端通道受镜像限制 B17） |
| `atip unit` | L1 | run-all-tests.sh、test-unit.sh | 单元（mock 允许范围按 TESTING_POLICY） |
| `atip front [unit\|type\|build\|all]` | L1 | web/ 的 vitest / vue-tsc / vite build | 前端等价门禁；node/npm/node_modules 缺失→blocked |
| `atip integration` | L2 | pytest tests/integration + closed_loop | 禁 mock 真实设备/SIP 行为；**仅 181** |
| `atip live` | L3 | verify_fix.py、verify_sip_manager.py、acceptance 套件 | 真机验收；环境门控不满足→blocked；**内建 lease 校验**（§4.8） |
| `atip e2e` | L4 | e2e_full_flow.py、web/ Playwright | 内建"从 web/ 目录运行"等坑的封装；涉真机写同样内建 lease 校验 |
| `atip soak` | L5 | soak_sip.py | 稳定性；长跑后台化（181 上 nohup/systemd-run，agent 定时查 jsonl）+ 需预约 |
| `atip gate plan` | loop 准入 | docs/prompts/（静态→机器校验） | 任务卡（YAML）完整性检查 |
| `atip gate prompt` | 二级 loop 准入 | — | agent 生成任务卡/prompt 的准入 |
| `atip gate case <file>` | 用例判断面准入 | `atip/case_gate.py`；docs/pbx 测试方案 §1.5 + 验收准则 §3.4 | JSON/Excel 用例库的预期结果/验证点/验证方式完整性；PBX 用例加查结构 ID、终端代称、接续场景、指标验收判据（B18；fail 阻断、warn 报告） |
| `atip gate backlog` | 固化流水线 | scripts/gate-audit.py（已收编；--scan/--baseline/--all） | §4.10 元门禁：处置审计/水位扫描+复发警报/基线燃尽 |
| `atip evidence <file>` | 证据质量 | TESTING_POLICY §5 模板 | 会话文档机器校验（§4.2） |
| `atip report [--since]` | 度量 | — | 聚合 verdict JSON，产出信任度量输入 |
| `atip lease <device> <action>` | 真机协调 | — | 设备预约原子锁（§4.8） |
| `atip hooks install` | G-local 强制 | — | 设 `core.hooksPath` 指向库内 scripts/hooks/，每 clone 一次 |

实现形态：`scripts/atip`（bash 入口）+ 独立 `atip/` 包（stdlib-only）。CI、pre-commit、Agent 工作流全部只调 `atip`。

**落地切片（v1.1）**：v1a = env/check/unit + verdict/退出码（已落地，见 §5.1）；v1b = integration/live/e2e/soak 收编 + hooks install；v1c = gate/evidence/lease/report。

### 4.2 JSON verdict 规范

所有命令 `--json` 时输出同一 schema（schema_version=1）：

```json
{
  "schema_version": 1,
  "atip_version": "0.1.0",
  "command": "atip live --suite acceptance",
  "gate": "L3",
  "verdict": "pass | fail | blocked | skip | error",
  "started_at": "2026-11-26T11:59:00+08:00",
  "duration_s": 412,
  "agent": "opencode",
  "git": {"head": "0455c3ae", "dirty": false},
  "env": {
    "host": "181",
    "services": {"ippbx-test-api": "active", "sip": "active", "worker": "active"},
    "devices": {"198.51.100.6": "reachable", "firmware": ".218"}
  },
  "summary": {"total": 13, "passed": 13, "failed": 0, "skipped": 0},
  "failures": [
    {
      "id": "BUG-FUNC-001",
      "first_look": "环境层已排除（设备可达/固件匹配）；复现步骤见 sessions/...；疑似产品缺陷，登记 bug_tracker"
    }
  ],
  "evidence": {
    "session_doc": "docs/testing/sessions/2026-11-26-1030-dsh-acceptance.md",
    "artifacts": ["docs/testing/sessions/assets/*.pcap", "assets/*.png"]
  },
  "secrets_scan": {"status": "clean | hits | not-implemented", "method": "known-value+regex", "hits": []}
}
```

v1.1 要点：

- `schema_version/atip_version/started_at/agent/git` 为**必填**——`atip evidence` 靠它们做 **verdict ↔ 会话文档 ↔ git HEAD 三方对账**（会话文档声称的 HEAD 必须与 verdict.git.head 一致，dirty 必须如实）。
- `verdict` 增加 **error**（工具自身故障），与 fail 严格区分（§4.3）。
- `secrets_scan` 是扫描结果对象，不是自报布尔；v1a 未实现时如实报 `not-implemented`。
- 原始 verdict JSON 随证据落 `docs/testing/sessions/assets/*.verdict.json`；`atip report` 只读 JSON，不解析 markdown。

`atip evidence <file>` 对会话文档做机器校验：必填字段齐全（Agent/时间/Git HEAD/环境/步骤表/结论/清理段）、证据路径真实存在、`git log` 能对上 HEAD、清理段非空（涉真机写操作时）、verdict-json 指针存在且三方对账通过。**把"没有证据不标 PASS"从 prose 变成检查**（缺口 G5）。

### 4.3 退出码约定

| 退出码 | 含义 | agent 的正确反应 |
|---|---|---|
| 0 | pass（含 skip：主动不测附原因） | 继续下一 gate |
| 1 | fail | 读 `failures[].first_look`，修复，重跑 |
| 2 | blocked（环境/门控不满足） | **不得**当作 fail 归因产品，也不得跳过；解除环境后重试或升级 I1 |
| 3 | invalid-input（如任务卡缺字段、参数错误） | 修正输入，不重试同输入 |
| 4 | **error（v1.1 新增：工具自身崩溃/内部错误）** | 属工具/环境层问题，**不得归因产品**；修工具或升级 I1。atip 内部异常必须捕获并落 error verdict，不得以裸 traceback 退出 |

### 4.4 门禁矩阵（v1.1）

| 层 | 命令 | 阻断级别 | 运行处 | 强制点 | 必备产物 |
|---|---|---|---|---|---|
| L0 | `atip check` | 阻断 | pre-commit + CNB CI | git hook + CI | verdict |
| L1 | `atip unit` | 阻断 | pre-commit(受影响范围) + CI | git hook + CI | pytest 报告 + 覆盖率 |
| L2 | `atip integration` | 阻断（关键流程 0 fail） | **181**（定时/手动；CNB 容器无服务，不得排入） | 181 定时任务 + 合并前人工核对 | 报告 + 服务日志 |
| L3 | `atip live` | **人工关卡 I3** | 181（预约设备） | atip 内建 lease 校验 + I3 | 操作记录/截图/CDR/DB 时间戳 |
| L4 | `atip e2e` | 阻断（安全子集）| 181（CI 容器无浏览器/设备） | atip 封装 + lease | 批次 ID + 报告 |
| L5 | `atip soak` | 合并前关卡 | 181 后台（nohup/systemd-run） | 预约 + 定时查 jsonl | soak jsonl + 资源曲线 |

沿用现有边界：L3/L4 涉真机部分禁 mock；写操作先备份、默认 dry-run、验证后交付。

### 4.5 问题类别消灭 Backlog v1

**机器可读事实源：`docs/gate_backlog.yaml`**（v1.1 落地）；下表为人类可读视图。来源：docs/automation_workflow.md §1 历史问题表、AGENTS.md 硬规则、bug_tracker 引用、SEC 清单、2026-11-26 评审。**每条都是"agent 犯过/会再犯的错"转确定性检查**：

| # | 历史坑 | 确定性检查形态 | 层级 | 状态 |
|---|---|---|---|---|
| B1 | `except Exception: pass` 静默吞异常（FUNC-013） | ruff `BLE` 阻断（已在 M3 收紧计划，按分阶段模式推进） | 静态 | 报告中→转阻断 |
| B2 | Repository 在 CRUD 内 commit 破坏事务原子性（DEBT-002） | 架构测试扩展：AST 检查 app/repositories/ 内禁止 `session.commit()` | 静态 | 待做 |
| B3 | mock 对象进入生产代码（FUNC-012） | import 禁令：`app/**` 禁止导入 `unittest.mock`（TID banned-api 或 import-linter 契约） | 静态 | 待做 |
| B4 | Playwright 必须从 web/ 运行（缓存副本冲突） | `atip e2e` 封装正确 cwd；根因封装替代注释提醒 | 验证入口 | 待做 |
| B5 | 账号/号码混用 → 403/404（SIP 历史坑） | 类型区分：`SipAccount` / `SipNumber`（NewType 或 dataclass），呼叫 API 签名强制 `caller_account=` / `callee_number=` | 架构/类型 | 部分已有（invite 参数已区分），补类型层 |
| B6 | 高频查询远程设备触发 sshd MaxSessions=1 | **（v1.1 扩展）两条路径都要覆盖**：① SshPlugin 内建节流器 + ControlMaster 连接复用（复用优先于限频）；② agent 按技能库直接 shell ssh/plink 的路径——runtime 包装脚本内建同样节流 + OpenCode shell hook 兜底。只改 SshPlugin 等于只 mechanize 了一半 | 架构 | 待做 |
| B7 | 前端枚举与后端不同步（caseOptions.ts） | 单一事实源：脚本从后端枚举生成前端 TS + CI drift 检查 | 静态 | 待做 |
| B8 | 测试只查 UI 元素不查数据（waitForResponse 缺失） | E2E 模板强制含 waitForResponse 断言段 + spec 校验脚本（无 waitForResponse/数据断言的 spec 报错） | 验证 | 待做 |
| B9 | 真实设备写操作无备份/清理 | 插件写操作 API 强制 backup_token 参数（类型层无法绕过）+ `atip evidence` 校验清理段非空 | 架构+验证 | 待做 |
| B10 | 命令注入（SEC-004 SIPp / SEC-005 SSH） | **（v1.1 更正）SEC-004/005 已于 2026-07-10 修复（参数正则/命令安全验证）**；剩余工作 = 参数白名单校验器加固 + security 标记测试套阻断，防回归 | 静态+验证 | 加固待做 |
| B11 | 测试代码 `time.sleep` 非确定性等待 | 自定义检查：tests/ 与 app/ 中 sleep 需附 `# wait-for:` 事件标记，否则报告→阻断。**合法 sleep（soak 节拍、SIP 定时器等待）走显式 allowlist**，先报告后阻断 | 静态 | 待做 |
| B12 | 密钥/私有配置入库（.env/.mcp.json/凭据） | `atip check` 内建 secret scan（已知密钥值精确匹配 + gitleaks 规则集兜底）+ pre-commit 钩子；**规则集覆盖 agent 配置模板**（现成反例：181 全局 opencode.jsonc 曾含明文 provider 凭据，应 {env:...} 引用） | 静态 | 待做 |
| B13 | （v1.1 新增）文档幻影引用/漂移：AGENTS.md OCR 块指向不存在的 .ocr/skills/SKILL.md；automation_workflow 写 flake8 而 CI 用 ruff | doc-lint：脚本校验 md 内相对文件引用存在；文档命令与 CI 实际工具一致性检查 | 静态 | 待做（Phase 0 先人工清理存量） |
| B14 | （v1.1 新增）真机排他资源无锁，markdown 预约表有并发竞态 | `atip lease` flock 原子锁 + TTL（§4.8） | 架构 | 待做 |
| B15 | （v1.1 新增）SIPp XML 不查 catalog 直接重写（AGENTS.md 规则 1 被违反过） | sipp-mcp catalog 查询前置 + 写 XML 前命中检查（cli-gate） | 验证入口 | 待做 |

**Backlog 维护规则**：见 §4.10 固化流水线——捕获是强制出口，处置三态封闭，转化三同步，防漏有元门禁。

### 4.6 验证产物与 artifact-first 复核

- 每次有意义的验证产物落 `docs/testing/sessions/`（含 assets/ 子目录），模板沿用 TESTING_POLICY §5 并补一节 `verdict-json` 指向 `atip` 原始输出（`assets/*.verdict.json`）。
- 人工复核（I 类介入点之外）= 打开会话文档 + 抽查产物：pcap 关键信令帧、CDR 比对结果、截图、soak 曲线。**不逐行读 diff**；diff 信任度由 G-local/G-ci 门禁背书。
- 产物脱敏：入 sessions/assets 的截图/日志经 `atip evidence` 脱敏检查（已知密钥值精确匹配优先，regex 兜底）。

### 4.7 Loop 门禁

**任务卡格式（v1.1）：YAML，机器可解析**，落 `docs/tasks/<id>.yaml`（markdown 说明可选附旁）。自由 markdown 无法可靠机检，故字段进 YAML：

```yaml
id: TASK-2026-11-26-001
requirement: [F104]          # 至少一个 F/N/CL 或等价清单编号
layer: L3                    # 层级声明
scope: [app/capabilities/, tests/integration/]   # 受影响模块，供圈定回归面
verify:                      # 要跑的 atip 命令序列与预期 verdict
  - {cmd: "atip check", expect: pass}
  - {cmd: "atip live --suite acceptance", expect: pass}
evidence:                    # 证据承诺
  artifacts: [pcap, cdr, screenshot]
  session_doc: docs/testing/sessions/2026-11-26-1200-opencode-acceptance.md
live_devices: [198.51.100.6]   # 涉真机 → gate 自动检查 lease 存在
```

`atip gate plan <file>` 机器校验上述五字段（需求映射/范围/验证命令/证据承诺/真机标记）。

`atip gate prompt`（二级 loop）：agent 生成的任务卡除上述外，额外校验"不与 docs/bug_tracker.md 中未关闭条目重复""不与 CURRENT.md 活跃目标冲突"——**v1.1 边界：只做 ID 级匹配**（任务卡引用的 bug ID / 目标 ID 比对），不做语义查重（v1 不建语义能力）。

**能力边界声明（v1.1）**：gate 校验的是**完整性，不是正确性**。过门禁 ≠ 方向正确；方向判断仍归 I2 人工裁决。不得把 gate plan 宣传成"方向保证"。

### 4.8 设备预约（真机排他资源）

**v1.1 定稿：锁的实体在 181 本地，git 只是台账。**

- **原子锁**：`atip lease <device> acquire` 用 flock（`/var/lock/atip-<device>.lock`）或 mkdir 原子操作获取，**读-改-写 markdown 表不构成锁**（两个 agent 可同时"拿到"同一台设备，git 合并冲突不是锁）。
- **TTL + 心跳**：预约带起止时间与心跳续租；过期自动回收，防 agent 崩溃后死锁。
- **台账**：`docs/device_lease.md` 表（设备、持有 Agent、起止、恢复方案）由 atip lease 同步写入，供人阅读与 handoff；**台账不是锁**。
- **范围（v1.1 扩展）**：涉真机**写操作**的 live/e2e 必须持预约；**soak 与 SIPp 压测同样独占设备状态，必须预约**。预约期间其他 agent 只读。
- **强制点**：lease 校验**内建在 atip live/e2e/soak 里**（无预约 → 退出码 2/3），不指望 agent 记得先跑 `atip lease`。真机写大多发生在 python 脚本内部，shell 命令模式匹配拦不住，所以强制必须在 CLI/插件 API 层。
- 与 COLLABORATION §3 的 git 工作副本占用登记并列：**git 副本与设备两条排他资源，都有登记，都不靠自觉**。

### 4.9 注释与错误信息政策

- **lint 的 msg 字段是"注释的正确家"**：规则名 + 根因 + 修复路径写进错误信息（先例：TID251 的 app.main 禁令）。新规则一律配可执行的 msg，不用行内注释解释"为什么非得这么写"。
- 行内注释政策：docstring（公共 API/协议语义）保留；"解释变通写法"的行内注释视为 Backlog 候选信号——出现即评估能否消灭该变通本身（土豆姐"注释滚雪球"机制的本地化）。
- 不全面禁注释（与项目现状兼容），但**每条 AGENTS.md/COLLABORATION 的 prose 规则必须标注：已转检查（条目号）/ 不可转检查（理由）**，防止 prose 无声膨胀。盘点台账：`docs/gate_prose_inventory.md`（Phase 0 产物，已落地初版）。

### 4.10 门禁固化流水线（v1.1 新增）

**问题**：门禁 lint 需要在开发和使用中不断积累；如果"评估能否转检查"只靠复盘时自觉填一步，它会退化成又一份靠自觉的文档——恰是这套设计要消灭的东西。

**机制本质**：让"门禁评估"成为现有流程的**强制出口**，并让评估结果本身**机器可审计**。形状与经验库"查重→脱敏→追加"、shared-knowledge-base 镜像流水线同构，是已验证模式的延伸。

#### ① 捕获：五个触发点，全部挂进现有流程

| 触发点 | 现有挂点 | 固化动作 |
|---|---|---|
| Bug 关闭 | bug_tracker 状态机（注意：实际表结构无"预防措施"列，**不追溯改表**） | 新关闭缺陷（日期 ≥ 约定生效日）必须在 gate_backlog.yaml 有处置：作为某条目 `sources` 出现（已转/可转），或登记 not-convertible 条目附理由。空着不许关单（审计报警） |
| 经验沉淀 | 踩坑记录四要素的"预防"字段（phone-test-capture / shared-knowledge-base） | 同一约定：预防字段必须回答"转成了什么检查/为什么转不了"。查重流程现成 |
| OCR 发现 | scripts/ocr-sync-findings.py 已自动写 bug_tracker | 同步时顺带生成 gate 候选（待评审态） |
| 重复失败 | atip verdict JSON | 失败指纹（命令+错误签名）出现 ≥2 次 → 自动生成候选 |
| prose 新增 | AGENTS.md diff | 加硬规则而无对应 backlog 条目/盘点标注 → CI 报告（膨胀警报） |

捕获源包含 **shared-knowledge-base 经验池**（镜像 cron 每小时送达 181），不只本仓库。

**关键纪律：写类别，不写实例。**"三方通话用了 MagicMock"是实例，"mock 进入生产代码"才是类别（B3）。多个事故归并同一类别；写入前查重（复用经验库纪律）。

#### ② 台账：机器可读，三态封闭

`docs/gate_backlog.yaml`（已落地）：每条含 id、class（类别一句话）、sources（事故 ID 列表）、form（lint/arch-test/type/cli-gate/mechanism/doc-lint）、layer、disposition、check_ref/reason。

处置只有三态：**converted（已转）/ convertible（可转待排期）/ not-convertible（不可转+理由）**——不允许第四种"忘了"。每个坑必须落到三态之一，这是元门禁可审计的前提。

#### ③ 固化：转化 SOP，让"转一条"便宜且 uniform

每种形态有固定配方：ruff select+msg / tests/architecture/ AST 测试 / NewType / atip 子命令 / 插件机制 / doc-lint 脚本。一律走 M3"报告→基线→阻断"。两个要点：

- **知识搬进 lint msg**：规则名+根因+修复路径写进错误信息。检查本身会教下一个 agent——知识从 prose 变成可执行且自解释的东西，这才是"固化"。
- **转化完成 = 三件事同时发生**：检查上线 + 对应 prose 瘦身留指针 + backlog 置 converted。缺一件不算完成。AGENTS.md 膨胀指标由此闭环。

#### ④ 防漏：三个元门禁（机制自己也要有门禁）

1. **入口漏**：已关闭 bug / 新经验条目无处置 → 报告。（v1a：scripts/gate-audit.py）
2. **已转类别复发** → 最强信号：检查有洞或出现新变体，自动重开候选；度量目标复发数=0（§3.5）。
3. **基线停滞**：noqa/存量报告数长期不降 → M3 卡在"报告"阶段，基线变停车场。基线条目必须挂修复任务或期限，`atip check` 输出基线燃尽。燃尽计划见 `docs/gate_baseline_plan.md`；计量用 **ruff_total + noqa 合并值**，防止“改成 noqa 假装下降”。

#### ⑤ 节奏：轻评审 + 水位扫描

- 每周 15 分钟 triage（人或 lead agent）：待评审候选按 复发次数×代价×可转性 排序，定 转/排期/不转。
- 水位扫描自动化（复用 mirror cron 模式）：定期扫水位之后的新关单/新经验/新 OCR 发现，agent 辅助提炼候选、追加为待评审，**永不自动转化**——转化必须过评审和 M3。**已落地（2026-11-26）**：`scripts/gate-audit.py --scan/--baseline`（`atip gate backlog` 收编）；181 cron 每日 06:00 扫描、每周一 06:10 全量（flock 防并发）；水位/基线状态在 `/var/lib/atip/gate_state.json`（本地，不入库），日志 `/var/log/atip-gate-monitor.log`。

#### 最小 v1（已落地，见 §5.1）

一条约定（bug_tracker 门禁处置指针）+ 一个脚本（gate-audit.py，报告模式先行）+ 一份台账（gate_backlog.yaml，B1–B17）+ 一份 prose 盘点（gate_prose_inventory.md）。水位扫描 cron 已补（2026-11-26）。

---

## 5. 路线图与起步顺序

> 土豆姐的收束立场作为排序依据：**如果内层编码循环本身在制造垃圾，自动化只会以更高的成本制造更多垃圾。先修代码库、静态约束和验证，再谈规模化。**

| 阶段 | 内容 | 完成判据 | 预估 |
|---|---|---|---|
| **Phase 0 内循环体检** | 全量跑现有脚本建立基线；盘 AGENTS.md/COLLABORATION 每条 prose 规则能否转检查（gate_prose_inventory.md）；确认 Backlog v1；**清理幻影引用存量（G10/B13：OCR 块指向、flake8→ruff 漂移）** | 基线 verdict 落 sessions；Backlog v1 评审通过；盘点表覆盖全部硬规则 | 1 周 |
| **Phase 1 atip 落地（v1.1 切片）** | **1a**：env/check/unit + verdict/退出码（纯包装，零风险）；**1b**：integration/live/e2e/soak 收编 + hooks install + CI 切换；**1c**：gate/evidence/lease/report | 任一 agent 用 `atip` 一条命令得到机器可判结论；G-local/G-ci 强制点生效 | **1a/1b/1c 已落地（2026-11-26）**；前端等价命令 `atip front` 已落地 |
| **Phase 2 消灭 + 收紧** | Backlog 逐条落地，按 M3 分阶段模式转阻断；secret scan 上线；固化流水线水位扫描自动化 | B1–B15 全部"待做"清零或排期；元门禁三警报上线 | 持续 |
| **Phase 3 loop 并行化** | 设备预约原子锁 + `atip gate plan` 强制 + worktree/占用登记流程固化；人工介入点收敛为 I1–I3 | 两个以上 agent 真机场景并行无互相污染 | 2–3 周 |
| **Phase 4 度量与二级 loop** | `atip report` 信任度量看板；`atip gate prompt` 上线（agent 生成任务卡进 loop） | 回滚率/证据覆盖率/已转类别复发数/AGENTS.md 膨胀速度有数字且向好 | 持续 |

**明确不做的**：自研 agent 控制台 UI（现有 DSH Web GUI / 各 agent 自带会话管理已覆盖"多会话状态与介入点"的需求——见附录 A/D 映射）；为生成速度优化任何环节。

### 5.1 落地状态快照（2026-11-26，OpenCode）

| 项 | 状态 | 路径 |
|---|---|---|
| 设计 v1.1 修订 + 登记 | 本次提交 | docs/design/workbench-design-autotest-for-ippbx.md、docs/README.md |
| 门禁台账（B1–B15 种子） | 已落地 | docs/gate_backlog.yaml |
| 处置审计脚本（报告模式，M3） | 已落地 | scripts/gate-audit.py |
| bug_tracker 门禁处置约定 | 已落地 | docs/bug_tracker.md（约定节，不追溯历史） |
| prose 规则盘点（Phase 0 产物初版） | 已落地 | docs/gate_prose_inventory.md |
| atip v1a（env/check/unit + verdict + 退出码 0/1/2/3/4） | 已落地 | scripts/atip、atip/ 包 |
| 回归测试 | 已落地 | tests/test_gate_audit.py、tests/test_atip_verdict.py、tests/test_atip_phase1b.py |
| atip v1b：integration/live/e2e/soak 收编（门控+lease 内建） | 已落地（2026-11-26 第二轮） | atip/cli.py；真机执行属 G-human，单测只验 blocked/门控路径 |
| atip lease 原子锁（mkdir+TTL+台账生成） | 已落地（B14 已转） | atip/lease.py、docs/device_lease.md |
| atip hooks install + G-local pre-commit | 已落地并在 181 主 checkout 安装 | scripts/hooks/pre-commit（core.hooksPath） |
| CI 切换（backend-checks.sh 阻断段 → atip，报告段/90% 门槛保留） | 已落地 | scripts/ci/backend-checks.sh |
| atip v1c：gate plan/prompt（YAML 任务卡）+ evidence + report | 已落地 | atip/plan.py、atip/evidence.py、atip/report.py |
| B13 flake8→ruff 漂移清理 | 已修（OCR 幻影引用剩 ocr init 侧处理） | scripts/ci-pipeline.sh、docs/automation_workflow.md |
| COLLABORATION 设备预约/G-local/evidence 指针 | 已补 | COLLABORATION.md §3/§4 |
| 技术栈针对性门禁（Python/SIP/前端/迁移/密钥/依赖） | 已执行（2026-11-26） | sessions/2026-11-26-1300-opencode-techstack-gates.md；依赖 8 类漏洞清零（PyJWT 迁移 + pip 26.3） |
| 依赖/密钥审计 `atip audit` | 已落地（B16）；前端 `--web` 受镜像限制（B17） | atip/audit.py、tests/test_atip_audit.py、每周 cron |
| M3 基线燃尽计划 | 已建立（2026-11-26） | docs/gate_baseline_plan.md；已修 6 项 518→512；合并计量 ruff+noqa |
| 水位扫描 cron + 元门禁 2/3（复发警报/基线燃尽） | 已落地（2026-11-26） | scripts/gate-audit.py --scan/--baseline；cron 每日/每周；atip gate backlog 收编 |
| 前端等价 atip 命令 | 已落地（2026-11-26） | atip/front.py；atip front unit/type/build/all |

---

## 6. 风险与边界

1. **live 依赖真实环境可用性**：PBX admin 密码（.218 升级变更）、registrar 权威切换等人工事项不解决，atip 只能忠实报 blocked。工作台不制造虚假 pass。
2. **存量收紧节奏**：新阻断规则一律走"报告→清零→阻断"，避免 CI 长期红导致门禁被绕过。**基线停车场由元门禁 3 防**（§4.10）。
3. **本设计不改变方案 A**：Git 事实源 + 181 受控执行不变；SMB 挂载仍只读；DSH Windows 仍本地 clone + SSH。
4. **转述材料的边界**：Boris 部分取的是结构性判断（loop 分级、验证面、治理问题），未当作逐字引用；不据此设计具体工具，只据此设计"必须存在的东西"。
5. **（v1.1 新增）强制边界**：OpenCode hooks/permissions 只保护 OpenCode 会话；DSH/Assistant/Workbench 不受其约束。跨 agent 强制本体 = git hooks + CNB CI + atip 内建校验。任何"已在 OpenCode 接线"的表述不得被理解为全 agent 强制。
6. **（v1.1 新增）gate 能力边界**：gate plan/prompt 查完整性不查正确性；方向错误仍靠 I2。不得以"过门禁"替代方向评审。

---

## 附录 A：DSH 能力映射（可选底座，设计本体平台中立）

| 工作台概念 | DSH 现成能力 | 说明 |
|---|---|---|
| Agent 控制台（多会话状态/介入点） | DSH 多会话 Web GUI + subagent + send_message/list_agents | 不自研 UI |
| 长跑验证（soak 24h） | run_in_background + job_output/job_kill | soak 2878/2878 已验证该模式；181 侧优先 nohup/systemd-run，agent 只定时查 jsonl |
| 定时回归 | schedule_create 夜间 `atip unit && atip integration` | 经典 cron 替代；integration 仅 181 |
| 并行验证扇出 | workflow / subagent 并行 + 各自 worktree | 配合设备预约 |
| 上下文交接 | CURRENT.md + handoff sessions（compress 支持超长会话） | 方案 A 不变 |
| 本文档所在侧 | DSH Windows：本地 clone + SSH 181 执行 | SMB 只读 |

其他 Agent（Workbench / Assistant / OpenCode）映射同一套 `atip`：CLI 是平台中立的公共语汇，这正是选 CLI 而非 UI 作为工作台核心的原因。OpenCode 接线见附录 D。

## 附录 B：与现有文档的关系（登记指引）

- 本设计入库路径：**按实际文件名登记** `docs/design/workbench-design-autotest-for-ippbx.md`（遵循 docs/README"不移动旧文件"规则；v1.0 曾建议改名 workbench-design-v1.md，作废，避免幻影路径），已在 docs/README.md"设计与决策"表登记。
- 与 COLLABORATION.md：补充而非替代——§3 增加"设备预约"引用；§4 证据要求改为 `atip evidence` 机器校验（Phase 1c 后）。
- 与 AGENTS.md：Phase 0 产出"每条硬规则的转检查状态标注"（盘点表 gate_prose_inventory.md 先行，AGENTS.md 本体只留指针）；后续修订只删不加（转成检查的规则移除原文，留 Backlog 条目号指针）。OCR 管理块保持原样（由 ocr init 管理），其幻影引用问题按 B13 处理。
- 与 docs/prompts/：五份提示词模板补"任务卡字段"段，与 `atip gate plan` 校验字段（YAML）一致。
- 与 docs/bug_tracker.md：新增"门禁处置约定"节（2026-11-26 起生效，不追溯历史条目）；处置台账在 gate_backlog.yaml，不改表结构。

## 附录 C：材料 → 设计条目对照（可追溯性）

| 材料约束 | 落点 |
|---|---|
| 自定义 CLI 是 agent 共同语汇（土豆姐） | §3.1 atip、§4.1 命令表 |
| 结构化结果让 agent 自判（土豆姐） | §4.2 JSON verdict、§4.3 退出码 |
| "修 agent = 转确定性检查，不加 rules 行"（土豆姐核心句） | §1.3 总原则、§4.5 Backlog、**§4.10 固化流水线（操作化）**、§4.9 prose 膨胀控制 |
| 禁用误用 API / 目录边界 lint / 注释用 lint 替代（土豆姐三手段） | B3/B5/B6（禁用）、TID251+架构测试（边界）、§4.9（注释政策） |
| 验证是 agent 正常工作流：运行时/属性/形式化（土豆姐） | §3.2 三级门禁、§4.4 矩阵；属性测试候选：SIP 字段异常 71 例可抽属性化 |
| 审查退化为看验证产物（土豆姐 + Boris） | §4.6 artifact-first、§3.4 介入点 I1–I3 |
| Feature maps（土豆姐） | 已有 8 插件表（README）+ test_scenarios/ + 测试边界文档（TESTING_POLICY）即事实上的 feature map；`atip gate plan` 的需求映射字段强制引用 |
| 界面 = agent 控制台而非编辑器（Boris，转述） | §3.4 loop 节拍 + 附录 A/D 映射（不自研 UI） |
| Loop 的产物需要验证面（Boris，转述） | §4.7 gate plan / gate prompt |
| 规模化前提是信任基础设施、内置回滚与人工关卡（Boris，转述） | §3.5 度量（回滚率、复发数）、§4.8 预约、I3 人工关卡 |
| 先修内循环再自动化（土豆姐收束） | §5 Phase 0 起步顺序 |
| 形式化验证（TLA+/Lean，土豆姐） | 未纳入 v1——本项目已有属性测试基础（SIP 消息/字段异常 108 例：37+71，已核实），列为 Phase 4 后评估项；不为了形式化而形式化 |

## 附录 D：OpenCode 接线（v1.1 新增，181 实测 v2.4.1）

**定位：纵深防御，不是强制本体**（§1.3 补充原则、§6 风险 5）。仓库内接线放 `.opencode/`（待建），全局配置仅放个人偏好。

| 工作台概念 | OpenCode V2 机制 | 说明 |
|---|---|---|
| atip 统一入口 | shell 直调；可选注册为插件自定义 tool（ctx.tool.transform） | verdict JSON 直达模型 |
| G-local | git hooks（跨 agent 本体）+ 插件 ctx.tool.hook("execute.before") 拦 git commit/push 要求新鲜 pass verdict | 双层 |
| I3 真机写确认 | permissions 规则 ask/deny（粗粒度兜底）+ ctx.permission.hook("evaluate") 动态查 lease 后放行/拒绝 | shell 模式匹配是 best-effort（官方文档明示），精确强制在 atip 内建 |
| B4 Playwright cwd | ctx.shell.hook("create.before") 改写 cwd/env/timeout | 坑被机制消灭 |
| soak/夜间回归 | 181 nohup/systemd-run + automation 定时任务查 jsonl | 长跑不依赖 agent 会话存活 |
| worktree 隔离/并行 | 内建 worktree 工具 + session.move + subagent | 现成 |
| 二级 loop | subagent 生成任务卡 → /atip-gate-prompt command 校验后准入 | 现成 |
| loop 节拍 | .opencode/skills/atip-loop/SKILL.md + 自定义 agents（plan 模式自带禁编辑） | 待建 |

permissions 示例（项目级 opencode.jsonc，示意）：

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "permissions": [
    { "action": "read", "resource": "/etc/sysconfig/*", "effect": "deny" },
    { "action": "shell", "resource": "git push --force*", "effect": "deny" },
    { "action": "shell", "resource": "git reset --hard*", "effect": "deny" },
    { "action": "shell", "resource": "ssh *", "effect": "ask" }
  ]
}
```

注意：全局 `/root/.config/opencode/opencode.jsonc` 的 provider.options 存在明文凭据（位置已登记 shared-knowledge-base），应改 `{env:...}` 引用——B12 的现成反例。
