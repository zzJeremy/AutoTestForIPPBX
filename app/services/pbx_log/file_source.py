"""单板日志文件读取（``[Logger] disp=1``）。

设备默认是 ``disp=2`` 网络外送；部分现场用 ``disp=1`` 写本地文件。
本模块提供只读 SSH 读取：

- 只允许 ``/examplevendor/`` 下的路径，拒绝 shell 元字符与 ``..``；
- 用 ``tail -c <bytes>`` 限定读取量，避免把整个日志拉回平台；
- 每行仍走 ``parser.parse_line``，保留原文与板位；
- 主控直连，线卡经主控 SSH 隧道（与 probe 一致）。

不做设备写操作；文件路径来自设备 conf 的 ``[Logger] file``。
"""

from __future__ import annotations

import asyncio
import logging
import shlex
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable, Sequence
from zoneinfo import ZoneInfo

from app.services.pbx_log.parser import UgLogRecord, parse_raw_lines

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
    "FileSource",
    "build_tail_command",
    "collect_board_files",
    "parse_file_text",
    "validate_log_path",
]

_FORBIDDEN = ("..", ";", "|", "&", "$", "`", "\n", "\r", ">", "<")


def validate_log_path(path: str | None) -> str | None:
    """校验并返回文件路径；非法/空/``/dev/null`` 返回 None。"""
    if not path:
        return None
    value = str(path).strip()
    if value in {"/dev/null", "", "-"}:
        return None
    if any(token in value for token in _FORBIDDEN):
        return None
    if not value.startswith("/examplevendor/"):
        return None
    return value


def build_tail_command(path: str, max_bytes: int = 2_000_000) -> str:
    """生成只读 tail 命令（路径已校验 + shell 转义）。"""
    safe = validate_log_path(path)
    if safe is None:
        raise ValueError(f"非法日志路径: {path!r}")
    size = max(4096, min(int(max_bytes), 20_000_000))
    return f"tail -c {size} {shlex.quote(safe)}"


def parse_file_text(
    text: str,
    *,
    board_name: str | None,
    board_ip: str | None,
    now: datetime,
    tz: ZoneInfo,
    packet_id: str,
) -> list[UgLogRecord]:
    """解析文件正文（按物理行），补板位与来源标记。"""
    records = parse_raw_lines(text.splitlines(), now=now, tz=tz, packet_id=packet_id)
    for record in records:
        if board_ip and not record.board_ip:
            record.board_ip = board_ip
        record.extra["source"] = "file"
        record.extra["file_board"] = board_name
    return records


@dataclass(slots=True)
class FileSource:
    """一块板的文件日志来源。"""

    board_name: str
    host: str
    path: str
    board_ip: str | None = None
    use_tunnel: bool = False


async def collect_board_files(
    sources: Iterable[FileSource],
    *,
    main_host: str,
    username: str,
    password: str,
    now: datetime,
    tz: ZoneInfo,
    max_bytes: int = 2_000_000,
    timeout: float = 15.0,
) -> tuple[list[UgLogRecord], list[str]]:
    """读取多个单板文件；返回 (records, errors)。

    主控连接失败时，直连来源仍会尝试；线卡来源记为错误。
    """
    import asyncssh

    records: list[UgLogRecord] = []
    errors: list[str] = []
    main_conn = None
    try:
        main_conn = await asyncssh.connect(
            main_host,
            username=username,
            password=password,
            **_SSH_DEFAULTS,
            connect_timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001
        errors.append(f"主控 {main_host} 连接失败: {type(exc).__name__}")

    async def read_one(conn, source: FileSource) -> None:
        try:
            command = build_tail_command(source.path, max_bytes)
            result = await asyncio.wait_for(conn.run(command, check=False), timeout=timeout)
            text = result.stdout or ""
            if not text.strip():
                return
            records.extend(
                parse_file_text(
                    text,
                    board_name=source.board_name,
                    board_ip=source.board_ip or source.host,
                    now=now,
                    tz=tz,
                    packet_id=f"file:{source.board_name}:{source.host}",
                )
            )
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{source.board_name}({source.host}) 读取失败: {type(exc).__name__}")

    try:
        for source in sources:
            try:
                if source.use_tunnel:
                    if main_conn is None:
                        errors.append(f"{source.board_name}: 无主控隧道，跳过")
                        continue
                    async with asyncssh.connect(
                        source.host,
                        username=username,
                        password=password,
                        **_SSH_DEFAULTS,
                        tunnel=main_conn,
                        connect_timeout=timeout,
                    ) as conn:
                        await read_one(conn, source)
                elif main_conn is not None and source.host == main_host:
                    # 主控自身复用已建连接，避免 sshd MaxSessions 限制。
                    await read_one(main_conn, source)
                else:
                    async with asyncssh.connect(
                        source.host,
                        username=username,
                        password=password,
                        **_SSH_DEFAULTS,
                        connect_timeout=timeout,
                    ) as conn:
                        await read_one(conn, source)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{source.board_name}({source.host}) 连接失败: {type(exc).__name__}")
    finally:
        if main_conn is not None:
            main_conn.close()
            try:
                await main_conn.wait_closed()
            except Exception:  # noqa: BLE001
                pass
    return records, errors


def sources_from_rows(
    rows: Sequence,
    *,
    main_host: str,
) -> list[FileSource]:
    """从 ``pbx_log_boards`` 行构建文件来源（仅 disp=1 且有合法 file）。"""
    result: list[FileSource] = []
    for row in rows:
        config = getattr(row, "logger_config", None) or {}
        if not isinstance(config, dict):
            continue
        if config.get("disp") != 1 and config.get("source_mode") != "file":
            continue
        path = validate_log_path(config.get("file"))
        if path is None:
            continue
        host = str(getattr(row, "ssh_ip", None) or getattr(row, "board_ip", "") or "").strip()
        if not host:
            continue
        result.append(
            FileSource(
                board_name=str(getattr(row, "board_name", "unknown") or "unknown"),
                host=host,
                path=path,
                board_ip=host,
                use_tunnel=host != main_host,
            )
        )
    return result
