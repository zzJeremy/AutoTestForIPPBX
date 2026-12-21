"""LayUI 表格组件封装"""
import logging
from typing import Optional

from app.web.exceptions import LayUIRenderError

logger = logging.getLogger(__name__)


class LayTable:
    """LayUI 表格组件封装"""

    def __init__(self, page, common_selectors: dict):
        self.page = page
        self.sel = common_selectors

    async def wait_rendered(self, timeout: int = 15000) -> None:
        try:
            await self.page.wait_for_selector(
                ".layui-table-body tr", timeout=timeout
            )
        except Exception as e:
            raise LayUIRenderError(f"Table not rendered: {e}") from e

    async def get_headers(self) -> list[str]:
        """从 .layui-table-header th 提取列名（单次 JS evaluate，避免逐元素往返）。"""
        try:
            headers = await self.page.evaluate(
                "() => Array.from(document.querySelectorAll("
                "'.layui-table-header th:not(.layui-table-patch)'))"
                ".map((th) => (th.textContent || '').trim())"
            )
            if isinstance(headers, list):
                return [str(item or "") for item in headers]
        except Exception:
            pass
        headers: list[str] = []
        ths = await self.page.query_selector_all(
            ".layui-table-header th:not(.layui-table-patch)"
        )
        for th in ths:
            text = await th.text_content()
            headers.append(text.strip() if text else "")
        return headers

    async def get_all_data(self, max_pages: int = 50) -> list[dict]:
        """遍历所有分页，返回完整数据"""
        all_rows: list[dict] = []
        headers = await self.get_headers()
        for _ in range(max_pages):
            rows = await self._get_current_page_rows(headers)
            all_rows.extend(rows)
            if not await self._goto_next_page():
                break
        return all_rows

    async def _get_current_page_rows(self, headers: list[str]) -> list[dict]:
        # 单次 JS evaluate 取整页单元格：原逐 td Playwright 往返在 20+ 行表上
        # 需 5-16s，是 Web 用例主要固定开销之一。
        try:
            raw_rows = await self.page.evaluate(
                "() => Array.from(document.querySelectorAll('.layui-table-body tr'))"
                ".map((tr) => Array.from(tr.querySelectorAll('td'))"
                ".map((td) => (td.textContent || '').trim()))"
            )
            if isinstance(raw_rows, list):
                out: list[dict] = []
                for cells in raw_rows:
                    if not isinstance(cells, list):
                        continue
                    row: dict = {}
                    for i, value in enumerate(cells):
                        key = headers[i] if i < len(headers) else f"col_{i}"
                        row[key] = str(value or "")
                    out.append(row)
                return out
        except Exception:
            pass
        rows: list[dict] = []
        trs = await self.page.query_selector_all(".layui-table-body tr")
        for tr in trs:
            tds = await tr.query_selector_all("td")
            row: dict = {}
            for i, td in enumerate(tds):
                key = headers[i] if i < len(headers) else f"col_{i}"
                text = await td.text_content()
                row[key] = text.strip() if text else ""
            rows.append(row)
        return rows

    async def _goto_next_page(self) -> bool:
        try:
            next_btn = await self.page.query_selector(self.sel["page_next"])
            if not next_btn:
                return False
            cls = await next_btn.get_attribute("class") or ""
            if "layui-disabled" in cls:
                return False
            await next_btn.click()
            try:
                await self.page.wait_for_load_state("networkidle", timeout=1200)
            except Exception:
                pass
            return True
        except Exception:
            return False

    async def find_row(self, key_field: str, value: str,
                        max_pages: int = 50) -> Optional[dict]:
        """跨页定位包含 key_field=value 的行"""
        headers = await self.get_headers()
        rows = await self._get_current_page_rows(headers)
        for r in rows:
            if r.get(key_field) == value:
                return r
        for _ in range(max_pages):
            if not await self._goto_next_page():
                break
            rows = await self._get_current_page_rows(headers)
            for r in rows:
                if r.get(key_field) == value:
                    return r
        return None

    async def click_row_action(self, row_value: str, action_text: str,
                                key_field: str = "号码") -> bool:
        """点击某行的操作按钮（编辑/删除等）

        通过 has-text 定位行 → 在行内查找按钮
        """
        # 先尝试当前页定位
        cell = await self.page.query_selector(
            f".layui-table-body tr:has-text('{row_value}') "
            f"td a:has-text('{action_text}')"
        )
        if cell:
            await cell.click()
            return True

        # JS 兜底：操作锚点常为 icon-only（空 innerText），仅 title/lay-event 可辨。
        # 匹配优先级：可见文本 == action_text > title == action_text >
        # lay-event ∈ {delete,del,btnDel}（仅当 action_text 为“删除”时）。
        events = {"删除": ["delete", "del", "btnDel"]}
        js = """(args) => {
              const [rowValue, actionText, events] = args;
              const evset = events[actionText] || [];
              for (const tr of document.querySelectorAll('.layui-table-body tr')) {
                if (!tr.textContent.includes(rowValue)) continue;
                const anchors = [...tr.querySelectorAll('a')];
                const pick = (pred) => anchors.find(pred);
                const a = pick(x => ((x.textContent || '').trim() === actionText))
                       || pick(x => (x.title || '') === actionText)
                       || (evset.length
                            ? pick(x => evset.includes(x.getAttribute('lay-event') || ''))
                            : null);
                if (a && a.offsetParent !== null) { a.click(); return true; }
                if (a) { a.click(); return true; }
              }
              return false;
            }"""
        if hasattr(self.page, "evaluate"):
            try:
                hit = await self.page.evaluate(js, [row_value, action_text, events])
                if hit:
                    return True
            except Exception as e:  # noqa: BLE001 - 兜底路径，失败回退跨页查找
                logger.debug("click_row_action JS fallback failed: %s", e)

        # 跨页查找
        await self.get_headers()
        for _ in range(50):
            if not await self._goto_next_page():
                break
            cell = await self.page.query_selector(
                f".layui-table-body tr:has-text('{row_value}') "
                f"td a:has-text('{action_text}')"
            )
            if cell:
                await cell.click()
                return True
        if hasattr(self.page, "evaluate"):
            try:
                hit = await self.page.evaluate(js, [row_value, action_text, events])
                if hit:
                    return True
            except Exception as e:  # noqa: BLE001
                logger.debug("click_row_action JS fallback failed: %s", e)
        return False

    async def get_row_count(self) -> int:
        """获取当前页行数"""
        trs = await self.page.query_selector_all(".layui-table-body tr")
        return len(trs)
