"""runner 辅助函数测试：prompt 渲染、任务卡、diff/result 校验、测试弱化、证据文档。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from _loop_helpers import issue_doc, write_json

from atip.plan import validate_card
from loopctl import runner
from loopctl.core import (
    DEFAULT_CHORE_MODEL,
    DEFAULT_FIX_MODEL,
    default_config,
    opencode_model,
)


def _result(files: list[str], **kw) -> dict:
    doc = {
        "schema_version": "1.0",
        "run_id": "run-001",
        "loop_id": "LOOP-001",
        "disposition": "fixed",
        "summary": "已修复",
        "files": files,
        "root_cause": "原因",
        "fix_notes": "修改",
        "tests_run": [{"cmd": "scripts/atip check", "result": "pass"}],
    }
    doc.update(kw)
    return doc


def test_render_prompt_substitutes_known_and_keeps_unknown():
    out = runner.render_prompt("A={{A}} B={{B}} C={{UNKNOWN}}", {"A": "1", "B": "2"})
    assert out == "A=1 B=2 C={{UNKNOWN}}"


def test_model_routing_fix_vs_chore():
    """代码修改/迭代用 Go 套餐 DeepSeek 4.1 Flash；杂活用 OpenRouter 免费模型；可被配置覆盖。"""
    cfg = default_config()
    assert DEFAULT_FIX_MODEL == "opencode-go/deepseek-v4.1-flash"
    assert DEFAULT_CHORE_MODEL == "omniroute/stealth/openrouter/free"
    assert cfg["fix"]["opencode"]["model"] == DEFAULT_FIX_MODEL
    assert cfg["chore"]["model"] == DEFAULT_CHORE_MODEL
    assert opencode_model(cfg, "fix") == DEFAULT_FIX_MODEL
    assert opencode_model(cfg, "chore") == DEFAULT_CHORE_MODEL
    # 旧配置（model 为空串）回退到默认 fix 模型（不再静默用全局默认）
    legacy = default_config()
    legacy["fix"]["opencode"]["model"] = ""
    assert opencode_model(legacy, "fix") == DEFAULT_FIX_MODEL
    # 配置覆盖
    cfg["fix"]["opencode"]["model"] = "custom/fixer"
    cfg["chore"]["model"] = "custom/chore"
    assert opencode_model(cfg, "fix") == "custom/fixer"
    assert opencode_model(cfg, "chore") == "custom/chore"
    # 命令构造：--model 显式带上；空 model 不带
    cmd = runner.opencode_command(cfg, Path("/tmp/prompt.md"), "loop LOOP-001", "msg", opencode_model(cfg, "fix"))
    assert cmd[cmd.index("--model") + 1] == "custom/fixer"
    assert cmd[cmd.index("--title") + 1] == "loop LOOP-001"
    assert cmd[cmd.index("--file") + 1] == "/tmp/prompt.md"
    assert cmd[-1] == "msg"
    assert "--model" not in runner.opencode_command(cfg, Path("p"), "t", "m", "")


def test_run_opencode_passes_role_model(tmp_path, monkeypatch):
    captured: dict = {}

    class _Proc:
        returncode = 0
        stdout = '{"type":"text","text":"OK"}\n'
        stderr = ""

    def fake_run(cmd, **kw):
        captured["cmd"] = list(cmd)
        captured["cwd"] = kw.get("cwd")
        return _Proc()

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    cfg = default_config()
    wt = tmp_path / "wt"
    wt.mkdir()
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    prompt = tmp_path / "prompt.md"
    prompt.write_text("x", encoding="utf-8")
    rc, _out = runner.run_opencode(cfg, wt, prompt, "LOOP-001", run_dir)
    assert rc == 0
    assert captured["cmd"][captured["cmd"].index("--model") + 1] == DEFAULT_FIX_MODEL
    assert captured["cwd"] == str(wt)
    rc, _out = runner.run_opencode(cfg, wt, prompt, "LOOP-001", run_dir, role="chore")
    assert rc == 0
    assert captured["cmd"][captured["cmd"].index("--model") + 1] == DEFAULT_CHORE_MODEL


def test_build_task_card_matches_plan_gate():
    issue = issue_doc("bad-filter")
    issue["loop_id"] = "LOOP-001"
    card = runner.build_task_card(issue, session_doc="docs/testing/sessions/x.md", r01=False, config=default_config())
    assert card["id"] == "LOOP-001"
    assert card["layer"] == "L1"
    assert card["scope"] == ["web", "app", "tests"]
    assert card["live_devices"] == []
    assert card["evidence"]["session_doc"] == "docs/testing/sessions/x.md"
    assert [v["expect"] for v in card["verify"]] == ["pass", "pass", "pass"]
    assert validate_card(card) == []

    card_r01 = runner.build_task_card(issue, session_doc="docs/testing/sessions/x.md", r01=True, config=default_config())
    assert card_r01["scope"] == ["web"]
    assert validate_card(card_r01) == []


def test_validate_result_accepts_matching_diff():
    res = _result(["web/index.html"])
    errors = runner.validate_result(
        res, run_id="run-001", loop_id="LOOP-001", changed=["web/index.html"],
        config=default_config(), r01=False,
    )
    assert errors == []


def test_validate_result_reports_mismatch_and_ids():
    res = _result(["web/index.html"], run_id="run-999")
    errors = runner.validate_result(
        res, run_id="run-001", loop_id="LOOP-001", changed=["web/index.html", "web/other.html"],
        config=default_config(), r01=False,
    )
    joined = "\n".join(errors)
    assert "run_id" in joined
    assert "漏列实际变更" in joined


def test_validate_result_rejects_forbidden_and_traversal_and_r01_scope():
    cfg = default_config()
    errors = runner.validate_result(
        _result(["docs/x.md"]), run_id="run-001", loop_id="LOOP-001", changed=["docs/x.md"],
        config=cfg, r01=False,
    )
    assert any("禁止目录" in e for e in errors)

    errors = runner.validate_result(
        _result(["web/../app/x.py"]), run_id="run-001", loop_id="LOOP-001", changed=["web/../app/x.py"],
        config=cfg, r01=False,
    )
    assert any("非法路径" in e for e in errors)

    errors = runner.validate_result(
        _result(["app/x.py"]), run_id="run-001", loop_id="LOOP-001", changed=["app/x.py"],
        config=cfg, r01=True,
    )
    assert any("超出允许目录" in e for e in errors)


def test_validate_result_schema_requires_fixed_fields():
    bad = _result(["web/index.html"])
    bad.pop("root_cause")
    errors = runner.validate_result(
        bad, run_id="run-001", loop_id="LOOP-001", changed=["web/index.html"],
        config=default_config(), r01=False,
    )
    assert any("root_cause" in e for e in errors)


def test_test_weakening_errors(tmp_path):
    from _loop_helpers import git_run, init_git_repo

    spec = (
        "import { test, expect } from '@playwright/test'\n\n"
        "test('a', async () => {\n  expect(1).toBe(1)\n})\n\n"
        "test('b', async () => {\n  expect(2).toBe(2)\n})\n"
    )
    repo = tmp_path / "repo"
    base = init_git_repo(repo, extra_files={"web/tests/simple-test.spec.ts": spec})

    # 删除一个用例（用例数 2 → 1）→ 弱化
    (repo / "web" / "tests" / "simple-test.spec.ts").write_text(
        "import { test, expect } from '@playwright/test'\n\ntest('a', async () => {\n  expect(1).toBe(1)\n})\n",
        encoding="utf-8",
    )
    errors = runner.test_weakening_errors(repo, base, ["web/tests/simple-test.spec.ts"])
    assert any("用例数" in e for e in errors)

    git_run(repo, "checkout", "--", "web/tests/simple-test.spec.ts")
    # 改写断言、行数减少但用例数不变 → 允许（适配新行为）
    (repo / "web" / "tests" / "simple-test.spec.ts").write_text(
        "import { test, expect } from '@playwright/test'\n\n"
        "test('a', async () => {\n  expect(1).toBe(1)\n})\n\n"
        "test('b', async () => {\n  expect(3).toBe(3)\n})\n",
        encoding="utf-8",
    )
    assert runner.test_weakening_errors(repo, base, ["web/tests/simple-test.spec.ts"]) == []

    git_run(repo, "checkout", "--", "web/tests/simple-test.spec.ts")
    # 新增 skip → 弱化
    (repo / "web" / "tests" / "simple-test.spec.ts").write_text(spec + "test.skip('b', async () => {})\n", encoding="utf-8")
    errors = runner.test_weakening_errors(repo, base, ["web/tests/simple-test.spec.ts"])
    assert any("skip/xfail" in e for e in errors)

    git_run(repo, "checkout", "--", "web/tests/simple-test.spec.ts")
    # 删除测试文件 → 弱化
    (repo / "web" / "tests" / "simple-test.spec.ts").unlink()
    errors = runner.test_weakening_errors(repo, base, ["web/tests/simple-test.spec.ts"])
    assert any("被删除" in e for e in errors)
    git_run(repo, "checkout", "--", "web/tests/simple-test.spec.ts")

    git_run(repo, "checkout", "--", "web/tests/simple-test.spec.ts")
    assert runner.test_weakening_errors(repo, base, ["web/tests/simple-test.spec.ts"]) == []
    # 非测试路径不检查
    assert runner.test_weakening_errors(repo, base, ["web/index.html"]) == []


def test_diff_files_includes_tracked_and_untracked(tmp_path):
    from _loop_helpers import init_git_repo

    repo = tmp_path / "repo"
    init_git_repo(repo)
    base = runner.git_head(repo)
    (repo / "web" / "index.html").write_text("changed\n", encoding="utf-8")
    (repo / "web" / "new.ts").write_text("new\n", encoding="utf-8")
    assert runner.diff_files(repo, base) == ["web/index.html", "web/new.ts"]


def test_build_session_doc_sections(tmp_path):
    issue = issue_doc("bad-filter")
    issue.update({"loop_id": "LOOP-001", "source": {"round_id": "L20261216-01", "local_id": "bad-filter"}})
    doc = runner.build_session_doc(
        issue=issue,
        run_id="run-001-20261216220000",
        attempt=1,
        fix_sha="a" * 40,
        release={"release_git": "b" * 40, "dist_sha256": "c" * 64},
        model="default",
        gates={"check": "pass", "unit": "pass", "front": "pass"},
        e2e_rows=[("tests/simple-test.spec.ts", "pass")],
        verdict_refs={
            "gate-check": "assets/x-gate-check.verdict.json",
            "gate-unit": "assets/x-gate-unit.verdict.json",
            "gate-front": "assets/x-gate-front.verdict.json",
            "tests/simple-test.spec.ts": "assets/x-e2e-simple-test.verdict.json",
        },
        result=_result(["web/index.html"], root_cause="根因说明", fix_notes="修复说明"),
        r01=False,
        now=datetime.fromisoformat("2026-12-16T22:30:00+08:00"),
        session_doc_rel="docs/testing/sessions/2026-12-16-2230-loop-opencode-LOOP-001.md",
        verdict_dir_rel="docs/testing/sessions/assets/",
    )
    assert "- Git：HEAD " + "a" * 40 in doc
    for section in ("## 执行", "## 发现的问题", "## 清理", "## 结论与未覆盖"):
        assert section in doc
    for field in ("- Agent/模型：", "- 时间：", "- Git：", "- 环境：", "- 目标："):
        assert field in doc
    assert "assets/x-gate-check.verdict.json" in doc
    assert "fixed_pending_retest" in doc
    assert "根因说明" in doc and "修复说明" in doc


def test_write_json_helper_roundtrip(tmp_path):
    path = tmp_path / "a" / "b.json"
    write_json(path, {"k": "v"})
    assert path.is_file() and '"k"' in path.read_text(encoding="utf-8")


def test_revert_main_leak_restores_and_cleans(tmp_path):
    from _loop_helpers import init_git_repo

    repo = tmp_path / "repo"
    head = init_git_repo(repo)
    assert runner._revert_main_leak(repo, head, ["web/"]) == ""
    (repo / "web" / "index.html").write_text("hacked\n", encoding="utf-8")
    (repo / "web" / "public").mkdir(parents=True, exist_ok=True)
    (repo / "web" / "public" / "favicon.ico").write_bytes(b"")
    leaked = runner._revert_main_leak(repo, head, ["web/"])
    assert "web/index.html" in leaked
    assert runner.git_is_clean(repo)
    assert "loop" in (repo / "web" / "index.html").read_text(encoding="utf-8")
    assert not (repo / "web" / "public").exists()
