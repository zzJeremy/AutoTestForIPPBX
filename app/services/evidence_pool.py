"""批次级证据采集连接池复用（Plan §3.3 采集池复用）。

问题：CDR/告警采集器与设备配置验证器的 ``DeviceDb`` 原先每个用例 / 每个判据
都新建连接池再关闭（每例 2 个 + 每判据 N 次）。本模块提供批次级共享池：

- worker 在套件执行入口通过 ``app.engine.evidence_scope`` 激活批次池；
- 批次池存在时，``verification._open_collector`` 按连接参数 key 复用同一个
  CDR/告警采集器，``device_access._device_db`` 按连接参数 key 复用同一个
  ``DeviceDb``；``_close_collector`` 对池内实例不逐例关闭；
- 套件结束（正常/异常/取消）统一 ``close_batch_scope`` 关闭全部连接池并复位
  ContextVar。
- 没有激活批次池时（单测/非 worker 调用）保持原「谁创建谁关闭」行为不变。
"""

from __future__ import annotations

import asyncio
import logging
from contextvars import ContextVar
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)


class EvidenceBatchPool:
    """一次执行批次内共享的采集器 / DeviceDb 缓存。"""

    def __init__(self) -> None:
        self.collectors: dict[Any, Any] = {}
        self.device_dbs: dict[Any, Any] = {}
        self._locks: dict[Any, asyncio.Lock] = {}
        self._token = None
        self.closed = False

    def lock_for(self, key: Any) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    async def get_or_create_collector(self, key: Any, factory: Callable[[], Any]) -> Any:
        existing = self.collectors.get(key)
        if existing is not None:
            return existing
        async with self.lock_for(key):
            existing = self.collectors.get(key)
            if existing is None:
                existing = factory()
                self.collectors[key] = existing
            return existing

    def owns_collector(self, collector: Any) -> bool:
        return any(item is collector for item in self.collectors.values())

    async def get_or_create_device_db(self, key: Any, factory: Callable[[], Any]) -> Any:
        existing = self.device_dbs.get(key)
        if existing is not None:
            return existing
        async with self.lock_for(("device_db", key)):
            existing = self.device_dbs.get(key)
            if existing is None:
                existing = factory()
                self.device_dbs[key] = existing
            return existing

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        for collector in list(self.collectors.values()):
            close = getattr(collector, "close", None)
            if not callable(close):
                continue
            try:
                result = close()
                if hasattr(result, "__await__"):
                    await result
            except Exception as exc:  # noqa: BLE001
                logger.warning("Evidence pool collector close failed: %s", exc)
        self.collectors.clear()
        for db in list(self.device_dbs.values()):
            close = getattr(db, "close", None)
            if not callable(close):
                continue
            try:
                result = close()
                if hasattr(result, "__await__"):
                    await result
            except Exception as exc:  # noqa: BLE001
                logger.warning("Evidence pool DeviceDb close failed: %s", exc)
        self.device_dbs.clear()
        self._locks.clear()


_ACTIVE_POOL: ContextVar[Optional[EvidenceBatchPool]] = ContextVar(
    "evidence_batch_pool", default=None,
)


def get_batch_pool() -> Optional[EvidenceBatchPool]:
    """返回当前上下文激活的批次池；未激活返回 None。"""
    pool = _ACTIVE_POOL.get()
    if pool is not None and pool.closed:
        return None
    return pool


def activate_batch_pool() -> EvidenceBatchPool:
    """激活一个新批次池并绑定到当前 ContextVar（子任务自动继承）。"""
    pool = EvidenceBatchPool()
    pool._token = _ACTIVE_POOL.set(pool)
    return pool


async def close_batch_pool(pool: Optional[EvidenceBatchPool] = None) -> None:
    """关闭指定批次池（默认当前上下文池）并复位 ContextVar。"""
    current = pool if pool is not None else _ACTIVE_POOL.get()
    if current is None:
        return
    try:
        await current.close()
    finally:
        if current._token is not None and _ACTIVE_POOL.get() is current:
            try:
                _ACTIVE_POOL.reset(current._token)
            except ValueError:
                # token 已失效（跨 context reset）时直接清空当前上下文值。
                _ACTIVE_POOL.set(None)
        elif current._token is None and _ACTIVE_POOL.get() is current:
            _ACTIVE_POOL.set(None)


__all__ = [
    "EvidenceBatchPool",
    "activate_batch_pool",
    "close_batch_pool",
    "get_batch_pool",
]
