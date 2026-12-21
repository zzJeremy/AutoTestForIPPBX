"""flow_bulk 批量派生：计划生成、copy 命名、跳过规则与幂等（不连库）。"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import flow_bulk  # noqa: E402

pytestmark = pytest.mark.unit


def _spec_row(case_id="TC-SCN-901", *, category="call", actions=("call", "wait"), remark=""):
    return {
        "id": 1,
        "case_id": case_id,
        "case_name": "呼叫用例",
        "module": "基本呼叫",
        "caller_number": "489999",
        "callee_number": "489995",
        "parameters": {},
        "status": "ACTIVE",
        "spec_review_status": "approved",
        "remark": remark,
        "steps": {
            "format": "case-spec-v2",
            "scenario_id": "call.ip_to_ip",
            "scenario_version": 1,
            "category": category,
            "slots": {},
            "assertions": [{"id": "a1", "type": "cdr", "required": True}],
            "evidence": {"required": ["a1"]},
            "compiled": {
                "steps": [
                    {"name": f"s{i}", "action": action, "params": {"callee": "489995"} if action == "call" else {"duration": 1}}
                    for i, action in enumerate(actions)
                ]
            },
        },
        "test_steps": "1.拨号489995；2.等待1秒。",
    }


def _args(**overrides):
    base = dict(case_id=None, module=None, limit=None, inplace=False)
    base.update(overrides)
    return SimpleNamespace(**base)


def test_build_plan_copies_to_new_flow_case_id():
    plan = flow_bulk.build_plan([_spec_row()], _args())
    assert len(plan) == 1
    item = plan[0]
    assert item["action"] == "derive"
    assert item["copy_case_id"] == "TC-FLOW-001"
    assert item["case"].status.name == "REVIEW"
    assert item["flow"]["format"] == "flow-v1"
    assert item["flow"]["derived_from"]["scenario_id"] == "call.ip_to_ip"


def test_build_plan_inplace_has_no_copy_id():
    item = flow_bulk.build_plan([_spec_row()], _args(inplace=True))[0]
    assert item["copy_case_id"] is None


def test_build_plan_skips_capacity_forbidden_actions_and_existing_copies():
    rows = [
        _spec_row("TC-A", category="capacity"),
        _spec_row("TC-B", actions=("call", "run_scenario")),
        _spec_row("TC-C", remark="[flow-copy] 由 TC-C 派生（2026-12-02），原场景用例保持不动"),
    ]
    plan = flow_bulk.build_plan(rows, _args())
    reasons = " | ".join(item.get("reason", "") for item in plan)
    assert all(item["action"] == "skip" for item in plan)
    assert "capacity" in reasons
    assert "run_scenario" in reasons
    assert "已存在图版本" in reasons


def test_copy_ids_do_not_collide_with_existing_or_planned():
    rows = [
        {"case_id": "TC-FLOW-001", "steps": {}, "test_steps": ""},
        _spec_row("TC-A"),
        _spec_row("TC-B"),
    ]
    plan = flow_bulk.build_plan(rows, _args())
    ids = [item["copy_case_id"] for item in plan if item["action"] == "derive"]
    assert ids == ["TC-FLOW-002", "TC-FLOW-003"]


def test_limit_stops_after_n_targets():
    rows = [_spec_row("TC-A"), _spec_row("TC-B"), _spec_row("TC-C")]
    plan = flow_bulk.build_plan(rows, _args(limit=2))
    assert len([item for item in plan if item["action"] == "derive"]) == 2


def test_parse_args_defaults_to_copy_and_dry_run():
    args = flow_bulk.parse_args([])
    assert args.mode == "derive-spec"
    assert args.inplace is False
    assert args.apply is False
