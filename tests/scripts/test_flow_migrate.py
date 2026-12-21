# -*- coding: utf-8 -*-
"""flow_migrate 迁移脚本测试（sqlite 内存/临时库，不连真实 PostgreSQL）。

覆盖：
- argparse 默认值与 --limit 校验；
- 格式判定与 plan 统计（含已废弃、case-id、limit）；
- apply 只动目标行（structured ACTIVE），幂等；文本用例需 --case-id；
- verify 不一致退出 1，一致退出 0；
- 备份失败拒绝写库；数据库不可达退出 2。
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa

from app.services.flow_graph import compile_flow, ir_digest, render_text

pytestmark = pytest.mark.unit

_SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "flow_migrate.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("flow_migrate", _SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


flowmig = _load_module()

_STRUCTURED = {
    "format": "structured-v1",
    "steps": [
        {"name": "s1", "action": "register", "params": {"extension": "631000"},
         "description": "注册号码631000"},
        {"name": "s2", "action": "call", "params": {"callee": "631001"},
         "description": "呼叫631001"},
        {"name": "s3", "action": "hangup", "params": {"ua_id": "631000"},
         "description": "主叫631000挂机"},
    ],
}

_SPEC = {
    "format": "case-spec-v2",
    "scenario_id": "call.ip_to_ip",
    "scenario_version": 1,
    "slots": {},
    "assertions": [],
    "compiled": {"steps": [{"name": "x", "action": "call", "params": {}}]},
}


def _flow_row(case_id: str = "TC-FLW-001", *, wrong_text: bool = False) -> dict:
    nodes = [
        {"id": "start", "type": "start"},
        {"id": "call_1", "type": "action", "action": "call",
         "params": {"callee": "631001"}, "description": "呼叫631001"},
        {"id": "assert_1", "type": "assertion",
         "assertion": {"type": "cdr", "required": True}, "description": "话单"},
        {"id": "end", "type": "end"},
    ]
    ids = [node["id"] for node in nodes]
    flow = {
        "format": "flow-v1", "version": 2, "snapshot": {}, "ignored_sentences": [],
        "review_log": [], "nodes": nodes,
        "edges": [{"id": f"e{i}", "source": ids[i], "target": ids[i + 1]}
                  for i in range(len(ids) - 1)],
    }
    flow["compiled"] = compile_flow(flow, {"caller": "631000", "callee": "631001"})
    text = "1.错误文本" if wrong_text else render_text(flow, case={"callee_number": "631001"})
    return {"case_id": case_id, "steps": flow, "test_steps": text, "status": "ACTIVE"}


def _row(case_id: str, status: str, steps, test_steps: str = "") -> dict:
    return {
        "id": 1, "case_id": case_id, "steps": steps, "test_steps": test_steps,
        "status": status, "spec_review_status": None,
    }


# ---------------------------------------------------------------------------
# argparse
# ---------------------------------------------------------------------------

def test_parse_args_defaults_to_plan():
    args = flowmig.parse_args([])
    assert args.mode == "plan"
    assert args.limit is None
    assert args.include_deprecated is False
    assert args.verify is False


def test_parse_args_reads_apply_options():
    args = flowmig.parse_args([
        "apply", "--case-id", "TC-CALL-001", "--include-deprecated",
        "--limit", "5", "--backup-dir", "data/backups/x", "--verify",
    ])
    assert args.mode == "apply"
    assert args.case_id == "TC-CALL-001"
    assert args.include_deprecated is True
    assert args.limit == 5
    assert args.backup_dir == "data/backups/x"
    assert args.verify is True


def test_parse_args_rejects_non_positive_limit():
    with pytest.raises(SystemExit):
        flowmig.parse_args(["apply", "--limit", "0"])


# ---------------------------------------------------------------------------
# 格式判定与计划
# ---------------------------------------------------------------------------

def test_classify_and_summarize_formats():
    rows = [
        _row("A", "已激活", {"format": "flow-v1", "nodes": [], "edges": []}),
        _row("B", "已激活", _SPEC),
        _row("C", "已激活", _STRUCTURED),
        _row("D", "评审中", None, "1.等待3秒"),
        _row("E", "已废弃", _STRUCTURED),
        _row("F", "草稿", None, ""),
    ]
    counts = flowmig.summarize_formats(rows)
    assert counts["flow-v1"] == 1
    assert counts["case-spec-v2"] == 1
    assert counts["structured-v1"] == 2
    assert counts["text"] == 1
    assert counts["empty"] == 1
    assert counts["deprecated"] == 1
    assert counts["total"] == 6


def test_plan_skips_non_targets_and_requires_explicit_case_id_for_text():
    rows = [
        _row("TC-1", "已激活", _STRUCTURED),
        _row("TC-2", "已废弃", _STRUCTURED),
        _row("TC-3", "已激活", _SPEC),
        _row("TC-4", "已激活", None, "1.拨号631001"),
        _row("TC-5", "评审中", {"format": "flow-v1", "nodes": [], "edges": []}),
    ]
    plan = {item["case_id"]: item for item in flowmig.build_plan(rows)}

    assert plan["TC-1"]["action"] == flowmig.ACTION_STRUCTURED
    assert plan["TC-2"]["action"] == flowmig.ACTION_SKIP
    assert plan["TC-3"]["action"] == flowmig.ACTION_SKIP
    assert plan["TC-4"]["action"] == flowmig.ACTION_SKIP
    assert plan["TC-5"]["action"] == flowmig.ACTION_SKIP

    text_plan = {item["case_id"]: item for item in flowmig.build_plan(rows, case_id="TC-4")}
    assert list(text_plan) == ["TC-4"]
    assert text_plan["TC-4"]["action"] == flowmig.ACTION_TEXT

    deprecated = flowmig.build_plan(rows, include_deprecated=True)
    assert {i["case_id"]: i for i in deprecated}["TC-2"]["action"] == flowmig.ACTION_STRUCTURED


def test_plan_limit_defers_remaining_batches():
    rows = [_row(f"TC-{i}", "已激活", _STRUCTURED) for i in range(1, 5)]
    plan = flowmig.build_plan(rows, limit=2)
    actions = [item["action"] for item in plan]
    assert actions.count(flowmig.ACTION_STRUCTURED) == 2
    assert actions.count(flowmig.ACTION_DEFER) == 2
    assert flowmig.plan_counters(plan) == {"convert": 2, "skip": 0, "defer": 2}


def test_convert_row_structured_makes_draft_flow():
    row = _row("TC-1", "已激活", _STRUCTURED)
    updates, error = flowmig.convert_row(row)

    assert error == ""
    assert updates["status"] == "评审中"
    assert updates["spec_review_status"] == "ai_draft"
    assert updates["steps"]["format"] == "flow-v1"
    assert updates["steps"]["compiled"]["ir_digest"] == ir_digest(updates["steps"])
    assert updates["test_steps"] == render_text(updates["steps"], case=row)


# ---------------------------------------------------------------------------
# sqlite 端到端：apply / verify
# ---------------------------------------------------------------------------

def _sqlite_engine(tmp_path: Path, rows: list[tuple]):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'cases.db'}")
    with engine.begin() as conn:
        conn.execute(sa.text(
            """
            CREATE TABLE test_cases (
                id INTEGER PRIMARY KEY,
                case_id TEXT,
                case_name TEXT,
                module TEXT,
                caller_number TEXT,
                callee_number TEXT,
                parameters JSON,
                steps JSON,
                test_steps TEXT,
                status TEXT,
                spec_review_status TEXT,
                updated_at TIMESTAMP
            )
            """
        ))
        for index, (case_id, status, steps, test_steps) in enumerate(rows, start=1):
            conn.execute(
                sa.text(
                    "INSERT INTO test_cases (id, case_id, case_name, module, caller_number,"
                    " callee_number, parameters, steps, test_steps, status, spec_review_status)"
                    " VALUES (:id, :case_id, 'n', 'BASIC_CALL', '631000', '631001', '{}',"
                    " :steps, :test_steps, :status, NULL)"
                ),
                {
                    "id": index,
                    "case_id": case_id,
                    "steps": json.dumps(steps, ensure_ascii=False),
                    "test_steps": test_steps,
                    "status": status,
                },
            )
    return engine


def _read(engine) -> dict[str, dict]:
    with engine.connect() as conn:
        rows = conn.execute(sa.text(
            "SELECT case_id, steps, test_steps, status, spec_review_status"
            " FROM test_cases ORDER BY id"
        )).mappings().all()
    result = {}
    for row in rows:
        item = dict(row)
        if isinstance(item.get("steps"), str):
            item["steps"] = json.loads(item["steps"])
        result[item["case_id"]] = item
    return result


def test_apply_converts_only_targets_and_is_idempotent(tmp_path, capsys):
    engine = _sqlite_engine(tmp_path, [
        ("TC-S-1", "ACTIVE", _STRUCTURED, ""),
        ("TC-S-2", "DEPRECATED", _STRUCTURED, ""),
        ("TC-SPEC", "ACTIVE", _SPEC, "文本"),
        ("TC-TXT", "ACTIVE", None, "1.拨号631001"),
    ])
    backup_root = tmp_path / "backup"

    assert flowmig.main(["apply", "--backup-dir", str(backup_root)], engine=engine) == 0
    stored = _read(engine)
    assert stored["TC-S-1"]["steps"]["format"] == "flow-v1"
    assert stored["TC-S-1"]["status"] == "REVIEW"
    assert stored["TC-S-1"]["spec_review_status"] == "ai_draft"
    assert stored["TC-S-1"]["test_steps"] == render_text(
        stored["TC-S-1"]["steps"], case={"callee_number": "631001", "caller_number": "631000"}
    )
    # 非目标行保持原样
    assert stored["TC-S-2"]["status"] == "DEPRECATED"
    assert stored["TC-SPEC"]["status"] == "ACTIVE"
    assert stored["TC-TXT"]["steps"] is None
    assert list(backup_root.iterdir()), "备份目录必须留下备份文件"

    # 幂等：再跑一次没有候选，不产生改动
    assert flowmig.main(["apply", "--backup-dir", str(tmp_path / "backup2")], engine=engine) == 0
    assert "没有需要迁移的行" in capsys.readouterr().out


def test_apply_text_requires_case_id_and_reports_unmapped(tmp_path, capsys):
    engine = _sqlite_engine(tmp_path, [
        ("TC-TXT", "ACTIVE", None, "1.主叫631000摘机\n2.执行一个无法识别的动作句子"),
    ])

    assert flowmig.main(["apply", "--case-id", "TC-TXT",
                         "--backup-dir", str(tmp_path / "bk")], engine=engine) == 0
    out = capsys.readouterr().out
    assert "unmapped=1" in out
    stored = _read(engine)["TC-TXT"]
    assert stored["steps"]["format"] == "flow-v1"
    assert stored["status"] == "REVIEW"
    unmapped = [n for n in stored["steps"]["nodes"] if n.get("type") == "unmapped"]
    assert len(unmapped) == 1


def test_backup_failure_refuses_to_write(tmp_path, capsys, monkeypatch):
    engine = _sqlite_engine(tmp_path, [("TC-S-1", "ACTIVE", _STRUCTURED, "")])

    def _boom(engine, backup_dir):
        raise flowmig.BackupError("模拟备份失败")

    monkeypatch.setattr(flowmig, "backup_table", _boom)
    assert flowmig.main(["apply", "--backup-dir", str(tmp_path / "bk")], engine=engine) == 1
    assert "备份失败，拒绝写库" in capsys.readouterr().err
    assert _read(engine)["TC-S-1"]["steps"]["format"] == "structured-v1"


def test_verify_exit_codes(tmp_path, capsys):
    engine = _sqlite_engine(tmp_path, [
        _row_tuple(_flow_row("TC-FLW-OK"))[0],
    ])
    assert flowmig.main(["plan", "--verify"], engine=engine) == 0

    bad = _flow_row("TC-FLW-BAD", wrong_text=True)
    second = tmp_path / "second"
    second.mkdir()
    engine2 = _sqlite_engine(second, [("TC-FLW-BAD", "ACTIVE", bad["steps"], bad["test_steps"])])
    assert flowmig.main(["plan", "--verify"], engine=engine2) == 1
    assert "test_steps≠render_text" in capsys.readouterr().out


def _row_tuple(row: dict) -> list[tuple]:
    return [(row["case_id"], row["status"], row["steps"], row["test_steps"])]


def test_db_unreachable_exits_2(monkeypatch, capsys):
    def _boom(db_url):
        raise RuntimeError("cannot connect")

    monkeypatch.setattr(flowmig, "build_engine", _boom)
    assert flowmig.main(["plan", "--db-url", "postgresql+psycopg2://user:ExampleUrlsecret011@127.0.0.1:1/db"]) == 2
    captured = capsys.readouterr()
    assert "BLOCKED" in captured.err
    assert "secret" not in captured.err  # 错误输出绝不回显凭据


def test_resolve_db_url_from_env_file(tmp_path, monkeypatch):
    env_file = tmp_path / "ippbx-test"
    env_file.write_text("IPPBX_DATABASE_URL=postgresql+asyncpg://u:ExampleUrlsecret012@db:5432/x\n", encoding="utf-8")
    monkeypatch.delenv("IPPBX_DATABASE_URL", raising=False)
    monkeypatch.setattr(flowmig, "ENV_FILE", env_file)

    assert flowmig.resolve_db_url() == "postgresql+asyncpg://u:ExampleUrlsecret012@db:5432/x"
    assert flowmig.resolve_db_url("sqlite://") == "sqlite://"
    monkeypatch.setenv("IPPBX_DATABASE_URL", "sqlite://env")
    assert flowmig.resolve_db_url() == "sqlite://env"
    assert flowmig.to_sync_url("postgresql+asyncpg://u:ExampleUrlsecret012@db:5432/x") == "postgresql+psycopg2://u:ExampleUrlsecret012@db:5432/x"
