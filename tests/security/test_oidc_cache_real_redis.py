"""R-08 真实 Redis 集成测试（Lua CAS / 原子读 / 吊销 / pub-sub）。

默认连接本地 `redis://127.0.0.1:6379/15`，可用 `IPPBX_TEST_REDIS_URL` 覆盖；
只接受显式非 0 逻辑 DB，使用唯一前缀并在 teardown 清理所有测试 key。
本地 Redis 不可用或 URL 不安全时自动 skip，不影响普通 `atip unit`。
"""

from __future__ import annotations

import json
import os
import time
import uuid
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest

from app.security import auth as auth_module
from app.security import oidc, revocation_store

pytestmark = pytest.mark.integration

DEFAULT_TEST_REDIS_URL = "redis://127.0.0.1:6379/15"
JWT_TEST_SECRET = "pytest-oidc-cache-real-redis-local-secret"


def _isolated_db_index(url: str) -> int:
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"invalid redis URL: {exc}") from None
    if parsed.scheme not in ("redis", "rediss") or not parsed.hostname:
        raise ValueError("URL must be redis:// or rediss:// with a host")
    if port is not None and port <= 0:
        raise ValueError("URL port must be positive")
    raw_path_db = parsed.path.strip("/")
    query_db_values = parse_qs(parsed.query).get("db")
    query_db: int | None = None
    if query_db_values:
        raw_query = query_db_values[-1].strip()
        if not raw_query.isdigit():
            raise ValueError("db query must be a non-negative integer")
        query_db = int(raw_query)
    if raw_path_db:
        if not raw_path_db.isdigit():
            raise ValueError("database path must be an integer")
        path_db = int(raw_path_db)
    else:
        path_db = query_db if query_db is not None else 0
    if query_db is not None and query_db != path_db:
        raise ValueError("path db and query db disagreement")
    if path_db == 0:
        raise ValueError("Redis DB 0 is not allowed; use an isolated non-zero DB such as /15")
    return path_db


def _reset_state() -> None:
    oidc.reset_oidc_user_cache_backend_state()
    revocation_store.reset_state()
    auth_module.clear_revocations()


def _wait_until(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return bool(predicate())


@pytest.fixture
def redis_env():
    redis = pytest.importorskip("redis")
    url = os.environ.get("IPPBX_TEST_REDIS_URL", "").strip() or DEFAULT_TEST_REDIS_URL
    try:
        db_index = _isolated_db_index(url)
    except ValueError as exc:
        pytest.skip(f"unsafe/invalid test Redis URL: {exc}")

    client = redis.Redis.from_url(
        url,
        decode_responses=True,
        socket_connect_timeout=1.0,
        socket_timeout=1.0,
    )
    try:
        client.ping()
    except Exception as exc:
        try:
            client.close()
        except Exception:
            pass
        pytest.skip(f"local Redis unavailable ({type(exc).__name__})")

    base_prefix = f"ippbx:test:pytest:{os.getpid()}:{uuid.uuid4().hex[:10]}:"

    def make_settings(*, oidc_enabled: bool = True, name: str = "", **overrides):
        prefix = f"{base_prefix}{name}:" if name else base_prefix
        values = {
            "auth_enabled": True,
            "jwt_secret": JWT_TEST_SECRET,
            "jwt_algorithm": "HS256",
            "jwt_expire_minutes": 30,
            "allow_auth_disabled": False,
            "oidc_enabled": oidc_enabled,
            "oidc_require_local_user": False,
            "oidc_user_cache_ttl_seconds": 30.0,
            "oidc_user_cache_backend": "redis",
            "oidc_user_cache_redis_url": url,
            "oidc_user_cache_key_prefix": f"{prefix}oidc:user:",
            "oidc_user_cache_invalidation": "both",
            "oidc_user_cache_channel": f"{prefix}oidc:invalidate",
            "oidc_user_cache_epoch_key": f"{prefix}oidc:user:epoch",
            "revocation_backend": "redis",
            "revocation_redis_url": url,
            "revocation_redis_prefix": f"{prefix}auth:revoked:",
            "revocation_redis_timeout": 1.0,
            "revocation_redis_failure_backoff_seconds": 1.0,
            "redis_url": "",
        }
        values.update(overrides)
        return SimpleNamespace(**values)

    _reset_state()
    try:
        yield SimpleNamespace(
            redis_module=redis,
            client=client,
            url=url,
            db_index=db_index,
            base_prefix=base_prefix,
            settings=make_settings,
        )
    finally:
        _reset_state()
        try:
            keys = list(client.scan_iter(match=f"{base_prefix}*", count=100))
            if keys:
                client.delete(*keys)
            remaining = list(client.scan_iter(match=f"{base_prefix}*", count=100))
            assert not remaining, f"test Redis keys left behind: {remaining}"
        finally:
            try:
                client.close()
            except Exception:
                pass


def test_real_redis_revocation_cross_process_ttl_and_cleanup(redis_env, monkeypatch):
    client = redis_env.client
    settings = redis_env.settings(oidc_enabled=False, name="rev")
    monkeypatch.setattr(auth_module, "_get_settings", lambda: settings)
    auth_module.reset_revocation_backend_state()
    auth_module.clear_revocations()

    token = auth_module.create_access_token(
        "alice", extra_claims={"role": "operator", "scopes": ["read:all"]}
    )
    claims = jwt.decode(token, options={"verify_signature": False})
    jti = str(claims["jti"])
    expires = auth_module.revoke_token(jti=jti, ttl=60)
    key = f"{settings.revocation_redis_prefix}jti:{jti}"

    value = client.get(key)
    assert value is not None
    assert float(value) == pytest.approx(expires, abs=0.01)
    pttl = int(client.pttl(key))
    assert 0 < pttl <= 60000
    assert auth_module.revocation_cache_size() == 1

    # 模拟另一进程：仅清空本进程内存，共享 Redis 仍能拒绝已吊销 token。
    auth_module.clear_revocations()
    assert auth_module.revocation_cache_size() == 0
    assert client.exists(key) == 1
    with pytest.raises(auth_module.InvalidTokenError, match="revoked"):
        auth_module.decode_token(token)
    assert auth_module.is_revoked({"jti": jti}) is True

    auth_module.clear_revocations(clear_redis=True)
    assert auth_module.revocation_cache_size() == 0
    assert client.exists(key) == 0
    assert list(client.scan_iter(match=f"{settings.revocation_redis_prefix}*")) == []


def test_real_redis_oidc_cas_epoch_guard_and_corrupt_epoch_reset(redis_env):
    client = redis_env.client
    settings = redis_env.settings(name="cas")
    now = time.time()
    ttl = 30.0
    subject = "cas-alice"
    key = revocation_store.oidc_user_cache_redis_key(subject, settings)
    epoch_key = revocation_store.oidc_user_cache_epoch_key(settings)
    state = {"exists": True, "disabled": False}

    initial = revocation_store.oidc_user_cache_write(
        subject, state, now, ttl, settings, expected_epoch=None
    )
    assert initial == revocation_store.OIDC_WRITE_STORED
    assert 0 < int(client.pttl(key)) <= 30000
    assert json.loads(client.get(key))["epoch"] == "__missing__"

    assert revocation_store.oidc_user_cache_invalidate([subject], settings) == 1
    assert client.get(epoch_key) == "1"
    assert client.exists(key) == 0

    stale = revocation_store.oidc_user_cache_write(
        subject, state, now, ttl, settings, expected_epoch=None
    )
    assert stale == revocation_store.OIDC_WRITE_EPOCH_MISMATCH
    assert client.exists(key) == 0

    fresh = revocation_store.oidc_user_cache_write(
        subject, state, now, ttl, settings, expected_epoch="1"
    )
    assert fresh == revocation_store.OIDC_WRITE_STORED
    assert json.loads(client.get(key))["epoch"] == "1"

    revocation_store.oidc_user_cache_invalidate([subject], settings)
    assert client.get(epoch_key) == "2"
    newer = revocation_store.oidc_user_cache_write(
        subject,
        {"exists": True, "disabled": True},
        now,
        ttl,
        settings,
        expected_epoch="2",
    )
    assert newer == revocation_store.OIDC_WRITE_STORED
    stale_after_new = revocation_store.oidc_user_cache_write(
        subject,
        {"exists": True, "disabled": False},
        now,
        ttl,
        settings,
        expected_epoch="1",
    )
    assert stale_after_new == revocation_store.OIDC_WRITE_EPOCH_MISMATCH
    preserved = json.loads(client.get(key))
    assert preserved["disabled"] is True and preserved["epoch"] == "2"

    # 真实 Redis INCR 对损坏 epoch 报错后，失效路径应回退 SET "1" 并继续发布。
    client.set(epoch_key, "garbage")
    assert revocation_store.oidc_user_cache_invalidate([subject], settings) == 1
    assert client.get(epoch_key) == "1"
    assert revocation_store.oidc_user_cache_epoch_get(settings) == (True, "1")


def test_real_redis_oidc_atomic_read_lua_matches_miss_legacy_corrupt(redis_env):
    client = redis_env.client
    settings = redis_env.settings(name="read")
    now = time.time()
    ttl = 30.0
    subject = "read-alice"
    key = revocation_store.oidc_user_cache_redis_key(subject, settings)
    epoch_key = revocation_store.oidc_user_cache_epoch_key(settings)

    # epoch key 缺失：Lua 返回整数 0 哨兵，解码为 None。
    assert (
        revocation_store.oidc_user_cache_write(
            subject, {"exists": True, "disabled": True}, now, ttl, settings, expected_epoch=None
        )
        == revocation_store.OIDC_WRITE_STORED
    )
    state, epoch_read, token = revocation_store.oidc_user_cache_read(subject, now, settings)
    assert state == {"exists": True, "disabled": True}
    assert epoch_read is True and token is None

    assert revocation_store.oidc_user_cache_invalidate([subject], settings) == 1
    assert client.get(epoch_key) == "1"
    state, epoch_read, token = revocation_store.oidc_user_cache_read(subject, now, settings)
    assert state is None and epoch_read is False and token is None

    assert (
        revocation_store.oidc_user_cache_write(
            subject, {"exists": True, "disabled": False}, now, ttl, settings, expected_epoch="1"
        )
        == revocation_store.OIDC_WRITE_STORED
    )
    state, epoch_read, token = revocation_store.oidc_user_cache_read(subject, now, settings)
    assert state == {"exists": True, "disabled": False}
    assert epoch_read is True and token == "1"

    legacy = json.dumps(
        {"version": 1, "exists": True, "disabled": True, "expires_at": now + ttl},
        sort_keys=True,
        separators=(",", ":"),
    )
    client.set(key, legacy)
    state, epoch_read, token = revocation_store.oidc_user_cache_read(subject, now, settings)
    assert state is None and epoch_read is True and token == "1"

    for bad_entry in (
        "not-json",
        json.dumps(
            {
                "version": 1,
                "exists": True,
                "disabled": False,
                "expires_at": now + ttl,
                "epoch": "garbage",
            },
            sort_keys=True,
            separators=(",", ":"),
        ),
    ):
        client.set(key, bad_entry)
        state, epoch_read, token = revocation_store.oidc_user_cache_read(subject, now, settings)
        assert state is None and epoch_read is True and token == "1"

    client.delete(key)
    state, epoch_read, token = revocation_store.oidc_user_cache_read(subject, now, settings)
    assert state is None and epoch_read is False and token is None


class _NoEvalRedisClient:
    """包装真实 Redis 客户端并隐藏 EVAL，强制走 WATCH/MULTI 事务回退路径。"""

    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        if name == "eval":
            raise AttributeError("eval hidden for transactional fallback test")
        return getattr(self._inner, name)


def test_real_redis_oidc_transactional_fallback_without_eval(redis_env):
    inner = redis_env.client
    settings = redis_env.settings(name="txn")
    wrapper = _NoEvalRedisClient(inner)
    revocation_store.set_oidc_user_cache_redis_client(wrapper)
    now = time.time()
    ttl = 30.0
    subject = "txn-alice"
    key = revocation_store.oidc_user_cache_redis_key(subject, settings)
    epoch_key = revocation_store.oidc_user_cache_epoch_key(settings)

    assert not hasattr(wrapper, "eval")
    initial = revocation_store.oidc_user_cache_write(
        subject, {"exists": True, "disabled": True}, now, ttl, settings, expected_epoch=None
    )
    assert initial == revocation_store.OIDC_WRITE_STORED
    assert 0 < int(inner.pttl(key)) <= 30000
    assert json.loads(inner.get(key))["epoch"] == "__missing__"
    state, epoch_read, token = revocation_store.oidc_user_cache_read(subject, now, settings)
    assert state == {"exists": True, "disabled": True}
    assert epoch_read is True and token is None

    assert revocation_store.oidc_user_cache_invalidate([subject], settings) == 1
    assert inner.get(epoch_key) == "1"
    assert inner.exists(key) == 0
    stale = revocation_store.oidc_user_cache_write(
        subject, {"exists": True, "disabled": False}, now, ttl, settings, expected_epoch=None
    )
    assert stale == revocation_store.OIDC_WRITE_EPOCH_MISMATCH
    assert inner.exists(key) == 0

    fresh = revocation_store.oidc_user_cache_write(
        subject, {"exists": True, "disabled": False}, now, ttl, settings, expected_epoch="1"
    )
    assert fresh == revocation_store.OIDC_WRITE_STORED
    state, epoch_read, token = revocation_store.oidc_user_cache_read(subject, now, settings)
    assert state == {"exists": True, "disabled": False}
    assert epoch_read is True and token == "1"

    legacy = json.dumps(
        {"version": 1, "exists": True, "disabled": True, "expires_at": now + ttl},
        sort_keys=True,
        separators=(",", ":"),
    )
    inner.set(key, legacy)
    state, epoch_read, token = revocation_store.oidc_user_cache_read(subject, now, settings)
    assert state is None and epoch_read is True and token == "1"
    assert revocation_store.oidc_user_cache_backend_status(settings)["redis_in_backoff"] is False


def test_real_redis_oidc_invalidate_publishes_pubsub_event(redis_env):
    client = redis_env.client
    settings = redis_env.settings(name="pubsub")
    channel = settings.oidc_user_cache_channel
    sub_client = redis_env.redis_module.Redis.from_url(
        redis_env.url,
        decode_responses=True,
        socket_connect_timeout=1.0,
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
        assert confirm is not None

        deleted = revocation_store.oidc_user_cache_invalidate(["pubsub-alice"], settings)
        assert deleted == 0
        event = None
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            message = pubsub.get_message(timeout=0.2)
            if message is not None and message.get("type") == "message":
                event = message
                break
        assert event is not None
        assert event.get("channel") == channel
        raw_data = event.get("data")
        if isinstance(raw_data, (bytes, bytearray)):
            raw_data = raw_data.decode("utf-8")
        assert json.loads(raw_data) == {"version": 1, "subjects": ["pubsub-alice"]}
        assert client.get(settings.oidc_user_cache_epoch_key) == "1"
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


def test_real_redis_oidc_invalidator_thread_clears_local_cache(redis_env):
    client = redis_env.client
    settings = redis_env.settings(name="thread")
    channel = settings.oidc_user_cache_channel

    assert oidc.start_oidc_cache_invalidator(settings) is True
    try:
        ready = _wait_until(
            lambda: sum(
                int(count) for _name, count in client.pubsub_numsub(channel)
            )
            >= 1,
            timeout=3.0,
        )
        assert ready, "OIDC invalidator thread did not subscribe to real Redis"
        assert oidc.oidc_cache_invalidator_status(settings)["running"] is True
        # 订阅成功后线程会先清空一次本地缓存；等待该动作完成后再注入活缓存。
        time.sleep(0.2)
        oidc._store_user_state(
            "alice",
            {"exists": True, "disabled": False},
            oidc._monotonic(),
            30.0,
            epoch=None,
        )
        assert "alice" in oidc._user_state_cache
        time.sleep(0.05)
        assert "alice" in oidc._user_state_cache

        assert revocation_store.oidc_user_cache_invalidate(["alice"], settings) == 0
        assert _wait_until(lambda: "alice" not in oidc._user_state_cache, timeout=3.0)
        assert client.get(settings.oidc_user_cache_epoch_key) == "1"
    finally:
        assert oidc.stop_oidc_cache_invalidator() is True
