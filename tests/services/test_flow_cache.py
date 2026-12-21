"""flow-v1 派生缓存的行为守护：缓存不能改变结果，且同一 IR 必须得到同一结论。"""

from __future__ import annotations

from app.services.flow_graph import compile_flow, render_text, validate_flow
from app.services.flow_graph.model import ir_digest
from app.services.flow_graph.sentences import parse_sentence


class _Case:
    caller_number = "1001"
    callee_number = "1002"
    parameters = {}
    case_id = "TC-CACHE-001"


def _flow(actions: int = 3) -> dict:
    nodes = [{"id": "start", "type": "start"}]
    edges = []
    previous = "start"
    for index in range(actions):
        node_id = f"wait_{index}"
        nodes.append({
            "id": node_id,
            "type": "action",
            "action": "wait",
            "params": {"duration": 1},
            "description": f"等待 {index} 秒",
        })
        edges.append({"id": f"e{index}", "source": previous, "target": node_id})
        previous = node_id
    nodes.append({
        "id": "assert_cdr",
        "type": "assertion",
        "assertion": {"type": "cdr", "required": True},
        "description": "验证话单",
    })
    edges.append({"id": "ea", "source": previous, "target": "assert_cdr"})
    nodes.append({"id": "end", "type": "end"})
    edges.append({"id": "eb", "source": "assert_cdr", "target": "end"})
    return {
        "format": "flow-v1",
        "version": 2,
        "snapshot": {},
        "ignored_sentences": [],
        "nodes": nodes,
        "edges": edges,
        "review_log": [],
    }


def test_compile_cache_returns_same_steps_for_same_ir():
    flow = _flow()
    first = compile_flow(flow, {"caller": "1001"})
    second = compile_flow(flow, {"caller": "1001"})
    assert first["steps"] == second["steps"]
    assert first["assertions"] == second["assertions"]
    assert first["ir_digest"] == second["ir_digest"]
    # 编译产物必须可独立修改，不能共享缓存对象
    second["steps"][0]["description"] = "changed"
    assert first["steps"][0]["description"] != "changed"


def test_compile_cache_invalidates_when_ir_changes():
    flow = _flow(2)
    before = compile_flow(flow, {})
    changed = _flow(3)
    after = compile_flow(changed, {})
    assert len(after["steps"]) == len(before["steps"]) + 1
    assert ir_digest(changed) != ir_digest(flow)


def test_validate_cache_does_not_hide_compiled_mismatch():
    flow = _flow()
    compiled = compile_flow(flow, {})
    flow["compiled"] = compiled
    first = validate_flow(flow, case=_Case(), test_steps=render_text(flow, case=_Case()))
    second = validate_flow(flow, case=_Case(), test_steps=render_text(flow, case=_Case()))
    assert first == second
    assert not [issue for issue in first if issue["level"] == "block"]

    # 同一 IR 但快照缺失时必须报 C2，不能被上一次通过的缓存掩盖
    without_snapshot = {key: value for key, value in flow.items() if key != "compiled"}
    issues = validate_flow(
        without_snapshot, case=_Case(), test_steps=render_text(without_snapshot, case=_Case())
    )
    assert any(issue["rule"] == "C2" for issue in issues)


def test_parse_sentence_cache_returns_independent_objects():
    first = parse_sentence("拨号633001")
    second = parse_sentence("拨号633001")
    assert first == second
    second["params"]["callee"] = "999999"
    assert first["params"]["callee"] == "633001"


def test_topological_order_ignores_dangling_edges():
    """悬空边（source 不存在）不能把可达节点误判为环。"""
    from app.services.flow_graph.model import topological_order

    flow = _flow(2)
    flow["edges"].append({"id": "dangling", "source": "ghost", "target": "end"})
    order = topological_order(flow)
    assert set(order) == {node["id"] for node in flow["nodes"]}
    assert order[-1] == "end"
