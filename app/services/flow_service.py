"""flow-v1 用例的服务端编排：读取、编译落库、同步、评审、回滚。

信任边界：所有写操作都在服务端重编译并重算 ``test_steps``（导入的快照不可信），
``test_steps`` 在 flow 模式下恒等于渲染文本（C3）。

设计：``docs/design/flowchart-steps-design.md`` §4、§7。
"""

from __future__ import annotations

import copy
from datetime import date, datetime, timezone
from typing import Any

from app.models.test_case import CaseStatus
from app.services.case_spec_service import (
    CASE_SPEC_FORMAT,
    assertions_to_verify_method,
    resolve_slot_variables,
)
from app.services.flow_graph import (
    FLOW_FORMAT,
    compile_flow,
    flow_from_case,
    ir_digest,
    is_flow,
    issues_payload,
    render_text,
    sync_text,
    validate_flow,
)
from app.services.flow_graph.assertions import merge_assertions_into_flow, skipped_methods
from app.services.flow_graph.model import normalize_flow
from app.services.flow_graph.rules import apply_auto_rules, apply_suggestion, evaluate_rules
from app.services.verify_methods import split_verify_methods

HISTORY_LIMIT = 10


class FlowStateError(ValueError):
    """用例不是 flow-v1，或当前状态不允许该操作。"""


class FlowConflictError(ValueError):
    """乐观锁冲突（base_digest 与当前 IR 不一致）。"""


def read_flow(case: Any) -> dict[str, Any] | None:
    steps = getattr(case, "steps", None)
    return steps if is_flow(steps) else None


def _case_variables(case: Any) -> dict[str, Any]:
    parameters = getattr(case, "parameters", None) or {}
    variables: dict[str, Any] = {
        "caller": getattr(case, "caller_number", None),
        "callee": getattr(case, "callee_number", None),
    }
    if isinstance(parameters, dict):
        variables.update(parameters)
    return variables


def skeleton_flow(case: Any) -> dict[str, Any]:
    """没有流程图时返回 start→end 骨架（GET 不落库）。"""
    return {
        "format": FLOW_FORMAT,
        "version": 2,
        "snapshot": {"imported_from": "skeleton", "text": str(getattr(case, "test_steps", "") or "")},
        "ignored_sentences": [],
        "nodes": [
            {"id": "start", "type": "start", "position": {"x": 80, "y": 0}},
            {"id": "end", "type": "end", "position": {"x": 80, "y": 140}},
        ],
        "edges": [{"id": "e1", "source": "start", "target": "end"}],
        "review_log": [],
    }


def flow_from_case_spec(case: Any, spec: dict[str, Any]) -> dict[str, Any]:
    """case-spec-v2 → 只读派生图（节点 = compiled.steps，断言 = spec.assertions）。

    设计 §7.4：图是 case-spec 的编辑/评审视图，但**结构不可改**（改结构要派生为
    flow-v1），槽位改动仍走 ``/spec`` 接口。因此这里只派生、不回写。
    """
    from app.services.flow_graph.sentences import ACTION_LABELS, next_node_id

    compiled = spec.get("compiled") or {}
    steps = [step for step in compiled.get("steps") or [] if isinstance(step, dict)]
    nodes: list[dict[str, Any]] = [
        {"id": "start", "type": "start", "position": {"x": 80, "y": 0}}
    ]
    existing = {"start", "end"}
    for index, step in enumerate(steps, start=1):
        raw_name = str(step.get("name") or "")
        node_id = raw_name if raw_name and raw_name not in existing else next_node_id(
            str(step.get("action") or "step"), existing
        )
        existing.add(node_id)
        action = str(step.get("action") or "")
        nodes.append({
            "id": node_id,
            "type": "action",
            "action": action,
            "params": dict(step.get("params") or {}),
            "description": str(step.get("description") or ACTION_LABELS.get(action, action)),
            "source": {"origin": "case-spec", "confidence": 1.0},
            "position": {"x": 80, "y": index * 140},
        })
    assertions = []
    resolved_items = resolve_slot_variables(spec.get("assertions") or [], spec.get("slots") or {})
    for item in resolved_items:
        if not isinstance(item, dict):
            continue
        assertion_id = str(item.get("id") or "")
        node_id = assertion_id if assertion_id and assertion_id not in existing else next_node_id(
            "assertion", existing
        )
        existing.add(node_id)
        nodes.append({
            "id": node_id,
            "type": "assertion",
            "assertion": dict(item),
            "description": str(item.get("description") or f"断言：{item.get('type')}"),
            "source": {"origin": "case-spec", "confidence": 1.0},
            "position": {"x": 80, "y": len(nodes) * 140},
        })
        assertions.append({**item, "id": node_id})
    nodes.append({"id": "end", "type": "end", "position": {"x": 80, "y": (len(nodes) + 1) * 140}})
    chain = [node["id"] for node in nodes]
    flow: dict[str, Any] = {
        "format": FLOW_FORMAT,
        "version": 2,
        "read_only": True,
        "snapshot": {"imported_from": "case-spec-v2", "scenario_id": spec.get("scenario_id")},
        "ignored_sentences": [],
        "nodes": nodes,
        "edges": [
            {"id": f"e{i}", "source": chain[i], "target": chain[i + 1]}
            for i in range(len(chain) - 1)
        ],
        "review_log": [],
        "compiled": {
            "format": "structured-v1",
            "steps": steps,
            "step_map": {str(step.get("name") or ""): str(step.get("name") or "") for step in steps},
            "assertions": assertions,
            "evidence": spec.get("evidence") or {},
        },
    }
    flow["compiled"]["ir_digest"] = ir_digest(flow)
    return flow


def ensure_flow(case: Any) -> tuple[dict[str, Any], bool]:
    """读取用例的 flow；没有则按存量内容导入（不落库）。返回 (flow, created)。

    case-spec-v2 返回**只读派生图**（改槽位走 /spec，结构改动需派生 flow-v1）。
    """
    current = read_flow(case)
    if current is not None:
        return current, False
    steps = getattr(case, "steps", None)
    if isinstance(steps, dict) and steps.get("format") == "case-spec-v2":
        return flow_from_case_spec(case, steps), True
    imported = flow_from_case(case)
    if imported is None:
        return skeleton_flow(case), True
    return normalize_flow(imported), True


def flow_payload(case: Any, flow: dict[str, Any], *, text: str | None = None) -> dict[str, Any]:
    """API 统一响应体：flow + 渲染文本 + 问题分组 + 规则 + 统计。"""
    from app.services.flow_graph.model import flow_nodes

    rendered = text if text is not None else render_text(flow, case=case)
    if flow.get("read_only"):
        # 只读派生图（case-spec）：不跑 C1-C12（文本/快照由 spec 自身管理），
        # 返回一条提示说明编辑入口，避免前端误判为可保存。
        issues = [{
            "rule": "read_only",
            "level": "suggest",
            "message": "该用例来自 case-spec-v2：图只读，改槽位请用场景参数面板；结构改动请派生为 flow-v1",
            "node_id": None,
            "fix": None,
        }]
    else:
        issues = validate_flow(
            flow,
            case=case,
            test_steps=rendered,
            check_compiled=bool(flow.get("compiled")),
            rendered=rendered,
        )
    nodes = flow_nodes(flow)
    return {
        "flow": flow,
        "text": rendered,
        "issues": issues_payload(issues),
        "rules": evaluate_rules(flow, case),
        "stats": {
            "nodes": len(nodes),
            "actions": sum(1 for node in nodes if node.get("type") == "action"),
            "assertions": sum(1 for node in nodes if node.get("type") == "assertion"),
            "conditions": sum(1 for node in nodes if node.get("type") == "condition"),
            "unmapped": sum(1 for node in nodes if node.get("type") == "unmapped"),
        },
        "read_only": bool(flow.get("read_only")),
        "spec_review_status": getattr(case, "spec_review_status", None),
        "status": getattr(getattr(case, "status", None), "value", getattr(case, "status", None)),
        "case_id": getattr(case, "case_id", None),
    }


def _push_history(target: dict[str, Any], previous: dict[str, Any], text: str) -> None:
    """保存点：把上一版 IR（去 compiled/history）压入新 flow 的历史，最多 10 条。"""
    history = list(previous.get("history") or [])
    snapshot = {
        key: copy.deepcopy(value)
        for key, value in previous.items()
        if key not in {"compiled", "history"}
    }
    history.append({
        "at": datetime.now(timezone.utc).isoformat(),
        "text": text,
        "flow": snapshot,
    })
    target["history"] = history[-HISTORY_LIMIT:]


def prepare_flow(
    case: Any,
    incoming: dict[str, Any],
    *,
    apply_auto: bool = True,
    run_when_enabled: bool | None = None,
) -> dict[str, Any]:
    """规范化 + 自动补全 + 服务端重编译（不落库）。"""
    if not is_flow(incoming):
        raise FlowStateError("请求体不是 flow-v1（format 必须为 'flow-v1'）")
    flow = normalize_flow(copy.deepcopy(incoming))
    # compiled 一律由服务端重算，导入/前端传来的快照不可信
    flow.pop("compiled", None)
    if apply_auto:
        flow, _applied = apply_auto_rules(flow, case)
    variables = _case_variables(case)
    flow["compiled"] = compile_flow(flow, variables, run_when_enabled=run_when_enabled)
    return flow


def _merge_verify_methods(case: Any, compiled_assertions: list[Any]) -> str:
    """编译断言 → 验证方式；保留断言引擎不支持的既有方式（PBX日志/模拟线路）。

    `_commit_flow` 原先直接用 ``assertions_to_verify_method`` 覆盖，
    导致没有对应断言类型的验证方式（PBX日志、模拟线路）在每次保存/补断言后
    被静默丢弃。这里把"无法映射为断言"的原方法按原顺序追加回去。
    """
    mapped = split_verify_methods(
        assertions_to_verify_method({"assertions": compiled_assertions})
    )
    original = split_verify_methods(getattr(case, "verify_method", None))
    # 断言节点被删/尚未补齐时保留原有验证方式：否则 verify_method 被清空后
    # 「补断言」失去依据，只能手工重建断言，流程会卡在 C8 阻断无法激活。
    for method in original:
        if method not in mapped:
            mapped.append(method)
    return ",".join(mapped)


def _commit_flow(case: Any, flow: dict[str, Any], current: dict[str, Any] | None = None) -> dict[str, Any]:
    """把已编译的 flow 写入用例：渲染文本 + 保存点 + 评审状态（草稿）。"""
    current = current or {}
    text = render_text(flow, case=case)
    if current:
        _push_history(flow, current, str(getattr(case, "test_steps", "") or ""))

    flow["review_log"] = [*(current.get("review_log") or [])]

    case.steps = flow
    case.test_steps = text
    case.spec_review_status = "ai_draft"
    case.status = CaseStatus.REVIEW
    case.verify_method = _merge_verify_methods(case, flow["compiled"]["assertions"])
    case.update_date = date.today().isoformat()
    return flow


def save_flow(
    case: Any,
    incoming: dict[str, Any],
    *,
    base_digest: str | None = None,
    apply_auto: bool = True,
    run_when_enabled: bool | None = None,
) -> dict[str, Any]:
    """校验 + 编译 + 落库（草稿）。返回保存后的 flow。

    - 含阻断问题也允许保存草稿（编辑自由），但会重置为 ai_draft/评审中；
    - ``base_digest`` 提供时做乐观锁；
    - 已审批的流程被修改后同样回到 ai_draft，激活仍需重新评审。
    """
    steps_value = getattr(case, "steps", None)
    if isinstance(steps_value, dict) and steps_value.get("format") == CASE_SPEC_FORMAT:
        raise FlowStateError(
            "case-spec-v2 的图是只读派生视图：改槽位请用场景参数面板（/spec/apply），"
            "结构改动请先派生为 flow-v1"
        )
    current = read_flow(case) or {}
    if current.get("read_only"):
        raise FlowStateError(
            "case-spec-v2 的图是只读派生视图：改槽位请用场景参数面板（/spec/apply），"
            "结构改动请先派生为 flow-v1"
        )
    if base_digest and current.get("compiled", {}).get("ir_digest"):
        if base_digest not in {current.get("compiled", {}).get("ir_digest"), ir_digest(current)}:
            raise FlowConflictError("流程已被其他会话修改（base_digest 不一致），请刷新后重试")

    flow = prepare_flow(
        case, incoming, apply_auto=apply_auto, run_when_enabled=run_when_enabled
    )
    return _commit_flow(case, flow, current)


def _inherit_spec_evidence(flow: dict[str, Any], spec: dict[str, Any]) -> None:
    """把 case-spec 的 evidence.required/optional 口径带到断言节点（设计 §7.4）。

    模板的 ``assertions`` 条目通常不带 ``required`` 字段，级别只在 ``evidence`` 里；
    若直接编译，``_assertion_entry`` 会把全部断言默认成 required，导致 optional
    断言被升级（与 FUNC-038 同类）。这里以 evidence 为权威：
    - 列入 required → required=True；
    - 未列入 required（含 optional 与未声明）→ required=False；
    - spec 没有 evidence 时才沿用断言自身的 required（缺省 True）。
    """
    evidence = spec.get("evidence") if isinstance(spec.get("evidence"), dict) else {}
    required_ids = {str(item) for item in evidence.get("required") or []}
    optional_ids = {str(item) for item in evidence.get("optional") or []}
    declared = bool(required_ids or optional_ids)
    for node in flow.get("nodes") or []:
        if not isinstance(node, dict) or node.get("type") != "assertion":
            continue
        assertion = node.get("assertion")
        if not isinstance(assertion, dict):
            continue
        if declared:
            assertion["required"] = str(assertion.get("id") or "") in required_ids
        else:
            assertion.setdefault("required", True)
        node["assertion"] = assertion


def derive_flow_from_spec(case: Any) -> dict[str, Any]:
    """case-spec-v2 → 可编辑 flow-v1（设计 §7.4「从模板派生」）。

    - 节点来自编译快照 ``compiled.steps``，断言节点继承 ``spec.assertions``；
    - ``evidence.required/optional`` 口径原样保留（optional 不被升级为 required）；
    - ``derived_from`` 记录来源模板/版本/摘要，``scenario_id`` 列保留作溯源；
    - 派生后进入 ``ai_draft`` / 评审中，激活仍需人工审批。
    """
    steps_value = getattr(case, "steps", None)
    if is_flow(steps_value):
        raise FlowStateError("当前用例已经是 flow-v1，无需再从场景模板派生")
    if not isinstance(steps_value, dict) or steps_value.get("format") != CASE_SPEC_FORMAT:
        raise FlowStateError("当前用例不是 case-spec-v2，无法派生为 flow-v1")
    if str(steps_value.get("category") or "") == "capacity":
        raise FlowStateError(
            "容量/压测场景（category=capacity）不能派生为 flow-v1："
            "P1 图不承载 capacity/sipp 动作"
        )

    spec = steps_value
    flow = flow_from_case_spec(case, spec)
    flow.pop("read_only", None)
    _inherit_spec_evidence(flow, spec)
    derived_at = datetime.now(timezone.utc).isoformat()
    lineage = {
        "format": CASE_SPEC_FORMAT,
        "scenario_id": spec.get("scenario_id"),
        "scenario_version": spec.get("scenario_version"),
        "template_digest": (spec.get("compiled") or {}).get("template_digest"),
        "derived_at": derived_at,
    }
    flow["snapshot"] = {
        "imported_from": "case-spec-v2",
        "scenario_id": spec.get("scenario_id"),
        "scenario_version": spec.get("scenario_version"),
        "template_digest": lineage["template_digest"],
        "derived_at": derived_at,
    }
    flow["derived_from"] = lineage
    # 派生不是“保存既有流程”，不应用 auto 规则，保持模板编译结果逐节点一致。
    prepared = prepare_flow(case, flow, apply_auto=False)
    return _commit_flow(case, prepared)


def derive_assertions(case: Any, *, apply: bool = True) -> dict[str, Any]:
    """从 ``verify_method`` 自动补断言节点（不自动审批）。

    - 只对已有 flow-v1 的用例生效；无 ``verify_method``/无可补类型时抛
      :class:`FlowStateError`；
    - ``apply=False`` 纯预览：不写 ``case.steps``/``test_steps``/评审状态；
    - ``apply=True`` 走与保存一致的编译落库：``ai_draft`` + 评审中，仍需人工审批。
    """
    flow = read_flow(case)
    if flow is None:
        raise FlowStateError("当前用例没有 flow-v1 流程，无法自动补断言")
    verify_method = str(getattr(case, "verify_method", None) or "").strip()
    if not verify_method:
        raise FlowStateError("当前用例没有验证方式（verify_method），无法自动补断言")

    merged, added = merge_assertions_into_flow(copy.deepcopy(flow), case)
    if not added:
        skipped = skipped_methods(case)
        if skipped:
            detail = "；".join(f"{item['method']}：{item['reason']}" for item in skipped)
            raise FlowStateError(f"没有可自动生成的断言：{detail}")
        raise FlowStateError("当前流程已包含 verify_method 对应的全部断言，无需补充")

    prepared = prepare_flow(case, merged, apply_auto=False)
    text = render_text(prepared, case=case)
    issues = validate_flow(prepared, case=case, test_steps=text, rendered=text)
    if apply:
        _commit_flow(case, prepared, current=flow)
    return {
        "added": [str(node.get("id")) for node in added],
        "added_count": len(added),
        "added_nodes": added,
        "flow": prepared,
        "text": text,
        "issues": issues_payload(issues),
        "skipped": skipped_methods(case),
        "applied": bool(apply),
    }


def validate_only(case: Any, flow: dict[str, Any]) -> dict[str, Any]:
    """纯校验：不落库，但仍重编译以保证 C2/C12 有快照可比。"""
    prepared = prepare_flow(case, flow)
    text = render_text(prepared, case=case)
    issues = validate_flow(prepared, case=case, test_steps=text, rendered=text)
    return {"issues": issues_payload(issues), "flow": prepared, "text": text}


def preview_dry_run(case: Any, flow: dict[str, Any]) -> dict[str, Any]:
    """干跑：编译 + 逐步补参，不触设备。"""
    from app.engine.step_resolver import SelfCallBlockedError, StepResolutionError, StepResolver
    from app.models.test_case import TestCase

    prepared = prepare_flow(case, flow)
    template = TestCase(
        case_id=getattr(case, "case_id", None),
        name=getattr(case, "name", None),
        caller_number=getattr(case, "caller_number", None),
        callee_number=getattr(case, "callee_number", None),
        parameters=getattr(case, "parameters", None),
        test_steps=render_text(prepared, case=case),
        steps=prepared,
    )
    errors: list[str] = []
    try:
        steps, report = StepResolver().resolve_steps_reported(template, {})
    except (StepResolutionError, SelfCallBlockedError) as exc:
        steps, report = [], {"dropped": [], "skipped": [], "policy": "strict"}
        errors.append(str(exc))
    return {
        "steps": [
            {
                "name": step.get("name"),
                "description": step.get("description"),
                "action": step.get("action"),
                "params": step.get("params") or {},
            }
            for step in steps
        ],
        "warnings": report.get("dropped") or [],
        "errors": errors,
        "text": template.test_steps,
    }


def sync_text_only(case: Any, text: str, *, base_digest: str | None = None) -> dict[str, Any]:
    """NL 编辑 → 增量同步结果（不落库）。"""
    flow, _created = ensure_flow(case)
    if base_digest and flow.get("compiled", {}).get("ir_digest") != base_digest:
        raise FlowConflictError("流程已被其他会话修改（base_digest 不一致），请刷新后重试")
    result = sync_text(flow, text, case=case)
    flow_out = result["flow"]
    if not result["errors"]:
        flow_out["compiled"] = compile_flow(flow_out, _case_variables(case))
    rendered = render_text(flow_out, case=case) if not result["errors"] else render_text(flow, case=case)
    return {
        "flow": flow_out,
        "text": rendered,
        "items": result["items"],
        "summary": {
            "added": sum(1 for item in result["items"] if item["kind"] == "added"),
            "modified": sum(1 for item in result["items"] if item["kind"] == "modified"),
            "removed": sum(1 for item in result["items"] if item["kind"] == "removed"),
        },
        "errors": result["errors"],
    }


def apply_sync(case: Any, text: str, *, base_digest: str | None = None) -> dict[str, Any]:
    """确认应用 NL 同步结果（落库）。"""
    result = sync_text_only(case, text, base_digest=base_digest)
    if result["errors"]:
        return result
    flow = save_flow(case, result["flow"], apply_auto=False)
    result["flow"] = flow
    result["text"] = render_text(flow, case=case)
    result["issues"] = issues_payload(validate_flow(flow, case=case, test_steps=result["text"], rendered=result["text"]))
    return result


def apply_rule_suggestion(case: Any, flow: dict[str, Any], suggestion: dict[str, Any]) -> dict[str, Any]:
    updated = apply_suggestion(flow, suggestion, case=case)
    return prepare_flow(case, updated)


def revert_to(case: Any, index: int = 0) -> dict[str, Any]:
    """回滚到历史保存点（0 = 最近一次保存前）。"""
    current = read_flow(case)
    if current is None:
        raise FlowStateError("当前用例没有 flow-v1 流程")
    history = current.get("history") or []
    if not history:
        raise FlowStateError("没有可回滚的保存点")
    if not 0 <= index < len(history):
        raise FlowStateError(f"保存点索引越界：{index}（共 {len(history)} 个）")
    snapshot = copy.deepcopy(history[-1 - index].get("flow") or {})
    snapshot["history"] = history[:-1 - index] if index < len(history) else []
    return save_flow(case, snapshot, apply_auto=False)


def review_action(case: Any, action: str, *, note: str | None = None, by: str | None = None) -> dict[str, Any]:
    """提交/通过/驳回。通过必须无阻断问题（人工评审 + 机器门禁）。"""
    flow = read_flow(case)
    if flow is None:
        raise FlowStateError("当前用例没有 flow-v1 流程，不能评审")

    entry = {
        "action": action,
        "by": by or "reviewer",
        "at": datetime.now(timezone.utc).isoformat(),
        "version": int((flow.get("compiled") or {}).get("version") or 1),
        "note": note or "",
    }
    flow = copy.deepcopy(flow)
    flow.setdefault("review_log", []).append(entry)
    entry_flow = flow

    if action == "submit":
        entry_flow["review_status"] = "confirmed"
        case.steps = entry_flow
        case.spec_review_status = "confirmed"
        case.status = CaseStatus.REVIEW
    elif action == "reject":
        entry_flow["review_status"] = "invalid"
        case.steps = entry_flow
        case.spec_review_status = "invalid"
        case.status = CaseStatus.REVIEW
    elif action == "approve":
        text = str(getattr(case, "test_steps", "") or "")
        issues = validate_flow(entry_flow, case=case, test_steps=text)
        blocking = issues_payload(issues)["block"]
        if blocking:
            raise FlowStateError(
                "存在阻断项，不能激活：" + "；".join(str(item.get("message")) for item in blocking[:8])
            )
        entry_flow["review_status"] = "approved"
        case.steps = entry_flow
        case.spec_review_status = "approved"
        case.status = CaseStatus.ACTIVE
    else:
        raise FlowStateError(f"未知评审动作：{action}")
    case.update_date = date.today().isoformat()
    return {"flow": entry_flow, "spec_review_status": case.spec_review_status,
            "status": case.status.value}


def flow_results(case: Any, results: list[Any]) -> dict[str, Any]:
    """把最近一次执行的结果按步骤 name 映射到节点 id（§5.5）。"""
    import re

    flow = read_flow(case) or {}
    compiled = flow.get("compiled") or {}
    step_map: dict[str, str] = dict(compiled.get("step_map") or {})
    nodes = {str(node.get("id")): node for node in flow.get("nodes") or [] if isinstance(node, dict)}

    # 执行器写入的 TestResult.step_name 是步骤 description（可读文本），不是编译 name；
    # 因此按"编译步骤顺序"建立 description → 节点队列，顺序消费，保证重复描述也能定位。
    description_queues: dict[str, list[str]] = {}
    for step in compiled.get("steps") or []:
        if not isinstance(step, dict):
            continue
        node_id = step_map.get(str(step.get("name"))) or (
            str(step.get("name")) if str(step.get("name")) in nodes else None
        )
        if not node_id:
            continue
        description = str(step.get("description") or "").strip()
        if description:
            description_queues.setdefault(description, []).append(node_id)
    # 展开副本的描述会带"（第k次/共N次）"后缀，映射前归一化
    repeat_suffix = re.compile(r"（第\d+次/共\d+次）$")

    def _node_for(step_name: str) -> str | None:
        name = str(step_name or "").strip()
        if name in step_map:
            return step_map[name]
        # 展开步骤：{name}_k / {name}_iterK / {name}_interval_k 归到原节点
        match = re.match(r"^(.+?)(?:_interval_\d+|_iter\d+|_\d+)$", name)
        if match and match.group(1) in step_map:
            return step_map[match.group(1)]
        if name in nodes:
            return name
        if match and match.group(1) in nodes:
            return match.group(1)
        normalized = repeat_suffix.sub("", name)
        queue = description_queues.get(normalized)
        if queue:
            # 展开副本（带"第k次"后缀）共享同一节点，不能消费掉队列
            return queue[0] if normalized != name else queue.pop(0)
        return None

    steps = []
    for result in results:
        step_name = str(getattr(result, "step_name", "") or "")
        node_id = _node_for(step_name)
        steps.append({
            "step_name": step_name,
            "node_id": node_id,
            "description": (nodes.get(node_id) or {}).get("description"),
            "status": getattr(getattr(result, "status", None), "value", getattr(result, "status", None)),
            "duration": getattr(result, "duration", None),
            "error_message": getattr(result, "error_message", None),
        })
    return {"execution_id": getattr(results[0], "execution_id", None) if results else None, "steps": steps}
