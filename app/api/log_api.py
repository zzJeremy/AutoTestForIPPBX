"""FB02 系统日志查看 API。

只读取 settings.data_dir/logs/app.log；请求不能指定文件路径。
日志按追加顺序写入，因此倒序返回即为时间倒序。
"""

import logging
import re
from enum import Enum
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.config import get_settings

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/logs", tags=["logs"])

_LOG_LEVEL_PATTERN = re.compile(r"\]\s+(DEBUG|INFO|WARN|WARNING|ERROR):")


class LogLevel(str, Enum):
    """FB02 支持的日志级别；WARN 同时匹配标准库输出的 WARNING。"""

    DEBUG = "DEBUG"
    INFO = "INFO"
    WARN = "WARN"
    ERROR = "ERROR"


class LogResponse(BaseModel):
    """最新日志行及应用 limit 前的匹配总数。"""

    lines: list[str]
    total: int


def _log_path() -> Path:
    """固定日志位置，不接受任何请求参数。"""
    return Path(get_settings().data_dir) / "logs" / "app.log"


def _read_log_lines() -> list[str]:
    path = _log_path()
    try:
        return path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []


def _matches_level(line: str, level: LogLevel | None) -> bool:
    if level is None:
        return True
    match = _LOG_LEVEL_PATTERN.search(line)
    if match is None:
        return False
    actual_level = match.group(1)
    return actual_level == level.value or (level is LogLevel.WARN and actual_level == "WARNING")


@router.get("", response_model=LogResponse)
async def get_logs(
    level: LogLevel | None = Query(None, description="日志级别：DEBUG/INFO/WARN/ERROR"),
    keyword: str | None = Query(None, description="不区分大小写的全文关键字"),
    limit: int = Query(100, ge=1, le=1000, description="返回的最新日志行数"),
) -> LogResponse:
    """返回固定应用日志文件的最新匹配行；total 为 limit 应用前的匹配数。"""
    try:
        lines = await run_in_threadpool(_read_log_lines)
    except Exception:
        # 文件系统/解码细节只进入服务端日志，HTTP 响应不得泄露路径。
        logger.exception("Failed to read application logs")
        raise HTTPException(status_code=500, detail="Unable to read application logs") from None

    needle = (keyword or "").casefold()
    matching_lines = [
        line
        for line in reversed(lines)
        if _matches_level(line, level) and (not needle or needle in line.casefold())
    ]
    return LogResponse(lines=matching_lines[:limit], total=len(matching_lines))
