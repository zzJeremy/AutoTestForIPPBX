"""执行前用例号码自愈编排（engine 层适配 worker 执行链路）。

workers 不能直接依赖 services（架构分层规则），因此由 engine 层统一编排：
service 负责号码校验/替换，engine 负责执行上下文中的跳过结果与执行备注。
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


async def heal_case_numbers(
    repos,
    cases: list[Any],
    context: Any,
    session: Any,
    execution: Any,
    execution_id: int,
):
    """执行前自愈本局号码；中继/路由被叫仅校验并保留出局拨号串。

    无同类型可用号码、中继/路由被叫缺失或拨号串非法的用例记为 SKIPPED
    并说明原因。Returns: (可执行用例, 跳过数量)
    """
    from app.config import get_settings
    from app.models.test_result import ResultStatus
    from app.services.case_number_healing import heal_test_case_numbers, is_routed_callee

    if not getattr(get_settings(), "case_number_self_healing", False):
        return cases, 0

    # 多设备：未绑定用例的自愈设备 = 执行级设备（用例级绑定在 service 内优先）
    default_device_id = (getattr(context, "device_config", None) or {}).get("device_id")
    summary = await heal_test_case_numbers(
        repos, cases=cases, default_device_id=default_device_id
    )

    if summary.unhealable:
        runnable = []
        unhealable_by_case_id = dict(summary.unhealable)
        for test_case in cases:
            case_key = str(getattr(test_case, "case_id", "") or test_case.id)
            if case_key in unhealable_by_case_id:
                await context.add_result(
                    test_case_id=test_case.id,
                    status=ResultStatus.SKIPPED,
                    step_name="case_number_unhealable",
                    duration=0,
                    error_message=unhealable_by_case_id[case_key],
                )
            else:
                runnable.append(test_case)
    else:
        runnable = list(cases)

    routed_callees_preserved = sum(
        1
        for test_case in runnable
        if is_routed_callee(test_case)
        and str(getattr(test_case, "callee_number", "") or "").strip()
    )

    if summary.replacements:
        note = f"号码自愈：{summary.display}"
        execution.notes = f"{execution.notes}\n{note}" if execution.notes else note

    if summary.replacements or summary.unhealable:
        await session.commit()
    if summary.replacements or summary.unhealable or routed_callees_preserved:
        logger.info(
            f"Execution {execution_id}: number healing replacements="
            f"{len(summary.replacements)}, unhealable={len(summary.unhealable)}, "
            f"routed_callees_preserved={routed_callees_preserved}"
        )
    return runnable, len(summary.unhealable)
