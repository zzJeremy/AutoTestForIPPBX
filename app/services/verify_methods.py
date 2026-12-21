"""
验证方式（verify_method）字符串解析（M6）

用例模板允许用逗号、分号、顿号、斜杠分隔多个验证方式（R0-2 起，导入校验已支持），
但执行侧原先只按逗号拆分：「SIP信令;CDR话单」能通过导入校验，执行时却被当成一个
未知验证方式而判失败。导入校验（testcase_io）、验证服务（VerifyService）与
验证执行器（VerificationRunner）统一使用这里的函数。

本模块不导入任何 app.* 模块。
"""

import re
from typing import Callable, Iterable, Optional, Union

#: 验证方式规范集合（唯一事实源）。
#: testcase_io.VERIFY_METHODS 保留为别名，case_dropdowns 直接下发给前端。
VERIFY_METHODS: frozenset[str] = frozenset({
    "SIP信令",
    "CDR话单",
    "SSH命令",
    "Web网管",
    "RTP媒体",
    "话机状态",
    "告警日志",
    "设备配置",
    "PBX日志",
    "模拟线路",
})

# 半角逗号、分号、顿号、斜杠，以及常见的全角逗号 / 分号
SEPARATOR_PATTERN = re.compile(r"[,;、/，；]")


def split_verify_methods(verify_method: Optional[Union[str, Iterable[str]]]) -> list[str]:
    """拆分验证方式，去掉首尾空白与空项；也接受已拆好的列表"""
    if not verify_method:
        return []
    if isinstance(verify_method, str):
        parts: Iterable[str] = SEPARATOR_PATTERN.split(verify_method)
    else:
        parts = verify_method
    return [p.strip() for p in parts if p and p.strip()]


def drop_methods(verify_method: str, should_drop: Callable[[str], bool]) -> tuple[str, bool]:
    """去掉 should_drop(方式) 为真的验证方式。

    Returns:
        (剩余方式用逗号连接的字符串, 是否删掉了至少一项)
    """
    methods = split_verify_methods(verify_method)
    kept = [m for m in methods if not should_drop(m)]
    return ",".join(kept), len(kept) < len(methods)
