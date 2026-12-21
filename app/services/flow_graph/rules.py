"""经验规则（C9 / 附录 C）：auto / suggest / manual 三级。

- ``auto``：可从用例字段确定性推导，可直接复算（写入仍带 auto_fill 来源）；
- ``suggest``：一键建议，需用户点击确认（``apply-rules`` 接口或 UI 按钮）；
- ``manual``：必须人工判断，只提示不自动改。

冲突优先级 ``manual > suggest > auto``，同级别按 ``priority`` 数值升序裁决。
"""

from __future__ import annotations

import copy
import re
from typing import Any

from app.services.flow_graph.model import chain_edges, flow_nodes, node_map
from app.services.flow_graph.sentences import case_numbers, next_node_id, node_sentence

LEVEL_ORDER = {"manual": 0, "suggest": 1, "auto": 2}

_TALK_RE = re.compile(r"(?:通话|等待)\s*(\d+(?:\.\d+)?)\s*秒")


def _label(case: Any) -> str:
    if isinstance(case, dict):
        return str(case.get("case_id") or case.get("id") or "?")
    return str(getattr(case, "case_id", None) or getattr(case, "id", None) or "?")


def _case_module(case: Any) -> str:
    value = case.get("module") if isinstance(case, dict) else getattr(case, "module", None)
    return str(getattr(value, "value", value) or "")


def _action_nodes(flow: dict[str, Any], action: str) -> list[dict[str, Any]]:
    return [
        node for node in flow_nodes(flow)
        if node.get("type") == "action" and node.get("action") == action
    ]


def _issue(
    rule_id: str,
    level: str,
    message: str,
    *,
    node_id: str | None = None,
    fix: str | None = None,
    suggestion: dict[str, Any] | None = None,
    source: str = "",
    priority: int = 100,
) -> dict[str, Any]:
    return {
        "rule": rule_id,
        "level": level,
        "message": message,
        "node_id": node_id,
        "fix": fix,
        "suggestion": suggestion,
        "source": source,
        "priority": priority,
    }


def evaluate_rules(flow: dict[str, Any], case: Any = None) -> list[dict[str, Any]]:
    """返回规则命中列表（未排序；调用方按 level/priority 过滤）。"""
    issues: list[dict[str, Any]] = []
    caller, callee = case_numbers(case)
    nodes = flow_nodes(flow)
    # 单次分组，避免每个规则重复全量扫描节点
    by_action: dict[str, list[dict[str, Any]]] = {}
    for node in nodes:
        if node.get("type") == "action":
            by_action.setdefault(str(node.get("action") or ""), []).append(node)
    calls = by_action.get("call", [])
    has_call = bool(calls)

    if has_call:
        registers = by_action.get("register", [])
        if not registers:
            issues.append(_issue(
                "R-REG-01", "suggest",
                "流程有呼叫但主叫未注册，建议补一个注册步骤",
                fix="add register(caller)",
                suggestion={"action": "register", "params": {"extension": caller} if caller else {}},
                source="基本呼叫场景模板",
            ))
        if not by_action.get("hangup"):
            issues.append(_issue(
                "R-HUP-01", "suggest",
                "流程有呼叫但没有挂机步骤，建议补主被叫挂机",
                fix="add hangup(caller/callee)",
                suggestion={"action": "hangup", "params": {"ua_id": caller} if caller else {}},
                source="经验库",
            ))

    if not any(node.get("type") == "assertion" for node in nodes):
        issues.append(_issue(
            "R-ASSERT-01", "suggest",
            "流程没有类型化判据；没有 required 证据的用例不能激活",
            fix="add assertion(cdr, required)",
            suggestion={
                "type": "assertion",
                "assertion": {"type": "cdr", "required": True},
                "description": "话单显示本次呼叫",
            },
            source="ADR-004 无证据不通过",
        ))

    for node in by_action.get("wait", []):
        match = _TALK_RE.search(str(node.get("description") or ""))
        if not match:
            continue
        stated = float(match.group(1))
        actual = (node.get("params") or {}).get("duration")
        try:
            actual_value = float(actual) if actual not in (None, "") else None
        except (TypeError, ValueError):
            actual_value = None
        if actual_value is not None and abs(actual_value - stated) > 0.01:
            issues.append(_issue(
                "R-DUR-01", "suggest",
                f"描述为 {stated:g} 秒，但参数 duration={actual_value:g}，执行以参数为准，建议同步",
                node_id=node.get("id"),
                fix=f"set wait.duration={stated:g}",
                suggestion={"node_id": node.get("id"), "params": {"duration": stated}},
                source="2026-12-01 TC-SCN-001 问题复盘",
            ))

    for node in nodes:
        if node.get("type") != "action":
            continue
        source = node.get("source") or {}
        confidence = source.get("confidence")
        if isinstance(confidence, (int, float)) and confidence and confidence < 0.6:
            issues.append(_issue(
                "R-CONF-01", "manual",
                f"节点 {node.get('id')} 的映射置信度仅 {confidence:.2f}，需人工确认",
                node_id=node.get("id"),
                source="低置信度映射",
            ))

    module = _case_module(case)
    if module in {"中继对接", "路由呼叫"} and has_call:
        for node in calls:
            target = str((node.get("params") or {}).get("callee") or "")
            if target and target.isdigit() and len(target) <= 6:
                issues.append(_issue(
                    "R-TRUNK-01", "manual",
                    "中继/路由用例的被叫通常是出局字冠拨号串，请确认字冠与路由",
                    node_id=node.get("id"),
                    source="路由/字冠经验",
                ))

    # 语音类流程若挂机早于任何呼叫，顺序可疑
    order = {node.get("id"): i for i, node in enumerate(nodes)}
    call_indexes = [order.get(node.get("id"), 10**6) for node in calls]
    for node in by_action.get("hangup", []):
        if call_indexes and order.get(node.get("id"), 0) < min(call_indexes):
            issues.append(_issue(
                "R-ORDER-01", "suggest",
                "挂机步骤出现在呼叫之前，请确认顺序",
                node_id=node.get("id"),
                source="基本呼叫顺序",
            ))

    issues.extend(_structural_hints(flow))
    issues.sort(key=lambda item: (LEVEL_ORDER.get(item["level"], 9), item.get("priority", 100)))
    return issues


def _structural_hints(flow: dict[str, Any]) -> list[dict[str, Any]]:
    """未映射/孤立节点提示（C10 的数据来源之一）。"""
    issues: list[dict[str, Any]] = []
    nodes = node_map(flow)
    edge_list = flow.get("edges") or []
    has_in: set[str] = set()
    has_out: set[str] = set()
    for edge in edge_list:
        has_in.add(str(edge.get("target") or ""))
        has_out.add(str(edge.get("source") or ""))
    for node in flow_nodes(flow):
        if node.get("type") == "unmapped":
            issues.append(_issue(
                "R-UNMAP-01", "manual",
                f"未识别句子：{node.get('description') or node.get('text')}",
                node_id=node.get("id"),
                fix="改写该句或改为图/列表编辑",
                source="NL 解析",
            ))
        if node.get("type") == "end" and str(node.get("id")) not in has_in:
            issues.append(_issue(
                "R-END-01", "suggest", "结束节点没有任何入边", node_id=node.get("id")
            ))
    for node_id in nodes:
        if node_id in {"start", "end"}:
            continue
        if node_id not in has_in:
            issues.append(_issue(
                "R-ORPHAN-01", "suggest", f"节点 {node_id} 没有任何入边（不可达）",
                node_id=node_id,
            ))
        if node_id not in has_out and nodes[node_id].get("type") != "end":
            issues.append(_issue(
                "R-DEADEND-01", "suggest", f"节点 {node_id} 没有出边（流程在此中断）",
                node_id=node_id,
            ))
    return issues


def apply_auto_rules(flow: dict[str, Any], case: Any = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """应用 auto 级规则（只做确定性推导），返回 (新 flow, 已应用项)。"""
    result = copy.deepcopy(flow)
    applied: list[dict[str, Any]] = []
    caller, callee = case_numbers(case)

    registers = [
        node for node in result.get("nodes") or []
        if node.get("type") == "action" and node.get("action") == "register"
    ]
    candidates = [value for value in (caller, callee) if value]
    for index, node in enumerate(registers):
        params = node.setdefault("params", {})
        if params.get("extension"):
            continue
        if not candidates:
            break
        value = candidates[min(index, len(candidates) - 1)]
        params["extension"] = value
        node["auto_fill"] = [
            *(node.get("auto_fill") or []),
            {"field": "extension", "from": "case", "rule": "R-NUM-01"},
        ]
        node["source"] = {**(node.get("source") or {}), "origin": "auto", "rule": "R-NUM-01"}
        node["description"] = node_sentence({**node, "_case": case})
        applied.append({
            "rule": "R-NUM-01",
            "node_id": node.get("id"),
            "field": "extension",
            "value": value,
        })
    return result, applied


def apply_suggestion(flow: dict[str, Any], suggestion: dict[str, Any], *, case: Any = None) -> dict[str, Any]:
    """把一条 suggest 建议落成节点（追加到 end 之前），返回新 flow。"""
    from app.services.flow_graph.sentences import make_node

    result = copy.deepcopy(flow)
    nodes = result.get("nodes") or []
    existing = {str(node.get("id")) for node in nodes}
    if "node_id" in suggestion:  # 参数修订型建议
        target = next((node for node in nodes if node.get("id") == suggestion["node_id"]), None)
        if target is None:
            return result
        target.setdefault("params", {}).update(suggestion.get("params") or {})
        target["source"] = {**(target.get("source") or {}), "origin": "manual"}
        target["description"] = node_sentence({**target, "_case": case})
        return result

    spec = dict(suggestion)
    action = spec.get("action") or spec.get("type") or "verify"
    node_id = next_node_id(action, existing)
    node = make_node(
        {
            "type": spec.get("type") or "action",
            "action": spec.get("action"),
            "params": spec.get("params") or {},
            "assertion": spec.get("assertion"),
            "description": spec.get("description") or "",
            "confidence": 0.9,
        },
        node_id=node_id,
        index=len(nodes),
        origin="auto",
        case=case,
    )
    # 插到 end 之前
    end_index = next((i for i, item in enumerate(nodes) if item.get("type") == "end"), len(nodes))
    chain = [*nodes[:end_index], node, *nodes[end_index:]]
    result["nodes"] = chain
    result["edges"] = chain_edges(chain) if _is_linear(chain) else result.get("edges")
    return result


def _is_linear(nodes: list[dict[str, Any]]) -> bool:
    return not any(node.get("type") in {"condition", "loop"} for node in nodes)
