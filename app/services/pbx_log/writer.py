"""单板 ``[Logger]`` 热更新（只读探测 → 计算 diff → 备份 → 写入 → 校验）。

用户实测确认：修改 ``/examplevendor/etc/<board>.conf`` 的 ``[Logger]`` 后**无需重启**
板守护进程，热生效。本模块据此提供写能力，但仍坚持：

- 必须持 ``scripts/atip lease``（API/调用方校验）；
- 写前设备侧 ``.bak.<timestamp>`` + 平台侧备份；
- 默认 dry-run，只有 ``confirm=True`` 才落盘；
- 只改 ``[Logger]`` 段，保留注释/其他段；
- 写后 SHA256 校验，不一致立即从备份恢复。

设备侧命令一次 exec 完成；线卡经主控 SSH 隧道。所有路径只允许
``/examplevendor/etc/<csu|teu|siu|miu>.conf``。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from app.services.pbx_log.logger_conf import (
    build_logger_updates,
    conf_path_for,
    parse_logger_conf,
    update_logger_text,
)

logger = logging.getLogger(__name__)

# 服务进程（ippbx）不能依赖 /home/ippbx/.ssh 默认私钥/配置；显式关闭自动发现。
_SSH_DEFAULTS = dict(
    known_hosts=None,
    client_keys=[],
    agent_path=None,
    config=None,
    x509_trusted_certs=[],
    x509_trusted_cert_paths=[],
)

__all__ = [
    "BoardWriteTarget",
    "LoggerWriteError",
    "apply_logger_profile",
    "read_board_conf",
    "render_board_conf",
    "write_board_conf",
]

_SAFE_CONF_RE = re.compile(r"^/examplevendor/etc/(csu|teu|siu|miu)\.conf$")


class LoggerWriteError(RuntimeError):
    """日志配置读取/写入/校验失败。"""


@dataclass(slots=True)
class BoardWriteTarget:
    """写入目标：板名、SSH 管理地址、板型、隧道主控。"""

    board_name: str
    host: str
    board_type: str
    tunnel_host: str | None = None
    board_ip: str | None = None


@dataclass(slots=True)
class WriteResult:
    board_name: str
    host: str
    board_type: str
    dry_run: bool
    changed: bool
    changes: list[str] = field(default_factory=list)
    before: dict = field(default_factory=dict)
    after: dict = field(default_factory=dict)
    backup_path: str | None = None
    sha256_before: str | None = None
    sha256_after: str | None = None
    error: str | None = None


def _logger_snapshot(config) -> dict:
    return {
        "disp": config.disp,
        "addr": config.addr,
        "port": config.port,
        "file": config.file,
        "modules": dict(config.modules),
    }


async def _close_pair(conn, main) -> None:
    if main is None:
        return
    conn.close()
    main.close()
    try:
        await conn.wait_closed()
        await main.wait_closed()
    except Exception:  # noqa: BLE001
        pass


def _conf_path(board_type: str) -> str:
    path = conf_path_for(board_type)
    if not _SAFE_CONF_RE.match(path):
        raise LoggerWriteError(f"非法 conf 路径: {path}")
    return path


async def _connect(target: BoardWriteTarget, username: str, password: str, timeout: float):
    import asyncssh

    if target.tunnel_host and target.host != target.tunnel_host:
        main = await asyncssh.connect(
            target.tunnel_host,
            username=username,
            password=password,
            **_SSH_DEFAULTS,
            connect_timeout=timeout,
        )
        conn = await asyncssh.connect(
            target.host,
            username=username,
            password=password,
            **_SSH_DEFAULTS,
            tunnel=main,
            connect_timeout=timeout,
        )
        return conn, main
    conn = await asyncssh.connect(
        target.host,
        username=username,
        password=password,
        **_SSH_DEFAULTS,
        connect_timeout=timeout,
    )
    return conn, None


async def read_board_conf(
    target: BoardWriteTarget,
    *,
    username: str,
    password: str,
    timeout: float = 12.0,
) -> str:
    path = _conf_path(target.board_type)
    conn, main = await _connect(target, username, password, timeout)
    try:
        result = await asyncio.wait_for(
            conn.run(f"base64 {path}", check=False), timeout=timeout
        )
        if result.returncode not in (0, None):
            raise LoggerWriteError(f"读取 {path} 失败 rc={result.returncode}")
        raw = (result.stdout or "").strip()
        if not raw:
            raise LoggerWriteError(f"{path} 为空或不可读")
        try:
            # conf 可能含 GBK/非法 UTF-8 注释；latin-1 做 1:1 字节映射，
            # 保证只改 [Logger] 的 ASCII 行、其余字节原样回写。
            return base64.b64decode(raw).decode("latin-1")
        except Exception as exc:  # noqa: BLE001
            raise LoggerWriteError(f"解码 {path} 失败: {type(exc).__name__}") from exc
    finally:
        await _close_pair(conn, main)


def render_board_conf(
    original: str,
    *,
    board_type: str,
    profile: str | None = None,
    disp: int | None = None,
    addr: str | None = None,
    port: int | None = None,
    file: str | None = None,
    modules: Mapping[str, int] | None = None,
    default_addr: str | None = None,
    default_port: int | None = None,
) -> tuple[str, list[str], dict]:
    if disp == 2 and not addr and default_addr:
        addr = default_addr
        if port is None and default_port:
            port = int(default_port)
    updates = build_logger_updates(
        board_type,
        profile=profile,
        disp=disp,
        addr=addr,
        port=port,
        file=file,
        modules=modules,
    )
    if not updates:
        raise LoggerWriteError("没有需要更新的 [Logger] 字段")
    if updates.get("disp") == "2":
        if not updates.get("addr") or updates["addr"] in {"0.0.0.0", "::"}:
            raise LoggerWriteError("disp=2 必须提供非 0.0.0.0 的 addr")
        try:
            port_value = int(updates.get("port") or 0)
        except ValueError:
            port_value = 0
        if not (1024 <= port_value <= 65535):
            raise LoggerWriteError("disp=2 的 port 必须 ∈[1024,65535]")
    new_text, changes = update_logger_text(original, updates)
    return new_text, changes, _logger_snapshot(parse_logger_conf(new_text))


def _write_command(path: str, content_b64: str, backup_suffix: str) -> str:
    backup = f"{path}.bak.{backup_suffix}"
    # 注意：设备 shell 为 busybox；base64 -d / sha256sum 已实测存在。
    return (
        "set -e; "
        "orig=$(awk '$2==\"/examplevendor\"{print $4}' /proc/mounts | head -1); "
        "case \"$orig\" in *rw*) ;; *) mount -o remount,rw /examplevendor ;; esac; "
        f"cp {path} {backup}; "
        f"printf '%s' '{content_b64}' | base64 -d > /tmp/.uglog.conf.new; "
        f"cp /tmp/.uglog.conf.new {path}; sync; "
        "case \"$orig\" in *rw*) ;; *) mount -o remount,ro /examplevendor ;; esac; "
        f"sha256sum {path}"
    )


async def write_board_conf(
    target: BoardWriteTarget,
    new_text: str,
    *,
    username: str,
    password: str,
    dry_run: bool = True,
    timeout: float = 15.0,
    backup_suffix: str | None = None,
    local_backup_dir: Path | None = None,
) -> WriteResult:
    path = _conf_path(target.board_type)
    before_text = await read_board_conf(
        target, username=username, password=password, timeout=timeout
    )
    sha_before = hashlib.sha256(before_text.encode("latin-1")).hexdigest()
    before = parse_logger_conf(before_text)
    after = parse_logger_conf(new_text)
    # 与 new_text 对比得到可读 diff（按 [Logger] 现有键 + 新键）
    changes = _diff_logger(before, after)
    result = WriteResult(
        board_name=target.board_name,
        host=target.host,
        board_type=target.board_type,
        dry_run=dry_run,
        changed=bool(changes),
        changes=changes,
        before=_logger_snapshot(before),
        after=_logger_snapshot(after),
        sha256_before=sha_before,
    )
    if dry_run or not changes:
        return result
    if local_backup_dir is not None:
        local_backup_dir.mkdir(parents=True, exist_ok=True)
        local_path = local_backup_dir / f"{target.host}-{target.board_type}.conf"
        local_path.write_bytes(before_text.encode("latin-1"))
        result.backup_path = str(local_path)

    suffix = backup_suffix or time.strftime("%Y%m%d-%H%M%S")
    content_b64 = base64.b64encode(new_text.encode("latin-1")).decode("ascii")
    command = _write_command(path, content_b64, suffix)
    conn, main = await _connect(target, username, password, timeout)
    try:
        run = await asyncio.wait_for(conn.run(command, check=False), timeout=timeout + 5)
        if run.returncode not in (0, None):
            raise LoggerWriteError(
                f"写入 {path} 失败 rc={run.returncode}: {(run.stderr or '')[:200]}"
            )
        output = (run.stdout or "").strip().splitlines()
        remote_sha = output[-1].split()[0] if output else ""
    finally:
        await _close_pair(conn, main)
    readback = await read_board_conf(
        target, username=username, password=password, timeout=timeout
    )
    sha_after = hashlib.sha256(readback.encode("latin-1")).hexdigest()
    result.sha256_after = sha_after
    expected = hashlib.sha256(new_text.encode("latin-1")).hexdigest()
    if sha_after != expected:
        # 立即回滚
        try:
            await _rollback(target, username, password, timeout, suffix)
        except Exception:  # noqa: BLE001
            logger.error("PBX 日志配置回滚失败 %s %s", target.host, path)
        raise LoggerWriteError(
            f"写入校验失败 {target.host} {path}: remote={remote_sha[:12]} readback={sha_after[:12]}"
        )
    return result


async def _rollback(
    target: BoardWriteTarget,
    username: str,
    password: str,
    timeout: float,
    suffix: str,
) -> None:
    path = _conf_path(target.board_type)
    backup = f"{path}.bak.{suffix}"
    command = (
        "set -e; "
        "orig=$(awk '$2==\"/examplevendor\"{print $4}' /proc/mounts | head -1); "
        "case \"$orig\" in *rw*) ;; *) mount -o remount,rw /examplevendor ;; esac; "
        f"cp {backup} {path}; sync; "
        "case \"$orig\" in *rw*) ;; *) mount -o remount,ro /examplevendor ;; esac; "
        f"sha256sum {path}"
    )
    conn, main = await _connect(target, username, password, timeout)
    try:
        await asyncio.wait_for(conn.run(command, check=False), timeout=timeout)
    finally:
        await _close_pair(conn, main)


def _diff_logger(before, after) -> list[str]:
    changes: list[str] = []
    for name in ("disp", "addr", "port", "file"):
        old = getattr(before, name)
        new = getattr(after, name)
        if old != new:
            changes.append(f"{name}: {old} -> {new}")
    keys = sorted(set(before.modules) | set(after.modules))
    for key in keys:
        old = before.modules.get(key)
        new = after.modules.get(key)
        if old != new:
            changes.append(f"{key}: {old} -> {new}")
    return changes


async def apply_logger_profile(
    target: BoardWriteTarget,
    *,
    username: str,
    password: str,
    profile: str | None = None,
    disp: int | None = None,
    addr: str | None = None,
    port: int | None = None,
    file: str | None = None,
    modules: Mapping[str, int] | None = None,
    default_addr: str | None = None,
    default_port: int | None = None,
    dry_run: bool = True,
    timeout: float = 15.0,
    local_backup_dir: Path | None = None,
) -> WriteResult:
    original = await read_board_conf(
        target, username=username, password=password, timeout=timeout
    )
    new_text, _, _ = render_board_conf(
        original,
        board_type=target.board_type,
        profile=profile,
        disp=disp,
        addr=addr,
        port=port,
        file=file,
        modules=modules,
        default_addr=default_addr,
        default_port=default_port,
    )
    return await write_board_conf(
        target,
        new_text,
        username=username,
        password=password,
        dry_run=dry_run,
        timeout=timeout,
        local_backup_dir=local_backup_dir,
    )
