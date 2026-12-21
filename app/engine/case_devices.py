"""用例级设备绑定解析（多设备对呼对测）。

engine 侧门面：worker 层按分层规则不允许直接依赖 services，统一经本模块
调用 app.services.device_config 的解析逻辑。engine → services 是允许的方向。

契约见 resolve_case_device_config；顶层扁平字段 = 主叫侧设备，跨机对呼时
被叫侧设备在嵌套 ``callee_device`` 键下。
"""

from __future__ import annotations

from typing import Optional

from app.services.device_config import (
    callee_device_config,
    resolve_case_device_config,
    resolve_role_registrar,
)

__all__ = [
    "callee_device_config",
    "resolve_case_device_config",
    "resolve_role_registrar",
]


async def resolve_case_device_configs(
    repos,
    test_cases,
    *,
    default_config: Optional[dict] = None,
) -> tuple[list, dict[int, dict], list[dict]]:
    """批量解析用例设备绑定。

    Args:
        repos: Repositories 容器（需要 device）。
        test_cases: 已加载的用例列表。
        default_config: 执行级设备配置（用例未绑定时的回退）。

    Returns:
        (解析成功且有序的用例, 用例ID → 设备配置, 解析失败记录列表)。
        失败记录为 {"test_case": 用例, "error": 异常}，由调用方决定记
        SKIPPED 或报错，本模块不做 IO 之外 side-effect。
    """
    runnable: list = []
    configs: dict[int, dict] = {}
    failures: list[dict] = []
    for tc in test_cases:
        try:
            configs[tc.id] = await resolve_case_device_config(
                repos.device, tc, default_config=default_config
            )
            runnable.append(tc)
        except Exception as exc:  # NotFoundError / InvalidInputError / DB 异常
            failures.append({"test_case": tc, "error": exc})
    return runnable, configs, failures
