"""数据备份恢复页面对象"""
import logging

from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class DataRecoveryPage(PBXPageBase):
    """数据备份恢复页（设备维护 → 数据备份恢复）"""

    PAGE_URL = "/pbx/views/maintenanceManage/DataRecovery"
    PAGE_NAME = "数据备份恢复"
    MENU_PATH = ["设备维护", "数据备份恢复"]

    SELECTOR_PATH = ("maintenance", "data_recovery")

    async def backup(self) -> dict:
        """备份数据，返回备份文件路径"""
        await self.goto()
        await self.page.click(self.page_sel["backup_btn"])
        await self.page.wait_for_load_state("networkidle")
        # 备份成功后通常出现提示信息
        file_path = await self._read_backup_path()
        logger.info(f"Data backed up: {file_path}")
        return {"file_path": file_path, "backed_up": True}

    async def _read_backup_path(self) -> str:
        """读取备份文件路径提示"""
        try:
            elem = await self.page.query_selector(
                ".layui-layer-msg, .backup-path, .result-tip"
            )
            if elem:
                text = await elem.text_content()
                return text.strip() if text else ""
        except Exception:
            pass
        return ""

    async def restore(self, file_path: str) -> dict:
        """从指定文件恢复数据"""
        await self.goto()
        await self.page.set_input_files(self.page_sel["file_input"], file_path)
        await self.page.click(self.page_sel["restore_btn"])
        # 确认恢复弹窗
        await self.handle_layer_dialog("confirm")
        await self.page.wait_for_load_state("networkidle")
        logger.info(f"Data restored from: {file_path}")
        return {"file_path": file_path, "restored": True}

    async def auto_backup_enable(self, enable: bool, time: str = "") -> dict:
        """启用/禁用自动备份，并设置备份时间"""
        await self.goto()
        fields: dict = {
            "autoBackup": {"switch": enable},
        }
        if time:
            fields["backupTime"] = time
        await self.fill_form(fields)
        logger.info(f"Auto backup set: enable={enable}, time={time}")
        return {"auto_backup": enable, "time": time}

    async def query(self) -> dict:
        """查询备份状态信息"""
        await self.goto()
        status = await self._read_config_items(".layui-card-body .status-item, .info-item")
        if not status:
            status = await self._read_status_from_table()
        return status

    async def _read_status_from_table(self) -> dict:
        """从表格读取备份记录"""
        rows = await self.get_table_data()
        return {"records": rows} if rows else {}
