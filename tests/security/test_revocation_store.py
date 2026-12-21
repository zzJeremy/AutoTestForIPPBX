"""R-08 跨进程 token 吊销（Redis 后端 + 内存回退）单元测试。

全程注入 FakeRedis，不发起任何网络请求。
"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest
from redis.exceptions import WatchError as _WatchError

from app.security import auth as auth_module
from app.security import revocation_store

pytestmark = pytest.mark.unit

PREFIX = "ippbx:auth:revoked:"


class _Clock:
    def __init__(self, value: float | None = None):
        self.value = time.time() if value is None else value

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


class FakeRedis:
    """最小同步 Redis 替身：支持 set(px)/get/delete 与 TTL 过期。"""

    def __init__(self, clock: _Clock):
        self.clock = clock
        self.data: dict[str, tuple[str, float | None]] = {}
        self.set_calls: list[tuple[str, str, int | None]] = []
        self.get_calls: list[str] = []
        self.delete_calls: list[tuple[str, ...]] = []

    def set(self, key: str, value: str, px: int | None = None):
        expires_at = None if px is None else self.clock() + px / 1000.0
        self.data[key] = (value, expires_at)
        self.set_calls.append((key, value, px))
        return True

    def get(self, key: str):
        self.get_calls.append(key)
        entry = self.data.get(key)
        if entry is None:
            return None
        value, expires_at = entry
        if expires_at is not None and self.clock() >= expires_at:
            self.data.pop(key, None)
            return None
        return value

    def delete(self, *keys: str) -> int:
        self.delete_calls.append(tuple(keys))
        removed = 0
        for key in keys:
            if self.data.pop(key, None) is not None:
                removed += 1
        return removed


class OutageRedis:
    def __init__(self):
        self.set_calls = 0
        self.get_calls = 0

    def set(self, *_args, **_kwargs):
        self.set_calls += 1
        raise ConnectionError("redis down")

    def get(self, *_args, **_kwargs):
        self.get_calls += 1
        raise ConnectionError("redis down")

    def delete(self, *_args, **_kwargs):
        raise ConnectionError("redis down")


def _settings(**overrides):
    base = {
        "auth_enabled": True,
        "jwt_secret": "revocation-store-test-secret",
        "jwt_algorithm": "HS256",
        "jwt_expire_minutes": 30,
        "allow_auth_disabled": False,
        "oidc_enabled": False,
        "redis_url": "redis://fallback.invalid:6379/0",
        "revocation_backend": "auto",
        "revocation_redis_url": "redis://fake-redis.invalid:6379/0",
        "revocation_redis_prefix": PREFIX,
        "revocation_redis_timeout": 0.5,
        "revocation_redis_failure_backoff_seconds": 5.0,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


@pytest.fixture
def clock(monkeypatch):
    c = _Clock()
    monkeypatch.setattr(auth_module, "_now", c)
    monkeypatch.setattr(revocation_store, "_monotonic", c)
    return c


@pytest.fixture(autouse=True)
def _reset_state():
    auth_module.reset_revocation_backend_state()
    auth_module.clear_revocations()
    yield
    auth_module.reset_revocation_backend_state()
    auth_module.clear_revocations()


def _use(monkeypatch, settings, fake=None):
    monkeypatch.setattr(auth_module, "_get_settings", lambda: settings)
    if fake is not None:
        auth_module.set_revocation_redis_client(fake)


def test_revoke_writes_memory_and_redis_key_with_prefix_and_ttl(monkeypatch, clock):
    settings = _settings()
    fake = FakeRedis(clock)
    _use(monkeypatch, settings, fake)

    expires = auth_module.revoke_token(jti="tok-1", ttl=60)

    assert expires == pytest.approx(clock() + 60)
    assert auth_module.is_revoked({"jti": "tok-1"}) is True
    assert auth_module.revocation_cache_size() == 1
    assert [(key, px) for key, _value, px in fake.set_calls] == [
        (f"{PREFIX}jti:tok-1", 60000)
    ]
    assert float(fake.data[f"{PREFIX}jti:tok-1"][0]) == pytest.approx(expires)

    # 模拟另一进程：清空本进程内存后仍通过 Redis 判定已吊销
    auth_module.clear_revocations()
    assert auth_module.revocation_cache_size() == 0
    assert auth_module.is_revoked({"jti": "tok-1"}) is True

    # sub 类型 key 格式：sub:<subject>:exp:<exp> 与 sub:<subject>
    fake2 = FakeRedis(clock)
    auth_module.set_revocation_redis_client(fake2)
    exp = int(clock()) + 120
    auth_module.revoke_token(subject="alice", exp=exp, ttl=120)
    auth_module.revoke_token(subject="bob", ttl=30)
    keys = [call[0] for call in fake2.set_calls]
    assert keys == [
        f"{PREFIX}sub:alice:exp:{exp}",
        f"{PREFIX}sub:bob",
    ]


def test_custom_prefix_and_redis_url_fallback(monkeypatch, clock):
    settings = _settings(revocation_redis_prefix="custom:revoked:")
    fake = FakeRedis(clock)
    _use(monkeypatch, settings, fake)

    auth_module.revoke_token(jti="custom-1", ttl=15)

    assert fake.set_calls[0][0] == "custom:revoked:jti:custom-1"
    assert revocation_store.revocation_backend_status(settings)["redis_prefix"] == "custom:revoked:"


def test_cross_process_revoke_read_with_empty_memory_and_decode_rejects(monkeypatch, clock):
    settings = _settings()
    fake = FakeRedis(clock)
    _use(monkeypatch, settings, fake)

    token = auth_module.create_access_token(
        "alice", extra_claims={"role": "operator", "scopes": ["read:all"]}
    )
    claims = auth_module.jwt.decode(token, options={"verify_signature": False})
    # 模拟另一进程已把 jti 写入共享 Redis，本进程内存为空
    key = f"{PREFIX}jti:{claims['jti']}"
    fake.set(key, "1", px=int((claims["exp"] - clock()) * 1000))
    auth_module.clear_revocations()
    assert auth_module.revocation_cache_size() == 0

    assert auth_module.is_revoked({"jti": claims["jti"]}) is True
    assert key in fake.get_calls
    with pytest.raises(auth_module.InvalidTokenError, match="revoked"):
        auth_module.decode_token(token)

    # 其他 token 不受影响
    other = auth_module.create_access_token("alice")
    assert auth_module.decode_token(other)["sub"] == "alice"


def test_redis_ttl_expiry_falls_back_to_memory_cleanup(monkeypatch, clock):
    settings = _settings()
    fake = FakeRedis(clock)
    _use(monkeypatch, settings, fake)

    auth_module.revoke_token(jti="short", ttl=10)
    assert auth_module.is_revoked({"jti": "short"}) is True

    clock.advance(11)

    assert auth_module.is_revoked({"jti": "short"}) is False
    assert fake.get(f"{PREFIX}jti:short") is None
    assert auth_module.revocation_cache_size() == 0


def test_redis_outage_falls_back_to_memory_logs_once_and_no_exception(
    monkeypatch, clock, caplog
):
    settings = _settings()
    caplog.set_level("WARNING", logger=revocation_store.__name__)

    # 跨进程读取失败：不抛异常，返回内存结果 False，进入 backoff 并限流告警
    outage = OutageRedis()
    _use(monkeypatch, settings, outage)
    assert auth_module.is_revoked({"jti": "outage-1"}) is False
    assert outage.get_calls == 1
    assert auth_module.is_revoked({"jti": "outage-1"}) is False
    assert outage.get_calls == 1  # backoff 期间不再尝试

    # 写入失败不抛异常，进程内吊销仍生效
    expires = auth_module.revoke_token(jti="outage-2", ttl=60)
    assert expires > clock()
    assert auth_module.is_revoked({"jti": "outage-2"}) is True
    assert outage.set_calls == 0  # 仍在 backoff
    auth_module.clear_revocations()
    assert auth_module.is_revoked({"jti": "outage-2"}) is False

    warnings = [r for r in caplog.records if "Redis backend unavailable" in r.getMessage()]
    assert len(warnings) == 1

    status = auth_module.revocation_backend_status()
    assert status["redis_enabled"] is True
    assert status["redis_in_backoff"] is True
    assert status["redis_available"] is False

    # 冷却期后恢复尝试写入（仍故障，不抛异常且设置 backoff）
    clock.advance(6)
    auth_module.revoke_token(jti="outage-3", ttl=60)
    assert outage.set_calls == 1
    assert auth_module.revocation_backend_status()["redis_in_backoff"] is True

    # 替换正常 fake 后恢复跨进程读写
    healthy = FakeRedis(clock)
    auth_module.set_revocation_redis_client(healthy)
    auth_module.revoke_token(jti="ok-1", ttl=60)
    auth_module.clear_revocations()
    assert auth_module.is_revoked({"jti": "ok-1"}) is True


def test_backend_memory_disables_all_redis_calls(monkeypatch, clock):
    settings = _settings(revocation_backend="memory")
    fake = FakeRedis(clock)
    _use(monkeypatch, settings, fake)

    auth_module.revoke_token(jti="mem-only", ttl=60)
    assert auth_module.is_revoked({"jti": "mem-only"}) is True
    auth_module.clear_revocations()
    assert auth_module.is_revoked({"jti": "mem-only"}) is False

    assert fake.set_calls == []
    assert fake.get_calls == []
    status = auth_module.revocation_backend_status()
    assert status["backend"] == "memory"
    assert status["redis_enabled"] is False
    assert status["redis_available"] is False


def test_auto_without_any_redis_url_is_memory_only(monkeypatch, clock):
    settings = _settings(redis_url="", revocation_redis_url="")
    monkeypatch.setattr(auth_module, "_get_settings", lambda: settings)

    def _must_not_create_client(_settings):
        raise AssertionError("Redis client must not be created without URL")

    monkeypatch.setattr(revocation_store, "_get_redis_client", _must_not_create_client)

    auth_module.revoke_token(jti="no-url", ttl=30)
    auth_module.clear_revocations()
    assert auth_module.is_revoked({"jti": "no-url"}) is False
    assert auth_module.revocation_backend_status()["redis_enabled"] is False


def test_redis_url_falls_back_to_settings_redis_url(monkeypatch, clock):
    settings = _settings(revocation_redis_url="")
    fake = FakeRedis(clock)
    _use(monkeypatch, settings, fake)

    auth_module.revoke_token(jti="fallback-url", ttl=30)

    assert fake.set_calls and fake.set_calls[0][0] == f"{PREFIX}jti:fallback-url"
    status = auth_module.revocation_backend_status()
    assert status["redis_url_configured"] is True


def test_clear_revocations_memory_only_by_default_and_explicit_clear_redis(
    monkeypatch, clock
):
    settings = _settings()
    fake = FakeRedis(clock)
    _use(monkeypatch, settings, fake)

    auth_module.revoke_token(jti="keep-1", ttl=60)
    auth_module.revoke_token(subject="carol", ttl=60)
    written = {f"{PREFIX}jti:keep-1", f"{PREFIX}sub:carol"}
    assert written <= set(fake.data)

    auth_module.clear_revocations()
    assert auth_module.revocation_cache_size() == 0
    assert fake.delete_calls == []
    assert written <= set(fake.data)

    auth_module.clear_revocations(clear_redis=True)
    assert len(fake.delete_calls) == 1
    assert set(fake.delete_calls[0]) == written
    assert fake.data == {}


def test_backend_status_exposes_hook_and_defaults_without_network(monkeypatch):
    settings = _settings(revocation_redis_url="", redis_url="")
    monkeypatch.setattr(auth_module, "_get_settings", lambda: settings)
    # 未注入客户端且无 URL -> 不会创建真实 Redis 客户端
    status = auth_module.revocation_backend_status()
    assert status["backend"] == "auto"
    assert status["redis_url_configured"] is False
    assert status["redis_client_injected"] is False
    assert status["redis_keys_written"] == 0


class FakeOidcRedis(FakeRedis):
    """支持 incr/publish 的同步 Redis 替身（OIDC 用户缓存 epoch + pub/sub）。"""

    def __init__(self, clock: _Clock):
        super().__init__(clock)
        self.incr_calls: list[str] = []
        self.publish_calls: list[tuple[str, str]] = []

    def incr(self, key: str) -> int:
        self.incr_calls.append(key)
        entry = self.data.get(key)
        if entry is not None:
            try:
                current = int(str(entry[0]).strip())
            except ValueError:
                raise ValueError("value is not an integer or out of range") from None
        else:
            current = 0
        self.data[key] = (str(current + 1), None)
        return current + 1

    def publish(self, channel: str, payload: str) -> int:
        self.publish_calls.append((channel, payload))
        return 0


def _oidc_cache_settings(**overrides):
    base = _settings(
        oidc_enabled=True,
        oidc_user_cache_backend="auto",
        oidc_user_cache_redis_url="",
        oidc_user_cache_key_prefix=PREFIX,
        oidc_user_cache_channel="custom:oidc:invalidate",
        oidc_user_cache_epoch_key="custom:oidc:epoch",
        oidc_user_cache_invalidation="epoch",
    )
    values = vars(base).copy()
    values.update(overrides)
    return SimpleNamespace(**values)


def test_oidc_invalidate_deletes_keys_increments_epoch_and_publishes(monkeypatch, clock):
    import json

    settings = _oidc_cache_settings()
    fake = FakeOidcRedis(clock)
    revocation_store.set_oidc_user_cache_redis_client(fake)
    fake.data[f"{PREFIX}alice"] = ("v", None)
    fake.data[f"{PREFIX}bob"] = ("v", None)

    deleted = revocation_store.oidc_user_cache_invalidate(
        [" alice ", "alice", "bob", "", None], settings
    )

    assert deleted == 2
    assert f"{PREFIX}alice" not in fake.data
    assert f"{PREFIX}bob" not in fake.data
    assert fake.incr_calls == ["custom:oidc:epoch"]
    assert fake.data["custom:oidc:epoch"][0] == "1"
    channel, payload = fake.publish_calls[-1]
    assert channel == "custom:oidc:invalidate"
    assert json.loads(payload) == {"version": 1, "subjects": ["alice", "bob"]}

    available, epoch = revocation_store.oidc_user_cache_epoch_get(settings)
    assert (available, epoch) == (True, "1")
    status = revocation_store.oidc_user_cache_backend_status(settings)
    assert status["invalidation_mode"] == "epoch"
    assert status["epoch_key"] == "custom:oidc:epoch"
    assert status["invalidation_channel"] == "custom:oidc:invalidate"


def test_oidc_invalidate_corrupt_epoch_resets_and_still_publishes(clock):
    import json

    settings = _oidc_cache_settings()
    fake = FakeOidcRedis(clock)
    revocation_store.set_oidc_user_cache_redis_client(fake)
    fake.data[f"{PREFIX}alice"] = ("v", None)
    fake.data["custom:oidc:epoch"] = ("not-an-int", None)

    available, epoch = revocation_store.oidc_user_cache_epoch_get(settings)
    assert available is True
    assert epoch == revocation_store.OIDC_EPOCH_INVALID

    deleted = revocation_store.oidc_user_cache_invalidate(["alice"], settings)
    assert deleted == 1
    assert fake.data["custom:oidc:epoch"][0] == "1"
    available, epoch = revocation_store.oidc_user_cache_epoch_get(settings)
    assert (available, epoch) == (True, "1")
    channel, payload = fake.publish_calls[-1]
    assert channel == "custom:oidc:invalidate"
    assert json.loads(payload)["subjects"] == ["alice"]


def test_oidc_invalidate_without_incr_or_publish_is_best_effort(clock):
    settings = _oidc_cache_settings()
    fake = FakeRedis(clock)  # 无 incr/publish 的旧替身
    revocation_store.set_oidc_user_cache_redis_client(fake)
    fake.data[f"{PREFIX}alice"] = ("v", None)

    assert revocation_store.oidc_user_cache_invalidate(["alice"], settings) == 1
    assert f"{PREFIX}alice" not in fake.data
    # epoch 缺失/get 仍安全
    assert revocation_store.oidc_user_cache_epoch_get(settings) == (True, None)


def test_oidc_epoch_get_handles_missing_corrupt_and_redis_outage(clock):
    settings = _oidc_cache_settings()
    fake = FakeOidcRedis(clock)
    revocation_store.set_oidc_user_cache_redis_client(fake)
    assert revocation_store.oidc_user_cache_epoch_get(settings) == (True, None)

    fake.data["custom:oidc:epoch"] = ("garbage", None)
    assert revocation_store.oidc_user_cache_epoch_get(settings) == (
        True,
        revocation_store.OIDC_EPOCH_INVALID,
    )

    class _Outage:
        def get(self, *_args, **_kwargs):
            raise ConnectionError("redis down")

    revocation_store.set_oidc_user_cache_redis_client(_Outage())
    assert revocation_store.oidc_user_cache_epoch_get(settings) == (False, None)


class _FakeCasRedis(FakeOidcRedis):
    """模拟 Redis EVAL 语义的替身：解释 epoch CAS 写入与原子读 Lua 脚本。"""

    def __init__(self, clock: _Clock):
        super().__init__(clock)
        self.eval_calls: list[tuple[str, int, tuple]] = []
        self.cas_eval_calls: list[tuple[str, int, tuple]] = []
        self.read_eval_calls: list[tuple[str, int, tuple]] = []
        self.fail_eval_times = 0
        self.eval_supported = True

    def eval(self, script: str, num_keys: int, *args):
        self.eval_calls.append((script, num_keys, args))
        if self.fail_eval_times > 0:
            self.fail_eval_times -= 1
            raise ConnectionError("redis eval down")
        if not self.eval_supported:
            raise NotImplementedError("EVAL not supported by this client")
        if num_keys != 2:
            raise ValueError("num_keys must be 2")
        if "redis.call('SET'" in script:
            self.cas_eval_calls.append((script, num_keys, args))
            epoch_key, entry_key = args[0], args[1]
            expected, payload, ttl_ms = args[2], args[3], int(args[4])
            current = self.data.get(epoch_key)
            if current is not None:
                value, expires_at = current
                if expires_at is not None and self.clock() >= expires_at:
                    self.data.pop(epoch_key, None)
                    current = None
            cur = None if current is None else current[0]
            if expected == "__missing__":
                ok = cur is None
            elif expected == "__invalid__":
                if cur is None:
                    ok = False
                else:
                    try:
                        n = float(str(cur).strip())
                        ok = not (n >= 0 and n == int(n))
                    except (ValueError, OverflowError):
                        ok = True
            else:
                if cur is None:
                    ok = False
                else:
                    try:
                        n = float(str(cur).strip())
                        e = float(expected)
                        ok = n >= 0 and n == int(n) and n == e
                    except (ValueError, OverflowError):
                        ok = False
            if not ok:
                return 0
            if "'PX'" not in script:
                raise AssertionError("unexpected CAS script")
            self.set(entry_key, payload, px=ttl_ms)
            return 1
        if "redis.call('GET', KEYS[1])" not in script:
            raise AssertionError("unexpected read script")
        self.read_eval_calls.append((script, num_keys, args))
        entry_key, epoch_key = args[0], args[1]
        entry = self.get(entry_key)
        if entry is None:
            return None
        epoch = self.get(epoch_key)
        return [entry, epoch if epoch is not None else 0]


def test_oidc_write_cas_uses_eval_with_epoch_guard_and_ttl(monkeypatch, clock):
    import json

    settings = _oidc_cache_settings()
    fake = _FakeCasRedis(clock)
    revocation_store.set_oidc_user_cache_redis_client(fake)
    state = {"exists": True, "disabled": False}

    # epoch 缺失：expected_epoch=None 语义为“要求当前仍缺失”
    assert (
        revocation_store.oidc_user_cache_write(
            "alice", state, clock(), 30.0, settings, expected_epoch=None
        )
        == revocation_store.OIDC_WRITE_STORED
    )
    assert len(fake.eval_calls) == 1
    script, num_keys, args = fake.eval_calls[0]
    assert "redis.call" in script
    assert num_keys == 2
    assert args[:3] == (
        "custom:oidc:epoch",
        f"{PREFIX}alice",
        "__missing__",
    )
    key, payload_str, ttl_ms = fake.set_calls[-1]
    assert (key, ttl_ms) == (f"{PREFIX}alice", 30000)
    assert json.loads(payload_str) == {
        "version": 1,
        "exists": True,
        "disabled": False,
        "expires_at": round(clock() + 30.0, 3),
        "epoch": "__missing__",
    }

    # epoch 已变为 1：读取时捕获的旧 token（缺失）不得覆盖/写入新 key
    fake.data["custom:oidc:epoch"] = ("1", None)
    assert (
        revocation_store.oidc_user_cache_write(
            "bob", state, clock(), 30.0, settings, expected_epoch=None
        )
        == revocation_store.OIDC_WRITE_EPOCH_MISMATCH
    )
    assert f"{PREFIX}bob" not in fake.data

    # 匹配的十进制 epoch 可以写入；不匹配则拒绝
    assert (
        revocation_store.oidc_user_cache_write(
            "bob", state, clock(), 30.0, settings, expected_epoch="1"
        )
        == revocation_store.OIDC_WRITE_STORED
    )
    assert f"{PREFIX}bob" in fake.data
    assert json.loads(fake.data[f"{PREFIX}bob"][0])["epoch"] == "1"
    assert (
        revocation_store.oidc_user_cache_set(
            "carol", state, clock(), 30.0, settings, expected_epoch="0"
        )
        is False
    )
    assert f"{PREFIX}carol" not in fake.data

    # 损坏 epoch 读取为 invalid：仅当 epoch 仍损坏时允许写入；恢复为数字后拒绝
    fake.data["custom:oidc:epoch"] = ("garbage", None)
    assert (
        revocation_store.oidc_user_cache_write(
            "dave", state, clock(), 30.0, settings, expected_epoch="invalid"
        )
        == revocation_store.OIDC_WRITE_STORED
    )
    assert json.loads(fake.data[f"{PREFIX}dave"][0])["epoch"] == "__invalid__"
    fake.data["custom:oidc:epoch"] = ("1", None)
    assert (
        revocation_store.oidc_user_cache_write(
            "erin", state, clock(), 30.0, settings, expected_epoch="invalid"
        )
        == revocation_store.OIDC_WRITE_EPOCH_MISMATCH
    )
    assert f"{PREFIX}erin" not in fake.data

    # 显式 expected_epoch 包装：匹配 -> True
    assert (
        revocation_store.oidc_user_cache_set(
            "frank", state, clock(), 15.0, settings, expected_epoch="1"
        )
        is True
    )
    assert fake.set_calls[-1][0] == f"{PREFIX}frank"
    assert fake.set_calls[-1][2] == 15000


def test_oidc_write_cas_fallback_without_eval_compares_epoch_before_set(clock):
    settings = _oidc_cache_settings()
    legacy = FakeOidcRedis(clock)  # 无 eval 方法
    revocation_store.set_oidc_user_cache_redis_client(legacy)
    state = {"exists": True, "disabled": True}

    assert (
        revocation_store.oidc_user_cache_write(
            "alice", state, clock(), 30.0, settings, expected_epoch=None
        )
        == revocation_store.OIDC_WRITE_STORED
    )
    assert legacy.set_calls[-1][0] == f"{PREFIX}alice"
    assert legacy.set_calls[-1][2] == 30000

    # epoch 已变化：回退 get 比较失败 -> 不调用 set
    legacy.data["custom:oidc:epoch"] = ("5", None)
    assert (
        revocation_store.oidc_user_cache_write(
            "bob", state, clock(), 30.0, settings, expected_epoch=None
        )
        == revocation_store.OIDC_WRITE_EPOCH_MISMATCH
    )
    assert f"{PREFIX}bob" not in legacy.data
    assert all(call[0] != f"{PREFIX}bob" for call in legacy.set_calls)

    assert (
        revocation_store.oidc_user_cache_write(
            "bob", state, clock(), 30.0, settings, expected_epoch="5"
        )
        == revocation_store.OIDC_WRITE_STORED
    )
    assert f"{PREFIX}bob" in legacy.data
    assert revocation_store.oidc_user_cache_set(
        "carol", state, clock(), 30.0, settings, expected_epoch="4"
    ) is False
    assert f"{PREFIX}carol" not in legacy.data

    # 有 eval 方法但抛 NotImplementedError：安全回退 get/set
    fake = _FakeCasRedis(clock)
    fake.eval_supported = False
    fake.data["custom:oidc:epoch"] = ("2", None)
    revocation_store.set_oidc_user_cache_redis_client(fake)
    assert (
        revocation_store.oidc_user_cache_write(
            "dave", state, clock(), 30.0, settings, expected_epoch="2"
        )
        == revocation_store.OIDC_WRITE_STORED
    )
    assert fake.eval_calls and f"{PREFIX}dave" in fake.data


def test_oidc_write_cas_eval_outage_enters_backoff_without_exception(clock, caplog):
    settings = _oidc_cache_settings()
    fake = _FakeCasRedis(clock)
    fake.fail_eval_times = 1
    revocation_store.set_oidc_user_cache_redis_client(fake)
    caplog.set_level("WARNING", logger=revocation_store.__name__)
    state = {"exists": True, "disabled": False}

    assert (
        revocation_store.oidc_user_cache_write(
            "alice", state, clock(), 30.0, settings, expected_epoch=None
        )
        == revocation_store.OIDC_WRITE_UNAVAILABLE
    )
    assert fake.set_calls == []
    assert len(fake.eval_calls) == 1
    status = revocation_store.oidc_user_cache_backend_status(settings)
    assert status["redis_in_backoff"] is True

    # backoff 期间不再触碰 Redis
    assert (
        revocation_store.oidc_user_cache_write(
            "bob", state, clock(), 30.0, settings, expected_epoch=None
        )
        == revocation_store.OIDC_WRITE_UNAVAILABLE
    )
    assert len(fake.eval_calls) == 1
    warnings = [
        r for r in caplog.records if "OIDC user cache Redis backend unavailable" in r.getMessage()
    ]
    assert len(warnings) == 1
    assert "redis://" not in warnings[0].getMessage()


def _cache_entry_json(
    *,
    exists: bool = True,
    disabled: bool = False,
    expires_at: float = 1e12,
    epoch: object = "__missing__",
    include_epoch: bool = True,
) -> str:
    import json

    payload: dict[str, object] = {
        "version": 1,
        "exists": exists,
        "disabled": disabled,
        "expires_at": expires_at,
    }
    if include_epoch:
        payload["epoch"] = epoch
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def test_oidc_cache_atomic_read_validates_entry_epoch_and_rejects_legacy(clock):
    settings = _oidc_cache_settings()
    fake = _FakeCasRedis(clock)
    revocation_store.set_oidc_user_cache_redis_client(fake)
    key = f"{PREFIX}alice"
    epoch_key = "custom:oidc:epoch"

    # epoch 1 与条目 epoch 1 匹配 -> 原子读命中，脚本 KEYS=[cache_key, epoch_key]
    fake.data[epoch_key] = ("1", None)
    fake.data[key] = (_cache_entry_json(epoch="1", disabled=True), None)
    state, epoch_read, token = revocation_store.oidc_user_cache_read(
        "alice", clock(), settings
    )
    assert state == {"exists": True, "disabled": True}
    assert (epoch_read, token) == (True, "1")
    assert len(fake.read_eval_calls) == 1
    script, num_keys, args = fake.read_eval_calls[0]
    assert num_keys == 2 and args == (key, epoch_key)
    assert "redis.call('GET', KEYS[1])" in script
    assert "redis.call('SET'" not in script

    # epoch 已递增 -> 条目 epoch 失配：按未命中并返回当前 token
    fake.data[epoch_key] = ("2", None)
    state, epoch_read, token = revocation_store.oidc_user_cache_read(
        "alice", clock(), settings
    )
    assert state is None
    assert (epoch_read, token) == (True, "2")

    # 旧版条目缺少 epoch：epoch 模式下不可信，按未命中
    fake.data[key] = (_cache_entry_json(include_epoch=False), None)
    state, epoch_read, token = revocation_store.oidc_user_cache_read(
        "alice", clock(), settings
    )
    assert state is None
    assert (epoch_read, token) == (True, "2")

    # 损坏 JSON / 非法 epoch 字段 -> 未命中
    for corrupt in (
        "not-json",
        _cache_entry_json(epoch=123),
        _cache_entry_json(epoch="garbage"),
    ):
        fake.data[key] = (corrupt, None)
        state, epoch_read, token = revocation_store.oidc_user_cache_read(
            "alice", clock(), settings
        )
        assert state is None
        assert (epoch_read, token) == (True, "2")

    # epoch key 缺失（Lua 哨兵 0）与条目 epoch "__missing__" 匹配
    fake.data.pop(epoch_key, None)
    fake.data[key] = (_cache_entry_json(epoch="__missing__"), None)
    state, epoch_read, token = revocation_store.oidc_user_cache_read(
        "alice", clock(), settings
    )
    assert state == {"exists": True, "disabled": False}
    assert (epoch_read, token) == (True, None)

    # epoch key 缺失但条目带十进制 epoch -> 失配
    fake.data[key] = (_cache_entry_json(epoch="1"), None)
    state, epoch_read, token = revocation_store.oidc_user_cache_read(
        "alice", clock(), settings
    )
    assert state is None
    assert (epoch_read, token) == (True, None)


def test_oidc_cache_atomic_read_rejects_stale_entry_after_concurrent_epoch_bump(clock):
    settings = _oidc_cache_settings()
    key = f"{PREFIX}alice"
    epoch_key = "custom:oidc:epoch"
    fake = _FakeCasRedis(clock)
    fake.data[epoch_key] = ("1", None)
    fake.data[key] = (_cache_entry_json(epoch="1", disabled=True), None)
    revocation_store.set_oidc_user_cache_redis_client(fake)

    # 模拟并发失效在原子读执行前完成 epoch 递增（假设旧 key 删除未发生/滞后）：
    # 原子读看到条目 epoch=1 与当前 epoch=2，失配 -> 不返回陈旧值。
    fake.data[epoch_key] = ("2", None)
    state, epoch_read, token = revocation_store.oidc_user_cache_read(
        "alice", clock(), settings
    )
    assert state is None
    assert (epoch_read, token) == (True, "2")


def test_oidc_cache_read_non_epoch_mode_accepts_legacy_but_rejects_malformed_epoch(
    clock,
):
    settings = _oidc_cache_settings(oidc_user_cache_invalidation="pubsub")
    fake = _FakeCasRedis(clock)
    revocation_store.set_oidc_user_cache_redis_client(fake)
    key = f"{PREFIX}alice"

    fake.data[key] = (_cache_entry_json(include_epoch=False, disabled=True), None)
    state, epoch_read, token = revocation_store.oidc_user_cache_read(
        "alice", clock(), settings
    )
    assert state == {"exists": True, "disabled": True}
    assert (epoch_read, token) == (False, None)

    fake.data[key] = (_cache_entry_json(epoch=123), None)
    state, epoch_read, token = revocation_store.oidc_user_cache_read(
        "alice", clock(), settings
    )
    assert state is None
    assert (epoch_read, token) == (False, None)


def test_oidc_cache_read_fallback_get_get_when_eval_missing_or_notimplemented(clock):
    settings = _oidc_cache_settings()
    key = f"{PREFIX}alice"
    epoch_key = "custom:oidc:epoch"

    # 无 eval 的旧 fake：回退 GET entry -> GET epoch 并比较
    legacy = FakeOidcRedis(clock)
    revocation_store.set_oidc_user_cache_redis_client(legacy)
    legacy.data[epoch_key] = ("3", None)
    legacy.data[key] = (_cache_entry_json(epoch="3", disabled=True), None)
    state, epoch_read, token = revocation_store.oidc_user_cache_read(
        "alice", clock(), settings
    )
    assert state == {"exists": True, "disabled": True}
    assert (epoch_read, token) == (True, "3")
    assert key in legacy.get_calls and epoch_key in legacy.get_calls

    legacy.data[epoch_key] = ("4", None)
    state, epoch_read, token = revocation_store.oidc_user_cache_read(
        "alice", clock(), settings
    )
    assert state is None
    assert (epoch_read, token) == (True, "4")

    # 有 eval 但抛 NotImplementedError：回退 GET/GET
    fake = _FakeCasRedis(clock)
    fake.eval_supported = False
    fake.data[epoch_key] = ("5", None)
    fake.data[key] = (_cache_entry_json(epoch="5"), None)
    revocation_store.set_oidc_user_cache_redis_client(fake)
    state, epoch_read, token = revocation_store.oidc_user_cache_read(
        "alice", clock(), settings
    )
    assert state == {"exists": True, "disabled": False}
    assert (epoch_read, token) == (True, "5")
    assert fake.eval_calls and key in fake.get_calls

    # 有 eval 但抛 AttributeError：同样回退 GET/GET
    class _AttributeErrorEvalRedis(FakeOidcRedis):
        def eval(self, *_args, **_kwargs):
            raise AttributeError("eval unavailable")

    attr_fake = _AttributeErrorEvalRedis(clock)
    attr_fake.data[epoch_key] = ("6", None)
    attr_fake.data[key] = (_cache_entry_json(epoch="6"), None)
    revocation_store.set_oidc_user_cache_redis_client(attr_fake)
    state, epoch_read, token = revocation_store.oidc_user_cache_read(
        "alice", clock(), settings
    )
    assert state == {"exists": True, "disabled": False}
    assert (epoch_read, token) == (True, "6")


def test_oidc_cache_read_fallback_rejects_entry_when_epoch_changes_between_gets(clock):
    settings = _oidc_cache_settings()
    key = f"{PREFIX}alice"
    epoch_key = "custom:oidc:epoch"

    class _RaceOnEpochReadRedis(FakeOidcRedis):
        def get(self, target_key: str):
            if target_key == epoch_key:
                # 模拟读取 entry 后、读取 epoch 前另一实例完成失效（epoch 递增）
                self.data[epoch_key] = ("2", None)
                return "2"
            return super().get(target_key)

    fake = _RaceOnEpochReadRedis(clock)
    fake.data[key] = (_cache_entry_json(epoch="1", disabled=True), None)
    revocation_store.set_oidc_user_cache_redis_client(fake)
    state, epoch_read, token = revocation_store.oidc_user_cache_read(
        "alice", clock(), settings
    )
    assert state is None
    assert (epoch_read, token) == (True, "2")


class _FakeTransactionalPipeline:
    """模拟 redis-py Pipeline 的 WATCH/MULTI/EXEC 语义（watch 快照变更则中止）。"""

    def __init__(self, client: "_FakeTransactionalRedis", transaction: bool = True):
        self.client = client
        self.transaction = transaction
        self.watching = False
        self.in_multi = False
        self.commands: list[tuple] = []
        self.watched_snapshot: dict[str, object] = {}

    def watch(self, *keys: str):
        for key in keys:
            self.client.watch_calls.append(key)
        self.watched_snapshot = {key: self.client._peek(key) for key in keys}
        self.watching = True

    def get(self, key: str):
        if self.in_multi:
            self.commands.append(("get", key))
            self.client.pipeline_commands.append(("get", key))
            return self
        self.client.pipeline_commands.append(("get", key))
        return self.client.get(key)

    def multi(self):
        self.client.multi_calls += 1
        self.in_multi = True
        return self

    def set(self, key: str, value: str, px: int | None = None):
        self.commands.append(("set", key, value, px))
        self.client.pipeline_commands.append(("set", key, value, px))
        return self

    def execute(self):
        self.client.execute_calls += 1
        callback = self.client.on_execute
        if callable(callback):
            callback(self.client, self)
        if self.client.always_watch_error:
            self._reset_local()
            raise _WatchError("watched key changed")
        if self.watching and any(
            self.client._peek(key) != value
            for key, value in self.watched_snapshot.items()
        ):
            self._reset_local()
            raise _WatchError("watched key changed")
        if self.client.abort_execute_once:
            self.client.abort_execute_once = False
            self._reset_local()
            return None
        results = []
        for command in self.commands:
            if command[0] == "get":
                results.append(self.client.get(command[1]))
            elif command[0] == "set":
                _op, key, value, px = command
                results.append(self.client.set(key, value, px=px))
        self._reset_local()
        return results

    def _reset_local(self):
        self.in_multi = False
        self.commands = []
        self.watching = False
        self.watched_snapshot = {}

    def unwatch(self):
        self.client.unwatch_calls += 1
        self.watching = False
        self.watched_snapshot = {}
        return True

    def reset(self):
        self._reset_local()


class _FakeTransactionalRedis(FakeOidcRedis):
    """支持 GET/SET + 真实 WATCH/MULTI 事务语义、但无 EVAL 的同步客户端替身。"""

    def __init__(self, clock: _Clock):
        super().__init__(clock)
        self.pipeline_calls = 0
        self.watch_calls: list[str] = []
        self.unwatch_calls = 0
        self.multi_calls = 0
        self.execute_calls = 0
        self.pipeline_commands: list[tuple] = []
        self.on_execute = None
        self.always_watch_error = False
        self.abort_execute_once = False
        self.reject_pipeline = False

    def _peek(self, key: str):
        entry = self.data.get(key)
        if entry is None:
            return None
        value, expires_at = entry
        if expires_at is not None and self.clock() >= expires_at:
            self.data.pop(key, None)
            return None
        return value

    def pipeline(self, transaction: bool = True):
        self.pipeline_calls += 1
        if self.reject_pipeline:
            raise NotImplementedError("pipeline unavailable on this client")
        return _FakeTransactionalPipeline(self, transaction=transaction)


class _EvalNotImplementedTransactionalRedis(_FakeTransactionalRedis):
    """支持事务但 EVAL 抛 NotImplementedError 的客户端替身。"""

    def __init__(self, clock: _Clock):
        super().__init__(clock)
        self.eval_calls: list[tuple[str, int, tuple]] = []

    def eval(self, script: str, num_keys: int, *args):
        self.eval_calls.append((script, num_keys, args))
        raise NotImplementedError("EVAL not supported by this client")


def test_oidc_write_cas_transactional_fallback_matches_mismatch_and_invalid(clock):
    settings = _oidc_cache_settings()
    fake = _FakeTransactionalRedis(clock)  # 无 eval，支持 pipeline/watch
    revocation_store.set_oidc_user_cache_redis_client(fake)
    state = {"exists": True, "disabled": False}
    key = f"{PREFIX}alice"
    epoch_key = "custom:oidc:epoch"

    assert not hasattr(fake, "eval")
    assert (
        revocation_store.oidc_user_cache_write(
            "alice", state, clock(), 30.0, settings, expected_epoch=None
        )
        == revocation_store.OIDC_WRITE_STORED
    )
    assert fake.pipeline_calls >= 1
    assert fake.multi_calls >= 1 and fake.execute_calls >= 1
    assert epoch_key in fake.watch_calls
    assert ("set", key, fake.set_calls[-1][1], 30000) in fake.pipeline_commands
    assert fake.set_calls[-1][0] == key and fake.set_calls[-1][2] == 30000
    import json

    assert json.loads(fake.data[key][0])["epoch"] == "__missing__"

    # epoch 已变为 1：WATCH 事务 get 看到不匹配 -> unwatch，不进入 MULTI/SET。
    fake.data[epoch_key] = ("1", None)
    unwatch_before = fake.unwatch_calls
    multi_before = fake.multi_calls
    set_before = len(fake.set_calls)
    assert (
        revocation_store.oidc_user_cache_write(
            "bob", state, clock(), 30.0, settings, expected_epoch=None
        )
        == revocation_store.OIDC_WRITE_EPOCH_MISMATCH
    )
    assert f"{PREFIX}bob" not in fake.data
    assert fake.unwatch_calls == unwatch_before + 1
    assert fake.multi_calls == multi_before
    assert len(fake.set_calls) == set_before

    # 匹配的十进制 epoch 写入；不匹配拒绝。
    assert (
        revocation_store.oidc_user_cache_write(
            "bob", state, clock(), 30.0, settings, expected_epoch="1"
        )
        == revocation_store.OIDC_WRITE_STORED
    )
    assert json.loads(fake.data[f"{PREFIX}bob"][0])["epoch"] == "1"
    assert (
        revocation_store.oidc_user_cache_write(
            "carol", state, clock(), 30.0, settings, expected_epoch="0"
        )
        == revocation_store.OIDC_WRITE_EPOCH_MISMATCH
    )
    assert f"{PREFIX}carol" not in fake.data

    # 损坏 epoch 仅当保持损坏时允许写入。
    fake.data[epoch_key] = ("garbage", None)
    assert (
        revocation_store.oidc_user_cache_write(
            "dave", state, clock(), 30.0, settings, expected_epoch="invalid"
        )
        == revocation_store.OIDC_WRITE_STORED
    )
    assert json.loads(fake.data[f"{PREFIX}dave"][0])["epoch"] == "__invalid__"
    fake.data[epoch_key] = ("1", None)
    assert (
        revocation_store.oidc_user_cache_write(
            "erin", state, clock(), 30.0, settings, expected_epoch="invalid"
        )
        == revocation_store.OIDC_WRITE_EPOCH_MISMATCH
    )
    assert f"{PREFIX}erin" not in fake.data
    assert revocation_store.oidc_user_cache_backend_status(settings)["redis_in_backoff"] is False


def test_oidc_write_cas_transactional_watch_abort_no_overwrite(clock):
    import json

    settings = _oidc_cache_settings()
    fake = _FakeTransactionalRedis(clock)
    revocation_store.set_oidc_user_cache_redis_client(fake)
    epoch_key = "custom:oidc:epoch"
    key = f"{PREFIX}alice"
    fake.data[epoch_key] = ("1", None)
    # 模拟并发实例已经写入新 epoch 的新值：陈旧 CAS 绝不能覆盖。
    newer_payload = _cache_entry_json(epoch="2", disabled=True)
    fake.data[key] = (newer_payload, None)

    def _concurrent_epoch_bump(client, _pipe):
        client.data[epoch_key] = ("2", None)

    fake.on_execute = _concurrent_epoch_bump
    assert (
        revocation_store.oidc_user_cache_write(
            "alice",
            {"exists": True, "disabled": False},
            clock(),
            30.0,
            settings,
            expected_epoch="1",
        )
        == revocation_store.OIDC_WRITE_EPOCH_MISMATCH
    )
    assert fake.set_calls == []
    assert fake.data[key][0] == newer_payload
    assert fake.data[epoch_key][0] == "2"
    assert json.loads(fake.data[key][0])["disabled"] is True
    assert fake.unwatch_calls >= 1
    assert revocation_store.oidc_user_cache_backend_status(settings)["redis_in_backoff"] is False

    # EXEC 返回 None（WATCH 中止/事务未提交）同样视为 epoch_mismatch 且不写入。
    fake.on_execute = None
    fake.abort_execute_once = True
    stale_key = f"{PREFIX}bob"
    assert (
        revocation_store.oidc_user_cache_write(
            "bob", {"exists": True, "disabled": False}, clock(), 30.0, settings, expected_epoch="2"
        )
        == revocation_store.OIDC_WRITE_EPOCH_MISMATCH
    )
    assert stale_key not in fake.data
    assert fake.set_calls == []


def test_oidc_write_cas_eval_notimplemented_prefers_transactional_over_get_set(clock):
    settings = _oidc_cache_settings()
    fake = _EvalNotImplementedTransactionalRedis(clock)
    revocation_store.set_oidc_user_cache_redis_client(fake)
    epoch_key = "custom:oidc:epoch"
    key = f"{PREFIX}alice"
    fake.data[epoch_key] = ("2", None)

    assert (
        revocation_store.oidc_user_cache_write(
            "alice",
            {"exists": True, "disabled": False},
            clock(),
            30.0,
            settings,
            expected_epoch="2",
        )
        == revocation_store.OIDC_WRITE_STORED
    )
    assert len(fake.eval_calls) == 1
    assert fake.pipeline_calls >= 1
    assert epoch_key in fake.watch_calls
    assert any(command[0] == "set" and command[1] == key for command in fake.pipeline_commands)
    assert fake.set_calls[-1][0] == key and fake.set_calls[-1][2] == 30000


def test_oidc_write_cas_pipeline_unavailable_falls_back_get_compare_set(clock):
    settings = _oidc_cache_settings()
    fake = _FakeTransactionalRedis(clock)
    fake.reject_pipeline = True
    revocation_store.set_oidc_user_cache_redis_client(fake)
    epoch_key = "custom:oidc:epoch"
    key = f"{PREFIX}alice"
    fake.data[epoch_key] = ("4", None)

    assert (
        revocation_store.oidc_user_cache_write(
            "alice",
            {"exists": True, "disabled": True},
            clock(),
            30.0,
            settings,
            expected_epoch="4",
        )
        == revocation_store.OIDC_WRITE_STORED
    )
    assert fake.pipeline_calls == 1
    assert fake.pipeline_commands == []
    assert fake.set_calls[-1][0] == key and fake.set_calls[-1][2] == 30000
    assert revocation_store.oidc_user_cache_write(
        "bob", {"exists": True, "disabled": True}, clock(), 30.0, settings, expected_epoch="3"
    ) == revocation_store.OIDC_WRITE_EPOCH_MISMATCH
    assert f"{PREFIX}bob" not in fake.data


def test_oidc_cache_read_transactional_fallback_snapshot_and_validation(clock):
    settings = _oidc_cache_settings()
    fake = _FakeTransactionalRedis(clock)
    revocation_store.set_oidc_user_cache_redis_client(fake)
    key = f"{PREFIX}alice"
    epoch_key = "custom:oidc:epoch"
    fake.data[epoch_key] = ("3", None)
    fake.data[key] = (_cache_entry_json(epoch="3", disabled=True), None)

    state, epoch_read, token = revocation_store.oidc_user_cache_read(
        "alice", clock(), settings
    )
    assert state == {"exists": True, "disabled": True}
    assert (epoch_read, token) == (True, "3")
    assert fake.pipeline_calls >= 1
    assert key in fake.watch_calls and epoch_key in fake.watch_calls
    assert ("get", key) in fake.pipeline_commands
    assert ("get", epoch_key) in fake.pipeline_commands

    # epoch 已递增 -> 失配按 miss 并返回当前 token。
    fake.data[epoch_key] = ("4", None)
    state, epoch_read, token = revocation_store.oidc_user_cache_read(
        "alice", clock(), settings
    )
    assert state is None and (epoch_read, token) == (True, "4")

    # 旧版条目缺少 epoch 在 epoch 模式下不可信 -> miss。
    fake.data[key] = (_cache_entry_json(include_epoch=False), None)
    state, epoch_read, token = revocation_store.oidc_user_cache_read(
        "alice", clock(), settings
    )
    assert state is None and (epoch_read, token) == (True, "4")

    # 损坏 JSON / 非法 epoch 字段 -> miss。
    for corrupt in ("not-json", _cache_entry_json(epoch=123), _cache_entry_json(epoch="garbage")):
        fake.data[key] = (corrupt, None)
        state, epoch_read, token = revocation_store.oidc_user_cache_read(
            "alice", clock(), settings
        )
        assert state is None and (epoch_read, token) == (True, "4")

    # epoch 缺失 + 条目 epoch "__missing__" 匹配。
    fake.data.pop(epoch_key, None)
    fake.data[key] = (_cache_entry_json(epoch="__missing__"), None)
    state, epoch_read, token = revocation_store.oidc_user_cache_read(
        "alice", clock(), settings
    )
    assert state == {"exists": True, "disabled": False}
    assert (epoch_read, token) == (True, None)


def test_oidc_cache_read_transactional_watch_abort_retries_then_safe_miss(clock):
    settings = _oidc_cache_settings()
    fake = _FakeTransactionalRedis(clock)
    revocation_store.set_oidc_user_cache_redis_client(fake)
    key = f"{PREFIX}alice"
    epoch_key = "custom:oidc:epoch"
    fake.data[epoch_key] = ("1", None)
    fake.data[key] = (_cache_entry_json(epoch="1", disabled=True), None)

    # 持续 WATCH 冲突：有限重试后安全按 miss 处理，不返回不一致快照、不进入 backoff。
    fake.always_watch_error = True
    state, epoch_read, token = revocation_store.oidc_user_cache_read(
        "alice", clock(), settings
    )
    assert (state, epoch_read, token) == (None, False, None)
    assert fake.execute_calls == revocation_store._OIDC_TRANSACTIONAL_READ_ATTEMPTS
    assert revocation_store.oidc_user_cache_backend_status(settings)["redis_in_backoff"] is False

    # EXEC 返回 None（WATCH 中止）-> 重试成功读取一致快照。
    fake.always_watch_error = False
    fake.abort_execute_once = True
    fake.execute_calls = 0
    state, epoch_read, token = revocation_store.oidc_user_cache_read(
        "alice", clock(), settings
    )
    assert state == {"exists": True, "disabled": True}
    assert (epoch_read, token) == (True, "1")
    assert fake.execute_calls == 2

    # 首次事务执行前 epoch 变化导致 WatchError -> 重试读到新 epoch 并拒绝旧条目。
    fake2 = _FakeTransactionalRedis(clock)
    revocation_store.set_oidc_user_cache_redis_client(fake2)
    fake2.data[epoch_key] = ("1", None)
    fake2.data[key] = (_cache_entry_json(epoch="1", disabled=True), None)

    def _concurrent_bump(client, _pipe):
        client.on_execute = None
        client.data[epoch_key] = ("2", None)

    fake2.on_execute = _concurrent_bump
    state, epoch_read, token = revocation_store.oidc_user_cache_read(
        "alice", clock(), settings
    )
    assert state is None
    assert (epoch_read, token) == (True, "2")
    assert fake2.execute_calls == 2


def test_oidc_cache_read_pipeline_notimplemented_falls_back_get_get(clock):
    settings = _oidc_cache_settings()
    fake = _FakeTransactionalRedis(clock)
    fake.reject_pipeline = True
    revocation_store.set_oidc_user_cache_redis_client(fake)
    key = f"{PREFIX}alice"
    epoch_key = "custom:oidc:epoch"
    fake.data[epoch_key] = ("5", None)
    fake.data[key] = (_cache_entry_json(epoch="5", disabled=True), None)

    state, epoch_read, token = revocation_store.oidc_user_cache_read(
        "alice", clock(), settings
    )
    assert state == {"exists": True, "disabled": True}
    assert (epoch_read, token) == (True, "5")
    assert fake.pipeline_commands == []
    assert key in fake.get_calls and epoch_key in fake.get_calls


_REDISS_ACL_URL = (
    "rediss://appuser:Example%40Pass@redis.example:6380/14"
    "?ssl_ca_certs=%2Fetc%2Fssl%2Fredis-ca.pem&ssl_cert_reqs=required"
    "&ssl_certfile=%2Fetc%2Fssl%2Fclient.crt&ssl_keyfile=%2Fetc%2Fssl%2Fclient.key"
)


def test_redis_client_rediss_url_passes_acl_and_tls_query_options_without_network():
    from redis.connection import SSLConnection

    settings = _settings(revocation_redis_url=_REDISS_ACL_URL, revocation_redis_timeout=0.25)
    revocation_store.reset_state()
    client = None
    try:
        client = revocation_store._get_redis_client(settings)
        assert client.connection_pool.connection_class is SSLConnection
        kwargs = client.connection_pool.connection_kwargs
        assert kwargs["username"] == "appuser"
        assert kwargs["password"] == "Example@Pass"
        assert kwargs["host"] == "redis.example" and kwargs["port"] == 6380
        assert kwargs["db"] == 14
        assert kwargs["ssl_ca_certs"] == "/etc/ssl/redis-ca.pem"
        assert kwargs["ssl_cert_reqs"] == "required"
        assert kwargs["ssl_certfile"] == "/etc/ssl/client.crt"
        assert kwargs["ssl_keyfile"] == "/etc/ssl/client.key"
        assert kwargs["socket_connect_timeout"] == 0.25
        assert kwargs["socket_timeout"] == 0.25
        assert kwargs["decode_responses"] is True
        status = repr(revocation_store.revocation_backend_status(settings))
        assert "Example@Pass" not in status and "Example%40Pass" not in status
        assert "redis.example" not in status and "redis-ca.pem" not in status
    finally:
        if client is not None:
            client.close()
        revocation_store.reset_state()


def test_oidc_redis_and_pubsub_clients_rediss_url_and_status_redaction():
    from redis.connection import SSLConnection

    settings = _oidc_cache_settings(oidc_user_cache_redis_url=_REDISS_ACL_URL)
    revocation_store.reset_oidc_user_cache_state()
    request_client = None
    pubsub_client = None
    try:
        request_client = revocation_store._get_oidc_redis_client(settings)
        assert request_client.connection_pool.connection_class is SSLConnection
        request_kwargs = request_client.connection_pool.connection_kwargs
        assert request_kwargs["username"] == "appuser"
        assert request_kwargs["password"] == "Example@Pass"
        assert request_kwargs["ssl_ca_certs"] == "/etc/ssl/redis-ca.pem"
        assert request_kwargs["ssl_cert_reqs"] == "required"
        assert request_kwargs["db"] == 14

        pubsub_client = revocation_store.get_oidc_user_cache_pubsub_client(settings)
        assert pubsub_client is not request_client
        assert pubsub_client.connection_pool.connection_class is SSLConnection
        pubsub_kwargs = pubsub_client.connection_pool.connection_kwargs
        assert pubsub_kwargs["ssl_ca_certs"] == "/etc/ssl/redis-ca.pem"
        assert pubsub_kwargs["socket_timeout"] is None
        status = repr(revocation_store.oidc_user_cache_backend_status(settings))
        assert "Example@Pass" not in status and "Example%40Pass" not in status
        assert "redis.example" not in status and "redis-ca.pem" not in status
    finally:
        for client in (request_client, pubsub_client):
            if client is not None:
                client.close()
        revocation_store.reset_oidc_user_cache_state()


def _load_verify_redis_script():
    import importlib.util
    from pathlib import Path

    path = (
        Path(__file__).resolve().parents[2] / "scripts" / "ci" / "verify_redis_oidc_cache.py"
    )
    spec = importlib.util.spec_from_file_location("_verify_redis_oidc_cache", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_verify_script_redacts_credentials_tls_paths_and_malformed_url(monkeypatch, capsys):
    module = _load_verify_redis_script()
    url = (
        "rediss://appuser:Example%40Secret@127.0.0.1:6380/14"
        "?ssl_ca_certs=%2Ftmp%2Fca.pem&ssl_cert_reqs=required"
    )
    raw_error = (
        f"auth failed for {url} password=Example@Secret repeated=Example%40Secret "
        "ssl_ca_certs=/tmp/ca.pem ssl_cert_reqs=required"
    )
    redacted = module._redact(raw_error, url)
    assert "appuser" not in redacted
    assert "Example@Secret" not in redacted
    assert "Example%40Secret" not in redacted
    assert "/tmp/ca.pem" not in redacted and "%2Ftmp%2Fca.pem" not in redacted
    assert "ssl_cert_reqs=required" in redacted

    monkeypatch.setenv("IPPBX_TEST_REDIS_URL", "redis://appuser:Example%40Secret@127.0.0.1:bad/14")
    rc = module.main([])
    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert rc == 3
    assert "Traceback" not in output
    summary = json.loads(captured.out.strip())
    assert summary["status"] == "invalid"
    assert "appuser" not in output and "Example@Secret" not in output
    assert "redis://" not in output
