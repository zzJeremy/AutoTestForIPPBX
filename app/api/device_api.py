"""
设备管理 API
/api/device
"""

import asyncio
import logging
import socket
import time
import uuid
from typing import Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.deps import get_repos, page_data, parse_enum_or_400
from app.api.schemas import (
    ApiResponse,
    DeviceBusinessVerifyData,
    DeviceCreate,
    DeviceCreatedData,
    DeviceDbCheckFailureData,
    DeviceDbCheckSuccessData,
    DeviceHealthCheck,
    DeviceNumbersData,
    DevicePageData,
    DevicePrefixesData,
    DeviceResponse,
    DeviceSshCheckFailureData,
    DeviceSshCheckSuccessData,
    DeviceUpdate,
    DeviceUpdatedData,
    TestbedCreatedData,
)
from app.models.device import Device, DeviceStatus, DeviceType
from app.repositories import Repositories
from app.security.deps import require_scope_when_enabled
from app.security.device_credentials import device_has_secret
from app.services import device_access, preflight_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/device", tags=["device"])


_PROBE_TIMEOUT = 2.0
_PING_TIMEOUT = 3.0


def _invalidate_preflight_cache(device_id: int) -> None:
    """设备配置/凭据/状态变更后清理预检缓存；异常不影响 API 成功返回。"""
    try:
        preflight_service.invalidate_device(int(device_id))
    except Exception:  # noqa: BLE001
        logger.warning("Failed to invalidate preflight cache for device %s", device_id, exc_info=True)


async def _ping(host: str) -> dict:
    """ICMP 探测；ping 不存在时返回 unknown，不伪造 reachable。"""
    start = time.perf_counter()
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            "ping", "-c", "1", "-W", str(int(_PROBE_TIMEOUT)), host,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        returncode = await asyncio.wait_for(proc.wait(), timeout=_PING_TIMEOUT)
        status = "reachable" if returncode == 0 else "unreachable"
    except FileNotFoundError:
        return {"status": "unknown", "error": "ping not installed"}
    except asyncio.TimeoutError:
        if proc and proc.returncode is None:
            proc.kill()
            await proc.wait()
        status = "unreachable"
    except OSError as exc:
        return {"status": "unknown", "error": type(exc).__name__}

    return {"status": status, "response_time": round(time.perf_counter() - start, 3)}


def _sip_options_sync(host: str, port: int, timeout: float = _PROBE_TIMEOUT) -> dict:
    """发送 SIP OPTIONS 并解析状态码；无响应时返回 fail。"""
    call_id = uuid.uuid4().hex
    branch = f"z9hG4bK{uuid.uuid4().hex[:16]}"
    from_tag = uuid.uuid4().hex[:8]
    message = (
        f"OPTIONS sip:{host}:{port} SIP/2.0\r\n"
        f"Via: SIP/2.0/UDP {host}:{port};branch={branch}\r\n"
        "Max-Forwards: 70\r\n"
        f"From: <sip:probe@{host}>;tag={from_tag}\r\n"
        f"To: <sip:{host}>\r\n"
        f"Call-ID: {call_id}\r\n"
        "CSeq: 1 OPTIONS\r\n"
        f"Contact: <sip:probe@{host}:{port}>\r\n"
        "Content-Length: 0\r\n\r\n"
    )

    start = time.perf_counter()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(timeout)
            sock.sendto(message.encode("ascii", "ignore"), (host, int(port)))
            data, _ = sock.recvfrom(65535)
    except OSError as exc:
        return {"status": "fail", "code": None, "error": type(exc).__name__}

    first_line = data.decode("utf-8", "replace").split("\r\n", 1)[0]
    parts = first_line.split()
    code = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else None
    return {
        "status": "ok" if code is not None else "fail",
        "code": code,
        "response_time": round(time.perf_counter() - start, 3),
    }


async def _web_probe(device: Device) -> dict:
    """HTTP 探测；有响应即视为 Web 服务可达，状态码单独返回。"""
    url = device.web_url or f"http://{device.ip_address}"
    start = time.perf_counter()
    try:
        async with httpx.AsyncClient(
            timeout=_PROBE_TIMEOUT,
            verify=False,
            follow_redirects=False,
        ) as client:
            response = await client.get(url)
    except httpx.HTTPError as exc:
        return {"status": "fail", "code": None, "error": type(exc).__name__}

    return {
        "status": "ok" if response.status_code < 500 else "fail",
        "code": response.status_code,
        "response_time": round(time.perf_counter() - start, 3),
    }


async def _probe_device(device: Device) -> dict:
    """并行探测 Ping / SIP OPTIONS / Web，异常不得伪装成 ok。"""
    start = time.perf_counter()
    ping_result, sip_result, web_result = await asyncio.gather(
        _ping(device.ip_address),
        asyncio.to_thread(
            _sip_options_sync,
            device.ip_address,
            int(device.port or 5060),
        ),
        _web_probe(device),
        return_exceptions=True,
    )

    def _normalize(result, failure_status: str) -> dict:
        if isinstance(result, Exception):
            return {"status": failure_status, "code": None, "error": type(result).__name__}
        return result

    ping = _normalize(ping_result, "unreachable")
    sip = _normalize(sip_result, "fail")
    web = _normalize(web_result, "fail")

    return {
        "device_id": device.id,
        "name": device.name,
        "ip_address": device.ip_address,
        "sip_status": sip.get("status", "fail"),
        "web_status": web.get("status", "fail"),
        "ping_status": ping.get("status", "unknown"),
        "sip_code": sip.get("code"),
        "web_code": web.get("code"),
        "response_time": round(time.perf_counter() - start, 3),
    }


def _device_response(device: Device) -> DeviceResponse:
    """DeviceResponse 统一构造（列表/详情共用），凭据只暴露 has_secret。"""
    return DeviceResponse(
        id=device.id,
        name=device.name,
        device_type=device.device_type.value if device.device_type else None,
        ip_address=device.ip_address,
        port=device.port,
        status=device.status.value if device.status else None,
        sip_user=device.sip_user,
        sip_extension=device.sip_extension,
        web_url=device.web_url,
        web_user=device.web_user,
        ssh_user=device.ssh_user,
        ssh_port=device.ssh_port,
        db_user=device.db_user,
        db_port=device.db_port,
        has_secret=device_has_secret(device),
        description=device.description,
        location=device.location,
        created_at=device.created_at,
        updated_at=device.updated_at,
    )


@router.get("/list", response_model=ApiResponse[DevicePageData])
async def list_devices(
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页数量"),
    device_type: Optional[str] = Query(None, description="设备类型筛选"),
    status: Optional[str] = Query(None, description="状态筛选"),
    repos: Repositories = Depends(get_repos),
):
    """获取设备列表"""
    try:
        filters = {}
        if device_type:
            filters["device_type"] = DeviceType(device_type)
        status_filter = parse_enum_or_400(status, DeviceStatus)
        if status_filter is not None:
            filters["status"] = status_filter

        items, total = await repos.device.list(
            page=page,
            page_size=page_size,
            **filters,
        )

        return ApiResponse(
            success=True,
            data=page_data([_device_response(item) for item in items], total, page, page_size),
        )
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to list devices")
        raise HTTPException(status_code=500, detail="internal error")


@router.get("/detail/{device_id}", response_model=ApiResponse[DeviceResponse])
async def get_device_detail(
    device_id: int,
    repos: Repositories = Depends(get_repos),
):
    """获取设备详情"""
    device = await repos.device.get(device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")

    return ApiResponse(success=True, data=_device_response(device))


@router.post("/create", response_model=ApiResponse[DeviceCreatedData])
async def create_device(
    device: DeviceCreate,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("device:write")),
):
    """创建设备（多设备架构：支持配置多台被测设备做对呼对测）"""
    try:
        # 验证设备类型
        try:
            device_type = DeviceType(device.device_type)
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid device type: {device.device_type}. Valid values: {[d.value for d in DeviceType]}"
            )

        # 写入数据库
        new_device = await repos.device.create(
            name=device.name,
            device_type=device_type,
            ip_address=device.ip_address,
            port=device.port,
            status=DeviceStatus.OFFLINE,
            sip_user=device.sip_user,
            sip_password=device.sip_password,
            sip_extension=device.sip_extension,
            web_url=device.web_url,
            web_user=device.web_user,
            web_password=device.web_password,
            ssh_user=device.ssh_user,
            ssh_port=device.ssh_port,
            ssh_password=device.ssh_password,
            db_user=device.db_user,
            db_port=device.db_port,
            db_password=device.db_password,
            description=device.description,
            location=device.location,
        )
        await repos.session.commit()
        _invalidate_preflight_cache(new_device.id)

        logger.info(f"Device created: {device.name} (id={new_device.id})")
        return ApiResponse(
            success=True,
            message="Device created",
            data={
                "id": new_device.id,
                "name": device.name,
                "has_secret": device_has_secret(new_device),
            }
        )

    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to create device")
        raise HTTPException(status_code=500, detail="internal error")


@router.put("/update/{device_id}", response_model=ApiResponse[DeviceUpdatedData])
async def update_device(
    device_id: int,
    device: DeviceUpdate,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("device:write")),
):
    """更新设备"""
    try:
        existing = await repos.device.get(device_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Device not found")

        update_data = device.model_dump(exclude_unset=True)
        if "device_type" in update_data and update_data["device_type"]:
            update_data["device_type"] = DeviceType(update_data["device_type"])
        if "status" in update_data and update_data["status"]:
            update_data["status"] = DeviceStatus(update_data["status"])

        updated = await repos.device.update(device_id, **update_data)
        await repos.session.commit()
        _invalidate_preflight_cache(device_id)

        logger.info(f"Device updated: {device_id}")
        return ApiResponse(
            success=True,
            message="Device updated",
            data={
                "id": device_id,
                "has_secret": device_has_secret(updated) if updated else device_has_secret(existing),
            },
        )
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to update device")
        raise HTTPException(status_code=500, detail="internal error")


@router.delete("/delete/{device_id}", response_model=ApiResponse[None])
async def delete_device(
    device_id: int,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("device:write")),
):
    """删除设备"""
    try:
        deleted = await repos.device.delete(device_id)
        await repos.session.commit()
        if not deleted:
            raise HTTPException(status_code=404, detail="Device not found")
        _invalidate_preflight_cache(device_id)

        logger.info(f"Device deleted: {device_id}")
        return ApiResponse(
            success=True,
            message="Device deleted",
        )
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to delete device")
        raise HTTPException(status_code=500, detail="internal error")


@router.get("/types", response_model=list[str])
async def list_device_types():
    """获取所有设备类型"""
    return [d.value for d in DeviceType]


# ---- 设备能力检查（ippbx 库直连 / SSH 主控 / 配置生效判据） ----

async def _device_with_credentials(
    device_id: int,
    repos: Repositories,
    *,
    include_ssh: bool = False,
    include_db: bool = False,
):
    """取设备记录并按需解密 SSH/DB 凭据（解密失败转 400，凭据不回显）。"""
    device = await repos.device.get(device_id)
    if not device:
        raise HTTPException(status_code=404, detail=f"Device {device_id} not found")
    try:
        credentials = repos.device.decrypt_credentials(
            device,
            include_sip=False,
            include_web=False,
            include_ssh=include_ssh,
            include_db=include_db,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=400,
            detail=f"设备凭据不可用，请到设备管理重新保存 SSH/数据库密码: {exc}",
        ) from exc
    return device, credentials


def _access_result_payload(result: dict) -> dict:
    """过滤能力检查结果，绝不回显密码字段。"""
    return {k: v for k, v in result.items() if "password" not in k}


@router.post("/check/db/{device_id}", response_model=ApiResponse[DeviceDbCheckSuccessData | DeviceDbCheckFailureData])
async def check_device_db(
    device_id: int,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("device:write")),
):
    """检查设备 ippbx 库连通性与关键表（num_list/route_list/num_business）。"""
    try:
        device, credentials = await _device_with_credentials(device_id, repos, include_db=True)
        result = await device_access.check_device_db(device, credentials)
        return ApiResponse(
            success=bool(result.get("ok")),
            message="数据库检查完成" if result.get("ok") else "数据库检查失败",
            data=_access_result_payload(result),
        )
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to check device db")
        raise HTTPException(status_code=500, detail="internal error")


@router.post("/check/ssh/{device_id}", response_model=ApiResponse[DeviceSshCheckSuccessData | DeviceSshCheckFailureData])
async def check_device_ssh(
    device_id: int,
    payload: Optional[dict] = None,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("device:write")),
):
    """SSH 到设备主控执行只读探活命令（默认 ``echo ok``；可传 {"command": "..."}）。"""
    command = "echo ok"
    if isinstance(payload, dict) and payload.get("command"):
        command = str(payload["command"])
        if len(command) > 500:
            raise HTTPException(status_code=400, detail="命令过长（≤500 字符）")
    try:
        device, credentials = await _device_with_credentials(device_id, repos, include_ssh=True)
        result = await device_access.check_device_ssh(device, credentials, command=command)
        return ApiResponse(
            success=bool(result.get("ok")),
            message="SSH 检查完成" if result.get("ok") else "SSH 检查失败",
            data=_access_result_payload(result),
        )
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to check device ssh")
        raise HTTPException(status_code=500, detail="internal error")


@router.get("/db/numbers/{device_id}", response_model=ApiResponse[DeviceNumbersData])
async def list_device_numbers(
    device_id: int,
    fxs: bool = Query(False, description="true=FXS 模拟用户，false=IP 用户(SIP)"),
    length: int = Query(6, ge=1, le=20, description="号码位数"),
    limit: int = Query(50, ge=1, le=1000, description="返回上限"),
    repos: Repositories = Depends(get_repos),
):
    """列出设备上可注册的本局号码（用例自动填充号码来源）。"""
    try:
        device, credentials = await _device_with_credentials(device_id, repos, include_db=True)
        numbers = await device_access.list_device_numbers(
            device, credentials, fxs=fxs, length=length, limit=limit
        )
        return ApiResponse(success=True, data={"items": numbers, "total": len(numbers)})
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to list device numbers")
        raise HTTPException(status_code=500, detail="internal error")


@router.get("/db/prefixes/{device_id}", response_model=ApiResponse[DevicePrefixesData])
async def list_device_prefixes(device_id: int, repos: Repositories = Depends(get_repos)):
    """读取设备出局路由规则（route_list.dial_rule）作为字冠来源。"""
    try:
        device, credentials = await _device_with_credentials(device_id, repos, include_db=True)
        prefixes = await device_access.list_device_prefixes(device, credentials)
        return ApiResponse(success=True, data={"items": prefixes, "total": len(prefixes)})
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to list device prefixes")
        raise HTTPException(status_code=500, detail="internal error")


@router.post("/db/verify-business/{device_id}", response_model=ApiResponse[DeviceBusinessVerifyData])
async def verify_device_business(
    device_id: int,
    payload: dict,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("device:write")),
):
    """网管配置修改后的生效判据：查 num_business 实际状态并与期望比对。

    body: {number, business_id? | forward_type?(unconditional/no_answer/busy),
           expected_enable?=true, expected_value?=null}
    """
    number = str(payload.get("number") or "").strip()
    if not number:
        raise HTTPException(status_code=400, detail="必须提供 number")
    try:
        device, credentials = await _device_with_credentials(device_id, repos, include_db=True)
        result = await device_access.verify_device_business(
            device,
            credentials,
            number=number,
            business_id=payload.get("business_id"),
            forward_type=payload.get("forward_type"),
            expected_enable=bool(payload.get("expected_enable", True)),
            expected_value=payload.get("expected_value"),
        )
        return ApiResponse(
            success=bool(result["ok"]),
            message="配置已生效" if result["ok"] else "配置未生效或与期望不符",
            data=_access_result_payload(result),
        )
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception:
        logger.exception("Failed to verify device business")
        raise HTTPException(status_code=500, detail="internal error")


@router.post("/health-check", response_model=ApiResponse[list[DeviceHealthCheck]])
async def health_check_devices(
    device_ids: Optional[list[int]] = None,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("device:write")),
):
    """设备健康检查

    T-G-FUNC-10 修复：实现真实的健康检查 —
    - ICMP ping（subprocess）判断网络连通性；
    - SIP OPTIONS（UDP）判断 SIP 信令可达性；
    - HTTP GET（httpx）判断 Web 管理可达性。
    三种探测并行执行，结果通过 DeviceHealthCheck 返回。
    """
    try:
        # 收集待检查的设备
        devices: list[Device] = []
        if device_ids:
            for device_id in device_ids:
                device = await repos.device.get(device_id)
                if device:
                    devices.append(device)
        else:
            items, _ = await repos.device.list(page=1, page_size=100)
            devices = list(items)

        # 并行探测所有设备（每台设备内部再并行三种探测）
        probe_results = await asyncio.gather(
            *(_probe_device(d) for d in devices),
            return_exceptions=True,
        )

        results: list[DeviceHealthCheck] = []
        for device, probe in zip(devices, probe_results, strict=True):
            if isinstance(probe, BaseException):
                logger.warning(f"Health check for device {device.id} failed: {probe}")
                results.append(DeviceHealthCheck(
                    device_id=device.id,
                    name=device.name,
                    ip_address=device.ip_address,
                    sip_status="fail",
                    web_status="fail",
                    ping_status="unreachable",
                ))
                continue
            results.append(DeviceHealthCheck(
                device_id=probe["device_id"],
                name=probe["name"],
                ip_address=probe["ip_address"],
                sip_status=probe["sip_status"],
                web_status=probe["web_status"],
                ping_status=probe["ping_status"],
                sip_code=probe["sip_code"],
                web_code=probe["web_code"],
            ))

        return ApiResponse(
            success=True,
            data=results,
        )

    except Exception as e:
        logger.error(f"Health check failed: {e}")
        raise HTTPException(status_code=500, detail="internal error")


@router.post("/testbed/create", response_model=ApiResponse[TestbedCreatedData])
async def create_testbed(
    name: str,
    device_ids: list[int],
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("device:write")),
):
    """创建测试床"""
    try:
        devices = []
        for device_id in device_ids:
            device = await repos.device.get(device_id)
            if device:
                devices.append({
                    "id": device.id,
                    "name": device.name,
                    "type": device.device_type.value if device.device_type else None,
                })

        for device_id in device_ids:
            _invalidate_preflight_cache(device_id)

        logger.info(f"Testbed created: {name} with {len(devices)} devices")
        return ApiResponse(
            success=True,
            message="Testbed created",
            data={"name": name, "devices": devices}
        )
    except Exception:
        logger.exception("Failed to create testbed")
        raise HTTPException(status_code=500, detail="internal error")
