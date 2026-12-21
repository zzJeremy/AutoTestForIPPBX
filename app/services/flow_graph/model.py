"""flow-v1 IR 模型：常量、节点构造、摘要与图遍历工具。

设计：``docs/design/flowchart-steps-design.md``（v2）§3、§7.1。

约定
----
- IR 是唯一事实源（SSOT），存储在 ``test_cases.steps`` JSON 列，不新增数据库列；
- 节点 ``position`` 只是视图状态，不参与摘要（``ir_digest`` / ``text_digest``）；
- ``compiled`` / ``history`` / ``review_log`` 属于派生或审计数据，不参与摘要；
- 摘要分两种：
  * ``ir_digest``：覆盖 nodes（不含 position/source/auto_fill）/ edges / assertions
    + snapshot 之外的顶层结构，用于 C2「快照与当前 IR 一致」；
  * ``text_digest``：只覆盖 NL 文本可表达的部分（拓扑序、类型、动作、可文本化参数、
    句子），用于 C12「NL 往返幂等」。
"""

from __future__ import annotations

import hashlib
import heapq
import json
import re
from typing import Any

from app.engine.actions import FLOW_ACTION_NAMES

FLOW_FORMAT = "flow-v1"
FLOW_VERSION = 2

# P1 允许的节点类型；loop 属 P1.3（受 IPPBX_FLOW_RUN_WHEN 开关约束）。
NODE_TYPES: frozenset[str] = frozenset({
    "start", "end", "action", "condition", "assertion", "loop", "note", "unmapped",
})

# 需要在 NL 文本中占一行的节点类型（start/end/note 不占行）。
TEXT_NODE_TYPES: frozenset[str] = frozenset({
    "action", "condition", "assertion", "loop", "unmapped",
})

# 可执行节点（必须有 description，C5）。
EXECUTABLE_NODE_TYPES: frozenset[str] = frozenset({"action", "condition", "assertion", "loop"})

# 容量/压测动作 P1 禁止入图（走 case-spec 的 capacity 模板）。
FORBIDDEN_ACTIONS: frozenset[str] = frozenset({"capacity", "sipp"})

# 图中的动作白名单：与 actions 注册表的 flow_visible 同源（已排除 capacity/sipp）。
FLOW_ACTIONS: frozenset[str] = FLOW_ACTION_NAMES

# assertion 节点支持的判据类型（与 AssertionEngine._SUPPORTED_TYPES 对齐；
# 不在该集合内的类型执行期只会判 inconclusive，保存时即拦截）。
ASSERTION_TYPES: frozenset[str] = frozenset({
    "sip_signal", "cdr", "rtp", "phone_status", "web", "ssh", "alarm", "device_config",
    "step_result",
})

_ID_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_VAR_REF_RE = re.compile(r"\$\{([A-Za-z_]\w*(?:\.\w+)*)\}")


class FlowError(ValueError):
    """flow-v1 结构/编译错误的基类。"""


class FlowStructureError(FlowError):
    """图结构非法（唯一 start、可达、无环等）。"""


class FlowCompileError(FlowError):
    """编译失败（含阻断性问题）。"""


class FlowValidationError(FlowError):
    """校验失败，携带结构化问题列表。"""

    def __init__(self, issues: list[dict[str, Any]]):
        self.issues = issues
        message = "; ".join(str(item.get("message") or item) for item in issues)
        super().__init__(f"flow-v1 校验失败: {message}")


# ---------------------------------------------------------------------------
# 基础判定
# ---------------------------------------------------------------------------

def is_flow(value: Any) -> bool:
    """是否为 flow-v1 IR。"""
    return isinstance(value, dict) and value.get("format") == FLOW_FORMAT


def flow_nodes(flow: dict[str, Any]) -> list[dict[str, Any]]:
    nodes = flow.get("nodes") if isinstance(flow, dict) else None
    return [n for n in nodes if isinstance(n, dict)] if isinstance(nodes, list) else []


def flow_edges(flow: dict[str, Any]) -> list[dict[str, Any]]:
    edges = flow.get("edges") if isinstance(flow, dict) else None
    return [e for e in edges if isinstance(e, dict)] if isinstance(edges, list) else []


def node_map(flow: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """id → node；重复 id 时后出现的覆盖（C11 会拦截重复）。"""
    return {
        str(node.get("id")): node
        for node in flow_nodes(flow)
        if node.get("id") not in (None, "")
    }


def outgoing_edges(flow: dict[str, Any], node_id: str, handle: str | None = None) -> list[dict[str, Any]]:
    """按声明顺序返回某节点的出边；handle 非空时只取该端口。"""
    result: list[dict[str, Any]] = []
    for edge in flow_edges(flow):
        if str(edge.get("source") or "") != node_id:
            continue
        if handle is not None and str(edge.get("sourceHandle") or "") != handle:
            continue
        result.append(edge)
    return result


def outgoing_targets(flow: dict[str, Any], node_id: str, handle: str | None = None) -> list[str]:
    return [str(edge.get("target")) for edge in outgoing_edges(flow, node_id, handle)]


def start_nodes(flow: dict[str, Any]) -> list[dict[str, Any]]:
    return [node for node in flow_nodes(flow) if node.get("type") == "start"]


def end_nodes(flow: dict[str, Any]) -> list[dict[str, Any]]:
    return [node for node in flow_nodes(flow) if node.get("type") == "end"]


# ---------------------------------------------------------------------------
# 图遍历
# ---------------------------------------------------------------------------

def _declaration_index(flow: dict[str, Any]) -> dict[str, int]:
    return {str(node.get("id")): i for i, node in enumerate(flow_nodes(flow)) if node.get("id")}


def adjacency(flow: dict[str, Any]) -> dict[str, list[str]]:
    """source → [target] 邻接表（忽略 sourceHandle，重复边只保留一次）。"""
    result: dict[str, list[str]] = {}
    seen: set[tuple[str, str]] = set()
    for edge in flow_edges(flow):
        source = str(edge.get("source") or "")
        target = str(edge.get("target") or "")
        if (source, target) in seen:
            continue
        seen.add((source, target))
        result.setdefault(source, []).append(target)
    return result


def reachable_from(
    flow: dict[str, Any], node_id: str, *, _adjacency: dict[str, list[str]] | None = None
) -> set[str]:
    """从 node_id 出发可达的节点集合（含自身），忽略 sourceHandle。"""
    graph = _adjacency if _adjacency is not None else adjacency(flow)
    seen: set[str] = set()
    stack = [node_id]
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        stack.extend(graph.get(current, []))
    return seen


def _topological(nodes: dict[str, dict[str, Any]], flow: dict[str, Any]) -> list[str]:
    """Kahn 拓扑排序；同层按声明顺序稳定排序（heap 取代每轮排序的 O(n²)）。"""
    index = _declaration_index(flow)
    indegree = {node_id: 0 for node_id in nodes}
    # 只保留两端都存在的边（与旧实现一致）：悬空边不能制造“假环”。
    graph: dict[str, list[str]] = {}
    for source, targets in adjacency(flow).items():
        if source not in indegree:
            continue
        kept = [target for target in targets if target in indegree]
        if kept:
            graph[source] = kept
            for target in kept:
                indegree[target] += 1
    ready = [(index.get(node_id, 0), node_id) for node_id, deg in indegree.items() if deg == 0]
    heapq.heapify(ready)
    order: list[str] = []
    while ready:
        _, current = heapq.heappop(ready)
        order.append(current)
        for target in graph.get(current, []):
            indegree[target] -= 1
            if indegree[target] == 0:
                heapq.heappush(ready, (index.get(target, 0), target))
    if len(order) != len(nodes):
        remaining = sorted(set(nodes) - set(order), key=lambda node_id: index.get(node_id, 0))
        raise FlowStructureError(f"图中存在环或被环阻断的节点，P1 不支持有环流程: {remaining}")
    return order


def topological_order(flow: dict[str, Any]) -> list[str]:
    """Kahn 拓扑排序；存在环时抛 FlowStructureError。"""
    return _topological(node_map(flow), flow)


def ordered_nodes(flow: dict[str, Any]) -> list[dict[str, Any]]:
    nodes = node_map(flow)
    return [nodes[node_id] for node_id in _topological(nodes, flow)]


def text_nodes(flow: dict[str, Any]) -> list[dict[str, Any]]:
    """按拓扑序返回在 NL 文本中占行的节点（loop 体节点由 loop 节点承载）。"""
    loop_body = loop_body_ids(flow)
    return [
        node for node in ordered_nodes(flow)
        if node.get("type") in TEXT_NODE_TYPES and str(node.get("id")) not in loop_body
    ]


def loop_body_ids(flow: dict[str, Any]) -> set[str]:
    body: set[str] = set()
    for node in flow_nodes(flow):
        if node.get("type") != "loop":
            continue
        for node_id in node.get("body") or []:
            body.add(str(node_id))
    return body


# ---------------------------------------------------------------------------
# 摘要（digest）
# ---------------------------------------------------------------------------

def _canonical_dump(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_digest(payload: Any) -> str:
    return "sha256:" + hashlib.sha256(_canonical_dump(payload).encode("utf-8")).hexdigest()


# 不参与 ir_digest 的节点字段：视图状态、自动补全标注、评审注释。
_NODE_DIGEST_EXCLUDE = frozenset({
    "position", "source", "auto_fill", "selected", "collapsed", "width", "height",
})

_TEXT_PARAM_KEYS: dict[str, tuple[str, ...]] = {
    "register": ("extension",),
    "call": ("callee", "from_ua"),
    "answer": ("ua_id",),
    "hangup": ("ua_id",),
    "dtmf": ("digits",),
    "wait": ("duration",),
    "off_hook": ("from_ua",),
    "transfer": ("target",),
    "forward": ("target",),
    "cancel_forward": ("target",),
    "expect_busy": ("expected_status",),
    "expect_timeout": ("timeout",),
    "expect_4xx": ("expected_status",),
    "expect_status": ("expected_status",),
    "feature_code": ("feature_code",),
    "ssh": ("command",),
    "web_sub": ("sub_action", "page_name", "method"),
    "hold": ("ua_id",),
    "unhold": ("ua_id",),
    "verify": (),
    "analog_case": ("scenario", "port"),
}


def _node_for_digest(node: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in node.items() if key not in _NODE_DIGEST_EXCLUDE}


def source_marks(flow: dict[str, Any]) -> tuple[str, ...]:
    """source/auto_fill 不参与 ir_digest，但会影响 C12 级别与规则命中；缓存键需单列。"""
    return tuple(
        f"{node.get('id')}|{json.dumps(node.get('source'), sort_keys=True, default=str)}"
        f"|{json.dumps(node.get('auto_fill'), sort_keys=True, default=str)}"
        for node in flow_nodes(flow)
    )


def ir_digest(flow: dict[str, Any]) -> str:
    """IR 结构摘要（C2）：nodes 去视图字段 + edges + assertions + ignored_sentences。"""
    payload = {
        "format": FLOW_FORMAT,
        "version": flow.get("version") or FLOW_VERSION,
        "nodes": [_node_for_digest(node) for node in flow_nodes(flow)],
        "edges": [
            {
                "source": edge.get("source"),
                "target": edge.get("target"),
                "sourceHandle": edge.get("sourceHandle") or "",
                "label": edge.get("label") or "",
            }
            for edge in flow_edges(flow)
        ],
        "ignored_sentences": [
            {
                "text": str(item.get("text") or "").strip(),
                "reason": str(item.get("reason") or ""),
            }
            for item in (flow.get("ignored_sentences") or [])
            if isinstance(item, dict)
        ],
    }
    return sha256_digest(payload)


def text_projection(flow: dict[str, Any]) -> list[dict[str, Any]]:
    """NL 文本可表达的结构投影（C12 用）。

    - 顺序 = 拓扑序中的文本节点；
    - action 节点取动作 + 可文本化参数（如 duration/callee）；
    - assertion 节点取类型/required/描述；
    - condition / loop / unmapped 取描述与关键字段。
    """
    projection: list[dict[str, Any]] = []
    for node in text_nodes(flow):
        node_type = node.get("type")
        item: dict[str, Any] = {
            "id": node.get("id"),
            "type": node_type,
            "description": str(node.get("description") or node.get("text") or "").strip(),
        }
        if node_type == "action":
            action = str(node.get("action") or "")
            params = node.get("params") or {}
            keys = _TEXT_PARAM_KEYS.get(action, ())
            item.update({
                "action": action,
                "params": {key: str(params.get(key)) for key in keys if params.get(key) not in (None, "")},
            })
            for key in ("times", "interval"):
                if node.get(key) not in (None, "", 1):
                    item[key] = node.get(key)
        elif node_type == "assertion":
            assertion = node.get("assertion") or {}
            item.update({
                "assertion_type": assertion.get("type"),
                "required": bool(assertion.get("required")),
            })
        elif node_type == "condition":
            item.update({
                "expr": str(node.get("expr") or "").strip(),
                "scope": node.get("scope") or "static",
            })
        elif node_type == "loop":
            item.update({"max_iterations": node.get("max_iterations")})
        projection.append(item)
    return projection


def text_digest(flow: dict[str, Any]) -> str:
    """NL 投影摘要（C12）：只覆盖文本能表达的部分。"""
    return sha256_digest(text_projection(flow))


# ---------------------------------------------------------------------------
# 构造工具
# ---------------------------------------------------------------------------

def slug_node_id(action: str, index: int) -> str:
    """按动作 + 序号生成稳定 id（解析新建节点用）。"""
    base = re.sub(r"[^A-Za-z0-9_]", "_", str(action or "node")).strip("_") or "node"
    return f"{base}_{index}"


def make_position(index: int, *, x: int = 120, gap: int = 180) -> dict[str, int]:
    """默认横向布局：index 越大越靠右（position 只是视图状态，不参与摘要）。"""
    return {"x": x + index * gap, "y": 120}


def chain_edges(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """线性链的边（source→target 顺序连接），供导入/派生/同步复用。"""
    return [
        {"id": f"e{i}", "source": nodes[i].get("id"), "target": nodes[i + 1].get("id")}
        for i in range(len(nodes) - 1)
    ]


def linear_flow(
    nodes: list[dict[str, Any]],
    *,
    snapshot: dict[str, Any] | None = None,
    ignored_sentences: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """由线性节点链构造 flow-v1（start/end 已包含在 nodes 中）。"""
    return {
        "format": FLOW_FORMAT,
        "version": FLOW_VERSION,
        "snapshot": snapshot or {},
        "ignored_sentences": list(ignored_sentences or []),
        "nodes": nodes,
        "edges": chain_edges(nodes),
        "review_log": [],
    }


def normalize_flow(flow: dict[str, Any]) -> dict[str, Any]:
    """补齐顶层字段并规范化文本（不改动节点语义）。"""
    normalized = dict(flow)
    normalized["format"] = FLOW_FORMAT
    normalized.setdefault("version", FLOW_VERSION)
    if not isinstance(normalized.get("nodes"), list):
        normalized["nodes"] = []
    if not isinstance(normalized.get("edges"), list):
        normalized["edges"] = []
    if not isinstance(normalized.get("ignored_sentences"), list):
        normalized["ignored_sentences"] = []
    if not isinstance(normalized.get("snapshot"), dict):
        normalized["snapshot"] = {}
    if not isinstance(normalized.get("review_log"), list):
        normalized["review_log"] = []
    return normalized


def referenced_variables(flow: dict[str, Any]) -> set[str]:
    """IR 中所有 ${var} 引用（C11 检查是否被 capture 定义）。"""
    text = _canonical_dump({
        "nodes": [_node_for_digest(node) for node in flow_nodes(flow)],
        "edges": flow_edges(flow),
    })
    return {match.group(1) for match in _VAR_REF_RE.finditer(text)}


def captured_variables(flow: dict[str, Any]) -> set[str]:
    """所有步骤 capture 定义的变量名。"""
    names: set[str] = set()
    for node in flow_nodes(flow):
        capture = node.get("capture")
        if isinstance(capture, dict):
            names.update(str(key) for key in capture)
    return names
