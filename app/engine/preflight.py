"""执行引擎侧的预检门面。

workers 层不能直接依赖 services（架构分层规则），批级预检编排由 engine 层
转调 ``app.services.preflight_service``。包装函数在调用时解析目标属性，
保持既有测试对 service 函数的 monkeypatch 仍然生效。
"""

from __future__ import annotations

from typing import Any

from app.services import preflight_service as _service


def run_batch_preflight(*args: Any, **kwargs: Any):
    return _service.run_batch_preflight(*args, **kwargs)


def summarize_batch_preflight(results: Any):
    return _service.summarize_batch_preflight(results)


__all__ = ["run_batch_preflight", "summarize_batch_preflight"]
