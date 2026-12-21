"""进程内设备 Web 单会话协调（跨插件共享）。

该设备网管仅允许同一管理员账号一个有效会话：任何一次新登录都会把旧会话踢回
登录页。因此：
- 标准 PBXWeb 用例由调度器 `device:web` 串行执行；执行期间再取本模块全局锁，
  保证其整个用例（login→多步操作→logout）期间没有其它模块并发登录/操作；
- FWD 前转能力不单独登录，而是复用当前活跃 PBX 会话 page 直接调用网管 JSON
  API（setOneNumberConfig / notifyAll），仅在活跃会话不可用时回退自有 page；
  每次调用同样持有本模块全局锁，避免与标准 Web 用例交叉。
"""
from __future__ import annotations

import asyncio
import contextvars
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Optional

_LOCK_STATE: Optional[tuple[Any, asyncio.Lock]] = None
_ACTIVE_PAGE: Any = None
_WEB_LOCK_HELD: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "web_session_lock_held", default=False
)


def get_web_session_lock() -> asyncio.Lock:
    """取当前事件循环对应的全局 Web 会话锁（同设备跨插件共用）。"""
    global _LOCK_STATE
    loop = asyncio.get_running_loop()
    if _LOCK_STATE is None or _LOCK_STATE[0] is not loop:
        _LOCK_STATE = (loop, asyncio.Lock())
    return _LOCK_STATE[1]


@asynccontextmanager
async def web_session_guard() -> AsyncIterator[None]:
    """进程级 Web 会话互斥（同任务内可重入）。

    外层（如 WebForwardApi 的活跃 page 复用）已持锁时，内部 plugin.execute
    的嵌套调用直接复用锁，避免非重入 asyncio.Lock 自锁；不同 task 仍严格
    串行，保证单管理员会话不被交叉操作/踢下线。
    """
    if _WEB_LOCK_HELD.get():
        yield
        return
    async with get_web_session_lock():
        token = _WEB_LOCK_HELD.set(True)
        try:
            yield
        finally:
            _WEB_LOCK_HELD.reset(token)


def set_active_web_page(page: Any) -> None:
    global _ACTIVE_PAGE
    _ACTIVE_PAGE = page


def get_active_web_page() -> Any:
    return _ACTIVE_PAGE


def clear_active_web_page(page: Any = None) -> None:
    global _ACTIVE_PAGE
    if page is None or _ACTIVE_PAGE is page:
        _ACTIVE_PAGE = None


__all__ = [
    "clear_active_web_page",
    "get_active_web_page",
    "get_web_session_lock",
    "set_active_web_page",
    "web_session_guard",
]
