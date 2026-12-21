"""
PBX 网管自动化框架包
分层：PBXPageBase → LayUI 组件层 → 页面对象层 → 场景编排层
"""

__all__ = [
    "PBXPageBase",
    "PBXSession",
    "PBXSessionManager",
    "PBXWebError",
    "ElementNotFoundError",
    "SessionExpiredError",
    "RebootTimeoutError",
    "StandbyBlockError",
    "LayUIRenderError",
]


def __getattr__(name: str):
    """惰性导入，避免循环依赖与初始化时全量加载"""
    if name == "PBXPageBase":
        from app.web.page_base import PBXPageBase
        return PBXPageBase
    if name in ("PBXSession", "PBXSessionManager"):
        from app.web import session as _session
        return getattr(_session, name)
    if name in (
        "PBXWebError",
        "ElementNotFoundError",
        "SessionExpiredError",
        "RebootTimeoutError",
        "StandbyBlockError",
        "LayUIRenderError",
    ):
        from app.web import exceptions as _exc
        return getattr(_exc, name)
    raise AttributeError(f"module 'app.web' has no attribute {name!r}")
