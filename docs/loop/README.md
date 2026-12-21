# Loop 开发契约与运行手册（Loop v1）

> 设计依据：[docs/design/loop-dev-design-20261216.md](../design/loop-dev-design-20261216.md)（v2，草案）。
> 本目录是 loop 的**机器可校验契约**：`docs/loop/schemas/*.schema.json` 与 `docs/loop/README.md`。
> 运行时数据目录在 181 的 `/opt/loop/`（不在 git 内）；本目录只有契约与说明。

## 1. 角色

| 角色 | 位置 | 职责 | 不做 |
|---|---|---|---|
| **外环 QA（发现/复测）** | Windows 本机 DSH（Playwright MCP，工作区=`\\198.51.100.8\opt\AutoTestForIPPBX`） | 对 `http://198.51.100.8:8888/` 做只读实测；写问题单/复测/轮次到 `/opt/loop/inbox`；触发 `tick --once` | 不改业务代码、不 commit/merge/push、不部署、不持 lease、不碰真机 |
| **节拍器与门禁（内环编排）** | 181 的 `scripts/loop`（`loopctl` 包） | 校验/分诊/入队/写窗口/调 opencode/门禁/选择性部署/证据/回执/状态机 | 不替 QA 判定复测 pass |
| **修复执行者（内环 Fix）** | 181 的 `opencode run --auto --format json`（代码修复/迭代用 Go 套餐 `opencode-go/deepseek-v4.1-flash`；非代码杂活用 OpenRouter 免费 `omniroute/stealth/openrouter/free`） | 在隔离 worktree 内按任务卡与问题单修复；写 `result.json` | 不部署、不改 allowlist 外路径、不改 docs、不直接操作 master |
| **人工/负责人** | 人 | 审批窗口/扩展范围、`close/retry`、争议裁决、`--push` | — |

> **模型路由（D16）**：`config.fix.opencode.model` = `opencode-go/deepseek-v4.1-flash`（Go 套餐，只用于 `opencode run` 的代码修复/迭代）；`config.chore.model` = `omniroute/stealth/openrouter/free`（OpenRouter 免费模型，供 `role="chore"` 的非代码杂活使用）。**部署、门禁、e2e、证据、回执、分诊全部是确定性脚本，不经过任何 LLM**；`opencode run` 只有 fixer 这一处调用，实际模型记录在 `state.runs[<run>].model` 与会话证据的 `- Agent/模型：` 行。

## 2. 目录（181 `/opt/loop`，`scripts/loop init` 创建）

```
/opt/loop/
  inbox/                  DSH 写入：<round>/{round.json,issues/<local_id>/,retests/<LOOP-NNN>/}
  outbox/
    release.json          当前部署版本（release_git / built_at / dist_sha256）
    pending.md            待处理队列与 blocked 原因（只读视图）
    receipts/<LOOP-NNN>.json   回执（只读视图；canonical 在 state/state.json）
    rounds/<round>/       已处理轮次（含 id_map.json）
  state/
    config.json           配置（写窗口/opencode/安全集/token 来源；不含凭据）
    state.json            唯一事实源（轮次/问题/状态/run 计数）
    history.jsonl         状态转移审计
    loop.lock / window.json / paused.json
    qa_token               短时 QA token（0600，仅 root 可读；DSH 只 scp 不 cat）
  runs/<run_id>/          prompt.md、opencode.ndjson、result.json、各 verdict、phase.json
  worktrees/<run_id>/     修复 worktree（每 run 一个分支 loop/<run_id>）
  rejected/rounds/        校验失败的轮次（原样保留，供人工取证；内容不进入 prompt/日志）
  archive/rounds/         已处理轮次目录（原样保留，含 round.json 与 evidence）
```

> worktree 内 `web/node_modules` 与 `venv` 是指向宿主仓库的符号链接，二者与 `web/dist` 一起写入共享 `.git/info/exclude`（`.gitignore` 同步忽略 `web/node_modules`、`web/dist`），不会被 `git add -A` 或 fixer diff 带入提交。

## 3. 契约（schema 见 `schemas/`）

| 文件 | 写入方 | 说明 |
|---|---|---|
| `issue.json` | DSH | 一问题一单；`local_id` 轮内唯一；`tester ∈ {dsh-win, trae-cn, human}`；可选 `source_hints`（`file:line`，≤10，仅线索） |
| `round.json` | DSH | 轮次报告（先 `.tmp` 再 rename）；`status=completed` 才收；`issues`/`retests` 与目录一致；`release_git` 记录被测版本 |
| `retest.json` | DSH | 仅 `fixed_pending_retest` 可复测；`release_git` 必须等于当前 `outbox/release.json` |
| `result.json` | opencode | `disposition ∈ {fixed, not_a_bug, not_reproducible, env_issue, test_issue, duplicate, blocked, needs_human}`；`fixed` 时 `files` 必须与实际 diff 完全一致（`web/`、`app/`、`tests/`） |
| `receipt.json` | loopctl | `outbox/receipts/<LOOP-NNN>.json`；`status ∈ {queued,in_progress,blocked,rejected,duplicate,fixed_pending_retest,reopened,closed,not_a_bug,env_issue,test_issue,needs_human}` |
| `release.json` | loopctl / `scripts/loop_deploy.py` | 当前部署版本；DSH 复测必须核对 |

通用约束：`schema_version: "1.0"`；顶层未知字段拒绝（`additionalProperties: false`）；`evidence` 每项为问题/复测目录下 `evidence/` 内相对路径的常规文件（禁 symlink/路径穿越），扩展名 `png/jpg/jpeg/webp/txt/json/log`，单文件 ≤10MB、每单 ≤20 个、总量 ≤50MB。**凭据/密钥禁写**：校验命中即整件移 `rejected/` 并标 `rejected`（`secrets_suspected`），内容不进 prompt/日志。

## 4. 命令面（`scripts/loop`）

```
scripts/loop init                              # 建 /opt/loop 结构 + 默认 config/state/release（幂等；不覆盖已有状态）
scripts/loop validate [--round ID] [--json]     # 只读校验 inbox 中轮次；不移动文件
scripts/loop status [--json]                    # 队列/窗口/lease/release/最近 run
scripts/loop tick [--dry-run] [--json]         # 校验→分诊→复测→（窗口内）修复→门禁→合并→部署→e2e→证据→回执（`--once` 兼容保留；默认即处理一轮）
scripts/loop window open --ttl 90m --reason "..." | window close
scripts/loop pause [--reason ...] | resume
scripts/loop retry LOOP-NNN --reason "..."      # 重置失败计数并回 queued（人工）
scripts/loop close LOOP-NNN --reason "..."      # 人工关闭（恢复项：人工 retry）
scripts/loop show LOOP-NNN [--json]
scripts/loop qa-token [--ttl 30m] [--revoke]    # 生成/吊销 QA 短时 token（只打印 path/expires_at）
scripts/loop install-timer [--enable|--dry-run] # 可选 systemd timer（loop-tick 每 15 分钟 + loop-prune 每日 04:30；默认只写 unit，不 enable）
scripts/loop prune [--apply] [--keep-runs N] [--keep-days N] [--keep-snapshots N]  # 保留策略清理（默认 dry-run，只预览；--apply 才删除）
```

退出码沿用 atip：`0` pass / `1` fail / `2` blocked / `3` invalid-input / `4` error；`--json` 输出 `{command, verdict, exit_code, summary, steps[], failures[]}`。`tick` 的人类输出为摘要 + blocked 原因。

### 写窗口与互斥（自动判定）

`tick` 仅在全部条件满足时进入修复：`state/paused.json` 不存在；当前时间在 `config.write_windows` 内或存在未过期 `state/window.json`（`window open`）；`state/loop.lock` 可拿；`git status --porcelain` 干净；`docs/handoff/CURRENT.md` 顶部无其他活跃占用（以 `loop` 自己的占用行为例外）；无进行中 run。

关于 **lease**：默认仅当 `config.lease_guard` 为 `any` 时，任何活跃 lease 都阻止进入修复；为 `live`（默认）时，只阻止「活跃 lease 设备 ∩ 任务卡 `live_devices` 非空」或「本轮修复影响 `app/protocol/sip`、`scripts/sip_*`、`scripts/deploy.sh` 等 SIP/真机路径」。**Loop 自身从不申请/持有真机 lease，也从不操作真机**；`scripts/loop_deploy.py` 只部署 `web` 组件（`app/` 需人工 I3 批准，见 D4），从不调用 `scripts/deploy.sh`、从不重启 `ippbx-test-sip`。

**R-01 窗口期（≤ 2026-12-17 10:50 CST）**：只允许 web-only loop（`web/` + `docs/`）；禁止 `app/` 改动、后端重启、migration、.66 真机操作。由 `config.r01_guard_until`（默认 `2026-12-17T10:50:00+08:00`）与 `core.r01_guard_active` 执行：未到截止时间、检测到活跃 `r01_soak_window.py` 进程或 `.66` 活跃 lease 时，允许目录收缩为 `fix.r01_allow_dirs=["web/"]`，`app/` 类改动直接判 attempt 失败。

### 一次修复轮（tick 内环）

1. 选 `queued`/`reopened` 最高优先级 issue；在主树写任务卡临时件 `runs/<run>/card.prompt.yaml` → `atip gate prompt`（reopened 时若主树已有同 ID 卡，跳过 `gate prompt` 撞车检查，`gated` 标志保留）；任务卡 `docs/tasks/LOOP-NNN.yaml` 在 fixer 结果校验通过后写入 worktree，随 fix commit 一并提交。
2. `git worktree add /opt/loop/worktrees/<run> -b loop/<run> <pre_sha>`；`web/node_modules` 符号链接到宿主；`web/dist` 不链接（构建在宿主 master 上做）。
3. prompt = `docs/prompts/loop-fixer.md` + 运行信息 + 不可信问题单 DATA 块（含 `source_hints` 仅作线索）。
4. `cd <worktree> && timeout <config.fix.timeout_s> opencode run --auto --format json --model <config.fix.opencode.model> --title "loop <LOOP>" --file <prompt> <消息>`（`--model` 缺省即 `opencode-go/deepseek-v4.1-flash`；模型由 `loopctl/core.opencode_model` 按角色解析），`result.json` 由 fixer 写到 `runs/<run>/result.json`（prompt 给绝对路径）。
5. 校验 `result.json` + diff allowlist + 测试弱化检查（不得删除测试文件、`test(`/`def test_*` 用例数不得减少、不得新增 `skip/xfail/only`；允许改写断言适配新行为）+ `git diff --check`。
6. worktree 门禁（`ATIP_AGENT=loop-opencode`，`--json` 落 `runs/<run>/<slot>.verdict.json`）：`atip check`、`atip unit`；`web/` 有改动再 `atip front all`。任一 fail/blocked → attempt 失败，写 `feedback.md`，重试用尽 → `blocked/needs_human`。
7. worktree 内 commit（含 `docs/tasks/LOOP-NNN.yaml`），主树 `git merge --ff-only loop/<run>`。
8. 选择性部署 `scripts/loop_deploy.py --git <fix_sha> --prev-sha <pre_sha> --components web`（快照 `web/dist` → 构建 → 写 `web/dist/loop-release.json` → 健康检查 `http://127.0.0.1:8888/` 与 `/health` → 更新 `outbox/release.json`）。失败自动回滚（reset `pre_sha` + 恢复 dist）。
9. 部署后 e2e：`atip e2e --web --json --spec ...`（`ATIP_AGENT=loop-opencode`），先安全只读集（`config.e2e.safe_specs`）再受影响 spec；token 由 loopctl `POST /api/auth/login` 放环境变量，不落盘、不打印。
10. 证据：verdict 复制到 `docs/testing/sessions/assets/`；生成 `docs/testing/sessions/<YYYY-MM-DD-HHMM>-loop-opencode-LOOP-NNN.md` 并 `atip evidence` 必须 pass；更新 `docs/bug_tracker.md` Loop 行（`待修复`→`待复测`）与 `docs/handoff/CURRENT.md` 顶部；docs commit（pre-commit `atip check`）。
11. 写回执 `fixed_pending_retest` + `state.json`；移除 worktree/分支；保留 runs；window 不自动关闭（`scripts/loop window close` 人工关闭）。证据/文档步骤失败时自动回滚部署与主树（`git reset --hard <pre_sha>` + 恢复 dist + 撤销文档/证据文件）并进入 attempt 重试。

DSH 复测 pass 后下一 tick：`closed` + `docs/bug_tracker.md` 状态「已修复」+ 结论 + CURRENT + docs commit；**不自动 push**（D10；负责人确认后 `git push`）。

**DSH 如何得知该复测**（pull 模式，无主动推送；DSH 每轮或由负责人提醒时查）：`/opt/loop/outbox/pending.md` 的 `## 待 DSH 复测（fixed_pending_retest）` 分组（带核对 `release_git` 提示）、`outbox/receipts/<LOOP>.json`（`status=fixed_pending_retest`、`fix_commit`、`release_git`）、`outbox/release.json`、`scripts/loop status --json`（`pending_retest` 字段与「待 DSH 复测：…」步骤行）、`scripts/loop show <LOOP>`、`docs/bug_tracker.md` §7 与 `docs/handoff/CURRENT.md` 顶部块；复测轮次写回 `inbox/` 后由 DSH/负责人执行 `scripts/loop tick` 收拢为 `closed`。

## 5. DSH 侧操作要点

- 工作区（SMB）**只读源码**；所有 loop 写入走 `ssh`/`scp` 到 `/opt/loop`；不 `git add/commit/checkout/reset/clean`；不改仓库任何文件；QA 用独立 DSH 会话。
- 认证：`scripts/loop qa-token`（root，写 `/opt/loop/state/qa_token` 0600，只打印路径/过期时间）→ DSH `scp` 到本机临时文件 → `mcp__playwright__browser_run_code_unsafe` 在 Node 侧读文件并注入 `localStorage.ippbx_access_token`；做完删除本地文件；**token 不进上下文、issue、证据、日志、截图、prompt**。
- 证据：截图先落本机允许根；Playwright MCP 的截图默认落在 DSH profile 目录（如 `%USERPROFILE%\.dsh\profiles\desktop\`），需复制到临时目录再 `scp -r` 到 181 inbox；不要把证据写进仓库。JSON 用无 BOM UTF-8 写入（loopctl 已容忍 BOM，但 `client` 必须是对象而非字符串）。
- 触发：`ssh root@198.51.100.8 'cd /opt/AutoTestForIPPBX && scripts/loop tick --once'`；tick 不满足窗口/lease/脏树会返回 blocked 原因，不绕过。
- 只读安全集：`web/tests/simple-test.spec.ts`、`signaling-trace.spec.ts`、`system-logs.spec.ts`、`system-settings.spec.ts`、`report-center.spec.ts`、`flow-slot-insertion.spec.ts`（`atip e2e --web` 在 181 跑）；写数据/触发真实执行（`test-case-list` 写数据、`execution-monitor`、`full-flow`）默认不跑（D11）。

## 6. 退出/失败语义

- 校验失败：轮次/问题移 `rejected/`，不进入 prompt；DSH 重提脱敏后的新单。
- 环境/前置不满足（窗口、lease、脏树、服务未起、token 失败）：`blocked`，不是产品 fail；`outbox/pending.md` 写原因。
- 修复 attempt 失败：`feedback.md` 重试；用尽 → `blocked/needs_human` + 证据；人工 `retry`。
- 非 `fixed` disposition：不自动关闭产品缺陷，转 `needs_human`（v1）。
- 回滚：部署/ e2e/ 证据失败 → `git reset --hard <pre_sha>` + 恢复 `web/dist` 快照 + 写回旧 release（`scripts/loop_deploy.py rollback --snapshot <snap> --prev-sha <pre_sha> --reset-git` 可手工演练）；v1 不重启任何服务（`web` 组件不需要 reload nginx）；记录 verdict。

## 7. 实测记录与已知限制（2026-12-16）

- **真实闭环**：轮次 `L20261216-01`（DSH Playwright MCP 实测 13 个路由）报 2 个问题；`tick` 修复 `LOOP-002`（system-settings.spec 断言漂移，fix `52cf0cc8`）与 `LOOP-001`（favicon 404，fix `2c8aa0d9`，run-006）；复测轮 `L20261216-02` 两单 pass → `closed`。证据见 `docs/testing/sessions/2026-12-16-2257-loop-opencode-LOOP-002.md`、`2026-12-16-2330-loop-opencode-LOOP-001.md`。
- **失败与修复记录（loop 自身）**：run-001 unit 门禁因 worktree 无 `venv` 失败（`tests/test_atip_flow.py` 4 项）→ 链接 `venv`；run-002 因 fixer 误建 `web/dist` 文件（未列入 result.files）被拒 → `.gitignore`/exclude 忽略 `web/dist`；run-004 因主树脏被合并守卫拒绝（提示已补脏文件列表）；run-005 因 fixer 直接写主 checkout 被守卫回滚清理 → prompt 明确唯一可写 worktree；`L20261216-02` 两次被拒（UTF-8 BOM、`client` 须为对象）→ BOM 容忍 + 轮次修正。
- **回滚演练**：`rollback --snapshot` 恢复旧 dist/release，随后 `deploy` 重建恢复；`--reset-git` 会 `git reset --hard <prev_sha>`，仅在确认需要回退主树时使用。
- **已知限制**：v1 只部署 `web`、不重启后端/不修 `app/`（R-01 窗口内为 web-only）；不自动 push（D10）；写数据/触发真实执行的 spec 不纳入自动集（D11）；`release_git` 记录构建时 HEAD，文档提交后不重新构建则仍指向上一次 fix/部署 commit；QA token 30 分钟过期；`tick --once` 兼容保留但默认即处理一轮；`window` 不自动关闭。

## 8. 保留与回收（prune，2026-12-17）

opencode 会话持久化在 `/root/.local/share/opencode/opencode.db`（SQLite，**无内置自动过期/回收**）；loop 每次 run 新建 1 个 archived 会话（单次约 0.1–0.2MB DB + 15–226KB `opencode.ndjson`）。`loopctl/prune.py` 提供确定性保留策略（无 LLM；默认只预览，`--apply` 才删除；`loop install-timer --enable` 会挂 `loop-prune.timer` 每日 04:30 Asia/Shanghai 自动 `--apply`，unit 写 `OnCalendar=*-*-* 04:30:00 Asia/Shanghai`）：

| 对象 | 默认保留（`config.prune` 可覆盖） | 清理动作 |
|---|---|---|
| loop 会话 + `runs/<run>/` | LOOP 已 `closed` 且（最近 `keep_runs=100` 个 run 之内 或 创建未满 `keep_days=180` 天） | 先 `opencode session delete <sessionID>`（从 `state.runs[<run>].session_id` 或 `runs/<run>/opencode.ndjson` 提取并回填 state），再删 `runs/<run>/`；会话删除失败记 error、run 目录仍清，下次重试 |
| `state/dist-snapshots/` | 最近 `keep_snapshots=3` 份、被 `outbox/release.json` / `state/prev_release.json` 的 `prev_dist_snapshot` 引用、或未满 180 天 | 删除其余快照目录 |
| `rejected/rounds/` | 最近 100 个，或未满 180 天 | 删除其余被拒轮次，并同步移除 `state.rejected_rounds` 中已删/失效条目 |
| `archive/rounds/`、非 `closed` 的 LOOP 会话、unknown LOOP、loop 之外的用户会话 | 不清理 | — |

- 只有 `state.runs` 的 `loop_id` 存在且 `status == "closed"` 才清理；`queued/reopened/in_progress/fixed_pending_retest/blocked/needs_human` 一律保留。
- `scripts/loop prune`（dry-run）输出 `plan`（候选会话/run/快照/rejected 明细与 `kept` 计数）与 `steps`；`--apply` 拿 `state/loop.lock`（与 tick 互斥；锁被占返回 blocked），清理后写 `state/history.jsonl` 的 `prune` 事件。
- 手工示例：`scripts/loop prune --json` → `scripts/loop prune --apply --json`；临时改参数：`scripts/loop prune --apply --keep-runs 200 --keep-days 365 --keep-snapshots 5`。
- 实测（2026-12-17）：真实 `/opt/loop` 默认 100/180 下 `prune` 与 `prune --apply` 均 0 候选（6 个 run 均 <180 天且全部已 closed）。隔离 home 演练（`ATIP_LOOP_DIR=/tmp/loop-prune-drill` + `--keep-runs 1 --keep-snapshots 1`）：先用真实 `opencode run` 新建一次性会话，`--apply` 摘要「清理完成：会话 1、run 1、快照 1、rejected 1」；`session`/`session_v2` 中该会话均 0 行、run 目录/旧快照/旧被拒轮次删除、`state.runs[run].session_deleted_at`/`pruned_at` 落盘、`history.jsonl` 增 `prune` 事件。`install-timer --enable` 已启用 `loop-tick.timer`（每 15 分钟）与 `loop-prune.timer`（每日 04:30 CST；`systemctl list-timers 'loop-*'` 可见）；`loop-tick.service` 带 `SuccessExitStatus=0 2`，窗口外/暂停/脏树导致的 `blocked(2)` 不会把 unit 标成失败，写窗口内自动消化 `inbox/` 轮次。手动 `systemctl start loop-tick.service` / `loop-prune.service` 均已验证 exit 0。
