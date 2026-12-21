"""
WebSocket 实时推送 API
通过 Redis PubSub 接收事件并推送到 WebSocket 客户端
/ws/execution, /ws/sip-events, /ws/signaling
"""

import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect, status

logger = logging.getLogger(__name__)

router = APIRouter(tags=["websocket"])

# SEC-010 修复：WebSocket 安全限制
WS_MAX_MESSAGE_SIZE = 1024 * 1024  # 1MB — 单条消息上限
WS_IDLE_TIMEOUT = 60  # 秒 — 无消息空闲间隔，超时后发送 keepalive ping（FUNC-017 修改）
# 原先超时直接关闭连接（code=1008），导致长时间执行的 WebSocket 断开
# 现在改为发送 ping 保活；仅当 ping 发送失败（客户端已断开）才关闭


class ConnectionManager:
    """WebSocket 连接管理器"""

    def __init__(self):
        self._connections: dict[str, list[WebSocket]] = {
            "execution": [],
            "sip-events": [],
            "signaling": [],
        }

    async def connect(self, channel: str, websocket: WebSocket):
        """接受连接"""
        await websocket.accept()
        if channel not in self._connections:
            self._connections[channel] = []
        self._connections[channel].append(websocket)
        logger.info(f"WebSocket connected to {channel}, total: {len(self._connections[channel])}")

    def disconnect(self, channel: str, websocket: WebSocket):
        """断开连接"""
        if channel in self._connections:
            if websocket in self._connections[channel]:
                self._connections[channel].remove(websocket)
            logger.info(f"WebSocket disconnected from {channel}, total: {len(self._connections[channel])}")

    async def broadcast(self, channel: str, message: dict):
        """广播消息"""
        if channel not in self._connections:
            return

        disconnected = []
        for websocket in self._connections[channel]:
            try:
                await websocket.send_json(message)
            except Exception:
                disconnected.append(websocket)

        # 清理断开的连接
        for ws in disconnected:
            self._connections[channel].remove(ws)

    async def send_personal(self, websocket: WebSocket, message: dict):
        """发送个人消息"""
        try:
            await websocket.send_json(message)
        except Exception:
            pass


# 全局连接管理器
manager = ConnectionManager()

# Redis 事件订阅任务引用
_redis_subscriber_task: Optional[asyncio.Task] = None


async def _redis_to_websocket_bridge():
    """
    将 Redis PubSub 事件桥接到 WebSocket 连接
    在 FastAPI 应用生命周期中运行
    """
    try:
        from app.events.event_bus import get_event_bus
        event_bus = get_event_bus()

        # 订阅执行进度
        async def handle_execution_progress(event: dict):
            batch_id = event.get("batch_id")
            if batch_id:
                channel = f"execution-{batch_id}"
                await manager.broadcast(channel, {
                    **event,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                })

        # 订阅 SIP 事件
        async def handle_sip_event(event: dict):
            await manager.broadcast("sip-events", {
                "type": "sip-event",
                **event,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            })

        # 启动订阅任务
        execution_task = asyncio.create_task(
            event_bus.subscribe_with_handler("execution:progress", handle_execution_progress)
        )
        sip_task = asyncio.create_task(
            event_bus.subscribe_with_handler("sip:events", handle_sip_event)
        )

        # 等待两个订阅任务（会被取消）
        await asyncio.gather(execution_task, sip_task, return_exceptions=True)

    except asyncio.CancelledError:
        logger.info("Redis subscriber bridge cancelled")
    except Exception as e:
        logger.error(f"Redis subscriber bridge error: {e}")


def start_redis_bridge():
    """启动 Redis → WebSocket 桥接"""
    global _redis_subscriber_task
    if _redis_subscriber_task is None or _redis_subscriber_task.done():
        _redis_subscriber_task = asyncio.create_task(_redis_to_websocket_bridge())
        logger.info("Redis → WebSocket bridge started")


def stop_redis_bridge():
    """停止 Redis → WebSocket 桥接"""
    global _redis_subscriber_task
    if _redis_subscriber_task and not _redis_subscriber_task.done():
        _redis_subscriber_task.cancel()
        _redis_subscriber_task = None
        logger.info("Redis → WebSocket bridge stopped")


def _verify_ws_token(token: str) -> bool:
    """SEC-010 修复：校验 WebSocket 连接的 JWT token。

    Args:
        token: JWT token 字符串（通过 query 参数传入）

    Returns:
        True 若 token 有效或鉴权未启用
    """
    from app.security.auth import InvalidTokenError, decode_token, is_auth_enabled
    if not is_auth_enabled():
        return True
    if not token:
        return False
    try:
        decode_token(token)
        return True
    except InvalidTokenError:
        return False


async def _send_current_execution_status(websocket: WebSocket, batch_id: str) -> None:
    """查询数据库并将当前执行状态推送到刚刚连接的 WebSocket 客户端。

    解决客户端（如 ExecutionMonitor.vue）在页面刷新/重连后只能收到
    Redis PubSub 实时增量事件、无法获取执行当前快照的问题：
    - 若执行不存在：发送 not_found 提示，前端可据此回退到列表
    - 若执行存在：发送 current_status 消息，包含 status/progress/计数等
    """
    try:
        from app.db.session import get_async_session_factory
        from app.repositories import Repositories

        factory = get_async_session_factory()
        async with factory() as session:
            repos = Repositories(session)
            execution = await repos.test_execution.get_by_batch_id(batch_id)
            if not execution:
                await websocket.send_json({
                    "type": "current_status",
                    "batch_id": batch_id,
                    "found": False,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                })
                return

            total = execution.total_cases or 0
            completed = (
                (execution.passed_count or 0)
                + (execution.failed_count or 0)
                + (execution.error_count or 0)
                + (execution.skipped_count or 0)
            )
            progress = (completed / total * 100.0) if total > 0 else 0.0
            status_value = execution.status.value if hasattr(execution.status, "value") else str(execution.status)
            try:
                from app.api.test_api import resolve_current_case
                current_case = await resolve_current_case(repos, execution)
            except Exception:
                current_case = None

            await websocket.send_json({
                "type": "current_status",
                "batch_id": batch_id,
                "found": True,
                "status": status_value,
                "progress": progress,
                "current_case": current_case,
                "passed": execution.passed_count or 0,
                "failed": execution.failed_count or 0,
                "errors": execution.error_count or 0,
                "skipped": execution.skipped_count or 0,
                "total": total,
                "start_time": execution.start_time.isoformat() if execution.start_time else None,
                "end_time": execution.end_time.isoformat() if execution.end_time else None,
                "duration": execution.duration,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            })
    except Exception as e:
        logger.warning(f"Failed to push current execution status for {batch_id}: {e}")
        # 推送失败不影响后续实时事件订阅
        try:
            await websocket.send_json({
                "type": "current_status_error",
                "batch_id": batch_id,
                "message": str(e),
                "timestamp": datetime.now(timezone.utc).isoformat(),
            })
        except Exception:
            pass


async def _recv_with_idle_timeout(websocket: WebSocket) -> Optional[str]:
    """SEC-010 修复：以 WS_IDLE_TIMEOUT 为上限等待消息，超时返回 None。

    同时校验消息大小，超过 WS_MAX_MESSAGE_SIZE 则断开连接。
    """
    data = await asyncio.wait_for(websocket.receive_text(), timeout=WS_IDLE_TIMEOUT)
    if len(data) > WS_MAX_MESSAGE_SIZE:
        raise ValueError(f"Message exceeds max size {WS_MAX_MESSAGE_SIZE}")
    return data


async def _serve_websocket(
    websocket: WebSocket,
    channel: str,
    token: str,
    *,
    idle_label: str,
    on_ready=None,
    on_message=None,
    start_bridge: bool = False,
) -> None:
    """三个 WS 端点共用的鉴权/连接/保活/断开清理流程。"""
    if not _verify_ws_token(token):
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    await manager.connect(channel, websocket)
    try:
        await websocket.send_json({
            "type": "connected",
            "channel": channel,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })
        if on_ready is not None:
            await on_ready(websocket)
        if start_bridge:
            start_redis_bridge()

        while True:
            try:
                data = await _recv_with_idle_timeout(websocket)
                if on_message is not None:
                    await on_message(data)
            except asyncio.TimeoutError:
                # FUNC-017：空闲超时发送 keepalive ping，而非直接关闭
                try:
                    await websocket.send_json({"type": "ping", "ts": int(time.time())})
                except Exception:
                    logger.info(f"WebSocket {idle_label} ping failed, closing")
                    break
    except WebSocketDisconnect:
        manager.disconnect(channel, websocket)
    except Exception as e:
        logger.error(f"WebSocket error: {e}")
        manager.disconnect(channel, websocket)


@router.websocket("/ws/execution/{batch_id}")
async def websocket_execution(
    websocket: WebSocket,
    batch_id: str,
    token: str = Query("", description="JWT token for authentication"),
):
    """测试执行实时状态推送（连接快照 + Redis 增量 + 取消指令）。"""

    async def _send_snapshot(ws: WebSocket) -> None:
        await _send_current_execution_status(ws, batch_id)

    async def _handle_message(data: str) -> None:
        message = json.loads(data)
        if message.get("action") == "cancel":
            logger.info(f"Execution {batch_id} cancel requested")
            # TODO: 取消执行 — 通过事件总线发送取消指令
            from app.events.event_bus import get_event_bus
            await get_event_bus().publish("execution:cancel", {"batch_id": batch_id})

    channel = f"execution-{batch_id}"
    await _serve_websocket(
        websocket,
        channel,
        token,
        idle_label=f"execution/{batch_id}",
        on_ready=_send_snapshot,
        on_message=_handle_message,
        start_bridge=True,
    )


@router.websocket("/ws/sip-events")
async def websocket_sip_events(
    websocket: WebSocket,
    token: str = Query("", description="JWT token for authentication"),
):
    """SIP 信令事件实时推送。"""

    async def _handle_message(data: str) -> None:
        logger.debug(f"SIP events filter: {json.loads(data)}")

    await _serve_websocket(
        websocket,
        "sip-events",
        token,
        idle_label="sip-events",
        on_message=_handle_message,
    )


@router.websocket("/ws/signaling")
async def websocket_signaling(
    websocket: WebSocket,
    token: str = Query("", description="JWT token for authentication"),
):
    """信令跟踪实时数据推送。"""

    async def _handle_message(data: str) -> None:
        logger.debug(f"Signaling filter: {json.loads(data)}")

    await _serve_websocket(
        websocket,
        "signaling",
        token,
        idle_label="signaling",
        on_message=_handle_message,
    )


async def broadcast_execution_progress(batch_id: str, progress: dict):
    """广播执行进度"""
    channel = f"execution-{batch_id}"
    await manager.broadcast(channel, {
        "type": "progress",
        "batch_id": batch_id,
        **progress,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    })


async def broadcast_sip_event(event: dict):
    """广播 SIP 事件"""
    await manager.broadcast("sip-events", {
        "type": "sip-event",
        **event,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    })


async def broadcast_signaling(data: dict):
    """广播信令数据"""
    await manager.broadcast("signaling", {
        "type": "signaling",
        **data,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    })
