"""批次级证据采集池门面（engine 层）。

workers 层按分层规则不能直接依赖 services；通过本模块激活/关闭批次池，
供 verification._open_collector 与 device_access._device_db 复用连接池。
"""

from __future__ import annotations

from typing import Optional

from app.services.evidence_pool import (
    EvidenceBatchPool,
    activate_batch_pool,
    close_batch_pool,
    get_batch_pool,
)


def activate_batch_scope() -> EvidenceBatchPool:
    """激活当前执行批次的证据采集共享池。"""
    return activate_batch_pool()


async def close_batch_scope(pool: Optional[EvidenceBatchPool] = None) -> None:
    """关闭批次证据采集共享池（幂等；失败只告警）。"""
    try:
        await close_batch_pool(pool)
    except Exception as exc:  # noqa: BLE001
        import logging

        logging.getLogger(__name__).warning("close evidence batch scope failed: %s", exc)


__all__ = [
    "EvidenceBatchPool",
    "activate_batch_scope",
    "close_batch_scope",
    "get_batch_pool",
]
