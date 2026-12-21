"""黑白名单页面对象

2026-11-26 按真实设备（198.51.100.6 升级后固件）DOM 重写：

- 页面为三个区块：号码黑名单 / 号码白名单 / IP黑名单，每块独立
  添加/导出/导入/应用/刪除/清空所有数据/搜索（搜索按钮 id 分别为
  selectBlackNumber / selectWhiteNumber / selectIpNumber）。
- 添加弹层字段：``patternType``（1=全匹配 / 2=左匹配）、
  ``patternNumber``（号码，允许数字/#/*）、``affectSide``（1=主叫 / 2=被叫），
  确认按钮文本"确定"；保存成功提示如"添加黑名单成功"，弹层不自动关闭。
- 行内锚点顺序为 [edit(编辑), delete(删除)]——删除必须按
  ``lay-event='delete'``/文本过滤，否则会命中编辑按钮打开编辑弹层。
- 删除确认弹层按钮 ``.layui-layer-btn0``。
"""

import logging

from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)

# 区块（kind）→ 第 n 个"添加"按钮（DOM 顺序即 黑/白/IP）
_KIND_INDEX = {"black": 0, "white": 1, "ip": 2}
# 搜索按钮 id
_KIND_SEARCH_ID = {
    "black": "selectBlackNumber",
    "white": "selectWhiteNumber",
    "ip": "selectIpNumber",
}
_PATTERN_TYPE = {"full": "1", "left": "2"}
_AFFECT_SIDE = {"caller": "1", "callee": "2"}


class BlackWhiteListPage(PBXPageBase):
    """黑白名单页（路由配置 → 黑白名单）"""

    PAGE_URL = "/pbx/views/routeConfig/BlackAndWhiteList"
    PAGE_NAME = "黑白名单"
    MENU_PATH = ["路由配置", "黑白名单"]

    SELECTOR_PATH = ("route_config", "black_white_list")

    async def add(
        self,
        number: str,
        kind: str = "black",
        pattern_type: str = "left",
        affect_side: str = "caller",
    ) -> dict:
        """添加黑/白名单条目。

        Args:
            number: 匹配号码（数字、#、*）。
            kind: 区块，``black``/``white``/``ip``。
            pattern_type: ``full``（全匹配）/ ``left``（左匹配）。
            affect_side: ``caller``（主叫）/ ``callee``（被叫）。

        Returns:
            {"kind","number","added","message","row_present"}
        """
        if kind not in _KIND_INDEX:
            raise ValueError(f"unknown kind: {kind}")
        await self.goto()
        existed_before = await self._row_present(number)
        idx = _KIND_INDEX[kind]
        await self.page.evaluate(
            """(idx) => {
                 const btns = [...document.querySelectorAll("button, .layui-btn")]
                   .filter((b) => /^添加$/.test((b.innerText || "").trim()));
                 if (!btns[idx]) throw new Error("add button not found: " + idx);
                 btns[idx].click();
               }""",
            idx,
        )
        await self.page.wait_for_timeout(1000)
        ptype = _PATTERN_TYPE.get(pattern_type, str(pattern_type))
        aside = _AFFECT_SIDE.get(affect_side, str(affect_side))
        await self.page.fill(self.page_sel["pattern_number"], number)
        # select 值需经 change 事件让 layui form 感知
        await self.page.evaluate(
            """([ptype, aside]) => {
                 const lay = document.querySelector(".layui-layer");
                 if (!lay) throw new Error("add dialog not open");
                 const pt = lay.querySelector("select[name='patternType']");
                 const as = lay.querySelector("select[name='affectSide']");
                 if (pt) { pt.value = ptype; pt.dispatchEvent(new Event("change", { bubbles: true })); }
                 if (as) { as.value = aside; as.dispatchEvent(new Event("change", { bubbles: true })); }
               }""",
            [ptype, aside],
        )
        await self.page.click(self.page_sel["confirm_btn"], timeout=5000)
        await self.page.wait_for_timeout(1500)
        message = await self.page.evaluate(
            """() => [...document.querySelectorAll(".layui-layer-msg, .layui-layer-dialog .layui-layer-content")]
                 .map((e) => (e.innerText || "").trim()).filter(Boolean).join(" | ")"""
        )
        # 成功后弹层不自动关闭——统一关闭再返回
        await self.page.evaluate(
            """() => { const c = document.querySelector(".layui-layer .layui-layer-close");
                 if (c) c.click(); }"""
        )
        await self.page.wait_for_timeout(600)
        # 重新加载并搜索对应区块，避免把弹层关闭前的 stale DOM 当作回读。
        await self.query(kind)
        row_present = await self._wait_for(
            lambda: self._row_present(number), timeout=8
        )
        readback = {"number": number, "found": row_present}
        # “已存在”会同时满足 row_present 与失败提示，必须显式排除。
        added = row_present and not existed_before and "失败" not in message
        if not added:
            logger.warning(f"black/white list add may have failed: {message}")
        else:
            logger.info(f"black/white list added: kind={kind}, number={number}, msg={message}")
        return {
            "kind": kind,
            "number": number,
            "added": added,
            "message": message,
            "row_present": row_present,
            "existed_before": existed_before,
            "readback": readback,
        }

    async def _row_present(self, number: str) -> bool:
        return bool(
            await self.page.evaluate(
                """(num) => [...document.querySelectorAll("tbody tr")]
                      .some((tr) => [...tr.querySelectorAll("td")]
                        .some((td) => (td.innerText || '').trim() === num))""",
                number,
            )
        )

    async def query(self, kind: str = "black") -> list[dict]:
        """按区块查询（点击对应搜索按钮后读取表格）"""
        if kind not in _KIND_SEARCH_ID:
            raise ValueError(f"unknown kind: {kind}")
        await self.goto()
        await self.page.click(f"#{_KIND_SEARCH_ID[kind]}", timeout=5000)
        await self.page.wait_for_timeout(1500)
        return await self.get_table_data()

    async def delete(self, number: str) -> dict:
        """删除匹配号码所在行（跨三个区块查找），并验证删除生效"""
        await self.goto()
        if not await self.click_row_action(number, "删除"):
            logger.warning(f"black/white list row not found for delete: {number}")
            return {"number": number, "deleted": False, "reason": "notfound"}
        await self.page.wait_for_timeout(500)
        await self._click_first(
            self.common_sel["layer_confirm_btn"], label="black/white list delete confirm"
        )
        await self.page.wait_for_load_state("networkidle")

        async def row_absent() -> bool:
            return (await self._row_present(number)) is False

        gone = await self._wait_for(row_absent, timeout=8)
        readback = {"number": number, "found": await self._row_present(number)}
        logger.info(f"black/white list deleted: number={number}, gone={gone}")
        return {"number": number, "deleted": gone, "readback": readback}

    async def delete_all(self) -> dict:
        """删除所有黑白名单条目（清理场景，供 scenarios.cleanup_all 调用）"""
        await self.goto()
        return await self._delete_all_rows_via_delete(
            value_js="""() => {
                 for (const tr of document.querySelectorAll("tbody tr")) {
                   const cell = [...tr.querySelectorAll("td")]
                     .map((td) => (td.innerText || '').trim()).find(Boolean);
                   if (cell) return cell;
                 }
                 return "";
               }"""
        )
