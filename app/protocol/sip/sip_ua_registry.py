"""
SIP UA 注册表模块

提供多 UA 注册表，管理 SipUserAgent 实例生命周期；
聚合状态供 F017 监控；执行白名单校验（OCR blocker #3）；提供健康检查。

依据: ADR-003 M8 UA 容器与状态
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from app.protocol.sip.sip_validators import validate_registrar, validate_to_uri

if TYPE_CHECKING:
    from app.protocol.sip.sip_endpoint import SipEndpoint
    from app.protocol.sip.sip_event_bridge import SipEventBridge
    from app.protocol.sip.sip_user_agent import SipUserAgent

logger = logging.getLogger(__name__)


@dataclass
class UaStatus:
    """UA 状态快照"""
    ua_id: str
    uri: str
    registered: bool
    call_id: str | None
    state: str
    last_event_at: datetime | None = None


@dataclass
class RegistryHealth:
    """注册表健康状态"""
    total: int
    registered: int
    in_call: int
    pjsip_endpoint_running: bool
    mock_mode: bool


@dataclass
class AccountConfig:
    """账户配置（用于 create 方法）"""
    ua_id: str
    registrar: str
    username: str
    password: str
    local_port: int = 0
    use_tls: bool = False
    display_name: str = ""


class SipUaRegistry:
    """
    SIP UA 注册表。

    管理多个 SipUserAgent 实例的生命周期，
    提供状态聚合、白名单校验、健康检查。

    依据: ADR-003 M8 UA 容器与状态
    """

    def __init__(
        self,
        endpoint: SipEndpoint,
        event_bridge: SipEventBridge | None = None,
        allowed_registrars: list[str] | None = None,
        allowed_targets: list[str] | None = None,
    ):
        self._endpoint = endpoint
        self._event_bridge = event_bridge
        self._allowed_registrars = allowed_registrars or []
        self._allowed_targets = allowed_targets or []
        self._uas: dict[str, SipUserAgent] = {}
        self._last_events: dict[str, datetime] = {}

    @property
    def mock_mode(self) -> bool:
        return self._endpoint.mock_mode

    @property
    def endpoint(self) -> SipEndpoint:
        return self._endpoint

    def update_whitelists(
        self,
        allowed_registrars: list[str],
        allowed_targets: list[str],
    ) -> None:
        """运行期同步白名单，供 SipManager 避免直接修改注册表私有属性。"""
        self._allowed_registrars = allowed_registrars
        self._allowed_targets = allowed_targets

    def _validate_registrar(self, registrar: str) -> bool:
        """验证 registrar 是否在白名单中（委托 sip_validators）"""
        return validate_registrar(registrar, self._allowed_registrars)

    def _validate_target(self, target: str) -> bool:
        """验证 target 是否在白名单中（委托 sip_validators）"""
        return validate_to_uri(target, self._allowed_targets)

    async def create(self, config: AccountConfig) -> str:
        """
        创建并注册 UA。

        Args:
            config: 账户配置

        Returns:
            ua_id

        Raises:
            ValueError: ua_id 已存在、配置无效、白名单拒绝
        """
        # 校验 ua_id
        if not config.ua_id or not isinstance(config.ua_id, str) or len(config.ua_id) > 64:
            raise ValueError("Invalid ua_id: must be non-empty string (max 64 chars)")

        if config.ua_id in self._uas:
            raise ValueError(f"UA {config.ua_id} already exists")

        # 校验 password
        if not config.password:
            raise ValueError("password is required (OCR blocker #2)")

        # 校验 registrar 白名单
        if not self._validate_registrar(config.registrar):
            raise ValueError(f"Registrar {config.registrar} not in whitelist")

        # 创建 SipUserAgent
        from app.protocol.sip.sip_user_agent import SipUAConfig
        ua_config = SipUAConfig(
            ua_id=config.ua_id,
            registrar=config.registrar,
            username=config.username,
            password=config.password,
            local_port=config.local_port,
            use_tls=config.use_tls,
            display_name=config.display_name,
        )

        from app.protocol.sip.sip_user_agent import SipUserAgent
        ua = SipUserAgent(ua_config, endpoint=self._endpoint)

        # 注册事件回调
        ua.on("registered", lambda data: self._on_ua_event(config.ua_id, "registered", data))
        ua.on("registration_failed", lambda data: self._on_ua_event(config.ua_id, "registration_failed", data))
        ua.on("call_state", lambda data: self._on_ua_event(config.ua_id, "call_state", data))

        # 启动并注册
        await ua.start()
        await ua.register(
            username=config.username,
            password=config.password,
            registrar=config.registrar,
        )

        # 加入注册表
        self._uas[config.ua_id] = ua
        self._last_events[config.ua_id] = datetime.now()

        # 触发事件
        if self._event_bridge:
            from app.protocol.sip.sip_event_bridge import SipEvent
            await self._event_bridge.publish(SipEvent(
                type="sip:ua_created",
                ua_id=config.ua_id,
                payload={"registrar": config.registrar},
            ))

        logger.info(f"UA {config.ua_id} created and registered")
        return config.ua_id

    async def create_batch(
        self,
        configs: list[AccountConfig],
        concurrency: int = 50,
        rate_per_sec: float = 0,
    ) -> list[str]:
        """批量创建 UA，semaphore 控制并发 + 可选令牌桶限速

        设计文档 §4/P1-6: REGISTER 令牌桶限速，避免触发 IPPBX 注册限流。
        当 rate_per_sec > 0 时，每个注册操作之间强制间隔 1/rate_per_sec 秒，
        附加 ±100ms 随机抖动避免惊群。

        Args:
            configs: 账户配置列表
            concurrency: 最大并发数，默认 50
            rate_per_sec: 注册速率限制（每秒），0 表示不限速。推荐 10。

        Returns:
            成功创建的 ua_id 列表
        """
        if not configs:
            return []

        logger.info(f"Batch creating {len(configs)} UAs with concurrency={concurrency}, rate={rate_per_sec}/s")
        sem = asyncio.Semaphore(concurrency)
        results: list[str | None] = [None] * len(configs)

        # 令牌桶限速（设计文档 §4/P1-6）：rate_per_sec=0 时仅受 sem 限制。
        interval = 1.0 / rate_per_sec if rate_per_sec > 0 else 0.0
        _rate_limiter = asyncio.Semaphore(1) if interval else None

        async def _create_one(index: int, config: AccountConfig):
            async with sem:
                if _rate_limiter is not None:
                    async with _rate_limiter:
                        # 基础间隔 + 随机抖动（±100ms）
                        import random
                        delay = max(0, interval + random.uniform(-0.1, 0.1))
                        if delay > 0:
                            await asyncio.sleep(delay)
                try:
                    ua_id = await self.create(config)
                    results[index] = ua_id
                    return ua_id
                except Exception as e:
                    logger.error(f"Failed to create UA {config.ua_id}: {e}")
                    return None

        tasks = [_create_one(i, cfg) for i, cfg in enumerate(configs)]
        await asyncio.gather(*tasks, return_exceptions=True)

        # 过滤成功的结果
        success_ids = [ua_id for ua_id in results if ua_id is not None]
        logger.info(f"Batch created {len(success_ids)}/{len(configs)} UAs")
        return success_ids

    async def destroy_batch(self, ua_ids: list[str], concurrency: int = 50) -> int:
        """批量销毁 UA

        Args:
            ua_ids: UA ID 列表
            concurrency: 最大并发数

        Returns:
            成功销毁的数量
        """
        if not ua_ids:
            return 0

        logger.info(f"Batch destroying {len(ua_ids)} UAs with concurrency={concurrency}")
        sem = asyncio.Semaphore(concurrency)
        success_count = 0

        async def _destroy_one(ua_id: str):
            nonlocal success_count
            async with sem:
                try:
                    await self.destroy(ua_id)
                    success_count += 1
                except Exception as e:
                    logger.error(f"Failed to destroy UA {ua_id}: {e}")

        tasks = [_destroy_one(ua_id) for ua_id in ua_ids]
        await asyncio.gather(*tasks, return_exceptions=True)

        logger.info(f"Batch destroyed {success_count}/{len(ua_ids)} UAs")
        return success_count

    async def destroy(self, ua_id: str) -> None:
        """
        销毁 UA。

        Args:
            ua_id: UA ID

        Raises:
            ValueError: ua_id 不存在
        """
        if ua_id not in self._uas:
            raise ValueError(f"UA {ua_id} not found")

        ua = self._uas[ua_id]
        try:
            await ua.shutdown()
        except Exception as e:
            logger.error(f"UA {ua_id} shutdown error: {e}")
        finally:
            # 无论是否异常，都从注册表删除（避免泄漏）
            del self._uas[ua_id]
            self._last_events.pop(ua_id, None)

        # 触发事件
        if self._event_bridge:
            from app.protocol.sip.sip_event_bridge import SipEvent
            await self._event_bridge.publish(SipEvent(
                type="sip:ua_destroyed",
                ua_id=ua_id,
            ))

        logger.info(f"UA {ua_id} destroyed")

    def get(self, ua_id: str) -> SipUserAgent | None:
        """获取 UA 实例"""
        return self._uas.get(ua_id)

    def list_status(self) -> list[UaStatus]:
        """列出所有 UA 状态"""
        result = []
        for ua_id, ua in self._uas.items():
            state = "registered" if ua.is_registered else "unregistered"
            if ua.call_id:
                state = "in_call"

            result.append(UaStatus(
                ua_id=ua_id,
                uri=ua.uri,
                registered=ua.is_registered,
                call_id=ua.call_id,
                state=state,
                last_event_at=self._last_events.get(ua_id),
            ))
        return result

    async def health(self) -> RegistryHealth:
        """获取注册表健康状态"""
        total = len(self._uas)
        registered = sum(1 for ua in self._uas.values() if ua.is_registered)
        in_call = sum(1 for ua in self._uas.values() if ua.call_id)

        endpoint_running = False
        try:
            from app.protocol.sip.sip_endpoint import EndpointState
            endpoint_running = self._endpoint.state == EndpointState.RUNNING
        except Exception:
            pass

        return RegistryHealth(
            total=total,
            registered=registered,
            in_call=in_call,
            pjsip_endpoint_running=endpoint_running,
            mock_mode=self.mock_mode,
        )

    async def shutdown_all(self) -> None:
        """并行关闭所有 UA"""
        if not self._uas:
            return

        uas = dict(self._uas)
        results = await asyncio.gather(
            *[ua.shutdown() for ua in uas.values()],
            return_exceptions=True,
        )

        for ua_id, result in zip(uas.keys(), results, strict=True):
            if isinstance(result, Exception):
                logger.error(f"UA {ua_id} shutdown error: {result}")

        self._uas.clear()
        self._last_events.clear()
        logger.info(f"Shutdown all UAs ({len(uas)} total)")

    def _on_ua_event(self, ua_id: str, event_type: str, data: dict) -> None:
        """记录 UA 最近事件时间"""
        self._last_events[ua_id] = datetime.now()
