"""flow-v1：图/列表/NL 三视图的单一事实源（IR）与编译/校验/同步。

模块边界：
- ``model``     常量、节点工具、摘要、图遍历；
- ``sentences`` 规范句式（IR ↔ NL 单句）；
- ``nl_sync``   文本增量同步（逐句 diff，可见可撤销）；
- ``compile``   IR → structured-v1 + assertions；
- ``validate``  C1~C12 一致性门禁；
- ``rules``     经验规则（auto/suggest/manual）；
- ``importer``  存量 structured/文本 → flow。

设计：``docs/design/flowchart-steps-design.md`` v2。
"""

from app.services.flow_graph.compile import compile_flow, substitute, with_compiled
from app.services.flow_graph.importer import (
    flow_from_case,
    flow_from_structured,
    flow_from_text,
)
from app.services.flow_graph.model import (
    ASSERTION_TYPES,
    FLOW_ACTIONS,
    FLOW_FORMAT,
    FLOW_VERSION,
    FlowCompileError,
    FlowError,
    FlowStructureError,
    FlowValidationError,
    ir_digest,
    is_flow,
    text_digest,
)
from app.services.flow_graph.nl_sync import parse_text, split_sentences, sync_text
from app.services.flow_graph.rules import apply_auto_rules, apply_suggestion, evaluate_rules
from app.services.flow_graph.sentences import (
    ACTION_LABELS,
    node_sentence,
    parse_sentence,
    render_text,
)
from app.services.flow_graph.validate import blocking_issues, issues_payload, validate_flow

__all__ = [
    "ASSERTION_TYPES",
    "ACTION_LABELS",
    "FLOW_ACTIONS",
    "FLOW_FORMAT",
    "FLOW_VERSION",
    "FlowCompileError",
    "FlowError",
    "FlowStructureError",
    "FlowValidationError",
    "apply_auto_rules",
    "apply_suggestion",
    "blocking_issues",
    "compile_flow",
    "evaluate_rules",
    "flow_from_case",
    "flow_from_structured",
    "flow_from_text",
    "ir_digest",
    "is_flow",
    "issues_payload",
    "node_sentence",
    "parse_sentence",
    "parse_text",
    "render_text",
    "split_sentences",
    "substitute",
    "sync_text",
    "text_digest",
    "validate_flow",
    "with_compiled",
]
