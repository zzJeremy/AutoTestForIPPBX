"""轮次校验与入库测试：evidence 校验、拒收、issue 去重、retest 闭环、收据、文档回写。"""

from __future__ import annotations

import json

import pytest
from _loop_helpers import (
    add_issue,
    add_retest,
    init_git_repo,
    issue_doc,
    loop_home,
    make_issue_record,
    release_doc,
    write_json,
    write_round,
)

from loopctl import docs as docs_mod
from loopctl import rounds
from loopctl.core import home_paths


def _ingest(home, state, cfg, repo=None, commit_fn=None):
    return rounds.ingest_rounds(home, state, cfg, repo or home.parent / "repo", commit_fn=commit_fn)


# ---------------------------------------------------------------- 校验

def test_validate_round_valid(tmp_path):
    home, cfg, _state = loop_home(tmp_path)
    rd = write_round(home / "inbox" / "L20261216-01", issues=["bad-filter"])
    add_issue(rd, "bad-filter")
    errors, data, extras = rounds.validate_round(rd, cfg)
    assert errors == []
    assert data["round_id"] == "L20261216-01"
    assert set(extras["issues"]) == {"bad-filter"}
    assert extras["issues"]["bad-filter"]["title"] == "用例列表按模块筛选后数据不刷新"


def test_validate_round_accepts_utf8_bom(tmp_path):
    """Windows 侧工具常写 UTF-8 BOM；round/issue/retest JSON 应容忍 BOM。"""
    home, cfg, _state = loop_home(tmp_path)
    rd = write_round(home / "inbox" / "L20261216-03", issues=["bom-issue"])
    item = add_issue(rd, "bom-issue")
    for path in (rd / "round.json", item / "issue.json"):
        path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())
    errors, data, extras = rounds.validate_round(rd, cfg)
    assert errors == []
    assert data["round_id"] == "L20261216-03"
    assert set(extras["issues"]) == {"bom-issue"}


def test_validate_round_evidence_traversal_and_symlink(tmp_path):
    home, cfg, _state = loop_home(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("secret-free", encoding="utf-8")

    rd = write_round(home / "inbox" / "L20261216-02", issues=["trav-issue"])
    item = add_issue(rd, "trav-issue")
    (item / "evidence" / "link.png").symlink_to(outside)
    (item / "evidence" / "log.txt").write_text("password=supersecret123\n", encoding="utf-8")
    write_json(item / "issue.json", issue_doc("trav-issue", evidence=[
        {"file": "evidence/../../outside.txt"},
        {"file": "evidence/link.png"},
        {"file": "evidence/log.txt"},
    ]))
    errors, _data, _extras = rounds.validate_round(rd, cfg)
    joined = "\n".join(errors)
    assert "证据路径非法" in joined
    assert "符号链接" in joined
    assert "secrets_suspected" in joined


def test_validate_round_missing_evidence_and_mismatch(tmp_path):
    home, cfg, _state = loop_home(tmp_path)
    rd = write_round(home / "inbox" / "L20261216-03", issues=["bad-filter", "another-issue"])
    add_issue(rd, "bad-filter")
    write_json(rd / "issues" / "bad-filter" / "issue.json", issue_doc("other-id"))
    errors, _data, _extras = rounds.validate_round(rd, cfg)
    joined = "\n".join(errors)
    assert "与 issues/ 目录" in joined
    assert "local_id" in joined


def test_validate_round_retest_mismatch(tmp_path):
    home, cfg, _state = loop_home(tmp_path)
    rd = write_round(home / "inbox" / "L20261216-04", retests=["LOOP-001"])
    add_retest(rd, "LOOP-001", "L20261216-04", release_git="abc1234")
    write_json(rd / "retests" / "LOOP-001" / "retest.json", {
        **json.loads((rd / "retests" / "LOOP-001" / "retest.json").read_text(encoding="utf-8")),
        "tester": "trae-cn",
    })
    errors, _data, _extras = rounds.validate_round(rd, cfg)
    assert any("tester 与 round.json.tester 不一致" in e for e in errors)


# ---------------------------------------------------------------- 入库

def test_ingest_creates_issue_and_dedupes(tmp_path):
    home, cfg, state = loop_home(tmp_path)
    rd1 = write_round(home / "inbox" / "L20261216-01", issues=["bad-filter"])
    add_issue(rd1, "bad-filter")
    res1 = _ingest(home, state, cfg)
    assert res1["rounds"][0]["action"] == "ingested"
    issue = state["issues"]["LOOP-001"]
    assert issue["status"] == "queued"
    assert issue["source"] == {"round_id": "L20261216-01", "local_id": "bad-filter", "tester": "dsh-win"}
    assert state["next_loop_seq"] == 2
    assert not (home / "inbox" / "L20261216-01").exists()
    assert (home / "archive" / "rounds" / "L20261216-01" / "round.json").is_file()
    id_map = json.loads((home / "outbox" / "rounds" / "L20261216-01" / "id_map.json").read_text(encoding="utf-8"))
    assert id_map["issues"]["bad-filter"] == {"loop_id": "LOOP-001", "action": "created"}
    receipt = json.loads((home / "outbox" / "receipts" / "LOOP-001.json").read_text(encoding="utf-8"))
    assert receipt["status"] == "queued" and receipt["source"]["round_id"] == "L20261216-01"
    assert (home / "evidence" / "LOOP-001" / "issue-L20261216-01" / "evidence" / "screen.png").is_file()

    # 同一页面同一标题 → duplicate，不新建 LOOP
    rd2 = write_round(home / "inbox" / "L20261216-02", issues=["bad-filter"])
    add_issue(rd2, "bad-filter")
    res2 = _ingest(home, state, cfg)
    assert res2["rounds"][0]["duplicates"] == [{"local_id": "bad-filter", "loop_id": "LOOP-001", "title": "用例列表按模块筛选后数据不刷新"}]
    assert len(state["issues"]) == 1 and state["next_loop_seq"] == 2
    assert state["issues"]["LOOP-001"]["duplicates"][0]["round_id"] == "L20261216-02"


def test_ingest_rejects_invalid_round(tmp_path):
    home, cfg, state = loop_home(tmp_path)
    rd = write_round(home / "inbox" / "L20261216-03", issues=[])
    write_json(rd / "round.json", {**json.loads((rd / "round.json").read_text(encoding="utf-8")), "tester": "evil"})
    res = _ingest(home, state, cfg)
    assert res["rounds"][0]["action"] == "rejected"
    assert any("tester" in e for e in res["rounds"][0]["errors"])
    rej = home / "rejected" / "rounds" / "L20261216-03"
    assert (rej / "REJECTION.json").is_file()
    assert json.loads((rej / "REJECTION.json").read_text(encoding="utf-8"))["round_id"] == "L20261216-03"
    assert state["rejected_rounds"][0]["round_id"] == "L20261216-03"
    assert state["issues"] == {}


def test_ingest_aborted_round(tmp_path):
    home, cfg, state = loop_home(tmp_path)
    write_round(home / "inbox" / "L20261216-04", status="aborted", issues=[])
    res = _ingest(home, state, cfg)
    assert res["rounds"][0]["action"] == "aborted"
    assert (home / "archive" / "rounds" / "L20261216-04-aborted" / "round.json").is_file()
    assert state["rounds"]["L20261216-04"]["status"] == "aborted"


def test_ingest_dry_run_does_not_move_or_create(tmp_path):
    home, cfg, state = loop_home(tmp_path)
    rd = write_round(home / "inbox" / "L20261216-05", issues=["bad-filter"])
    add_issue(rd, "bad-filter")
    res = rounds.ingest_rounds(home, state, cfg, tmp_path / "repo", dry_run=True)
    assert res["rounds"][0]["action"] == "validated"
    assert rd.is_dir() and state["issues"] == {} and state["rounds"] == {}


# ---------------------------------------------------------------- retest 闭环

def _setup_pending(tmp_path, loop_id="LOOP-001"):
    home, cfg, state = loop_home(tmp_path)
    repo = tmp_path / "repo"
    head = init_git_repo(repo)
    state["issues"][loop_id] = make_issue_record(loop_id, status="fixed_pending_retest", release_git=head)
    rounds.write_receipt(home, state["issues"][loop_id])
    write_json(home / "outbox" / "release.json", release_doc(head))
    return home, cfg, state, repo, head


def test_retest_pass_closes_issue(tmp_path, monkeypatch):
    home, cfg, state, repo, head = _setup_pending(tmp_path)
    rd = write_round(home / "inbox" / "L20261216-10", retests=["LOOP-001"])
    add_retest(rd, "LOOP-001", "L20261216-10", result="pass", release_git=head)
    monkeypatch.setattr(rounds, "docs_mod_root", lambda _home: repo)
    commits: list[tuple] = []
    res = _ingest(home, state, cfg, repo, commit_fn=lambda root, msg, paths: (commits.append((root, msg, paths)) or (True, "")))

    issue = state["issues"]["LOOP-001"]
    assert issue["status"] == "closed"
    assert issue["retest"]["result"] == "pass" and issue["retest"]["round_id"] == "L20261216-10"
    assert res["rounds"][0]["action"] == "ingested"
    assert "已修复（DSH 复测 pass" in (repo / "docs" / "bug_tracker.md").read_text(encoding="utf-8")
    current = (repo / "docs" / "handoff" / "CURRENT.md").read_text(encoding="utf-8")
    assert "Loop 复测：LOOP-001（pass）" in current
    assert commits and commits[0][1].startswith("docs(loop): 复测回执 LOOP-001")
    assert (home / "evidence" / "LOOP-001" / "retest-L20261216-10" / "evidence" / "after.png").is_file()
    assert state["rounds"]["L20261216-10"]["retests"] == [{"loop_id": "LOOP-001", "result": "pass"}]
    receipt = json.loads((home / "outbox" / "receipts" / "LOOP-001.json").read_text(encoding="utf-8"))
    assert receipt["status"] == "closed"


def test_retest_fail_reopens_issue(tmp_path, monkeypatch):
    home, cfg, state, repo, head = _setup_pending(tmp_path)
    rd = write_round(home / "inbox" / "L20261216-11", retests=["LOOP-001"])
    add_retest(rd, "LOOP-001", "L20261216-11", result="fail", release_git=head)
    monkeypatch.setattr(rounds, "docs_mod_root", lambda _home: repo)
    _ingest(home, state, cfg, repo, commit_fn=lambda *a: (True, ""))
    issue = state["issues"]["LOOP-001"]
    assert issue["status"] == "reopened"
    assert issue["attempts"] == 0
    assert "复测未通过" in (repo / "docs" / "bug_tracker.md").read_text(encoding="utf-8")
    assert "Loop 复测：LOOP-001（fail）" in (repo / "docs" / "handoff" / "CURRENT.md").read_text(encoding="utf-8")


def test_retest_release_mismatch_rejects_round(tmp_path, monkeypatch):
    home, cfg, state, repo, _head = _setup_pending(tmp_path)
    rd = write_round(home / "inbox" / "L20261216-12", retests=["LOOP-001"])
    add_retest(rd, "LOOP-001", "L20261216-12", result="pass", release_git="deadbeefdeadbeef")
    monkeypatch.setattr(rounds, "docs_mod_root", lambda _home: repo)
    res = _ingest(home, state, cfg, repo, commit_fn=lambda *a: (True, ""))
    assert res["rounds"][0]["action"] == "rejected"
    assert any("release_git" in e for e in res["rounds"][0]["errors"])
    assert state["issues"]["LOOP-001"]["status"] == "fixed_pending_retest"
    assert (home / "rejected" / "rounds" / "L20261216-12" / "REJECTION.json").is_file()


def test_retest_unknown_loop_rejects_round(tmp_path, monkeypatch):
    home, cfg, state, repo, _head = _setup_pending(tmp_path)
    rd = write_round(home / "inbox" / "L20261216-13", retests=["LOOP-001"])
    add_retest(rd, "LOOP-001", "L20261216-13", result="pass", release_git=_head)
    state["issues"].pop("LOOP-001")
    monkeypatch.setattr(rounds, "docs_mod_root", lambda _home: repo)
    res = _ingest(home, state, cfg, repo, commit_fn=lambda *a: (True, ""))
    assert res["rounds"][0]["action"] == "rejected"
    assert any("未知 LOOP ID" in e for e in res["rounds"][0]["errors"])


# ---------------------------------------------------------------- 收据 / 文档

def test_receipt_schema_guard(tmp_path):
    home, _cfg, _state = loop_home(tmp_path)
    issue = {
        "loop_id": "LOOP-001", "source": {"round_id": "L20261216-01", "local_id": "bad-filter"},
        "title": "t", "severity": "major", "status": "queued",
    }
    receipt = rounds.receipt_for(issue)
    assert receipt["loop_id"] == "LOOP-001" and "disposition" not in receipt
    rounds.write_receipt(home, issue)
    assert (home_paths(home)["outbox_receipts"] / "LOOP-001.json").is_file()
    issue["status"] = "blocked"  # 缺 blocked_reason → schema 报错
    with pytest.raises(ValueError):
        rounds.write_receipt(home, issue)
    issue["blocked_reason"] = "attempt 2 失败"
    assert rounds.write_receipt(home, issue)["blocked_reason"] == "attempt 2 失败"
    issue["status"] = "fixed_pending_retest"  # 缺 fix_commit/release_git
    with pytest.raises(ValueError):
        rounds.write_receipt(home, issue)


def test_docs_update_idempotent_and_prepend(tmp_path):
    repo = tmp_path / "repo"
    init_git_repo(repo)
    docs_mod.update_bug_tracker(repo, "LOOP-001", severity="major", category="ui", title="筛选不刷新", page="/cases",
                                status_text="待复测", location="web/src/views/TestCaseList.vue:120")
    docs_mod.update_bug_tracker(repo, "LOOP-001", severity="major", category="ui", title="筛选不刷新", page="/cases",
                                status_text="已修复（DSH 复测 pass）", location="web/src/views/TestCaseList.vue:120")
    text = (repo / "docs" / "bug_tracker.md").read_text(encoding="utf-8")
    assert text.count("| LOOP-001 |") == 1
    assert text.count(docs_mod.LOOP_SECTION) == 1
    assert "已修复（DSH 复测 pass）" in text
    # 表格必须连续：表头/分隔行之后紧跟数据行，行间无空行
    docs_mod.update_bug_tracker(repo, "LOOP-002", severity="minor", category="ui", title="favicon 404", page="/",
                                status_text="待复测", location="web/index.html:4")
    text = (repo / "docs" / "bug_tracker.md").read_text(encoding="utf-8")
    section = text.split(docs_mod.LOOP_SECTION, 1)[1]
    lines = section.splitlines()
    header_i = next(i for i, ln in enumerate(lines) if ln.startswith("| ID |"))
    assert "\n\n|" not in "\n".join(lines[header_i:])
    assert lines[header_i + 1].startswith("|----")
    assert lines[header_i + 2].startswith("| LOOP-001 |")
    assert lines[header_i + 3].startswith("| LOOP-002 |")
    docs_mod.prepend_current(repo, "## 2026-12-16 22:00 CST Loop 修复：LOOP-001（筛选不刷新）\n\n- 状态：待复测\n")
    current = (repo / "docs" / "handoff" / "CURRENT.md").read_text(encoding="utf-8")
    assert current.index("Loop 修复：LOOP-001") < current.index("状态：测试基线")
    assert current.startswith("# 当前交接快照")


def test_docs_loop_row_ignores_same_header_table(tmp_path):
    """F 表与 Loop 表表头相同；新 LOOP 行必须插入 Loop 段，不能落到 F 表。"""
    repo = tmp_path / "repo"
    shared_header = docs_mod.BUG_TABLE_HEADER
    bug_tracker = (
        "---\nlast_updated: 2026-12-15\n---\n\n# 缺陷与风险跟踪\n\n## 1. 开放项\n\n"
        f"{shared_header}\n| F-01 | Low | 示例缺陷 | — | 开放 |\n\n---\n\n"
    )
    init_git_repo(repo, extra_files={"docs/bug_tracker.md": bug_tracker})
    docs_mod.update_bug_tracker(repo, "LOOP-001", severity="minor", category="ui", title="favicon 404",
                                page="/", status_text="待复测", location="web/index.html:4")
    text = (repo / "docs" / "bug_tracker.md").read_text(encoding="utf-8")
    head, _sep, loop_tail = text.partition(docs_mod.LOOP_SECTION)
    assert "| LOOP-001 |" not in head
    assert "| F-01 |" in head
    assert "| F-01 |" not in loop_tail
    assert "| LOOP-001 |" in loop_tail
    lines = loop_tail.splitlines()
    header_i = next(i for i, ln in enumerate(lines) if ln.startswith("| ID |"))
    assert "\n\n|" not in "\n".join(lines[header_i:])
