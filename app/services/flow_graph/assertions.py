"""从用例字段派生 flow-v1 断言节点（规则化，非智能推断）。

目标：把存量 49 条「有 verify_method、无 assertion 节点」的 flow 用例一次性补上
**可机器检查的候选判据**，再由人工复核。这里只做确定性映射：

- ``verify_method`` → 断言类型（``METHOD_TO_ASSERTION``）；
- ``expected_result`` 中的 SIP 4xx/5xx/6xx → ``require.response``，否则用
  ``INVITE → BYE`` 基础序列；
- 生成节点统一 ``summary.origin=auto`` / ``confidence=0.5``，并在描述里写明
  「自动生成，待复核」，绝不自动审批（落库仍走 ``ai_draft``/评审中）。

设计：``docs/design/case-authoring-v3.md``。
"""

from __future__ import annotations

import re
from typing import Any, Iterable

# 验证方式 → AssertionEngine 支持的断言类型。顺序即生成顺序（稳定 id 依赖它）。
METHOD_TO_ASSERTION: dict[str, str] = {
    "SIP信令": "sip_signal",
    "CDR话单": "cdr",
    "RTP媒体": "rtp",
    "话机状态": "phone_status",
    "Web网管": "web",
    "SSH命令": "ssh",
    "告警日志": "alarm",
    "设备配置": "device_config",
}

# 没有对应断言类型的验证方式：不生成节点，返回原因供工作台展示。
UNSUPPORTED_METHOD_REASONS: dict[str, str] = {
    "PBX日志": "PBX 日志依赖设备侧采集/ES，当前断言引擎无对应类型，需人工补充或保留原格式",
    "模拟线路": "模拟线路（FXS/FXO 环回台）目前走专用验证器，flow 断言引擎无对应类型",
}

_METHOD_SPLIT_RE = re.compile(r"[,，、;；]+")
_SIP_CODE_RE = re.compile(r"(?<!\d)([456]\d{2})(?!\d)")
_NEGATIVE_HINTS = (
    "异常", "失败", "拒绝", "忙", "不可达", "无应答", "超时", "空号",
    "欠费", "错误", "不成功", "无法接通", "未接通", "呼损",
)


def split_verify_methods(verify_method: Any) -> list[str]:
    """拆分 ``verify_method``（逗号/中文逗号/顿号/分号分隔），保序去重。"""
    text = str(verify_method or "").strip()
    if not text:
        return []
    methods: list[str] = []
    for raw in _METHOD_SPLIT_RE.split(text):
        method = raw.strip()
        if method and method not in methods:
            methods.append(method)
    return methods


def skipped_methods(case: Any) -> list[dict[str, str]]:
    """返回无法自动映射的验证方式及原因（PBX日志/模拟线路等）。"""
    skipped: list[dict[str, str]] = []
    for method in split_verify_methods(getattr(case, "verify_method", None)):
        if method in METHOD_TO_ASSERTION:
            continue
        skipped.append({
            "method": method,
            "reason": UNSUPPORTED_METHOD_REASONS.get(
                method, "该验证方式没有对应的断言类型，需人工补充"
            ),
        })
    return skipped


def _text_field(case: Any, name: str) -> str:
    value = getattr(case, name, None)
    return "" if value is None else str(value)


def _is_negative_case(case: Any) -> bool:
    case_type = getattr(case, "case_type", None)
    case_type_text = str(getattr(case_type, "value", case_type) or "")
    if "异常" in case_type_text:
        return True
    haystack = " ".join(
        _text_field(case, key)
        for key in ("expected_result", "verify_points", "case_name")
    )
    return any(hint in haystack for hint in _NEGATIVE_HINTS)


def _sip_requirement(case: Any) -> tuple[dict[str, Any], str | None]:
    """SIP 判据启发式：预期结果里的 4xx/5xx/6xx 优先，否则基础序列。"""
    expected = _text_field(case, "expected_result")
    match = _SIP_CODE_RE.search(expected)
    if match:
        return {"require": {"response": [match.group(1)]}}, None
    if _is_negative_case(case):
        return (
            {"require_sequence": ["INVITE", "BYE"]},
            "负向/异常用例未在预期结果中找到 SIP 响应码，INVITE→BYE 序列判据需人工复核",
        )
    return {"require_sequence": ["INVITE", "BYE"]}, None


def _assertion_payload(case: Any, assertion_type: str) -> tuple[dict[str, Any], str | None]:
    """返回 ``(assertion 字段, review_hint)``；review_hint 非空表示需人工复核。"""
    if assertion_type == "sip_signal":
        return _sip_requirement(case)
    if assertion_type == "cdr":
        return {"require": {"min_records": 1}}, None
    if assertion_type == "rtp":
        return {"require": {"min_packets_sent": 1}}, None
    if assertion_type == "phone_status":
        return {"require": {"registered": True}}, None
    if assertion_type == "web":
        return {"require": {"http_status": 200}}, None
    if assertion_type == "ssh":
        return {"require": {"exit_code": 0}}, None
    if assertion_type == "alarm":
        return {"require": {"min_records": 1}}, None
    if assertion_type == "device_config":
        return {"require": {"registered": True}}, None
    return {}, None


def _next_node_id(assertion_type: str, used: set[str]) -> str:
    index = 1
    while True:
        node_id = f"assert_{assertion_type}_{index}"
        if node_id not in used:
            used.add(node_id)
            return node_id
        index += 1


def build_assertion_nodes(
    case: Any,
    existing_types: Iterable[str] | None = None,
    *,
    existing_ids: Iterable[str] | None = None,
) -> list[dict[str, Any]]:
    """为 ``verify_method`` 中每个缺失的类型生成一个断言节点（不修改入参）。

    Args:
        case: 用例（读 ``verify_method`` / ``expected_result`` / ``case_type``）。
        existing_types: 流程里已有的断言类型（避免重复生成）。
        existing_ids: 流程里已有的节点 id（避免 id 冲突）。
    """
    methods = split_verify_methods(getattr(case, "verify_method", None))
    present = {str(item) for item in (existing_types or ())}
    used_ids = {str(item) for item in (existing_ids or ())}
    nodes: list[dict[str, Any]] = []

    for method in methods:
        assertion_type = METHOD_TO_ASSERTION.get(method)
        if assertion_type is None or assertion_type in present:
            continue
        present.add(assertion_type)
        node_id = _next_node_id(assertion_type, used_ids)
        payload, review_hint = _assertion_payload(case, assertion_type)
        assertion: dict[str, Any] = {
            "id": node_id,
            "type": assertion_type,
            **payload,
            "required": True,
        }
        node: dict[str, Any] = {
            "id": node_id,
            "type": "assertion",
            "assertion": assertion,
            "description": f"断言：{method}（自动生成，待复核）",
            "position": {"x": 80, "y": 0},
            "source": {"origin": "auto", "confidence": 0.5, "rule": "verify_method"},
        }
        if review_hint:
            node["review_hint"] = review_hint
            node["review_required"] = True
        nodes.append(node)
    return nodes


def _edge_id(source: str, target: str, used: set[str]) -> str:
    base = f"e_{source}__{target}"
    candidate = base
    index = 2
    while candidate in used:
        candidate = f"{base}_{index}"
        index += 1
    used.add(candidate)
    return candidate


def merge_assertions_into_flow(
    flow: dict[str, Any], case: Any
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """把缺失断言节点插到 end 之前，并重接 inbound 边 → 新节点链 → end。

    - 只处理「唯一 start/唯一 end」的常规线性/分支流程；end 数量不是 1、end 无入边、
      或 end 有出边时**安全跳过**（返回原 flow 与空列表），不猜结构；
    - end 的多条入边全部改指向首个新节点，保证汇合点语义不变；
    - 已在流程中的断言类型不会重复生成。
    """
    if not isinstance(flow, dict):
        return flow, []
    nodes = flow.get("nodes")
    edges = flow.get("edges")
    if not isinstance(nodes, list) or not isinstance(edges, list):
        return flow, []

    ends = [node for node in nodes if isinstance(node, dict) and node.get("type") == "end"]
    if len(ends) != 1:
        return flow, []
    end = ends[0]
    end_id = str(end.get("id") or "")
    if not end_id:
        return flow, []

    incoming = [
        edge for edge in edges
        if isinstance(edge, dict) and str(edge.get("target") or "") == end_id
    ]
    if not incoming:
        return flow, []
    if any(str(edge.get("source") or "") == end_id for edge in edges if isinstance(edge, dict)):
        return flow, []

    existing_types = {
        str((node.get("assertion") or {}).get("type"))
        for node in nodes
        if isinstance(node, dict) and node.get("type") == "assertion"
        and isinstance(node.get("assertion"), dict)
    }
    existing_ids = {
        str(node.get("id")) for node in nodes if isinstance(node, dict) and node.get("id")
    }
    new_nodes = build_assertion_nodes(case, existing_types, existing_ids=existing_ids)
    if not new_nodes:
        return flow, []

    end_position = end.get("position") if isinstance(end.get("position"), dict) else {}
    end_x = end_position.get("x", 80)
    end_y = end_position.get("y", 0)
    for offset, node in enumerate(new_nodes):
        node["position"] = {
            "x": end_x,
            "y": end_y - (len(new_nodes) - offset) * 140,
        }

    # 逻辑上在 end 之前，同时插入节点声明中 end 之前，保证拓扑同层顺序稳定。
    end_index = nodes.index(end)
    nodes[end_index:end_index] = new_nodes

    first_id = str(new_nodes[0]["id"])
    for edge in incoming:
        edge["target"] = first_id

    used_edge_ids = {
        str(edge.get("id")) for edge in edges if isinstance(edge, dict) and edge.get("id")
    }
    chain = [str(node["id"]) for node in new_nodes] + [end_id]
    for source, target in zip(chain, chain[1:]):
        edges.append({
            "id": _edge_id(source, target, used_edge_ids),
            "source": source,
            "target": target,
        })
    return flow, new_nodes


__all__ = [
    "METHOD_TO_ASSERTION",
    "UNSUPPORTED_METHOD_REASONS",
    "build_assertion_nodes",
    "merge_assertions_into_flow",
    "skipped_methods",
    "split_verify_methods",
]
