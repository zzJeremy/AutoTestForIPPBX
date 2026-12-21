"""
插件注册表
使用抽象基类定义插件接口，内置插件按声明表注册，可选自动发现第三方插件

M5 重构：
- 内置插件改为声明表 BUILTIN_PLUGINS（原 _register_builtin_plugins 约 100 行重复的 try/except）
- 修复：worker 每次任务都会在内置注册之后调用 auto_discover()，
  原实现会 ① 重新实例化并覆盖所有已注册插件，② 把模块里 import 进来的父类也注册一遍，
  ③ 通过 register() 改写功能域映射，使 bind_domain 的显式绑定失效、结果取决于文件遍历顺序。
  现在：auto_discover 跳过已注册的插件类、已被子类覆盖的基类与非本模块定义的类；
  显式绑定的功能域不会被后注册的插件覆盖；自动发现的插件只认领尚未被占用的功能域。
"""

import importlib
import inspect
import logging
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional

# FUNC-015 修复：删除 plugin_registry 内的 BasePlugin 重复定义，
# 改为从 capabilities/base_plugin.py 统一导入，避免两份不一致的接口契约
from app.capabilities.base_plugin import BasePlugin

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PluginSpec:
    """内置插件声明"""

    module: str
    cls: str
    # True：导入或实例化失败直接抛出（平台无法工作）；False：记录警告后跳过
    required: bool = False
    # 本插件不可用时改用的插件
    fallback: Optional["PluginSpec"] = None


# 注册顺序即声明顺序
BUILTIN_PLUGINS: tuple[PluginSpec, ...] = (
    PluginSpec("app.capabilities.sipp_plugin", "SippPlugin", required=True),
    PluginSpec("app.capabilities.sip_terminal_plugin", "SipTerminalPlugin", required=True),
    # PBXWebPlugin 继承 WebPagePlugin，提供 PBX 网管专属 action；不可用时回退到基础 WebPagePlugin
    PluginSpec(
        "app.capabilities.pbx_web_plugin",
        "PBXWebPlugin",
        fallback=PluginSpec("app.capabilities.web_page_plugin", "WebPagePlugin"),
    ),
    PluginSpec("app.capabilities.ssh_plugin", "SshPlugin"),  # B-707: alarm → SshPlugin
    PluginSpec("app.capabilities.e1_trunk_plugin", "E1TrunkPlugin"),  # B-707: alarm → E1Trunk
    PluginSpec("app.capabilities.sip_trunk_plugin", "SipTrunkPlugin"),  # B-707: trunk → SipTrunk
    PluginSpec("app.capabilities.ivr_plugin", "IvrPlugin"),  # F701-F704 自动总机
    PluginSpec("app.capabilities.security_audit_plugin", "SecurityAuditPlugin"),  # F601-F604
    # T-G-FUNC-4：未注册时 executor 的 `if plugin:` 会静默跳过
    PluginSpec("app.capabilities.signaling_trace_plugin", "SignalingTracePlugin"),
    PluginSpec("app.capabilities.routing_plugin", "RoutingPlugin"),  # Sprint H-C: F306/F307
)

# 显式规范域绑定：覆盖 register() "最后注册者覆盖" 的自动映射。
# 不修改插件 supported_domains 元数据，仅固定默认链所需的域归属。
FIXED_DOMAIN_BINDINGS: tuple[tuple[str, str], ...] = (
    ("basic_call", "SipTerminal"),
    ("supplementary", "SipTerminal"),
    ("trunk", "SipTerminal"),
    ("security", "SshPlugin"),
)

# 按优先级选第一个已注册的插件
PREFERRED_DOMAIN_BINDINGS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("device_mgmt", ("PBXWeb", "WebPage")),
    ("alarm", ("E1Trunk", "SshPlugin")),
)


class PluginRegistry:
    """
    插件注册表。
    管理所有测试能力插件的注册和获取。
    """

    def __init__(self):
        self._plugins: Dict[str, BasePlugin] = {}
        self._domain_plugins: Dict[str, str] = {}  # domain -> plugin_name
        self._bound_domains: set[str] = set()  # 通过 bind_domain 显式绑定、不允许被覆盖的域

    def register(self, plugin: BasePlugin, *, claim_taken_domains: bool = True):
        """注册插件

        Args:
            plugin: 插件实例
            claim_taken_domains: 为 True 时（默认）后注册者覆盖已有的自动域映射；
                为 False 时只认领尚未被占用的域（auto_discover 使用）。
                显式绑定（bind_domain）的域在任何情况下都不会被覆盖。
        """
        if plugin.name in self._plugins:
            logger.warning(f"Plugin '{plugin.name}' already registered, overwriting")

        self._plugins[plugin.name] = plugin
        # 依赖注入：插件通过 _get_peer() 查找协作插件，无需反向导入本模块
        if hasattr(plugin, "bind_registry"):
            plugin.bind_registry(self)

        # 注册功能域映射
        for domain in plugin.supported_domains:
            if domain in self._bound_domains:
                continue
            if not claim_taken_domains and domain in self._domain_plugins:
                continue
            self._domain_plugins[domain] = plugin.name

        logger.info(f"Plugin registered: {plugin.name}")

    def bind_domain(self, domain: str, plugin_name: str):
        """
        显式绑定功能域到插件，覆盖注册顺序决定的自动映射；之后注册的插件不会再改写该域。

        Raises:
            ValueError: 插件尚未注册
        """
        if plugin_name not in self._plugins:
            raise ValueError(
                f"Cannot bind domain '{domain}' to unregistered plugin '{plugin_name}'"
            )
        self._domain_plugins[domain] = plugin_name
        self._bound_domains.add(domain)
        logger.info(f"Domain bound: {domain} -> {plugin_name}")

    def get(self, name: str) -> Optional[BasePlugin]:
        """获取插件"""
        return self._plugins.get(name)

    def get_for_domain(self, domain: str) -> Optional[BasePlugin]:
        """获取支持指定功能域的插件"""
        plugin_name = self._domain_plugins.get(domain)
        if plugin_name:
            return self._plugins.get(plugin_name)
        return None

    def list_plugins(self) -> list[dict]:
        """列出所有插件"""
        return [
            {
                "name": p.name,
                "description": p.description,
                "domains": p.supported_domains,
            }
            for p in self._plugins.values()
        ]

    def has(self, name: str) -> bool:
        """检查插件是否存在"""
        return name in self._plugins

    def has_plugin_class(self, cls: type) -> bool:
        """是否已注册该类（精确类型，不含子类）的实例"""
        return any(type(p) is cls for p in self._plugins.values())

    async def setup_all(self, **kwargs):
        """初始化所有插件"""
        for plugin in self._plugins.values():
            try:
                await plugin.setup(**kwargs)
            except Exception as e:
                logger.error(f"Plugin '{plugin.name}' setup failed: {e}")

    async def teardown_all(self):
        """清理所有插件"""
        for plugin in self._plugins.values():
            try:
                await plugin.teardown()
            except Exception as e:
                logger.error(f"Plugin '{plugin.name}' teardown failed: {e}")

    def auto_discover(self, plugin_dir: Optional[str] = None) -> list[str]:
        """
        自动发现并注册插件（幂等，可重复调用）

        只注册在 *_plugin.py 模块中**定义**的、非抽象的、尚未注册的 BasePlugin 子类。
        已注册插件覆盖的基类不再重复注册（例如 PBXWebPlugin 覆盖 WebPagePlugin），
        避免同一浏览器能力被初始化多次。发现的插件只认领尚未被占用的功能域，
        不改变内置插件与显式绑定的域归属。

        Args:
            plugin_dir: 插件目录路径，默认为 app/capabilities/

        Returns:
            本次新注册的插件名列表
        """
        if plugin_dir is None:
            plugin_dir = str(Path(__file__).parent.parent / "capabilities")

        if not os.path.exists(plugin_dir):
            logger.warning(f"Plugin directory not found: {plugin_dir}")
            return []

        added: list[str] = []
        for filename in sorted(os.listdir(plugin_dir)):
            if not filename.endswith("_plugin.py"):
                continue
            module_name = f"app.capabilities.{filename[:-3]}"
            try:
                module = importlib.import_module(module_name)
            except Exception as e:
                logger.error(f"Failed to load plugin from {filename}: {e}")
                continue

            for attr_name in dir(module):
                attr = getattr(module, attr_name)
                if not (isinstance(attr, type) and issubclass(attr, BasePlugin)):
                    continue
                if attr is BasePlugin or inspect.isabstract(attr):
                    continue
                if attr.__module__ != module.__name__:
                    continue  # import 进来的类（如父类 WebPagePlugin）由其定义模块负责
                if self.has_plugin_class(attr):
                    continue
                if any(isinstance(plugin, attr) for plugin in self._plugins.values()):
                    logger.debug(
                        "Skip base plugin %s: covered by registered subclass", attr_name
                    )
                    continue
                try:
                    instance = attr()
                except Exception as e:
                    logger.error(f"Failed to instantiate plugin {attr_name} from {filename}: {e}")
                    continue
                if self.has(instance.name):
                    continue  # 同名插件已存在（如内置的子类实例），不覆盖
                self.register(instance, claim_taken_domains=False)
                added.append(instance.name)
        return added


def _load_plugin(spec: PluginSpec) -> BasePlugin:
    module = importlib.import_module(spec.module)
    return getattr(module, spec.cls)()


def register_builtin_plugins(registry: PluginRegistry, specs=BUILTIN_PLUGINS) -> None:
    """按声明表注册内置插件并固定功能域绑定"""
    for spec in specs:
        try:
            registry.register(_load_plugin(spec))
            continue
        except Exception as e:
            if spec.required:
                raise
            if spec.fallback is None:
                logger.warning(f"{spec.cls} not available: {e}")
                continue
            logger.warning(f"{spec.cls} not available: {e}, fallback to {spec.fallback.cls}")
        try:
            registry.register(_load_plugin(spec.fallback))
        except Exception as e2:
            if spec.fallback.required:
                raise
            logger.warning(f"{spec.fallback.cls} not available: {e2}")

    for domain, plugin_name in FIXED_DOMAIN_BINDINGS:
        if registry.has(plugin_name):
            registry.bind_domain(domain, plugin_name)
        else:
            logger.warning(f"Cannot bind domain '{domain}' to missing plugin '{plugin_name}'")

    for domain, candidates in PREFERRED_DOMAIN_BINDINGS:
        for plugin_name in candidates:
            if registry.has(plugin_name):
                registry.bind_domain(domain, plugin_name)
                break
        else:
            logger.warning(f"Cannot bind domain '{domain}': none of {candidates} registered")

    logger.info("Built-in plugins registered")


# 兼容旧名称
_register_builtin_plugins = register_builtin_plugins


# 全局插件注册表实例
_global_registry: Optional[PluginRegistry] = None
# FUNC-015 修复：双重检查锁保护 _global_registry 初始化，
# 避免 FastAPI worker / Celery worker / 测试线程并发时重复注册
_global_registry_lock = threading.Lock()


def get_plugin_registry() -> PluginRegistry:
    """获取全局插件注册表（线程安全双重检查锁）"""
    global _global_registry
    if _global_registry is None:
        with _global_registry_lock:
            # 二次检查：另一线程可能在等锁期间已完成初始化
            if _global_registry is None:
                registry = PluginRegistry()
                # 自动注册内置插件（成功后才发布，避免必需插件失败时留下半初始化的单例）
                register_builtin_plugins(registry)
                _global_registry = registry
    return _global_registry
