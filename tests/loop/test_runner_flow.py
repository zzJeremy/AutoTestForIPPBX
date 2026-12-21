"""run_fix 端到端（注入 fakes）：成功闭环、e2e 失败回滚、非 fixed→needs_human、diff 校验失败。"""

from __future__ import annotations

import subprocess
from datetime import datetime
from pathlib import Path

from _loop_helpers import (
    git_head,
    git_run,
    init_git_repo,
    loop_home,
    make_issue_record,
    write_json,
)

from loopctl import runner

NOW = datetime.fromisoformat("2026-12-16T22:30:00+08:00")


def _commit_fn(root, msg, paths):
    subprocess.run(["git", "-C", str(root), "add", "-A", "--", *paths], capture_output=True, text=True)
    proc = subprocess.run(["git", "-C", str(root), "commit", "-m", msg], capture_output=True, text=True)
    return proc.returncode == 0, (proc.stdout or "") + (proc.stderr or "")


def _setup(tmp_path, *, files_result=None, disposition="fixed", modify=True, leak_main=False):
    repo = tmp_path / "repo"
    pre_sha = init_git_repo(repo, extra_files={".gitignore": "web/dist/\nnode_modules/\n"})
    home, cfg, state = loop_home(tmp_path)
    issue = make_issue_record("LOOP-001", status="queued")
    issue["disposition"] = ""
    issue["attempts"] = 0
    issue["fix_commit"] = ""
    issue["release_git"] = ""
    state["issues"]["LOOP-001"] = issue

    calls = {"atip": [], "deploy": [], "rollback": [], "opencode": []}

    def fake_atip(root_arg, args, env, timeout):
        calls["atip"].append({"root": Path(root_arg), "args": list(args), "env": dict(env or {})})
        if args[:2] == ["gate", "prompt"]:
            return {"verdict": "pass"}, 0, ""
        if args[:2] == ["e2e", "--web"]:
            if getattr(fake_atip, "fail_e2e", False):
                return {"verdict": "fail", "failures": [{"id": "e2e", "first_look": "boom"}]}, 1, "boom"
            return {"verdict": "pass"}, 0, ""
        if args[:1] == ["evidence"]:
            return {"verdict": "pass"}, 0, ""
        return {"verdict": "pass"}, 0, ""

    def fake_opencode(config, wt, prompt_path, loop_id, run_dir):
        calls["opencode"].append({"wt": Path(wt), "prompt": Path(prompt_path).read_text(encoding="utf-8")})
        if modify:
            (Path(wt) / "web" / "index.html").write_text(
                "<!doctype html>\n<title>loop</title>\n<main>v2-fixed</main>\n", encoding="utf-8"
            )
        if leak_main:
            (repo / "web" / "index.html").write_text("hacked\n", encoding="utf-8")
            (repo / "web" / "public").mkdir(parents=True, exist_ok=True)
            (repo / "web" / "public" / "favicon.ico").write_bytes(b"")
        write_json(Path(run_dir) / "result.json", {
            "schema_version": "1.0",
            "run_id": Path(run_dir).name,
            "loop_id": loop_id,
            "disposition": disposition,
            "summary": "已修复筛选刷新问题",
            "files": list(files_result) if files_result is not None else ["web/index.html"],
            "root_cause": "筛选后未重新请求列表",
            "fix_notes": "筛选变更时触发 loadCases",
            "tests_run": [{"cmd": "scripts/atip check", "result": "pass"}],
            "tests_added": [],
        })
        return 0, '{"type":"text","text":"done"}\n'

    def fake_deploy(**kw):
        calls["deploy"].append(kw)
        release = {
            "schema_version": "1.0",
            "release_git": kw["git_sha"],
            "built_at": "2026-12-16T22:30:00+08:00",
            "dist_sha256": "e" * 64,
            "deployed_components": ["web"],
            "services_restarted": [],
            "health": "ok",
            "loop_run": kw["run_id"],
            "prev_dist_snapshot": "snap-1",
            "baseline": False,
        }
        write_json(home / "outbox" / "release.json", release)
        return {"ok": True, "release": release, "snapshot": "snap-1"}

    def fake_rollback(**kw):
        calls["rollback"].append(kw)
        if kw.get("reset_git") and kw.get("prev_sha"):
            git_run(repo, "reset", "--hard", kw["prev_sha"])
        return {"ok": True, "restored_dist": True, "git_reset": bool(kw.get("reset_git"))}

    def fake_token(config):
        return "tok-abc"

    return {
        "repo": repo, "home": home, "cfg": cfg, "state": state, "issue": issue, "pre_sha": pre_sha,
        "calls": calls, "atip_fn": fake_atip, "opencode_fn": fake_opencode,
        "deploy_fn": fake_deploy, "rollback_fn": fake_rollback,
        "commit_fn": _commit_fn, "token_fn": fake_token, "fake_atip": fake_atip,
    }


def _run(ctx, **over):
    kw = {
        "atip_fn": ctx["atip_fn"], "opencode_fn": ctx["opencode_fn"], "deploy_fn": ctx["deploy_fn"],
        "rollback_fn": ctx["rollback_fn"], "commit_fn": ctx["commit_fn"], "token_fn": ctx["token_fn"],
        "now": NOW,
    }
    kw.update(over)
    return runner.run_fix(ctx["home"], ctx["state"], ctx["cfg"], ctx["issue"], ctx["repo"], **kw)


def test_run_fix_success_full_loop(tmp_path):
    ctx = _setup(tmp_path)
    res = _run(ctx)
    assert res["ok"] is True, res
    assert res["status"] == "fixed_pending_retest"
    fix_sha = res["fix_commit"]
    repo, home, issue, calls = ctx["repo"], ctx["home"], ctx["issue"], ctx["calls"]
    pre_sha = ctx["pre_sha"]

    # 状态与回执
    assert issue["status"] == "fixed_pending_retest"
    assert issue["attempts"] == 1
    assert issue["fix_commit"] == fix_sha
    assert issue["gates"] == {"check": "pass", "unit": "pass", "front": "pass"}
    assert issue["verified_specs"] == ["tests/simple-test.spec.ts"]
    assert issue["release_git"] == fix_sha
    receipt = __import__("json").loads((home / "outbox" / "receipts" / "LOOP-001.json").read_text(encoding="utf-8"))
    assert receipt["status"] == "fixed_pending_retest" and receipt["fix_commit"] == fix_sha

    # gate prompt 在主树；门禁在 worktree（!= 主树）；e2e 在合并后主树
    gate_calls = [c for c in calls["atip"] if c["args"][:2] == ["gate", "prompt"]]
    assert len(gate_calls) == 1 and gate_calls[0]["root"] == repo
    gate_slots = [c for c in calls["atip"] if c["args"] in (["check"], ["unit"], ["front", "all"])]
    assert [c["args"] for c in gate_slots] == [["check"], ["unit"], ["front", "all"]]
    assert all(c["root"] != repo and c["root"].name.startswith("run-") for c in gate_slots)
    e2e_calls = [c for c in calls["atip"] if c["args"][:2] == ["e2e", "--web"]]
    assert len(e2e_calls) == 1 and e2e_calls[0]["root"] == repo
    assert e2e_calls[0]["env"]["IPPBX_E2E_TOKEN"] == "tok-abc"
    assert e2e_calls[0]["env"]["IPPBX_E2E_BASE_URL"] == "http://localhost:8888"
    ev_calls = [c for c in calls["atip"] if c["args"][:1] == ["evidence"]]
    assert len(ev_calls) == 1

    # 部署参数
    assert len(calls["deploy"]) == 1
    dep = calls["deploy"][0]
    assert dep["git_sha"] == fix_sha and dep["prev_sha"] == pre_sha and dep["components"] == ["web"]

    # 主树：fix 已合并 + docs commit；任务卡存在
    assert git_head(repo) != pre_sha and git_head(repo) != fix_sha
    assert "v2-fixed" in (repo / "web" / "index.html").read_text(encoding="utf-8")
    assert (repo / "docs" / "tasks" / "LOOP-001.yaml").is_file()
    assert "| LOOP-001 |" in (repo / "docs" / "bug_tracker.md").read_text(encoding="utf-8")
    current = (repo / "docs" / "handoff" / "CURRENT.md").read_text(encoding="utf-8")
    assert "LOOP-001" in current and "fixed_pending_retest" in current

    # 证据文档与 verdict
    doc = repo / "docs" / "testing" / "sessions" / "2026-12-16-2230-loop-opencode-LOOP-001.md"
    assert doc.is_file()
    text = doc.read_text(encoding="utf-8")
    assert f"- Git：HEAD {fix_sha}" in text
    assets = sorted((repo / "docs" / "testing" / "sessions" / "assets").glob("*-gate-check.verdict.json"))
    assert assets, "gate-check verdict 未落盘"
    assert "assets/" in text

    # worktree/分支已清理
    assert not (home / "worktrees").exists() or not any((home / "worktrees").iterdir())
    assert git_run(repo, "branch", "--list", "loop/*").strip() == ""


def test_run_fix_e2e_failure_rolls_back(tmp_path):
    ctx = _setup(tmp_path)
    ctx["fake_atip"].fail_e2e = True
    res = _run(ctx)
    assert res["ok"] is False
    assert res["status"] == "queued"  # attempt 1 < max_attempts 2
    assert ctx["issue"]["attempts"] == 1
    assert len(ctx["calls"]["rollback"]) == 1
    rb = ctx["calls"]["rollback"][0]
    assert rb["snapshot"] == "snap-1" and rb["prev_sha"] == ctx["pre_sha"] and rb["reset_git"] is True
    assert git_head(ctx["repo"]) == ctx["pre_sha"]
    assert "v1" in (ctx["repo"] / "web" / "index.html").read_text(encoding="utf-8")
    assert not (ctx["repo"] / "docs" / "testing" / "sessions" / "2026-12-16-2230-loop-opencode-LOOP-001.md").exists()
    assert not any((ctx["home"] / "worktrees").iterdir()) if (ctx["home"] / "worktrees").exists() else True
    assert git_run(ctx["repo"], "branch", "--list", "loop/*").strip() == ""
    receipt = __import__("json").loads((ctx["home"] / "outbox" / "receipts" / "LOOP-001.json").read_text(encoding="utf-8"))
    assert receipt["status"] == "queued"


def test_run_fix_non_fixed_disposition_needs_human(tmp_path):
    ctx = _setup(tmp_path, disposition="not_reproducible", files_result=[], modify=False)
    res = _run(ctx)
    assert res["ok"] is False
    assert res["status"] == "needs_human"
    issue = ctx["issue"]
    assert issue["status"] == "needs_human" and issue["disposition"] == "not_reproducible"
    assert issue["attempts"] == 0
    assert ctx["calls"]["deploy"] == []
    assert git_head(ctx["repo"]) == ctx["pre_sha"]
    receipt = __import__("json").loads((ctx["home"] / "outbox" / "receipts" / "LOOP-001.json").read_text(encoding="utf-8"))
    assert receipt["status"] == "needs_human"


def test_run_fix_result_files_mismatch_fails_attempt(tmp_path):
    ctx = _setup(tmp_path, files_result=["web/other.html"])
    res = _run(ctx)
    assert res["ok"] is False
    assert res["status"] == "queued"
    assert "校验失败" in res["reason"] or "漏列" in res["reason"] or "多列" in res["reason"]
    assert ctx["calls"]["deploy"] == []
    assert git_head(ctx["repo"]) == ctx["pre_sha"]
    assert ctx["issue"]["attempts"] == 1
    assert not any((ctx["home"] / "worktrees").iterdir()) if (ctx["home"] / "worktrees").exists() else True


def test_run_fix_evidence_failure_rolls_back_and_cleans_docs(tmp_path):
    ctx = _setup(tmp_path)
    base_atip = ctx["atip_fn"]

    def atip_with_ev_fail(root_arg, args, env, timeout):
        if args[:1] == ["evidence"]:
            return {"verdict": "fail", "failures": [{"id": "ev", "first_look": "缺章节"}]}, 1, "缺章节"
        return base_atip(root_arg, args, env, timeout)

    res = _run(ctx, atip_fn=atip_with_ev_fail)
    assert res["ok"] is False and res["status"] == "queued"
    assert len(ctx["calls"]["rollback"]) == 1
    assert git_head(ctx["repo"]) == ctx["pre_sha"]
    repo = ctx["repo"]
    assert not (repo / "docs" / "testing" / "sessions" / "2026-12-16-2230-loop-opencode-LOOP-001.md").exists()
    assert "LOOP-001" not in (repo / "docs" / "bug_tracker.md").read_text(encoding="utf-8")
    assert list((repo / "docs" / "testing" / "sessions" / "assets").glob("*.json")) == []
    assert git_run(repo, "status", "--porcelain").strip() == ""


def test_run_fix_docs_commit_failure_rolls_back(tmp_path):
    ctx = _setup(tmp_path)

    def fail_commit(root, msg, paths):
        assert msg.startswith("docs(loop):")
        return False, "pre-commit atip check failed"

    res = _run(ctx, commit_fn=fail_commit)
    assert res["ok"] is False and res["status"] == "queued"
    assert len(ctx["calls"]["rollback"]) == 1
    repo = ctx["repo"]
    assert git_head(repo) == ctx["pre_sha"]
    assert not (repo / "docs" / "testing" / "sessions" / "2026-12-16-2230-loop-opencode-LOOP-001.md").exists()
    assert "LOOP-001" not in (repo / "docs" / "bug_tracker.md").read_text(encoding="utf-8")
    assert "LOOP-001" not in (repo / "docs" / "handoff" / "CURRENT.md").read_text(encoding="utf-8")
    assert git_run(repo, "status", "--porcelain").strip() == ""


def test_run_fix_fixer_writing_main_tree_is_rejected_and_cleaned(tmp_path):
    ctx = _setup(tmp_path, leak_main=True)
    res = _run(ctx)
    assert res["ok"] is False and res["status"] == "queued"
    assert "主 checkout" in res["reason"]
    assert ctx["calls"]["deploy"] == []
    assert git_head(ctx["repo"]) == ctx["pre_sha"]
    assert "v1" in (ctx["repo"] / "web" / "index.html").read_text(encoding="utf-8")
    assert not (ctx["repo"] / "web" / "public").exists()
    assert git_run(ctx["repo"], "status", "--porcelain").strip() == ""
