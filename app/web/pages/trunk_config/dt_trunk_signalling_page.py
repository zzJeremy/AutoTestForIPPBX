"""数字中继信令页面对象"""
import logging

from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class DtTrunkSignallingPage(PBXPageBase):
    """数字中继信令页（中继配置 → 数字中继信令）"""

    PAGE_URL = "/pbx/views/trunkConfig/DtTrunkSignalling"
    PAGE_NAME = "数字中继信令"
    MENU_PATH = ["中继配置", "数字中继信令"]

    SELECTOR_PATH = ("trunk_config", "dt_trunk_signalling")

    async def _add_office(self, fields: dict) -> None:
        """三种局向共用：打开添加弹层 → 填表 → 保存。"""
        await self.goto()
        await self.page.click(self.page_sel["add_btn"])
        await self.fill_form(fields)
        await self._save_layer()

    async def add_ss7_office(self, opc: str, dpc: str,
                             cic_group: str) -> dict:
        """添加 SS7 局向

        Args:
            opc: 源信令点编码
            dpc: 目的信令点编码
            cic_group: 电路群名称
        """
        await self._add_office({
            "signallingType": {"select": "SS7"},
            "opc": opc,
            "dpc": dpc,
            "cicGroup": {"select": cic_group},
        })
        logger.info(f"SS7 office added: opc={opc}, dpc={dpc}")
        return {"opc": opc, "dpc": dpc, "cic_group": cic_group, "added": True}

    async def add_pri_office(self, name: str, signalling: str,
                              link_type: str) -> dict:
        """添加 PRI 局向

        Args:
            name: 局向名称
            signalling: 信令类型（如 PRI/PRA）
            link_type: 链路类型
        """
        await self._add_office({
            "signallingType": {"select": "PRI"},
            "officeName": name,
            "signalling": {"select": signalling},
            "linkType": {"select": link_type},
        })
        logger.info(f"PRI office added: {name}")
        return {"name": name, "signalling": signalling, "link_type": link_type, "added": True}

    async def add_ss1_office(self, name: str, direction: str,
                              dl_type: str) -> dict:
        """添加 SS1 局向

        Args:
            name: 局向名称
            direction: 方向（incoming/outgoing/two-way）
            dl_type: 数字链路类型
        """
        await self._add_office({
            "signallingType": {"select": "SS1"},
            "officeName": name,
            "direction": {"select": direction},
            "dlType": {"select": dl_type},
        })
        logger.info(f"SS1 office added: {name}")
        return {"name": name, "direction": direction, "dl_type": dl_type, "added": True}

    async def query(self) -> list[dict]:
        """查询数字中继信令"""
        return await self._query_table(via_menu=False)

    async def delete(self, name: str) -> dict:
        """删除指定局向"""
        await self._click_row_action_confirmed(name, "删除")
        logger.info(f"DT trunk signalling deleted: {name}")
        return {"name": name, "deleted": True}

    async def delete_all(self) -> dict:
        """删除所有数字中继信令（清理场景）"""
        return await self._delete_all_rows_by_cell()
