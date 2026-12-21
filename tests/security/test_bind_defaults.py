"""安全默认值回归：API 默认只监听回环地址。"""

import pytest

from app.config import Settings

pytestmark = pytest.mark.security


def test_default_host_is_loopback(monkeypatch):
    monkeypatch.delenv("IPPBX_HOST", raising=False)

    settings = Settings(_env_file=None)

    assert settings.host == "127.0.0.1"
