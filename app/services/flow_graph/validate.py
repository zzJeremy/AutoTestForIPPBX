"""flow-v1 一致性校验（C1~C12，设计 §4.2）。

输出统一为结构化问题列表::

    {"rule": "C3", "level": "block|warn|suggest", "message": "...", "node_id": "...", "fix": "..."}

``level == "block"`` 的问题在保存（C2/C12 除外，保存会重编译）与激活时阻断。
"""

from __future__ import annotations

import copy as _copy
import re
from collections import OrderedDict
from typing import Any

from app.services.flow_graph.model import (
    ASSERTION_TYPES,
    EXECUTABLE_NODE_TYPES,
    FLOW_ACTIONS,
    FlowStructureError,
    adjacency,
    captured_variables,
    end_nodes,
    flow_edges,
    flow_nodes,
    ir_digest,
    node_map,
    ordered_nodes,
    referenced_variables,
    source_marks,
    start_nodes,
    text_nodes,
    topological_order,
)
from app.services.flow_graph.rules import evaluate_rules
from app.services.flow_graph.sentences import node_sentence, parse_sentence, render_text

_LEVEL_FROM_RULE = {"auto": "suggest", "suggest": "suggest", "manual": "warn"}
_ID_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_RENDERED_LINE_RE = re.compile(r"^\d+\.(.*)$")

# C1~C12 是纯函数（依赖 flow/文本/用例字段/开关），同一流程在列表、工作台、
# 详情页会被反复校验。按 IR 摘要缓存结果，避免重复渲染与 NL 往返解析。
_VALIDATE_CACHE: "OrderedDict[tuple, list[dict[str, Any]]]" = OrderedDict()
_VALIDATE_CACHE_MAX = 4096


def _case_key(case: Any) -> tuple:
    if case is None:
        return ()
    if isinstance(case, dict):
        get = case.get
    else:
        def get(name, default=None):
            return getattr(case, name, default)
    import json

    params = get("parameters", None) or {}
    return (
        str(get("caller_number", "") or ""),
        str(get("callee_number", "") or ""),
        json.dumps(params, ensure_ascii=False, sort_keys=True, default=str),
        str(getattr(get("module", ""), "value", get("module", "")) or ""),
        str(get("case_id", "") or ""),
    )

_REQUIRED_PARAMS: dict[str, tuple[str, ...]] = {
    "register": ("extension",),
    "call": ("callee",),
    "wait": ("duration",),
    "dtmf": ("digits",),
    "transfer": ("target",),
    "forward": ("target",),
    "ssh": ("command",),
    "web_sub": ("sub_action",),
    "expect_status": ("expected_status",),
    "feature_code": ("feature_code",),
}


def _issue(
    rule: str,
    level: str,
    message: str,
    *,
    node_id: str | None = None,
    fix: str | None = None,
) -> dict[str, Any]:
    return {"rule": rule, "level": level, "message": message, "node_id": node_id, "fix": fix}


def _normalize_text(text: str) -> str:
    return "\n".join(line.strip() for line in str(text or "").splitlines() if line.strip())


def _check_structure(flow: dict[str, Any]) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    nodes = node_map(flow)
    graph = adjacency(flow)
    starts, ends = start_nodes(flow), end_nodes(flow)

    if len(starts) != 1:
        issues.append(_issue("C1", "block", f"必须且只能有 1 个开始节点，当前 {len(starts)} 个"))
    if len(ends) != 1:
        issues.append(_issue("C1", "block", f"必须且只能有 1 个结束节点，当前 {len(ends)} 个"))

    seen_ids: set[str] = set()
    for node in flow_nodes(flow):
        node_id = str(node.get("id") or "")
        if not node_id:
            issues.append(_issue("C11", "block", "存在没有 id 的节点"))
            continue
        if node_id in seen_ids:
            issues.append(_issue("C11", "block", f"节点 id 重复: {node_id}", node_id=node_id))
        seen_ids.add(node_id)
        if not _ID_RE.match(node_id):
            issues.append(_issue(
                "C11", "block", f"节点 id '{node_id}' 非法（字母/数字/下划线，且不以数字开头）",
                node_id=node_id,
            ))
        if node.get("type") not in {"start", "end", "action", "condition", "assertion", "loop", "note", "unmapped"}:
            issues.append(_issue("C1", "block", f"未知节点类型: {node.get('type')}", node_id=node_id))

    # 边引用的节点必须存在
    for edge in flow_edges(flow):
        for end in ("source", "target"):
            if str(edge.get(end) or "") not in nodes:
                issues.append(_issue(
                    "C1", "block", f"连线 {edge.get('id') or '?'} 的 {end} 指向不存在的节点 {edge.get(end)!r}"
                ))

    # 出口/入口数量（按 source 建一次出边索引，避免每个节点重复扫全部边）
    outgoing: dict[str, list[dict[str, Any]]] = {}
    for edge in flow_edges(flow):
        outgoing.setdefault(str(edge.get("source") or ""), []).append(edge)
    for node in flow_nodes(flow):
        node_id = str(node.get("id") or "")
        node_type = node.get("type")
        outs = outgoing.get(node_id, [])
        if node_type == "condition":
            handles = {str(edge.get("sourceHandle") or "") for edge in outs}
            if len(outs) != 2 or handles != {"true", "false"}:
                issues.append(_issue(
                    "C1", "block",
                    f"条件节点 {node_id} 必须有 true/false 两条出边（当前 {len(outs)} 条，端口 {sorted(handles)}）",
                    node_id=node_id,
                ))
            if not str(node.get("expr") or "").strip():
                issues.append(_issue("C1", "block", f"条件节点 {node_id} 缺少条件表达式", node_id=node_id))
        elif node_type == "end":
            if outs:
                issues.append(_issue("C1", "block", f"结束节点 {node_id} 不能有出边", node_id=node_id))
        elif node_type in {"action", "loop", "unmapped"}:
            if len(outs) != 1:
                issues.append(_issue(
                    "C1", "block", f"节点 {node_id} 必须有且仅有 1 条出边（当前 {len(outs)}）",
                    node_id=node_id,
                ))
        elif node_type == "start":
            if len(outs) != 1:
                issues.append(_issue("C1", "block", "开始节点必须有且仅有 1 条出边", node_id=node_id))

    # 可达性 + 无环
    if len(starts) == 1:
        from app.services.flow_graph.model import reachable_from

        reachable = reachable_from(flow, str(starts[0].get("id")), _adjacency=graph)
        for node in flow_nodes(flow):
            node_id = str(node.get("id") or "")
            if node_id and node_id not in reachable:
                issues.append(_issue("C1", "block", f"节点 {node_id} 从开始节点不可达", node_id=node_id))
        if ends and str(ends[0].get("id")) not in reachable:
            issues.append(_issue("C1", "block", "结束节点不可达"))
    try:
        topological_order(flow)
    except FlowStructureError as exc:
        issues.append(_issue("C1", "block", str(exc)))

    # 循环节点 body 结构
    for node in flow_nodes(flow):
        if node.get("type") != "loop":
            continue
        body = [str(item) for item in node.get("body") or []]
        if not body:
            issues.append(_issue("C1", "block", f"循环节点 {node.get('id')} 缺少 body", node_id=node.get("id")))
        for body_id in body:
            target = nodes.get(body_id)
            if target is None:
                issues.append(_issue(
                    "C11", "block", f"循环节点 {node.get('id')} 的 body 引用不存在的节点 {body_id}",
                    node_id=node.get("id"),
                ))
            elif target.get("type") != "action":
                issues.append(_issue(
                    "C1", "block", f"循环体节点 {body_id} 必须是 action（P1.3 限制）", node_id=node.get("id")
                ))
        try:
            count = int(node.get("max_iterations") or 1)
            if not 1 <= count <= 50:
                issues.append(_issue(
                    "C1", "block", f"循环节点 {node.get('id')} 的 max_iterations 必须在 1..50", node_id=node.get("id")
                ))
        except (TypeError, ValueError):
            issues.append(_issue("C1", "block", f"循环节点 {node.get('id')} 的 max_iterations 非法", node_id=node.get("id")))
    return issues


def _check_nodes(flow: dict[str, Any], case: Any) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    for node in flow_nodes(flow):
        node_id = str(node.get("id") or "")
        node_type = node.get("type")
        if node_type in EXECUTABLE_NODE_TYPES and not str(node.get("description") or "").strip():
            issues.append(_issue("C5", "block", f"节点 {node_id} 缺少 description（NL 句子）", node_id=node_id))

        if node_type == "action":
            action = str(node.get("action") or "")
            if action not in FLOW_ACTIONS:
                issues.append(_issue(
                    "C7", "block",
                    f"节点 {node_id} 的动作 '{action}' 不在 P1 白名单（capacity/sipp 走场景模板）",
                    node_id=node_id,
                ))
            params = node.get("params") if isinstance(node.get("params"), dict) else {}
            for key in _REQUIRED_PARAMS.get(action, ()):
                if params.get(key) in (None, ""):
                    issues.append(_issue(
                        "C7", "block", f"节点 {node_id}（{action}）缺少必填参数 {key}", node_id=node_id
                    ))
            times = node.get("times")
            if times is not None and (not isinstance(times, int) or isinstance(times, bool) or times < 1):
                issues.append(_issue("C7", "block", f"节点 {node_id} 的 times 必须为 ≥1 的整数", node_id=node_id))
        elif node_type == "assertion":
            assertion = node.get("assertion") or {}
            assertion_type = str(assertion.get("type") or "")
            if assertion_type not in ASSERTION_TYPES:
                issues.append(_issue(
                    "C8", "block",
                    f"断言节点 {node_id} 的类型 '{assertion_type}' 不受支持"
                    f"（可用: {', '.join(sorted(ASSERTION_TYPES))}）",
                    node_id=node_id,
                ))
        elif node_type == "condition":
            scope = node.get("scope") or "static"
            if scope not in {"static", "runtime"}:
                issues.append(_issue("C1", "block", f"条件节点 {node_id} 的 scope 必须是 static/runtime", node_id=node_id))
    return issues


def _check_evidence(flow: dict[str, Any]) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    nodes = [node for node in flow_nodes(flow) if node.get("type") == "assertion"]
    required_nodes = [
        node for node in nodes
        if (node.get("assertion") or {}).get("required", True)
    ]
    if not nodes:
        issues.append(_issue(
            "C8", "block",
            "流程没有断言节点；无 required 证据的 flow 用例不能激活（对齐 ADR-004）",
            fix="添加 assertion 节点（如 cdr/sip_signal）",
        ))
    elif not required_nodes:
        issues.append(_issue("C8", "block", "没有任何 required 断言，执行无法判定通过"))
    for node in required_nodes:
        assertion = node.get("assertion") or {}
        if not assertion.get("type"):
            issues.append(_issue("C8", "block", f"断言节点 {node.get('id')} 缺少类型", node_id=node.get("id")))
    return issues


def _check_compiled(flow: dict[str, Any]) -> list[dict[str, Any]]:
    compiled = flow.get("compiled")
    if not isinstance(compiled, dict) or not compiled:
        return [_issue("C2", "block", "缺少编译快照 compiled（保存时由服务端重新编译）")]
    if compiled.get("ir_digest") != ir_digest(flow):
        return [_issue(
            "C2", "block",
            "编译快照与当前 IR 不一致（流程被改动但未重编译），请重新保存",
            fix="重新保存以重编译",
        )]
    return []


def _check_text(
    flow: dict[str, Any], test_steps: str | None, rendered: str
) -> list[dict[str, Any]]:
    if test_steps is None:
        return []
    if _normalize_text(test_steps) != _normalize_text(rendered):
        return [_issue(
            "C3", "block",
            "test_steps 与流程渲染文本不一致（flow 模式下文本由渲染器维护，禁止直接改写）",
            fix="保存时以渲染文本覆盖，或走 NL 同步（/flow/sync-text）",
        )]
    return []


def _check_variables(flow: dict[str, Any], case: Any) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    defined = captured_variables(flow)
    parameters = {}
    if isinstance(case, dict):
        parameters = case.get("parameters") or {}
    else:
        parameters = getattr(case, "parameters", None) or {}
    if isinstance(parameters, dict):
        defined |= set(parameters)
    for name in ("caller", "callee"):
        defined.add(name)
    for name in referenced_variables(flow):
        if name.startswith("device."):
            from app.engine.step_flow import DEVICE_VAR_ALLOWLIST

            key = name.split(".", 1)[1]
            if key not in DEVICE_VAR_ALLOWLIST:
                issues.append(_issue(
                    "C11", "block",
                    f"${{{name}}} 引用了未授权的设备配置键；只允许白名单非凭据键"
                    f"（{', '.join(sorted(DEVICE_VAR_ALLOWLIST))}）",
                ))
            continue
        if name not in defined:
            issues.append(_issue(
                "C11", "block",
                f"${{{name}}} 未定义：请先用步骤 capture 写入，或在用例 parameters 中声明",
            ))
    return issues


def _sentences_from_rendered(
    rendered: str, nodes: list[dict[str, Any]]
) -> list[str] | None:
    """从已渲染文本还原每行句子（行数与节点数一致时），避免重复 node_sentence。"""
    lines = rendered.splitlines()
    if len(lines) != len(nodes):
        return None
    sentences: list[str] = []
    for line in lines:
        match = _RENDERED_LINE_RE.match(line.strip())
        if match is None:
            return None
        sentences.append(match.group(1).strip())
    return sentences


def _check_roundtrip(
    flow: dict[str, Any], case: Any, rendered: str
) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    nodes = text_nodes(flow)
    sentences = _sentences_from_rendered(rendered, nodes)
    for index, node in enumerate(nodes):
        sentence = (
            sentences[index]
            if sentences is not None
            else node_sentence(node if node.get("type") != "action" else {**node, "_case": case}).strip()
        )
        if not sentence:
            continue
        parsed = parse_sentence(sentence, case=case)
        expected_type = node.get("type")
        if parsed.get("type") != expected_type:
            level = "block" if (node.get("source") or {}).get("origin") == "nl" else "warn"
            issues.append(_issue(
                "C12", level,
                f"句子『{sentence}』往返解析为 {parsed.get('type')}，与节点类型 {expected_type} 不一致",
                node_id=node.get("id"),
                fix="改写为规范句式，或改由图/列表编辑",
            ))
            continue
        if expected_type == "action":
            if parsed.get("action") != node.get("action"):
                level = "block" if (node.get("source") or {}).get("origin") == "nl" else "warn"
                issues.append(_issue(
                    "C12", level,
                    f"句子『{sentence}』解析为动作 {parsed.get('action')}，与节点动作 {node.get('action')} 不一致",
                    node_id=node.get("id"),
                    fix="使用规范句式或改写节点参数",
                ))
        elif expected_type == "unmapped":
            # 未识别句原样保留，属于合法的"待修正"，不计入往返失败
            continue
    # 节点级无问题时再做整体文本往返比较（保持原 C12 语义与报错优先级）
    if not issues and _normalize_text(rendered) != _normalize_text(
        render_text(_reparse(flow, rendered, case), case=case)
    ):
        issues.append(_issue("C12", "block", "NL 文本往返不幂等（渲染→解析→渲染结果变化）"))
    return issues


def _reparse(flow: dict[str, Any], rendered: str, case: Any) -> dict[str, Any]:
    from app.services.flow_graph.nl_sync import sync_text

    return sync_text(flow, rendered, case=case)["flow"]


def validate_flow(
    flow: dict[str, Any],
    *,
    case: Any = None,
    test_steps: str | None = None,
    check_compiled: bool = True,
    check_text: bool = True,
    run_when_enabled: bool | None = None,
    rendered: str | None = None,
) -> list[dict[str, Any]]:
    """执行 C1~C12 校验并返回问题列表（空 = 通过）。

    ``rendered`` 可由调用方传入已渲染文本，避免校验重复渲染同一流程。
    """
    if rendered is None:
        rendered = render_text(flow, case=case)
    if run_when_enabled is None:
        from app.config import get_settings
        run_when_enabled = bool(getattr(get_settings(), "flow_run_when", False))
    compiled_snapshot = flow.get("compiled")
    cache_key = (
        ir_digest(flow),
        source_marks(flow),
        bool(compiled_snapshot),
        str((compiled_snapshot or {}).get("ir_digest") or "") if isinstance(compiled_snapshot, dict) else "",
        rendered,
        test_steps,
        check_compiled,
        check_text,
        bool(run_when_enabled),
        _case_key(case),
    )
    cached = _VALIDATE_CACHE.get(cache_key)
    if cached is not None:
        _VALIDATE_CACHE.move_to_end(cache_key)
        return _copy.deepcopy(cached)
    issues: list[dict[str, Any]] = []
    issues.extend(_check_structure(flow))
    issues.extend(_check_nodes(flow, case))
    issues.extend(_check_evidence(flow))
    issues.extend(_check_variables(flow, case))
    if check_compiled:
        issues.extend(_check_compiled(flow))
    if check_text:
        issues.extend(_check_text(flow, test_steps, rendered))
    issues.extend(_check_roundtrip(flow, case, rendered))

    if not run_when_enabled:
        for node in flow_nodes(flow):
            if node.get("type") == "loop":
                issues.append(_issue(
                    "C1", "block",
                    f"循环节点 {node.get('id')} 属 P1.3，需开启 IPPBX_FLOW_RUN_WHEN",
                    node_id=node.get("id"),
                ))
            if node.get("type") == "condition" and (node.get("scope") or "static") == "runtime":
                issues.append(_issue(
                    "C1", "block",
                    f"运行期条件节点 {node.get('id')} 需开启 IPPBX_FLOW_RUN_WHEN",
                    node_id=node.get("id"),
                ))
            if node.get("type") == "action" and node.get("run_when"):
                issues.append(_issue(
                    "C1", "block",
                    f"节点 {node.get('id')} 使用了 run_when，需开启 IPPBX_FLOW_RUN_WHEN",
                    node_id=node.get("id"),
                ))

    # C10：未映射节点
    for node in flow_nodes(flow):
        if node.get("type") == "unmapped":
            issues.append(_issue(
                "C10", "block",
                f"存在未映射句子：{node.get('description') or node.get('text')}",
                node_id=node.get("id"),
                fix="改写该句为可执行动作",
            ))

    # C9：经验规则（警告/建议，不阻断）
    for item in evaluate_rules(flow, case):
        issues.append(_issue(
            f"C9/{item['rule']}",
            _LEVEL_FROM_RULE.get(item["level"], "suggest"),
            item["message"],
            node_id=item.get("node_id"),
            fix=item.get("fix"),
        ))
    _VALIDATE_CACHE[cache_key] = issues
    if len(_VALIDATE_CACHE) > _VALIDATE_CACHE_MAX:
        _VALIDATE_CACHE.popitem(last=False)
    return issues


def blocking_issues(issues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [issue for issue in issues if issue.get("level") == "block"]


def issues_payload(issues: list[dict[str, Any]]) -> dict[str, Any]:
    """按 阻断/警告/建议 分组，供 API 与前端直接消费。"""
    groups: dict[str, list[dict[str, Any]]] = {"block": [], "warn": [], "suggest": []}
    for issue in issues:
        groups.setdefault(issue.get("level") or "warn", []).append(issue)
    return {
        "block": groups.get("block", []),
        "warn": groups.get("warn", []),
        "suggest": groups.get("suggest", []),
        "total": len(issues),
        "blocking": len(groups.get("block", [])),
    }


__all__ = [
    "validate_flow",
    "blocking_issues",
    "issues_payload",
    "ordered_nodes",
]
