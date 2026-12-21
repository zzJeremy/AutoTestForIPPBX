"""VoiceFilePage 修复版：fileType 先于 set_input_files；delete 全 tbody + filename 兜底。

RATIONALE: 实测（dbg_fix9）先 set_input_files 再 JS set fileType 时设备报"语音文件上传成功"
但 sys_voice_list 无记录（文件输入被 layui 重渲染清空）；先设 fileType 再选文件则持久化成功。
"""
from __future__ import annotations

import logging

from app.web.exceptions import ElementNotFoundError
from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class VoiceFilePage(PBXPageBase):
    """语音文件配置页（vocConfig：脚本语音/彩铃 两类）。"""

    PAGE_URL = "/pbx/views/baseConfig/vocConfig"
    PAGE_NAME = "语音文件配置"
    MENU_PATH = ["基本配置", "语音文件"]

    SELECTOR_PATH = ("base_config", "voice_file")

    async def upload(self, file_path: str, description: str = "",
                     file_type: str = "3") -> dict:
        """上传语音文件。file_type: 3=脚本语音, 4=彩铃。

        实测顺序敏感：必须先设置 fileType select 再 set_input_files，
        否则 layui 重渲染清空文件输入，设备报成功但未持久化。
        """
        page = self.page
        await self.goto()
        add_btn = page.locator("button:has-text('添加'), .layui-btn:has-text('添加')")
        await add_btn.nth(0).click()
        if hasattr(page, "wait_for_timeout"):
            await page.wait_for_timeout(1500)
        # 1) 先设 fileType
        await page.evaluate(
            """(ft) => {
                 const lay = document.querySelector('.layui-layer') || document;
                 const s = lay.querySelector("select[name='fileType']");
                 if (s) { s.value = ft; s.dispatchEvent(new Event('change', {bubbles: true})); }
               }""", file_type)
        # 2) 描述
        await page.evaluate(
            """(desc) => {
                 const lay = document.querySelector('.layui-layer') || document;
                 const d = lay.querySelector("input[name='description']");
                 if (d) { d.value = desc;
                   d.dispatchEvent(new Event('input', {bubbles: true})); }
               }""", description)
        # 3) 最后选文件
        await page.set_input_files("input[name='file']", file_path)
        if hasattr(page, "wait_for_timeout"):
            await page.wait_for_timeout(500)
        await self.submit_dialog_confirm()
        if hasattr(page, "wait_for_timeout"):
            await page.wait_for_timeout(2500)
        message = await self.read_layer_msg()
        added = "成功" in message and "失败" not in message
        if not added:
            logger.warning("voice file upload may have failed: %s", message)
        return {"file_path": file_path, "message": message,
                "uploaded": added, "description": description,
                "file_type": file_type}

    async def query(self) -> list:
        page = self.page
        await self.goto()
        return await page.evaluate(
            """() => [...document.querySelectorAll('tbody tr')].map(tr => {
                 const anchors = [...tr.querySelectorAll('a')].map(a => ({
                   title: a.title, layevent: a.getAttribute('lay-event')}));
                 return {text: tr.textContent.trim(), anchors};
               })""")

    async def delete(self, name: str) -> dict:
        """按文件名或描述删除语音文件（全 tbody 块搜索）。"""
        page = self.page
        await self.goto()
        clicked = await page.evaluate(
            """(name) => {
                 const needle = name.toLowerCase();
                 for (const tr of document.querySelectorAll('tbody tr')) {
                   const t = tr.textContent.toLowerCase();
                   if (t.includes(needle)) {
                     const a = [...tr.querySelectorAll('a')]
                       .find(x => x.getAttribute('lay-event') === 'delete');
                     if (a) { a.click(); return true; }
                   }
                 }
                 return false;
               }""", name)
        if not clicked:
            raise ElementNotFoundError(name, "voice file row not found")
        if hasattr(page, "wait_for_timeout"):
            await page.wait_for_timeout(1200)
        confirm = await page.evaluate(
            """() => {
                 let hit = 0;
                 for (const b of document.querySelectorAll(
                     '.layui-layer-dialog button, .layui-layer-dialog .layui-btn, .layui-layer-dialog a')) {
                   if (((b.textContent || '').trim() === '确定') && b.offsetParent) {
                     b.click(); hit++;
                   }
                 }
                 return hit;
               }""")
        if not confirm:
            await self.submit_dialog_confirm()
        if hasattr(page, "wait_for_timeout"):
            await page.wait_for_timeout(1500)
        message = await self.read_layer_msg()
        still = await page.evaluate(
            """(name) => [...document.querySelectorAll('tbody tr')]
               .some(tr => tr.textContent.toLowerCase().includes(name.toLowerCase()))""",
            name)
        deleted = not still
        if not deleted:
            logger.warning("voice file delete failed: %s", message)
        return {"name": name, "deleted": deleted, "message": message}
