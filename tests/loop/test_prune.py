"""prune 测试：保留规则、apply 删除与 state 回填/失败、CLI dry-run/apply。"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta

from _loop_helpers import loop_home, write_json

from loopctl import cli, prune
from loopctl.core import CST, load_state, now_cst, save_state

NOW = datetime(2026, 12, 17, 10, 0, tzinfo=CST)
OLD = NOW - timedelta(days=400)
FRESH = NOW - timedelta(days=10)


def _mk_run(home, state, run_id, loop_id, started, *, loop_status="closed", sid_state=None, sid_ndjson=None):
    state["issues"][loop_id] = {"loop_id": loop_id, "status": loop_status, "title": f"问题 {loop_id}"}
    rec = {
        "run_id": run_id,
        "loop_id": loop_id,
        "attempt": 1,
        "started_at": started.isoformat(timespec="seconds"),
        "status": "pass",
        "pre_sha": "a" * 40,
    }
    if sid_state:
        rec["session_id"] = sid_state
    state["runs"][run_id] = rec
    run_dir = home / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    if sid_ndjson:
        (run_dir / "opencode.ndjson").write_text(
            f'{{"type":"step_start","sessionID":"{sid_ndjson}"}}\n', encoding="utf-8"
        )
    return run_dir


def _touch_dir(path, when: datetime):
    path.mkdir(parents=True, exist_ok=True)
    ts = when.timestamp()
    os.utime(path, (ts, ts))


def test_extract_session_id_and_run_session_id(tmp_path):
    assert prune.extract_session_id('{"sessionID":"ses_abc123"}\n{"sessionID":"ses_def"}') == "ses_abc123"
    assert prune.extract_session_id("no session here") == ""
    assert prune.extract_session_id("") == ""

    home, _cfg, state = loop_home(tmp_path)
    run_dir = home / "runs" / "run-001-20260101000000"
    run_dir.mkdir(parents=True)
    (run_dir / "opencode.ndjson").write_text('{"type":"step_start","sessionID":"ses_ndjson1"}\n', encoding="utf-8")
    assert prune.run_session_id(home, state, "run-001-20260101000000") == "ses_ndjson1"
    state["runs"]["run-002-20260101000000"] = {"session_id": "ses_state2"}
    assert prune.run_session_id(home, state, "run-002-20260101000000") == "ses_state2"
    assert prune.run_session_id(home, state, "run-missing") == ""


def test_runner_session_id_extraction(tmp_path):
    from loopctl import runner

    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "opencode.ndjson").write_text('{"type":"step_start","sessionID":"ses_r1"}\n', encoding="utf-8")
    assert runner._opencode_session_id(run_dir) == "ses_r1"
    assert runner._opencode_session_id(tmp_path / "missing") == ""


def test_plan_prune_retention_rules(tmp_path):
    home, cfg, state = loop_home(tmp_path)
    # keep_runs=2、keep_days=180、keep_snapshots=2
    _mk_run(home, state, "run-001-20261210000000", "LOOP-001", NOW - timedelta(days=7), sid_state="ses_001")  # recent
    _mk_run(home, state, "run-002-20261101000000", "LOOP-002", NOW - timedelta(days=46), sid_state="ses_002")  # recent by count
    _mk_run(home, state, "run-003-20250101000000", "LOOP-003", OLD, sid_ndjson="ses_003")  # old → candidate
    _mk_run(home, state, "run-004-20240101000000", "LOOP-004", OLD, loop_status="queued", sid_state="ses_004")  # 非 closed
    _mk_run(home, state, "run-005-20240601000000", "LOOP-005", OLD, sid_state="ses_005")  # old → candidate
    _mk_run(home, state, "run-006-20240701000000", "LOOP-006", OLD)  # old, no session
    _mk_run(home, state, "run-007-20230101000000", "LOOP-007", OLD, sid_state="ses_007")  # unknown loop (state 无 issue)
    del state["issues"]["LOOP-007"]
    _mk_run(home, state, "run-008-20260901000000", "LOOP-008", NOW - timedelta(days=107), sid_state="ses_008")
    # 注意：run-002 (46 天) 与 run-008 (107 天) 中只有最新 2 个 run 计入 recent；需要让 run-008 不在 recent
    # recent 2 = run-001(2026-12-10), run-002(2026-11-01)；run-008(2026-09-01) 未进最近 2 但在 180 天内 → within_days

    # 快照
    snaps = home / "state" / "dist-snapshots"
    _touch_dir(snaps / "20240101-aaa", OLD)  # 被 release.json 引用 → kept
    _touch_dir(snaps / "20250101-bbb", OLD)  # 被 prev_release.json 引用 → kept
    _touch_dir(snaps / "20250102-fff", FRESH)  # 180 天内 → kept
    _touch_dir(snaps / "20250601-ccc", OLD)  # 未引用、非最新、超期 → candidate
    _touch_dir(snaps / "20260101-ddd", OLD)  # 最新 2 份 → kept
    _touch_dir(snaps / "20260102-eee", OLD)  # 最新 2 份 → kept
    write_json(
        home / "outbox" / "release.json",
        {"schema_version": "1.0", "release_git": "r" * 40, "prev_dist_snapshot": str(snaps / "20240101-aaa")},
    )
    write_json(
        home / "state" / "prev_release.json",
        {"schema_version": "1.0", "release_git": "p" * 40, "prev_dist_snapshot": str(snaps / "20250101-bbb")},
    )

    # 被拒轮次：最近 2 个（L20261001-01、L20250301-01）保留；L20240101-01 超期候选
    rej = home / "rejected" / "rounds"
    _touch_dir(rej / "L20240101-01", OLD)
    _touch_dir(rej / "L20250301-01", OLD)
    _touch_dir(rej / "L20261001-01", FRESH)
    state["rejected_rounds"] = [
        {"round_id": "L20240101-01", "path": str(rej / "L20240101-01")},
        {"round_id": "L20240601-02", "path": str(rej / "L20240601-02")},  # 目录已不存在 → 同步移除
        {"round_id": "L20261001-01", "path": str(rej / "L20261001-01")},
    ]

    plan = prune.plan_prune(home, state, cfg, now=NOW, keep_runs=2, keep_days=180, keep_snapshots=2)
    assert plan["retention"] == {"keep_runs": 2, "keep_days": 180, "keep_snapshots": 2}
    assert [c["run_id"] for c in plan["runs"]["candidates"]] == [
        "run-003-20250101000000",
        "run-005-20240601000000",
        "run-006-20240701000000",
    ]
    assert sorted(c["session_id"] for c in plan["sessions"]["candidates"]) == ["ses_003", "ses_005"]
    kept = plan["sessions"]["kept"]
    assert kept["recent"] == 2  # run-001 + run-002（最新 2 个）
    assert kept["within_days"] == 1  # run-008
    assert kept["not_closed"] == 2  # run-004 + run-007
    assert kept["no_session"] == 1  # run-006
    assert plan["sessions"]["unmapped"] == ["run-006-20240701000000"]
    assert plan["sessions"]["backfill"] == {"run-003-20250101000000": "ses_003"}
    assert plan["snapshots"]["candidates"] == ["20250601-ccc"]
    assert {"20240101-aaa", "20250101-bbb", "20250102-fff", "20260101-ddd", "20260102-eee"} <= set(
        plan["snapshots"]["kept"]
    )
    assert plan["rejected"]["candidates"] == ["L20240101-01"]
    assert plan["rejected"]["kept"] == ["L20250301-01", "L20261001-01"]
    assert sorted(plan["rejected_state"]["drop"]) == ["L20240101-01", "L20240601-02"]


def test_run_prune_dry_run_then_apply(tmp_path):
    home, cfg, state = loop_home(tmp_path)
    _mk_run(home, state, "run-001-20200101000000", "LOOP-001", OLD, sid_ndjson="ses_old1")
    _mk_run(home, state, "run-002-20261207000000", "LOOP-002", FRESH, sid_state="ses_keep2")
    _mk_run(home, state, "run-003-20200101000000", "LOOP-003", OLD, loop_status="queued", sid_state="ses_q3")
    _mk_run(home, state, "run-004-20200101000000", "LOOP-004", OLD, sid_state="ses_fail4")
    _mk_run(home, state, "run-005-20200101000000", "LOOP-005", OLD, sid_state="ses_orphan5")
    run_dir_5 = home / "runs" / "run-005-20200101000000"
    for child in run_dir_5.iterdir():
        child.unlink()
    run_dir_5.rmdir()  # 目录已不存在，但 state 仍记着会话 → 仍可回收

    snaps = home / "state" / "dist-snapshots"
    _touch_dir(snaps / "20200101-old", OLD)
    _touch_dir(snaps / "20200102-ref", OLD)
    _touch_dir(snaps / "20260101-new", FRESH)
    write_json(
        home / "outbox" / "release.json",
        {"schema_version": "1.0", "release_git": "r" * 40, "prev_dist_snapshot": str(snaps / "20200102-ref")},
    )

    rej = home / "rejected" / "rounds"
    _touch_dir(rej / "L20200101-01", OLD)
    _touch_dir(rej / "L20261001-01", FRESH)
    state["rejected_rounds"] = [
        {"round_id": "L20200101-01", "path": str(rej / "L20200101-01")},
        {"round_id": "L20190101-00", "path": str(rej / "L20190101-00")},
        {"round_id": "L20261001-01", "path": str(rej / "L20261001-01")},
    ]

    # dry-run 不删除、不改 state、不调用会话删除
    calls: list[str] = []

    def fake_delete(sid: str):
        calls.append(sid)
        return (False, "boom") if sid == "ses_fail4" else (True, "")

    dry = prune.run_prune(
        home, state, cfg, apply=False, keep_runs=1, keep_days=180, keep_snapshots=1, now=NOW, session_delete_fn=fake_delete
    )
    assert dry["ok"] is True and dry["applied"] is False and calls == []
    assert [c["run_id"] for c in dry["plan"]["runs"]["candidates"]] == [
        "run-001-20200101000000",
        "run-004-20200101000000",
    ]
    assert sorted(c["session_id"] for c in dry["plan"]["sessions"]["candidates"]) == [
        "ses_fail4",
        "ses_old1",
        "ses_orphan5",
    ]
    assert (home / "runs" / "run-001-20200101000000").is_dir()
    assert "session_id" not in state["runs"]["run-001-20200101000000"]
    assert (snaps / "20200101-old").is_dir()
    assert (rej / "L20200101-01").is_dir()

    res = prune.run_prune(
        home, state, cfg, apply=True, keep_runs=1, keep_days=180, keep_snapshots=1, now=NOW, session_delete_fn=fake_delete
    )
    assert res["applied"] is True
    assert res["ok"] is False and len(res["errors"]) == 1 and "ses_fail4" in res["errors"][0] and "boom" in res["errors"][0]
    assert calls == ["ses_old1", "ses_fail4", "ses_orphan5"]
    # run 目录
    assert not (home / "runs" / "run-001-20200101000000").exists()
    assert (home / "runs" / "run-002-20261207000000").is_dir()
    assert (home / "runs" / "run-003-20200101000000").is_dir()
    assert not (home / "runs" / "run-004-20200101000000").exists()
    # 快照 / 被拒轮次
    assert not (snaps / "20200101-old").exists()
    assert (snaps / "20200102-ref").is_dir() and (snaps / "20260101-new").is_dir()
    assert not (rej / "L20200101-01").exists()
    assert (rej / "L20261001-01").is_dir()
    # state 回填与标记
    runs = state["runs"]
    assert runs["run-001-20200101000000"]["session_id"] == "ses_old1"
    assert runs["run-001-20200101000000"]["session_deleted_at"] == NOW.isoformat(timespec="seconds")
    assert runs["run-001-20200101000000"]["pruned_at"] == NOW.isoformat(timespec="seconds")
    assert "session_deleted_at" not in runs["run-004-20200101000000"]
    assert runs["run-004-20200101000000"].get("pruned_at") == NOW.isoformat(timespec="seconds")
    assert "session_deleted_at" in runs["run-005-20200101000000"]
    assert "pruned_at" not in runs["run-005-20200101000000"]
    assert "session_deleted_at" not in runs["run-003-20200101000000"]
    assert "pruned_at" not in runs["run-003-20200101000000"]
    assert [e["round_id"] for e in state["rejected_rounds"]] == ["L20261001-01"]
    # 已落盘 + history
    saved = load_state(home)
    assert saved["runs"]["run-001-20200101000000"]["pruned_at"] == NOW.isoformat(timespec="seconds")
    history = (home / "state" / "history.jsonl").read_text(encoding="utf-8")
    assert '"event": "prune"' in history and '"applied": true' in history


def test_cli_prune_dry_run_then_apply(tmp_path, capsys, monkeypatch):
    home, _cfg, state = loop_home(tmp_path)
    now = now_cst()
    _mk_run(home, state, "run-001-20200101000000", "LOOP-001", now - timedelta(days=400), sid_ndjson="ses_cli_old")
    _mk_run(home, state, "run-002-20261201000000", "LOOP-002", now - timedelta(days=5), sid_state="ses_cli_new")
    save_state(home, state)

    rc = cli.main(["--home", str(home), "--json", "prune", "--keep-runs", "1", "--keep-days", "180", "--keep-snapshots", "1"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["verdict"] == "pass" and out["applied"] is False
    assert "dry-run" in out["summary"] and "待清理 会话 1、run 1" in out["summary"]
    assert (home / "runs" / "run-001-20200101000000").is_dir()
    assert "session_id" not in load_state(home)["runs"]["run-001-20200101000000"]

    calls: list[str] = []

    def fake_delete(sid: str):
        calls.append(sid)
        return True, ""

    monkeypatch.setattr(prune, "opencode_session_delete", fake_delete)
    rc = cli.main(
        ["--home", str(home), "--json", "prune", "--apply", "--keep-runs", "1", "--keep-days", "180", "--keep-snapshots", "1"]
    )
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["verdict"] == "pass" and out["applied"] is True
    assert "清理完成" in out["summary"] and "会话 1、run 1" in out["summary"]
    assert calls == ["ses_cli_old"]
    assert not (home / "runs" / "run-001-20200101000000").exists()
    assert (home / "runs" / "run-002-20261201000000").is_dir()
    saved = load_state(home)
    assert saved["runs"]["run-001-20200101000000"]["session_deleted_at"]
    assert saved["runs"]["run-001-20200101000000"]["session_id"] == "ses_cli_old"
