"""R-08 residual: OIDC local user cache cross-instance pub/sub invalidation tests.

全程使用内存 Fake Redis/PubSub，不发起任何网络请求。
"""

from __future__ import annotations

import json
import queue
import threading
import time
from types import SimpleNamespace

import pytest

from app.security import oidc, revocation_store

pytestmark = pytest.mark.unit

PREFIX = "ippbx:oidc:user:"
CHANNEL = "ippbx:oidc:user:invalidate"
EPOCH_KEY = "ippbx:oidc:user:epoch"


class _Clock:
    def __init__(self, value: float = 1000.0):
        self.value = value

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


class _FakePubSub:
    def __init__(self, client: "_FakePubSubRedis"):
        self.client = client
        self.channels: list[str] = []
        self.closed = False
        self.subscribed = threading.Event()
        self._messages: queue.Queue[dict] = queue.Queue()

    def subscribe(self, channel: str) -> None:
        if self.closed:
            raise ConnectionError("pubsub closed")
        self.channels.append(channel)
        self.subscribed.set()

    def get_message(self, timeout: float | None = None):
        wait = 0.05 if timeout is None else min(float(timeout), 0.05)
        try:
            return self._messages.get(timeout=wait)
        except queue.Empty:
            return None

    def push(self, message: dict) -> None:
        self._messages.put(message)

    def close(self) -> None:
        self.closed = True


class _FakePubSubRedis:
    """支持 set/get/delete/incr/publish/pubsub 的同步 Redis 替身。"""

    def __init__(self, clock: _Clock, *, fail_pubsub_times: int = 0):
        self.clock = clock
        self.data: dict[str, tuple[str, float | None]] = {}
        self.set_calls: list[tuple[str, str, int | None]] = []
        self.incr_calls: list[str] = []
        self.publish_calls: list[tuple[str, str]] = []
        self.pubsubs: list[_FakePubSub] = []
        self.fail_pubsub_times = fail_pubsub_times
        self.pubsub_calls = 0

    def set(self, key: str, value: str, px: int | None = None):
        expires_at = None if px is None else self.clock() + px / 1000.0
        self.data[key] = (value, expires_at)
        self.set_calls.append((key, value, px))
        return True

    def get(self, key: str):
        entry = self.data.get(key)
        if entry is None:
            return None
        value, expires_at = entry
        if expires_at is not None and self.clock() >= expires_at:
            self.data.pop(key, None)
            return None
        return value

    def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            if self.data.pop(key, None) is not None:
                removed += 1
        return removed

    def incr(self, key: str) -> int:
        self.incr_calls.append(key)
        entry = self.data.get(key)
        try:
            current = 0 if entry is None else int(str(entry[0]).strip())
        except ValueError:
            raise ValueError("value is not an integer or out of range") from None
        self.data[key] = (str(current + 1), None)
        return current + 1

    def pubsub(self, ignore_subscribe_messages: bool = False):
        self.pubsub_calls += 1
        if self.fail_pubsub_times > 0:
            self.fail_pubsub_times -= 1
            raise ConnectionError("redis pubsub unavailable")
        ps = _FakePubSub(self)
        self.pubsubs.append(ps)
        return ps

    def publish(self, channel: str, payload: str) -> int:
        self.publish_calls.append((channel, payload))
        delivered = 0
        for ps in list(self.pubsubs):
            if not ps.closed and channel in ps.channels:
                ps.push({"type": "message", "channel": channel, "data": payload})
                delivered += 1
        return delivered


class _FakeCasPubSubRedis(_FakePubSubRedis):
    """在 pub/sub fake 基础上支持 EVAL 的 epoch CAS 写入与原子读脚本替身。"""

    def __init__(self, clock: _Clock, *, fail_pubsub_times: int = 0):
        super().__init__(clock, fail_pubsub_times=fail_pubsub_times)
        self.eval_calls: list[tuple[str, int, tuple]] = []
        self.cas_eval_calls: list[tuple[str, int, tuple]] = []
        self.read_eval_calls: list[tuple[str, int, tuple]] = []
        self.on_read_eval = None

    def eval(self, script: str, num_keys: int, *args):
        self.eval_calls.append((script, num_keys, args))
        if num_keys != 2:
            raise ValueError("num_keys must be 2")
        if "redis.call('SET'" in script:
            self.cas_eval_calls.append((script, num_keys, args))
            epoch_key, entry_key = args[0], args[1]
            expected, payload, ttl_ms = args[2], args[3], int(args[4])
            cur = self.get(epoch_key)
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
        if callable(self.on_read_eval):
            self.on_read_eval(self)
        entry_key, epoch_key = args[0], args[1]
        entry = self.get(entry_key)
        if entry is None:
            return None
        epoch = self.get(epoch_key)
        return [entry, epoch if epoch is not None else 0]


def _settings(**overrides):
    base = {
        "auth_enabled": True,
        "oidc_enabled": True,
        "oidc_require_local_user": False,
        "oidc_user_cache_ttl_seconds": 30.0,
        "oidc_user_cache_backend": "auto",
        "oidc_user_cache_redis_url": "",
        "oidc_user_cache_key_prefix": PREFIX,
        "oidc_user_cache_invalidation": "both",
        "oidc_user_cache_channel": CHANNEL,
        "oidc_user_cache_epoch_key": EPOCH_KEY,
        "revocation_redis_url": "",
        "redis_url": "",
    }
    base.update(overrides)
    return SimpleNamespace(**base)


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(oidc, "_monotonic", clock)
    monkeypatch.setattr(revocation_store, "_monotonic", clock)
    oidc.reset_oidc_user_cache_backend_state()
    oidc.clear_oidc_user_cache()
    yield clock
    oidc.reset_oidc_user_cache_backend_state()
    oidc.clear_oidc_user_cache()


def _wait_until(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return bool(predicate())


def _claims(subject: str = "alice") -> dict:
    return {"sub": subject, oidc.AUTH_METHOD_CLAIM: oidc.AUTH_METHOD_OIDC}


def _entry_json(
    *,
    exists: bool = True,
    disabled: bool = False,
    expires_at: float = 1e9,
    epoch: object = "__missing__",
    include_epoch: bool = True,
) -> str:
    payload: dict[str, object] = {
        "version": 1,
        "exists": exists,
        "disabled": disabled,
        "expires_at": expires_at,
    }
    if include_epoch:
        payload["epoch"] = epoch
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def test_start_invalidator_skips_when_oidc_disabled_or_redis_not_configured():
    disabled = _settings(oidc_enabled=False)
    assert oidc.start_oidc_cache_invalidator(disabled) is False
    assert oidc.oidc_cache_invalidator_status(disabled)["running"] is False

    no_redis = _settings()
    assert oidc.start_oidc_cache_invalidator(no_redis) is False
    assert oidc.oidc_cache_invalidator_status(no_redis)["running"] is False


def test_start_invalidator_is_idempotent_and_stop_is_safe(monkeypatch):
    settings = _settings(oidc_user_cache_invalidation="pubsub", oidc_user_cache_channel="custom:chan")
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    fake = _FakePubSubRedis(_Clock())
    oidc.set_oidc_user_cache_redis_client(fake)

    assert oidc.start_oidc_cache_invalidator(settings) is True
    first_thread = oidc._invalidator_thread
    assert oidc.start_oidc_cache_invalidator() is True
    assert oidc._invalidator_thread is first_thread
    assert _wait_until(lambda: bool(fake.pubsubs) and fake.pubsubs[0].subscribed.is_set())
    assert fake.pubsubs[0].channels == ["custom:chan"]
    status = oidc.oidc_cache_invalidator_status(settings)
    assert status["running"] is True
    assert status["mode"] == "pubsub"
    assert status["channel"] == "custom:chan"

    assert oidc.stop_oidc_cache_invalidator() is True
    assert oidc.stop_oidc_cache_invalidator() is True
    assert oidc.oidc_cache_invalidator_status(settings)["running"] is False


async def test_pubsub_invalidation_clears_local_cache_and_forces_db_relookup(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(oidc, "_monotonic", clock)
    settings = _settings(
        oidc_user_cache_invalidation="both",
        oidc_user_cache_channel="custom:chan",
    )
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    fake = _FakePubSubRedis(clock)
    oidc.set_oidc_user_cache_redis_client(fake)

    assert oidc.start_oidc_cache_invalidator(settings) is True
    assert _wait_until(lambda: bool(fake.pubsubs) and fake.pubsubs[0].subscribed.is_set())
    pubsub = fake.pubsubs[0]

    db_state = {"exists": True, "disabled": False}
    calls = []

    async def lookup(subject):
        calls.append(subject)
        return dict(db_state)

    claims = _claims("alice")
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    assert calls == ["alice"]
    # 无失效时本地命中不查 DB
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    assert calls == ["alice"]

    # 模拟另一实例直接通过共享层失效：不清本进程内存，仅删除/递增/发布
    db_state["disabled"] = True
    deleted = revocation_store.oidc_user_cache_invalidate([" alice "], settings)
    assert deleted == 1
    assert fake.publish_calls[-1][0] == "custom:chan"
    assert json.loads(fake.publish_calls[-1][1]) == {"version": 1, "subjects": ["alice"]}
    assert _wait_until(lambda: "alice" not in oidc._user_state_cache)

    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is False
    assert calls == ["alice", "alice"]
    assert pubsub.closed is False


async def test_pubsub_malformed_event_clears_all_local_cache_safely(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(oidc, "_monotonic", clock)
    settings = _settings(oidc_user_cache_invalidation="pubsub")
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    fake = _FakePubSubRedis(clock)
    oidc.set_oidc_user_cache_redis_client(fake)
    assert oidc.start_oidc_cache_invalidator(settings) is True
    assert _wait_until(lambda: bool(fake.pubsubs) and fake.pubsubs[0].subscribed.is_set())
    pubsub = fake.pubsubs[0]

    async def lookup(subject):
        return {"exists": True, "disabled": False}

    claims = _claims("alice")
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    assert "alice" in oidc._user_state_cache
    # 管线程仍存活后推送非 JSON 负载：安全清空本地缓存，不抛异常
    pubsub.push({"type": "message", "channel": CHANNEL, "data": "not-json"})
    assert _wait_until(lambda: "alice" not in oidc._user_state_cache)


def test_invalidator_reconnects_with_backoff_after_pubsub_failure(monkeypatch):
    settings = _settings(oidc_user_cache_invalidation="pubsub")
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    fake = _FakePubSubRedis(_Clock(), fail_pubsub_times=1)
    oidc.set_oidc_user_cache_redis_client(fake)

    assert oidc.start_oidc_cache_invalidator(settings) is True
    assert _wait_until(
        lambda: bool(fake.pubsubs)
        and fake.pubsubs[0].subscribed.is_set()
        and oidc.oidc_cache_invalidator_status(settings)["running"],
        timeout=4.0,
    )
    assert fake.pubsub_calls >= 2
    assert fake.pubsubs[0].channels == [CHANNEL]
    assert oidc.stop_oidc_cache_invalidator() is True


# ---------------------------------------------------------------------------
# R-08 residual: epoch/version-guarded CAS 写入（Lua EVAL + 无 eval 安全回退）
# ---------------------------------------------------------------------------


async def test_oidc_db_read_race_with_invalidation_rejected_by_cas(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(oidc, "_monotonic", clock)
    settings = _settings(oidc_user_cache_invalidation="epoch")
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    fake = _FakeCasPubSubRedis(clock)
    oidc.set_oidc_user_cache_redis_client(fake)
    epoch_key = oidc.oidc_user_cache_epoch_key(settings)
    key = oidc.oidc_user_cache_redis_key("alice", settings)
    fake.data[epoch_key] = ("1", None)
    db_state = {"exists": True, "disabled": False}
    calls: list[str] = []

    async def lookup(subject):
        calls.append(subject)
        stale = dict(db_state)
        if len(calls) == 1:
            # A 正在读 DB（读到旧 active 快照）时，B 禁用用户并完成失效
            db_state["disabled"] = True
            revocation_store.oidc_user_cache_invalidate([subject], settings)
        return stale

    claims = _claims("alice")
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    # B 失效后 epoch 已变为 2；A 用旧 token "1" 的 CAS 写入被拒绝
    assert fake.data[epoch_key][0] == "2"
    assert key not in fake.data
    assert "alice" not in oidc._user_state_cache
    assert len(fake.cas_eval_calls) == 1
    assert fake.cas_eval_calls[0][2][2] == "1"
    assert len(fake.read_eval_calls) == 1

    # 下一次请求不再命中任何陈旧缓存，回源 DB 得到 disabled=True 并缓存新值
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is False
    assert calls == ["alice", "alice"]
    assert json.loads(fake.data[key][0])["disabled"] is True
    assert fake.cas_eval_calls[-1][2][2] == "2"


async def test_oidc_cas_rejection_does_not_overwrite_newer_shared_value(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(oidc, "_monotonic", clock)
    settings = _settings(oidc_user_cache_invalidation="both")
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    fake = _FakeCasPubSubRedis(clock)
    oidc.set_oidc_user_cache_redis_client(fake)
    epoch_key = oidc.oidc_user_cache_epoch_key(settings)
    key = oidc.oidc_user_cache_redis_key("alice", settings)
    fake.data[epoch_key] = ("1", None)
    db_state = {"exists": True, "disabled": False}
    calls: list[str] = []

    async def lookup(subject):
        calls.append(subject)
        stale = dict(db_state)
        if len(calls) == 1:
            db_state["disabled"] = True
            revocation_store.oidc_user_cache_invalidate([subject], settings)
            # B 已按新 epoch "2" 写入新状态 disabled=True
            assert (
                revocation_store.oidc_user_cache_write(
                    subject, db_state, clock(), 30.0, settings, expected_epoch="2"
                )
                == revocation_store.OIDC_WRITE_STORED
            )
        return stale

    claims = _claims("alice")
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    # A 的陈旧写入被 CAS 拒绝，共享 key 仍保留 B 写入的新值 disabled=True
    assert json.loads(fake.data[key][0])["disabled"] is True
    assert "alice" not in oidc._user_state_cache
    assert [call[2][2] for call in fake.cas_eval_calls] == ["2", "1"]
    # 后续请求直接命中共享新值（无需再次查 DB）
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is False
    assert calls == ["alice"]


async def test_oidc_check_user_cache_uses_guarded_eval_write_with_ttl(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(oidc, "_monotonic", clock)
    settings = _settings(oidc_user_cache_invalidation="both")
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    fake = _FakeCasPubSubRedis(clock)
    oidc.set_oidc_user_cache_redis_client(fake)
    epoch_key = oidc.oidc_user_cache_epoch_key(settings)
    key = oidc.oidc_user_cache_redis_key("alice", settings)
    fake.data[epoch_key] = ("7", None)
    calls: list[str] = []

    async def lookup(subject):
        calls.append(subject)
        return {"exists": True, "disabled": False}

    claims = _claims("alice")
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    assert calls == ["alice"]
    assert len(fake.cas_eval_calls) == 1
    assert len(fake.read_eval_calls) == 1
    _, num_keys, args = fake.cas_eval_calls[0]
    assert num_keys == 2
    assert args[0:3] == (epoch_key, key, "7")
    assert fake.set_calls and fake.set_calls[-1][0] == key
    assert fake.set_calls[-1][2] == 30000
    payload = json.loads(fake.set_calls[-1][1])
    assert payload["version"] == 1
    assert payload["exists"] is True and payload["disabled"] is False
    assert payload["expires_at"] == clock() + 30.0
    assert payload["epoch"] == "7"

    # 本地缓存命中（epoch 仍为 7）：不再查 DB / 不再 EVAL
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    assert calls == ["alice"]
    assert len(fake.cas_eval_calls) == 1
    assert len(fake.read_eval_calls) == 1


# ---------------------------------------------------------------------------
# R-08 residual: 共享缓存原子读 + 条目 epoch 校验（关闭单请求陈旧读窗口）
# ---------------------------------------------------------------------------


async def test_oidc_shared_cache_atomic_read_matched_epoch_skips_db(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(oidc, "_monotonic", clock)
    settings = _settings(oidc_user_cache_invalidation="epoch")
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    fake = _FakeCasPubSubRedis(clock)
    oidc.set_oidc_user_cache_redis_client(fake)
    epoch_key = oidc.oidc_user_cache_epoch_key(settings)
    key = oidc.oidc_user_cache_redis_key("alice", settings)
    fake.data[epoch_key] = ("4", None)
    fake.data[key] = (_entry_json(epoch="4", disabled=True), None)
    calls: list[str] = []

    async def lookup(subject):
        calls.append(subject)
        return {"exists": True, "disabled": False}

    claims = _claims("alice")
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is False
    assert calls == []
    assert fake.cas_eval_calls == []
    assert len(fake.read_eval_calls) == 1
    script, num_keys, args = fake.read_eval_calls[0]
    assert num_keys == 2 and args == (key, epoch_key)
    assert "redis.call('GET', KEYS[1])" in script
    assert "redis.call('SET'" not in script


async def test_oidc_shared_cache_atomic_read_epoch_mismatch_refreshes_from_db(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(oidc, "_monotonic", clock)
    settings = _settings(oidc_user_cache_invalidation="epoch")
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    fake = _FakeCasPubSubRedis(clock)
    oidc.set_oidc_user_cache_redis_client(fake)
    epoch_key = oidc.oidc_user_cache_epoch_key(settings)
    key = oidc.oidc_user_cache_redis_key("alice", settings)
    fake.data[epoch_key] = ("5", None)
    # 陈旧条目：epoch 4、disabled=True；当前 epoch 已到 5，DB 已恢复 active
    fake.data[key] = (_entry_json(epoch="4", disabled=True), None)
    calls: list[str] = []

    async def lookup(subject):
        calls.append(subject)
        return {"exists": True, "disabled": False}

    claims = _claims("alice")
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    assert calls == ["alice"]
    assert len(fake.read_eval_calls) == 1
    assert fake.cas_eval_calls and fake.cas_eval_calls[-1][2][2] == "5"
    stored = json.loads(fake.data[key][0])
    assert stored["exists"] is True and stored["disabled"] is False
    assert stored["epoch"] == "5"


async def test_oidc_shared_cache_legacy_entry_without_epoch_is_miss_in_epoch_mode(
    monkeypatch, caplog
):
    clock = _Clock()
    monkeypatch.setattr(oidc, "_monotonic", clock)
    settings = _settings(oidc_user_cache_invalidation="epoch")
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    fake = _FakeCasPubSubRedis(clock)
    oidc.set_oidc_user_cache_redis_client(fake)
    epoch_key = oidc.oidc_user_cache_epoch_key(settings)
    key = oidc.oidc_user_cache_redis_key("alice", settings)
    fake.data[epoch_key] = ("1", None)
    legacy = _entry_json(disabled=True, include_epoch=False)
    fake.data[key] = (legacy, None)
    calls: list[str] = []
    caplog.set_level("WARNING", logger=revocation_store.__name__)

    async def lookup(subject):
        calls.append(subject)
        return {"exists": True, "disabled": False}

    claims = _claims("alice")
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    assert calls == ["alice"]
    stored = json.loads(fake.data[key][0])
    assert stored["disabled"] is False and stored["epoch"] == "1"
    warnings = [r for r in caplog.records if "OIDC user cache entry ignored" in r.getMessage()]
    assert len(warnings) == 1
    assert legacy not in warnings[0].getMessage()


async def test_oidc_shared_cache_legacy_entry_without_epoch_accepted_in_pubsub_mode(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(oidc, "_monotonic", clock)
    settings = _settings(oidc_user_cache_invalidation="pubsub")
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    fake = _FakePubSubRedis(clock)  # 无 eval 的旧 fake，fallback GET
    oidc.set_oidc_user_cache_redis_client(fake)
    key = oidc.oidc_user_cache_redis_key("alice", settings)
    fake.data[key] = (_entry_json(disabled=True, include_epoch=False), None)

    async def lookup(subject):
        raise AssertionError("legacy entry should be accepted in pubsub-only mode")

    claims = _claims("alice")
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is False


@pytest.mark.parametrize(
    "bad_entry",
    [
        "not-json",
        _entry_json(epoch=123),
        _entry_json(epoch="garbage"),
    ],
)
async def test_oidc_shared_cache_corrupt_entry_or_epoch_is_miss_and_refreshes(
    monkeypatch, bad_entry, caplog
):
    clock = _Clock()
    monkeypatch.setattr(oidc, "_monotonic", clock)
    settings = _settings(oidc_user_cache_invalidation="epoch")
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    fake = _FakeCasPubSubRedis(clock)
    oidc.set_oidc_user_cache_redis_client(fake)
    epoch_key = oidc.oidc_user_cache_epoch_key(settings)
    key = oidc.oidc_user_cache_redis_key("alice", settings)
    fake.data[epoch_key] = ("1", None)
    fake.data[key] = (bad_entry, None)
    calls: list[str] = []
    caplog.set_level("WARNING", logger=revocation_store.__name__)

    async def lookup(subject):
        calls.append(subject)
        return {"exists": True, "disabled": False}

    claims = _claims("alice")
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    assert calls == ["alice"]
    stored = json.loads(fake.data[key][0])
    assert stored["version"] == 1 and stored["exists"] is True and stored["disabled"] is False
    assert stored["epoch"] == "1"
    warnings = [r for r in caplog.records if "OIDC user cache entry ignored" in r.getMessage()]
    assert len(warnings) == 1
    assert bad_entry not in warnings[0].getMessage()


async def test_oidc_shared_cache_corrupt_current_epoch_handled_without_stale_reuse(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(oidc, "_monotonic", clock)
    settings = _settings(oidc_user_cache_invalidation="epoch")
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    fake = _FakeCasPubSubRedis(clock)
    oidc.set_oidc_user_cache_redis_client(fake)
    epoch_key = oidc.oidc_user_cache_epoch_key(settings)
    key = oidc.oidc_user_cache_redis_key("alice", settings)
    fake.data[epoch_key] = ("garbage", None)
    fake.data[key] = (_entry_json(epoch="1", disabled=True), None)
    calls: list[str] = []

    async def lookup(subject):
        calls.append(subject)
        return {"exists": True, "disabled": False}

    claims = _claims("alice")
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    assert calls == ["alice"]
    stored = json.loads(fake.data[key][0])
    assert stored["disabled"] is False and stored["epoch"] == "__invalid__"
    # 后续请求命中同 epoch("invalid") 的共享条目，不再查 DB
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    assert calls == ["alice"]


async def test_oidc_shared_cache_fallback_get_compare_rejects_stale_entry(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(oidc, "_monotonic", clock)
    settings = _settings(oidc_user_cache_invalidation="epoch")
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    fake = _FakePubSubRedis(clock)  # 无 eval -> GET entry + GET epoch 回退比较
    oidc.set_oidc_user_cache_redis_client(fake)
    epoch_key = oidc.oidc_user_cache_epoch_key(settings)
    key = oidc.oidc_user_cache_redis_key("alice", settings)
    fake.data[epoch_key] = ("6", None)
    fake.data[key] = (_entry_json(epoch="6", disabled=True), None)
    calls: list[str] = []

    async def lookup(subject):
        calls.append(subject)
        return {"exists": True, "disabled": False}

    claims = _claims("alice")
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is False
    assert calls == []

    # 模拟失效已递增 epoch 但旧共享 key 删除滞后：回退比较必须拒绝陈旧条目
    oidc.clear_oidc_user_cache()
    fake.data[epoch_key] = ("7", None)
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    assert calls == ["alice"]
    stored = json.loads(fake.data[key][0])
    assert stored["disabled"] is False and stored["epoch"] == "7"


async def test_oidc_shared_cache_fallback_concurrent_epoch_change_between_gets(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(oidc, "_monotonic", clock)
    settings = _settings(oidc_user_cache_invalidation="epoch")
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    epoch_key = oidc.oidc_user_cache_epoch_key(settings)
    key = oidc.oidc_user_cache_redis_key("alice", settings)

    class _MutatingFallbackRedis(_FakePubSubRedis):
        def __init__(self, clock):
            super().__init__(clock)
            self.epoch_gets = 0

        def get(self, target_key: str):
            if target_key == epoch_key:
                self.epoch_gets += 1
                # 第 2 次读取 epoch 发生在 GET entry 之后：模拟并发失效已递增 epoch
                if self.epoch_gets == 2:
                    self.data[epoch_key] = ("2", None)
                    return "2"
            return super().get(target_key)

    fake = _MutatingFallbackRedis(clock)
    fake.data[epoch_key] = ("1", None)
    fake.data[key] = (_entry_json(epoch="1", disabled=True), None)
    oidc.set_oidc_user_cache_redis_client(fake)
    calls: list[str] = []

    async def lookup(subject):
        calls.append(subject)
        return {"exists": True, "disabled": False}

    claims = _claims("alice")
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    assert calls == ["alice"]
    stored = json.loads(fake.data[key][0])
    assert stored["disabled"] is False and stored["epoch"] == "2"


async def test_oidc_shared_cache_atomic_read_concurrent_epoch_bump_no_stale_reuse(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(oidc, "_monotonic", clock)
    settings = _settings(oidc_user_cache_invalidation="epoch")
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    fake = _FakeCasPubSubRedis(clock)
    oidc.set_oidc_user_cache_redis_client(fake)
    epoch_key = oidc.oidc_user_cache_epoch_key(settings)
    key = oidc.oidc_user_cache_redis_key("alice", settings)
    fake.data[epoch_key] = ("1", None)
    fake.data[key] = (_entry_json(epoch="1", disabled=True), None)

    def _concurrent_invalidation(_fake):
        # 模拟原子读执行前另一实例已完成失效（epoch=2；极端情况下旧 key 尚未删除）
        _fake.data[epoch_key] = ("2", None)
        _fake.on_read_eval = None

    fake.on_read_eval = _concurrent_invalidation
    calls: list[str] = []

    async def lookup(subject):
        calls.append(subject)
        return {"exists": True, "disabled": False}

    claims = _claims("alice")
    assert await oidc.check_oidc_user_active(claims, settings=settings, lookup_user=lookup) is True
    assert calls == ["alice"]
    assert fake.cas_eval_calls and fake.cas_eval_calls[-1][2][2] == "2"
    stored = json.loads(fake.data[key][0])
    assert stored["disabled"] is False and stored["epoch"] == "2"


# ---------------------------------------------------------------------------
# R-08 residual: 订阅者生命周期受 invalidation mode/backend 约束
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "mode,should_start",
    [("epoch", False), ("pubsub", True), ("both", True)],
)
def test_invalidator_start_respects_invalidation_mode(monkeypatch, mode, should_start):
    settings = _settings(oidc_user_cache_invalidation=mode)
    monkeypatch.setattr(oidc, "_get_settings", lambda: settings)
    fake = _FakePubSubRedis(_Clock())
    oidc.set_oidc_user_cache_redis_client(fake)

    assert oidc.start_oidc_cache_invalidator(settings) is should_start
    if should_start:
        assert _wait_until(lambda: bool(fake.pubsubs) and fake.pubsubs[0].subscribed.is_set())
        assert fake.pubsubs[0].channels == [CHANNEL]
        assert oidc.oidc_cache_invalidator_status(settings)["running"] is True
        assert oidc.stop_oidc_cache_invalidator() is True
        assert oidc.oidc_cache_invalidator_status(settings)["running"] is False
    else:
        assert oidc._invalidator_thread is None
        assert oidc.oidc_cache_invalidator_status(settings)["running"] is False
        assert fake.pubsub_calls == 0


@pytest.mark.parametrize("mode", ["pubsub", "both"])
def test_invalidator_skips_memory_backend_even_with_injected_client(monkeypatch, mode):
    settings = _settings(
        oidc_user_cache_backend="memory",
        oidc_user_cache_invalidation=mode,
    )
    fake = _FakePubSubRedis(_Clock())
    oidc.set_oidc_user_cache_redis_client(fake)

    assert oidc.start_oidc_cache_invalidator(settings) is False
    assert oidc._invalidator_thread is None
    assert fake.pubsub_calls == 0


@pytest.mark.parametrize("mode", ["epoch", "pubsub", "both"])
def test_oidc_invalidation_mode_env_parsing(monkeypatch, mode):
    from app.config import Settings

    monkeypatch.setenv("IPPBX_OIDC_USER_CACHE_INVALIDATION", mode)
    settings = Settings(_env_file=None)
    assert settings.oidc_user_cache_invalidation == mode
    assert revocation_store.oidc_user_cache_invalidation_mode(settings) == mode


def test_oidc_cache_backend_memory_env_disables_pubsub_lifecycle(monkeypatch):
    from app.config import Settings

    monkeypatch.setenv("IPPBX_OIDC_ENABLED", "true")
    monkeypatch.setenv("IPPBX_OIDC_USER_CACHE_BACKEND", "memory")
    monkeypatch.setenv("IPPBX_OIDC_USER_CACHE_INVALIDATION", "both")
    monkeypatch.setenv("IPPBX_OIDC_USER_CACHE_REDIS_URL", "")
    settings = Settings(_env_file=None)
    assert settings.oidc_user_cache_backend == "memory"
    fake = _FakePubSubRedis(_Clock())
    oidc.set_oidc_user_cache_redis_client(fake)
    assert oidc.start_oidc_cache_invalidator(settings) is False
    assert oidc._invalidator_thread is None
    assert fake.pubsub_calls == 0


# ---------------------------------------------------------------------------
# R-08 residual: app/main.py lifespan 接线
# ---------------------------------------------------------------------------


def _patch_main_lifespan_deps(monkeypatch):
    from unittest.mock import AsyncMock

    import app.main as main_module
    from app.api import ws_api
    from app.engine import plugin_registry
    from app.events import event_bus as event_bus_module
    from app.scenario_matrix import MATRIX
    from app.security import auth as auth_module

    events: dict[str, object] = {}
    app_settings = SimpleNamespace(
        app_name="test-app",
        app_version="0.0",
        debug=False,
        oidc_enabled=True,
        oidc_user_cache_invalidation="both",
    )
    monkeypatch.setattr(main_module, "settings", app_settings)
    monkeypatch.setattr(auth_module, "validate_auth_config", lambda: None)
    monkeypatch.setattr(MATRIX, "load", lambda: None)
    monkeypatch.setattr(main_module, "init_database", AsyncMock(return_value=None))
    monkeypatch.setattr(main_module, "close_database", AsyncMock(return_value=None))

    class _EventBus:
        async def connect(self):
            events["event_bus_connected"] = True

        async def disconnect(self):
            events["event_bus_disconnected"] = True

    monkeypatch.setattr(event_bus_module, "get_event_bus", lambda: _EventBus())

    class _PluginRegistry:
        async def setup_all(self):
            return None

        def list_plugins(self):
            return []

    monkeypatch.setattr(plugin_registry, "get_plugin_registry", lambda: _PluginRegistry())
    monkeypatch.setattr(ws_api, "start_redis_bridge", lambda: events.__setitem__("ws_started", True))
    monkeypatch.setattr(ws_api, "stop_redis_bridge", lambda: events.__setitem__("ws_stopped", True))
    return main_module, app_settings, events


def test_main_lifespan_starts_and_stops_oidc_cache_invalidator(monkeypatch):
    from fastapi.testclient import TestClient

    main_module, app_settings, events = _patch_main_lifespan_deps(monkeypatch)
    started: list[object] = []

    def _start(settings=None):
        started.append(settings)
        events["invalidator_started"] = True
        return True

    def _stop(*_args, **_kwargs):
        events["invalidator_stopped"] = True
        return True

    monkeypatch.setattr(oidc, "start_oidc_cache_invalidator", _start)
    monkeypatch.setattr(oidc, "stop_oidc_cache_invalidator", _stop)

    with TestClient(main_module.app):
        assert started == [app_settings]
        assert events.get("invalidator_started") is True
        assert "invalidator_stopped" not in events

    assert events.get("invalidator_stopped") is True
    assert events.get("ws_started") is True
    assert events.get("ws_stopped") is True
    assert events.get("event_bus_connected") is True
    assert events.get("event_bus_disconnected") is True


@pytest.mark.parametrize(
    "mode,oidc_enabled,oidc_redis_url",
    [
        ("epoch", True, "redis://fake.invalid:6379/0"),
        ("both", False, "redis://fake.invalid:6379/0"),
        ("both", True, ""),
    ],
)
def test_main_lifespan_oidc_invalidator_noop_when_not_applicable(
    monkeypatch, mode, oidc_enabled, oidc_redis_url
):
    from fastapi.testclient import TestClient

    main_module, app_settings, _events = _patch_main_lifespan_deps(monkeypatch)
    app_settings.oidc_user_cache_invalidation = mode
    app_settings.oidc_enabled = oidc_enabled
    app_settings.oidc_user_cache_backend = "auto"
    app_settings.oidc_user_cache_redis_url = oidc_redis_url
    app_settings.revocation_redis_url = ""
    app_settings.redis_url = ""

    with TestClient(main_module.app):
        assert oidc._invalidator_thread is None
        assert oidc.oidc_cache_invalidator_status(app_settings)["running"] is False

    assert oidc._invalidator_thread is None
