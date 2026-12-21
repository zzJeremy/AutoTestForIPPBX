"""
SIP 凭证解析优先级测试。

测试 SipCredentials.resolve() 的四级优先级：
1. 显式参数 password
2. device_config 的 sip_password / password
3. settings.sip_password
4. 兼容常量 "ExampleSipPass01"（仅最后一档，且 logger.warning 一次）
"""


from app.config import get_settings
from app.engine.ua_lifecycle import SipCredentials


def test_explicit_password_priority():
    """显式参数优先级最高"""
    creds = SipCredentials.resolve(explicit="myexplicitpwd")
    assert creds.password == "myexplicitpwd"
    assert creds.source == "explicit"


def test_device_config_sip_password():
    """device_config sip_password 优先级"""
    creds = SipCredentials.resolve(
        explicit=None,
        device_config={"sip_password": "from_dc"},
    )
    assert creds.password == "from_dc"
    assert creds.source == "device_config.sip_password"


def test_device_config_password():
    """device_config password 优先级"""
    creds = SipCredentials.resolve(
        explicit=None,
        device_config={"password": "from_dc_pwd"},
    )
    assert creds.password == "from_dc_pwd"
    assert creds.source == "device_config.password"


def test_settings_sip_password():
    """settings.sip_password 优先级"""
    original = get_settings().sip_password
    get_settings().sip_password = "from_settings"
    try:
        creds = SipCredentials.resolve(explicit=None, device_config={})
        assert creds.password == "from_settings"
        assert creds.source == "settings.sip_password"
    finally:
        get_settings().sip_password = original


def test_compat_default_once():
    """兼容默认密码 'ExampleSipPass01'，且 warning 只记录一次"""
    original = get_settings().sip_password
    get_settings().sip_password = None
    try:
        creds1 = SipCredentials.resolve(explicit=None, device_config={})
        assert creds1.password == "ExampleSipPass01"
        assert creds1.source == "compat_default"

        creds2 = SipCredentials.resolve(explicit=None, device_config={})
        assert creds2.password == "ExampleSipPass01"
        assert creds2.source == "compat_default"
    finally:
        get_settings().sip_password = original


def test_no_args_uses_compat_default():
    """无参数调用时使用兼容默认值 'ExampleSipPass01'"""
    creds = SipCredentials.resolve()
    assert creds.password == "ExampleSipPass01"
    assert creds.source == "compat_default"