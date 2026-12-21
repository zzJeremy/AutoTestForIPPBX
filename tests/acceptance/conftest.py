"""
Acceptance 测试 conftest

提供设备可达性检测和共享 fixture。
"""

import os
import socket

import pytest

_reg = os.getenv("IPPBX_SIP_REGISTRAR", "")
REGISTRAR = os.getenv("IPPBX_REGISTRAR", (_reg.split(",")[0].strip() + ":5060") if _reg else "198.51.100.6:5060")


# 设备 MySQL 连接参数（用于开通后查库校验），与 app.config.Settings 默认值一致
IPPBX_MYSQL_HOST = os.getenv("IPPBX_MYSQL_HOST", os.getenv("IPPBX_IPPBX_MYSQL_HOST", "198.51.100.6"))
IPPBX_MYSQL_PORT = int(os.getenv("IPPBX_MYSQL_PORT", "3306"))
IPPBX_MYSQL_USER = os.getenv("IPPBX_MYSQL_USER", os.getenv("IPPBX_IPPBX_MYSQL_USER", "root"))
IPPBX_MYSQL_PASSWORD = os.getenv("IPPBX_MYSQL_PASSWORD", os.getenv("IPPBX_IPPBX_MYSQL_PASSWORD", ""))
IPPBX_MYSQL_DATABASE = os.getenv("IPPBX_MYSQL_DATABASE", "ippbx")

# 网管登录信息
IPPBX_WEB_URL = os.getenv("IPPBX_WEB_URL", os.getenv("IPPBX_DEVICE_WEB_URL", "http://198.51.100.6"))
IPPBX_WEB_USER = os.getenv("IPPBX_WEB_USER", os.getenv("IPPBX_DEVICE_WEB_USER", "1"))
IPPBX_WEB_PASSWORD = os.getenv("IPPBX_WEB_PASSWORD", os.getenv("IPPBX_DEVICE_WEB_PASSWORD", "1"))

# FXS 话机 B（真实设备，振铃由设备产生）
FXS_B = os.getenv("FXS_B_NUMBER", "481000")

# 测试账号：A/C/D 为 IP 用户（真实账号/密码来自设备）
# 默认沿用基本呼叫测试的账号风格，实际部署时按设备已开通账号覆盖环境变量
TEST_PASSWORD = os.getenv("IPPBX_TEST_PASSWORD", "ExampleSipPass01")
ACC_A = os.getenv("TEST_ACC_A", "481002")
ACC_C = os.getenv("TEST_ACC_C", "481001")
ACC_D = os.getenv("TEST_ACC_D", "481003")
NUM_A = os.getenv("TEST_NUM_A", "481002")
NUM_C = os.getenv("TEST_NUM_C", "481001")
NUM_D = os.getenv("TEST_NUM_D", "481003")

# 无应答前转触发时间（秒）：取设备 FS 定时器配置，默认保守值
NO_ANSWER_TIMEOUT = int(os.getenv("NO_ANSWER_TIMEOUT", "30"))


def _device_reachable() -> bool:
    """检查 IPPBX 设备是否可达（快速 TCP 探测）"""
    host, port = REGISTRAR.split(":")
    try:
        with socket.create_connection((host, int(port)), timeout=2):
            return True
    except (OSError, ValueError):
        return False


def pytest_collection_modifyitems(config, items):
    """给 acceptance 测试添加 marker"""
    for item in items:
        if "acceptance" in str(item.fspath):
            item.add_marker(pytest.mark.acceptance)
            item.add_marker(pytest.mark.device)
            item.add_marker(pytest.mark.asyncio)


@pytest.fixture
async def device_db():
    """设备数据库访问实例（用于开通后查 num_business 校验）。"""
    from app.services.device_db import DeviceDb

    db = DeviceDb(
        host=IPPBX_MYSQL_HOST,
        port=IPPBX_MYSQL_PORT,
        user=IPPBX_MYSQL_USER,
        password=IPPBX_MYSQL_PASSWORD,
        database=IPPBX_MYSQL_DATABASE,
    )
    yield db
    await db.close()


@pytest.fixture
async def ippbx_web():
    """WebPagePlugin 实例（驱动网管开通前转业务）"""
    from app.capabilities.web_page_plugin import WebPagePlugin

    plugin = WebPagePlugin()
    await plugin.setup()
    yield plugin
    await plugin.teardown()
