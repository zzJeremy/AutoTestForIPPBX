"""环路中继页面对象"""
import logging

from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class TrunkFxoPage(PBXPageBase):
    """环路中继页（中继配置 → 环路中继）"""

    PAGE_URL = "/pbx/views/trunkConfig/trunkFxo"
    PAGE_NAME = "环路中继"
    MENU_PATH = ["中继配置", "环路中继局向"]

    SELECTOR_PATH = ("trunk_config", "trunk_fxo")

    async def add(self, name: str, port: str, answer_mode: str = "auto",
                  caller_id_mode: str = "FSK", answer_number: str = "") -> dict:
        """添加环路中继

        Args:
            name: 中继名称
            port: 端口号（如 "1-0"）
            answer_mode: 应答模式（auto/manual）
            caller_id_mode: 主叫识别模式（FSK/DTMF）
            answer_number: 应答号码
        """
        await self.goto()
        await self.page.click(self.page_sel["add_btn"])
        fields: dict = {
            "trunkName": name,
            "port": port,
            "answerMode": {"select": answer_mode},
            "callerIdMode": {"select": caller_id_mode},
        }
        if answer_number:
            fields["answerNumber"] = answer_number
        await self.fill_form(fields)
        await self._save_layer()
        logger.info(f"FXO trunk added: {name}")
        return {
            "name": name,
            "port": port,
            "answer_mode": answer_mode,
            "caller_id_mode": caller_id_mode,
            "added": True,
        }

    async def delete(self, name: str) -> dict:
        """删除指定环路中继"""
        await self._click_row_action_confirmed(name, "删除")
        logger.info(f"FXO trunk deleted: {name}")
        return {"name": name, "deleted": True}

    async def query(self) -> list[dict]:
        """查询环路中继"""
        return await self._query_table(via_menu=False)

    async def delete_all(self) -> dict:
        """删除所有环路中继（清理场景）"""
        return await self._delete_all_rows_by_cell()
