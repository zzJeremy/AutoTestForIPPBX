"""
SIP 中继能力插件
模拟对端中继响应，用于出局呼叫测试
"""

import asyncio
import logging
from typing import Any, Optional

from app.capabilities.base_plugin import BasePlugin

logger = logging.getLogger(__name__)


class SipTrunkPlugin(BasePlugin):
    """
    SIP 中继插件。
    模拟对端 SIP 中继行为，用于出局呼叫测试。
    """

    def __init__(self):
        self._trunks: dict[str, dict] = {}  # trunk_id -> config
        self._calls: dict[str, dict] = {}   # call_id -> state

    @property
    def name(self) -> str:
        return "SipTrunk"

    @property
    def description(self) -> str:
        return "SIP 中继：模拟对端中继响应、出局呼叫测试"

    @property
    def supported_domains(self) -> list[str]:
        return ["trunk"]

    @property
    def supported_actions(self) -> list[str]:
        return [
            "configure",
            "start_responder",
            "stop_responder",
            "check_trunk_status",
            "simulate_outbound",
            "simulate_inbound",
            "get_call_stats",
        ]

    async def setup(self, **kwargs):
        """初始化"""
        logger.info("SipTrunkPlugin: Initialized")

    async def teardown(self):
        """清理"""
        self._trunks.clear()
        self._calls.clear()
        logger.info("SipTrunkPlugin: Cleaned up")

    _HANDLERS: dict[str, str] = {
        "configure": "_configure",
        "start_responder": "_start_responder",
        "stop_responder": "_stop_responder",
        "check_trunk_status": "_check_trunk_status",
        "simulate_outbound": "_simulate_outbound",
        "simulate_inbound": "_simulate_inbound",
        "get_call_stats": "_get_call_stats",
    }

    async def execute(self, action: str, **kwargs) -> Any:
        """执行动作"""
        method_name = self._HANDLERS.get(action)
        if not method_name:
            raise ValueError(f"Unsupported action: {action}")
        return await getattr(self, method_name)(**kwargs)

    async def _configure(
        self,
        trunk_id: str,
        remote_host: str,
        remote_port: int = 5060,
        local_port: int = 5080,
        prefix: str = "",
        **kwargs,
    ) -> dict:
        """
        配置 SIP 中继

        Args:
            trunk_id: 中继 ID
            remote_host: 对端地址
            remote_port: 对端端口
            local_port: 本地端口
            prefix: 号码前缀
        """
        self._trunks[trunk_id] = {
            "remote_host": remote_host,
            "remote_port": remote_port,
            "local_port": local_port,
            "prefix": prefix,
            "active": False,
        }

        logger.info(f"SipTrunk: Configured trunk {trunk_id} -> {remote_host}:{remote_port}")
        return {
            "trunk_id": trunk_id,
            "configured": True,
            "remote": f"{remote_host}:{remote_port}",
        }

    async def _start_responder(
        self,
        trunk_id: str,
        **kwargs,
    ) -> dict:
        """
        启动中继响应器（模拟对端）

        Args:
            trunk_id: 中继 ID
        """
        trunk = self._trunks.get(trunk_id)
        if not trunk:
            raise ValueError(f"Trunk not configured: {trunk_id}")

        trunk["active"] = True
        logger.info(f"SipTrunk: Started responder for {trunk_id}")

        return {
            "trunk_id": trunk_id,
            "status": "started",
        }

    async def _stop_responder(
        self,
        trunk_id: str,
        **kwargs,
    ) -> dict:
        """停止中继响应器"""
        trunk = self._trunks.get(trunk_id)
        if trunk:
            trunk["active"] = False

        logger.info(f"SipTrunk: Stopped responder for {trunk_id}")
        return {
            "trunk_id": trunk_id,
            "status": "stopped",
        }

    async def _check_trunk_status(
        self,
        trunk_id: str,
        **kwargs,
    ) -> dict:
        """检查中继状态"""
        trunk = self._trunks.get(trunk_id)
        if not trunk:
            return {
                "trunk_id": trunk_id,
                "status": "not_found",
            }

        return {
            "trunk_id": trunk_id,
            "status": "active" if trunk.get("active") else "inactive",
            "remote": f"{trunk['remote_host']}:{trunk['remote_port']}",
        }

    async def _simulate_outbound(
        self,
        trunk_id: str,
        caller: str,
        callee: str,
        duration: int = 10,
        result: str = "success",
        **kwargs,
    ) -> dict:
        """
        模拟出局呼叫

        Args:
            trunk_id: 中继 ID
            caller: 主叫号码
            callee: 被叫号码
            duration: 通话时长(秒)
            result: 期望结果 (success/busy/no_answer/reject)
        """

        # 模拟呼叫流程
        call_id = f"call-{caller}-{callee}-{id(self)}"

        call_state = {
            "call_id": call_id,
            "trunk_id": trunk_id,
            "caller": caller,
            "callee": callee,
            "status": "ringing",
            "result": result,
        }

        self._calls[call_id] = call_state

        # 模拟呼叫结果
        if result == "success":
            call_state["status"] = "connected"
            await asyncio.sleep(min(duration, 1))  # 模拟通话（缩短等待）
            call_state["status"] = "completed"
            call_state["actual_duration"] = duration
        elif result == "busy":
            call_state["status"] = "busy"
        elif result == "no_answer":
            call_state["status"] = "no_answer"
        elif result == "reject":
            call_state["status"] = "rejected"

        logger.info(f"SipTrunk: Simulated outbound call {call_id}, result={result}")

        return {
            "call_id": call_id,
            "trunk_id": trunk_id,
            "caller": caller,
            "callee": callee,
            "status": call_state["status"],
            "duration": call_state.get("actual_duration", 0),
        }

    async def _simulate_inbound(
        self,
        trunk_id: str,
        caller: str,
        callee: str,
        **kwargs,
    ) -> dict:
        """
        模拟入局呼叫

        Args:
            trunk_id: 中继 ID
            caller: 主叫号码（对端）
            callee: 被叫号码（本端）
        """

        call_id = f"inbound-{caller}-{callee}-{id(self)}"

        call_state = {
            "call_id": call_id,
            "trunk_id": trunk_id,
            "caller": caller,
            "callee": callee,
            "direction": "inbound",
            "status": "ringing",
        }

        self._calls[call_id] = call_state

        logger.info(f"SipTrunk: Simulated inbound call {call_id}")

        return {
            "call_id": call_id,
            "trunk_id": trunk_id,
            "caller": caller,
            "callee": callee,
            "direction": "inbound",
            "status": "ringing",
        }

    async def _get_call_stats(
        self,
        trunk_id: Optional[str] = None,
        **kwargs,
    ) -> dict:
        """获取呼叫统计"""
        if trunk_id:
            calls = [c for c in self._calls.values() if c.get("trunk_id") == trunk_id]
        else:
            calls = list(self._calls.values())

        total = len(calls)
        completed = sum(1 for c in calls if c.get("status") == "completed")
        failed = sum(1 for c in calls if c.get("status") in ("busy", "no_answer", "rejected"))
        connected = sum(1 for c in calls if c.get("status") in ("connected", "completed"))

        return {
            "trunk_id": trunk_id,
            "total_calls": total,
            "completed": completed,
            "connected": connected,
            "failed": failed,
            "calls": calls[-10:],  # 最近 10 条
        }
