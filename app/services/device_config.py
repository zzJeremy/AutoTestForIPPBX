"""Resolve a selected database device into the runtime ``device_config`` contract.

该模块只依赖 models/core；凭据解密经 DeviceRepository 注入，保持
services → repositories → security 的分层方向。
"""

from __future__ import annotations

from typing import Any, Optional, Protocol

from app.core.errors import InvalidInputError, NotFoundError
from app.models.device import Device


class _DeviceRepository(Protocol):
    async def get(self, id: int) -> Optional[Device]: ...

    async def list(self, **kwargs) -> tuple[list[Device], int]: ...

    def decrypt_credentials(
        self,
        device: Device,
        *,
        include_sip: bool = True,
        include_web: bool = True,
    ) -> dict[str, Optional[str]]: ...


def _enum_value(value: Any) -> Any:
    return getattr(value, "value", value)


def _registrar(ip_address: str, port: int) -> str:
    host = str(ip_address).strip()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"{host}:{port}"


async def resolve_current_device_config(
    device_repo: _DeviceRepository,
    *,
    overrides: Optional[dict] = None,
) -> dict:
    """解析执行级默认设备（无用例绑定时的回退）。

    Web 执行不再有“使用全局配置”的隐式回退：未配置设备时必须明确失败；
    恰好一台设备时自动使用；存在多台设备时无法猜测执行对象，同样明确失败，
    要求请求指定 device_id 或在用例上绑定主叫设备。
    """
    items, total = await device_repo.list(page=1, page_size=2)
    if total == 0:
        raise InvalidInputError("未配置被测设备，请先到设备管理添加被测设备")
    if total > 1:
        raise InvalidInputError(
            "检测到多台被测设备且未指定执行设备；请在请求中选择设备，或在用例上绑定主叫设备"
        )
    if not items:
        raise InvalidInputError("被测设备列表为空，请刷新后重试")

    resolved = await resolve_device_config(
        device_repo,
        device_id=items[0].id,
        overrides=overrides,
    )
    # 唯一设备必然存在；保留类型收窄，避免把 Optional 泄露给执行链路。
    if resolved is None:
        raise InvalidInputError("被测设备配置解析失败，请检查设备配置")
    return resolved


async def resolve_device_config(
    device_repo: _DeviceRepository,
    *,
    device_id: Optional[int],
    overrides: Optional[dict] = None,
) -> Optional[dict]:
    """解析设备配置；显式 ``overrides`` 的字段优先于 DB 解析值。

    未选择 ``device_id`` 时保持旧契约：显式配置原样复制，空配置存为 ``None``。
    选择设备后，IP/端口用于推导 ``registrar`` 与 ``sip_registrar``；SIP/Web
    明文由 repository 解密。显式密码覆盖会跳过对应解密，允许历史 hash-only
    设备在调用方明确提供新明文时继续执行。
    """
    explicit = dict(overrides or {})
    if device_id is None:
        return explicit or None

    device = await device_repo.get(device_id)
    if device is None:
        raise NotFoundError(f"Device {device_id} not found")

    include_sip = not any(key in explicit for key in ("sip_password", "password"))
    include_web = "web_password" not in explicit
    credentials = device_repo.decrypt_credentials(
        device,
        include_sip=include_sip,
        include_web=include_web,
    )

    ip_address = str(device.ip_address)
    port = int(device.port or 5060)
    registrar = _registrar(ip_address, port)
    sip_user = device.sip_user or device.sip_extension
    web_user = device.web_user

    resolved: dict[str, Any] = {
        "device_id": device.id,
        "device_name": device.name,
        "device_type": _enum_value(device.device_type),
        "ip_address": ip_address,
        "target_ip": ip_address,
        "ip": ip_address,
        "port": port,
        "target_port": port,
        "sip_port": port,
        "registrar": registrar,
        "sip_registrar": registrar,
        "sip_user": sip_user,
        "sip_username": sip_user,
        "sip_extension": device.sip_extension,
        "sip_password": credentials.get("sip_password"),
        "web_url": device.web_url or f"http://{ip_address}",
        "web_user": web_user,
        "web_username": web_user,
        "web_password": credentials.get("web_password"),
    }
    resolved.update(explicit)
    return resolved


def callee_device_config(device_config: Optional[dict]) -> Optional[dict]:
    """取嵌套的被叫侧设备配置（跨机对呼时由 resolve_case_device_config 写入）。

    顶层扁平字段始终是主叫侧设备；``callee_device`` 存在且非空时表示被叫 UA
    应注册到另一台设备。
    """
    if not isinstance(device_config, dict):
        return None
    nested = device_config.get("callee_device")
    return nested if isinstance(nested, dict) and nested else None


def resolve_role_registrar(device_config: Optional[dict]) -> str:
    """从一侧设备的扁平配置推导 registrar（取白名单首个地址）。"""
    if not isinstance(device_config, dict):
        return ""
    from app.core.sip_registrar import first_registrar

    source = device_config.get("sip_registrar") or device_config.get("registrar") or ""
    return first_registrar(str(source)) if source else ""


async def resolve_case_device_config(
    device_repo: _DeviceRepository,
    test_case,
    *,
    default_config: Optional[dict] = None,
) -> dict:
    """按用例解析执行设备配置（多设备对呼对测的核心契约）。

    解析优先级：
    1. 用例 ``caller_device_id`` 绑定 → 从 DB 解析主叫侧设备（顶层扁平字段）；
    2. 未绑定时使用执行级 ``default_config``（提交时已解析的设备配置）；
    3. 都没有 → 按唯一设备自动解析（多台设备明确报错，不静默回退）。

    被叫侧：``callee_device_id`` 非空且不等于主叫设备时，从 DB 解析被叫侧
    设备并写入嵌套 ``callee_device``（跨机对呼）；为空或同机时本机对呼，
    被叫 UA 注册到主叫侧设备（历史行为不变）。

    Raises:
        NotFoundError: 绑定的设备 ID 不存在。
        InvalidInputError: 无任何可用设备来源，或多台设备且未指定。
    """
    caller_device_id = getattr(test_case, "caller_device_id", None)
    if caller_device_id:
        caller = await resolve_device_config(device_repo, device_id=caller_device_id)
        if caller is None:
            raise InvalidInputError(
                f"用例绑定的主叫设备 {caller_device_id} 解析失败，请检查设备配置"
            )
    elif default_config:
        caller = dict(default_config)
    else:
        caller = await resolve_current_device_config(device_repo)

    callee_device_id = getattr(test_case, "callee_device_id", None)
    if callee_device_id and callee_device_id != caller.get("device_id"):
        callee = await resolve_device_config(device_repo, device_id=callee_device_id)
        if callee is None:
            raise InvalidInputError(
                f"用例绑定的被叫设备 {callee_device_id} 解析失败，请检查设备配置"
            )
        caller["callee_device"] = callee
    return caller
