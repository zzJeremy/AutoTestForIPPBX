"""被测设备时区工具。

设备 CDR/告警数据库保存的是设备本地时间，而平台 API 时间字段使用 UTC。
所有设备侧时间窗口统一通过本模块生成，避免依赖运行主机的系统时区。
"""

from __future__ import annotations

import os
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

__all__ = ["device_now", "to_device_naive"]

_DEFAULT_DEVICE_TIMEZONE = "Asia/Shanghai"


def _resolve_device_timezone(device_timezone: str | ZoneInfo | None) -> ZoneInfo:
    """解析设备时区；未传值时读取 IPPBX_DEVICE_TIMEZONE 环境变量。"""
    if device_timezone is None:
        device_timezone = os.getenv("IPPBX_DEVICE_TIMEZONE", _DEFAULT_DEVICE_TIMEZONE)
    if isinstance(device_timezone, ZoneInfo):
        return device_timezone
    if not isinstance(device_timezone, str) or not device_timezone.strip():
        raise ValueError(f"Invalid device timezone: {device_timezone!r}")
    try:
        return ZoneInfo(device_timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"Invalid device timezone: {device_timezone!r}") from exc


def device_now(device_timezone: str | ZoneInfo | None = None) -> datetime:
    """返回当前设备本地时间（aware，携带配置的 IANA 时区）。"""
    return datetime.now(_resolve_device_timezone(device_timezone))


def to_device_naive(
    value: datetime,
    device_timezone: str | ZoneInfo | None = None,
) -> datetime:
    """将时间转换为设备本地无时区时间，供 MySQL DATETIME 查询使用。

    - aware 输入按真实时刻转换到设备时区（例如 UTC 跨日转为 Asia/Shanghai）。
    - naive 输入明确视为设备本地时间，保留既有调用方兼容性，不按主机时区解释。
    """
    if not isinstance(value, datetime):
        raise TypeError("to_device_naive expects a datetime")
    tz = _resolve_device_timezone(device_timezone)
    if value.tzinfo is None or value.utcoffset() is None:
        value = value.replace(tzinfo=tz)
    return value.astimezone(tz).replace(tzinfo=None)
