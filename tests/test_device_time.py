"""设备时区工具与配置回归测试。"""

from datetime import datetime, timezone
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from app.config import Settings
from app.core.device_time import device_now, to_device_naive

pytestmark = pytest.mark.unit


def test_device_timezone_defaults_to_asia_shanghai(monkeypatch):
    monkeypatch.delenv("IPPBX_DEVICE_TIMEZONE", raising=False)
    assert Settings(_env_file=None).device_timezone == "Asia/Shanghai"


def test_device_timezone_can_be_overridden_by_environment(monkeypatch):
    monkeypatch.setenv("IPPBX_DEVICE_TIMEZONE", "UTC")
    assert Settings(_env_file=None).device_timezone == "UTC"


def test_device_now_returns_aware_time_in_configured_timezone(monkeypatch):
    monkeypatch.setenv("IPPBX_DEVICE_TIMEZONE", "Asia/Shanghai")
    device_local_now = datetime(2026, 11, 25, 0, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
    with patch("app.core.device_time.datetime") as clock:
        clock.now.return_value = device_local_now
        result = device_now()

    assert result == device_local_now
    assert result.tzinfo.key == "Asia/Shanghai"
    assert clock.now.call_args.args[0].key == "Asia/Shanghai"


def test_to_device_naive_converts_utc_across_midnight():
    value = datetime(2026, 11, 24, 16, 30, tzinfo=timezone.utc)
    assert to_device_naive(value, "Asia/Shanghai") == datetime(2026, 11, 25, 0, 30)


def test_to_device_naive_treats_naive_input_as_device_local_time():
    value = datetime(2026, 11, 25, 0, 30)
    assert to_device_naive(value, "Asia/Shanghai") == value
    assert to_device_naive(value, "UTC") == value


def test_to_device_naive_honors_custom_device_timezone():
    value = datetime(2026, 11, 25, 0, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
    assert to_device_naive(value, "UTC") == datetime(2026, 11, 24, 16, 30)


def test_invalid_device_timezone_fails_fast():
    with pytest.raises(ValueError, match="device timezone"):
        to_device_naive(datetime(2026, 11, 25), "Not/A_Real_Zone")
