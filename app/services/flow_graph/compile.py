"""flow-v1 → structured-v1（+ assertions）编译。

设计：``docs/design/flowchart-steps-design.md`` §6.1。

编译产物（``compiled``）：
- ``steps``：structured-v1 步骤（``name`` == 节点 id，保证结果可反查节点）；
- ``step_map``：``{step_name: node_id}``（按 name 而非 index，见 §5.5）；
- ``assertions`` / ``evidence``：类型化判据，与 case-spec 同构，供 AssertionEngine 消费；
- ``ir_digest``：编译时 IR 摘要，C2 用它判断"快照是否过期"。

条件编译：
- 静态条件（``scope=static``）编译为分支节点的 ``when``（if/else 用互补守卫）；
- 运行期条件（``scope=runtime``）编译为分支节点的 ``run_when``（P1.3，需开关）；
- 多个守卫（嵌套条件）用 ``and`` 连接，求值由 ``step_flow.evaluate_when`` 支持。

loop 节点（P1.3）：
- 循环体由 ``loop.body``（节点 id 数组）显式声明，按拓扑序静态展开 N 份；
- 每份步骤名 ``{node_id}_iter{k}``，``step_map`` 归到原节点；
- 需要 ``IPPBX_FLOW_RUN_WHEN`` 开关（关闭时编译直接报错，保存被阻断）。
"""

from __future__ import annotations

import copy
import json
import re
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any

from app.engine.step_flow import STEPS_FORMAT
from app.services.flow_graph.model import (
    FLOW_ACTIONS,
    FLOW_FORMAT,
    FlowCompileError,
    adjacency,
    ir_digest,
    loop_body_ids,
    node_map,
    ordered_nodes,
    outgoing_targets,
    reachable_from,
    sha256_digest,
)

_LITERAL_VAR_RE = re.compile(r"\$\{([A-Za-z_]\w*(?:\.\w+)*)\}")

# 编译是纯函数：同一 IR + 变量 + 开关的产物只与内容有关（compiled_at 每次刷新）。
_COMPILE_CACHE: "OrderedDict[tuple, dict[str, Any]]" = OrderedDict()
_COMPILE_CACHE_MAX = 1024


def _lookup(variables: dict[str, Any], path: str):
    current: Any = variables
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return _MISSING
        current = current[part]
    return current


_MISSING = object()


def substitute(value: Any, variables: dict[str, Any] | None) -> Any:
    """递归替换字符串中的 ``${var}``；未定义的引用原样保留。"""
    variables = variables or {}

    def _replace(match: re.Match) -> str:
        resolved = _lookup(variables, match.group(1))
        return match.group(0) if resolved is _MISSING or resolved is None else str(resolved)

    if isinstance(value, str):
        return _LITERAL_VAR_RE.sub(_replace, value)
    if isinstance(value, dict):
        return {key: substitute(item, variables) for key, item in value.items()}
    if isinstance(value, list):
        return [substitute(item, variables) for item in value]
    return value


def _guard_maps(
    flow: dict[str, Any],
    *,
    ordered: list[dict[str, Any]] | None = None,
    graph: dict[str, list[str]] | None = None,
) -> dict[str, dict[str, list[str]]]:
    """计算每个节点上的条件守卫（when/run_when 表达式列表）。

    对每个条件节点：true 分支独有可达集合 → 加 ``expr``；false 分支独有
    可达集合 → 加 ``not expr``。两个分支都可达的节点（汇合点）不加守卫。
    """
    guards: dict[str, dict[str, list[str]]] = {}

    def _add(node_id: str, key: str, expr: str) -> None:
        bucket = guards.setdefault(node_id, {"when": [], "run_when": []})
        if expr not in bucket[key]:
            bucket[key].append(expr)

    graph = graph if graph is not None else adjacency(flow)
    for node in ordered if ordered is not None else ordered_nodes(flow):
        if node.get("type") != "condition":
            continue
        expr = str(node.get("expr") or "").strip()
        if not expr:
            raise FlowCompileError(f"条件节点 {node.get('id')} 缺少 expr")
        key = "run_when" if (node.get("scope") or "static") == "runtime" else "when"
        true_targets = outgoing_targets(flow, str(node.get("id")), "true")
        false_targets = outgoing_targets(flow, str(node.get("id")), "false")
        if not true_targets or not false_targets:
            raise FlowCompileError(
                f"条件节点 {node.get('id')} 必须同时有 true/false 两条出边"
            )
        true_region: set[str] = set()
        for target in true_targets:
            true_region |= reachable_from(flow, target, _adjacency=graph)
        false_region: set[str] = set()
        for target in false_targets:
            false_region |= reachable_from(flow, target, _adjacency=graph)
        for node_id in true_region - false_region:
            _add(node_id, key, expr)
        for node_id in false_region - true_region:
            _add(node_id, key, f"not {expr}")
    return guards


def _combine(expressions: list[str]) -> str | None:
    parts = [expr.strip() for expr in expressions if str(expr or "").strip()]
    if not parts:
        return None
    # 不用括号：when/run_when 的 and 是平坦合取（左结合，语义等价），
    # 而白名单语法不接受括号，加括号反而会在保存校验时被判非法。
    return " and ".join(parts)


def _action_step(
    node: dict[str, Any],
    guard: dict[str, list[str]],
    variables: dict[str, Any],
    *,
    name_suffix: str = "",
    run_when_extra: str | None = None,
) -> dict[str, Any]:
    action = str(node.get("action") or "")
    if action not in FLOW_ACTIONS:
        raise FlowCompileError(
            f"节点 {node.get('id')} 的动作 '{action}' 不在 P1 白名单（{sorted(FLOW_ACTIONS)}）"
        )
    step: dict[str, Any] = {
        "name": str(node.get("id")) + name_suffix,
        "description": str(node.get("description") or "").strip() or action,
        "action": action,
        "params": substitute(copy.deepcopy(node.get("params") or {}), variables),
    }
    for key in ("times", "interval", "capture"):
        if node.get(key) not in (None, "", 1) or (key == "capture" and node.get(key)):
            step[key] = copy.deepcopy(node[key])
    when = _combine([*guard.get("when", []), str(node.get("when") or "")])
    if when:
        step["when"] = when
    run_when = _combine([*guard.get("run_when", []), str(node.get("run_when") or ""), run_when_extra or ""])
    if run_when:
        step["run_when"] = run_when
    return step


def _assertion_entry(node: dict[str, Any], variables: dict[str, Any]) -> dict[str, Any]:
    assertion = node.get("assertion")
    if not isinstance(assertion, dict) or not assertion.get("type"):
        raise FlowCompileError(f"断言节点 {node.get('id')} 缺少 assertion.type")
    entry = substitute(copy.deepcopy(assertion), variables)
    entry["id"] = str(node.get("id"))
    entry.setdefault("required", True)
    if node.get("description"):
        entry.setdefault("description", str(node.get("description")))
    return entry


def _loop_iterations(node: dict[str, Any]) -> list[int]:
    try:
        count = int(node.get("max_iterations") or 1)
    except (TypeError, ValueError) as exc:
        raise FlowCompileError(f"循环节点 {node.get('id')} 的 max_iterations 非法") from exc
    if not 1 <= count <= 50:
        raise FlowCompileError(f"循环节点 {node.get('id')} 的 max_iterations 必须在 1..50")
    return list(range(1, count + 1))


def compile_flow(
    flow: dict[str, Any],
    variables: dict[str, Any] | None = None,
    *,
    run_when_enabled: bool | None = None,
) -> dict[str, Any]:
    """把 flow-v1 编译为 structured-v1 步骤 + assertions。

    Args:
        flow: flow-v1 IR（不必含 compiled）。
        variables: 编译期可确定值（caller/callee/parameters），用于解析 ``${var}``。
        run_when_enabled: 是否允许运行期守卫节点；None 时读 ``IPPBX_FLOW_RUN_WHEN``。

    Raises:
        FlowCompileError: 动作非法、结构不合法、运行期节点在开关关闭时入图。
    """
    if run_when_enabled is None:
        from app.config import get_settings
        run_when_enabled = bool(getattr(get_settings(), "flow_run_when", False))

    flow_digest = ir_digest(flow)
    cache_key = (
        flow_digest,
        json.dumps(variables or {}, ensure_ascii=False, sort_keys=True, default=str),
        bool(run_when_enabled),
    )
    cached = _COMPILE_CACHE.get(cache_key)
    if cached is not None:
        _COMPILE_CACHE.move_to_end(cache_key)
        result = copy.deepcopy(cached)
        result["compiled_at"] = datetime.now(timezone.utc).isoformat()
        return result

    nodes = node_map(flow)
    ordered = ordered_nodes(flow)
    graph = adjacency(flow)
    guards = _guard_maps(flow, ordered=ordered, graph=graph)
    variables = variables or {}

    steps: list[dict[str, Any]] = []
    step_map: dict[str, str] = {}
    assertions: list[dict[str, Any]] = []
    required: list[str] = []
    optional: list[str] = []
    body_ids = loop_body_ids(flow)

    def _has_runtime_guard(guard: dict[str, list[str]]) -> bool:
        return bool(guard.get("run_when"))

    for node in ordered:
        node_id = str(node.get("id"))
        node_type = node.get("type")
        guard = guards.get(node_id, {})

        if node_type == "action":
            if _has_runtime_guard(guard) and not run_when_enabled:
                raise FlowCompileError(
                    f"节点 {node_id} 依赖运行期条件守卫（run_when），"
                    "需开启 IPPBX_FLOW_RUN_WHEN 后才能编译/激活"
                )
            if node_id in body_ids:
                continue  # 循环体由 loop 节点展开，避免重复编译
            step = _action_step(node, guard, variables)
            steps.append(step)
            step_map[step["name"]] = node_id
        elif node_type == "assertion":
            entry = _assertion_entry(node, variables)
            assertions.append(entry)
            # required/optional 都要写进 evidence：只写 required 会让 optional 断言被
            # AssertionEngine 判为 not_declared → skipped，与 case-spec 证据口径不一致。
            if entry.get("required"):
                required.append(entry["id"])
            else:
                optional.append(entry["id"])
        elif node_type == "condition":
            if (node.get("scope") or "static") == "runtime" and not run_when_enabled:
                raise FlowCompileError(
                    f"条件节点 {node_id} 为运行期条件（scope=runtime），"
                    "需开启 IPPBX_FLOW_RUN_WHEN 后才能编译/激活"
                )
        elif node_type == "loop":
            if not run_when_enabled:
                raise FlowCompileError(
                    f"循环节点 {node_id} 属 P1.3（run_when），需开启 IPPBX_FLOW_RUN_WHEN"
                )
            body = [str(item) for item in node.get("body") or []]
            if not body:
                raise FlowCompileError(f"循环节点 {node_id} 缺少 body 节点列表")
            missing = [item for item in body if item not in nodes]
            if missing:
                raise FlowCompileError(f"循环节点 {node_id} 的 body 引用了不存在的节点 {missing}")
            for iteration in _loop_iterations(node):
                for body_id in body:
                    body_node = nodes[body_id]
                    if body_node.get("type") != "action":
                        raise FlowCompileError(
                            f"循环体节点 {body_id} 必须是 action（P1.3 限制）"
                        )
                    body_guard = guards.get(body_id, {})
                    step = _action_step(
                        body_node,
                        body_guard,
                        variables,
                        name_suffix=f"_iter{iteration}",
                    )
                    steps.append(step)
                    step_map[step["name"]] = body_id
        # start/end/note/unmapped 不产生执行步骤

    compiled = {
        "format": STEPS_FORMAT,
        "compiled_at": datetime.now(timezone.utc).isoformat(),
        "ir_digest": flow_digest,
        "steps": steps,
        "step_map": step_map,
        "assertions": assertions,
        "evidence": {"required": required, "optional": optional},
    }
    compiled["digest"] = sha256_digest({
        "steps": steps,
        "step_map": step_map,
        "assertions": assertions,
        "evidence": compiled["evidence"],
    })
    _COMPILE_CACHE[cache_key] = compiled
    if len(_COMPILE_CACHE) > _COMPILE_CACHE_MAX:
        _COMPILE_CACHE.popitem(last=False)
    return compiled


def with_compiled(
    flow: dict[str, Any],
    variables: dict[str, Any] | None = None,
    *,
    run_when_enabled: bool | None = None,
) -> dict[str, Any]:
    """返回带最新 ``compiled`` 快照的 IR 副本（不改动入参）。"""
    result = copy.deepcopy(flow)
    result["format"] = FLOW_FORMAT
    result["compiled"] = compile_flow(
        result, variables, run_when_enabled=run_when_enabled
    )
    return result
