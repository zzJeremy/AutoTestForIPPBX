"""PBX 设备日志模块 API。

只读查询 + 只读 SSH 探测；**不提供设备配置写入接口**。启用/修改
``/examplevendor/etc/*.conf`` 必须走 ``scripts/atip lease`` + 维护窗口。
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from starlette.responses import FileResponse

from app.api.deps import get_repos
from app.config import get_settings
from app.models.pbx_log import UgLogEvent
from app.repositories import Repositories
from app.security.deps import require_scope_when_enabled
from app.services.device_access import ssh_params_from_device
from app.services.pbx_log.es import EsClient
from app.services.pbx_log.logger_conf import conf_issues
from app.services.pbx_log.probe import probe_device
from app.services.pbx_log.session import UgLogSessionManager
from app.services.pbx_log.writer import BoardWriteTarget, apply_logger_profile

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/pbx-log", tags=["pbx-log"])


class ProbeRequest(BaseModel):
    device_id: int = Field(..., description="被测设备 ID")


class LoggerUpdateRequest(BaseModel):
    """单板 [Logger] 热更新请求。"""

    profile: Literal["off", "minimal", "signaling", "user_line", "media", "normal", "diag"] | None = None
    disp: Literal[0, 1, 2] | None = None
    addr: str | None = None
    port: int | None = Field(None, ge=1024, le=65535)
    file: str | None = None
    modules: dict[str, int] | None = None
    dry_run: bool = True
    confirm: bool = False


def _lease_active(device_ip: str) -> tuple[bool, dict | None]:
    """检查 /var/lock 下是否有未过期 lease（写设备前强制）。"""
    lock_dir = Path(os.getenv("ATIP_LOCK_DIR", "/var/lock"))
    info_path = lock_dir / f"atip-{device_ip}.lock" / "info.json"
    try:
        info = json.loads(info_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return False, None
    return time.time() <= float(info.get("expires_at", 0)), info


def _paths() -> tuple[Path, Path, Path]:
    settings = get_settings()
    base = Path(settings.pbx_log_dir or str(Path(settings.data_dir) / "pbx_log"))
    spool = base / "spool"
    state = Path(settings.pbx_log_receiver_state_file or str(base / "receiver_state.json"))
    return base, spool, state


def _manager(repos: Repositories) -> UgLogSessionManager:
    settings = get_settings()
    base, spool, _ = _paths()
    es = None
    if settings.pbx_log_es_enabled:
        es = EsClient(
            base_url=settings.pbx_log_es_url,
            log_index=settings.pbx_log_es_index,
            timeout=settings.pbx_log_es_timeout_sec,
            max_events=settings.pbx_log_es_max_events,
        )
    return UgLogSessionManager(
        repos,
        pbx_log_dir=base,
        spool_dir=spool,
        tz=ZoneInfo(getattr(settings, "device_timezone", "Asia/Shanghai")),
        window_slack_sec=settings.pbx_log_window_slack_sec,
        max_events=settings.pbx_log_max_events_per_session,
        es_client=es,
    )


def _board_dict(board) -> dict:
    logger_conf = board.logger_config or {}
    return {
        "id": board.id,
        "device_id": board.device_id,
        "board_ip": board.board_ip,
        "ssh_ip": board.ssh_ip,
        "backplane_ip": board.backplane_ip,
        "main_slot": board.main_slot,
        "board_name": board.board_name,
        "board_type": board.board_type,
        "slot": board.slot,
        "conf_path": board.conf_path,
        "logger_config": logger_conf,
        "source_mode": board.source_mode,
        "reachable": board.reachable,
        "last_seen_at": board.last_seen_at.isoformat() if board.last_seen_at else None,
        "last_error": board.last_error,
        "issues": _logger_issues(board),
        "notes": board.notes,
    }


def _logger_issues(board) -> list[str]:
    config = board.logger_config
    if not isinstance(config, dict):
        return []
    from app.services.pbx_log.logger_conf import LoggerConfig

    parsed = LoggerConfig(
        disp=config.get("disp"),
        file=config.get("file"),
        addr=config.get("addr"),
        port=config.get("port"),
        modules={
            str(key): int(value)
            for key, value in (config.get("modules") or {}).items()
            if isinstance(value, (int, float, str)) and str(value).lstrip("-").isdigit()
        },
    )
    return conf_issues(parsed, board_type=board.board_type or "csu")


_SESSION_FIELDS = (
    "id", "session_key", "execution_id", "test_case_id", "result_id", "device_id",
    "case_code", "status", "source_mode", "boards", "board_map", "match_keys",
    "profile", "started_at", "ended_at", "event_count", "finding_count",
    "truncated", "archive_path", "archive_sha256", "error", "details",
)
_EVENT_FIELDS = (
    "id", "session_id", "seq", "ts", "board", "board_ip", "board_type", "module",
    "level", "protocol", "message", "direction", "call_key", "uuid", "call_id",
    "cr", "e1", "channel", "cic", "line_no", "caller", "callee", "line",
    "parsed", "packet_id", "packet_line",
)
_FINDING_FIELDS = (
    "id", "session_id", "rule_id", "severity", "verdict", "message", "call_key",
    "board", "event_seq_start", "event_seq_end", "details",
)


def _serialize(obj, fields: tuple[str, ...], *, iso_fields: frozenset[str] = frozenset()) -> dict:
    """按字段元组导出 ORM 行；时间字段统一 ISO 字符串，None 保持 None。"""
    data = {}
    for name in fields:
        value = getattr(obj, name)
        if name in iso_fields and value is not None:
            value = value.isoformat()
        data[name] = value
    return data


def _session_dict(session) -> dict:
    return _serialize(session, _SESSION_FIELDS, iso_fields=frozenset({"started_at", "ended_at"}))


def _event_dict(event) -> dict:
    return _serialize(event, _EVENT_FIELDS, iso_fields=frozenset({"ts"}))


def _finding_dict(finding) -> dict:
    return _serialize(finding, _FINDING_FIELDS)


@router.get("/health")
async def health() -> dict:
    """接收端 spool 状态 + ES 可用性。"""
    settings = get_settings()
    _, _, state_path = _paths()
    receiver: dict = {"ok": False, "state_file": str(state_path)}
    try:
        payload = json.loads(state_path.read_text(encoding="utf-8"))
        mtime = datetime.fromtimestamp(state_path.stat().st_mtime, tz=timezone.utc)
        age = (datetime.now(timezone.utc) - mtime).total_seconds()
        payload["stale"] = age > 60
        payload["age_seconds"] = round(age, 1)
        receiver = {**payload, "ok": not payload["stale"]}
    except FileNotFoundError:
        receiver["error"] = "接收端状态文件不存在（服务可能未启动）"
    except Exception as exc:  # noqa: BLE001
        receiver["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"

    es_health = {"ok": False, "enabled": settings.pbx_log_es_enabled}
    if settings.pbx_log_es_enabled:
        async with EsClient(
            base_url=settings.pbx_log_es_url,
            log_index=settings.pbx_log_es_index,
            timeout=settings.pbx_log_es_timeout_sec,
        ) as es:
            es_health = {"enabled": True, **await es.health()}
    return {
        "module_enabled": settings.pbx_log_enabled,
        "receiver": receiver,
        "es": es_health,
    }


@router.get("/rules")
async def list_scenario_rules() -> dict:
    """返回基于真机探索的场景正则规则目录。"""
    from app.services.pbx_log.rules import list_rules

    return {"rules": list_rules()}


@router.get("/profiles")
async def list_profiles() -> dict:
    """返回分级日志档位 → 各板型模块集合（供开关 API/前端选择）。"""
    from app.services.pbx_log.logger_conf import PROFILE_MODULES

    return {
        "profiles": {
            name: {board: list(modules) for board, modules in levels.items()}
            for name, levels in PROFILE_MODULES.items()
        }
    }


@router.get("/boards")
async def list_boards(
    device_id: Optional[int] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    repos: Repositories = Depends(get_repos),
) -> dict:
    filters = {"device_id": device_id} if device_id is not None else {}
    rows, total = await repos.pbx_log_board.list(
        page=page, page_size=page_size, order_by="id", descending=False, **filters
    )
    return {"items": [_board_dict(row) for row in rows], "total": total}


@router.post("/probe")
async def probe(
    request: ProbeRequest,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("pbx_log:write")),
) -> dict:
    """只读探测单板 conf（经主控 SSH 跳板），并保存配置快照。"""
    settings = get_settings()
    device = await repos.device.get(request.device_id)
    if device is None:
        raise HTTPException(status_code=404, detail="设备不存在")
    try:
        credentials = repos.device.decrypt_credentials(
            device, include_sip=False, include_web=False, include_ssh=True
        )
        params = ssh_params_from_device(device, credentials)
        boards = await probe_device(
            params["host"],
            username=params["username"],
            password=params["password"],
            line_cards=settings.pbx_log_line_card_hosts,
            timeout=10.0,
        )
        await _manager(repos).persist_boards(device.id, boards)
        return {
            "ok": any(board.reachable for board in boards),
            "items": [
                {
                    "name": board.name,
                    "board_type": board.board_type,
                    "slot": board.slot,
                    "ip": board.ip,
                    "ssh_ip": board.ssh_ip,
                    "backplane_ip": (board.extra or {}).get("main_backplane_ip"),
                    "main_slot": (board.extra or {}).get("main_slot"),
                    "source_mode": board.logger.source_mode if board.logger else None,
                    "logger_config": {
                        "disp": board.logger.disp,
                        "file": board.logger.file,
                        "addr": board.logger.addr,
                        "port": board.logger.port,
                        "modules": board.logger.modules,
                    } if board.logger else None,
                    "reachable": board.reachable,
                    "issues": (board.extra or {}).get("logger_issues"),
                    "error": board.error,
                }
                for board in boards
            ],
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning("PBX 日志配置探测 API 失败 device=%s: %s", device.id, type(exc).__name__)
        raise HTTPException(status_code=502, detail="设备日志配置探测失败") from None


@router.post("/boards/{board_id}/logger")
async def update_board_logger(
    board_id: int,
    request: LoggerUpdateRequest,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("pbx_log:write")),
) -> dict:
    """单板 [Logger] 热更新；默认 dry-run，confirm=True 才落盘。

    写设备前必须有未过期 lease（`scripts/atip lease <device> acquire`）。
    """
    board = await repos.pbx_log_board.get(board_id)
    if board is None:
        raise HTTPException(status_code=404, detail="单板不存在")
    device = await repos.device.get(board.device_id)
    if device is None:
        raise HTTPException(status_code=404, detail="设备不存在")
    locked, lease_info = _lease_active(device.ip_address)
    # dry-run 只读 conf，不需要 lease；真正落盘才必须持 lease。
    if not request.dry_run and not locked:
        raise HTTPException(
            status_code=409,
            detail=f"设备 {device.ip_address} 无有效 lease，禁止写配置；先执行 scripts/atip lease {device.ip_address} acquire",
        )
    if not request.dry_run and not request.confirm:
        raise HTTPException(status_code=400, detail="confirm=true 才能落盘；dry_run=false 时必须显式确认")
    try:
        credentials = repos.device.decrypt_credentials(
            device, include_sip=False, include_web=False, include_ssh=True
        )
        from app.services.device_access import ssh_params_from_device

        params = ssh_params_from_device(device, credentials)
        host = board.ssh_ip or board.board_ip
        target = BoardWriteTarget(
            board_name=board.board_name,
            host=host,
            board_type=board.board_type or "csu",
            tunnel_host=params["host"] if host != params["host"] else None,
            board_ip=board.board_ip,
        )
        settings = get_settings()
        default_addr = None
        default_port = None
        if request.disp == 2 and not request.addr:
            if (board.board_name or "").startswith("csu"):
                # 主控可直达平台接收端。
                default_addr = settings.pbx_log_platform_host
                default_port = settings.pbx_log_receiver_port
            else:
                # 接口板无 30.x 路由，默认送主控背板 relay，再汇入平台。
                default_addr = board.backplane_ip
                default_port = settings.pbx_log_relay_port
            if not default_addr:
                raise HTTPException(
                    status_code=400,
                    detail="接口板缺少主控背板地址，请先探测设备（/api/pbx-log/probe）",
                )
        base, _, _ = _paths()
        result = await apply_logger_profile(
            target,
            username=params["username"],
            password=params["password"],
            profile=request.profile,
            disp=request.disp,
            addr=request.addr,
            port=request.port,
            file=request.file,
            modules=request.modules,
            default_addr=default_addr,
            default_port=default_port,
            dry_run=request.dry_run,
            local_backup_dir=base / "backups" / datetime.now().strftime("%Y%m%d-%H%M%S"),
        )
        if not request.dry_run and result.changed:
            await repos.pbx_log_board.update(
                board.id,
                logger_config=result.after,
                source_mode=(
                    "network" if result.after.get("disp") == 2
                    else "file" if result.after.get("disp") == 1
                    else "cli" if result.after.get("disp") == 0 else None
                ),
                reachable=True,
            )
        return {
            "ok": result.error is None,
            "dry_run": result.dry_run,
            "changed": result.changed,
            "board": board.board_name,
            "host": host,
            "changes": result.changes,
            "before": result.before,
            "after": result.after,
            "sha256_before": result.sha256_before,
            "sha256_after": result.sha256_after,
            "backup_path": result.backup_path,
            "lease": {
                "agent": (lease_info or {}).get("agent"),
                "expires_iso": (lease_info or {}).get("expires_iso"),
            },
        }
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("PBX 日志配置写入失败 board=%s: %s", board_id, type(exc).__name__)
        raise HTTPException(status_code=502, detail=f"日志配置写入失败: {str(exc)[:200]}") from None


@router.get("/sessions")
async def list_sessions(
    execution_id: Optional[int] = Query(None),
    test_case_id: Optional[int] = Query(None),
    device_id: Optional[int] = Query(None),
    case_code: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    repos: Repositories = Depends(get_repos),
) -> dict:
    filters = {
        key: value
        for key, value in {
            "execution_id": execution_id,
            "test_case_id": test_case_id,
            "device_id": device_id,
            "case_code": case_code,
            "status": status,
        }.items()
        if value is not None
    }
    rows, total = await repos.pbx_log_session.list(
        page=page, page_size=page_size, **filters
    )
    return {"items": [_session_dict(row) for row in rows], "total": total}


@router.get("/sessions/{session_key}")
async def get_session(session_key: str, repos: Repositories = Depends(get_repos)) -> dict:
    return await _manager(repos).summary(session_key)


@router.post("/sessions/{session_key}/finalize")
async def finalize_session(
    session_key: str,
    repos: Repositories = Depends(get_repos),
    _admin: dict = Depends(require_scope_when_enabled("pbx_log:write")),
) -> dict:
    """手动收尾未完成的会话（不修改设备）。"""
    manager = _manager(repos)
    try:
        return await manager.finalize_session(session_key)
    finally:
        await manager.aclose()


@router.get("/sessions/{session_key}/events")
async def list_events(
    session_key: str,
    board: Optional[str] = Query(None),
    protocol: Optional[str] = Query(None),
    call_key: Optional[str] = Query(None),
    call_id: Optional[str] = Query(None),
    uuid: Optional[str] = Query(None),
    cr: Optional[str] = Query(None),
    e1: Optional[str] = Query(None),
    channel: Optional[str] = Query(None),
    cic: Optional[str] = Query(None),
    line_no: Optional[str] = Query(None),
    caller: Optional[str] = Query(None),
    callee: Optional[str] = Query(None),
    module: Optional[str] = Query(None),
    level: Optional[str] = Query(None),
    keyword: Optional[str] = Query(None),
    regex: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(200, ge=1, le=1000),
    repos: Repositories = Depends(get_repos),
) -> dict:
    session = await repos.pbx_log_session.get_by(session_key=session_key)
    if session is None:
        raise HTTPException(status_code=404, detail="日志会话不存在")
    query = select(UgLogEvent).where(UgLogEvent.session_id == session.id)
    for field_name, value in {
        "board": board,
        "protocol": protocol,
        "call_key": call_key,
        "call_id": call_id,
        "uuid": uuid,
        "cr": cr,
        "e1": e1,
        "channel": channel,
        "cic": cic,
        "line_no": line_no,
        "caller": caller,
        "callee": callee,
        "module": module,
        "level": level,
    }.items():
        if value is not None:
            query = query.where(getattr(UgLogEvent, field_name) == value)
    if keyword:
        query = query.where(UgLogEvent.line.ilike(f"%{keyword}%"))
    if regex:
        if len(regex) > 300:
            raise HTTPException(status_code=400, detail="正则过长（最多 300 字符）")
        query = query.where(UgLogEvent.line.op("~")(regex))
    count_query = select(func.count()).select_from(query.subquery())
    total = int((await repos.session.execute(count_query)).scalar() or 0)
    rows = list(
        (
            await repos.session.execute(
                query.order_by(UgLogEvent.seq.asc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        ).scalars().all()
    )
    return {"items": [_event_dict(row) for row in rows], "total": total}


@router.get("/sessions/{session_key}/findings")
async def list_findings(
    session_key: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(200, ge=1, le=1000),
    repos: Repositories = Depends(get_repos),
) -> dict:
    session = await repos.pbx_log_session.get_by(session_key=session_key)
    if session is None:
        raise HTTPException(status_code=404, detail="日志会话不存在")
    rows, total = await repos.pbx_log_finding.list(
        page=page,
        page_size=page_size,
        order_by="id",
        descending=False,
        session_id=session.id,
    )
    return {"items": [_finding_dict(row) for row in rows], "total": total}


@router.get("/sessions/{session_key}/export")
async def export_session(session_key: str, repos: Repositories = Depends(get_repos)) -> FileResponse:
    """下载原始证据 gzip（路径由服务端会话记录决定，禁止请求指定文件）。"""
    session = await repos.pbx_log_session.get_by(session_key=session_key)
    if session is None:
        raise HTTPException(status_code=404, detail="日志会话不存在")
    if not session.archive_path:
        raise HTTPException(status_code=404, detail="该会话尚无证据归档")
    base, _, _ = _paths()
    path = (base / session.archive_path).resolve()
    if not path.is_relative_to(base.resolve()):
        raise HTTPException(status_code=400, detail="非法证据路径")
    if not path.exists():
        raise HTTPException(status_code=404, detail="证据文件不存在")
    return FileResponse(
        path,
        media_type="application/gzip",
        filename=f"pbx-log-{session_key}.jsonl.gz",
    )
