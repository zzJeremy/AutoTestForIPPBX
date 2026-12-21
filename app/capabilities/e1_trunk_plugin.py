"""
E1 数字中继能力插件
注入 LOS/RAI/AIS 告警、查询链路状态

说明：
  本期不进行数字中继信令仿真（SS7/PRI/R2/FXO）。
  数字中继测试方式：被测 IPPBX 与配合设备实际对接数字中继后，
  测试平台通过 SipTerminal 拨打对应字冠占用中继，验证正常接续
  与异常流程（拨打空号、振铃中途挂机等）。
  本插件仅负责 E1 链路层的告警注入与状态查询。
"""

import logging
from typing import Any, Optional

from app.capabilities.base_plugin import BasePlugin

logger = logging.getLogger(__name__)


class E1TrunkPlugin(BasePlugin):
    """
    E1 数字中继插件。
    用于 E1 链路测试，支持告警注入和链路状态查询。

    本期不包含数字中继信令仿真；F302-F305 的呼叫流程通过
    SipTerminal 拨打字冠占用中继完成，由测试用例编排。
    """

    def __init__(self):
        self._links: dict[str, dict] = {}  # link_id -> state

    @property
    def name(self) -> str:
        return "E1Trunk"

    @property
    def description(self) -> str:
        return "E1 数字中继：告警注入、链路状态查询"

    @property
    def supported_domains(self) -> list[str]:
        return ["alarm", "trunk"]

    @property
    def supported_actions(self) -> list[str]:
        return [
            "inject_alarm",
            "clear_alarm",
            "check_link_status",
            "check_alarm",
            "get_alarms",
        ]

    async def setup(self, **kwargs):
        """初始化"""
        logger.info("E1TrunkPlugin: Initialized")

    async def teardown(self):
        """清理"""
        self._links.clear()
        logger.info("E1TrunkPlugin: Cleaned up")

    _HANDLERS: dict[str, str] = {
        "inject_alarm": "_inject_alarm",
        "clear_alarm": "_clear_alarm",
        "check_link_status": "_check_link_status",
        "check_alarm": "_check_alarm",
        "get_alarms": "_get_alarms",
    }

    async def execute(self, action: str, **kwargs) -> Any:
        """执行动作"""
        method_name = self._HANDLERS.get(action)
        if not method_name:
            raise ValueError(f"Unsupported action: {action}")
        return await getattr(self, method_name)(**kwargs)

    async def _inject_alarm(
        self,
        link_id: str,
        alarm_type: str,
        duration: int = 0,
        **kwargs,
    ) -> dict:
        """
        注入告警

        Args:
            link_id: 链路 ID
            alarm_type: 告警类型 (LOS/RAI/AIS/LOF/CRC)
            duration: 持续时间(秒)，0 表示持续
        """
        valid_types = ["LOS", "RAI", "AIS", "LOF", "CRC", "SLIP"]
        alarm_type = alarm_type.upper()

        if alarm_type not in valid_types:
            logger.warning(f"E1Trunk: Unknown alarm type: {alarm_type}, valid: {valid_types}")

        # 记录告警状态
        self._links[link_id] = {
            "alarm_type": alarm_type,
            "active": True,
            "duration": duration,
        }

        logger.info(f"E1Trunk: Injected {alarm_type} alarm on {link_id}")

        return {
            "link_id": link_id,
            "alarm_type": alarm_type,
            "injected": True,
            "duration": duration,
        }

    async def _clear_alarm(
        self,
        link_id: str,
        alarm_type: Optional[str] = None,
        **kwargs,
    ) -> dict:
        """
        清除告警

        Args:
            link_id: 链路 ID
            alarm_type: 告警类型，None 表示清除所有
        """
        if link_id in self._links:
            self._links[link_id]["active"] = False
            cleared_type = self._links[link_id].get("alarm_type", "unknown")
        else:
            cleared_type = alarm_type or "all"

        logger.info(f"E1Trunk: Cleared alarm on {link_id}")

        return {
            "link_id": link_id,
            "alarm_type": cleared_type,
            "cleared": True,
        }

    async def _check_link_status(
        self,
        link_id: str,
        **kwargs,
    ) -> dict:
        """
        检查链路状态

        Returns:
            {"link_id": str, "state": "up"|"down", "alarm": str|None}
        """
        link_state = self._links.get(link_id, {})

        if link_state.get("active"):
            return {
                "link_id": link_id,
                "state": "down",
                "alarm": link_state.get("alarm_type"),
            }

        return {
            "link_id": link_id,
            "state": "up",
            "alarm": None,
        }

    async def _check_alarm(
        self,
        link_id: str,
        alarm_type: str,
        **kwargs,
    ) -> dict:
        """
        检查特定告警是否存在

        Args:
            link_id: 链路 ID
            alarm_type: 期望的告警类型
        """
        link_state = self._links.get(link_id, {})

        active = link_state.get("active", False)
        current_type = link_state.get("alarm_type", "")

        return {
            "link_id": link_id,
            "alarm_type": alarm_type,
            "found": active and current_type.upper() == alarm_type.upper(),
            "current_alarm": current_type if active else None,
        }

    async def _get_alarms(
        self,
        link_id: Optional[str] = None,
        **kwargs,
    ) -> dict:
        """
        获取告警列表

        Args:
            link_id: 链路 ID，None 表示所有链路
        """
        if link_id:
            state = self._links.get(link_id, {})
            alarms = []
            if state.get("active"):
                alarms.append({
                    "link_id": link_id,
                    "alarm_type": state.get("alarm_type"),
                    "active": True,
                })
            return {"alarms": alarms, "total": len(alarms)}

        # 获取所有活跃告警
        alarms = []
        for lid, state in self._links.items():
            if state.get("active"):
                alarms.append({
                    "link_id": lid,
                    "alarm_type": state.get("alarm_type"),
                    "active": True,
                })

        return {"alarms": alarms, "total": len(alarms)}
