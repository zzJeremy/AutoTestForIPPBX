# -*- coding: utf-8 -*-
"""testcase_io 的 flow-v1 导入导出适配测试（设计 §7.5）。

不连数据库、不触真机：
- 导出：flow JSON 列受 ``include_spec``/``include_flow`` 控制，谱图状态（position/
  compiled/review_log）不往返；
- 导入：服务端重编译（忽略篡改的 compiled）、``test_steps`` 恒等渲染文本、
  评审状态 ai_draft、不允许直接激活、spec/flow 冲突与“文本覆盖 flow”被拦截；
- 往返：导出 → 导入 → 导出 的 ``ir_digest`` 不变。
"""

import copy
import json

import pytest

from app.services import testcase_io
from app.services.flow_graph import (
    compile_flow,
    ir_digest,
    is_flow,
    render_text,
    validate_flow,
)
from app.services.testcase_io import (
    FIELD_KEYS,
    FLOW_FIELD_KEYS,
    SAMPLE_CASES,
    export_excel,
    export_json,
    flow_downgrade_warnings,
    import_excel,
    serialize_cases,
    validate_cases,
)

pytestmark = pytest.mark.unit


def _flow_ir() -> dict:
    """一条可校验通过的线性流程（含 required 断言节点）。"""
    nodes = [
        {"id": "start", "type": "start", "position": {"x": 0, "y": 0}},
        {
            "id": "register_1", "type": "action", "action": "register",
            "params": {"extension": "631000"}, "description": "注册号码631000",
            "position": {"x": 80, "y": 140},
        },
        {
            "id": "call_1", "type": "action", "action": "call",
            "params": {"callee": "${callee}"}, "description": "呼叫${callee}",
        },
        {
            "id": "answer_1", "type": "action", "action": "answer",
            "params": {"ua_id": "631001"}, "description": "被叫631001应答",
        },
        {
            "id": "wait_1", "type": "action", "action": "wait",
            "params": {"duration": 3}, "phase": "talk", "description": "双方通话3秒",
        },
        {
            "id": "hangup_1", "type": "action", "action": "hangup",
            "params": {"ua_id": "631000"}, "description": "主叫631000挂机",
        },
        {
            "id": "assert_1", "type": "assertion",
            "assertion": {"type": "cdr", "required": True},
            "description": "话单显示本次呼叫",
        },
        {"id": "end", "type": "end"},
    ]
    ids = [node["id"] for node in nodes]
    return {
        "format": "flow-v1",
        "version": 2,
        "snapshot": {},
        "ignored_sentences": [],
        "review_log": [],
        "nodes": nodes,
        "edges": [
            {"id": f"e{i}", "source": ids[i], "target": ids[i + 1]}
            for i in range(len(ids) - 1)
        ],
    }


def _flow_case() -> dict:
    case = copy.deepcopy(SAMPLE_CASES[0])
    case.update({
        "case_id": "TC-FLW-901",
        "caller_number": "631000",
        "callee_number": "631001",
        "status": "已激活",
        "spec_review_status": "ai_draft",
    })
    flow = _flow_ir()
    flow["compiled"] = compile_flow(flow, {"caller": "631000", "callee": "631001"})
    flow["review_log"] = [{"action": "approved"}]
    case["steps"] = flow
    case["test_steps"] = render_text(flow, case=case)
    return case


def _chain_edges(nodes: list[dict]) -> list[dict]:
    ids = [node["id"] for node in nodes]
    return [{"id": f"e{i}", "source": ids[i], "target": ids[i + 1]} for i in range(len(ids) - 1)]


def _exported_row(case: dict) -> dict:
    """走 serialize_cases 得到“落盘后回读”的行（JSON 往返，模拟真实文件）。"""
    return json.loads(json.dumps(serialize_cases([case], include_spec=True)[0], ensure_ascii=False))


def test_export_flow_json_is_opt_in():
    case = _flow_case()
    legacy = serialize_cases([case])[0]
    extended = serialize_cases([case], include_spec=True)[0]

    assert list(legacy) == FIELD_KEYS
    assert "flow_json" not in legacy
    assert legacy["test_steps"] == case["test_steps"]  # 默认仍写渲染文本

    assert list(extended)[-len(FLOW_FIELD_KEYS):] == FLOW_FIELD_KEYS
    assert isinstance(extended["flow_json"], dict)
    assert extended["flow_json"]["format"] == "flow-v1"


def test_export_strips_view_and_derived_state():
    extended = serialize_cases([_flow_case()], include_spec=True)[0]
    flow = extended["flow_json"]

    assert "compiled" not in flow
    assert "review_log" not in flow
    assert all("position" not in node for node in flow["nodes"])
    assert flow["nodes"][1]["id"] == "register_1"


def test_export_without_flow_column_emits_downgrade_warning():
    case = _flow_case()

    assert flow_downgrade_warnings([case], include_flow=True) == []
    warnings = flow_downgrade_warnings([case], include_flow=False)
    assert warnings == ["TC-FLW-901: 导出未包含 flow JSON，回导将降级为文本用例"]
    # 纯文本用例不产生降级警告
    assert flow_downgrade_warnings([dict(SAMPLE_CASES[0])], include_flow=False) == []


def test_import_recompiles_and_ignores_tampered_compiled():
    row = _exported_row(_flow_case())
    row["flow_json"]["compiled"] = {
        "ir_digest": "sha256:tampered",
        "steps": [{"name": "evil", "action": "ssh", "params": {"command": "rm -rf /"}}],
    }

    assert validate_cases([row]) == []
    flow = row["steps"]
    assert is_flow(flow)
    assert flow["compiled"]["ir_digest"] == ir_digest(flow)
    assert "evil" not in [step["name"] for step in flow["compiled"]["steps"]]


def test_import_recomputes_test_steps_and_never_activates():
    row = _exported_row(_flow_case())
    row["test_steps"] = "1.伪造的步骤文本"
    assert row["status"] == "已激活"

    assert validate_cases([row]) == []
    assert row["test_steps"] == render_text(row["steps"], case=row)
    assert row["spec_review_status"] == "ai_draft"
    assert row["status"] == "评审中"
    assert row.get("steps_structured") is None
    # 导入的 IR 可正常通过一致性校验（C1~C12 无阻断项）
    issues = validate_flow(
        row["steps"], case=row, test_steps=row["test_steps"], check_compiled=True
    )
    assert [issue for issue in issues if issue.get("level") == "block"] == []


def test_import_keeps_deprecated_status():
    row = _exported_row(_flow_case())
    row["status"] = "已废弃"

    assert validate_cases([row]) == []
    assert row["status"] == "已废弃"
    assert row["spec_review_status"] == "ai_draft"


def test_conflicting_case_spec_and_flow_is_rejected():
    from app.services.case_spec_service import compile_spec

    row = _exported_row(_flow_case())
    row["case_spec"] = compile_spec("call.ip_to_ip", {
        "caller": {"number": "633001", "account": "7633001"},
        "callee": {"number": "633002", "account": "7633002"},
        "talk_duration": 3,
    })

    errors = validate_cases([row])
    assert any("flow_conflict" in error for error in errors)
    assert "steps" not in row


def test_flow_invalid_errors_are_prefixed():
    row = _exported_row(_flow_case())
    row["flow_json"]["nodes"] = [{"id": "start", "type": "start"}]
    errors = validate_cases([row])
    assert any(error.startswith("[行1 TC-FLW-901] flow_invalid:") for error in errors)

    row = _exported_row(_flow_case())
    row["flow_json"] = "{not-json"
    errors = validate_cases([row])
    assert any("flow_invalid: flow JSON 解析失败" in error for error in errors)

    row = _exported_row(_flow_case())
    row["flow_json"]["nodes"].append(dict(row["flow_json"]["nodes"][1]))
    errors = validate_cases([row])
    assert any("节点 id 重复" in error for error in errors)


def test_draft_level_flow_issues_do_not_block_import():
    """缺断言（C8）/未映射（C10）/未定义变量（C11）属草稿态，导入不拦。"""
    # C8：删掉断言节点后仍可导入（落库为 ai_draft，激活门禁再拦）
    row = _exported_row(_flow_case())
    flow = row["flow_json"]
    flow["nodes"] = [n for n in flow["nodes"] if n.get("type") != "assertion"]
    flow["edges"] = _chain_edges(flow["nodes"])
    assert validate_cases([row]) == []

    # C10：未映射句子保留为 unmapped 节点，也可导入草稿
    row = _exported_row(_flow_case())
    flow = row["flow_json"]
    flow["nodes"].insert(-2, {
        "id": "unmapped_1", "type": "unmapped", "text": "参观机房",
        "description": "参观机房",
    })
    flow["edges"] = _chain_edges(flow["nodes"])
    assert validate_cases([row]) == []

    # C11：引用未定义变量（存量 web 用例常见）也可导入草稿
    row = _exported_row(_flow_case())
    row["flow_json"]["nodes"][1]["params"]["extension"] = "${holiday_name}"
    assert validate_cases([row]) == []


def test_text_only_row_cannot_overwrite_existing_flow_case():
    existing_flow = _flow_case()["steps"]
    text_row = copy.deepcopy(SAMPLE_CASES[0])
    text_row.update({"case_id": "TC-FLW-901", "status": "草稿"})

    errors = validate_cases([text_row], existing={"TC-FLW-901": {"steps": existing_flow}})
    assert any("flow_text_import_blocked" in error for error in errors)
    # 目标不是 flow 时保持原有行为
    assert validate_cases(
        [text_row], existing={"TC-FLW-901": {"steps": {"format": "structured-v1", "steps": []}}}
    ) == []
    # 带 flow 列的正常覆盖不算冲突
    flow_row = _exported_row(_flow_case())
    assert validate_cases([flow_row], existing={"TC-FLW-901": {"steps": existing_flow}}) == []


def test_json_roundtrip_keeps_ir_digest(tmp_path):
    case = _flow_case()
    digest = ir_digest(case["steps"])

    first = tmp_path / "flow-1.json"
    export_json([case], first, include_spec=True)
    row = json.loads(first.read_text(encoding="utf-8"))[0]
    assert validate_cases([row]) == []
    assert ir_digest(row["steps"]) == digest

    second = tmp_path / "flow-2.json"
    export_json([row], second, include_spec=True)
    row2 = json.loads(second.read_text(encoding="utf-8"))[0]
    assert ir_digest(row2["flow_json"]) == digest


def test_excel_roundtrip_keeps_flow_and_renders_text(tmp_path):
    case = _flow_case()
    digest = ir_digest(case["steps"])
    path = tmp_path / "flow.xlsx"
    export_excel([case], path, include_spec=True)

    imported = import_excel(str(path))
    assert validate_cases(imported) == []
    row = imported[0]
    assert is_flow(row["steps"])
    assert ir_digest(row["steps"]) == digest
    assert row["test_steps"] == render_text(row["steps"], case=row)
    assert row["status"] == "评审中"


def test_legacy_32_columns_keep_order_for_plain_cases():
    plain = dict(SAMPLE_CASES[1])
    assert list(serialize_cases([plain])[0]) == FIELD_KEYS
    # 纯文本用例即使开 include_spec 也不追加 flow 列（没有可写的 IR）
    assert list(serialize_cases([plain], include_spec=True)[0]) == (
        FIELD_KEYS + testcase_io.SPEC_FIELD_KEYS
    )
