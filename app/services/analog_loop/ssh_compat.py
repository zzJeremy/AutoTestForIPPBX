"""asyncssh 连接的兼容选项。

systemd 服务加固里的 ``ProtectHome=true`` 会隐藏 ``/home``（访问返回 EACCES），
而 asyncssh 在构造连接参数时会主动探测 ``~/.ssh/config``、``~/.ssh/ca-bundle.crt``、
``~/.ssh/crt``。这些 ``os.stat`` 在隐藏 home 下抛 ``PermissionError``，看起来像
"SSH 权限问题"，实际与鉴权无关（历史失败：``Permission denied: '/home/ippbx/.ssh/crt'``）。

显式传空配置/空证书路径可跳过探测：asyncssh 只在参数为默认空元组时才去探测。
"""

from __future__ import annotations

from typing import Any


def hardened_ssh_options() -> dict[str, Any]:
    """返回跳过 ``~/.ssh`` 默认探测的 asyncssh 连接参数。"""

    return {
        "config": [],
        "x509_trusted_certs": [],
        "x509_trusted_cert_paths": [],
    }
