"""scripts/ 下运维脚本的共用小工具（不是可执行入口）。

只收敛跨脚本重复的实现：systemd/sysconfig 环境文件解析、异步 DSN 归一、
真机验证脚本的通用小件（错误类型、参数校验、证据落盘、API 轮询）。

判定口径与各脚本原有输出保持不变——差异通过关键字参数显式传入，避免
"抽公共层顺手改行为"。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

TERMINAL_STATUSES = frozenset({"passed", "failed", "error", "cancelled", "timeout"})
NONTERMINAL_STATUSES = frozenset({"pending", "running", "paused"})
API_TIMEOUT = 30.0
DB_URL_RE = re.compile(r"(?i)\b(?:postgres(?:ql)?|mysql|mariadb)(?:\+[a-z0-9_]+)?://[^\s]+")

# 默认的 systemd EnvironmentFile（181 约定）；调用方可显式覆盖。
ENV_FILE = Path(os.environ.get("IPPBX_ENV_FILE", "/etc/sysconfig/ippbx-test"))


class ScriptError(RuntimeError):
    """可安全展示给操作者的参数/环境/API/证据错误。"""


class ApiError(ScriptError):
    def __init__(self, message: str, status_code: int):
        super().__init__(message)
        self.status_code = status_code


# ---------------------------------------------------------------------------
# 参数校验（argparse type= 可直接使用）
# ---------------------------------------------------------------------------

def positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("必须为正整数") from exc
    if parsed < 1:
        raise argparse.ArgumentTypeError("必须为正整数")
    return parsed


def positive_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("必须为有限正数") from exc
    if not math.isfinite(parsed) or parsed <= 0:
        raise argparse.ArgumentTypeError("必须为有限正数")
    return parsed


def ratio(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("必须是 0 到 1 之间的数值") from exc
    if not math.isfinite(parsed) or not 0 <= parsed <= 1:
        raise argparse.ArgumentTypeError("必须是 0 到 1 之间的数值")
    return parsed


def require_positive_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ScriptError(f"{label} 缺失或无效")
    return value


def normalize_base_url(value: str) -> str:
    parsed = urlsplit(value.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("必须是完整的 http:// 或 https:// URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("不允许在 URL 中嵌入账号或口令")
    if parsed.query or parsed.fragment:
        raise ValueError("不允许包含 query 或 fragment")
    try:
        parsed.port
    except ValueError as exc:
        raise ValueError("URL 端口无效") from exc
    return value.strip().rstrip("/")


def validate_output_dir(value: str, root: Path, message: str = "--output-dir 必须位于仓库之外") -> str:
    resolved = Path(value).expanduser().resolve()
    if resolved == root or root in resolved.parents:
        raise ValueError(message)
    return str(resolved)


# ---------------------------------------------------------------------------
# 证据落盘
# ---------------------------------------------------------------------------

def create_run_dir(output_dir: str, prefix: str, root: Path, repo_message: str = "--output-dir 必须位于仓库之外") -> Path:
    resolved = Path(output_dir).expanduser().resolve()
    if resolved == root or root in resolved.parents:
        raise ScriptError(repo_message)
    try:
        resolved.mkdir(parents=True, exist_ok=True, mode=0o700)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        return Path(tempfile.mkdtemp(prefix=f"{prefix}-{stamp}-", dir=resolved))
    except OSError as exc:
        raise ScriptError("无法创建证据目录，请检查 --output-dir 权限") from exc


def write_json(path: Path, payload: object, sanitize_fn=None) -> None:
    try:
        data = sanitize_fn(payload) if sanitize_fn else payload
        text = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        path.touch(mode=0o600, exist_ok=True)
        path.chmod(0o600)
        path.write_text(text, encoding="utf-8")
    except (OSError, TypeError, ValueError) as exc:
        raise ScriptError(f"无法写入证据文件：{path.name}") from exc


def sanitize(value: Any, sensitive_keys: frozenset[str]) -> Any:
    """递归脱敏 dict 的敏感键 + 任意字符串里的数据库连接串。"""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            text_key = str(key)
            lower = text_key.lower()
            if lower in sensitive_keys or lower.endswith(("_password", "_secret")):
                out[text_key] = "<redacted>"
            else:
                out[text_key] = sanitize(item, sensitive_keys)
        return out
    if isinstance(value, list | tuple):
        return [sanitize(item, sensitive_keys) for item in value]
    if isinstance(value, str):
        return DB_URL_RE.sub("<redacted-database-url>", value)
    return value


# ---------------------------------------------------------------------------
# API 会话（httpx 延迟导入：DB 迁移脚本不应被迫依赖 HTTP 客户端）
# ---------------------------------------------------------------------------

async def api_json(
    client,
    method: str,
    path: str,
    *,
    json_body: dict | None = None,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = API_TIMEOUT,
) -> dict:
    import httpx

    try:
        response = await client.request(
            method, path, json=json_body, params=params, headers=headers, timeout=timeout
        )
    except httpx.HTTPError as exc:
        raise ScriptError(f"API 请求失败：{method} {path}（{type(exc).__name__}）") from exc
    if not 200 <= response.status_code < 300:
        raise ApiError(f"API 返回 HTTP {response.status_code}：{method} {path}", response.status_code)
    try:
        payload = response.json()
    except ValueError as exc:
        raise ScriptError(f"API 响应不是合法 JSON：{method} {path}") from exc
    if not isinstance(payload, dict):
        raise ScriptError(f"API 响应顶层必须是对象：{method} {path}")
    return payload


async def auth_headers(client, timeout: float = API_TIMEOUT) -> dict[str, str]:
    """优先使用环境变量 token；否则用账号口令登录（令牌不落盘）。"""
    token = os.environ.get("IPPBX_AUTH_TOKEN", "").strip()
    if token:
        return {"Authorization": f"Bearer {token}"}
    username = os.environ.get("IPPBX_AUTH_USERNAME", "").strip()
    password = os.environ.get("IPPBX_AUTH_PASSWORD", "")
    if not username and not password:
        return {}
    if not username or not password:
        raise ScriptError("IPPBX_AUTH_USERNAME/IPPBX_AUTH_PASSWORD 必须同时设置")
    payload = await api_json(
        client,
        "POST",
        "/api/auth/login",
        json_body={"username": username, "password": password},
        timeout=timeout,
    )
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    access_token = data.get("access_token")
    if not isinstance(access_token, str) or not access_token:
        raise ScriptError("登录响应缺少 access_token")
    return {"Authorization": f"Bearer {access_token}"}


def envelope_data(payload: dict, expected_type: type, endpoint: str, hint: str = "") -> Any:
    if payload.get("success") is False:
        raise ScriptError(f"API 业务失败：{endpoint}{hint}")
    data = payload.get("data")
    if not isinstance(data, expected_type):
        raise ScriptError(f"API 响应结构不符合预期：{endpoint}")
    return data


async def poll_status(
    client,
    execution_id: int,
    batch_id: str,
    headers: dict[str, str],
    interval: float,
    last_status: dict,
    *,
    marker_fields: tuple[str, ...] = ("progress", "passed", "failed", "errors"),
    fallback_message: str | None = None,
) -> dict:
    """轮询执行状态；状态 API 仅支持 batch_id 路由时回退一次。"""
    from urllib.parse import quote

    status_key = str(execution_id)
    numeric_route = True
    previous_marker = None
    while True:
        path = f"/api/test/status/{quote(status_key, safe='')}"
        try:
            payload = await api_json(client, "GET", path, headers=headers)
        except ApiError as exc:
            if exc.status_code != 404 or not numeric_route:
                raise
            numeric_route = False
            status_key = batch_id
            if fallback_message:
                print(fallback_message, file=sys.stderr)
            continue

        data = payload.get("data", payload)
        if not isinstance(data, dict):
            raise ScriptError("GET /api/test/status 响应结构不符合预期")
        status = str(data.get("status", "")).lower()
        if status not in TERMINAL_STATUSES | NONTERMINAL_STATUSES:
            raise ScriptError("GET /api/test/status 返回未知或缺失状态")
        returned_batch = data.get("batch_id")
        if returned_batch is not None and str(returned_batch) != batch_id:
            raise ScriptError("状态 API 返回的 batch_id 与提交批次不一致")
        last_status.clear()
        last_status.update(payload)

        marker = (status, *(data.get(field) for field in marker_fields))
        if marker != previous_marker:
            extra = " ".join(f"{field}={data.get(field, '-')}" for field in marker_fields)
            print(f"轮询状态: status={status} {extra}", flush=True)
            previous_marker = marker
        if status in TERMINAL_STATUSES:
            return payload
        await asyncio.sleep(interval)


# ---------------------------------------------------------------------------
# 环境文件 / 数据库连接串
# ---------------------------------------------------------------------------

def read_env_file(path: Path | None = None) -> dict[str, str]:
    """读取 sysconfig 形式的 KEY=VALUE（值不外泄，不打印）。"""
    path = path or ENV_FILE
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    try:
        content = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return values
    for line in content.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def load_env(path: Path | None = None, *, overwrite: bool = False) -> dict[str, str]:
    """读取环境文件并写入当前进程；默认不覆盖已存在的变量。"""
    values = read_env_file(path)
    for key, value in values.items():
        if overwrite:
            os.environ[key] = value
        else:
            os.environ.setdefault(key, value)
    return values


def to_sync_url(url: str, *, postgres_driver: str = "psycopg2") -> str:
    """异步驱动换成同步驱动（脚本用同步事务更简单）。"""
    replacements = {
        "postgresql+asyncpg": f"postgresql+{postgres_driver}",
        "sqlite+aiosqlite": "sqlite",
        "mysql+aiomysql": "mysql+pymysql",
    }
    for old, new in replacements.items():
        if url.startswith(f"{old}://"):
            return url.replace(f"{old}://", f"{new}://", 1)
    return url


def redact(text: object, limit: int = 300) -> str:
    """错误信息脱敏：抹掉任何 URL 中的凭据，并截断超长内容。"""
    masked = re.sub(r"[A-Za-z0-9+.\-]+://[^\s）)]+", "<db-url>", str(text))
    return masked[:limit]


def cli_main(argv, parse_args, run, *, render_error=str) -> int:
    """真机脚本 main 的共用错误边界：ScriptError→2，中断/未知异常→2 且不泄露正文。"""
    try:
        return asyncio.run(run(parse_args(argv)))
    except ScriptError as exc:
        print(f"ERROR: {render_error(exc)}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("ERROR: 操作者中断；脚本不会停止后台执行或释放预约，请按恢复计划处理。", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"ERROR: 未预期异常（{type(exc).__name__}）；请检查工具/环境层。", file=sys.stderr)
        return 2
