#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R-08 真实 Redis 端到端验证（Lua CAS / 原子读 / 吊销 / pub-sub）。

用途：对本地真实 Redis 的隔离 DB（默认 DB 15）执行只读/自建 key 的验证，
覆盖生产实现 `app/security/revocation_store.py` 与 `app/security/auth.py` 的真实
Lua EVAL 路径，不依赖 fake Redis，也不触碰 DB 0 / 生产 key。无 EVAL 客户端的
WATCH/MULTI/EXEC 事务回退由 `tests/security/test_oidc_cache_real_redis.py` 的
无 EVAL 包装用例在真实 Redis 上验证；ACL 授予 `+@all` 已同时允许 EVAL 与
WATCH/MULTI/EXEC（若最小权限，需 EVAL 或 WATCH/MULTI/EXEC+GET/SET 权限）。

用法：
    venv/bin/python scripts/ci/verify_redis_oidc_cache.py
    IPPBX_TEST_REDIS_URL=redis://127.0.0.1:6379/15 \\
        venv/bin/python scripts/ci/verify_redis_oidc_cache.py --json

安全边界：
- 默认连接 `redis://127.0.0.1:6379/15`，可用 `IPPBX_TEST_REDIS_URL` 覆盖；
  只允许显式非 0 逻辑 DB（拒绝 DB 0/默认库），全部 key 使用唯一
  `ippbx:test:<pid>:<random>:` 前缀，结束时按前缀清理并核对无残留；
- 失败/摘要只输出 host/port/db/version，绝不输出 URL 凭据、token 或 secret；
- 不执行 FLUSHDB/FLUSHALL/KEYS 全局操作。

退出码：0 全部通过 / 1 验证失败或清理失败 / 2 Redis 不可用（blocked）/
3 参数或 URL 非法（invalid）。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import jwt

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.security import auth, oidc, revocation_store  # noqa: E402

try:  # redis 为运行期可选依赖（验证目标）；缺失按环境不可用处理
    import redis
    from redis.exceptions import (
        ConnectionError as RedisConnectionError,
    )
    from redis.exceptions import (
        TimeoutError as RedisTimeoutError,
    )
except ImportError:  # pragma: no cover - 依赖缺失时由 main 返回 blocked
    redis = None
    RedisConnectionError = TimeoutError = ()  # type: ignore[assignment]

DEFAULT_REDIS_URL = "redis://127.0.0.1:6379/15"
JWT_TEST_SECRET = "ExampleSecret004"
SOCKET_TIMEOUT_SECONDS = 2.0
_SENSITIVE_QUERY_KEYS = frozenset(
    {
        "password",
        "ssl_password",
        "ssl_ca_certs",
        "ssl_ca_path",
        "ssl_certfile",
        "ssl_keyfile",
    }
)
_SENSITIVE_QUERY_PATTERN = re.compile(
    r"(?i)([?&](?:password|ssl_password|ssl_ca_certs|ssl_ca_path|ssl_certfile|ssl_keyfile)=)"
    r"([^&\s'\"#]+)"
)


def _database_index(url: str) -> int:
    """解析并强制 URL 指向显式非 0 逻辑 DB，避免误触生产 DB 0。"""
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"invalid redis URL: {exc}") from None
    if parsed.scheme not in ("redis", "rediss") or not parsed.hostname:
        raise ValueError("IPPBX_TEST_REDIS_URL must be redis:// or rediss:// with a host")
    if port is not None and port <= 0:
        raise ValueError("IPPBX_TEST_REDIS_URL port must be positive")
    raw_path_db = parsed.path.strip("/")
    query_db_values = parse_qs(parsed.query).get("db")
    query_db: int | None = None
    if query_db_values:
        raw_query = query_db_values[-1].strip()
        if not raw_query.isdigit():
            raise ValueError("IPPBX_TEST_REDIS_URL db query must be a non-negative integer")
        query_db = int(raw_query)
    if raw_path_db:
        if not raw_path_db.isdigit():
            raise ValueError("IPPBX_TEST_REDIS_URL database path must be an integer")
        path_db = int(raw_path_db)
    else:
        path_db = query_db if query_db is not None else 0
    if query_db is not None and query_db != path_db:
        raise ValueError("IPPBX_TEST_REDIS_URL path db and query db disagreement")
    if path_db == 0:
        raise ValueError(
            "refusing to use Redis DB 0 (default/production); "
            "configure an isolated non-zero DB such as /15"
        )
    return path_db


def _redact(text: Any, raw_url: str) -> str:
    """脱敏输出：覆盖 URL userinfo、密码及 SSL 证书/私钥查询参数。"""
    result = str(text)
    secrets_to_mask: list[str] = []
    try:
        parsed = urlsplit(raw_url)
        password = parsed.password
        query = parsed.query
    except ValueError:
        password = None
        query = ""
    if password:
        secrets_to_mask.append(password)
        decoded_password = unquote(password)
        if decoded_password != password:
            secrets_to_mask.append(decoded_password)
    for segment in query.split("&"):
        key, sep, raw_value = segment.partition("=")
        if sep and key.strip().lower() in _SENSITIVE_QUERY_KEYS and raw_value:
            secrets_to_mask.append(raw_value)
            decoded_value = unquote(raw_value)
            if decoded_value != raw_value:
                secrets_to_mask.append(decoded_value)
    for secret in sorted(set(secrets_to_mask), key=len, reverse=True):
        if secret:
            result = result.replace(secret, "***")
    result = re.sub(r"(?i)\b(rediss?://)[^@\s/]+@", r"\1***@", result)
    return _SENSITIVE_QUERY_PATTERN.sub(r"\1***", result)


def _is_redis_unavailable(exc: BaseException) -> bool:
    if redis is not None and isinstance(exc, (RedisConnectionError, RedisTimeoutError)):
        return True
    return isinstance(exc, (ConnectionError, TimeoutError, OSError, EOFError))


def _reset_state() -> None:
    oidc.reset_oidc_user_cache_backend_state()
    revocation_store.reset_state()
    auth.clear_revocations()


def _build_settings(url: str, prefix: str, *, oidc_enabled: bool = True) -> SimpleNamespace:
    return SimpleNamespace(
        auth_enabled=True,
        jwt_secret=JWT_TEST_SECRET,
        jwt_algorithm="HS256",
        jwt_expire_minutes=30,
        allow_auth_disabled=False,
        oidc_enabled=oidc_enabled,
        oidc_require_local_user=False,
        oidc_user_cache_ttl_seconds=30.0,
        oidc_user_cache_backend="redis",
        oidc_user_cache_redis_url=url,
        oidc_user_cache_key_prefix=f"{prefix}oidc:user:",
        oidc_user_cache_invalidation="both",
        oidc_user_cache_channel=f"{prefix}oidc:invalidate",
        oidc_user_cache_epoch_key=f"{prefix}oidc:user:epoch",
        revocation_backend="redis",
        revocation_redis_url=url,
        revocation_redis_prefix=f"{prefix}auth:revoked:",
        revocation_redis_timeout=SOCKET_TIMEOUT_SECONDS,
        revocation_redis_failure_backoff_seconds=1.0,
        redis_url="",
    )


def _scenario_revocation(client: Any, url: str, base: str) -> dict[str, Any]:
    """真实 Redis 吊销写入 + 空内存跨进程拒绝 + PTTL + 显式清理。"""
    prefix = f"{base}rev:"
    settings = _build_settings(url, prefix, oidc_enabled=False)
    _reset_state()
    original_get_settings = auth._get_settings
    auth._get_settings = lambda: settings
    try:
        token = auth.create_access_token(
            "verify-alice", extra_claims={"role": "operator", "scopes": ["read:all"]}
        )
        claims = jwt.decode(token, options={"verify_signature": False})
        jti = str(claims["jti"])
        expires = auth.revoke_token(jti=jti, ttl=60)
        key = f"{settings.revocation_redis_prefix}jti:{jti}"
        value = client.get(key)
        if value is None:
            raise AssertionError("revocation key missing in Redis")
        ttl_ms = int(client.pttl(key))
        if ttl_ms <= 0:
            raise AssertionError(f"revocation key TTL not positive: {ttl_ms}")
        if abs(float(value) - float(expires)) > 0.01:
            raise AssertionError("Redis revocation value does not match expires_at")
        if auth.revocation_cache_size() != 1:
            raise AssertionError("in-memory revocation table not updated")

        # 模拟另一进程/清内存：只清内存，不清共享 Redis。
        auth.clear_revocations()
        if auth.revocation_cache_size() != 0:
            raise AssertionError("clear_revocations() did not clear memory")
        if client.exists(key) != 1:
            raise AssertionError("clear_revocations() unexpectedly removed shared Redis key")
        try:
            auth.decode_token(token)
        except auth.InvalidTokenError as exc:
            if "revoked" not in str(exc).lower():
                raise AssertionError("decode_token rejected token without revoked reason") from None
        else:
            raise AssertionError("decode_token accepted revoked token with empty memory")

        auth.clear_revocations(clear_redis=True)
        if client.exists(key) != 0:
            raise AssertionError("clear_revocations(clear_redis=True) left Redis key behind")
        return {
            "key_kind": "jti",
            "ttl_ms": ttl_ms,
            "cross_process_rejected": True,
            "cleanup_removed": True,
        }
    finally:
        auth._get_settings = original_get_settings


def _scenario_oidc_cas(client: Any, url: str, base: str) -> dict[str, Any]:
    """真实 Redis Lua epoch CAS：初始写/失效递增/陈旧拒绝/新值保留/损坏 epoch 复位。"""
    prefix = f"{base}cas:"
    settings = _build_settings(url, prefix)
    _reset_state()
    now = time.time()
    ttl = 30.0
    subject = "cas-alice"
    key = revocation_store.oidc_user_cache_redis_key(subject, settings)
    epoch_key = revocation_store.oidc_user_cache_epoch_key(settings)
    state = {"exists": True, "disabled": False}

    initial = revocation_store.oidc_user_cache_write(
        subject, state, now, ttl, settings, expected_epoch=None
    )
    if initial != revocation_store.OIDC_WRITE_STORED:
        raise AssertionError(f"initial guarded write failed: {initial}")
    ttl_ms = int(client.pttl(key))
    if ttl_ms <= 0:
        raise AssertionError(f"OIDC cache key TTL not positive: {ttl_ms}")
    payload = json.loads(client.get(key))
    if payload.get("epoch") != "__missing__":
        raise AssertionError(f"initial entry epoch token mismatch: {payload.get('epoch')}")

    deleted = revocation_store.oidc_user_cache_invalidate([subject], settings)
    if deleted != 1:
        raise AssertionError(f"invalidation did not delete cache key: deleted={deleted}")
    if client.get(epoch_key) != "1":
        raise AssertionError(f"epoch after invalidation mismatch: {client.get(epoch_key)}")

    stale = revocation_store.oidc_user_cache_write(
        subject, state, now, ttl, settings, expected_epoch=None
    )
    if stale != revocation_store.OIDC_WRITE_EPOCH_MISMATCH:
        raise AssertionError(f"stale expected_epoch=None not rejected: {stale}")
    if client.exists(key) != 0:
        raise AssertionError("stale guarded write created cache key on mismatch")

    fresh = revocation_store.oidc_user_cache_write(
        subject, state, now, ttl, settings, expected_epoch="1"
    )
    if fresh != revocation_store.OIDC_WRITE_STORED:
        raise AssertionError(f"fresh guarded write failed: {fresh}")
    fresh_payload = json.loads(client.get(key))
    if fresh_payload.get("epoch") != "1" or fresh_payload.get("disabled") is not False:
        raise AssertionError("fresh guarded write payload mismatch")

    # 模拟失效后新值已写入，随后陈旧 token 的写请求不得覆盖。
    revocation_store.oidc_user_cache_invalidate([subject], settings)
    if client.get(epoch_key) != "2":
        raise AssertionError(f"second epoch increment mismatch: {client.get(epoch_key)}")
    newer = revocation_store.oidc_user_cache_write(
        subject, {"exists": True, "disabled": True}, now, ttl, settings, expected_epoch="2"
    )
    if newer != revocation_store.OIDC_WRITE_STORED:
        raise AssertionError(f"newer guarded write failed: {newer}")
    stale_after_new = revocation_store.oidc_user_cache_write(
        subject, {"exists": True, "disabled": False}, now, ttl, settings, expected_epoch="1"
    )
    if stale_after_new != revocation_store.OIDC_WRITE_EPOCH_MISMATCH:
        raise AssertionError(f"stale write after new value not rejected: {stale_after_new}")
    preserved = json.loads(client.get(key))
    if preserved.get("disabled") is not True or preserved.get("epoch") != "2":
        raise AssertionError("stale CAS write overwrote newer shared cache value")

    # 真实 Redis INCR 对损坏 epoch 报错 -> 失效路径回退为 SET "1"。
    client.set(epoch_key, "garbage")
    deleted_corrupt = revocation_store.oidc_user_cache_invalidate([subject], settings)
    if deleted_corrupt != 1:
        raise AssertionError(f"invalidation with corrupt epoch did not delete key: {deleted_corrupt}")
    if client.get(epoch_key) != "1":
        raise AssertionError(f"corrupt epoch was not reset to 1: {client.get(epoch_key)}")

    return {
        "ttl_ms": ttl_ms,
        "initial_written": True,
        "stale_rejected_absent": True,
        "stale_rejected_preserved_new": True,
        "corrupt_epoch_reset": True,
    }


def _scenario_atomic_read(client: Any, url: str, base: str) -> dict[str, Any]:
    """真实 Redis Lua 原子读：匹配/未命中/旧版缺 epoch/损坏 JSON 与 epoch 字段。"""
    prefix = f"{base}read:"
    settings = _build_settings(url, prefix)
    _reset_state()
    now = time.time()
    ttl = 30.0
    subject = "read-alice"
    key = revocation_store.oidc_user_cache_redis_key(subject, settings)

    # epoch key 缺失：Lua 返回整数 0 哨兵，解码为 None token。
    initial = revocation_store.oidc_user_cache_write(
        subject, {"exists": True, "disabled": True}, now, ttl, settings, expected_epoch=None
    )
    if initial != revocation_store.OIDC_WRITE_STORED:
        raise AssertionError(f"atomic-read seed write failed: {initial}")
    state, epoch_read, token = revocation_store.oidc_user_cache_read(subject, now, settings)
    if state != {"exists": True, "disabled": True} or epoch_read is not True or token is not None:
        raise AssertionError(f"missing-epoch matched read mismatch: {(state, epoch_read, token)}")

    deleted = revocation_store.oidc_user_cache_invalidate([subject], settings)
    if deleted != 1:
        raise AssertionError(f"atomic-read invalidation failed: deleted={deleted}")
    state, epoch_read, token = revocation_store.oidc_user_cache_read(subject, now, settings)
    if state is not None or epoch_read is not False or token is not None:
        raise AssertionError(f"miss after invalidation mismatch: {(state, epoch_read, token)}")

    fresh = revocation_store.oidc_user_cache_write(
        subject, {"exists": True, "disabled": False}, now, ttl, settings, expected_epoch="1"
    )
    if fresh != revocation_store.OIDC_WRITE_STORED:
        raise AssertionError(f"atomic-read fresh write failed: {fresh}")
    state, epoch_read, token = revocation_store.oidc_user_cache_read(subject, now, settings)
    if state != {"exists": True, "disabled": False} or epoch_read is not True or token != "1":
        raise AssertionError(f"matched atomic read mismatch: {(state, epoch_read, token)}")

    # 旧版条目缺少 epoch：epoch/both 模式必须按未命中拒绝并返回当前 token。
    legacy = json.dumps(
        {
            "version": 1,
            "exists": True,
            "disabled": True,
            "expires_at": now + ttl,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    client.set(key, legacy)
    state, epoch_read, token = revocation_store.oidc_user_cache_read(subject, now, settings)
    if state is not None or epoch_read is not True or token != "1":
        raise AssertionError(f"legacy entry without epoch not rejected: {(state, epoch_read, token)}")

    # 损坏 JSON。
    client.set(key, "not-json")
    state, epoch_read, token = revocation_store.oidc_user_cache_read(subject, now, settings)
    if state is not None or epoch_read is not True or token != "1":
        raise AssertionError(f"corrupt JSON entry not rejected: {(state, epoch_read, token)}")

    # 损坏 epoch 字段。
    bad_epoch = json.dumps(
        {
            "version": 1,
            "exists": True,
            "disabled": False,
            "expires_at": now + ttl,
            "epoch": "garbage",
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    client.set(key, bad_epoch)
    state, epoch_read, token = revocation_store.oidc_user_cache_read(subject, now, settings)
    if state is not None or epoch_read is not True or token != "1":
        raise AssertionError(f"corrupt entry epoch not rejected: {(state, epoch_read, token)}")

    # 显式删除后的未命中。
    client.delete(key)
    state, epoch_read, token = revocation_store.oidc_user_cache_read(subject, now, settings)
    if state is not None or epoch_read is not False or token is not None:
        raise AssertionError(f"explicit miss mismatch: {(state, epoch_read, token)}")

    return {
        "matched_with_missing_epoch": True,
        "miss_after_invalidation": True,
        "matched_with_epoch": True,
        "legacy_without_epoch_rejected": True,
        "corrupt_json_rejected": True,
        "corrupt_epoch_field_rejected": True,
    }


def _scenario_pubsub(client: Any, url: str, base: str) -> dict[str, Any]:
    """真实 Redis pub/sub：独立订阅者收到生产失效事件，频道/负载/epoch 正确。"""
    prefix = f"{base}pubsub:"
    settings = _build_settings(url, prefix)
    _reset_state()
    channel = settings.oidc_user_cache_channel
    sub_client = redis.Redis.from_url(
        url,
        decode_responses=True,
        socket_connect_timeout=SOCKET_TIMEOUT_SECONDS,
        socket_timeout=None,
    )
    pubsub = None
    try:
        pubsub = sub_client.pubsub(ignore_subscribe_messages=False)
        pubsub.subscribe(channel)
        confirm = None
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            message = pubsub.get_message(timeout=0.2)
            if message is not None and message.get("type") == "subscribe":
                confirm = message
                break
        if confirm is None:
            raise AssertionError("pub/sub subscribe confirmation not received")

        deleted = revocation_store.oidc_user_cache_invalidate(["pubsub-alice"], settings)
        event = None
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            message = pubsub.get_message(timeout=0.2)
            if message is not None and message.get("type") == "message":
                event = message
                break
        if event is None:
            raise AssertionError("pub/sub invalidation event not received")
        if event.get("channel") != channel:
            raise AssertionError("pub/sub event channel mismatch")
        raw_data = event.get("data")
        if isinstance(raw_data, (bytes, bytearray)):
            raw_data = raw_data.decode("utf-8")
        payload = json.loads(raw_data)
        if payload != {"version": 1, "subjects": ["pubsub-alice"]}:
            raise AssertionError("pub/sub event payload mismatch")
        epoch = client.get(settings.oidc_user_cache_epoch_key)
        if epoch != "1":
            raise AssertionError(f"epoch after pub/sub invalidation mismatch: {epoch}")
        return {
            "subscribe_confirmed": True,
            "message_received": True,
            "payload_subjects": payload["subjects"],
            "epoch_after": epoch,
            "deleted": deleted,
        }
    finally:
        if pubsub is not None:
            try:
                pubsub.close()
            except Exception:
                pass
        try:
            sub_client.close()
        except Exception:
            pass


_SCENARIOS = (
    ("revocation_cross_process", _scenario_revocation),
    ("oidc_cas_epoch_guard", _scenario_oidc_cas),
    ("oidc_atomic_read_lua", _scenario_atomic_read),
    ("oidc_pubsub_invalidation", _scenario_pubsub),
)


def _safe_endpoint(raw_url: str) -> tuple[Any, Any]:
    """尽力解析 host/port，非法 URL（如端口非数字）不抛出。"""
    try:
        parsed = urlsplit(raw_url)
        port = parsed.port
        return parsed.hostname, port if port is not None else 6379
    except ValueError:
        return None, None


def _base_summary(raw_url: str, db_index: int) -> dict[str, Any]:
    host, port = _safe_endpoint(raw_url)
    return {
        "ok": False,
        "status": "not_started",
        "redis": {
            "host": host,
            "port": port,
            "db_index": db_index,
            "redis_version": None,
        },
        "prefix": None,
        "steps": [],
        "counts": {"total": 0, "passed": 0, "failed": 0},
        "cleanup": None,
        "error": None,
    }


def _emit(summary: dict[str, Any]) -> None:
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True))


def _cleanup_prefix(client: Any, prefix: str) -> dict[str, Any]:
    keys = [key for key in client.scan_iter(match=f"{prefix}*", count=100)]
    removed = int(client.delete(*keys) or 0) if keys else 0
    remaining = list(client.scan_iter(match=f"{prefix}*", count=100))
    return {
        "status": "clean" if not remaining else "failed",
        "removed_keys": removed,
        "remaining_prefixed_keys": len(remaining),
        "db_size_after": int(client.dbsize()),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="真实 Redis 验证 R-08 OIDC 缓存 Lua CAS/原子读/吊销/pub-sub（隔离非 0 DB）"
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="JSON 输出（默认即 JSON）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        parser.parse_args(argv)
    except SystemExit as exc:
        return 3 if exc.code else 0

    raw_url = os.environ.get("IPPBX_TEST_REDIS_URL", "").strip() or DEFAULT_REDIS_URL
    try:
        db_index = _database_index(raw_url)
    except ValueError as exc:
        summary = _base_summary(raw_url, 0)
        summary["status"] = "invalid"
        summary["error"] = _redact(str(exc), raw_url)
        _emit(summary)
        return 3

    summary = _base_summary(raw_url, db_index)
    if redis is None:
        summary["status"] = "blocked"
        summary["error"] = "redis package not installed"
        _emit(summary)
        return 2

    client = None
    try:
        client = redis.Redis.from_url(
            raw_url,
            decode_responses=True,
            socket_connect_timeout=SOCKET_TIMEOUT_SECONDS,
            socket_timeout=SOCKET_TIMEOUT_SECONDS,
        )
        client.ping()
        summary["redis"]["redis_version"] = str(
            client.info("server").get("redis_version") or "unknown"
        )
    except Exception as exc:
        summary["status"] = "blocked"
        summary["error"] = _redact(f"{type(exc).__name__}: {exc}", raw_url)
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        _emit(summary)
        return 2

    base_prefix = f"ippbx:test:{os.getpid()}:{secrets.token_hex(6)}:"
    summary["prefix"] = base_prefix
    try:
        db_size_before = int(client.dbsize())
    except Exception:
        db_size_before = None
    summary["cleanup"] = {
        "status": "not_started",
        "removed_keys": 0,
        "remaining_prefixed_keys": None,
        "db_size_before": db_size_before,
        "db_size_after": None,
    }

    blocked = False
    steps: list[dict[str, Any]] = summary["steps"]
    try:
        for name, scenario in _SCENARIOS:
            if blocked:
                steps.append(
                    {
                        "name": name,
                        "ok": None,
                        "status": "skipped",
                        "duration_ms": None,
                    }
                )
                continue
            _reset_state()
            started = time.perf_counter()
            try:
                detail = scenario(client, raw_url, base_prefix)
            except Exception as exc:
                duration = round((time.perf_counter() - started) * 1000, 3)
                error = _redact(f"{type(exc).__name__}: {exc}", raw_url)
                steps.append(
                    {
                        "name": name,
                        "ok": False,
                        "status": "fail",
                        "duration_ms": duration,
                        "error": error,
                    }
                )
                summary["error"] = summary["error"] or error
                if _is_redis_unavailable(exc):
                    blocked = True
            else:
                duration = round((time.perf_counter() - started) * 1000, 3)
                steps.append(
                    {
                        "name": name,
                        "ok": True,
                        "status": "pass",
                        "duration_ms": duration,
                        "detail": detail,
                    }
                )
    finally:
        _reset_state()
        try:
            cleanup = _cleanup_prefix(client, base_prefix)
            cleanup["db_size_before"] = db_size_before
            summary["cleanup"] = cleanup
            if cleanup["status"] != "clean":
                summary["error"] = summary["error"] or "cleanup left prefixed keys"
        except Exception as exc:
            cleanup_error = _redact(f"{type(exc).__name__}: {exc}", raw_url)
            summary["cleanup"] = {
                "status": "failed",
                "removed_keys": 0,
                "remaining_prefixed_keys": None,
                "db_size_before": db_size_before,
                "db_size_after": None,
                "error": cleanup_error,
            }
            summary["error"] = summary["error"] or cleanup_error
            if _is_redis_unavailable(exc):
                blocked = True
        try:
            client.close()
        except Exception:
            pass

    passed = sum(1 for step in steps if step.get("status") == "pass")
    failed = sum(1 for step in steps if step.get("status") == "fail")
    skipped = sum(1 for step in steps if step.get("status") == "skipped")
    summary["counts"] = {
        "total": len(steps),
        "passed": passed,
        "failed": failed,
        "skipped": skipped,
    }
    cleanup_failed = (summary.get("cleanup") or {}).get("status") != "clean"

    if blocked:
        summary["status"] = "blocked"
        summary["ok"] = False
        _emit(summary)
        return 2
    if failed or skipped or cleanup_failed:
        summary["status"] = "fail"
        summary["ok"] = False
        _emit(summary)
        return 1
    summary["status"] = "pass"
    summary["ok"] = True
    _emit(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
