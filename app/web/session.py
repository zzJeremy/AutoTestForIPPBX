"""
PBX 网管会话管理
支持单设备/多设备会话复用、失效检测、健康检查
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional


@dataclass
class PBXSession:
    """单设备网管会话"""

    device_id: str
    base_url: str                # http://198.51.100.14
    username: str
    password: str
    page: Any = None             # Playwright Page
    context: Any = None          # BrowserContext
    logged_in: bool = False
    last_active: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    # 重启等待期间的健康检查参数
    health_check_url: str = ""   # 默认 = base_url + "/pbx/views/login"
    # 配置生效验证用的 SSH 执行插件（需提供 async execute(action="execute", ...)）。
    # 由上层（PBXWebPlugin）注入，web 层不直接依赖 engine.plugin_registry。
    ssh_plugin: Any = None
    # 创建 context/page 的 Browser，用于批次间归属校验。
    browser: Any = None

    def update_active(self) -> None:
        self.last_active = datetime.now(timezone.utc)

    def has_page_for_browser(self, browser: Any) -> bool:
        """页面、context 与 browser 必须属于同一条生命周期且页面未关闭。"""
        if browser is None or self.browser is not browser:
            return False
        if self.page is None or self.context is None:
            return False
        try:
            return (
                not self.page.is_closed()
                and self.page.context is self.context
                and self.context.browser is browser
            )
        except Exception:
            return False

    def invalidate_browser_resources(self) -> None:
        """断开已关闭或过期 browser 的页面引用，允许下一批次重建。"""
        self.page = None
        self.context = None
        self.browser = None
        self.logged_in = False

    def is_stale(self, idle_seconds: int = 1800) -> bool:
        """空闲超过 idle_seconds 视为陈旧"""
        return (
            datetime.now(timezone.utc) - self.last_active
        ).total_seconds() > idle_seconds


class PBXSessionManager:
    """多设备会话管理器"""

    def __init__(self):
        self._sessions: dict[str, PBXSession] = {}

    def get_or_create(
        self,
        device_id: str,
        base_url: str,
        username: str,
        password: str,
    ) -> PBXSession:
        """获取或创建会话；已存在则返回原会话"""
        if device_id not in self._sessions:
            url = base_url.rstrip("/")
            self._sessions[device_id] = PBXSession(
                device_id=device_id,
                base_url=url,
                username=username,
                password=password,
                health_check_url=url + "/pbx/views/login",
            )
        return self._sessions[device_id]

    def get(self, device_id: str) -> Optional[PBXSession]:
        return self._sessions.get(device_id)

    def remove(self, device_id: str) -> None:
        self._sessions.pop(device_id, None)

    def list_active(self) -> list[str]:
        return [d for d, s in self._sessions.items() if s.logged_in]

    def clear(self) -> None:
        self._sessions.clear()

    def drain(self) -> list[PBXSession]:
        """取出并清空全部会话，供插件 teardown 逐个关闭浏览器资源。"""
        sessions = list(self._sessions.values())
        self._sessions.clear()
        return sessions
