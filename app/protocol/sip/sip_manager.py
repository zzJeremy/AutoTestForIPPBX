"""
SIP 终端管理器
作为独立服务进程运行，管理所有 PJSIP UA 实例
通过 Unix Socket 与 FastAPI 通信
"""

import asyncio
import functools
import json
import logging
import os
import signal
import time
from typing import Dict

from app.protocol.sip.sip_endpoint import (
    check_keepalive_thresholds,
    consume_recycle_request,
    keepalive_stats,
    keepalive_thresholds,
)
from app.protocol.sip.sip_event_bridge import SipEvent, SipEventBridge
from app.protocol.sip.sip_ua_registry import AccountConfig, SipUaRegistry
from app.protocol.sip.sip_user_agent import _DTMF_RECEIVED, SipUAConfig, SipUserAgent

# 白名单校验已迁至 sip_validators（M2：消除 sip_manager ↔ sip_ua_registry 循环）。
# 在此重新导出，保持 `from app.protocol.sip.sip_manager import validate_registrar` 可用。
from app.protocol.sip.sip_validators import validate_registrar, validate_to_uri  # noqa: F401

logger = logging.getLogger(__name__)

# Unix Socket 请求大小限制（64KB）
MAX_REQUEST_SIZE = 64 * 1024
# 最大并发客户端连接数
MAX_CLIENTS = 100
# 客户端空闲超时（秒）
# 设为 300s 以避免 wait 步骤期间连接被关闭导致不必要的重连
CLIENT_IDLE_TIMEOUT = 300.0
# 命令队列高水位（设计文档 §6: 超阈值新 CMD 返回 BUSY，防积压拖垮事件循环）
CMD_QUEUE_HIGH_WATERMARK = 5000

# 前转类型 → (登记方法, 撤销方法)，register/cancel handler 共用。
_FORWARD_METHODS = {
    "unconditional": ("register_forward_unconditional", "cancel_forward_unconditional"),
    "no_answer": ("register_forward_no_answer", "cancel_forward_no_answer"),
    "busy": ("register_forward_busy", "cancel_forward_busy"),
}

# 只读/观测类命令不刷新活动时间，避免轮询 ping/health 让空闲回收永不触发。
_READ_ONLY_METHODS = frozenset({
    "ping",
    "get_registry_health",
    "get_keepalive_stats",
    "list_uas",
    "get_ua_status",
    "list_ua_status",
    "get_signal_events",
    "get_media_stats",
})


class SipManager:
    """
    SIP 终端管理器。
    作为独立服务进程运行，管理所有 PJSIP UA 实例的生命周期。

    架构:
      FastAPI ──Unix Socket──► SipManager ──► UA-1 (1001)
                                           ──► UA-2 (1002)
                                           ──► UA-3 (2001, 配合局)
    """

    def __init__(self, socket_path: str = "/run/sipp/manager.sock", allowed_registrars: list = None, allowed_targets: list = None, event_bridge: SipEventBridge | None = None, endpoint=None, max_clients: int = 100):
        self.socket_path = socket_path
        self._server = None
        self._running = False
        self._client_count = 0
        self._max_clients = max_clients
        self.allowed_registrars = allowed_registrars or []
        self.allowed_targets = allowed_targets or []
        self._event_bridge = event_bridge or SipEventBridge()
        self._endpoint = endpoint
        self._registry: SipUaRegistry | None = None
        # OCR-SIP-H4 修复：uas 改为 property，委托给 registry
        self._uas_fallback: Dict[str, SipUserAgent] = {}  # registry 未初始化时的后备
        # 命令队列高水位保护（设计文档 §6）
        self._pending_cmd_count = 0
        # OCR-SIP-EVT 修复：捕获事件循环引用，供 _on_ua_event 在 pjsua2
        # 回调线程中安全调度任务（asyncio.create_task 需 running loop）
        self._loop: object = None
        # FUNC-036：UA 销毁后仍需回读 DTMF 收号，独立于 UA 生命周期留存
        self._completed_dtmf_digits: dict[str, list[str]] = {}
        # R-01-A 受控空闲回收：活动时间/批次占用/监控任务状态
        self._clock = time.monotonic
        self._last_activity_at = self._clock()
        self._busy = False
        self.exit_requested = False
        self._recycle_reason: str | None = None
        self._recycle_task: asyncio.Task | None = None
        self._recycle_in_progress = False
        self._recycle_defer_logged = False
        self._stop_done = False

    @property
    def busy(self) -> bool:
        """批次占用标志（worker/SipTerminal 在批次开始/结束发 set_busy/release_busy）。"""
        return self._busy

    def _now(self) -> float:
        return getattr(self, "_clock", time.monotonic)()

    def _touch_activity(self) -> None:
        self._last_activity_at = self._now()

    @property
    def uas(self) -> Dict[str, SipUserAgent]:
        """OCR-SIP-H4 修复：委托给 registry，消除双写不一致"""
        if hasattr(self, '_registry') and self._registry is not None:
            return self._registry._uas
        if hasattr(self, '_uas_fallback'):
            return self._uas_fallback
        return {}

    @uas.setter
    def uas(self, value: Dict[str, SipUserAgent]):
        """向后兼容 setter"""
        if hasattr(self, '_registry') and self._registry is not None:
            self._registry._uas = value
        if hasattr(self, '_uas_fallback'):
            self._uas_fallback = value

    async def start(self):
        """启动 SipManager"""
        logger.info("Starting SipManager...")
        self._stop_done = False
        self.exit_requested = False
        self._touch_activity()
        # OCR-SIP-EVT 修复：在 async 上下文中捕获事件循环
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None

        # 初始化 Endpoint（如果未提供则创建默认的）
        if self._endpoint is None:
            from app.config import get_settings
            from app.protocol.sip.sip_endpoint import EndpointConfig, SipEndpoint
            settings = get_settings()
            ep_cfg = EndpointConfig()
            self._endpoint = await SipEndpoint.get_instance(
                ep_cfg, thread_pool_size=settings.pjsip_thread_pool_size
            )
        elif self._endpoint.mock_mode:
            logger.info("SipManager using pre-configured mock endpoint")

        # 初始化 UA 注册表
        self._registry = SipUaRegistry(
            endpoint=self._endpoint,
            event_bridge=self._event_bridge,
            allowed_registrars=self.allowed_registrars,
            allowed_targets=self.allowed_targets,
        )

        # 启动事件桥接
        await self._event_bridge.start()

        # 启动 Unix Socket 服务（Endpoint 初始化由 SipUserAgent.start() 处理）
        await self._start_socket_server()

        self._running = True
        if self._recycle_task is None or self._recycle_task.done():
            self._recycle_task = asyncio.create_task(self._recycle_monitor())
        logger.info(f"SipManager started, listening on {self.socket_path}")

    async def _start_socket_server(self):
        """启动 Unix Socket 服务"""
        # 清理旧 socket
        if os.path.exists(self.socket_path):
            os.unlink(self.socket_path)

        self._server = await asyncio.start_unix_server(
            self._handle_client,
            path=self.socket_path
        )
        # 设置 socket 权限（仅允许 owner 读写）
        os.chmod(self.socket_path, 0o600)

    def _validate_registrar(self, registrar: str) -> bool:
        """验证 registrar 是否在白名单中（委托模块级函数）"""
        return validate_registrar(registrar, self.allowed_registrars)

    def _validate_to_uri(self, to_uri: str) -> bool:
        """验证 to_uri 是否在白名单中（委托模块级函数）"""
        return validate_to_uri(to_uri, self.allowed_targets)

    def _get_ua(self, params: dict, key: str = "ua_id"):
        """按 params[key] 取已注册 UA，不存在时抛 ValueError。"""
        ua_id = params.get(key)
        ua = self.uas.get(ua_id) if ua_id is not None else None
        if ua is None:
            raise ValueError(f"UA {ua_id} not found")
        return ua_id, ua

    def _get_supplementary(self, params: dict, key: str = "ua_id"):
        """取 UA 及其 SipSupplementary，未初始化时抛 RuntimeError。"""
        ua_id, ua = self._get_ua(params, key)
        sup = getattr(ua, "_sip_supplementary", None)
        if sup is None:
            raise RuntimeError(f"UA {ua_id} supplementary not initialized")
        return ua_id, ua, sup

    @staticmethod
    def _ua_status(ua_id: str, ua) -> dict:
        """UA 状态的最小序列化（list_uas / get_ua_status 共用）。"""
        return {
            "ua_id": ua_id,
            "uri": ua.uri,
            "registered": ua.is_registered,
            "call_id": ua.call_id,
        }

    async def _handle_add_allowed_registrars(self, params: dict) -> dict:
        """运行期扩充 registrar/to_uri 白名单。

        执行侧 ``device_config.sip_registrar`` 由被测设备 IP 推导，插件本地校验
        （SipTerminalPlugin.setup）会把该地址加入自己的白名单；但 SipManager 的
        服务级白名单只来自启动时的 ``IPPBX_SIP_REGISTRAR``，两层不一致会让
        create_ua 被拒（"Registrar ... not in whitelist"）。执行前由插件同步
        设备级 registrar，保证两层白名单一致。
        """
        registrars = params.get("registrars") or []
        if isinstance(registrars, str):
            registrars = [registrars]
        added: list[str] = []
        for item in registrars:
            reg = str(item).strip()
            if not reg or reg in self.allowed_registrars:
                continue
            self.allowed_registrars.append(reg)
            added.append(reg)
            host = reg.split(":")[0]
            if host not in self.allowed_targets:
                self.allowed_targets.append(host)
        # 注册表初始化时持有同一 list 对象；空配置场景会另建 list，这里统一对齐。
        # 单元测试中 manager 未 start()，_registry 仍为 None。
        if self._registry is not None:
            self._registry.update_whitelists(self.allowed_registrars, self.allowed_targets)
        if added:
            logger.info(f"Added registrars to whitelist: {added}")
        return {"added": added, "allowed_registrars": list(self.allowed_registrars)}

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        """处理客户端连接"""
        if self._client_count >= self._max_clients:
            logger.warning(f"Max clients ({self._max_clients}) reached, rejecting connection")
            writer.close()
            await writer.wait_closed()
            return

        self._client_count += 1
        logger.info(f"New client connected (total: {self._client_count})")
        try:
            while True:
                # 添加读取超时 + 大小限制
                data = await asyncio.wait_for(
                    reader.readline(),
                    timeout=CLIENT_IDLE_TIMEOUT
                )
                if not data:
                    break

                if len(data) > MAX_REQUEST_SIZE:
                    response = {"error": f"Request too large (max {MAX_REQUEST_SIZE} bytes)"}
                    writer.write(json.dumps(response).encode("utf-8") + b"\n")
                    await writer.drain()
                    break

                req_id = None
                try:
                    request = json.loads(data.decode("utf-8"))
                    req_id = request.get("request_id")
                    response = await self._dispatch(request)
                except json.JSONDecodeError:
                    response = {"error": "Invalid JSON"}
                except Exception as e:
                    response = {"error": str(e)}

                # 回显 request_id 以便客户端匹配响应
                if req_id is not None:
                    response["request_id"] = req_id

                writer.write(json.dumps(response).encode("utf-8") + b"\n")
                await writer.drain()

        except asyncio.TimeoutError:
            logger.info(f"Client idle timeout, disconnecting (total: {self._client_count})")
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error(f"Client handler error: {e}")
        finally:
            writer.close()
            await writer.wait_closed()
            self._client_count -= 1
            logger.info(f"Client disconnected (total: {self._client_count})")

    async def _dispatch(self, request: dict) -> dict:
        """分发请求到对应方法（含高水位保护）"""
        method = request.get("method")
        params = request.get("params", {})

        # 高水位保护（设计文档 §6）：非 ping 请求超阈值直接返回 BUSY
        if method != "ping" and self._pending_cmd_count >= CMD_QUEUE_HIGH_WATERMARK:
            logger.warning(f"Command queue high watermark ({CMD_QUEUE_HIGH_WATERMARK}) reached, rejecting {method}")
            return {"error": "BUSY", "pending": self._pending_cmd_count}

        handlers = {
            "add_allowed_registrars": self._handle_add_allowed_registrars,
            "get_keepalive_stats": self._handle_get_keepalive_stats,
            "set_busy": self._handle_set_busy,
            "release_busy": self._handle_release_busy,
            "create_ua": self._handle_create_ua,
            "create_ua_batch": self._handle_create_ua_batch,
            "destroy_ua": self._handle_destroy_ua,
            "destroy_ua_batch": self._handle_destroy_ua_batch,
            "make_call": self._handle_make_call,
            "hangup_call": self._handle_hangup,
            "answer_call": self._handle_answer,
            "send_dtmf": self._handle_send_dtmf,
            "hold_call": self._handle_hold,
            "unhold_call": self._handle_unhold,
            "transfer_call": self._handle_transfer,
            "list_uas": self._handle_list_uas,
            "get_ua_status": self._handle_get_ua_status,
            "get_registry_health": self._handle_get_registry_health,
            "list_ua_status": self._handle_list_ua_status,
            "ping": self._handle_ping,
            # M4 补充业务
            "register_forward": self._handle_register_forward,
            "cancel_forward": self._handle_cancel_forward,
            "enable_call_waiting": self._handle_enable_call_waiting,
            "disable_call_waiting": self._handle_disable_call_waiting,
            "enable_dnd": self._handle_enable_dnd,
            "disable_dnd": self._handle_disable_dnd,
            "start_three_party": self._handle_start_three_party,
            "start_conference": self._handle_start_conference,
            "leave_conference": self._handle_leave_conference,
            "get_signal_events": self._handle_get_signal_events,
            "clear_signal_events": self._handle_clear_signal_events,
            "get_media_stats": self._handle_get_media_stats,
        }

        handler = handlers.get(method)
        if not handler:
            # OCR Suggestion #17 修复：handler 查找失败时不递增计数器，
            # 避免后续 try/finally 之外手动递减造成结构脆弱。
            return {"error": f"Unknown method: {method}"}

        # OCR Suggestion #17 修复：将计数器递增移到 handler 查找之后，
        # 配合 try/finally 保证任何路径下都恰好递减一次。
        self._pending_cmd_count += 1
        if method not in _READ_ONLY_METHODS:
            self._touch_activity()
        try:
            result = await handler(params)
            return {"result": result}
        except Exception as e:
            logger.error(f"Handler {method} failed: {e}", exc_info=True)
            return {"error": str(e)}
        finally:
            self._pending_cmd_count -= 1

    # ---- create_ua / create_ua_batch 共用（M11） ----

    @staticmethod
    def _is_valid_ua_id(ua_id) -> bool:
        """ua_id 必须是非空字符串，最长 64 个字符"""
        return bool(ua_id) and isinstance(ua_id, str) and len(ua_id) <= 64

    @staticmethod
    def _ua_settings(ua_id: str, config: dict) -> dict:
        """请求中的 config → SipUAConfig / AccountConfig 共有字段"""
        return {
            "ua_id": ua_id,
            "registrar": config.get("registrar", ""),
            "username": config.get("username", ua_id),
            "password": config.get("password", ""),
            "local_port": config.get("local_port", 0),
            "use_tls": config.get("use_tls", False),
        }

    @staticmethod
    def _confirm_registered(ua, ua_id: str, register_result) -> None:
        """确认 register() 之后 UA 处于已注册状态，否则抛 RuntimeError。

        Mock 模式下 register() 应已设置 _registered=True；若 UA 状态未与 SipAccount 同步、
        而 SipAccount 已注册，则手动同步 UA 状态。
        """
        # 检查注册结果
        if not register_result:
            raise RuntimeError(f"UA {ua_id} registration failed")

        # 确保 UA 已注册
        if not ua.is_registered:
            # 在 Mock 模式下，register() 应该已经设置了 _registered = True
            # 如果仍然为 False，可能是 SipAccount 状态未正确同步
            logger.warning(f"UA {ua_id} register() returned {register_result}, but is_registered={ua.is_registered}")
            # 尝试直接检查 SipAccount 状态
            if ua._sip_account:
                logger.warning(f"UA {ua_id} SipAccount state: {ua._sip_account.state}, is_registered: {ua._sip_account.is_registered}")
                # 如果 SipAccount 已注册，手动设置 UA 状态
                if ua._sip_account.is_registered:
                    ua._registered = True
                    logger.info(f"UA {ua_id} manually set _registered=True based on SipAccount state")

        # 最终检查
        if not ua.is_registered:
            raise RuntimeError(f"UA {ua_id} not registered after register() call")

    async def _handle_create_ua(self, params: dict) -> dict:
        """创建并注册 SIP UA"""
        ua_id = params.get("ua_id")
        config = params.get("config", {})

        if ua_id in self.uas:
            raise ValueError(f"UA {ua_id} already exists")

        if not self._is_valid_ua_id(ua_id):
            raise ValueError("Invalid ua_id: must be non-empty string (max 64 chars)")

        # 验证 registrar 白名单
        registrar = config.get("registrar", "")
        if not self._validate_registrar(registrar):
            raise ValueError(f"Registrar {registrar} not in whitelist")

        ua_config = SipUAConfig(**self._ua_settings(ua_id, config))

        ua = SipUserAgent(ua_config, endpoint=self._endpoint)

        # 注册事件回调 -> 推送通知
        ua.on("call_state", self._on_ua_event)
        ua.on("registered", self._on_ua_event)
        ua.on("registration_failed", self._on_ua_event)
        ua.on("incoming_call", self._on_ua_event)

        await ua.start()
        register_result = await ua.register(
            ua_config.registrar,
            ua_config.username,
            ua_config.password
        )

        self._confirm_registered(ua, ua_id, register_result)

        # 保存到 uas（OCR-SIP-H4 修复：property 自动委托给 registry）
        self.uas[ua_id] = ua
        logger.info(f"UA {ua_id} created and registered")
        return {"ua_id": ua_id, "status": "registered"}

    async def _handle_destroy_ua(self, params: dict) -> dict:
        """销毁 SIP UA"""
        ua_id, ua = self._get_ua(params)
        try:
            await ua.shutdown()
        except Exception as e:
            # shutdown 不能崩溃整个 manager（pjsua2 线程异常时）
            logger.error(f"UA {ua_id} shutdown error (continuing): {e}")
        # FUNC-036：UA 销毁不丢 DTMF 收号，挂机后验证器仍可回读
        digits = getattr(ua, "dtmf_digits", []) or []
        if digits:
            self._completed_dtmf_digits[ua_id] = list(digits)
        del self.uas[ua_id]
        logger.info(f"UA {ua_id} destroyed")
        return {"ua_id": ua_id, "status": "destroyed"}

    async def _handle_create_ua_batch(self, params: dict) -> dict:
        """批量创建并注册 SIP UA（支持令牌桶限速）"""
        configs = params.get("configs", [])
        concurrency = params.get("concurrency", 50)
        rate_per_sec = params.get("rate_per_sec", 0)  # 0 = 不限速

        if not configs:
            return {"ua_ids": [], "success_count": 0, "fail_count": 0}

        logger.info(f"Batch creating {len(configs)} UAs with concurrency={concurrency}, rate={rate_per_sec}/s")

        account_configs = self._batch_account_configs(configs)

        # 使用 registry 批量创建（带限速）
        if self._registry:
            ua_ids = await self._registry.create_batch(
                account_configs, concurrency=concurrency, rate_per_sec=rate_per_sec
            )
        else:
            ua_ids = await self._create_uas_one_by_one(account_configs)

        success_count = len(ua_ids)
        fail_count = len(configs) - success_count
        logger.info(f"Batch created {success_count}/{len(configs)} UAs")
        return {"ua_ids": ua_ids, "success_count": success_count, "fail_count": fail_count}

    def _batch_account_configs(self, configs: list) -> list:
        """批量请求 → AccountConfig 列表；ua_id 无效或 registrar 不在白名单的跳过（记 warning）"""
        account_configs = []
        for cfg in configs:
            ua_id = cfg.get("ua_id")
            config = cfg.get("config", {})

            if not self._is_valid_ua_id(ua_id):
                logger.warning(f"Invalid ua_id: {ua_id}, skipping")
                continue

            registrar = config.get("registrar", "")
            if not self._validate_registrar(registrar):
                logger.warning(f"Registrar {registrar} not in whitelist, skipping {ua_id}")
                continue

            account_configs.append(AccountConfig(
                **self._ua_settings(ua_id, config),
                display_name=config.get("display_name", ""),
            ))
        return account_configs

    async def _create_uas_one_by_one(self, account_configs: list) -> list:
        """没有 registry 时的回退：逐个创建，失败的记 error 并跳过"""
        ua_ids = []
        for cfg in account_configs:
            try:
                await self._handle_create_ua({
                    "ua_id": cfg.ua_id,
                    "config": {
                        "registrar": cfg.registrar,
                        "username": cfg.username,
                        "password": cfg.password,
                        "local_port": cfg.local_port,
                        "use_tls": cfg.use_tls,
                        "display_name": cfg.display_name,
                    }
                })
                ua_ids.append(cfg.ua_id)
            except Exception as e:
                logger.error(f"Failed to create UA {cfg.ua_id}: {e}")
        return ua_ids

    async def _handle_destroy_ua_batch(self, params: dict) -> dict:
        """批量销毁 SIP UA"""
        ua_ids = params.get("ua_ids", [])
        concurrency = params.get("concurrency", 50)

        if not ua_ids:
            return {"success_count": 0, "fail_count": 0}

        logger.info(f"Batch destroying {len(ua_ids)} UAs with concurrency={concurrency}")

        # 使用 registry 批量销毁
        if self._registry:
            success_count = await self._registry.destroy_batch(ua_ids, concurrency=concurrency)
        else:
            # Fallback: 逐个销毁
            success_count = 0
            for ua_id in ua_ids:
                try:
                    await self._handle_destroy_ua({"ua_id": ua_id})
                    success_count += 1
                except Exception as e:
                    logger.error(f"Failed to destroy UA {ua_id}: {e}")

        fail_count = len(ua_ids) - success_count
        logger.info(f"Batch destroyed {success_count}/{len(ua_ids)} UAs")
        return {"success_count": success_count, "fail_count": fail_count}

    async def _handle_make_call(self, params: dict) -> dict:
        """发起呼叫"""
        from_ua, ua = self._get_ua(params, "from_ua")
        to_uri = params.get("to_uri")

        # 验证 to_uri 白名单
        if not self._validate_to_uri(to_uri):
            raise ValueError(f"Target URI {to_uri} not allowed")

        call_id = await ua.make_call(to_uri)
        return {"call_id": call_id, "from_ua": from_ua, "to_uri": to_uri}

    async def _handle_hangup(self, params: dict) -> dict:
        """挂断呼叫

        Bug 2 修复：hangup 后合并 _completed_signal_events 中的 DISCONNECTED/BYE，
        并增加等待时间让 pjsua2 回调线程的事件全部桥接到 asyncio。
        Bug 4 修复：不再调用 ua._calls.clear()，让 _on_sip_call_state 自然清理，
        避免清掉 DISCONNECTED 还在排队中的回调所引用的 SipCall。
        """
        ua_id = params.get("ua_id") or params.get("call_id")
        call_id = params.get("call_id") if "ua_id" in params else None
        ua = self.uas.get(ua_id) if ua_id is not None else None
        if ua is None:
            raise ValueError(f"UA not found: {ua_id}")

        # 挂断前采集已有的信令事件（INVITE/180/200/ACK 等）
        signal_events = []
        calls = ua.calls
        logger.info(f"Hangup {ua_id}: found {len(calls)} active calls")
        for cid, call in calls.items():
            events = call.signal_events
            logger.info(f"  Call {cid}: {len(events)} signal events: {events}")
            signal_events.extend(events)

        # 先执行挂断。真实模式下 DISCONNECTED/BYE 事件在 hangup() 的
        # finally 块中追加，因此必须在挂断完成后再采集一次。
        await ua.hangup(call_id=call_id)

        # 挂断完成后采集（含 DISCONNECTED/BYE 及可能刚到达的 CONFIRMED/200/ACK）
        # 等待 pjsua2 回调线程（call_soon_threadsafe）排队的事件执行完毕，
        # 避免真实模式下 200/ACK/BYE 因时序竞争而丢失。
        await asyncio.sleep(0.3)
        for cid, call in ua.calls.items():
            events = call.signal_events
            logger.info(f"  Call {cid} (post-hangup): {len(events)} signal events: {events}")
            signal_events.extend(events)

        # Bug 2 修复：合并 _completed_signal_events 中的 DISCONNECTED/BYE
        # （DISCONNECTED 时 _on_sip_call_state 会把 call 从 _calls 移除并
        #  把 signal_events 复制到 _completed_signal_events）
        completed = getattr(ua, "_completed_signal_events", None)
        if completed:
            # 去重：基于 timestamp 字段
            existing_ts = {
                ev.get("timestamp")
                for ev in signal_events
                if ev.get("timestamp") is not None
            }
            for ev in completed:
                ts = ev.get("timestamp")
                if ts is None or ts not in existing_ts:
                    signal_events.append(ev)
                    existing_ts.add(ts)
            logger.info(f"Hangup {ua_id}: merged {len(completed)} completed events")

        # Bug 4 修复：不再调用 ua._calls.clear()，让 _on_sip_call_state 自然清理
        # ua._calls.clear()  # 已删除：过早清理会丢失正在排队的 DISCONNECTED 回调
        ua._default_call_id = None
        ua._call_id = None
        ua._sip_call = None

        logger.info(f"Hangup {ua_id}: returning {len(signal_events)} signal_events")
        return {"ua_id": ua_id, "status": "hung_up", "signal_events": signal_events}

    async def _handle_answer(self, params: dict) -> dict:
        """接听呼叫"""
        ua_id, ua = self._get_ua(params)
        await ua.answer(call_id=params.get("call_id"))
        return {"ua_id": ua_id, "status": "answered"}

    async def _handle_get_signal_events(self, params: dict) -> dict:
        """获取指定 UA 的 SIP 信令事件序列

        包含活跃呼叫与已结束呼叫（disconnect 后从 _calls 移除，但信令
        事件留存于 _completed_signal_events）的事件，确保负向场景也能
        回读到完整的 INVITE→...→BYE 序列。
        """
        ua_id = params.get("ua_id")
        if ua_id not in self.uas:
            # FUNC-036：UA 已销毁时仍回读留存的 DTMF 收号
            kept = self._completed_dtmf_digits.get(ua_id, [])
            return {"events": [], "dtmf_digits": list(kept)}
        ua = self.uas[ua_id]
        all_events = []
        for call in ua.calls.values():
            all_events.extend(call.signal_events)
        # 补充已结束呼叫留存事件
        completed = getattr(ua, "_completed_signal_events", None)
        if completed:
            all_events.extend(completed)
        # FUNC-036：DTMF 收号按 UA 进程级留存，UA 实例重建/销毁不丢
        dtmf = _DTMF_RECEIVED.get(ua_id) or list(getattr(ua, "dtmf_digits", []) or [])
        return {"events": all_events, "dtmf_digits": list(dtmf)}

    async def _handle_clear_signal_events(self, params: dict) -> dict:
        """清除指定 UA 留存的信令事件（跨用例隔离）。

        ``get_signal_events`` 会回读活跃呼叫与已结束呼叫（``_completed_signal_events``）
        的全部事件；UA 在批次内被复用，上一用例的 INVITE/487/BYE 会混进本用例断言。
        在每个用例开始前清空，保证 sip_signal 断言只看到本用例的信令。
        """
        ua_id = params.get("ua_id")
        if ua_id not in self.uas:
            _DTMF_RECEIVED.pop(ua_id, None)
            return {"ua_id": ua_id, "cleared": 0}

        ua = self.uas[ua_id]
        cleared = 0
        for call in ua.calls.values():
            cleared += len(call.signal_events)
            call.signal_events.clear()
        completed = getattr(ua, "_completed_signal_events", None)
        if completed:
            cleared += len(completed)
            completed.clear()
        _DTMF_RECEIVED.pop(ua_id, None)
        return {"ua_id": ua_id, "cleared": cleared}

    async def _handle_get_media_stats(self, params: dict) -> dict:
        """获取指定 UA 的 RTP 媒体统计（F017）

        委托给 SipUserAgent.get_media_stats()，返回序列化的统计字段。
        呼叫已结束或媒体未激活时返回全零统计。
        """
        ua_id = params.get("ua_id")
        if ua_id not in self.uas:
            return {
                "audio_tx_packets": 0, "audio_rx_packets": 0,
                "audio_tx_bytes": 0, "audio_rx_bytes": 0,
                "audio_loss_rate": 0.0, "media_active": False,
            }
        ua = self.uas[ua_id]
        stats = await ua.get_media_stats()
        return {
            "audio_tx_packets": getattr(stats, "audio_tx_packets", 0),
            "audio_rx_packets": getattr(stats, "audio_rx_packets", 0),
            "audio_tx_bytes": getattr(stats, "audio_tx_bytes", 0),
            "audio_rx_bytes": getattr(stats, "audio_rx_bytes", 0),
            "audio_loss_rate": getattr(stats, "audio_loss_rate", 0.0),
            "media_active": getattr(stats, "media_active", False),
            "stats_error": getattr(stats, "stats_error", False),
        }

    async def _handle_send_dtmf(self, params: dict) -> dict:
        """发送 DTMF"""
        ua_id, ua = self._get_ua(params)
        digits = params.get("digits", "")
        mode = params.get("mode", "rfc2833")
        # OCR-SIP-L5 修复：验证 DTMF digits
        if not digits or not all(c in "0123456789*#ABCDabcd" for c in digits):
            raise ValueError(f"Invalid DTMF digits: {digits!r}")
        await ua.send_dtmf(digits, mode=mode, call_id=params.get("call_id"))
        return {"ua_id": ua_id, "digits": digits, "mode": mode}

    async def _handle_hold(self, params: dict) -> dict:
        """保持呼叫"""
        ua_id, ua = self._get_ua(params)
        await ua.hold(call_id=params.get("call_id"))
        return {"ua_id": ua_id, "status": "hold"}

    async def _handle_unhold(self, params: dict) -> dict:
        """取消保持"""
        ua_id, ua = self._get_ua(params)
        await ua.unhold(call_id=params.get("call_id"))
        return {"ua_id": ua_id, "status": "unhold"}

    async def _handle_transfer(self, params: dict) -> dict:
        """盲转"""
        ua_id, ua = self._get_ua(params)
        target = params.get("target")
        if self.allowed_targets and not self._validate_to_uri(target):
            raise ValueError(f"Transfer target {target} not allowed")
        await ua.transfer(target, call_id=params.get("call_id"))
        return {"ua_id": ua_id, "target": target, "status": "transferred"}

    async def _handle_list_uas(self, params: dict) -> dict:
        """列出所有 UA"""
        uas = [self._ua_status(ua_id, ua) for ua_id, ua in self.uas.items()]
        return {"uas": uas, "count": len(uas)}

    async def _handle_get_ua_status(self, params: dict) -> dict:
        """获取 UA 状态"""
        ua_id, ua = self._get_ua(params)
        return self._ua_status(ua_id, ua)

    async def _handle_ping(self, params: dict) -> dict:
        """心跳检测（附 R-01-A keepalive 快照与回收状态）"""
        stats = keepalive_stats()
        return {
            "status": "ok",
            "ua_count": len(self.uas),
            "running": self._running,
            "pending_cmds": self._pending_cmd_count,
            "busy": bool(getattr(self, "_busy", False)),
            "exit_requested": bool(getattr(self, "exit_requested", False)),
            "keepalive": stats,
            "recycle_requested": stats["recycle_requested"],
        }

    async def _handle_get_keepalive_stats(self, params: dict) -> dict:
        """R-01-A 只读指标：pjsua2 注册表 + manager 运行状态。"""
        stats = keepalive_stats()
        last_activity = getattr(self, "_last_activity_at", None)
        idle_seconds = (
            max(0.0, self._now() - last_activity) if last_activity is not None else 0.0
        )
        stats["manager"] = {
            "ua_count": len(self.uas),
            "busy": bool(getattr(self, "_busy", False)),
            "pending_cmds": self._pending_cmd_count,
            "exit_requested": bool(getattr(self, "exit_requested", False)),
            "running": self._running,
            "idle_seconds": round(idle_seconds, 3),
            "recycle_check_seconds": keepalive_thresholds()["recycle_check_seconds"],
        }
        return stats

    async def _handle_set_busy(self, params: dict) -> dict:
        self._busy = True
        self._touch_activity()
        return {"busy": True}

    async def _handle_release_busy(self, params: dict) -> dict:
        self._busy = False
        self._touch_activity()
        return {"busy": False}

    async def _handle_get_registry_health(self, params: dict) -> dict:
        """获取注册表健康状态（附 R-01-A keepalive 快照）"""
        if not self._registry:
            return {"error": "Registry not initialized"}
        health = await self._registry.health()
        stats = keepalive_stats()
        return {
            "total": health.total,
            "registered": health.registered,
            "in_call": health.in_call,
            "pjsip_endpoint_running": health.pjsip_endpoint_running,
            "mock_mode": health.mock_mode,
            "keepalive": stats,
            "recycle_requested": stats["recycle_requested"],
        }

    async def _handle_list_ua_status(self, params: dict) -> dict:
        """列出所有 UA 状态（增强版）"""
        if not self._registry:
            return {"error": "Registry not initialized"}
        statuses = self._registry.list_status()
        return {
            "uas": [
                {
                    "ua_id": s.ua_id,
                    "uri": s.uri,
                    "registered": s.registered,
                    "call_id": s.call_id,
                    "state": s.state,
                    "last_event_at": s.last_event_at.isoformat() if s.last_event_at else None,
                }
                for s in statuses
            ],
            "count": len(statuses),
        }

    # ---- M4 补充业务 handlers ----

    async def _handle_register_forward(self, params: dict) -> dict:
        """登记前转"""
        ua_id, _, sup = self._get_supplementary(params)
        target = params.get("target", "")
        forward_type = params.get("forward_type", "unconditional")
        methods = _FORWARD_METHODS.get(forward_type)
        if methods is None:
            raise ValueError(f"Unknown forward type: {forward_type}")
        ok = await getattr(sup, methods[0])(target)
        return {"ua_id": ua_id, "target": target, "forward_type": forward_type, "status": "registered" if ok else "failed"}

    async def _handle_cancel_forward(self, params: dict) -> dict:
        """取消前转"""
        ua_id, _, sup = self._get_supplementary(params)
        forward_type = params.get("forward_type", "unconditional")
        methods = _FORWARD_METHODS.get(forward_type)
        if methods is None:
            raise ValueError(f"Unknown forward type: {forward_type}")
        ok = await getattr(sup, methods[1])()
        return {"ua_id": ua_id, "forward_type": forward_type, "status": "cancelled" if ok else "failed"}

    async def _handle_enable_call_waiting(self, params: dict) -> dict:
        """启用呼叫等待"""
        ua_id, _, sup = self._get_supplementary(params)
        ok = await sup.enable_call_waiting()
        return {"ua_id": ua_id, "status": "enabled" if ok else "failed"}

    async def _handle_disable_call_waiting(self, params: dict) -> dict:
        """禁用呼叫等待"""
        ua_id, _, sup = self._get_supplementary(params)
        ok = await sup.disable_call_waiting()
        return {"ua_id": ua_id, "status": "disabled" if ok else "failed"}

    async def _handle_enable_dnd(self, params: dict) -> dict:
        """启用免打扰"""
        ua_id, _, sup = self._get_supplementary(params)
        ok = await sup.enable_dnd()
        return {"ua_id": ua_id, "status": "enabled" if ok else "failed"}

    async def _handle_disable_dnd(self, params: dict) -> dict:
        """禁用免打扰"""
        ua_id, _, sup = self._get_supplementary(params)
        ok = await sup.disable_dnd()
        return {"ua_id": ua_id, "status": "disabled" if ok else "failed"}

    async def _handle_start_three_party(self, params: dict) -> dict:
        """启动三方通话"""
        ua_id, ua, sup = self._get_supplementary(params)
        third_call_id = params.get("third_call_id", "")
        # BUG-A8 修复：使用真实 SipCall 实例，不再使用 MagicMock
        try:
            # 优先复用 UA 已有的真实 SipCall（third_call_id 命中 ua.calls）
            if third_call_id and third_call_id in ua.calls:
                third_call = ua.calls[third_call_id]
            else:
                # 否则通过 UA 创建真实 SipCall 实例（不发起真实 INVITE，
                # 仅作为三方通话占位，由 SipSupplementary.start_three_party
                # 通过 DTMF 触发 IPPBX 三方混音）
                cid = third_call_id or f"third-party-{ua_id}"
                third_call = ua._get_or_create_sip_call(cid)
            ok = await sup.start_three_party(third_call)
            if not ok:
                raise RuntimeError(
                    f"Three-way call setup failed: start_three_party returned "
                    f"False (ua={ua_id}, third_call_id={third_call.call_id})"
                )
            return {
                "ua_id": ua_id,
                "third_call_id": third_call.call_id,
                "status": "started",
            }
        except RuntimeError:
            raise
        except Exception as e:
            raise RuntimeError(f"Three-way call setup failed: {e}") from e

    async def _handle_start_conference(self, params: dict) -> dict:
        """召集会议"""
        ua_id, _, sup = self._get_supplementary(params)
        ok = await sup.start_conference()
        return {"ua_id": ua_id, "status": "started" if ok else "failed"}

    async def _handle_leave_conference(self, params: dict) -> dict:
        """离开会议"""
        ua_id, _, sup = self._get_supplementary(params)
        ok = await sup.leave_conference()
        return {"ua_id": ua_id, "status": "left" if ok else "failed"}

    def _on_ua_event(self, event_data: dict):
        """UA 事件回调 -> 通过 SipEventBridge 分发

        OCR-SIP-EVT 修复：本回调可能由 pjsua2 内部 SIP 工作线程触发（经
        SipCall._bridge -> _set_state -> _emit -> _on_sip_call_state ->
        UA._emit -> _on_ua_event）。pjsua2 线程无 running event loop，
        直接 asyncio.create_task 会抛 RuntimeError: no running event loop，
        导致事件发布失败。改用 loop.call_soon_threadsafe 在事件循环线程
        中安全调度。
        """
        logger.info(f"UA event: {event_data}")
        # R-01-A：UA 事件也代表活动（例如来电/挂机回调），刷新活动时间
        self._last_activity_at = self._now()
        # 构造 SipEvent 并通过 event_bridge 异步发布
        # OCR-SIP-H1 修复：_emit 已在 data 中注入 "type" 键
        event_type = event_data.get("type", "sip:unknown")
        if not event_type.startswith("sip:"):
            event_type = f"sip:{event_type}"
        event = SipEvent(
            type=event_type,
            ua_id=event_data.get("ua_id", ""),
            call_id=event_data.get("call_id"),
            payload=event_data,
        )
        # OCR-SIP-EVT 修复：线程安全地调度协程
        loop = self._loop
        if loop is not None and not loop.is_closed():
            # OCR Suggestion #11+#12 修复：
            # - default-arg 绑定 event，避免闭包延迟执行时变量已被外部修改
            # - 用 asyncio.create_task 替代 ensure_future（后者依赖
            #   get_event_loop()，在 Python 3.12+ 中已弃用）
            loop.call_soon_threadsafe(
                lambda e=event: asyncio.create_task(self._event_bridge.publish(e))
            )
        else:
            # 回退：尝试在当前线程寻找 loop（asyncio 上下文时）
            try:
                asyncio.create_task(self._event_bridge.publish(event))
            except RuntimeError:
                logger.warning(
                    f"_on_ua_event: no event loop available, dropping event {event_type}"
                )

    # ---- R-01-A 受控空闲回收 ----

    def request_recycle(self, reason: str = "manual") -> None:
        """请求在空闲且无活动批次时执行受控进程回收。"""
        self._recycle_reason = reason or "manual"
        self._recycle_defer_logged = False
        logger.info(f"SipManager recycle requested: reason={self._recycle_reason}")

    async def _idle_blockers(self, now: float) -> list[str]:
        """返回阻止回收的原因列表；空列表表示当前空闲可回收。"""
        blockers: list[str] = []
        if self.uas:
            blockers.append(f"active_ua={len(self.uas)}")
        if getattr(self, "_busy", False):
            blockers.append("busy")
        pending = getattr(self, "_pending_cmd_count", 0)
        if pending > 0:
            blockers.append(f"pending_cmds={pending}")
        if self._registry is not None:
            try:
                health = await self._registry.health()
                in_call = getattr(health, "in_call", 0)
                registered = getattr(health, "registered", 0)
                total = getattr(health, "total", 0)
                if in_call:
                    blockers.append(f"in_call={in_call}")
                if registered:
                    blockers.append(f"registered={registered}")
                if total and not self.uas:
                    blockers.append(f"registry_uas={total}")
            except Exception as e:
                logger.warning(
                    f"SipManager registry health check failed during recycle gate: {e}"
                )
                blockers.append("registry_health_error")
        idle_seconds = keepalive_thresholds()["idle_recycle_seconds"]
        last_activity = getattr(self, "_last_activity_at", now)
        idle_for = now - last_activity
        if idle_for < idle_seconds:
            blockers.append(f"idle={max(0.0, idle_for):.3f}s<{idle_seconds:g}s")
        return blockers

    async def _maybe_recycle(self, now: float | None = None) -> bool:
        """在空闲时执行受控回收：stop() 排空/销毁后置 exit_requested。

        阈值来自 sip_endpoint 软上限/回收请求，或 request_recycle() 显式请求。
        有活动 UA/呼叫、busy、pending 命令或活动时间不足时只延后（记录一次告警），
        绝不中断在途调用。
        """
        if getattr(self, "exit_requested", False) or getattr(self, "_recycle_in_progress", False):
            return False
        thresholds = keepalive_thresholds()
        if not thresholds["recycle_enabled"]:
            self._recycle_defer_logged = False
            return False
        if now is None:
            now = self._now()
        reason = getattr(self, "_recycle_reason", None)
        threshold_reason = check_keepalive_thresholds()
        if not reason:
            stats = keepalive_stats()
            if stats.get("recycle_requested"):
                reason = stats.get("recycle_reason") or threshold_reason
            elif threshold_reason:
                reason = threshold_reason
        if not reason:
            self._recycle_defer_logged = False
            return False
        blockers = await self._idle_blockers(now)
        if blockers:
            if not self._recycle_defer_logged:
                logger.warning(
                    f"SipManager recycle deferred: reason={reason} "
                    f"blockers={','.join(blockers)}"
                )
                self._recycle_defer_logged = True
            return False
        self._recycle_in_progress = True
        try:
            stats = keepalive_stats()
            logger.info(
                f"SipManager performing controlled recycle: reason={reason} "
                f"count={stats.get('count')} rss_bytes={stats.get('rss_bytes')} "
                f"generation={stats.get('generation')}"
            )
            await self.stop()
        except Exception as e:
            logger.error(
                f"SipManager controlled recycle stop() error (continuing exit): {e}",
                exc_info=True,
            )
        finally:
            consume_recycle_request()
            if self._recycle_reason == reason:
                self._recycle_reason = None
            self._recycle_defer_logged = False
            self._recycle_in_progress = False
            self.exit_requested = True
        return True

    async def _recycle_monitor(self) -> None:
        """周期检查回收条件；异常记录后继续，不拖垮主服务。"""
        while self._running and not self.exit_requested:
            try:
                interval = keepalive_thresholds()["recycle_check_seconds"]
                await asyncio.sleep(max(0.05, float(interval)))
                if not self._running or self.exit_requested:
                    break
                await self._maybe_recycle()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"SipManager recycle monitor error (ignored): {e}", exc_info=True)

    async def run(self) -> int:
        """主运行循环：受控回收或 stop() 后以退出码 0 结束，由 systemd 拉起。"""
        await self.start()
        try:
            while self._running and not self.exit_requested:
                await asyncio.sleep(0.2)
        except asyncio.CancelledError:
            pass
        finally:
            await self.stop()
        if self.exit_requested:
            logger.info("SipManager run loop exiting for controlled recycle (exit code 0)")
        return 0

    async def stop(self):
        """停止 SipManager（幂等；先取消回收监控任务再排空销毁）"""
        if self._stop_done:
            return
        self._stop_done = True
        logger.info("Stopping SipManager...")
        self._running = False

        task = self._recycle_task
        self._recycle_task = None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as e:
                logger.warning(f"Error stopping recycle monitor task: {e}")

        # 关闭所有 UA
        for ua_id in list(self.uas.keys()):
            try:
                await self.uas[ua_id].shutdown()
            except Exception as e:
                logger.error(f"Error shutting down UA {ua_id}: {e}")
        self.uas.clear()

        # 销毁 PJSIP Endpoint（释放 worker 线程）
        await SipUserAgent.destroy_endpoint()

        # 停止事件桥接
        await self._event_bridge.stop()

        # 关闭 socket 服务
        if self._server:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

        # 清理 socket 文件
        if os.path.exists(self.socket_path):
            os.unlink(self.socket_path)

        logger.info("SipManager stopped")


async def main():
    """SipManager 主入口"""
    import sys
    sys.path.insert(0, "/opt/AutoTestForIPPBX")

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s"
    )

    from app.config import get_settings
    settings = get_settings()

    # 支持多个 registrar 逗号分隔（方案A：允许同时测试 198.51.100.1 和 198.51.100.6）
    allowed_registrars = None
    allowed_targets = None
    if settings.sip_registrar:
        allowed_registrars = [r.strip() for r in settings.sip_registrar.split(",") if r.strip()]
        allowed_targets = [r.split(":")[0] for r in allowed_registrars]

    manager = SipManager(
        socket_path=settings.sip_socket_path,
        allowed_registrars=allowed_registrars,
        allowed_targets=allowed_targets,
    )

    # 信号处理
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(
            sig,
            functools.partial(lambda: asyncio.create_task(manager.stop()))
        )

    return await manager.run()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
