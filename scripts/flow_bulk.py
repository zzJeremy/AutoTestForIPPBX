"""批量处理 flow 用例（默认只读预览，--apply 才写库）。

当前支持：
- ``derive-spec``：把 case-spec-v2 用例批量转成可编辑 flow-v1（复用
  ``flow_service.derive_flow_from_spec`` 的规则：继承断言/证据级别、记录 derived_from；
  capacity 或含 P1 白名单外动作的用例跳过）。

默认 **copy 模式**：新建 ``TC-FLOW-###`` 图版本草稿（REVIEW/ai_draft），原场景用例
保持 ACTIVE 不动；需要原地替换时加 ``--inplace``（会先备份，原用例转 REVIEW）。

安全约定（与 flow_migrate.py 一致）：
- 默认 dry-run，逐条打印将做什么/为什么跳过；
- ``--apply`` 前强制备份 test_cases（pg_dump 优先，失败拒绝写库）；
- 只处理显式选择的用例：默认全部 case-spec-v2，可用 ``--case-id``/``--module`` 收窄；
- 不激活任何用例，派生后一律 REVIEW/ai_draft。

用法：
  venv/bin/python scripts/flow_bulk.py derive-spec                 # 预览（copy）
  venv/bin/python scripts/flow_bulk.py derive-spec --apply         # 批量生成图版本草稿
  venv/bin/python scripts/flow_bulk.py derive-spec --inplace --apply  # 原地转换（慎用）
  venv/bin/python scripts/flow_bulk.py derive-spec --case-id TC-SCN-001 --apply
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from flow_migrate import (  # noqa: E402  (同目录脚本复用 DB/备份工具)
    apply_row,
    backup_table,
    build_engine,
    load_rows,
    resolve_db_url,
)

from app.models.test_case import CaseStatus
from app.services import flow_service
from app.services.flow_graph import FLOW_ACTIONS, validate_flow
from app.services.flow_graph.model import FlowError


def _flow_actions(spec: dict[str, Any]) -> list[str]:
    steps = (spec.get("compiled") or {}).get("steps") or []
    return [str(step.get("action") or "") for step in steps if isinstance(step, dict)]


def _as_case(row: dict[str, Any]) -> SimpleNamespace:
    """把数据库行包装成 flow_service 需要的用例对象（只读字段 + 后续可写字段）。"""
    return SimpleNamespace(
        case_id=row.get("case_id"),
        case_name=row.get("case_name"),
        caller_number=row.get("caller_number"),
        callee_number=row.get("callee_number"),
        parameters=row.get("parameters") or {},
        steps=row.get("steps"),
        test_steps=row.get("test_steps") or "",
        spec_review_status=row.get("spec_review_status"),
        status=CaseStatus[str(row.get("status")) if str(row.get("status")) in {item.name for item in CaseStatus} else "REVIEW"],
        verify_method=row.get("verify_method"),
        update_date=row.get("update_date"),
    )


def _next_copy_id(rows: list[dict[str, Any]], plan: list[dict[str, Any]]) -> str:
    """生成不冲突的 TC-FLOW-### 图版本用例 ID。"""
    used = {str(row.get("case_id") or "") for row in rows}
    used |= {str(item.get("copy_case_id") or "") for item in plan}
    index = 1
    while f"TC-FLOW-{index:03d}" in used:
        index += 1
    return f"TC-FLOW-{index:03d}"


def _attach_remarks(engine, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """补充 remark 列（flow_migrate.load_rows 的公共列集不含它）。"""
    from flow_migrate import _test_cases_table
    from sqlalchemy import select

    table = _test_cases_table()
    with engine.connect() as conn:
        result = conn.execute(select(table.c.id, table.c.remark)).all()
    remarks = {row_id: remark for row_id, remark in result}
    for row in rows:
        row.setdefault("remark", remarks.get(row.get("id")))
    return rows


def _already_copied(rows: list[dict[str, Any]]) -> set[str]:
    """已生成过图版本的源用例（remark 标记 [flow-copy] 由 <case_id> 派生）。"""
    sources: set[str] = set()
    for row in rows:
        remark = str(row.get("remark") or "")
        match = re.search(r"\[flow-copy\] 由 (\S+) 派生", remark)
        if match:
            sources.add(match.group(1))
    return sources


def build_plan(rows: list[dict[str, Any]], args: argparse.Namespace) -> list[dict[str, Any]]:
    plan: list[dict[str, Any]] = []
    copied = _already_copied(rows)
    for row in rows:
        case_id = str(row.get("case_id") or "")
        steps = row.get("steps")
        if not isinstance(steps, dict) or steps.get("format") != "case-spec-v2":
            continue
        if args.case_id and case_id != args.case_id:
            continue
        if args.module and str(row.get("module") or "") != args.module:
            continue

        def _skip(reason: str) -> dict[str, Any]:
            return {"case_id": case_id, "action": "skip", "reason": reason}

        if not args.inplace and case_id in copied:
            plan.append(_skip("已存在图版本（remark 标记），跳过避免重复"))
            continue
        if str(steps.get("category") or "") == "capacity":
            plan.append(_skip("capacity 场景不能派生（P1 图不承载 capacity/sipp）"))
            continue
        actions = _flow_actions(steps)
        forbidden = sorted({action for action in actions if action not in FLOW_ACTIONS})
        if forbidden:
            plan.append(_skip(f"含 P1 白名单外动作: {', '.join(forbidden)}"))
            continue

        case = _as_case(row)
        try:
            flow = flow_service.derive_flow_from_spec(case)
        except (flow_service.FlowStateError, FlowError, ValueError) as exc:
            plan.append(_skip(f"派生失败: {exc}"))
            continue
        issues = validate_flow(flow, case=case, test_steps=case.test_steps)
        blocking = [issue for issue in issues if issue.get("level") == "block"]
        plan.append({
            "case_id": case_id,
            "row_id": row.get("id"),
            "action": "derive",
            "row": row,
            "copy_case_id": None if args.inplace else _next_copy_id(rows, plan),
            "scenario_id": steps.get("scenario_id"),
            "actions": len(actions),
            "assertions": len((steps.get("assertions") or [])),
            "blocking": len(blocking),
            "blocking_rules": [issue.get("rule") for issue in blocking],
            "status_after": "REVIEW/ai_draft",
            "case": case,
            "flow": flow,
        })
        if args.limit and len([item for item in plan if item["action"] == "derive"]) >= args.limit:
            break
    return plan


def print_plan(plan: list[dict[str, Any]], *, apply: bool) -> None:
    print("用例ID                 动作     场景/说明")
    for item in plan:
        if item["action"] == "skip":
            print(f"{item['case_id']:<20} 跳过     {item['reason']}")
        else:
            target = item["case_id"] if item.get("copy_case_id") is None else item["copy_case_id"]
            print(
                f"{item['case_id']:<20} 派生     {item.get('scenario_id')} | "
                f"{item['actions']} 动作 / {item['assertions']} 断言 | "
                f"阻断 {item['blocking']} {item['blocking_rules'] or ''} | "
                f"→ {target}（REVIEW/ai_draft）"
            )
    total = len([item for item in plan if item["action"] == "derive"])
    skipped = len(plan) - total
    print(f"\n合计：派生 {total} 条，跳过 {skipped} 条")
    if not apply:
        print("[DRY-RUN] 未写库；确认无误后加 --apply（会先备份 test_cases）。")


def apply_plan(engine, plan: list[dict[str, Any]], backup_dir: Path | None) -> int:
    targets = [item for item in plan if item["action"] == "derive"]
    if not targets:
        print("[OK] 没有需要派生的用例")
        return 0
    directory = backup_dir or Path("data/backups") / datetime.now().strftime("flow-derive-%Y%m%d-%H%M%S")
    backup_path = backup_table(engine, directory)
    print(f"已备份 test_cases → {backup_path}")

    ok = 0
    failed = 0
    for item in targets:
        case = item["case"]
        flow = item["flow"]
        try:
            if item.get("copy_case_id"):
                _insert_copy(engine, item, case, flow)
                print(f"[OK] {item['case_id']} → 新建图版本 {item['copy_case_id']}（REVIEW/ai_draft）")
            else:
                apply_row(engine, {"id": item["row_id"]}, {
                    "steps": flow,
                    "test_steps": case.test_steps,
                    "status": CaseStatus.REVIEW.name,
                    "spec_review_status": "ai_draft",
                })
                # 派生后的验证方式/日期也同步（apply_row 只覆盖 4 个核心列）
                from flow_migrate import _test_cases_table
                from sqlalchemy import update

                table = _test_cases_table()
                with engine.begin() as conn:
                    conn.execute(
                        update(table)
                        .where(table.c.id == item["row_id"])
                        .values(verify_method=case.verify_method, update_date=date.today().isoformat())
                    )
                print(f"[OK] {item['case_id']} → 原地派生 flow-v1 草稿（REVIEW/ai_draft）")
            ok += 1
        except Exception as exc:  # noqa: BLE001 - 单条失败不中断批次，逐条报告
            failed += 1
            print(f"[FAIL] {item['case_id']}: {exc}")
    print(f"\n完成：成功 {ok}，失败 {failed}")
    return 0 if failed == 0 else 1


def _insert_copy(engine, item: dict[str, Any], case: Any, flow: dict[str, Any]) -> None:
    """copy 模式：插入一条新的 flow 用例，保留原场景用例不动。"""
    from flow_migrate import _test_cases_table
    from sqlalchemy import insert

    table = _test_cases_table()
    data = {
        key: value
        for key, value in dict(item["row"]).items()
        if key not in {"id", "created_at", "updated_at"}
    }
    data.update({
        "case_id": item["copy_case_id"],
        "case_name": f"{item['row'].get('case_name') or item['case_id']}（图版本）",
        "steps": flow,
        "test_steps": case.test_steps,
        "status": CaseStatus.REVIEW.name,
        "spec_review_status": "ai_draft",
        "verify_method": case.verify_method,
        "create_date": date.today().isoformat(),
        "update_date": date.today().isoformat(),
        "remark": (
            f"[flow-copy] 由 {item['case_id']} 派生（{date.today().isoformat()}），"
            "原场景用例保持不动；本用例为可编辑 flow-v1 草稿。"
        ),
    })
    with engine.begin() as conn:
        conn.execute(insert(table).values(**data))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="flow 用例批量处理（默认只读预览，--apply 才写库）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("mode", nargs="?", default="derive-spec", choices=["derive-spec"])
    parser.add_argument("--apply", action="store_true", help="写库（先备份 test_cases）")
    parser.add_argument(
        "--inplace", action="store_true",
        help="原地转换原场景用例（转 REVIEW）；默认 copy 新建 TC-FLOW-### 图版本",
    )
    parser.add_argument("--case-id", help="只处理指定用例")
    parser.add_argument("--module", help="只处理指定模块（中文，如 基本呼叫）")
    parser.add_argument("--limit", type=int, help="本次最多派生 N 条")
    parser.add_argument("--db-url", help="数据库连接串（缺省环境变量/系统配置，不回显）")
    parser.add_argument("--backup-dir", help="备份目录")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None, *, engine=None) -> int:
    args = parse_args(argv)
    try:
        engine = engine or build_engine(resolve_db_url(args.db_url))
    except Exception as exc:  # noqa: BLE001
        print(f"[BLOCKED] 数据库不可用: {exc}")
        return 2

    rows = _attach_remarks(engine, load_rows(engine))
    plan = build_plan(rows, args)
    print_plan(plan, apply=args.apply)
    if not args.apply:
        return 0
    return apply_plan(engine, plan, Path(args.backup_dir) if args.backup_dir else None)


if __name__ == "__main__":
    raise SystemExit(main())
