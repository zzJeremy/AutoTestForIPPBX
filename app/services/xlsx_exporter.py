"""
F503 操作日志 xlsx 导出

从 IPPBX 设备 MySQL 读取 operation_log 表，使用 openpyxl 生成 xlsx 文件。
连接方式参照 app/services/device_db.py（复用 ippbx_mysql_* 配置）。
"""

import io
import logging
from datetime import datetime
from typing import Optional

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter

from app.config import get_settings
from app.services.device_db import DeviceDb

logger = logging.getLogger(__name__)

# operation_log 表导出列（顺序即列顺序）
_OPERATION_LOG_COLUMNS = [
    ("id", "ID"),
    ("operator", "操作人"),
    ("operation", "操作类型"),
    ("target", "操作对象"),
    ("result", "操作结果"),
    ("ip", "来源IP"),
    ("detail", "详情"),
    ("created_at", "操作时间"),
]


async def _fetch_operation_logs(
    start_time: datetime,
    end_time: datetime,
    operator: Optional[str] = None,
) -> list[dict]:
    """从 IPPBX MySQL 读取 operation_log 表记录。

    Args:
        start_time: 起始时间
        end_time: 结束时间
        operator: 操作人过滤（可选，模糊匹配）

    Returns:
        list[dict]: 日志记录列表
    """
    settings = get_settings()
    db = DeviceDb.from_settings(settings)
    try:
        sql = (
            "SELECT " + ", ".join(key for key, _ in _OPERATION_LOG_COLUMNS) + " "
            "FROM operation_log "
            "WHERE created_at >= %s AND created_at <= %s"
        )
        params: list = [start_time, end_time]
        if operator:
            sql += " AND operator LIKE %s"
            params.append(f"%{operator}%")
        sql += " ORDER BY created_at DESC LIMIT 10000"
        return await db.fetch_all(sql, params)
    except Exception as e:
        logger.error(f"Failed to fetch operation_log from IPPBX MySQL: {e}")
        raise
    finally:
        await db.close()


async def export_operation_logs(
    start_time: datetime,
    end_time: datetime,
    operator: Optional[str] = None,
) -> bytes:
    """导出操作日志为 xlsx 文件字节流。

    Args:
        start_time: 起始时间
        end_time: 结束时间
        operator: 操作人过滤（可选）

    Returns:
        bytes: xlsx 文件内容
    """
    rows = await _fetch_operation_logs(start_time, end_time, operator)

    wb = Workbook()
    ws = wb.active
    ws.title = "操作日志"

    # 标题行
    header_font = Font(bold=True, size=11)
    header_align = Alignment(horizontal="center", vertical="center")
    for col_idx, (_, label) in enumerate(_OPERATION_LOG_COLUMNS, start=1):
        cell = ws.cell(row=1, column=col_idx, value=label)
        cell.font = header_font
        cell.alignment = header_align

    # 数据行
    for row_idx, row in enumerate(rows, start=2):
        for col_idx, (key, _) in enumerate(_OPERATION_LOG_COLUMNS, start=1):
            value = row.get(key)
            # datetime 转字符串以便 xlsx 显示
            if isinstance(value, datetime):
                value = value.strftime("%Y-%m-%d %H:%M:%S")
            ws.cell(row=row_idx, column=col_idx, value=value)

    # 自适应列宽
    for col_idx, (_, label) in enumerate(_OPERATION_LOG_COLUMNS, start=1):
        col_letter = get_column_letter(col_idx)
        max_len = len(label)
        for row_idx in range(2, len(rows) + 2):
            cell_value = ws.cell(row=row_idx, column=col_idx).value
            if cell_value is not None:
                max_len = max(max_len, len(str(cell_value)))
        ws.column_dimensions[col_letter].width = min(max_len + 4, 60)

    # 冻结首行
    ws.freeze_panes = "A2"

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
