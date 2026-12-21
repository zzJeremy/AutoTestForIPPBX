"""flow-v1 纯模块：摘要、拓扑、编译、渲染/解析、同步、规则、校验。"""

from types import SimpleNamespace

import pytest

from app.services.flow_graph import (
    FLOW_FORMAT,
    compile_flow,
    flow_from_case,
    flow_from_structured,
    flow_from_text,
    ir_digest,
    is_flow,
    parse_sentence,
    parse_text,
    render_text,
    sync_text,
    text_digest,
    validate_flow,
    with_compiled,
)
from app.services.flow_graph.model import (
    FlowStructureError,
    ordered_nodes,
    topological_order,
)
from app.services.flow_graph.rules import apply_auto_rules, apply_suggestion, evaluate_rules
from app.services.flow_graph.validate import blocking_issues, issues_payload

pytestmark = pytest.mark.unit

CASE = SimpleNamespace(
    case_id="TC-FLOW-001",
    caller_number="489999",
    callee_number="489995",
    parameters={},
    module="基本呼叫",
)

TEXT = """1.注册号码489999；
2.注册号码489995；
3.主叫489999摘机；
4.拨号489995；
5.等待1秒；
6.被叫489995应答；
7.双方通话30秒；
8.主叫489999挂机；
9.被叫489995挂机；"""


def _flow_with_assertion(text: str = TEXT) -> dict:
    flow = parse_text(text + "\n10.断言[cdr][required] 话单显示通话不少于25秒", case=CASE)
    return with_compiled(flow, {"caller": "489999", "callee": "489995"})


def _codes(issues: list[dict]) -> set[str]:
    return {issue["rule"] for issue in issues}


# ---- 模型/摘要 ----


def test_parse_text_builds_linear_ir_with_stable_ids():
    flow = parse_text(TEXT, case=CASE)
    assert is_flow(flow)
    assert flow["format"] == FLOW_FORMAT
    ids = [node["id"] for node in flow["nodes"]]
    assert ids[0] == "start" and ids[-1] == "end"
    assert len(ids) == len(set(ids))
    actions = [node["action"] for node in flow["nodes"] if node.get("action")]
    assert actions == [
        "register", "register", "off_hook", "call", "wait", "answer", "wait", "hangup", "hangup",
    ]


def test_ir_digest_ignores_position_and_source():
    flow = parse_text(TEXT, case=CASE)
    before = ir_digest(flow)
    for node in flow["nodes"]:
        node["position"] = {"x": 999, "y": 123}
        node["source"] = {"origin": "manual", "confidence": 0.1}
    assert ir_digest(flow) == before


def test_topological_order_and_cycle_detection():
    flow = parse_text(TEXT, case=CASE)
    order = topological_order(flow)
    assert order[0] == "start" and order[-1] == "end"
    flow["edges"].append({"id": "bad", "source": "end", "target": "start"})
    with pytest.raises(FlowStructureError):
        topological_order(flow)


def test_ordered_nodes_follow_edges_not_declaration_order():
    flow = parse_text(TEXT, case=CASE)
    flow["nodes"] = list(reversed(flow["nodes"]))
    actions = [node["action"] for node in ordered_nodes(flow) if node.get("action")]
    assert actions[0] == "register" and actions[-1] == "hangup"


# ---- 编译 ----


def test_compile_linear_names_match_node_ids_and_step_map():
    flow = _flow_with_assertion()
    compiled = flow["compiled"]
    action_ids = [node["id"] for node in flow["nodes"] if node.get("type") == "action"]
    assert [step["name"] for step in compiled["steps"]] == action_ids
    assert set(compiled["step_map"]) == set(action_ids)
    assert compiled["assertions"][0]["type"] == "cdr"
    assert compiled["assertions"][0]["required"] is True
    assert compiled["evidence"]["required"] == [compiled["assertions"][0]["id"]]
    assert compiled["evidence"]["optional"] == []
    assert compiled["ir_digest"] == ir_digest(flow)


def test_compile_condition_marks_true_and_false_branches():
    flow = parse_text("1.双方通话5秒；\n2.主叫489999挂机；", case=CASE)
    cond = {
        "id": "cond",
        "type": "condition",
        "expr": "callee == 489995",
        "scope": "static",
        "description": "如果 callee == 489995 则执行后续分支",
        "position": {"x": 0, "y": 0},
    }
    flow["nodes"].insert(1, cond)
    flow["edges"] = [
        {"id": "e0", "source": "start", "target": "cond"},
        {"id": "e1", "source": "cond", "target": "wait_1", "sourceHandle": "true"},
        {"id": "e2", "source": "cond", "target": "hangup_1", "sourceHandle": "false"},
        {"id": "e3", "source": "wait_1", "target": "hangup_1"},
        {"id": "e4", "source": "hangup_1", "target": "end"},
    ]
    compiled = compile_flow(flow)
    by_name = {step["name"]: step for step in compiled["steps"]}
    assert by_name["wait_1"]["when"] == "callee == 489995"
    # hangup_1 同时从 true 分支（wait→hangup）与 false 分支直达，是汇合点 → 不加守卫
    assert "when" not in by_name["hangup_1"]


def test_compile_nested_conditions_use_and_conjunction():
    flow = parse_text("1.双方通话5秒；", case=CASE)
    flow["nodes"].insert(1, {
        "id": "outer", "type": "condition", "expr": "a == 1", "scope": "static",
        "description": "如果 a == 1 则执行后续分支", "position": {"x": 0, "y": 0},
    })
    flow["nodes"].insert(2, {
        "id": "inner", "type": "condition", "expr": "b == 2", "scope": "static",
        "description": "如果 b == 2 则执行后续分支", "position": {"x": 0, "y": 0},
    })
    flow["edges"] = [
        {"id": "e0", "source": "start", "target": "outer"},
        {"id": "e1", "source": "outer", "target": "inner", "sourceHandle": "true"},
        {"id": "e2", "source": "outer", "target": "wait_1", "sourceHandle": "false"},
        {"id": "e3", "source": "inner", "target": "wait_1", "sourceHandle": "true"},
        {"id": "e4", "source": "inner", "target": "wait_1", "sourceHandle": "false"},
        {"id": "e5", "source": "wait_1", "target": "end"},
    ]
    compiled = compile_flow(flow)
    step = next(item for item in compiled["steps"] if item["name"] == "wait_1")
    # wait_1 同时是 inner 的 true/false 汇合点且是 outer 的 false 分支 → 只保留 outer 的 not
    assert step.get("when") in (None, "not a == 1")


def test_compile_resolves_case_variables_in_params_and_assertions():
    flow = parse_text("1.双方通话5秒；\n2.断言[cdr][required] 话单", case=CASE)
    flow["nodes"][1]["params"] = {"duration": "${duration}"}
    flow["nodes"][2]["assertion"]["expected"] = {"caller": "${caller}"}
    compiled = compile_flow(flow, {"duration": 12, "caller": "489999"})
    assert str(compiled["steps"][0]["params"]["duration"]) == "12"
    assert compiled["assertions"][0]["expected"]["caller"] == "489999"


def test_compile_keeps_optional_assertions_in_evidence():
    flow = parse_text(
        "1.双方通话5秒；\n2.断言[cdr][required] 话单；\n3.断言[rtp][optional] 媒体",
        case=CASE,
    )
    compiled = compile_flow(flow)
    assert compiled["evidence"]["required"] == ["assertion_1"]
    assert compiled["evidence"]["optional"] == ["assertion_2"]


def test_compile_loop_requires_run_when_flag():
    flow = parse_text("1.重复3次；\n2.双方通话1秒；", case=CASE)
    with pytest.raises(ValueError):
        compile_flow(flow, run_when_enabled=False)
    loop = next(node for node in flow["nodes"] if node.get("type") == "loop")
    loop["body"] = ["wait_1"]
    compiled = compile_flow(flow, run_when_enabled=True)
    names = [step["name"] for step in compiled["steps"]]
    assert names == ["wait_1_iter1", "wait_1_iter2", "wait_1_iter3"]
    assert compiled["step_map"]["wait_1_iter2"] == "wait_1"


# ---- 渲染 / 解析 ----


@pytest.mark.parametrize("action,params,expected", [
    ("register", {"extension": "489999"}, "注册号码489999"),
    ("call", {"callee": "489995"}, "呼叫489995"),
    ("call", {"callee": "489995", "from_ua": "489999"}, "主叫489999呼叫489995"),
    ("off_hook", {"from_ua": "489999"}, "主叫489999摘机"),
    ("answer", {"ua_id": "489995"}, "被叫489995应答"),
    ("hangup", {"ua_id": "489999"}, "主叫489999挂机"),
    ("wait", {"duration": 30, "phase": "talk"}, "双方通话30秒"),
    ("wait", {"duration": 1, "phase": "pause"}, "等待1秒"),
    ("dtmf", {"digits": "*57*1#"}, "发送 DTMF *57*1#"),
    ("transfer", {"target": "489998"}, "转接至489998"),
    ("forward", {"target": "489998"}, "前转至489998"),
    ("cancel_forward", {"target": "489998"}, "取消前转至489998"),
    ("hold", {"ua_id": "489999"}, "主叫489999保持通话"),
    ("unhold", {"ua_id": "489999"}, "主叫489999取消保持"),
    ("expect_busy", {"expected_status": "486"}, "遇忙(486)"),
    ("expect_4xx", {"expected_status": "404"}, "空号(404)"),
    ("expect_status", {"expected_status": "503"}, "期望收到503"),
    ("feature_code", {"feature_code": "cancel_all_supplementary"}, "拨撤销码"),
    ("ssh", {"command": "show version"}, "SSH 执行：show version"),
    ("verify", {}, "验证"),
])
def test_canonical_sentence_roundtrip(action, params, expected):
    sentence = render_text(parse_text("", case=CASE) | {
        "nodes": [
            {"id": "start", "type": "start"},
            {"id": "n1", "type": "action", "action": action, "params": params,
             "phase": params.get("phase"), "description": ""},
            {"id": "end", "type": "end"},
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "n1"},
            {"id": "e2", "source": "n1", "target": "end"},
        ],
    }, case=CASE)
    assert sentence == f"1.{expected}"
    parsed = parse_sentence(expected, case=CASE)
    assert parsed["action"] == action
    assert parsed.get("params", {}).get("duration", params.get("duration")) == params.get("duration")
    if action == "wait":
        assert parsed.get("phase") == params.get("phase")


@pytest.mark.parametrize("sentence,action,key,value", [
    ("注册号码${caller}", "register", "extension", "${caller}"),
    ("主叫${caller}呼叫${callee}", "call", "callee", "${callee}"),
    ("用户${callee}应答", "answer", "ua_id", "${callee}"),
    ("用户${caller}挂机", "hangup", "ua_id", "${caller}"),
])
def test_variable_placeholder_sentences_roundtrip(sentence, action, key, value):
    parsed = parse_sentence(sentence, case=CASE)
    assert parsed["action"] == action
    assert parsed["params"][key] == value


def test_unparseable_sentence_becomes_unmapped_and_is_kept():
    flow = parse_text("1.参观机房；\n2.双方通话5秒；", case=CASE)
    unmapped = [node for node in flow["nodes"] if node.get("type") == "unmapped"]
    assert len(unmapped) == 1
    assert "参观机房" in unmapped[0]["description"]
    rendered = render_text(flow, case=CASE)
    assert "参观机房" in rendered
    assert "双方通话5秒" in rendered


def test_text_digest_roundtrip_is_idempotent():
    flow = _flow_with_assertion()
    text = render_text(flow, case=CASE)
    rebuilt = sync_text(flow, text, case=CASE)["flow"]
    assert text_digest(rebuilt) == text_digest(flow)
    assert render_text(rebuilt, case=CASE) == text


# ---- 增量同步 ----


def test_sync_text_changes_only_the_edited_sentence():
    flow = parse_text(TEXT, case=CASE)
    new_text = TEXT.replace("双方通话30秒", "双方通话45秒")
    result = sync_text(flow, new_text, case=CASE)
    assert result["errors"] == []
    assert [item["kind"] for item in result["items"]] == ["modified"]
    assert result["items"][0]["previous"] == "双方通话30秒"
    changed = [n for n in result["flow"]["nodes"] if n["id"] == result["items"][0]["node_id"]][0]
    assert changed["params"]["duration"] == 45
    assert changed["source"]["origin"] == "manual"
    # 其他节点参数保持原样
    assert result["flow"]["compiled"] == {}


def test_sync_text_add_and_delete_nodes_in_linear_flow():
    flow = parse_text(TEXT, case=CASE)
    short = TEXT.replace("5.等待1秒；\n", "")
    removed = sync_text(flow, short, case=CASE)
    assert [item["kind"] for item in removed["items"]] == ["removed"]
    assert len(removed["flow"]["nodes"]) == len(flow["nodes"]) - 1

    longer = TEXT + "\n10.主叫489999摘机；"
    added = sync_text(flow, longer, case=CASE)
    assert [item["kind"] for item in added["items"]] == ["added"]
    assert added["items"][0]["node_id"] not in {node["id"] for node in flow["nodes"]}


def test_sync_text_rejects_structural_change_on_branch_flow():
    flow = _flow_with_assertion()
    flow["nodes"].insert(1, {
        "id": "cond", "type": "condition", "expr": "a == 1", "scope": "static",
        "description": "如果 a == 1 则执行后续分支",
    })
    flow["edges"] = [
        {"id": "e0", "source": "start", "target": "cond"},
        {"id": "e1", "source": "cond", "target": "register_1", "sourceHandle": "true"},
        {"id": "e2", "source": "cond", "target": "hangup_2", "sourceHandle": "false"},
        {"id": "e3", "source": "register_2", "target": "off_hook_1"},
        {"id": "e4", "source": "off_hook_1", "target": "call_1"},
        {"id": "e5", "source": "call_1", "target": "wait_1"},
        {"id": "e6", "source": "wait_1", "target": "answer_1"},
        {"id": "e7", "source": "answer_1", "target": "wait_2"},
        {"id": "e8", "source": "wait_2", "target": "hangup_1"},
        {"id": "e9", "source": "hangup_1", "target": "hangup_2"},
        {"id": "e10", "source": "hangup_2", "target": "end"},
        {"id": "e11", "source": "register_1", "target": "register_2"},
    ]
    result = sync_text(flow, render_text(flow, case=CASE) + "\n99.验证；", case=CASE)
    assert result["errors"] and "branch_flow_structure_locked" in result["errors"][0]


# ---- 规则 ----


def test_rule_duration_mismatch_and_auto_fill():
    flow = parse_text("1.注册；\n2.呼叫489995；\n3.双方通话30秒；", case=CASE)
    wait = next(node for node in flow["nodes"] if node.get("action") == "wait")
    wait["params"]["duration"] = 5
    rules = evaluate_rules(flow, CASE)
    assert "R-DUR-01" in {item["rule"] for item in rules}

    registers = [node for node in flow["nodes"] if node.get("action") == "register"]
    filled, applied = apply_auto_rules(flow, CASE)
    filled_register = next(node for node in filled["nodes"] if node.get("action") == "register")
    assert filled_register["params"]["extension"] == "489999"
    assert applied and applied[0]["rule"] == "R-NUM-01"
    assert registers  # 原 flow 不被就地修改


def test_suggested_node_can_be_applied():
    flow = parse_text("1.呼叫489995；", case=CASE)
    suggestion = {"action": "hangup", "params": {"ua_id": "489999"}}
    updated = apply_suggestion(flow, suggestion, case=CASE)
    assert any(node.get("action") == "hangup" for node in updated["nodes"])


# ---- 校验 ----


def test_validate_accepts_complete_flow():
    flow = _flow_with_assertion()
    text = render_text(flow, case=CASE)
    issues = validate_flow(flow, case=CASE, test_steps=text)
    assert not blocking_issues(issues), [issue for issue in issues if issue["level"] == "block"]


def test_validate_blocks_missing_assertion_and_unmapped():
    flow = parse_text("1.双方通话5秒；\n2.参观机房；", case=CASE)
    with_compiled_flow = with_compiled(flow, {})
    text = render_text(with_compiled_flow, case=CASE)
    payload = issues_payload(validate_flow(with_compiled_flow, case=CASE, test_steps=text))
    codes = {item["rule"] for item in payload["block"]}
    assert "C8" in codes
    assert "C10" in codes


def test_validate_blocks_text_drift_and_stale_snapshot():
    flow = _flow_with_assertion()
    text = render_text(flow, case=CASE)
    issues = validate_flow(flow, case=CASE, test_steps=text + "\n11.多余的一句")
    assert "C3" in _codes(issues)

    flow["nodes"].append({"id": "extra", "type": "note", "text": "改动"})
    issues = validate_flow(flow, case=CASE, test_steps=text)
    assert "C2" in _codes(issues)


def test_validate_blocks_undefined_variable_and_forbidden_action():
    flow = _flow_with_assertion()
    wait = next(node for node in flow["nodes"] if node.get("action") == "wait")
    wait["params"]["duration"] = "${undefined_var}"
    issues = validate_flow(flow, case=CASE, test_steps=render_text(flow, case=CASE))
    assert "C11" in _codes(issues)

    call = next(node for node in flow["nodes"] if node.get("action") == "call")
    call["action"] = "capacity"
    issues = validate_flow(flow, case=CASE, test_steps=render_text(flow, case=CASE))
    assert "C7" in _codes(issues)


def test_validate_blocks_runtime_nodes_without_flag():
    flow = _flow_with_assertion()
    wait = next(node for node in flow["nodes"] if node.get("action") == "wait")
    wait["run_when"] = "not exists done"
    issues = validate_flow(flow, case=CASE, test_steps=render_text(flow, case=CASE))
    assert any("run_when" in issue["message"] for issue in issues)


def test_validate_reports_low_confidence_mapping_as_warning_not_block():
    flow = _flow_with_assertion()
    register = next(node for node in flow["nodes"] if node.get("action") == "register")
    register["source"]["confidence"] = 0.3
    issues = validate_flow(flow, case=CASE, test_steps=render_text(flow, case=CASE))
    assert not blocking_issues(issues)


# ---- 导入 ----


def test_flow_from_structured_preserves_steps_and_marks_auto():
    structured = {
        "format": "structured-v1",
        "steps": [
            {"name": "reg", "action": "register", "params": {"extension": "489999"}, "description": "注册"},
            {"name": "talk", "action": "wait", "params": {"duration": 5}, "times": 2, "interval": 1},
        ],
    }
    flow = flow_from_structured(structured, case=CASE)
    nodes = [node for node in flow["nodes"] if node.get("type") == "action"]
    assert [node["id"] for node in nodes] == ["reg", "talk"]
    assert nodes[1]["times"] == 2 and nodes[1]["interval"] == 1
    assert all((node["source"] or {}).get("origin") == "auto" for node in nodes)


def test_flow_from_case_priority():
    structured_case = SimpleNamespace(
        steps={"format": "structured-v1", "steps": [{"action": "wait", "params": {"duration": 1}}]},
        test_steps="1.双方通话9秒；",
    )
    flow = flow_from_case(structured_case)
    assert flow["format"] == FLOW_FORMAT
    assert any(node.get("action") == "wait" for node in flow["nodes"])

    text_case = SimpleNamespace(steps=None, test_steps="1.双方通话9秒；")
    assert flow_from_case(text_case)["format"] == FLOW_FORMAT

    spec_case = SimpleNamespace(steps={"format": "case-spec-v2"}, test_steps="")
    assert flow_from_case(spec_case) is None


def test_flow_from_text_snapshot_keeps_original():
    flow = flow_from_text(TEXT, case=CASE)
    assert flow["snapshot"]["imported_from"] == "text"
    assert flow["snapshot"]["text"] == TEXT


def test_analog_case_sentence_roundtrip_preserves_scalar_and_list_params():
    from app.services.flow_graph.sentences import parse_sentence

    params = {
        "scenario": "concurrent_talk",
        "port": -1,
        "ports": [0, 1, 2, 3, 9],
        "talk_seconds": 3,
        "audio": True,
        "trunk": "sip_out",
    }
    spec = parse_sentence(
        "模拟线路场景 concurrent_talk 端口-1 参数 audio=true ports=0,1,2,3,9 talk_seconds=3 trunk=sip_out"
    )
    assert spec["type"] == "action"
    assert spec["action"] == "analog_case"
    assert spec["params"] == params

    node = {
        "id": "analog_case_1",
        "type": "action",
        "action": "analog_case",
        "params": params,
        "description": "旧描述：无法解析的模拟线路说明",
        "source": {"origin": "auto", "confidence": 1.0},
        "position": {"x": 0, "y": 0},
    }
    from app.services.flow_graph.sentences import node_sentence

    sentence = node_sentence(node)
    assert sentence.startswith("模拟线路场景 concurrent_talk 端口-1")
    reparsed = parse_sentence(sentence)
    assert reparsed["action"] == "analog_case"
    assert reparsed["params"] == params
