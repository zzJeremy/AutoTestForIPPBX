#!/usr/bin/env python3
"""离线校验 AI 拆分产物（PlanResult）。

用法：
    python docs/design/ai-case-planning-kit/validate_plan.py \
        --cases testcase_template/cases_PBX.json \
        --plans /tmp/plans.json \
        --out /tmp/specs.json \
        --report /tmp/plan_report.json

退出码：0 全部通过；1 存在校验失败。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.services.case_plan_service import build_case_spec, validate_plan  # noqa: E402


def _load_json(path: str):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _load_cases(path: str) -> dict[str, dict]:
    data = _load_json(path)
    if isinstance(data, dict):
        data = data.get("cases") or []
    if not isinstance(data, list):
        raise ValueError("cases 文件必须是数组或 {cases: [...]}")
    return {str(item.get("case_id")): item for item in data if item.get("case_id")}


def _load_plans(path: str) -> list[dict]:
    data = _load_json(path)
    if isinstance(data, dict):
        data = data.get("plans") or data.get("results") or []
    if not isinstance(data, list):
        raise ValueError("plans 文件必须是数组或 {plans: [...]}")
    return data


def main() -> int:
    parser = argparse.ArgumentParser(description="校验 AI 用例拆分产物")
    parser.add_argument("--cases", required=True, help="用例库 JSON")
    parser.add_argument("--plans", required=True, help="AI 产物 JSON")
    parser.add_argument("--out", default="", help="可选：输出编译后的 case-spec JSON")
    parser.add_argument("--report", default="", help="可选：输出校验报告 JSON")
    args = parser.parse_args()

    cases = _load_cases(args.cases)
    plans = _load_plans(args.plans)

    report_items: list[dict] = []
    specs: list[dict] = []
    for plan in plans:
        case_id = str(plan.get("case_id") or "")
        case = cases.get(case_id)
        if case is None:
            report_items.append(
                {"case_id": case_id, "status": "invalid", "errors": ["case_unknown: 用例库中不存在"]}
            )
            continue

        errors = validate_plan(plan, case)
        item = {
            "case_id": case_id,
            "case_kind": plan.get("case_kind"),
            "scenario_id": plan.get("scenario_id"),
            "status": "invalid" if errors else "ok",
            "errors": errors,
            "needs_review": bool(plan.get("needs_review")),
        }
        report_items.append(item)

        if not errors and plan.get("case_kind") != "manual" and args.out:
            try:
                specs.append(build_case_spec(plan, case))
            except Exception as exc:  # 编译失败也计入报告
                item["status"] = "invalid"
                item["errors"] = [f"compile_invalid: {exc}"]

    valid = sum(1 for item in report_items if item["status"] == "ok")
    invalid = len(report_items) - valid
    manual = sum(1 for item in report_items if item.get("case_kind") == "manual")
    needs_review = sum(1 for item in report_items if item.get("needs_review"))

    summary = {
        "total": len(report_items),
        "valid": valid,
        "invalid": invalid,
        "manual": manual,
        "needs_review": needs_review,
        "items": report_items,
    }

    print(f"总计 {summary['total']} 条：通过 {valid}，失败 {invalid}，人工 {manual}，待复核 {needs_review}")
    for item in report_items:
        if item["status"] == "ok":
            continue
        print(f"  [FAIL] {item['case_id']}: " + " | ".join(item["errors"][:3]))

    if args.report:
        Path(args.report).write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    if args.out and specs:
        Path(args.out).write_text(
            json.dumps({"specs": specs}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(f"已输出 {len(specs)} 条编译结果: {args.out}")

    return 0 if invalid == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
