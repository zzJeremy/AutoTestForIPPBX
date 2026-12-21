"""PBX 左侧菜单导航封装"""
import asyncio
import logging

from app.web.exceptions import ElementNotFoundError

logger = logging.getLogger(__name__)


# LayUI 左侧菜单容器选择器（用于限定 text= 选择器的作用域，
# 避免匹配到页面其他区域的同名文本）
_MENU_CONTAINER = "#div_menu, .layui-side, .layadmin-side, nav"


class LayMenu:
    """PBX 左侧菜单导航封装（基于 LayUI a[data-title] / dt 结构）"""

    def __init__(self, page, common_selectors: dict):
        self.page = page
        self.sel = common_selectors
        # 记录已展开的一级菜单，避免重复点击
        self._expanded: set[str] = set()

    async def has_menu_dom(self) -> bool:
        """探测当前文档是否存在菜单 DOM（a[data-title] 且含容器）。

        直接 page.goto 到内容页 URL 时整个文档只有内容没有侧边栏，
        此时菜单导航必然失败，调用方应先回主框架恢复菜单。
        """
        try:
            return bool(
                await self.page.evaluate(
                    """() => {
                        if (!document.querySelector('#div_menu, .layui-side')) return false;
                        return document.querySelectorAll('a[data-title]').length > 0;
                    }"""
                )
            )
        except Exception:
            return False

    async def navigate(self, menu_path: list[str]) -> None:
        """
        按层级点击菜单：["基本配置", "网络配置"]
        - 第一项为一级菜单，需展开
        - 后续项为子菜单，点击进入

        OCR Suggestion #21 修复：每次导航前清空 _expanded 缓存，
        防止页面重载（reload/goto）后菜单实际已折叠但缓存仍标记为已展开，
        导致后续 _expand_top_menu 直接跳过展开逻辑而点击失败。
        """
        if not menu_path:
            raise ValueError("menu_path empty")
        # 检测页面是否发生过重载（URL 变化或 DOM 重建后 _expanded 可能失效）
        # 保守策略：每次 navigate 调用都视为可能发生了重载，重置缓存
        self._expanded.clear()
        # 1. 展开第一级
        # 2026-11-25 实测（198.51.100.6 升级后固件）：菜单为扁平结构，
        # 一级分组 dt 无文本不可点击，所有页面均为 a[data-title] 直达链接。
        # 因此一级点击失败时降级为 warning，只要子项可达即继续导航。
        try:
            # 先快速探测一级标题是否真实存在（扁平菜单的分组 dt 无文本），
            # 不存在则直接跳过，避免 4 个选择器 × 8s 的无效等待。
            top_exists = await self.page.evaluate(
                """(title) => {
                    const dts = Array.from(document.querySelectorAll(
                        '#div_menu dt, .layui-side dt, dt'));
                    for (const dt of dts) {
                        if ((dt.textContent || '').trim().includes(title)) return true;
                    }
                    const tops = Array.from(document.querySelectorAll(
                        '#div_menu a[data-title], .layui-side a[data-title], a[data-title]'));
                    for (const a of tops) {
                        if ((a.getAttribute('data-title') || '').trim() === title) return true;
                    }
                    return false;
                }""",
                menu_path[0],
            )
            if top_exists:
                await self._click_menu_item(menu_path[0], is_top_level=True)
            else:
                logger.debug(
                    f"Top menu '{menu_path[0]}' absent in flat menu, skipping"
                )
        except ElementNotFoundError as e:
            logger.warning(
                f"Top menu '{menu_path[0]}' not clickable (flat menu layout?), "
                f"falling back to direct sub-item navigation: {e}"
            )
        # 2. 点击后续子菜单
        parent = menu_path[0]
        for item in menu_path[1:]:
            await self._click_menu_item(item, is_top_level=False, parent=parent)
            parent = item

    def _build_selectors(self, title: str, is_top_level: bool = False) -> list[str]:
        """构建多个候选选择器，按优先级排列

        OCR Suggestion #22 修复：原 `text='{title}'` 会全局匹配页面任意位置
        的同名文本（如表格内容、按钮文字），可能点击到错误元素。改为限定
        在菜单容器范围内匹配，避免误点击。
        """
        selectors = []
        if is_top_level:
            selectors.extend([
                f"dt:has-text('{title}')",
                f"a[data-title='{title}']",
                f"li > a[data-title='{title}']",
                # 限定 text= 选择器在菜单容器范围内匹配
                f"{_MENU_CONTAINER} >> text='{title}'",
            ])
        else:
            selectors.extend([
                f"dd a[data-title='{title}']",
                f"li a[data-title='{title}']",
                f"a[data-title='{title}']",
                f"{_MENU_CONTAINER} >> text='{title}'",
            ])
        return selectors

    async def _js_click_by_title(self, title: str) -> bool:
        """扁平菜单兜底：按 data-title 直接 JS 点击（元素可能被折叠隐藏）。

        2026-11-25 实测：升级后 PBX 菜单为扁平结构，分组折叠时
        Playwright visible 等待会失败；JS click 不要求可见性，
        只要元素存在即可触发 LayUI 路由。
        """
        ok = await self.page.evaluate(
            """(title) => {
                const els = document.querySelectorAll(
                    '#div_menu a[data-title], .layui-side a[data-title], a[data-title]');
                for (const el of els) {
                    if ((el.getAttribute('data-title') || '').trim() === title) {
                        el.click();
                        return true;
                    }
                }
                return false;
            }""",
            title,
        )
        return bool(ok)

    async def _try_js_click(self, title: str) -> bool:
        """JS 点击命中后等待 networkidle；失败/异常返回 False。"""
        try:
            if not await self._js_click_by_title(title):
                return False
            try:
                await self.page.wait_for_load_state("networkidle", timeout=1200)
            except Exception:
                pass
            return True
        except Exception as e:
            logger.debug(f"JS click failed for '{title}': {e}")
            return False

    async def _expand_top_menu(self, title: str) -> None:
        """展开一级菜单（如果尚未展开）"""
        if title in self._expanded:
            return
        selectors = self._build_selectors(title, is_top_level=True)
        for selector in selectors:
            try:
                elem = await self.page.wait_for_selector(
                    selector, timeout=5000, state="visible"
                )
                if elem is None:
                    continue
                await elem.click()
                await asyncio.sleep(0.3)
                self._expanded.add(title)
                logger.debug(f"Top menu '{title}' expanded via {selector}")
                return
            except Exception as e:
                # OCR Suggestion #23 修复：原 bare except 静默吞掉所有错误，
                # 包括 Playwright 异常、JS 错误、超时等。改为 DEBUG 级别记录，
                # 便于排查菜单点击失败问题时定位根因。
                logger.debug(f"Selector '{selector}' failed for '{title}': {e}")
                continue

    async def _click_menu_item(
        self, title: str, is_top_level: bool = False, parent: str | None = None
    ) -> None:
        """点击菜单项，带重试和父菜单展开逻辑

        2026-11-25 实测：升级后 PBX 菜单分组默认折叠，a[data-title] 在 DOM
        中存在但不可见，Playwright visible 等待会逐个超时（4×8s）。改为
        JS 点击优先（data-title 精确匹配，不受可见性限制），Playwright
        选择器仅作为 JS 未命中时的兜底，且等待时间缩短为 3s。
        """
        # 1) JS 直点：data-title 精确匹配
        if await self._try_js_click(title):
            logger.debug(f"Menu '{title}' clicked via JS (data-title match)")
            if is_top_level:
                self._expanded.add(title)
            return

        # 2) Playwright 兜底（元素存在但 data-title 属性缺失等场景）
        max_attempts = 2 if not is_top_level and parent else 1
        last_err: Exception | None = None

        for attempt in range(1, max_attempts + 1):
            selectors = self._build_selectors(title, is_top_level)
            for selector in selectors:
                try:
                    elem = await self.page.wait_for_selector(
                        selector, timeout=3000, state="visible"
                    )
                    if elem is None:
                        continue
                    await elem.click()
                    try:
                        await self.page.wait_for_load_state("networkidle", timeout=1200)
                    except Exception as le:
                        # OCR Suggestion #23 修复：记录 networkidle 超时日志
                        logger.debug(f"networkidle wait timed out after clicking '{title}': {le}")
                    logger.debug(
                        f"Menu '{title}' clicked via selector: {selector} (attempt {attempt})"
                    )
                    if is_top_level:
                        self._expanded.add(title)
                    return
                except Exception as e:
                    last_err = e
                    # OCR Suggestion #23 修复：记录每个选择器失败的具体原因
                    logger.debug(f"Selector '{selector}' failed for '{title}' (attempt {attempt}): {e}")
                    continue

            if attempt < max_attempts and parent:
                logger.info(
                    f"Sub-menu '{title}' not found, expanding parent '{parent}' for retry"
                )
                try:
                    await self._expand_top_menu(parent)
                    await asyncio.sleep(0.5)
                except Exception as e:
                    logger.warning(f"Failed to expand parent '{parent}': {e}")

        # 扁平菜单兜底：Playwright 选择器全部失败时，按 data-title 直接 JS 点击。
        if await self._try_js_click(title):
            logger.debug(f"Menu '{title}' clicked via JS fallback")
            return

        raise ElementNotFoundError(
            " | ".join(self._build_selectors(title, is_top_level)),
            f"menu {title}",
        ) from last_err

    async def menu_exists(self, title: str) -> bool:
        elem = await self.page.query_selector(f"a[data-title='{title}']")
        return elem is not None

    async def list_top_menus(self) -> list[str]:
        """列出所有一级菜单标题"""
        items = await self.page.query_selector_all(
            f"{self.sel['menu_container']} > li > a[data-title]"
        )
        titles: list[str] = []
        for a in items:
            t = await a.get_attribute("data-title")
            if t:
                titles.append(t)
        return titles

    async def list_sub_menus(self, parent_title: str) -> list[str]:
        """列出指定一级菜单下的子菜单"""
        items = await self.page.query_selector_all(
            f"li:has(> a[data-title='{parent_title}']) "
            f"dd a[data-title]"
        )
        titles: list[str] = []
        for a in items:
            t = await a.get_attribute("data-title")
            if t:
                titles.append(t)
        return titles
