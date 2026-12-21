"""
SIP 白名单校验（M2）

从 sip_manager.py 迁出的模块级校验函数，供 SipManager / SipUaRegistry / SipTerminalPlugin 复用。
原先 sip_ua_registry 为了复用它们要在函数内反向导入 sip_manager，而 sip_manager 又在模块级
导入 sip_ua_registry，形成运行时循环依赖。

first_registrar 已下沉到 app.core.sip_registrar，本模块仅保留 SIP 白名单校验函数。
sip_manager 仍重新导出这两个校验函数，`from app.protocol.sip.sip_manager import validate_registrar`
这类旧写法继续可用。
"""


def validate_registrar(registrar: str, allowed_registrars: list[str]) -> bool:
    """验证 registrar 是否在白名单中

    匹配规则：先精确匹配，再做 host 部分匹配（忽略端口）。
    这样 "198.51.100.1:5060" 能匹配白名单中的 "198.51.100.1"，反之亦然。
    """
    if not allowed_registrars:
        return True  # 白名单为空则允许所有
    if registrar in allowed_registrars:
        return True
    # host 部分匹配：提取 host 再比较
    reg_host = registrar.split(":")[0] if ":" in registrar else registrar
    for allowed in allowed_registrars:
        allowed_host = allowed.split(":")[0] if ":" in allowed else allowed
        if reg_host == allowed_host:
            return True
    return False


def validate_to_uri(to_uri: str, allowed_targets: list[str]) -> bool:
    """验证 to_uri 是否在白名单中（精确匹配 host 部分）

    纯分机号（如 "634998"，不含 @ 和 sip: scheme）视为本地分机，
    由已加白的 registrar 解析，直接放行。仅对完整 SIP URI 做 host 白名单校验。

    OCR Should-Fix #10 修复：原逻辑对任何不含 @ 和 sip: 前缀的字符串均放行，
    包括 "malicious-input" 等非数字字符串。改为仅允许 3-6 位纯数字分机号。
    """
    if not allowed_targets:
        return True  # 白名单为空则允许所有
    # 纯分机号：不含 @ 且不以 sip: 开头 → 必须是 3-6 位数字才视为本地分机
    if "@" not in to_uri and not to_uri.lower().startswith("sip:"):
        if to_uri.isdigit() and 3 <= len(to_uri) <= 6:
            return True
        # 非数字字符串（如 "malicious-input"）不应绕过校验
        return False
    # 提取 host 部分: sip:user@host:port -> host
    try:
        after_scheme = to_uri.split(":", 1)[1] if ":" in to_uri else to_uri
        host_part = after_scheme.split("@", 1)[1] if "@" in after_scheme else after_scheme
        host = host_part.split(":")[0]
    except (IndexError, ValueError):
        return False
    return host in allowed_targets
