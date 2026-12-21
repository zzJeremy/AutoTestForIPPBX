"""NL ↔ IR 增量同步（设计 §4.3）。

- ``parse_text``：文本 → 新 flow（导入为图）；
- ``sync_text``：在现有 flow 上按句 diff，只重建变化的节点，返回变更摘要；
- 含分支/循环的流程只允许逐句改写，结构变更明确拒绝（不做静默降级）。
"""

from __future__ import annotations

import copy
from difflib import SequenceMatcher
from typing import Any

from app.services.flow_graph.model import (
    chain_edges,
    flow_nodes,
    linear_flow,
    make_position,
    node_map,
    normalize_flow,
    text_nodes,
)
from app.services.flow_graph.sentences import (
    case_numbers,
    make_node,
    next_node_id,
    node_sentence,
    parse_sentence,
)


def split_sentences(text: str) -> list[str]:
    """按解析器同一套规则拆句（编号去掉，括号内分隔符不拆）。

    只拆句、不做动作识别与参数提取：C12 往返校验会对每条文本调用这里，
    复用 ``parse_test_steps`` 会白白承担动作/参数解析成本。
    """
    from app.services.step_parser import _STEP_NUMBER_RE, _split_step_lines

    if not text or not str(text).strip():
        return []
    sentences: list[str] = []
    for line in _split_step_lines(str(text).strip()):
        match = _STEP_NUMBER_RE.match(line)
        sentence = (match.group(2) if match else line).strip()
        if sentence:
            sentences.append(sentence)
    return sentences


def _sentence_of(node: dict[str, Any], case: Any) -> str:
    decorated = {**node, "_case": case} if node.get("type") == "action" else node
    return node_sentence(decorated).strip()


def _has_branch(flow: dict[str, Any]) -> bool:
    return any(node.get("type") in {"condition", "loop"} for node in flow_nodes(flow))


def _apply_parsed(node: dict[str, Any], spec: dict[str, Any], *, index: int, case: Any) -> dict[str, Any]:
    """把解析结果写回既有节点：保留 id/position，来源标 manual（人工改写）。"""
    updated = {
        "id": node.get("id"),
        "type": spec.get("type") or "unmapped",
        "description": spec.get("description") or "",
        "source": {
            "origin": "manual",
            "confidence": spec.get("confidence"),
        },
        "position": node.get("position") or make_position(index),
    }
    for key in (
        "action", "params", "expr", "scope", "assertion",
        "max_iterations", "body", "text", "suggestion", "phase",
    ):
        if spec.get(key) not in (None, ""):
            updated[key] = spec[key]
    if updated["type"] == "action" and not isinstance(updated.get("params"), dict):
        updated["params"] = {}
    if updated["type"] == "unmapped" and not updated.get("text"):
        updated["text"] = updated["description"]
    # 人工改过的字段不再被规则覆盖（设计 §4.1）
    if spec.get("action") and node.get("action") and spec["action"] != node["action"]:
        updated["source"]["origin"] = "manual"
    return updated


def _structural_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [item for item in items if item["kind"] in {"added", "removed"}]


def sync_text(
    flow: dict[str, Any],
    new_text: str,
    *,
    case: Any = None,
) -> dict[str, Any]:
    """按句 diff 把新文本同步进 IR。

    Returns:
        {"flow": IR, "items": [变更摘要], "errors": [拒绝原因], "text": 渲染文本}
        ``errors`` 非空时 ``flow`` 为原样返回，调用方不得落库。
    """
    # compiled 是派生快照，sync 开头就会丢弃（结尾置空），无需深拷贝。
    base = normalize_flow({
        key: copy.deepcopy(value) for key, value in flow.items() if key != "compiled"
    })
    old_nodes = text_nodes(base)
    old_sentences = [_sentence_of(node, case) for node in old_nodes]
    new_sentences = split_sentences(new_text)

    matcher = SequenceMatcher(a=old_sentences, b=new_sentences, autojunk=False)
    items: list[dict[str, Any]] = []
    ordered: list[dict[str, Any]] = []
    used_ids = set(node_map(base))

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            ordered.extend(old_nodes[i1:i2])
            continue
        if tag == "delete":
            for node in old_nodes[i1:i2]:
                items.append({
                    "kind": "removed",
                    "node_id": node.get("id"),
                    "description": node.get("description"),
                })
            continue
        if tag == "insert":
            for offset, sentence in enumerate(new_sentences[j1:j2]):
                spec = parse_sentence(sentence, case=case)
                node_id = next_node_id(str(spec.get("action") or spec.get("type") or "node"), used_ids)
                used_ids.add(node_id)
                node = make_node(spec, node_id=node_id, index=len(ordered) + offset, case=case)
                ordered.append(node)
                items.append({
                    "kind": "added",
                    "node_id": node_id,
                    "description": sentence,
                    "action": node.get("action") or node.get("type"),
                    "confidence": (node.get("source") or {}).get("confidence"),
                })
            continue
        # replace：按位置配对为 modified，多出的算 added/removed
        old_part = old_nodes[i1:i2]
        new_part = new_sentences[j1:j2]
        paired = min(len(old_part), len(new_part))
        for offset in range(paired):
            old_node = old_part[offset]
            spec = parse_sentence(new_part[offset], case=case)
            updated = _apply_parsed(old_node, spec, index=len(ordered), case=case)
            ordered.append(updated)
            items.append({
                "kind": "modified",
                "node_id": updated.get("id"),
                "description": new_part[offset],
                "action": updated.get("action") or updated.get("type"),
                "previous": old_node.get("description"),
                "confidence": (updated.get("source") or {}).get("confidence"),
            })
        for node in old_part[paired:]:
            items.append({
                "kind": "removed",
                "node_id": node.get("id"),
                "description": node.get("description"),
            })
        for offset, sentence in enumerate(new_part[paired:]):
            spec = parse_sentence(sentence, case=case)
            node_id = next_node_id(str(spec.get("action") or spec.get("type") or "node"), used_ids)
            used_ids.add(node_id)
            node = make_node(spec, node_id=node_id, index=len(ordered) + offset, case=case)
            ordered.append(node)
            items.append({
                "kind": "added",
                "node_id": node_id,
                "description": sentence,
                "action": node.get("action") or node.get("type"),
                "confidence": (node.get("source") or {}).get("confidence"),
            })

    structural = _structural_items(items)
    if structural and _has_branch(base):
        return {
            "flow": flow,
            "items": items,
            "errors": [
                "branch_flow_structure_locked: 含条件/循环节点的流程不能通过 NL 文本增删节点"
                "（会破坏分支拓扑）；请逐句改写，结构变更请用图或列表视图"
            ],
            "text": "\n".join(f"{i}.{s}" for i, s in enumerate(old_sentences, 1)),
        }

    # 更新节点集合
    if not structural:
        by_id = {node.get("id"): node for node in ordered if node.get("id")}
        base["nodes"] = [
            by_id.get(node.get("id"), node) if node.get("id") in by_id else node
            for node in flow_nodes(base)
        ]
    else:
        start = [n for n in flow_nodes(base) if n.get("type") == "start"] or [
            {"id": "start", "type": "start", "position": make_position(0)}
        ]
        end = [n for n in flow_nodes(base) if n.get("type") == "end"] or [
            {"id": "end", "type": "end", "position": make_position(999)}
        ]
        notes = [n for n in flow_nodes(base) if n.get("type") == "note"]
        chain = [start[0], *ordered, end[0]]
        base["nodes"] = chain + notes
        base["edges"] = chain_edges(chain)

    base["compiled"] = {}
    return {
        "flow": base,
        "items": items,
        "errors": [],
        "text": "",
    }


def parse_text(
    text: str,
    *,
    case: Any = None,
    snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """文本 → 新 flow-v1（导入为图 / 新建流程）。

    未识别句子保留为 ``unmapped`` 节点（不丢弃），并记录原文快照供审计。
    """
    sentences = split_sentences(text)
    existing: set[str] = {"start", "end"}
    nodes: list[dict[str, Any]] = []
    for index, sentence in enumerate(sentences, start=1):
        spec = parse_sentence(sentence, case=case)
        node_id = next_node_id(str(spec.get("action") or spec.get("type") or "node"), existing)
        existing.add(node_id)
        nodes.append(make_node(spec, node_id=node_id, index=index, case=case))

    start = {"id": "start", "type": "start", "position": make_position(0)}
    end = {"id": "end", "type": "end", "position": make_position(len(nodes) + 1)}
    return linear_flow(
        [start, *nodes, end],
        snapshot=snapshot or {"imported_from": "text", "text": str(text or "")},
    )


__all__ = [
    "parse_text",
    "sync_text",
    "split_sentences",
    "case_numbers",
    "node_map",
]
