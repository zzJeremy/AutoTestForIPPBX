"""QA 侧认证辅助：登录拿短时 token、吊销、健康检查（不落盘、不打印 token）。"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path

from loopctl.core import LoopBlocked, read_env_file


def api_base(config: dict) -> str:
    return str(config.get("e2e", {}).get("api_url", "http://127.0.0.1:8003")).rstrip("/")


def read_credentials(config: dict) -> tuple[str, str]:
    env = read_env_file(Path(str(config.get("env_file", "/etc/sysconfig/ippbx-test"))))
    user = env.get("IPPBX_AUTH_USERNAME", "")
    pwd = env.get("IPPBX_AUTH_PASSWORD", "")
    return user, pwd


def _post_json(url: str, payload: dict, headers: dict | None = None, timeout: int = 15) -> tuple[int, dict | str]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST", headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            try:
                return resp.status, json.loads(body)
            except json.JSONDecodeError:
                return resp.status, body
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return exc.code, body
    except Exception as exc:  # noqa: BLE001 - 统一转成 blocked 语义
        raise LoopBlocked(f"API 不可达（{url}）：{exc}") from exc


def login(config: dict, timeout: int = 15) -> str:
    """用 env 文件用户名/密码登录，返回 access_token；失败抛 LoopBlocked。"""
    user, pwd = read_credentials(config)
    if not user or not pwd:
        raise LoopBlocked("env 文件缺少 IPPBX_AUTH_USERNAME/IPPBX_AUTH_PASSWORD，无法获取 QA token")
    status, body = _post_json(api_base(config) + "/api/auth/login", {"username": user, "password": pwd}, timeout=timeout)
    if status != 200 or not isinstance(body, dict) or not body.get("access_token"):
        raise LoopBlocked(f"登录失败（HTTP {status}）")
    return str(body["access_token"])


def logout(config: dict, token: str, timeout: int = 10) -> bool:
    status, _body = _post_json(
        api_base(config) + "/api/auth/logout", {}, headers={"Authorization": f"Bearer {token}"}, timeout=timeout
    )
    return status in (200, 204)


def health(config: dict, timeout: int = 5) -> bool:
    url = api_base(config) + "/health"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return getattr(resp, "status", 200) == 200
    except Exception:  # noqa: BLE001
        return False
