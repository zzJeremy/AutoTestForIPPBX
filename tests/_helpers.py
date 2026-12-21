"""tests 目录共享工具（非 fixture，避免污染全局 conftest）。

目前提供 opt-in live API 测试的公共引导：可达性探测、skip 标记与登录客户端。
"""

import os
import socket
from urllib.parse import urlparse

import httpx
import pytest


def api_reachable(base_url: str, timeout: float = 2) -> bool:
    """检查 API 服务 TCP 端口是否可达。"""
    parsed = urlparse(base_url)
    host = parsed.hostname or "localhost"
    port = parsed.port or 8003
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def live_api_skip_mark(base_url: str):
    """生成 live API 测试的 skipif 标记（未开启 opt-in 或服务不可达时跳过）。"""
    return pytest.mark.skipif(
        os.getenv("IPPBX_RUN_LIVE_API_TESTS") != "1" or not api_reachable(base_url),
        reason=(
            "live API tests are opt-in; set IPPBX_RUN_LIVE_API_TESTS=1 "
            f"and start the API server at {base_url}"
        ),
    )


def login_client(base_url: str, timeout: float = 30):
    """登录并产出带 Authorization 头的同步 httpx.Client（供 module 级 fixture 使用）。"""
    username = os.getenv("IPPBX_AUTH_USERNAME")
    password = os.getenv("IPPBX_AUTH_PASSWORD")
    if not username or not password:
        pytest.skip(
            "IPPBX_AUTH_USERNAME and IPPBX_AUTH_PASSWORD are required for live API tests"
        )

    with httpx.Client(base_url=base_url, timeout=timeout) as client:
        resp = client.post("/auth/login", json={"username": username, "password": password})
        assert resp.status_code == 200, f"API login failed with status {resp.status_code}"
        token = resp.json().get("access_token")
        assert token, "API login response does not contain access_token"
        client.headers["Authorization"] = f"Bearer {token}"
        yield client
