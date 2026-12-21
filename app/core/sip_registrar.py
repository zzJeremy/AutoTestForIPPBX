"""SIP registrar 配置的跨层纯函数。"""

from __future__ import annotations


def first_registrar(registrar: str) -> str:
    """从逗号分隔的 registrar 配置中取第一个非空地址。

    白名单允许多个 registrar（例如 ``"198.51.100.1,198.51.100.6"``），
    但单个 UA 只能注册到一个地址，因此执行侧统一取首个非空地址。
    """
    if not registrar:
        return ""
    for part in registrar.split(","):
        part = part.strip()
        if part:
            return part
    return ""
