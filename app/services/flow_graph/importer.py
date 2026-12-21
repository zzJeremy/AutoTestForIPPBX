"""存量用例 → flow-v1 的导入（设计 §7.4）。

- 49 条 structured-v1 → 线性 flow（无损；全部标 origin=auto）；
- 文本用例 → ``parse_text``（无法识别的句子保留 unmapped）；
- case-spec-v2 不走本模块（图作为其编辑视图，改槽位由 spec API 负责）。
"""

from __future__ import annotations

import copy
from typing import Any

from app.services.flow_graph.model import is_flow, linear_flow, make_position
from app.services.flow_graph.nl_sync import parse_text
from app.services.flow_graph.sentences import ACTION_LABELS, next_node_id

_STEP_EXTRA_KEYS = ("when", "times", "interval", "capture")


def _case_value(case: Any, name: str, default: Any = None) -> Any:
    if isinstance(case, dict):
        return case.get(name, default)
    return getattr(case, name, default)


def flow_from_structured(
    structured: Any,
    *,
    case: Any = None,
    origin: str = "auto",
) -> dict[str, Any]:
    """structured-v1（dict 或 list）→ 线性 flow-v1。未知动作保留为 unmapped。"""
    from app.engine.step_flow import STEPS_FORMAT

    if isinstance(structured, dict):
        steps = structured.get("steps") if structured.get("format") == STEPS_FORMAT else None
        steps = steps or []
    elif isinstance(structured, list):
        steps = structured
    else:
        steps = []

    existing = {"start", "end"}
    nodes: list[dict[str, Any]] = []
    for index, step in enumerate([s for s in steps if isinstance(s, dict)], start=1):
        action = str(step.get("action") or "")
        description = str(step.get("description") or "").strip()
        node_id = str(step.get("name") or "").strip()
        if not node_id or node_id in existing:
            node_id = next_node_id(action or "step", existing)
        existing.add(node_id)
        node: dict[str, Any] = {
            "id": node_id,
            "type": "action",
            "action": action,
            "params": copy.deepcopy(step.get("params") or {}),
            "description": description or ACTION_LABELS.get(action, action),
            "source": {"origin": origin, "confidence": 1.0},
            "position": make_position(index),
        }
        for key in _STEP_EXTRA_KEYS:
            value = step.get(key)
            default = {"when": None, "times": 1, "interval": 0, "capture": None}[key]
            if value not in (None, "") and value != default:
                node[key] = copy.deepcopy(value)
        nodes.append(node)

    start = {"id": "start", "type": "start", "position": make_position(0)}
    end = {"id": "end", "type": "end", "position": make_position(len(nodes) + 1)}
    return linear_flow(
        [start, *nodes, end], snapshot={"imported_from": "structured-v1"}
    )


def flow_from_text(text: str, *, case: Any = None) -> dict[str, Any]:
    return parse_text(text, case=case)


def flow_from_case(case: Any) -> dict[str, Any] | None:
    """按解析优先级把用例内容转成 flow-v1；case-spec/空用例返回 None。"""
    steps = _case_value(case, "steps")
    if is_flow(steps):
        return copy.deepcopy(steps)
    if isinstance(steps, dict) and steps.get("format") == "case-spec-v2":
        return None
    if isinstance(steps, dict) and steps.get("format") == "structured-v1":
        return flow_from_structured(steps, case=case)
    if isinstance(steps, list) and steps:
        return flow_from_structured(steps, case=case)
    text = str(_case_value(case, "test_steps") or "")
    if text.strip():
        return flow_from_text(text, case=case)
    return None
