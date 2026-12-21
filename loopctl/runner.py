"""Loop v1 修复轮（tick 内环）：结果校验 → worktree → opencode → 门禁 → 合并 → 部署 → e2e → 证据 → 回执。"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from loopctl import deploy as deploy_mod
from loopctl import docs as docs_mod
from loopctl import prune as prune_mod
from loopctl import qa as qa_mod
from loopctl import schema as schema_mod
from loopctl.core import (
    AGENT,
    REPO_ROOT,
    SCHEMA_DIR,
    append_history,
    atomic_write_json,
    atomic_write_text,
    dump_yaml,
    fmt_cst,
    git,
    git_commit_paths,
    git_dirty_summary,
    git_head,
    git_is_clean,
    home_paths,
    iso,
    now_cst,
    opencode_model,
    parse_json_stdout,
    r01_guard_active,
    read_json,
    tail,
)
from loopctl.rounds import write_receipt

SEVERITY_ORDER = {"blocker": 0, "major": 1, "minor": 2, "trivial": 3}
SLOT_ARGS = {"check": ["check"], "unit": ["unit"], "front": ["front", "all"]}
SKIP_PATTERN = re.compile(
    r"(?i)\b(?:test\.skip|describe\.skip|it\.skip|test\.only|describe\.only|xit\(|xdescribe\(|"
    r"pytest\.mark\.skip|@unittest\.skip|xpass\b)"
)
CASE_PATTERN = re.compile(r"\btest\s*\(|\bdef\s+test_\w+\s*\(")


# ---------------------------------------------------------------- 小工具

def _env(extra: dict | None = None) -> dict:
    env = os.environ.copy()
    path = env.get("PATH", "")
    for extra_dir in ("/usr/local/bin", "/usr/bin", "/bin"):
        if extra_dir not in path.split(":"):
            path = f"{path}:{extra_dir}" if path else extra_dir
    env["PATH"] = path
    env.setdefault("HOME", "/root")
    if extra:
        env.update({k: str(v) for k, v in extra.items()})
    return env


def venv_python(repo_root: Path | None = None) -> Path:
    root = Path(repo_root) if repo_root else REPO_ROOT
    cand = root / "venv" / "bin" / "python"
    if cand.exists():
        return cand
    for fallback in (Path("/opt/AutoTestForIPPBX/venv/bin/python"), Path(sys.executable)):
        if fallback.exists():
            return fallback
    return Path(sys.executable)


def _failure_text(verdict: dict | None, raw: str = "") -> str:
    if isinstance(verdict, dict):
        parts: list[str] = []
        for item in (verdict.get("failures") or [])[:3]:
            if isinstance(item, dict):
                parts.append(f"{item.get('id', '')}: {item.get('first_look', '')}")
            else:
                parts.append(str(item))
        if parts:
            return tail("；".join(parts), 800)
        summary = verdict.get("summary")
        if summary:
            return tail(json.dumps(summary, ensure_ascii=False), 800)
    return tail(raw, 800)


def render_prompt(template: str, values: dict[str, str]) -> str:
    """替换 {{KEY}} 占位符；未知占位符保留原样。"""
    text = template
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", value)
    return text


def build_task_card(issue: dict, *, session_doc: str, r01: bool, config: dict) -> dict:
    allow = config.get("fix", {}).get("r01_allow_dirs" if r01 else "allow_dirs") or ["web/"]
    return {
        "id": issue["loop_id"],
        "title": issue["title"],
        "requirement": [
            f"修复 {issue['loop_id']}：{issue['title']}",
            f"页面：{issue['page']}",
            f"期望：{issue['expected']}",
            f"实际：{issue['actual']}",
        ],
        "layer": "L1",
        "scope": [p.rstrip("/") for p in allow],
        "verify": [
            {"cmd": "scripts/atip check", "expect": "pass"},
            {"cmd": "scripts/atip unit", "expect": "pass"},
            {"cmd": "scripts/atip front all", "expect": "pass"},
        ],
        "evidence": {"session_doc": session_doc},
        "live_devices": [],
        "refs": {"loop": issue["loop_id"]},
    }


def diff_files(wt: Path, base: str) -> list[str]:
    """worktree 相对 base 的所有变更（已跟踪变更 + 未跟踪新文件）。"""
    changed: set[str] = set()
    r = git(wt, "diff", "--name-only", base, timeout=120)
    if r.returncode == 0:
        changed |= {line.strip() for line in r.stdout.splitlines() if line.strip()}
    r2 = git(wt, "ls-files", "--others", "--exclude-standard", timeout=120)
    if r2.returncode == 0:
        changed |= {line.strip() for line in r2.stdout.splitlines() if line.strip()}
    return sorted(changed)


def test_weakening_errors(wt: Path, base: str, changed: list[str]) -> list[str]:
    """测试弱化检查：不得删除测试文件、不得减少用例数、不得新增 skip/xfail/only。

    允许为适配新行为改写断言（行数可减少），但用例数（`test(` / `def test_*`）不得下降。
    """
    errors: list[str] = []
    test_paths = [p for p in changed if p.startswith("tests/") or p.startswith("web/tests/")]
    if not test_paths:
        return errors
    for path in test_paths:
        target = wt / path
        if not target.exists():
            errors.append(f"测试弱化：{path} 被删除")
            continue
        shown = git(wt, "show", f"{base}:{path}", timeout=120)
        old_text = shown.stdout if shown.returncode == 0 else ""
        new_text = target.read_text(encoding="utf-8", errors="replace")
        old_count = len(CASE_PATTERN.findall(old_text))
        new_count = len(CASE_PATTERN.findall(new_text))
        if new_count < old_count:
            errors.append(f"测试弱化：{path} 用例数 {old_count} → {new_count}（不得减少 test 用例）")
        d = git(wt, "diff", base, "--", path, timeout=120)
        for line in d.stdout.splitlines():
            if line.startswith("+") and not line.startswith("+++") and SKIP_PATTERN.search(line):
                errors.append(f"测试弱化：{path} 新增 skip/xfail/only：{line.strip()[:120]}")
    return errors


def validate_result(
    result: dict,
    *,
    run_id: str,
    loop_id: str,
    changed: list[str],
    config: dict,
    r01: bool,
    wt: Path | None = None,
    base: str = "",
) -> list[str]:
    """校验 fixer 的 result.json 与实际 diff；返回错误列表。"""
    errors = schema_mod.validate_named(result, SCHEMA_DIR, "result")
    if result.get("run_id") != run_id:
        errors.append(f"result.run_id={result.get('run_id')!r} ≠ {run_id}")
    if result.get("loop_id") != loop_id:
        errors.append(f"result.loop_id={result.get('loop_id')!r} ≠ {loop_id}")
    allow = list(config.get("fix", {}).get("r01_allow_dirs" if r01 else "allow_dirs") or [])
    forbidden = list(config.get("fix", {}).get("forbidden_dirs") or [])
    files = [str(f) for f in (result.get("files") or [])]
    if set(files) != set(changed):
        missing = sorted(set(changed) - set(files))
        extra = sorted(set(files) - set(changed))
        if missing:
            errors.append(f"result.files 漏列实际变更：{missing[:5]}")
        if extra:
            errors.append(f"result.files 多列未变更文件：{extra[:5]}")
    for path in files:
        norm = path.replace("\\", "/")
        if norm.startswith("/") or ".." in norm.split("/"):
            errors.append(f"非法路径：{path}")
            continue
        if any(norm == d.rstrip("/") or norm.startswith(d) for d in forbidden):
            errors.append(f"修改了禁止目录：{norm}")
        if allow and not any(norm.startswith(d) for d in allow):
            errors.append(f"超出允许目录（{allow}）：{norm}")
    if wt is not None and base:
        errors.extend(test_weakening_errors(wt, base, changed))
        chk = git(wt, "diff", "--check", base, timeout=120)
        if chk.returncode != 0 and (chk.stdout or "").strip():
            errors.append(f"diff 空白/冲突标记检查失败：{tail(chk.stdout, 200)}")
    return errors


# ---------------------------------------------------------------- 外部命令

def run_atip(root: Path, args: list[str], env: dict | None = None, timeout: int = 1800) -> tuple[dict | None, int, str]:
    """运行 scripts/atip --json --agent <agent> ... 并解析 verdict JSON。"""
    wrapper = Path(root) / "scripts" / "atip"
    cmd = [str(wrapper), "--json", "--agent", AGENT, *args]
    full_env = _env(env)
    full_env.setdefault("ATIP_AGENT", AGENT)
    try:
        proc = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True, timeout=timeout, env=full_env)
    except FileNotFoundError as exc:
        return None, 127, f"无法执行 {wrapper}：{exc}"
    except subprocess.TimeoutExpired:
        return None, 124, f"atip {' '.join(args)} 超时（{timeout}s）"
    raw = (proc.stdout or "") + (proc.stderr or "")
    return parse_json_stdout(proc.stdout), proc.returncode, raw


def opencode_command(
    config: dict,
    prompt_path: Path,
    title: str,
    message: str,
    model: str,
) -> list[str]:
    """构造 opencode run 命令（纯函数，便于测试与回显）。model 非空时显式 --model。"""
    raw_cmd = list(config.get("fix", {}).get("opencode", {}).get("command") or [])
    if not raw_cmd:
        raw_cmd = ["opencode", "run", "--auto", "--format", "json", "--archived"]
    cmd = [*raw_cmd]
    if model:
        cmd += ["--model", model]
    cmd += ["--title", title, "--file", str(prompt_path), message]
    return cmd


def run_opencode(
    config: dict,
    worktree: Path,
    prompt_path: Path,
    loop_id: str,
    run_dir: Path,
    timeout: int | None = None,
    *,
    role: str = "fix",
) -> tuple[int, str]:
    """调用 `opencode run`。role=fix 用 Go 套餐 DeepSeek 4.1 Flash；role=chore 用 OpenRouter 免费模型。"""
    model = opencode_model(config, role)
    cmd = opencode_command(
        config,
        prompt_path,
        f"loop {loop_id}",
        f"按 prompt 约束修复 {loop_id}，并把结果写入 result.json。",
        model,
    )
    to = int(timeout or config.get("fix", {}).get("timeout_s") or 1800)
    try:
        proc = subprocess.run(cmd, cwd=str(worktree), capture_output=True, text=True, timeout=to, env=_env())
    except FileNotFoundError as exc:
        out = f"opencode 不可执行：{exc}"
        (run_dir / "opencode.err").write_text(out, encoding="utf-8")
        return 127, out
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
        (run_dir / "opencode.ndjson").write_text(out, encoding="utf-8")
        (run_dir / "opencode.err").write_text(f"opencode run 超时（{to}s）", encoding="utf-8")
        return 124, out
    (run_dir / "opencode.ndjson").write_text(proc.stdout or "", encoding="utf-8")
    (run_dir / "opencode.err").write_text(proc.stderr or "", encoding="utf-8")
    return proc.returncode, proc.stdout or ""


def _opencode_session_id(run_dir: Path) -> str:
    """从本次 run 的 opencode.ndjson 提取会话 ID，记入 state 供 prune 会话回收。"""
    path = run_dir / "opencode.ndjson"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return prune_mod.extract_session_id(text)


# ---------------------------------------------------------------- worktree

def _cleanup_worktree(root: Path, wt: Path, branch: str) -> None:
    git(root, "worktree", "remove", "--force", str(wt), timeout=120)
    git(root, "worktree", "prune", timeout=60)
    git(root, "branch", "-D", branch, timeout=60)


def _ensure_worktree_exclude(root: Path) -> None:
    """worktree 里 web/node_modules 与 venv 是符号链接，.gitignore 的 `node_modules/`、`venv/`
    只匹配目录；把裸路径写进 shared info/exclude，避免被 git status 当作未跟踪文件或被误提交。"""
    exclude = root / ".git" / "info" / "exclude"
    try:
        if exclude.is_file():
            text = exclude.read_text(encoding="utf-8")
            lines = text.splitlines()
            wanted = [p for p in ("web/node_modules", "venv", "web/dist") if p not in lines]
            if wanted:
                exclude.write_text(text.rstrip("\n") + "\n" + "\n".join(wanted) + "\n", encoding="utf-8")
    except OSError:
        pass


def _copy_evidence(src: Path, dst: Path) -> None:
    if src.is_dir():
        shutil.copytree(src, dst, dirs_exist_ok=True)


def _rollback_docs(root: Path, session_doc_rel: str, asset_names: list[str]) -> None:
    """撤销本轮写入的文档/证据（保持主树干净，便于重试或人工处理）。"""
    git(root, "reset", "-q", timeout=60)
    git(root, "checkout", "--", "docs/bug_tracker.md", "docs/handoff/CURRENT.md", timeout=60)
    for rel in [session_doc_rel, *[f"docs/testing/sessions/assets/{name}" for name in asset_names]]:
        try:
            (Path(root) / rel).unlink()
        except FileNotFoundError:
            pass
    for rel_dir in ("docs/testing/sessions/assets", "docs/testing/sessions", "docs/testing"):
        try:
            (Path(root) / rel_dir).rmdir()
        except OSError:
            pass


def _revert_main_leak(root: Path, pre_sha: str, allow_dirs: list[str]) -> str:
    """检测并回滚 fixer 对主 checkout 的写入；返回泄露描述（空串=无泄露）。"""
    head_now = git_head(root)
    if head_now != pre_sha:
        return f"主 checkout HEAD 被修改（{head_now[:12]}，期望 {pre_sha[:12]}），需人工处理"
    proc = git(root, "status", "--porcelain", timeout=60)
    entries: list[tuple[str, str]] = []
    for line in proc.stdout.splitlines():
        if len(line) < 4:
            continue
        entries.append((line[:2].strip(), line[3:].strip().strip('"')))
    if not entries:
        return ""
    leaked: list[str] = []
    restored: list[str] = []
    for code, rel in entries:
        target = root / rel
        if code == "??":
            rel_dir = rel.rstrip("/")
            allowed = any(rel_dir == d.rstrip("/") or rel_dir.startswith(d.rstrip("/") + "/") for d in allow_dirs)
            if allowed and target.is_dir():
                shutil.rmtree(target, ignore_errors=True)
            elif allowed and target.exists():
                target.unlink()
            elif not target.exists():
                continue
            else:
                return f"主 checkout 出现未跟踪项且不在允许目录（需人工处理）：{rel}"
            leaked.append(rel)
        else:
            git(root, "checkout", "--", rel, timeout=60)
            restored.append(rel)
            leaked.append(rel)
    if not git_is_clean(root):
        return f"主 checkout 回滚后仍不干净：{git_dirty_summary(root)}"
    parts = []
    if leaked:
        parts.append("主 checkout 被篡改并已回滚：" + ", ".join(leaked[:8]))
    if restored:
        parts.append("已恢复：" + ", ".join(restored[:8]))
    return "；".join(parts)


# ---------------------------------------------------------------- 证据文档

def build_session_doc(
    *,
    issue: dict,
    run_id: str,
    attempt: int,
    fix_sha: str,
    release: dict,
    model: str,
    gates: dict[str, str],
    e2e_rows: list[tuple[str, str]],
    verdict_refs: dict[str, str],
    result: dict,
    r01: bool,
    now: datetime,
    session_doc_rel: str,
    verdict_dir_rel: str,
) -> str:
    loop_id = issue["loop_id"]
    source = issue.get("source", {})
    files = ", ".join(f"`{f}`" for f in (result.get("files") or [])) or "—"
    specs = ", ".join(f"`{spec}`" for spec, _ in e2e_rows) or "—"
    e2e_refs = "、".join(f"`{verdict_refs[spec]}`" for spec, _ in e2e_rows) or "—"
    gate_parts = []
    for slot in ("check", "unit", "front"):
        if slot in gates:
            gate_parts.append(f"{slot}={gates[slot]}（`{verdict_refs.get('gate-' + slot, '')}`）")
    gates_text = "；".join(gate_parts) or "—"
    e2e_text = "；".join(f"{spec.split('/')[-1]}={status}" for spec, status in e2e_rows)
    return f"""# Loop 修复会话：{loop_id} {issue['title']}（{run_id}）

- Agent/模型：loop-opencode（opencode run --auto --format json；model={model or 'default'}）
- 时间：{fmt_cst(now)}（Asia/Shanghai；第 {attempt} 次尝试）
- Git：HEAD {fix_sha}
- 环境：181 主树 /opt/AutoTestForIPPBX；release `{release.get('release_git', '')}`（dist `{str(release.get('dist_sha256', ''))[:16]}…`）；R-01 守卫={'active（web-only）' if r01 else 'inactive'}；未触碰真机/lease；未重启服务
- 目标：修复 {loop_id}（来源 {source.get('round_id', '')}/{source.get('local_id', '')}，页面 `{issue['page']}`）；契约 `docs/loop/README.md`

## 执行

| ID | 层级 | 对象 | 步骤 | 预期 | 实际 | 结果 | 证据 |
|---|---|---|---|---|---|---|---|
| {loop_id} | L1 | {issue['page']} | 任务卡 → worktree 修复 → 门禁 → 合并 → 部署 → e2e | 修复生效且门禁与 e2e 通过 | {result.get('summary', '')} | PASS | `{verdict_refs.get('gate-check', '')}`；`{verdict_refs.get('gate-unit', '')}`；{e2e_refs} |

- 根因：{result.get('root_cause', '')}
- 修复说明：{result.get('fix_notes', '')}
- 修改文件：{files}
- 门禁：{gates_text}
- 部署：web 组件（`scripts/loop_deploy.py`）；health=ok；release `{release.get('release_git', '')}`
- e2e 安全集：{specs}（{e2e_text}）
- 服务端证据：会话文档 `{session_doc_rel}`；verdict 目录 `{verdict_dir_rel}`

## 发现的问题

- {loop_id}：{issue['title']}（{issue['severity']}/{issue['category']}，页面 `{issue['page']}`）——根因与修复见上；状态 `fixed_pending_retest`，待 DSH 复测。
- 自动门禁与 {len(e2e_rows)} 个安全 spec 的 e2e 均通过，未发现新增回归。

## 清理

- worktree 与分支 `loop/{run_id}` 已移除（`git worktree remove --force` + `git branch -D`）；未重启任何服务；未操作真机、未申请/占用 lease；未修改 `web/dist` 与 `/opt/loop` 之外的系统状态；QA token 未落盘、未打印；部署前 dist 快照保留于 `/opt/loop/state/dist-snapshots/`，可回滚。

## 结论与未覆盖

- 结论：{loop_id} 已完成修复并部署，自动门禁（check/unit/front）与安全 e2e 通过，状态 `fixed_pending_retest`；DSH 复测 pass 后下一 tick 自动 closed。
- 未覆盖：真机信令路径（R-01 窗口内不触碰 `.66`/SIP 服务）；写数据与真实执行类 Playwright spec（`test-case-list`/`execution-monitor`/`full-flow`，D11 默认不跑）；真实设备端到端；`git push` 需人工确认（D10）。
"""


# ---------------------------------------------------------------- 一轮修复

def run_fix(
    home: Path,
    state: dict,
    config: dict,
    issue: dict,
    repo_root: Path | None = None,
    *,
    atip_fn=None,
    opencode_fn=None,
    deploy_fn=None,
    rollback_fn=None,
    commit_fn=None,
    token_fn=None,
    now: datetime | None = None,
) -> dict:
    """执行一次修复尝试；返回 {"ok", "status", "run_id", "loop_id", "ati", "reason"}。"""
    atip_fn = atip_fn or run_atip
    opencode_fn = opencode_fn or run_opencode
    deploy_fn = deploy_fn or deploy_mod.deploy_web
    rollback_fn = rollback_fn or deploy_mod.rollback_web
    commit_fn = commit_fn or git_commit_paths
    token_fn = token_fn or qa_mod.login
    root = Path(repo_root) if repo_root else REPO_ROOT
    now = now or now_cst()
    paths = home_paths(home)
    loop_id = issue["loop_id"]
    attempt = int(issue.get("attempts", 0)) + 1
    max_attempts = int(config.get("max_attempts", 2))
    seq = int(state.get("next_run_seq", 1))
    run_id = f"run-{seq:03d}-{now.strftime('%Y%m%d%H%M%S')}"
    state["next_run_seq"] = seq + 1
    r01 = r01_guard_active(config, now)
    allow_dirs = list(config.get("fix", {}).get("r01_allow_dirs" if r01 else "allow_dirs") or [])
    forbidden = list(config.get("fix", {}).get("forbidden_dirs") or [])
    model = opencode_model(config, "fix")
    run_dir = paths["runs"] / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    wt = paths["worktrees"] / run_id
    branch = f"loop/{run_id}"
    pre_sha = git_head(root)
    session_doc_rel = f"docs/testing/sessions/{now.strftime('%Y-%m-%d-%H%M')}-loop-opencode-{loop_id}.md"
    card = build_task_card(issue, session_doc=session_doc_rel, r01=r01, config=config)
    ati: list[dict] = []
    feedback = str(issue.get("last_feedback") or "").strip()

    issue["status"] = "in_progress"
    issue["attempts"] = attempt - 1
    issue.setdefault("run_ids", []).append(run_id)
    issue["updated_at"] = iso(now)
    state.setdefault("runs", {})[run_id] = {
        "run_id": run_id,
        "loop_id": loop_id,
        "attempt": attempt,
        "started_at": iso(now),
        "status": "running",
        "pre_sha": pre_sha,
        "model": model,
    }
    write_receipt(home, issue, now)
    append_history(home, {"event": "run_started", "loop_id": loop_id, "run_id": run_id, "attempt": attempt})

    def _record_fail(reason: str, feedback_text: str = "") -> dict:
        finish = now_cst()
        issue["attempts"] = attempt
        issue["last_feedback"] = tail(feedback_text or reason, 3000)
        issue["updated_at"] = iso(finish)
        if attempt < max_attempts:
            issue["status"] = "queued"
            issue["message"] = f"attempt {attempt} 失败，待重试：{reason[:200]}"
        else:
            issue["status"] = "blocked"
            issue["blocked_reason"] = f"attempt {attempt} 失败：{reason[:400]}"
            issue["message"] = issue["blocked_reason"]
        issue.setdefault("history", []).append({"at": iso(finish), "event": "attempt_failed", "run_id": run_id, "attempt": attempt, "reason": reason[:300]})
        state["runs"][run_id].update({"status": issue["status"], "reason": reason[:500], "finished_at": iso(finish)})
        write_receipt(home, issue, finish)
        append_history(home, {"event": "attempt_failed", "loop_id": loop_id, "run_id": run_id, "attempt": attempt, "reason": reason[:300]})
        _cleanup_worktree(root, wt, branch)
        return {"ok": False, "status": issue["status"], "run_id": run_id, "loop_id": loop_id, "ati": ati, "reason": reason}

    # 1) gate prompt（新单首次；reopened 复用已有任务卡）
    if not issue.get("gated"):
        card_tmp = run_dir / "card.prompt.yaml"
        atomic_write_text(card_tmp, dump_yaml(card))
        verdict, rc, raw = atip_fn(root, ["gate", "prompt", str(card_tmp)], None, 120)
        ati.append({"stage": "gate_prompt", "verdict": (verdict or {}).get("verdict"), "rc": rc})
        atomic_write_json(run_dir / "gate_prompt.verdict.json", verdict or {"verdict": "error", "raw": tail(raw, 1500)})
        if not verdict or verdict.get("verdict") != "pass":
            reason = f"gate prompt 未通过（{(verdict or {}).get('verdict', 'error')}）：{_failure_text(verdict, raw)}"
            (run_dir / "feedback.md").write_text(reason + "\n", encoding="utf-8")
            return _record_fail(reason, reason)
        issue["gated"] = True

    # 2) worktree
    proc = git(root, "worktree", "add", str(wt), "-b", branch, pre_sha, timeout=180)
    if proc.returncode != 0:
        reason = f"git worktree add 失败：{tail(proc.stderr, 400)}"
        (run_dir / "feedback.md").write_text(reason + "\n", encoding="utf-8")
        return _record_fail(reason, reason)
    host_nm = root / "web" / "node_modules"
    wt_nm = wt / "web" / "node_modules"
    if host_nm.exists() and not wt_nm.exists() and (wt / "web").is_dir():
        _ensure_worktree_exclude(root)
        wt_nm.symlink_to(host_nm)
    host_venv = root / "venv"
    wt_venv = wt / "venv"
    if host_venv.is_dir() and not wt_venv.exists():
        _ensure_worktree_exclude(root)
        wt_venv.symlink_to(host_venv)

    # 3) prompt
    template_path = root / "docs" / "prompts" / "loop-fixer.md"
    template = template_path.read_text(encoding="utf-8") if template_path.is_file() else ""
    issue_data = {
        "loop_id": loop_id,
        "title": issue["title"],
        "severity": issue["severity"],
        "category": issue["category"],
        "page": issue["page"],
        "steps": issue.get("steps") or [],
        "expected": issue.get("expected", ""),
        "actual": issue.get("actual", ""),
        "source_hints": issue.get("source_hints") or [],
        "related": issue.get("related") or [],
    }
    prompt = render_prompt(
        template,
        {
            "RUN_ID": run_id,
            "LOOP_ID": loop_id,
            "TITLE": issue["title"],
            "SEVERITY": issue["severity"],
            "CATEGORY": issue["category"],
            "PAGE": issue["page"],
            "ATTEMPT": str(attempt),
            "MAX_ATTEMPTS": str(max_attempts),
            "WORKTREE": str(wt),
            "PRE_SHA": pre_sha,
            "RESULT_PATH": str(run_dir / "result.json"),
            "REPO_ROOT": str(root),
            "VENV_PYTHON": str(wt / "venv" / "bin" / "python") if (wt / "venv" / "bin" / "python").exists() else str(venv_python(root)),
            "ALLOWED_DIRS": ", ".join(allow_dirs),
            "FORBIDDEN_DIRS": ", ".join(forbidden),
            "FEEDBACK": feedback or "（首次尝试，无反馈）",
            "ISSUE_DATA": json.dumps(issue_data, ensure_ascii=False, indent=2),
        },
    )
    prompt_path = run_dir / "prompt.md"
    prompt_path.write_text(prompt, encoding="utf-8")

    # 4) opencode
    rc, out = opencode_fn(config, wt, prompt_path, loop_id, run_dir)
    ati.append({"stage": "opencode", "rc": rc})
    session_id = _opencode_session_id(run_dir)
    if session_id:
        rec = state.get("runs", {}).get(run_id)
        if isinstance(rec, dict):
            rec["session_id"] = session_id
    # 4.5) fixer 只允许改 worktree：检测主 checkout 被污染并回滚
    leaked = _revert_main_leak(root, pre_sha, allow_dirs)
    if leaked:
        reason = f"fixer 违规修改主 checkout（已回滚）：{leaked}"
        (run_dir / "feedback.md").write_text(reason + "\n", encoding="utf-8")
        return _record_fail(reason, reason + "\n\n" + tail(out, 1200))
    result_path = run_dir / "result.json"
    if not result_path.is_file():
        reason = f"opencode 未生成 result.json（rc={rc}）：{tail(out, 500)}"
        (run_dir / "feedback.md").write_text(reason + "\n", encoding="utf-8")
        return _record_fail(reason, out)
    try:
        result_obj = read_json(result_path)
    except Exception as exc:  # noqa: BLE001 - 格式错误进入重试
        reason = f"result.json 不可解析：{exc}"
        (run_dir / "feedback.md").write_text(reason + "\n", encoding="utf-8")
        return _record_fail(reason, reason)

    # 非 fixed：不自动关闭缺陷，转 needs_human
    if result_obj.get("disposition") != "fixed":
        disp = str(result_obj.get("disposition", "needs_human"))
        issue["disposition"] = disp
        issue["status"] = "needs_human"
        issue["message"] = f"fixer 判定 {disp}：{str(result_obj.get('summary', ''))[:300]}"
        if result_obj.get("needs_human"):
            issue["message"] += f"；needs_human：{str(result_obj['needs_human'])[:300]}"
        issue["attempts"] = attempt - 1
        issue["updated_at"] = iso(now)
        issue.setdefault("history", []).append({"at": iso(now), "event": f"disposition_{disp}", "run_id": run_id})
        state["runs"][run_id].update({"status": "needs_human", "reason": disp, "finished_at": iso(now)})
        write_receipt(home, issue, now)
        append_history(home, {"event": "needs_human", "loop_id": loop_id, "run_id": run_id, "disposition": disp})
        _cleanup_worktree(root, wt, branch)
        return {"ok": False, "status": "needs_human", "run_id": run_id, "loop_id": loop_id, "ati": ati, "reason": disp}

    # 5) diff + result 校验
    changed = diff_files(wt, pre_sha)
    errors = validate_result(result_obj, run_id=run_id, loop_id=loop_id, changed=changed, config=config, r01=r01, wt=wt, base=pre_sha)
    if errors:
        reason = "result.json / diff 校验失败：" + "；".join(errors[:6])
        (run_dir / "feedback.md").write_text(reason + "\n", encoding="utf-8")
        return _record_fail(reason, reason + "\n\n" + tail(out, 1200))

    # 6) 落任务卡 + commit（先提交，使后续 verdict 的 git.head = fix_sha）
    card_rel = f"docs/tasks/{loop_id}.yaml"
    atomic_write_text(wt / card_rel, dump_yaml(card))
    git(wt, "add", "-A", timeout=120)
    msg = f"fix(loop): {loop_id} {issue['title'][:60]} ({run_id} a{attempt})"
    proc = git(wt, "commit", "-m", msg, timeout=900)
    if proc.returncode != 0:
        reason = f"worktree commit 失败（pre-commit atip check）：{tail((proc.stdout or '') + (proc.stderr or ''), 600)}"
        (run_dir / "feedback.md").write_text(reason + "\n", encoding="utf-8")
        return _record_fail(reason, reason)
    fix_sha = git_head(wt)
    state["runs"][run_id]["fix_sha"] = fix_sha
    (run_dir / "phase.json").write_text(json.dumps({"stage": "committed", "fix_sha": fix_sha, "changed": changed}, ensure_ascii=False, indent=2), encoding="utf-8")

    # 7) 门禁（worktree，HEAD=fix_sha）
    gates: dict[str, str] = {}
    slots = ["check", "unit"] + (["front"] if any(p.startswith("web/") for p in changed) else [])
    for slot in slots:
        verdict, rc, raw = atip_fn(wt, SLOT_ARGS[slot], {"ATIP_AGENT": AGENT}, 3600)
        v = verdict or {"verdict": "error"}
        gates[slot] = str(v.get("verdict", "error"))
        atomic_write_json(run_dir / f"{slot}.verdict.json", v if verdict else {"verdict": "error", "raw": tail(raw, 2000)})
        ati.append({"stage": f"gate:{slot}", "verdict": gates[slot], "rc": rc})
        if gates[slot] != "pass":
            reason = f"门禁 {slot} {gates[slot]}：{_failure_text(verdict, raw)}"
            (run_dir / "feedback.md").write_text(reason + "\n", encoding="utf-8")
            return _record_fail(reason, reason + "\n\n" + tail(raw, 1500))
    (run_dir / "phase.json").write_text(json.dumps({"stage": "gates", "fix_sha": fix_sha, "changed": changed, "gates": gates}, ensure_ascii=False, indent=2), encoding="utf-8")

    # 8) ff-only 合并到主树
    dirty_now = "" if git_is_clean(root) else git_dirty_summary(root)
    if dirty_now or git_head(root) != pre_sha:
        detail = f"；工作区不干净：{dirty_now}" if dirty_now else ""
        reason = f"主树在修复期间变化（HEAD={git_head(root)[:12]}，期望 {pre_sha[:12]}）{detail}，拒绝合并"
        (run_dir / "feedback.md").write_text(reason + "\n", encoding="utf-8")
        return _record_fail(reason, reason)
    proc = git(root, "merge", "--ff-only", branch, timeout=120)
    if proc.returncode != 0:
        reason = f"git merge --ff-only 失败：{tail(proc.stderr, 400)}"
        (run_dir / "feedback.md").write_text(reason + "\n", encoding="utf-8")
        return _record_fail(reason, reason)
    if git_head(root) != fix_sha:
        fix_sha = git_head(root)

    # 9) 部署 web
    dep = deploy_fn(
        home=home,
        repo_root=root,
        git_sha=fix_sha,
        prev_sha=pre_sha,
        components=list(config.get("deploy", {}).get("components") or ["web"]),
        run_id=run_id,
        base_url=config.get("e2e", {}).get("base_url", "http://localhost:8888"),
        api_url=config.get("e2e", {}).get("api_url", "http://127.0.0.1:8003"),
    )
    atomic_write_json(run_dir / "deploy.json", dep if isinstance(dep, dict) else {"ok": False, "raw": str(dep)})
    if not dep or not dep.get("ok"):
        if git_head(root) != pre_sha:
            git(root, "reset", "--hard", pre_sha, timeout=120)
        reason = "部署失败（已回滚）：" + "；".join((dep or {}).get("errors") or [])[:2] + " " + str((dep or {}).get("message", ""))[:300]
        (run_dir / "feedback.md").write_text(reason + "\n", encoding="utf-8")
        return _record_fail(reason, reason)
    release = dep["release"]

    # 10) e2e 安全集
    try:
        token = token_fn(config)
    except Exception as exc:  # noqa: BLE001 - token 失败按 attempt 失败处理
        rollback_fn(home=home, repo_root=root, snapshot=release.get("prev_dist_snapshot"), prev_sha=pre_sha, reset_git=True)
        reason = f"获取 QA token 失败：{exc}"
        (run_dir / "feedback.md").write_text(reason + "\n", encoding="utf-8")
        return _record_fail(reason, reason)
    e2e_env = {"IPPBX_E2E_TOKEN": token, "IPPBX_E2E_BASE_URL": config.get("e2e", {}).get("base_url", "http://localhost:8888"), "ATIP_AGENT": AGENT}
    specs = list(config.get("e2e", {}).get("safe_specs") or [])
    verified: list[str] = []
    e2e_rows: list[tuple[str, str]] = []
    for spec in specs:
        verdict, rc, raw = atip_fn(root, ["e2e", "--web", "--spec", spec], e2e_env, 900)
        v = verdict or {"verdict": "error"}
        slug = Path(spec).stem
        atomic_write_json(run_dir / f"e2e-{slug}.verdict.json", v if verdict else {"verdict": "error", "raw": tail(raw, 2000)})
        status = str(v.get("verdict", "error"))
        e2e_rows.append((spec, status))
        ati.append({"stage": f"e2e:{slug}", "verdict": status, "rc": rc})
        if status != "pass":
            rb = rollback_fn(home=home, repo_root=root, snapshot=release.get("prev_dist_snapshot"), prev_sha=pre_sha, reset_git=True)
            atomic_write_json(run_dir / "rollback.json", rb)
            reason = f"e2e {slug} {status}，已回滚部署：{_failure_text(verdict, raw)}"
            (run_dir / "feedback.md").write_text(reason + "\n", encoding="utf-8")
            return _record_fail(reason, reason + "\n\n" + tail(raw, 1200))
        verified.append(spec)

    # 11) 证据文档 + atip evidence
    ts_prefix = now.strftime("%Y-%m-%d-%H%M%S")
    asset_dir = root / "docs" / "testing" / "sessions" / "assets"
    asset_dir.mkdir(parents=True, exist_ok=True)
    asset_names = [f"{ts_prefix}-{run_id}-gate-{slot}.verdict.json" for slot in gates] + [
        f"{ts_prefix}-{run_id}-e2e-{Path(spec).stem}.verdict.json" for spec, _status in e2e_rows
    ]
    verdict_refs: dict[str, str] = {}
    for slot in gates:
        src = run_dir / f"{slot}.verdict.json"
        name = f"{ts_prefix}-{run_id}-gate-{slot}.verdict.json"
        shutil.copyfile(src, asset_dir / name)
        verdict_refs[f"gate-{slot}"] = f"assets/{name}"
    for spec, _status in e2e_rows:
        slug = Path(spec).stem
        src = run_dir / f"e2e-{slug}.verdict.json"
        name = f"{ts_prefix}-{run_id}-e2e-{slug}.verdict.json"
        shutil.copyfile(src, asset_dir / name)
        verdict_refs[spec] = f"assets/{name}"
    doc_text = build_session_doc(
        issue=issue,
        run_id=run_id,
        attempt=attempt,
        fix_sha=fix_sha,
        release=release,
        model=model,
        gates=gates,
        e2e_rows=e2e_rows,
        verdict_refs=verdict_refs,
        result=result_obj,
        r01=r01,
        now=now,
        session_doc_rel=session_doc_rel,
        verdict_dir_rel="docs/testing/sessions/assets/",
    )
    doc_path = root / session_doc_rel
    doc_path.parent.mkdir(parents=True, exist_ok=True)
    doc_path.write_text(doc_text, encoding="utf-8")
    ev_verdict, ev_rc, ev_raw = atip_fn(root, ["evidence", session_doc_rel], None, 120)
    atomic_write_json(run_dir / "evidence.verdict.json", ev_verdict or {"verdict": "error", "raw": tail(ev_raw, 1500)})
    if not ev_verdict or ev_verdict.get("verdict") != "pass":
        reason = f"atip evidence 未通过：{_failure_text(ev_verdict, ev_raw)}"
        _rollback_docs(root, session_doc_rel, asset_names)
        rollback_fn(home=home, repo_root=root, snapshot=release.get("prev_dist_snapshot"), prev_sha=pre_sha, reset_git=True)
        (run_dir / "feedback.md").write_text(reason + "\n", encoding="utf-8")
        return _record_fail(reason, reason)

    # 12) docs 更新与提交
    hints = issue.get("source_hints") or []
    location = "；".join(f"`{h}`" for h in hints[:3]) if hints else f"`{fix_sha[:12]}`"
    docs_mod.update_bug_tracker(
        root,
        loop_id,
        severity=issue["severity"],
        category=issue["category"],
        title=issue["title"],
        page=issue["page"],
        status_text=f"待复测（DSH；fix `{fix_sha[:12]}`，release `{release.get('release_git', '')[:12]}`）",
        location=location,
    )
    block = docs_mod.loop_current_block(
        title=issue["title"],
        loop_id=loop_id,
        round_id=str(issue.get("source", {}).get("round_id", "")),
        local_id=str(issue.get("source", {}).get("local_id", "")),
        page=issue["page"],
        fix_commit=fix_sha,
        release_git=str(release.get("release_git", "")),
        dist_sha256=str(release.get("dist_sha256", "")),
        gates_text="、".join(f"{k}={v}" for k, v in gates.items()),
        evidence_doc=session_doc_rel,
        verdict_files=[f"`{v}`" for v in verdict_refs.values()],
        phase="fixed_pending_retest（待 DSH 复测）",
    )
    docs_mod.prepend_current(root, block)
    doc_paths = ["docs/bug_tracker.md", "docs/handoff/CURRENT.md", session_doc_rel, "docs/testing/sessions/assets/"]
    ok, out_msg = commit_fn(root, f"docs(loop): {loop_id} 修复证据与状态（待 DSH 复测）", doc_paths)
    ati.append({"stage": "docs_commit", "ok": ok})
    if not ok:
        reason = f"docs commit 失败：{tail(out_msg, 500)}"
        _rollback_docs(root, session_doc_rel, asset_names)
        rollback_fn(home=home, repo_root=root, snapshot=release.get("prev_dist_snapshot"), prev_sha=pre_sha, reset_git=True)
        (run_dir / "feedback.md").write_text(reason + "\n", encoding="utf-8")
        return _record_fail(reason, reason)
    final_head = git_head(root)

    # 13) 回执 + 清理
    issue.update(
        {
            "status": "fixed_pending_retest",
            "disposition": "fixed",
            "attempts": attempt,
            "fix_commit": fix_sha,
            "release_git": str(release.get("release_git", "")),
            "deployed_at": str(release.get("built_at", "")),
            "gates": gates,
            "verified_specs": verified,
            "evidence_refs": [session_doc_rel, *verdict_refs.values()],
            "message": f"修复已部署（release {str(release.get('release_git', ''))[:12]}）并通过自动门禁与安全 e2e，待 DSH 复测",
            "updated_at": iso(now),
            "last_feedback": "",
        }
    )
    issue.pop("blocked_reason", None)
    issue.setdefault("history", []).append({"at": iso(now), "event": "fixed_pending_retest", "run_id": run_id, "fix_commit": fix_sha})
    state["runs"][run_id].update(
        {"status": "fixed_pending_retest", "fix_sha": fix_sha, "finished_at": iso(now), "release_git": str(release.get("release_git", "")), "docs_commit_head": final_head}
    )
    write_receipt(home, issue, now)
    append_history(home, {"event": "fixed_pending_retest", "loop_id": loop_id, "run_id": run_id, "fix_commit": fix_sha, "release_git": str(release.get("release_git", ""))})
    _cleanup_worktree(root, wt, branch)
    return {"ok": True, "status": "fixed_pending_retest", "run_id": run_id, "loop_id": loop_id, "ati": ati, "fix_commit": fix_sha, "requested_push": False}
