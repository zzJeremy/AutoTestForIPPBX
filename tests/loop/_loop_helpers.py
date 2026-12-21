"""Loop 测试辅助：构造合法轮次、临时 git 仓库。"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from loopctl.core import default_state


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def issue_doc(local_id: str = "bad-filter", **kw) -> dict:
    doc = {
        "schema_version": "1.0",
        "local_id": local_id,
        "title": "用例列表按模块筛选后数据不刷新",
        "severity": "major",
        "category": "ui",
        "page": "/cases",
        "steps": ["打开 /cases", "选择模块筛选", "观察列表"],
        "expected": "列表只显示所选模块的用例",
        "actual": "列表仍显示全部用例",
        "evidence": [{"file": "evidence/screen.png", "note": "筛选后截图"}],
        "tester": "dsh-win",
    }
    doc.update(kw)
    return doc


def add_issue(round_dir: Path, local_id: str, *, doc: dict | None = None, files: tuple[str, ...] = ("screen.png",), **kw) -> Path:
    item = round_dir / "issues" / local_id
    (item / "evidence").mkdir(parents=True, exist_ok=True)
    for name in files:
        if name.endswith((".png", ".jpg")):
            (item / "evidence" / name).write_bytes(b"\x89PNG\r\n\x1a\n fake-bytes")
        else:
            (item / "evidence" / name).write_text("log line\n", encoding="utf-8")
    write_json(item / "issue.json", doc or issue_doc(local_id, **kw))
    return item


def add_retest(round_dir: Path, loop_id: str, round_id: str, *, result: str = "pass", tester: str = "dsh-win", release_git: str = "") -> Path:
    item = round_dir / "retests" / loop_id
    (item / "evidence").mkdir(parents=True, exist_ok=True)
    (item / "evidence" / "after.png").write_bytes(b"\x89PNG\r\n\x1a\n fake-bytes")
    write_json(item / "retest.json", {
        "schema_version": "1.0",
        "loop_id": loop_id,
        "round_id": round_id,
        "tester": tester,
        "tested_at": "2026-12-16T22:00:00+08:00",
        "result": result,
        "steps": ["打开 /cases", "选择模块筛选"],
        "expected": "只显示所选模块的用例",
        "actual": "符合预期" if result == "pass" else "仍显示全部用例",
        "release_git": release_git,
        "evidence": [{"file": "evidence/after.png", "note": "复测截图"}],
    })
    return item


def write_round(round_dir: Path, *, round_id: str | None = None, tester: str = "dsh-win", status: str = "completed", issues=(), retests=(), tested_pages=("/cases",), **kw) -> Path:
    round_dir = Path(round_dir)
    round_id = round_id or round_dir.name
    round_dir.mkdir(parents=True, exist_ok=True)
    doc = {
        "schema_version": "1.0",
        "round_id": round_id,
        "tester": tester,
        "started_at": "2026-12-16T21:00:00+08:00",
        "finished_at": "2026-12-16T21:10:00+08:00",
        "status": status,
        "tested_pages": list(tested_pages),
        "issues": list(issues),
        "retests": list(retests),
        "blocked": [],
    }
    doc.update(kw)
    write_json(round_dir / "round.json", doc)
    return round_dir


def make_issue_record(loop_id: str = "LOOP-001", *, status: str = "fixed_pending_retest", release_git: str = "abc1234") -> dict:
    return {
        "loop_id": loop_id,
        "source": {"round_id": "L20261216-01", "local_id": "bad-filter", "tester": "dsh-win"},
        "title": "用例列表按模块筛选后数据不刷新",
        "severity": "major",
        "category": "ui",
        "page": "/cases",
        "steps": ["打开 /cases", "选择模块筛选", "观察列表"],
        "expected": "列表只显示所选模块的用例",
        "actual": "列表仍显示全部用例",
        "source_hints": ["web/src/views/TestCaseList.vue:120"],
        "related": [],
        "evidence": ["evidence/screen.png"],
        "evidence_dir": "evidence/LOOP-001/issue-L20261216-01/evidence",
        "status": status,
        "disposition": "fixed" if status == "fixed_pending_retest" else "",
        "attempts": 1 if status == "fixed_pending_retest" else 0,
        "run_ids": [],
        "fix_commit": "abc1234" if status == "fixed_pending_retest" else "",
        "release_git": release_git if status == "fixed_pending_retest" else "",
        "created_at": "2026-12-16T21:00:00+08:00",
        "updated_at": "2026-12-16T21:00:00+08:00",
        "history": [],
        "duplicates": [],
    }


def release_doc(release_git: str) -> dict:
    return {
        "schema_version": "1.0",
        "release_git": release_git,
        "built_at": "2026-12-16T22:00:00+08:00",
        "dist_sha256": "d" * 64,
        "deployed_components": ["web"],
        "services_restarted": [],
        "health": "ok",
        "baseline": True,
        "loop_run": "",
    }


def git_run(root: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stdout}{proc.stderr}")
    return proc.stdout


def git_head(root: Path) -> str:
    return git_run(root, "rev-parse", "HEAD").strip()


def init_git_repo(root: Path, *, extra_files: dict[str, str] | None = None) -> str:
    """初始化最小 loop 测试仓库，返回初始 commit sha。"""
    root.mkdir(parents=True, exist_ok=True)
    git_run(root, "init", "-b", "master")
    git_run(root, "config", "user.email", "loop-test@example.com")
    git_run(root, "config", "user.name", "Loop Test")
    files = {
        "README.md": "# loop test repo\n",
        "docs/prompts/loop-fixer.md": (
            "# fixer {{RUN_ID}} {{LOOP_ID}} {{ATTEMPT}}/{{MAX_ATTEMPTS}} {{WORKTREE}}\n"
            "{{ISSUE_DATA}}\nresult={{RESULT_PATH}}\nallow={{ALLOWED_DIRS}}\n"
        ),
        "docs/bug_tracker.md": (
            "---\ntitle: bug_tracker\nlast_updated: 2026-12-15\n---\n\n# 缺陷与风险跟踪\n\n## 1. 开放项\n\n"
            "| ID | 严重性 | 描述 | 状态 |\n|---|---|---|---|\n| F-01 | Low | 示例 | 已修复 |\n"
        ),
        "docs/handoff/CURRENT.md": "# 当前交接快照\n\n- 状态：测试基线\n",
        "web/index.html": "<!doctype html>\n<title>loop</title>\n<main>v1</main>\n",
    }
    files.update(extra_files or {})
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    git_run(root, "add", "-A")
    git_run(root, "commit", "-m", "chore: init loop test repo")
    return git_head(root)


def loop_home(tmp_path: Path):
    """返回 (home, config, state) 三件套。"""
    from loopctl.core import default_config, ensure_home

    home = tmp_path / "loop"
    ensure_home(home)
    cfg = default_config()
    cfg["r01_guard_until"] = "2000-01-01T00:00:00+08:00"
    cfg["fix"]["opencode"]["command"] = ["true"]
    cfg["e2e"]["safe_specs"] = ["tests/simple-test.spec.ts"]
    return home, cfg, default_state()
