"""Loop v1 CLI（`scripts/loop` 的实现）。

退出码沿用 atip：0 pass / 1 fail / 2 blocked / 3 invalid-input / 4 error。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from collections import Counter
from datetime import timedelta
from pathlib import Path

from loopctl import deploy as deploy_mod
from loopctl import prune as prune_mod
from loopctl import qa as qa_mod
from loopctl import rounds as rounds_mod
from loopctl import runner
from loopctl.core import (
    DEFAULT_HOME,
    REPO_ROOT,
    LoopBlocked,
    LoopBusy,
    LoopError,
    LoopInputError,
    active_leases,
    atomic_write_json,
    atomic_write_text,
    current_occupy_conflict,
    default_config,
    default_state,
    ensure_home,
    file_lock,
    git_commit_paths,
    git_dirty_summary,
    git_head,
    git_is_clean,
    home_paths,
    iso,
    load_config,
    load_state,
    now_cst,
    opencode_model,
    r01_guard_active,
    read_json,
    save_config,
    save_state,
    write_window_status,
)

EXIT_CODES = {"pass": 0, "fail": 1, "blocked": 2, "invalid-input": 3, "error": 4}
SEVERITY_ORDER = {"blocker": 0, "major": 1, "minor": 2, "trivial": 3}


def _ttl_seconds(value: str, default_minutes: int) -> int:
    text = str(value or "").strip().lower()
    if not text:
        return max(30, default_minutes * 60)
    try:
        if text.endswith("h"):
            return int(float(text[:-1]) * 3600)
        if text.endswith("m"):
            return int(float(text[:-1]) * 60)
        if text.endswith("s"):
            return int(float(text[:-1]))
        return int(float(text) * 60)
    except ValueError as exc:
        raise LoopInputError(f"无法解析 TTL：{value!r}（示例 90m / 2h / 3600s）") from exc


def _result(command: str, verdict: str, *, summary: str = "", steps: list | None = None, failures: list | None = None, **extra) -> dict:
    return {
        "command": command,
        "verdict": verdict,
        "exit_code": EXIT_CODES.get(verdict, 4),
        "summary": summary,
        "steps": list(steps or []),
        "failures": list(failures or []),
        **extra,
    }


def _emit(obj: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(obj, ensure_ascii=False, indent=2))
        return
    print(f"[loop] {obj.get('command', '')} → {obj.get('verdict', 'error')}（exit {obj.get('exit_code', 4)}）")
    if obj.get("summary"):
        print(f"  {obj['summary']}")
    for step in (obj.get("steps") or [])[:40]:
        print(f"  - {step}")
    if obj.get("blocked_reason"):
        print(f"  blocked: {obj['blocked_reason']}")
    for failure in (obj.get("failures") or [])[:10]:
        print(f"  ! {failure.get('id', '')}: {failure.get('first_look', '')}")


def _inbox_rounds(home: Path) -> list[Path]:
    inbox = home_paths(home)["inbox"]
    if not inbox.is_dir():
        return []
    return sorted(p for p in inbox.iterdir() if p.is_dir() and not p.name.startswith(".") and not p.name.endswith(".tmp"))


# ---------------------------------------------------------------- 命令

def cmd_init(home: Path, cfg: dict) -> dict:
    steps: list[str] = []
    ensure_home(home)
    paths = home_paths(home)
    steps.append(f"home={home}")
    if not paths["config"].exists():
        save_config(home, default_config())
        steps.append("写入默认 config.json（写窗口 22:00–06:00 CST、lease_guard=live、r01_guard_until）")
    else:
        steps.append("config.json 已存在，保留")
    if not paths["state_file"].exists():
        save_state(home, default_state())
        steps.append("写入默认 state.json")
    else:
        steps.append("state.json 已存在，保留")
    release = deploy_mod.init_release(home, REPO_ROOT, base_url=cfg["e2e"]["base_url"], api_url=cfg["e2e"]["api_url"])
    steps.append(f"release baseline：git {release.get('release_git', '')[:12]} / health={release.get('health')}")
    return _result("loop init", "pass", summary=f"已初始化 {home}", steps=steps, home=str(home))


def cmd_validate(home: Path, cfg: dict, args) -> dict:
    steps: list[str] = []
    failures: list[dict] = []
    state = load_state(home)
    rounds = _inbox_rounds(home)
    if args.round:
        rounds = [r for r in rounds if r.name == args.round]
        if not rounds:
            raise LoopInputError(f"inbox 中无轮次 {args.round}")
    results: list[dict] = []
    for round_dir in rounds:
        errors, _data, extras = rounds_mod.validate_round(round_dir, cfg)
        if not errors and extras.get("retests"):
            errors = rounds_mod._precheck_retests(home, state, extras["retests"], now_cst())
        item = {
            "round_id": round_dir.name,
            "valid": not errors,
            "issues": sorted(extras.get("issues") or {}),
            "retests": sorted(extras.get("retests") or {}),
            "errors": errors[:20],
        }
        results.append(item)
        if errors:
            failures.append({"id": round_dir.name, "first_look": "; ".join(errors[:5])})
        else:
            steps.append(f"{round_dir.name} 校验通过（{len(item['issues'])} issue / {len(item['retests'])} retest）")
    verdict = "fail" if failures else "pass"
    summary = f"校验 {len(rounds)} 个轮次：{len(rounds) - len(failures)} 通过 / {len(failures)} 失败"
    return _result("loop validate", verdict, summary=summary, steps=steps, failures=failures, rounds=results)


def cmd_status(home: Path, cfg: dict) -> dict:
    now = now_cst()
    paths = home_paths(home)
    state = load_state(home)
    window_ok, window_reason = write_window_status(home, cfg, now)
    paused = read_json(paths["paused"], None)
    release = read_json(paths["release"], None)
    leases = active_leases()
    r01 = r01_guard_active(cfg, now)
    counts = Counter(issue.get("status", "unknown") for issue in state["issues"].values())
    pending_retest = sorted(
        loop_id for loop_id, issue in state["issues"].items() if issue.get("status") == "fixed_pending_retest"
    )
    recent_runs = sorted(state["runs"].items(), key=lambda kv: str(kv[1].get("started_at", "")), reverse=True)[:5]
    recent_rounds = sorted(state.get("rounds", {}).items(), key=lambda kv: str(kv[1].get("ingested_at", "")), reverse=True)[:5]
    inbox = [p.name for p in _inbox_rounds(home)]
    info = {
        "home": str(home),
        "now": iso(now),
        "window": {"open": window_ok, "reason": window_reason},
        "paused": paused,
        "git": {"head": git_head(REPO_ROOT)[:12], "clean": git_is_clean(REPO_ROOT), "dirty": git_dirty_summary(REPO_ROOT)},
        "release": release,
        "leases": leases,
        "r01_guard": r01,
        "inbox_rounds": inbox,
        "counts": dict(counts),
        "models": {"fix": opencode_model(cfg, "fix"), "chore": opencode_model(cfg, "chore")},
        "pending_retest": pending_retest,
        "recent_runs": [{"run_id": k, **{kk: v.get(kk) for kk in ("loop_id", "status", "attempt", "started_at", "fix_sha")}} for k, v in recent_runs],
        "recent_rounds": [{"round_id": k, **{kk: v.get(kk) for kk in ("status", "tester", "ingested_at", "new", "retests")}} for k, v in recent_rounds],
        "last_tick": state.get("last_tick"),
    }
    steps = [
        f"窗口：{'open' if window_ok else 'closed'}（{window_reason}）",
        f"paused：{'yes' if paused else 'no'}；r01_guard={'active' if r01 else 'inactive'}；active_leases={len(leases)}",
        f"队列：{dict(counts)}；inbox：{inbox or '—'}",
        f"模型：fix={opencode_model(cfg, 'fix')}；chore={opencode_model(cfg, 'chore')}",
        f"待 DSH 复测：{', '.join(pending_retest) or '—'}",
        f"git：{info['git']['head']} {'clean' if info['git']['clean'] else 'DIRTY: ' + info['git']['dirty']}",
        f"release：{((release or {}).get('release_git', '') or '—')[:12]}（health={(release or {}).get('health', '—')}）",
    ]
    return _result("loop status", "pass", summary=f"{sum(counts.values())} 个问题 / {len(inbox)} 个待处理轮次", steps=steps, status=info)


def cmd_tick(home: Path, cfg: dict, args, agent: str) -> dict:
    ensure_home(home)
    paths = home_paths(home)
    now = now_cst()
    steps: list[str] = []
    failures: list[dict] = []
    with file_lock(paths["lock"]):
        state = load_state(home)
        ingest = rounds_mod.ingest_rounds(home, state, cfg, REPO_ROOT, commit_fn=git_commit_paths, now=now, dry_run=args.dry_run)
        steps.extend(ingest.get("steps") or [])
        for rec in ingest.get("rounds") or []:
            if rec.get("action") in ("rejected", "would_reject"):
                failures.append({"id": f"round:{rec.get('round_id')}", "first_look": "; ".join(rec.get("errors") or [])[:500]})
        candidates = sorted(
            [i for i in state["issues"].values() if i.get("status") in ("queued", "reopened")],
            key=lambda i: (SEVERITY_ORDER.get(i.get("severity"), 9), i.get("created_at", ""), i.get("loop_id", "")),
        )
        if args.dry_run:
            planned_new = [
                p for rec in (ingest.get("rounds") or [])
                for p in (rec.get("would_create") or [])
                if not p.get("duplicate_of")
            ]
            pending = [c["loop_id"] for c in candidates] + [f"(new:{p['local_id']})" for p in planned_new]
            steps.append(f"dry-run：待修复 {pending}")
            if planned_new:
                steps.append(
                    "dry-run：将新建 "
                    + "；".join(f"{p['local_id']}→{p['title']}" for p in planned_new)
                )
            rounds_mod.write_pending(home, state, cfg, "dry-run（未执行修复）")
            verdict = "fail" if failures else "pass"
            return _result("loop tick", verdict, summary=f"dry-run：{len(pending)} 个待修复 / {len(failures)} 个失败", steps=steps, failures=failures, dry_run=True)

        blocked_reason = ""
        if candidates:
            if read_json(paths["paused"], None) is not None:
                blocked_reason = "loop 已暂停（scripts/loop resume）"
            else:
                window_ok, window_reason = write_window_status(home, cfg, now)
                if not window_ok:
                    blocked_reason = "写窗口未开放：" + window_reason
                elif not git_is_clean(REPO_ROOT):
                    blocked_reason = "主树 git status 不干净：" + git_dirty_summary(REPO_ROOT)
                else:
                    occupy = current_occupy_conflict(REPO_ROOT)
                    if occupy:
                        blocked_reason = "CURRENT.md 占用冲突：" + occupy
        fixed: list[str] = []
        blocked_issues: list[dict] = []
        if blocked_reason:
            steps.append("blocked：" + blocked_reason)
        else:
            for issue in candidates[: int(cfg.get("max_issues_per_tick", 2))]:
                conflict = None
                if issue.get("live_devices"):
                    from loopctl.core import lease_conflict

                    conflict = lease_conflict(cfg, issue.get("live_devices") or [])
                if conflict:
                    steps.append(f"{issue['loop_id']} blocked：{conflict}")
                    blocked_issues.append({"loop_id": issue["loop_id"], "reason": conflict})
                    continue
                res = runner.run_fix(home, state, cfg, issue, REPO_ROOT)
                suffix = f"：{res.get('reason')}" if res.get("reason") else ""
                steps.append(f"{issue['loop_id']} run {res.get('run_id')} → {res.get('status')}{suffix}")
                if res.get("ok"):
                    fixed.append(issue["loop_id"])
                elif res.get("status") == "needs_human":
                    failures.append({"id": issue["loop_id"], "first_look": "needs_human：" + str(res.get("reason", ""))[:300]})
                elif res.get("status") == "blocked":
                    failures.append({"id": issue["loop_id"], "first_look": str(res.get("reason", ""))[:400]})
        note = blocked_reason or (f"本轮修复 {fixed}" if fixed else "无待修复")
        rounds_mod.write_pending(home, state, cfg, note)
        state["last_tick"] = iso(now)
        save_state(home, state)
        if failures:
            verdict = "fail"
        elif blocked_reason or blocked_issues:
            verdict = "blocked"
        else:
            verdict = "pass"
        summary = f"修复 {fixed or '无'}；失败 {len(failures)}；blocked {len(blocked_issues) + (1 if blocked_reason else 0)}"
        return _result(
            "loop tick", verdict, summary=summary, steps=steps, failures=failures,
            fixed=fixed, blocked_issues=blocked_issues, blocked_reason=blocked_reason or None, agent=agent,
        )


def cmd_window(home: Path, cfg: dict, args) -> dict:
    paths = home_paths(home)
    ensure_home(home)
    now = now_cst()
    if args.action == "close":
        try:
            paths["window"].unlink()
            return _result("loop window close", "pass", summary="写窗口已关闭", steps=["已删除 state/window.json"])
        except FileNotFoundError:
            return _result("loop window close", "pass", summary="无手动窗口（已是关闭状态）")
    ttl_s = _ttl_seconds(args.ttl, 90)
    expires = now + timedelta(seconds=ttl_s)
    payload = {
        "opened_at": iso(now),
        "expires_at": iso(expires),
        "ttl_s": ttl_s,
        "reason": args.reason or "",
        "agent": args.agent or "human",
    }
    atomic_write_json(paths["window"], payload)
    return _result(
        "loop window open", "pass", summary=f"写窗口已开至 {iso(expires)}（ttl {ttl_s}s）",
        steps=[f"reason={payload['reason']}", "到期自动失效；close 可提前关闭"], window=payload,
    )


def cmd_pause(home: Path, cfg: dict, args) -> dict:
    paths = home_paths(home)
    ensure_home(home)
    if getattr(args, "action", "pause") == "resume":
        try:
            paths["paused"].unlink()
        except FileNotFoundError:
            pass
        return _result("loop resume", "pass", summary="loop 已恢复", steps=["已删除 state/paused.json"])
    payload = {"paused_at": iso(), "reason": args.reason or "", "agent": args.agent or "human"}
    atomic_write_json(paths["paused"], payload)
    return _result("loop pause", "pass", summary="loop 已暂停（tick 将返回 blocked）", steps=[f"reason={payload['reason']}"], paused=payload)


def _find_issue(state: dict, loop_id: str) -> dict:
    issue = state["issues"].get(loop_id)
    if not issue:
        raise LoopInputError(f"未知 LOOP ID：{loop_id}")
    return issue


def cmd_retry(home: Path, cfg: dict, args) -> dict:
    state = load_state(home)
    issue = _find_issue(state, args.loop_id)
    issue["status"] = "queued"
    issue["attempts"] = 0
    issue["last_feedback"] = ""
    issue["message"] = f"人工 retry：{args.reason or ''}"[:500]
    issue.pop("blocked_reason", None)
    issue["updated_at"] = iso()
    issue.setdefault("history", []).append({"at": iso(), "event": "manual_retry", "reason": args.reason or ""})
    rounds_mod.write_receipt(home, issue)
    save_state(home, state)
    return _result("loop retry", "pass", summary=f"{args.loop_id} 已重置为 queued（attempts=0）", steps=[f"reason={args.reason or ''}"])


def cmd_close(home: Path, cfg: dict, args) -> dict:
    state = load_state(home)
    issue = _find_issue(state, args.loop_id)
    now = now_cst()
    issue["status"] = "closed"
    issue["disposition"] = "closed_by_human"
    issue["message"] = f"人工关闭：{args.reason or ''}"[:500]
    issue["resolved_at"] = iso(now)
    issue["updated_at"] = iso(now)
    issue.setdefault("history", []).append({"at": iso(now), "event": "manual_close", "reason": args.reason or ""})
    rounds_mod.write_receipt(home, issue, now)
    save_state(home, state)
    from loopctl import docs as docs_mod

    docs_mod.update_bug_tracker(
        REPO_ROOT, args.loop_id, severity=issue["severity"], category=issue["category"],
        title=issue["title"], page=issue["page"],
        status_text=f"已关闭（人工：{(args.reason or '')[:60]}）",
        location=rounds_mod._location_for(issue),
    )
    block = docs_mod.loop_current_block(
        title=issue["title"], loop_id=args.loop_id,
        round_id=str(issue.get("source", {}).get("round_id", "")),
        local_id=str(issue.get("source", {}).get("local_id", "")),
        page=issue["page"], fix_commit=issue.get("fix_commit", ""),
        release_git=issue.get("release_git", ""), dist_sha256="", gates_text="人工关闭",
        evidence_doc="—", verdict_files=[], phase=f"closed（人工：{(args.reason or '')[:60]}）",
    )
    docs_mod.prepend_current(REPO_ROOT, block)
    ok, out = git_commit_paths(REPO_ROOT, f"docs(loop): 人工关闭 {args.loop_id}（{args.reason or ''}）"[:80], ["docs/bug_tracker.md", "docs/handoff/CURRENT.md"])
    if not ok:
        return _result("loop close", "blocked", summary=f"{args.loop_id} 已关闭，但 docs commit 失败：{out[:200]}", steps=[f"docs commit: {out[:300]}"])
    return _result("loop close", "pass", summary=f"{args.loop_id} 已人工关闭", steps=["bug_tracker/CURRENT 已更新并提交"])


def cmd_show(home: Path, cfg: dict, args) -> dict:
    state = load_state(home)
    issue = _find_issue(state, args.loop_id)
    paths = home_paths(home)
    receipt = read_json(paths["outbox_receipts"] / f"{args.loop_id}.json", None)
    runs = [state["runs"][r] for r in issue.get("run_ids", []) if r in state.get("runs", {})]
    return _result(
        "loop show", "pass", summary=f"{args.loop_id} {issue['status']}：{issue['title']}",
        steps=[f"status={issue['status']} attempts={issue.get('attempts', 0)} fix={issue.get('fix_commit', '')[:12]} release={issue.get('release_git', '')[:12]}"],
        issue={k: v for k, v in issue.items() if k != "history"}, receipt=receipt, runs=runs,
    )


def cmd_qa_token(home: Path, cfg: dict, args) -> dict:
    paths = home_paths(home)
    ensure_home(home)
    now = now_cst()
    if args.revoke:
        token_file = paths["qa_token"]
        token = token_file.read_text(encoding="utf-8").strip() if token_file.is_file() else ""
        revoked = False
        if token:
            try:
                revoked = qa_mod.logout(cfg, token)
            except Exception:  # noqa: BLE001 - 吊销失败不阻止删除本地 token
                revoked = False
        try:
            token_file.unlink()
        except FileNotFoundError:
            pass
        meta = read_json(paths["qa_meta"], None)
        if isinstance(meta, dict):
            meta["revoked"] = True
            meta["revoked_at"] = iso(now)
            atomic_write_json(paths["qa_meta"], meta)
        return _result("loop qa-token --revoke", "pass", summary="QA token 已吊销并删除", steps=[f"logout={revoked}", f"path={token_file}"])
    ttl_s = _ttl_seconds(getattr(args, "ttl", ""), int(cfg.get("qa_token_ttl_minutes", 30)))
    token = qa_mod.login(cfg)
    expires = now + timedelta(seconds=ttl_s)
    atomic_write_text(paths["qa_token"], token + "\n", mode=0o600)
    user, _pwd = qa_mod.read_credentials(cfg)
    meta = {"issued_at": iso(now), "expires_at": iso(expires), "ttl_s": ttl_s, "user": user, "revoked": False, "agent": args.agent or "human"}
    atomic_write_json(paths["qa_meta"], meta)
    return _result(
        "loop qa-token", "pass", summary=f"token 已生成（path={paths['qa_token']}，过期 {iso(expires)}）",
        steps=[f"expires_at={iso(expires)}", "DSH 用 scp 拉取临时文件，禁止 cat/写入文档"], path=str(paths["qa_token"]), expires_at=iso(expires),
    )


def cmd_install_timer(home: Path, cfg: dict, args) -> dict:
    ensure_home(home)
    paths = home_paths(home)
    systemd_dir = paths["systemd"]
    service = f"""[Unit]
Description=IPPBX Loop tick (auto fix in write window)
After=network-online.target

[Service]
Type=oneshot
User=root
WorkingDirectory={REPO_ROOT}
ExecStart={REPO_ROOT}/scripts/loop tick --once --json
SuccessExitStatus=0 2
Environment=ATIP_LOOP_DIR={home}
"""
    timer = """[Unit]
Description=IPPBX Loop tick timer

[Timer]
OnCalendar=*:0/15
Persistent=true
RandomizedDelaySec=60

[Install]
WantedBy=timers.target
"""
    atomic_write_text(systemd_dir / "loop-tick.service", service)
    atomic_write_text(systemd_dir / "loop-tick.timer", timer)
    prune_service = f"""[Unit]
Description=IPPBX Loop prune (retention cleanup)
After=network-online.target

[Service]
Type=oneshot
User=root
WorkingDirectory={REPO_ROOT}
ExecStart={REPO_ROOT}/scripts/loop prune --apply --json
Environment=ATIP_LOOP_DIR={home}
"""
    prune_timer = """[Unit]
Description=IPPBX Loop prune timer

[Timer]
OnCalendar=*-*-* 04:30:00 Asia/Shanghai
Persistent=true
RandomizedDelaySec=600

[Install]
WantedBy=timers.target
"""
    atomic_write_text(systemd_dir / "loop-prune.service", prune_service)
    atomic_write_text(systemd_dir / "loop-prune.timer", prune_timer)
    unit_names = ("loop-tick.service", "loop-tick.timer", "loop-prune.service", "loop-prune.timer")
    steps = [f"units 已写入 {systemd_dir}（tick 每 15 分钟 + prune 每日 04:30）"]
    if not args.enable:
        steps.append("未 enable（默认只写 unit；加 --enable 安装并启动 timer）")
        return _result("loop install-timer", "pass", summary="timer unit 已生成（dry-run，未 enable）", steps=steps)
    target = Path("/etc/systemd/system")
    try:
        for name in unit_names:
            shutil.copyfile(systemd_dir / name, target / name)
        proc = subprocess.run(["systemctl", "daemon-reload"], capture_output=True, text=True, timeout=60)
        if proc.returncode != 0:
            raise LoopBlocked(f"systemctl daemon-reload 失败：{proc.stderr.strip()[:200]}")
        proc = subprocess.run(
            ["systemctl", "enable", "--now", "loop-tick.timer", "loop-prune.timer"],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if proc.returncode != 0:
            raise LoopBlocked(f"systemctl enable --now timer 失败：{proc.stderr.strip()[:200]}")
    except PermissionError as exc:
        raise LoopBlocked(f"无权限安装 systemd unit：{exc}") from exc
    steps.append("已 daemon-reload + enable --now loop-tick.timer + loop-prune.timer")
    return _result(
        "loop install-timer",
        "pass",
        summary="loop-tick.timer 已启用（每 15 分钟；仅写窗口内会进入修复）+ loop-prune.timer 已启用（每日 04:30 保留清理）",
        steps=steps,
    )


def cmd_prune(home: Path, cfg: dict, args) -> dict:
    ensure_home(home)
    state = load_state(home)
    prune_cfg = cfg.get("prune") if isinstance(cfg.get("prune"), dict) else {}
    keep_runs = args.keep_runs if args.keep_runs is not None else int(prune_cfg.get("keep_runs", prune_mod.DEFAULT_KEEP_RUNS))
    keep_days = args.keep_days if args.keep_days is not None else int(prune_cfg.get("keep_days", prune_mod.DEFAULT_KEEP_DAYS))
    keep_snapshots = (
        args.keep_snapshots if args.keep_snapshots is not None else int(prune_cfg.get("keep_snapshots", prune_mod.DEFAULT_KEEP_SNAPSHOTS))
    )
    if args.apply:
        with file_lock(home_paths(home)["lock"]):
            res = prune_mod.run_prune(
                home, state, cfg, apply=True,
                keep_runs=keep_runs, keep_days=keep_days, keep_snapshots=keep_snapshots,
            )
    else:
        res = prune_mod.run_prune(
            home, state, cfg, apply=False,
            keep_runs=keep_runs, keep_days=keep_days, keep_snapshots=keep_snapshots,
        )
    plan = res["plan"]
    deleted = res["deleted"]
    candidates = {
        "sessions": len(plan["sessions"]["candidates"]),
        "runs": len(plan["runs"]["candidates"]),
        "snapshots": len(plan["snapshots"]["candidates"]),
        "rejected": len(plan["rejected"]["candidates"]),
    }
    rule = (
        f"保留：run/会话最近 {plan['retention']['keep_runs']} 个或 {plan['retention']['keep_days']} 天内；"
        f"快照最近 {plan['retention']['keep_snapshots']} 份或 {plan['retention']['keep_days']} 天内（含引用）；"
        f"rejected 最近 {plan['retention']['keep_runs']} 个或 {plan['retention']['keep_days']} 天内"
    )
    steps = [rule, f"候选：会话 {candidates['sessions']}、run {candidates['runs']}、快照 {candidates['snapshots']}、rejected {candidates['rejected']}"]
    if args.apply:
        steps.append(
            f"已清理：会话 {len(deleted['sessions'])}、run {len(deleted['runs'])}、"
            f"快照 {len(deleted['snapshots'])}、rejected {len(deleted['rejected'])}"
        )
        summary = (
            f"清理完成：会话 {len(deleted['sessions'])}、run {len(deleted['runs'])}、"
            f"快照 {len(deleted['snapshots'])}、rejected {len(deleted['rejected'])}"
        )
    else:
        summary = (
            f"dry-run：待清理 会话 {candidates['sessions']}、run {candidates['runs']}、"
            f"快照 {candidates['snapshots']}、rejected {candidates['rejected']}（加 --apply 执行）"
        )
    errors = res.get("errors") or []
    failures = [{"id": f"prune-{i}", "first_look": msg} for i, msg in enumerate(errors)]
    if errors:
        return _result("loop prune", "fail", summary=f"{summary}；{len(errors)} 项失败", steps=steps, plan=plan, applied=args.apply, errors=errors, failures=failures)
    return _result("loop prune", "pass", summary=summary, steps=steps, plan=plan, applied=args.apply, errors=errors)


# ---------------------------------------------------------------- 解析

def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="scripts/loop", description="Loop v1 节拍器与契约 CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="初始化 /opt/loop 与 baseline release")
    p_val = sub.add_parser("validate", help="只读校验 inbox 轮次")
    p_val.add_argument("--round")
    sub.add_parser("status", help="队列/窗口/lease/release/最近 run")
    p_tick = sub.add_parser("tick", help="校验→修复→门禁→部署→e2e→证据→回执")
    p_tick.add_argument("--once", action="store_true", help="执行一轮（默认）")
    p_tick.add_argument("--dry-run", action="store_true")

    p_win = sub.add_parser("window", help="手动写窗口")
    p_win.add_argument("action", choices=["open", "close"])
    p_win.add_argument("--ttl", default="90m")
    p_win.add_argument("--reason", default="")
    p_win.add_argument("--agent", default="human")

    p_pause = sub.add_parser("pause", help="暂停 loop")
    p_pause.add_argument("--reason", default="")
    p_pause.add_argument("--agent", default="human")
    p_resume = sub.add_parser("resume", help="恢复 loop")
    p_resume.add_argument("--reason", default="")

    p_retry = sub.add_parser("retry", help="人工重试 LOOP")
    p_retry.add_argument("loop_id")
    p_retry.add_argument("--reason", default="")
    p_close = sub.add_parser("close", help="人工关闭 LOOP")
    p_close.add_argument("loop_id")
    p_close.add_argument("--reason", default="")
    p_show = sub.add_parser("show", help="查看 LOOP 详情")
    p_show.add_argument("loop_id")

    p_qt = sub.add_parser("qa-token", help="生成/吊销 QA 短时 token")
    p_qt.add_argument("--ttl", default="")
    p_qt.add_argument("--revoke", action="store_true")
    p_qt.add_argument("--agent", default="human")

    p_tm = sub.add_parser("install-timer", help="生成/安装 systemd timer")
    p_tm.add_argument("--enable", action="store_true")
    p_tm.add_argument("--dry-run", action="store_true")

    p_prune = sub.add_parser("prune", help="按保留策略清理旧 run/会话/快照/被拒轮次（默认 dry-run）")
    p_prune.add_argument("--apply", action="store_true", help="真正删除（默认仅预览）")
    p_prune.add_argument("--keep-runs", type=int, default=None, help="保留最近 N 个 run/会话/rejected（默认 100）")
    p_prune.add_argument("--keep-days", type=int, default=None, help="保留最近 N 天（默认 180）")
    p_prune.add_argument("--keep-snapshots", type=int, default=None, help="保留最近 N 份 dist 快照（默认 3）")
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    as_json = False
    agent = ""
    home_arg = ""
    rest: list[str] = []
    i = 0
    while i < len(argv):
        item = argv[i]
        if item == "--json":
            as_json = True
            i += 1
        elif item == "--agent" and i + 1 < len(argv):
            agent = argv[i + 1]
            i += 2
        elif item.startswith("--agent="):
            agent = item.split("=", 1)[1]
            i += 1
        elif item == "--home" and i + 1 < len(argv):
            home_arg = argv[i + 1]
            i += 2
        elif item.startswith("--home="):
            home_arg = item.split("=", 1)[1]
            i += 1
        else:
            rest.append(item)
            i += 1
    parser = _build_parser()
    try:
        args = parser.parse_args(rest)
    except SystemExit as exc:
        code = 3 if exc.code not in (0, None) else 0
        if code:
            _emit(_result("loop", "invalid-input", summary="参数错误（--help 查看用法）"), as_json)
        return code
    home = Path(home_arg or os.environ.get("ATIP_LOOP_DIR") or DEFAULT_HOME)
    if agent:
        os.environ["ATIP_AGENT"] = agent
    command_name = f"loop {args.command}"
    try:
        ensure_home(home)
        cfg = load_config(home)
        effective_agent = agent or str(cfg.get("agent") or "loop-opencode")
        if args.command == "init":
            obj = cmd_init(home, cfg)
        elif args.command == "validate":
            obj = cmd_validate(home, cfg, args)
        elif args.command == "status":
            obj = cmd_status(home, cfg)
        elif args.command == "tick":
            obj = cmd_tick(home, cfg, args, effective_agent)
        elif args.command == "window":
            obj = cmd_window(home, cfg, args)
        elif args.command == "pause":
            obj = cmd_pause(home, cfg, args)
        elif args.command == "resume":
            args.action = "resume"
            obj = cmd_pause(home, cfg, args)
        elif args.command == "retry":
            obj = cmd_retry(home, cfg, args)
        elif args.command == "close":
            obj = cmd_close(home, cfg, args)
        elif args.command == "show":
            obj = cmd_show(home, cfg, args)
        elif args.command == "qa-token":
            obj = cmd_qa_token(home, cfg, args)
        elif args.command == "install-timer":
            obj = cmd_install_timer(home, cfg, args)
        elif args.command == "prune":
            obj = cmd_prune(home, cfg, args)
        else:  # pragma: no cover - argparse 已限制
            raise LoopInputError(f"未知命令：{args.command}")
    except LoopBusy as exc:
        obj = _result(command_name, "blocked", summary=exc.message, blocked_reason=exc.message, failures=[{"id": "lock", "first_look": exc.message}])
    except LoopBlocked as exc:
        obj = _result(command_name, "blocked", summary=exc.message, blocked_reason=exc.message, failures=[{"id": "blocked", "first_look": exc.message}])
    except LoopInputError as exc:
        obj = _result(command_name, "invalid-input", summary=exc.message, failures=[{"id": "input", "first_look": exc.message}])
    except LoopError as exc:
        obj = _result(command_name, "error", summary=exc.message, failures=[{"id": "error", "first_look": exc.message}])
    except Exception as exc:  # noqa: BLE001 - CLI 需要稳定退出码
        message = f"{type(exc).__name__}: {exc}"
        obj = _result(command_name, "error", summary=message, failures=[{"id": "error", "first_look": message}])
    _emit(obj, as_json)
    return int(obj.get("exit_code", 4))


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
