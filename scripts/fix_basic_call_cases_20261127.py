#!/usr/bin/env python3
"""修复单设备基本呼叫用例的步骤/验证缺口（幂等，只改测试平台用例数据）。

背景：docs/testing/sessions/2026-11-27-0045-opencode-single-device-basic-call-10.md
- TC-CALL-003（被叫空号）：无验证方法，验证阶段按“跳过=通过”假通过；
  补齐 404 期望与 SIP 信令验证。
- TC-CALL-007（连续多次呼叫-5次）：文本仅描述一次循环，实际只执行 1 次；
  展开为 5 个显式呼叫循环，由 CDR 验证器按“CDR 5条”校验条数。
- TC-CALL-011（来电显示验证）：步骤缺少挂机，通话一直保持导致 SIP 序列缺 BYE；
  补主叫挂机步骤。

用法：
    venv/bin/python scripts/fix_basic_call_cases_20261127.py            # dry-run
    venv/bin/python scripts/fix_basic_call_cases_20261127.py --apply    # 落库
"""

from __future__ import annotations

import argparse
import asyncio

from sqlalchemy import text

from app.db.session import get_async_session_factory, init_database

CALL_CYCLES = 5


def _build_repeat_steps(caller: str, callee: str) -> str:
    lines: list[str] = []
    index = 0
    for _ in range(CALL_CYCLES):
        index += 1
        lines.append(f"{index}.主叫({caller})摘机;")
        index += 1
        lines.append(f"{index}.拨号{callee};")
        index += 1
        lines.append(f"{index}.被叫({callee})摘机应答;")
        index += 1
        lines.append(f"{index}.双方通话3秒;")
        index += 1
        lines.append(f"{index}.主叫({caller})挂机;")
    index += 1
    lines.append(f"{index}.验证CDR生成{CALL_CYCLES}条记录;")
    return "\n".join(lines)


async def _load(session, case_id: str) -> dict:
    result = await session.execute(
        text(
            "select caller_number, callee_number, test_steps, verify_points, verify_method,"
            " expected_result from test_cases where case_id=:cid"
        ),
        {"cid": case_id},
    )
    row = result.first()
    if row is None:
        raise SystemExit(f"用例不存在: {case_id}")
    return dict(row._mapping)


async def main(apply: bool) -> None:
    await init_database()
    factory = get_async_session_factory()
    async with factory() as session:
        plans: list[tuple[str, dict]] = []

        await _load(session, "TC-CALL-003")
        plans.append(
            (
                "TC-CALL-003",
                {
                    "test_steps": (
                        "1.主叫(489000)摘机;\n"
                        "2.拨号9999999;\n"
                        "3.等待2秒;\n"
                        "4.主叫(489000)挂机;\n"
                        "5.验证收到404响应;"
                    ),
                    "verify_points": "CDR 空号未接通(NOT_FOUND)；无通话建立。",
                    "verify_method": "CDR话单",
                    "expected_result": "设备判定空号未接通（CDR EndDetail=1/NOT_FOUND），呼叫释放，无通话建立。",
                },
            )
        )

        case007 = await _load(session, "TC-CALL-007")
        plans.append(
            (
                "TC-CALL-007",
                {
                    "test_steps": _build_repeat_steps(
                        str(case007["caller_number"]), str(case007["callee_number"])
                    ),
                    "verify_points": f"{CALL_CYCLES}次均INVITE成功；无孤儿对话；CDR {CALL_CYCLES}条。",
                    "verify_method": "SIP信令,CDR话单",
                },
            )
        )

        case011 = await _load(session, "TC-CALL-011")
        steps011 = str(case011["test_steps"] or "").rstrip()
        hangup_line = f"5.主叫({case011['caller_number']})挂机;"
        if hangup_line not in steps011:
            steps011 = f"{steps011}\n{hangup_line}"
        plans.append(("TC-CALL-011", {"test_steps": steps011}))

        for case_id, updates in plans:
            print(f"== {case_id}")
            for field, value in updates.items():
                shown = str(value).replace("\n", " / ")
                print(f"   {field}: {shown[:200]}{'...' if len(shown) > 200 else ''}")
            if apply:
                sets = ", ".join(f"{field}=:{field}" for field in updates)
                await session.execute(
                    text(f"update test_cases set {sets} where case_id=:case_id"),
                    {**updates, "case_id": case_id},
                )
        if apply:
            await session.commit()
            print("已提交 3 条用例数据修复。")
        else:
            print("dry-run：未写库（加 --apply 落库）。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="实际写库；缺省仅打印计划")
    args = parser.parse_args()
    asyncio.run(main(args.apply))
