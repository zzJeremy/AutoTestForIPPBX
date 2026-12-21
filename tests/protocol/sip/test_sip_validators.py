"""SIP 白名单校验单元测试（M2）

覆盖 app.protocol.sip.sip_validators，以及迁移后的兼容性：
- sip_manager 仍重新导出同一个函数对象（旧导入路径可用）
- SipUaRegistry 委托 sip_validators，不再反向导入 sip_manager
- sip_validators 不导入任何 app.* 模块（防止新的循环）
"""

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.protocol.sip import sip_validators
from app.protocol.sip.sip_validators import validate_registrar, validate_to_uri

pytestmark = pytest.mark.unit

ALLOWED = ["198.51.100.1", "198.51.100.57:5060"]


@pytest.mark.parametrize(
    "registrar, allowed, expected",
    [
        ("any-host", [], True),                       # 空白名单放行
        ("198.51.100.1", ALLOWED, True),             # 精确匹配
        ("198.51.100.1:5060", ALLOWED, True),        # 带端口 → 匹配不带端口的条目
        ("198.51.100.57", ALLOWED, True),                  # 不带端口 → 匹配带端口的条目
        ("198.51.100.57:5080", ALLOWED, True),             # 端口不同也按 host 匹配
        ("evil-host:5060", ALLOWED, False),
        ("198.51.100.58", ALLOWED, False),             # 前缀相同但 host 不同
        ("198.51.100.1.evil.com", ALLOWED, False),
    ],
)
def test_validate_registrar(registrar, allowed, expected):
    assert validate_registrar(registrar, allowed) is expected


@pytest.mark.parametrize(
    "to_uri, expected",
    [
        ("634998", True),                             # 3-6 位纯数字分机号
        ("123", True),
        ("12", False),                                # 太短
        ("1234567", False),                           # 太长
        ("malicious-input", False),                   # OCR Should-Fix #10
        ("", False),
        ("sip:1001@198.51.100.1", True),
        ("sip:1001@198.51.100.1:5060", True),
        ("SIP:1001@198.51.100.1", True),             # scheme 大小写不敏感
        ("1001@198.51.100.1", True),                 # 无 scheme 但有 @
        ("sip:1001@198.51.100.1.evil.com", False),
        ("sip:1001@evil-198.51.100.1.com", False),
        ("sip:1001@198.51.100.46", False),
    ],
)
def test_validate_to_uri(to_uri, expected):
    assert validate_to_uri(to_uri, ["198.51.100.1"]) is expected


@pytest.mark.parametrize("to_uri", ["sip:any@anywhere", "malicious-input", ""])
def test_validate_to_uri_empty_allowlist_allows_everything(to_uri):
    assert validate_to_uri(to_uri, []) is True


def test_sip_manager_reexports_same_functions():
    from app.protocol.sip import sip_manager

    assert sip_manager.validate_registrar is validate_registrar
    assert sip_manager.validate_to_uri is validate_to_uri


def test_registry_delegates_to_validators():
    from app.protocol.sip.sip_ua_registry import SipUaRegistry

    fake = SimpleNamespace(_allowed_registrars=["198.51.100.1"], _allowed_targets=["198.51.100.1"])

    assert SipUaRegistry._validate_registrar(fake, "198.51.100.1:5060") is True
    assert SipUaRegistry._validate_registrar(fake, "evil:5060") is False
    assert SipUaRegistry._validate_target(fake, "sip:1@198.51.100.1") is True
    assert SipUaRegistry._validate_target(fake, "sip:1@evil") is False


def test_validators_module_has_no_app_imports():
    tree = ast.parse(Path(sip_validators.__file__).read_text(encoding="utf-8"))
    app_imports = [
        n.lineno
        for n in ast.walk(tree)
        if (isinstance(n, ast.ImportFrom) and (n.module or "").startswith("app"))
        or (isinstance(n, ast.Import) and any(a.name.startswith("app") for a in n.names))
    ]
    assert not app_imports, f"sip_validators 应为无依赖的纯函数模块：line {app_imports}"
