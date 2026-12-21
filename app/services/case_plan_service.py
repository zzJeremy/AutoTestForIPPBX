"""AI 拆分产物（PlanResult）的确定性校验与应用。

AI 只允许输出 `scenario_id + slots + coverage`，不得输出执行步骤。
本模块是唯一信任边界：校验失败 → invalid，禁止落库；通过 → 编译为 case-spec-v2。

校验规则见 docs/design/case-scenario-redesign-20261128.md §5.3（V1~V11）。
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from app.engine.capacity_guard import is_capacity_text
from app.models.test_case import CaseStatus
from app.scenario_matrix import validate_matrix_selection
from app.scenario_templates import CATALOG
from app.scenario_templates.schema import VALID_ASSERTION_TYPES
from app.services.case_spec_service import (
    CASE_SPEC_FORMAT,
    SpecValidationError,
    assertions_to_verify_method,
    compile_spec,
    validate_spec,
)

VALID_CASE_KINDS = {"functional", "capacity", "manual"}
REQUIRED_PLAN_KEYS = ("case_id", "case_kind", "slots", "coverage", "confidence")
_SENTENCE_SPLIT_RE = re.compile(r"[。；;\n]")
_COVERAGE_MIN_RATIO = 0.7


def _value(value: Any) -> Any:
    """枚举 → 值；None 保持 None。"""
    return getattr(value, "value", value)


def _split_sentences(text: str) -> list[str]:
    return [part.strip() for part in _SENTENCE_SPLIT_RE.split(text or "") if part.strip()]


def _raw_value(source: Any, key: str) -> Any:
    """dict/模型统一取值；缺失返回 None。"""
    if isinstance(source, dict):
        return source.get(key)
    return getattr(source, key, None)


def _case_text(info: dict[str, Any]) -> str:
    """原文（步骤+预期+验证点）拼接待校验的整段文本。"""
    return "\n".join(
        [info["test_steps"], info["expected_result"], info["verify_points"]]
    )


def _normalized_case(case: Any) -> dict[str, Any]:
    info: dict[str, Any] = {"case_id": _raw_value(case, "case_id")}
    for key in ("module", "case_type", "caller_interface", "callee_interface", "protocol"):
        info[key] = _value(_raw_value(case, key))
    for key in (
        "test_steps", "expected_result", "verify_points", "caller_number", "callee_number"
    ):
        info[key] = str(_raw_value(case, key) or "")
    return info


def _apply_spec_meta(
    spec: dict[str, Any],
    case_id: Any,
    info: dict[str, Any],
    source: dict[str, Any],
    *,
    review_status: str = "ai_draft",
    needs_review: bool = False,
) -> dict[str, Any]:
    """写入 build/preview 共用的 spec 元数据（来源文本、覆盖率、评审状态）。"""
    spec.update(
        {
            "case_id": case_id,
            "source_text": info["test_steps"],
            "coverage": source.get("coverage") or [],
            "uncovered": source.get("uncovered") or [],
            "confidence": source.get("confidence"),
            "review_status": review_status,
            "needs_review": needs_review,
        }
    )
    return spec


def _check_shape(plan: Any) -> list[str]:
    """V1：基本结构与类型。"""
    if not isinstance(plan, dict):
        return ["schema_invalid: plan 必须是对象"]
    errors: list[str] = []
    for key in REQUIRED_PLAN_KEYS:
        if key not in plan:
            errors.append(f"schema_invalid: 缺少 {key}")
    if errors:
        return errors

    if plan.get("case_kind") not in VALID_CASE_KINDS:
        errors.append(f"schema_invalid: case_kind 非法 {plan.get('case_kind')!r}")
    if not isinstance(plan.get("slots"), dict):
        errors.append("schema_invalid: slots 必须是对象")
    if not isinstance(plan.get("coverage"), list):
        errors.append("schema_invalid: coverage 必须是数组")
    if not isinstance(plan.get("confidence"), (int, float)) or isinstance(plan.get("confidence"), bool):
        errors.append("schema_invalid: confidence 必须是数字")
    return errors


def _check_coverage(plan: dict, case: dict) -> tuple[list[str], float]:
    """V9：原文逐句归属。返回 (errors, coverage_ratio)。"""
    errors: list[str] = []
    sentences = _split_sentences(case["test_steps"])
    if not sentences:
        return errors, 1.0

    uncovered = {str(item).strip() for item in (plan.get("uncovered") or [])}
    coverage = plan.get("coverage") or []
    covered_sentences: list[str] = []
    for item in coverage:
        if not isinstance(item, dict) or not item.get("sentence"):
            errors.append("coverage_incomplete: coverage 项必须是 {sentence, covered_by}")
            continue
        covered_sentences.append(str(item["sentence"]).strip())
        if not item.get("covered_by"):
            errors.append(f"coverage_incomplete: 句子缺少 covered_by: {item.get('sentence')}")

    def is_covered(sentence: str) -> bool:
        return any(
            sentence == covered
            or sentence in covered
            or covered in sentence
            for covered in covered_sentences
        )

    missing = [
        sentence
        for sentence in sentences
        if not is_covered(sentence) and sentence not in uncovered
    ]
    if missing:
        errors.append(
            "coverage_incomplete: 以下句子既未覆盖也未声明未覆盖: "
            + " | ".join(missing[:5])
        )

    covered_count = sum(1 for sentence in sentences if is_covered(sentence))
    return errors, covered_count / len(sentences)


def _validate_plan_assertions(plan: dict[str, Any], template: dict[str, Any]) -> list[str]:
    """Plan 覆盖模板 assertions 时，仍必须通过模板同一套结构/证据引用校验。"""
    if "assertions" not in plan or plan.get("assertions") is None:
        return []
    assertions = plan.get("assertions")
    if not isinstance(assertions, list) or not assertions:
        return ["assertions_invalid: assertions 必须是非空数组"]

    errors: list[str] = []
    ids: set[str] = set()
    for index, assertion in enumerate(assertions):
        prefix = f"assertions[{index}]"
        if not isinstance(assertion, dict):
            errors.append(f"{prefix} 必须是对象")
            continue
        assertion_id = assertion.get("id")
        if not isinstance(assertion_id, str) or not assertion_id:
            errors.append(f"{prefix}.id 必须是非空字符串")
        elif assertion_id in ids:
            errors.append(f"{prefix}.id 重复: {assertion_id}")
        else:
            ids.add(assertion_id)
        if assertion.get("type") not in VALID_ASSERTION_TYPES:
            errors.append(f"{prefix}.type 非法: {assertion.get('type')!r}")

    evidence = template.get("evidence") or {}
    for kind in ("required", "optional"):
        for assertion_id in evidence.get(kind) or []:
            if assertion_id not in ids:
                errors.append(
                    f"assertions_invalid: evidence.{kind} 引用不存在的 assertion {assertion_id}"
                )
    return errors


def validate_plan(plan: Any, case: Any) -> list[str]:
    """V1~V11 全量校验，返回错误列表（空=通过）。"""
    errors = _check_shape(plan)
    if errors:
        return errors

    case_info = _normalized_case(case)
    if "matrix" in plan:
        errors.extend(validate_matrix_selection(plan.get("matrix"), case_info))
    if errors:
        return errors
    if plan.get("case_kind") == "manual":
        # 人工用例不要求模板；但必须有 coverage/uncovered 说明。
        coverage_errors, _ = _check_coverage(plan, case_info)
        return coverage_errors

    scenario_id = plan.get("scenario_id")
    if not scenario_id:
        return ["schema_invalid: 非 manual 用例必须提供 scenario_id"]

    # V2/V3：模板与版本
    try:
        template = CATALOG.get(scenario_id, plan.get("scenario_version"))
    except KeyError as exc:
        return [f"scenario_unknown: {exc}"]

    # V4/V5/V6/V11
    errors.extend(
        validate_spec(
            template,
            plan.get("slots") or {},
            module=case_info["module"],
            caller_interface=case_info["caller_interface"],
            callee_interface=case_info["callee_interface"],
            case_type=case_info["case_type"],
            protocol=case_info["protocol"],
            text=_case_text(case_info),
        )
    )

    errors.extend(_validate_plan_assertions(plan, template))

    # V7：容量类与模板 category 必须匹配
    capacity_text = is_capacity_text(_case_text(case_info))
    if capacity_text and template.get("category") != "capacity":
        errors.append("capacity_mismatch: 容量验收文本不能套用功能模板")
    if plan.get("case_kind") == "capacity" and template.get("category") != "capacity":
        errors.append("capacity_mismatch: case_kind=capacity 必须使用 category: capacity 模板")
    if plan.get("case_kind") == "functional" and template.get("category") == "capacity":
        errors.append("capacity_mismatch: 功能用例不能使用容量模板")

    # V9：原文覆盖率
    coverage_errors, ratio = _check_coverage(plan, case_info)
    errors.extend(coverage_errors)
    if ratio < _COVERAGE_MIN_RATIO:
        # 不阻断，但要求人工复核（apply 时写入 needs_review）。
        plan["needs_review"] = True

    # V10：编译可执行
    try:
        compile_spec(
            scenario_id,
            plan.get("slots") or {},
            scenario_version=template["version"],
            assertions=plan.get("assertions") or None,
        )
    except (SpecValidationError, KeyError) as exc:
        errors.append(f"compile_invalid: {exc}")

    return errors


def build_case_spec(plan: dict, case: Any) -> dict[str, Any]:
    """校验通过后编译为可落库的 case-spec-v2。"""
    case_info = _normalized_case(case)
    template = CATALOG.get(plan["scenario_id"], plan.get("scenario_version"))
    spec = compile_spec(
        plan["scenario_id"],
        plan.get("slots") or {},
        scenario_version=template["version"],
        assertions=plan.get("assertions") or None,
    )
    _apply_spec_meta(
        spec, plan["case_id"], case_info, plan,
        needs_review=bool(plan.get("needs_review")),
    )
    spec["matrix"] = plan.get("matrix") or {}
    return spec


def realign_spec_coverage(spec: dict[str, Any], test_steps: str) -> dict[str, Any]:
    """原文改动后按句序对齐 coverage 的 sentence，保留 covered_by 审计链。

    仅当覆盖率条目数与当前原文句子数一致时按下标重写（改时长/措辞的常见情形）；
    数量不一致说明步骤有增删，保持原样并依赖 needs_review 人工复核。
    """
    sentences = _split_sentences(test_steps or "")
    coverage = spec.get("coverage") or []
    if not sentences or not coverage or len(sentences) != len(coverage):
        return spec
    aligned: list[dict[str, Any]] = []
    for index, item in enumerate(coverage):
        if not isinstance(item, dict):
            return spec
        aligned.append({**item, "sentence": sentences[index]})
    result = dict(spec)
    result["coverage"] = aligned
    return result


def is_case_spec(value: Any) -> bool:
    return isinstance(value, dict) and value.get("format") == CASE_SPEC_FORMAT


def plan_preview(case: Any, plan: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
    """校验 Plan 并编译预览，不修改用例。"""
    plan = dict(plan)
    if plan.get("case_id") != getattr(case, "case_id", None):
        return None, [f"case_id_mismatch: plan.case_id 必须等于 {getattr(case, 'case_id', None)}"]
    errors = validate_plan(plan, case)
    if errors:
        return None, errors
    return build_case_spec(plan, case), []


def apply_plan_to_case(
    case: Any,
    plan: dict[str, Any],
) -> tuple[dict[str, Any] | None, list[str]]:
    """校验通过后把 case-spec-v2 写入用例，进入 ai_draft/评审中。"""
    spec, errors = plan_preview(case, plan)
    if errors or spec is None:
        return None, errors or ["compile_invalid: 未生成 case-spec"]

    case.steps = spec
    case.scenario_id = spec["scenario_id"]
    case.scenario_version = int(spec["scenario_version"])
    case.spec_review_status = "ai_draft"
    case.status = CaseStatus.REVIEW
    case.verify_method = assertions_to_verify_method(spec)
    case.update_date = date.today().isoformat()
    return spec, []


def approve_case_spec(case: Any) -> None:
    """人工评审通过：approved 是 case-spec 激活的必要条件。"""
    if not is_case_spec(getattr(case, "steps", None)):
        raise ValueError("当前用例不是 case-spec-v2，无法审批")
    if case.spec_review_status == "approved":
        return
    if case.spec_review_status not in {"ai_draft", "confirmed"}:
        raise ValueError(f"当前 spec_review_status={case.spec_review_status!r}，不允许审批")

    spec = dict(case.steps)
    spec["review_status"] = "approved"
    spec["needs_review"] = False
    case.steps = spec
    case.spec_review_status = "approved"
    case.status = CaseStatus.ACTIVE
    case.verify_method = assertions_to_verify_method(spec)
    case.update_date = date.today().isoformat()


def read_case_spec(case: Any) -> dict[str, Any] | None:
    """读取用例的 case-spec-v2；非场景用例返回 None。"""
    return case.steps if is_case_spec(getattr(case, "steps", None)) else None


def preview_case_spec(
    case: Any,
    slots: dict[str, Any],
    *,
    scenario_id: str | None = None,
    scenario_version: int | None = None,
    assertions: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any] | None, list[str]]:
    """按现有场景（或指定场景）编译槽位预览，不落库。"""
    current = read_case_spec(case) or {}
    scenario_id = scenario_id or current.get("scenario_id") or getattr(case, "scenario_id", None)
    scenario_version = scenario_version or current.get("scenario_version") or getattr(case, "scenario_version", None)
    if not scenario_id:
        return None, ["scenario_missing: 用例尚未绑定场景模板"]

    try:
        template = CATALOG.get(scenario_id, scenario_version)
    except KeyError as exc:
        return None, [f"scenario_unknown: {exc}"]

    info = _normalized_case(case)
    text = _case_text(info)
    errors = validate_spec(
        template,
        slots,
        module=info["module"],
        caller_interface=info["caller_interface"],
        callee_interface=info["callee_interface"],
        case_type=info["case_type"],
        protocol=info["protocol"],
        text=text,
    )
    effective_assertions = (
        assertions
        if assertions is not None
        else current.get("assertions") or template.get("assertions") or []
    )
    if assertions is not None:
        errors.extend(_validate_plan_assertions({"assertions": assertions}, template))
    if errors:
        return None, errors

    try:
        spec = compile_spec(
            scenario_id,
            slots,
            scenario_version=template["version"],
            assertions=effective_assertions,
        )
    except (SpecValidationError, KeyError) as exc:
        return None, [f"compile_invalid: {exc}"]
    _apply_spec_meta(
        spec,
        getattr(case, "case_id", None),
        info,
        current,
        review_status=current.get("review_status") or "ai_draft",
        needs_review=bool(current.get("needs_review")),
    )
    return spec, []


def case_spec_activation_blocked(case: Any, target_status: Any) -> bool:
    """case-spec 未 approved 时不得通过普通更新/批量状态接口激活。"""
    if not is_case_spec(getattr(case, "steps", None)):
        return False
    return _value(target_status) == CaseStatus.ACTIVE.value and case.spec_review_status != "approved"
