"""
能力插件抽象基类
所有测试能力插件必须继承此基类
"""

import logging
from abc import ABC, abstractmethod
from typing import Any, Optional, Protocol

logger = logging.getLogger(__name__)


class PluginLookup(Protocol):
    """按名称查找其他插件的最小接口（由 engine.PluginRegistry 实现）。

    插件只依赖这个协议，不直接导入 app.engine.plugin_registry，
    避免 capabilities → engine 的反向依赖（循环导入）。
    """

    def get(self, name: str) -> Optional["BasePlugin"]:
        ...


class BasePlugin(ABC):
    """
    能力插件抽象基类。

    使用方式:
        class MyPlugin(BasePlugin):
            @property
            def name(self) -> str:
                return "my_plugin"

            async def execute(self, action: str, **kwargs) -> Any:
                if action == "my_action":
                    return await self._do_something(**kwargs)
    """

    # 由 PluginRegistry.register() 注入；插件需要协作插件时通过 _get_peer() 获取
    _plugin_lookup: Optional[PluginLookup] = None

    def bind_registry(self, lookup: PluginLookup) -> None:
        """注入插件查找器（PluginRegistry 在 register 时调用）"""
        self._plugin_lookup = lookup

    def _get_peer(self, *names: str) -> Optional["BasePlugin"]:
        """按名称获取协作插件，依次尝试 names，全部未找到返回 None。

        插件未注册到任何注册表时返回 None（不再回退到全局注册表）。
        """
        if self._plugin_lookup is None:
            logger.warning(
                "%s is not bound to a plugin registry, cannot resolve %s",
                self.__class__.__name__, names,
            )
            return None
        for n in names:
            peer = self._plugin_lookup.get(n)
            if peer is not None:
                return peer
        return None

    @property
    @abstractmethod
    def name(self) -> str:
        """插件名称，必须唯一"""
        pass

    @property
    def description(self) -> str:
        """插件描述"""
        return ""

    @property
    def version(self) -> str:
        """插件版本"""
        return "1.0.0"

    @property
    def supported_domains(self) -> list[str]:
        """支持的功能域列表"""
        return []

    @property
    def supported_actions(self) -> list[str]:
        """支持的动作列表"""
        return []

    @abstractmethod
    async def execute(self, action: str, **kwargs) -> Any:
        """
        执行插件动作

        Args:
            action: 动作名称
            **kwargs: 动作参数

        Returns:
            执行结果

        Raises:
            ValueError: 动作不支持
            RuntimeError: 执行失败
        """
        pass

    async def setup(self, **kwargs):
        """
        初始化插件
        在插件注册后调用，用于初始化资源
        """
        pass

    async def teardown(self):
        """
        清理插件
        在插件注销前调用，用于释放资源
        """
        pass

    async def health_check(self) -> dict:
        """
        健康检查

        Returns:
            健康状态字典
        """
        return {
            "plugin": self.name,
            "status": "ok",
            "version": self.version,
        }

    def validate_params(self, action: str, params: dict, required: list[str]) -> None:
        """
        验证参数

        Args:
            action: 动作名称
            params: 参数字典
            required: 必需参数列表

        Raises:
            ValueError: 参数缺失或无效
        """
        missing = [p for p in required if p not in params]
        if missing:
            raise ValueError(
                f"Action '{action}' missing required params: {missing}"
            )

    def __repr__(self) -> str:
        return f"<{self.__class__.__name__}(name={self.name})>"
