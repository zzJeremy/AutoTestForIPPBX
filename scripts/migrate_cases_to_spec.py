#!/usr/bin/env python3
"""把 case-spec-v2 写入 test_cases（默认 dry-run，--apply 才写库）。

两种输入：
1. --specs: 已编译好的 case-spec 列表（{"specs": [...]}）
2. --plans + --cases: 先按 V1~V11 校验 AI 产物，再编译

用法：
    IPPBX_DATABASE_URL=postgresql+asyncpg://... \
    venv/bin/python scripts/migrate_cases_to_spec.py --plans p.json --cases c.json --dry-run
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import asyncpg  # noqa: E402

from app.services.case_plan_service import build_case_spec, validate_plan  # noqa: E402
from app.services.case_spec_service import assertions_to_verify_method  # noqa: E402

BACKUP_DIR = Path("/tmp/autotest_case_spec_backup")

MODULE_MAP = {
    "基本呼叫": "BASIC_CALL", "补充业务": "SUPPLEMENTARY", "中继对接": "TRUNK",
    "路由呼叫": "ROUTE", "号码变换": "NUMBER_TRANSFORM", "设备管理": "DEVICE_MGMT",
    "告警验证": "ALARM", "安全配置": "SECURITY", "自动总机": "AUTO_ATTENDANT",
    "系统工具": "SYSTEM", "结果报告": "REPORT", "辅助功能": "AUXILIARY", "增值功能": "VAS",
}
CASE_TYPE_MAP = {
    "功能测试": "FUNCTION", "性能测试": "PERFORMANCE", "可靠性测试": "RELIABILITY",
    "异常测试": "EXCEPTION", "回归测试": "REGRESSION", "兼容性测试": "COMPATIBILITY",
}
INTERFACE_MAP = {
    "IP用户(SIP)": "IP_SIP", "FXS模拟用户": "FXS", "FXO环路中继": "FXO",
    "E1数字中继": "E1", "SIP中继": "SIP_TRUNK", "无": "NONE",
}
TRUNK_MAP = {"本局": "LOCAL", "出局": "OUTBOUND", "入局": "INBOUND", "汇接": "TRANSIT", "无": "NONE"}
PROTOCOL_MAP = {"SIP": "SIP", "SS7(ISUP/TUP)": "SS7", "PRI(DSS1)": "PRI", "中国1号": "CHINA1", "RTP": "RTP", "DTMF": "DTMF", "多协议": "MULTI", "不适用": "NA"}
ACCESS_MAP = {"SIP终端注册": "SIP_REG", "SIP中继对接": "SIP_TRUNK", "带外管理(SSH)": "SSH", "带外管理(Web)": "WEB", "混合": "MIXED"}
DTMF_MAP = {"带内": "INBAND", "RFC2833": "RFC2833", "SIP INFO": "SIP_INFO", "不适用": "NA"}
STATUS_MAP = {"草稿": "DRAFT", "评审中": "REVIEW", "已激活": "ACTIVE", "已废弃": "DEPRECATED"}
YESNO_MAP = {"是": "YES", "否": "NO"}
DEVICE_MAP = {"全系列": "ALL", "IPPBX100": "IPPBX100", "IPPBX200": "IPPBX200", "IPPBX600": "IPPBX600", "IPPBX1200": "IPPBX1200", "IPPBX-2U统一网关": "PBX_2U", "IPPBX-3U统一网关": "PBX_3U", "IPPBX-4U统一网关": "PBX_4U", "其他": "OTHER"}


def _insert_case(conn, case: dict, spec: dict, verify_method: str):
    return conn.execute(
        """
        INSERT INTO test_cases (
            case_id, case_name, module, sub_function, priority, case_type, device_model,
            caller_interface, callee_interface, trunk_direction, protocol, access_mode, dtmf_mode,
            caller_number, callee_number, precondition, test_steps, expected_result,
            verify_points, verify_method, timeout_sec, retry_count, is_concurrent, need_capture,
            status, designer, create_date, update_date, steps, scenario_id, scenario_version,
            spec_review_status
        ) VALUES (
            $1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19,$20,
            $21,$22,$23,$24,$25,$26,$27,$28,$29::json,$30,$31,$32
        ) ON CONFLICT (case_id) DO NOTHING
        """,
        case["case_id"], case.get("case_name"), MODULE_MAP.get(case.get("module")),
        case.get("sub_function"), case.get("priority", "P2"),
        CASE_TYPE_MAP.get(case.get("case_type"), "FUNCTION"),
        DEVICE_MAP.get(case.get("device_model"), "ALL"),
        INTERFACE_MAP.get(case.get("caller_interface"), "NONE"),
        INTERFACE_MAP.get(case.get("callee_interface"), "NONE"),
        TRUNK_MAP.get(case.get("trunk_direction"), "NONE") if case.get("trunk_direction") else None,
        PROTOCOL_MAP.get(case.get("protocol"), "SIP"),
        ACCESS_MAP.get(case.get("access_mode"), "SIP_REG"),
        DTMF_MAP.get(case.get("dtmf_mode")),
        case.get("caller_number"), case.get("callee_number"), case.get("precondition"),
        case.get("test_steps"), case.get("expected_result"), case.get("verify_points"),
        verify_method, int(case.get("timeout_sec") or 60), int(case.get("retry_count") or 1),
        YESNO_MAP.get(case.get("is_concurrent"), "NO"), YESNO_MAP.get(case.get("need_capture"), "NO"),
        STATUS_MAP.get(case.get("status"), "REVIEW"), case.get("designer"),
        case.get("create_date"), case.get("update_date"),
        json.dumps(spec, ensure_ascii=False), spec["scenario_id"],
        int(spec["scenario_version"]), "ai_draft",
    )


def _dsn() -> str:
    url = os.environ.get("IPPBX_DATABASE_URL")
    if not url:
        raise SystemExit("IPPBX_DATABASE_URL 未设置，拒绝在不确定的库上执行")
    return url.replace("postgresql+asyncpg://", "postgresql://").replace(
        "postgresql+psycopg://", "postgresql://"
    )


def _load_json(path: str):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _load_cases(path: str | None) -> dict[str, dict]:
    if not path:
        return {}
    data = _load_json(path)
    if isinstance(data, dict):
        data = data.get("cases") or []
    return {str(item.get("case_id")): item for item in data if item.get("case_id")}


def _load_specs(args) -> list[dict]:
    if args.specs:
        data = _load_json(args.specs)
        return data.get("specs") if isinstance(data, dict) else data

    cases = _load_cases(args.cases)
    plans_data = _load_json(args.plans)
    plans = plans_data.get("plans") if isinstance(plans_data, dict) else plans_data

    specs: list[dict] = []
    failed = 0
    for plan in plans:
        case_id = str(plan.get("case_id") or "")
        case = cases.get(case_id)
        if case is None:
            print(f"[SKIP] {case_id}: 用例库中不存在")
            failed += 1
            continue
        errors = validate_plan(plan, case)
        if errors:
            print(f"[FAIL] {case_id}: " + " | ".join(errors[:3]))
            failed += 1
            continue
        if plan.get("case_kind") == "manual":
            print(f"[MANUAL] {case_id}: 跳过（人工用例）")
            continue
        specs.append(build_case_spec(plan, case))
    if failed:
        raise SystemExit(f"存在 {failed} 条未通过校验，拒绝继续")
    return specs


async def _run(args) -> int:
    specs = _load_specs(args)
    if args.ids:
        wanted = set(args.ids)
        specs = [spec for spec in specs if spec.get("case_id") in wanted]
    if not specs:
        print("没有可迁移的 case-spec")
        return 0

    cases_meta = _load_cases(args.cases)
    dsn = _dsn()
    conn = await asyncpg.connect(dsn)
    try:
        existing = await conn.fetch(
            "SELECT id, case_id, steps, scenario_id, scenario_version, status FROM test_cases "
            "WHERE case_id = ANY($1::varchar[])",
            [spec["case_id"] for spec in specs],
        )
        by_case_id = {row["case_id"]: row for row in existing}

        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        backup_path = BACKUP_DIR / f"case_spec_{datetime.now():%Y%m%d_%H%M%S}.json"
        backup = [
            {
                "id": row["id"],
                "case_id": row["case_id"],
                "steps": json.loads(row["steps"]) if row["steps"] else None,
                "scenario_id": row["scenario_id"],
                "scenario_version": row["scenario_version"],
                "status": row["status"],
            }
            for row in existing
        ]

        applied = 0
        for spec in specs:
            case_id = spec["case_id"]
            row = by_case_id.get(case_id)
            verify_method = assertions_to_verify_method(spec)
            if row is None:
                if not args.create:
                    print(f"[MISS] {case_id}: 数据库不存在（需要 --create 才新建）")
                    continue
                if case_id not in cases_meta:
                    print(f"[MISS] {case_id}: 缺少用例元数据，无法新建")
                    continue
                print(
                    f"[{'CREATE' if args.apply else 'DRY-CREATE'}] {case_id}: "
                    f"{spec['scenario_id']} v{spec['scenario_version']} steps={len(spec['compiled']['steps'])}"
                )
                if args.apply:
                    await _insert_case(conn, cases_meta[case_id], spec, verify_method)
                    applied += 1
                continue
            print(
                f"[{'APPLY' if args.apply else 'DRY'}] {case_id}: "
                f"{spec['scenario_id']} v{spec['scenario_version']} "
                f"steps={len(spec['compiled']['steps'])} verify={verify_method}"
            )
            if args.apply:
                meta = cases_meta.get(case_id) or {}
                await conn.execute(
                    """
                    UPDATE test_cases
                       SET steps = $1::json,
                           scenario_id = $2,
                           scenario_version = $3,
                           spec_review_status = 'ai_draft',
                           status = 'REVIEW',
                           verify_method = $4,
                           caller_number = COALESCE($5, caller_number),
                           callee_number = COALESCE($6, callee_number),
                           test_steps = COALESCE($7, test_steps),
                           update_date = $8
                     WHERE case_id = $9
                    """,
                    json.dumps(spec, ensure_ascii=False),
                    spec["scenario_id"],
                    int(spec["scenario_version"]),
                    verify_method,
                    meta.get("caller_number"),
                    meta.get("callee_number"),
                    meta.get("test_steps"),
                    datetime.now().strftime("%Y-%m-%d"),
                    case_id,
                )
                applied += 1

        if args.apply:
            backup_path.write_text(
                json.dumps(backup, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            print(f"已写入 {applied} 条；备份: {backup_path}")
        else:
            print(f"dry-run: 共 {len(specs)} 条；未写库（--apply 才写入）")
    finally:
        await conn.close()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="迁移 case-spec-v2 到 test_cases")
    parser.add_argument("--specs", help="已编译的 specs JSON")
    parser.add_argument("--plans", help="AI 产物 JSON（与 --cases 搭配）")
    parser.add_argument("--cases", help="用例库 JSON（与 --plans 搭配）")
    parser.add_argument("--ids", nargs="*", help="只迁移指定 case_id")
    parser.add_argument("--apply", action="store_true", help="写入数据库（默认 dry-run）")
    parser.add_argument("--create", action="store_true", help="case_id 不存在时按 --cases 元数据新建")
    parser.add_argument("--dry-run", action="store_true", help="仅预览（默认行为）")
    args = parser.parse_args()
    if not args.specs and not (args.plans and args.cases):
        parser.error("必须提供 --specs，或 --plans + --cases")
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
