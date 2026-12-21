"""R-08 跨进程 JWT 吊销存储（可选 Redis 后端）。

设计口径：
- 进程内 dict 始终作为内存回退（auth.py 维护），保证 Redis 故障时不阻断请求。
- Redis 客户端按需创建（同步 redis），配置/故障期间进入短暂 backoff，避免每个请求
  都等待连接超时；故障告警按固定间隔限流。
- 默认 ``IPPBX_REVOCATION_BACKEND=auto``：配置了 Redis URL（``revocation_redis_url``
  为空时回退 ``settings.redis_url``）才启用 Redis；``memory`` 完全关闭 Redis 调用；
  ``redis`` 强制启用（仍无 URL 时降级为内存）。
- ``clear_revocations`` 默认只清内存；显式 ``clear_redis=True`` 时只删除本进程写过的
  key，不做全局 KEYS/SCAN 清空，避免误删其他实例的吊销记录。
"""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

DEFAULT_REDIS_PREFIX = "ippbx:auth:revoked:"
DEFAULT_OIDC_USER_CACHE_PREFIX = "ippbx:oidc:user:"
DEFAULT_OIDC_USER_CACHE_EPOCH_KEY = "ippbx:oidc:user:epoch"
DEFAULT_OIDC_USER_CACHE_CHANNEL = "ippbx:oidc:user:invalidate"
DEFAULT_OIDC_USER_CACHE_INVALIDATION = "epoch"
DEFAULT_REDIS_TIMEOUT_SECONDS = 0.5
DEFAULT_FAILURE_BACKOFF_SECONDS = 5.0
DEFAULT_WARNING_INTERVAL_SECONDS = 60.0
_VALID_BACKENDS = frozenset({"auto", "memory", "redis"})
_VALID_OIDC_INVALIDATION_MODES = frozenset({"epoch", "pubsub", "both"})
_OIDC_USER_CACHE_VERSION = 1
OIDC_EPOCH_INVALID = "invalid"
OIDC_WRITE_STORED = "stored"
OIDC_WRITE_EPOCH_MISMATCH = "epoch_mismatch"
OIDC_WRITE_UNAVAILABLE = "unavailable"
OIDC_WRITE_SKIPPED = "skipped"
_OIDC_EPOCH_MISSING_ARG = "__missing__"
_OIDC_EPOCH_INVALID_ARG = "__invalid__"
_UNSET = object()

# 原子 CAS 写入：仅当全局 epoch 与读取 DB 前捕获的 token 一致时写入缓存。
# KEYS[1]=epoch key, KEYS[2]=entry key; ARGV[1]=expected epoch, ARGV[2]=payload,
# ARGV[3]=ttl_ms。返回 1=已写入，0=epoch 已变化（拒绝写入陈旧值）。
_OIDC_EPOCH_CAS_LUA = """
local current = redis.call('GET', KEYS[1])
local expected = ARGV[1]
local ok = false
if expected == '__missing__' then
    ok = (not current)
elseif expected == '__invalid__' then
    if current then
        local n = tonumber(current)
        ok = (n == nil or n < 0 or n ~= math.floor(n))
    end
else
    if current then
        local n = tonumber(current)
        local e = tonumber(expected)
        ok = (n ~= nil and e ~= nil and n >= 0 and n == math.floor(n) and n == e)
    end
end
if not ok then
    return 0
end
redis.call('SET', KEYS[2], ARGV[2], 'PX', tonumber(ARGV[3]))
return 1
"""

# 原子读：KEYS[1]=entry key, KEYS[2]=epoch key；缓存缺失返回 nil；
# 存在则返回 {entry_json, current_epoch}。epoch key 缺失用整数 0 表示，
# 避免 nil/false 在 Redis Lua 数组转换中被截断的歧义。
_OIDC_EPOCH_READ_LUA = """
local entry = redis.call('GET', KEYS[1])
if not entry then
    return nil
end
local epoch = redis.call('GET', KEYS[2])
if not epoch then
    return {entry, 0}
end
return {entry, epoch}
"""

_lock = threading.RLock()
_redis_client: Any = None
_redis_client_url: Optional[str] = None
_injected_client: Any = None
_failure_until: float = 0.0
_last_warning_at: float = float("-inf")
_written_keys: set[str] = set()

# R-08: 多实例 OIDC 用户禁用状态共享缓存（独立客户端注入/回退状态，
# 共用 timeout/backoff 配置与限流告警间隔）。
_oidc_redis_client: Any = None
_oidc_redis_client_url: Optional[str] = None
_oidc_pubsub_client: Any = None
_oidc_pubsub_client_url: Optional[str] = None
_oidc_injected_client: Any = None
_oidc_failure_until: float = 0.0
_oidc_last_warning_at: float = float("-inf")


def _monotonic() -> float:
    """单调时钟（测试可替换以验证 backoff/TTL）。"""
    return time.monotonic()


def _get_settings():
    """延迟加载 settings，避免循环导入。"""
    from app.config import get_settings

    return get_settings()


def _resolve_settings(settings: Any = None):
    return settings if settings is not None else _get_settings()


def _normalize_backend(settings: Any) -> str:
    raw = str(getattr(settings, "revocation_backend", "auto") or "auto").strip().lower()
    return raw if raw in _VALID_BACKENDS else "auto"


def _redis_url(settings: Any) -> str:
    configured = str(getattr(settings, "revocation_redis_url", "") or "").strip()
    if configured:
        return configured
    return str(getattr(settings, "redis_url", "") or "").strip()


def _redis_prefix(settings: Any) -> str:
    prefix = getattr(settings, "revocation_redis_prefix", DEFAULT_REDIS_PREFIX)
    if not isinstance(prefix, str) or not prefix:
        return DEFAULT_REDIS_PREFIX
    return prefix


def _redis_timeout(settings: Any) -> float:
    raw = getattr(settings, "revocation_redis_timeout", DEFAULT_REDIS_TIMEOUT_SECONDS)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_REDIS_TIMEOUT_SECONDS
    if value != value or value <= 0:  # NaN / 非正数
        return DEFAULT_REDIS_TIMEOUT_SECONDS
    return value


def _failure_backoff(settings: Any) -> float:
    raw = getattr(
        settings, "revocation_redis_failure_backoff_seconds", DEFAULT_FAILURE_BACKOFF_SECONDS
    )
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_FAILURE_BACKOFF_SECONDS
    if value != value or value < 0:
        return DEFAULT_FAILURE_BACKOFF_SECONDS
    return value


def _redis_enabled(settings: Any) -> bool:
    backend = _normalize_backend(settings)
    if backend == "memory":
        return False
    with _lock:
        if _injected_client is not None:
            return True
    if backend == "redis":
        return bool(_redis_url(settings))
    # auto：显式配置了 Redis URL（含 settings.redis_url 回退）才启用
    return bool(_redis_url(settings))


def _redis_in_backoff() -> bool:
    with _lock:
        return _monotonic() < _failure_until


def _get_redis_client(settings: Any) -> Any:
    global _redis_client, _redis_client_url
    with _lock:
        if _injected_client is not None:
            return _injected_client
    url = _redis_url(settings)
    if not url:
        return None
    with _lock:
        if _redis_client is not None and _redis_client_url == url:
            return _redis_client
        try:
            import redis
        except ImportError as exc:  # pragma: no cover - redis 通常已安装
            raise RuntimeError("redis package not installed") from exc
        timeout = _redis_timeout(settings)
        client = redis.Redis.from_url(
            url,
            socket_connect_timeout=timeout,
            socket_timeout=timeout,
            decode_responses=True,
        )
        _redis_client = client
        _redis_client_url = url
        return client


def _record_failure(exc: BaseException, settings: Any) -> None:
    global _failure_until, _last_warning_at
    now = _monotonic()
    with _lock:
        _failure_until = now + max(0.0, _failure_backoff(settings))
        if now - _last_warning_at >= DEFAULT_WARNING_INTERVAL_SECONDS:
            _last_warning_at = now
            logger.warning(
                "Token revocation Redis backend unavailable (%s); using in-memory fallback",
                type(exc).__name__,
            )


def _record_success() -> None:
    global _failure_until
    with _lock:
        _failure_until = 0.0


def redis_key(raw_key: str, settings: Any = None) -> str:
    """返回带前缀的 Redis key（测试/观测用）。"""
    settings = _resolve_settings(settings)
    return f"{_redis_prefix(settings)}{raw_key}"


def redis_revoke(
    raw_key: str,
    expires_at: float,
    now: float,
    settings: Any = None,
) -> bool:
    """尽力将吊销 key 写入 Redis（带 px TTL）；失败返回 False 且进入 backoff。"""
    settings = _resolve_settings(settings)
    if not _redis_enabled(settings):
        return False
    if _redis_in_backoff():
        return False
    remaining = float(expires_at) - float(now)
    if remaining <= 0:
        return False
    ttl_ms = max(1, int(remaining * 1000))
    key = f"{_redis_prefix(settings)}{raw_key}"
    try:
        client = _get_redis_client(settings)
        if client is None:
            return False
        # 值为过期时间戳（epoch 秒），便于在时钟漂移/测试替身时钟下复核；
        # TTL 仍由 Redis px 负责自动过期。
        client.set(key, str(float(expires_at)), px=ttl_ms)
    except Exception as exc:
        _record_failure(exc, settings)
        return False
    _record_success()
    with _lock:
        _written_keys.add(key)
    return True


def _redis_value_revoked(value: Any, now: float) -> bool:
    """判断 Redis 值是否仍表示吊销。

    - 空值：未吊销；
    - 非数字 sentinel（如 "1"）：视为吊销（兼容手工/旧写入）；
    - 数字：>1 视为过期时间戳（epoch 秒），按当前时间比较；0/1 作 sentinel 处理。
    """
    if value is None:
        return False
    if isinstance(value, (bytes, bytearray)):
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError:
            return True
    text = str(value).strip()
    if not text:
        return False
    try:
        numeric = float(text)
    except ValueError:
        return True
    if numeric <= 1.0:
        return numeric > 0.0
    return numeric > float(now)


def redis_is_revoked(
    raw_keys: Iterable[str],
    now: float,
    settings: Any = None,
) -> bool:
    """查询 Redis 是否命中任一吊销 key；异常时返回 False（回退内存结果）。"""
    settings = _resolve_settings(settings)
    if not _redis_enabled(settings):
        return False
    if _redis_in_backoff():
        return False
    prefix = _redis_prefix(settings)
    try:
        client = _get_redis_client(settings)
        if client is None:
            return False
        hit = False
        for raw_key in raw_keys:
            value = client.get(f"{prefix}{raw_key}")
            if _redis_value_revoked(value, now):
                hit = True
                break
    except Exception as exc:
        _record_failure(exc, settings)
        return False
    _record_success()
    return hit


def clear_redis_entries(settings: Any = None) -> int:
    """仅删除本进程写入过的 Redis 吊销 key（显式清理用），失败静默返回 0。"""
    settings = _resolve_settings(settings)
    if not _redis_enabled(settings):
        return 0
    if _redis_in_backoff():
        return 0
    with _lock:
        keys = list(_written_keys)
        _written_keys.clear()
    if not keys:
        return 0
    try:
        client = _get_redis_client(settings)
        if client is None:
            return 0
        return int(client.delete(*keys) or 0)
    except Exception as exc:
        _record_failure(exc, settings)
        return 0


def set_redis_client(client: Any) -> None:
    """测试钩子：注入 fake Redis 同步客户端（None 表示移除注入）。"""
    global _injected_client, _failure_until, _last_warning_at
    with _lock:
        _injected_client = client
        _failure_until = 0.0
        _last_warning_at = float("-inf")


def reset_redis_client() -> None:
    """测试钩子：移除注入客户端并清理故障 backoff。"""
    global _injected_client, _failure_until
    with _lock:
        _injected_client = None
        _failure_until = 0.0


def reset_state() -> None:
    """测试钩子：重置客户端缓存、故障状态与已写 key 记录。"""
    global _redis_client, _redis_client_url, _injected_client
    global _failure_until, _last_warning_at
    with _lock:
        _redis_client = None
        _redis_client_url = None
        _injected_client = None
        _failure_until = 0.0
        _last_warning_at = float("-inf")
        _written_keys.clear()
        _reset_oidc_state_locked()


# ---------------------------------------------------------------------------
# R-08: OIDC 主体本地用户状态共享缓存（多实例传播）
# ---------------------------------------------------------------------------


def _reset_oidc_state_locked() -> None:
    global _oidc_redis_client, _oidc_redis_client_url, _oidc_injected_client
    global _oidc_pubsub_client, _oidc_pubsub_client_url
    global _oidc_failure_until, _oidc_last_warning_at
    _oidc_redis_client = None
    _oidc_redis_client_url = None
    _oidc_pubsub_client = None
    _oidc_pubsub_client_url = None
    _oidc_injected_client = None
    _oidc_failure_until = 0.0
    _oidc_last_warning_at = float("-inf")


def reset_oidc_user_cache_state() -> None:
    """测试钩子：重置 OIDC 用户状态缓存 Redis 客户端、故障与告警状态。"""
    with _lock:
        _reset_oidc_state_locked()


def set_oidc_user_cache_redis_client(client: Any) -> None:
    """测试钩子：注入 OIDC 用户状态缓存专用的 fake Redis 客户端。"""
    global _oidc_injected_client, _oidc_failure_until, _oidc_last_warning_at
    with _lock:
        _oidc_injected_client = client
        _oidc_failure_until = 0.0
        _oidc_last_warning_at = float("-inf")


def reset_oidc_user_cache_redis_client() -> None:
    """测试钩子：移除 OIDC 用户状态缓存注入客户端并清理 backoff。"""
    global _oidc_injected_client, _oidc_failure_until
    with _lock:
        _oidc_injected_client = None
        _oidc_failure_until = 0.0


def _normalize_oidc_backend(settings: Any) -> str:
    raw = str(
        getattr(settings, "oidc_user_cache_backend", "auto") or "auto"
    ).strip().lower()
    return raw if raw in _VALID_BACKENDS else "auto"


def _oidc_redis_url(settings: Any) -> str:
    configured = str(getattr(settings, "oidc_user_cache_redis_url", "") or "").strip()
    if configured:
        return configured
    return _redis_url(settings)


def _oidc_redis_prefix(settings: Any) -> str:
    prefix = getattr(
        settings, "oidc_user_cache_key_prefix", DEFAULT_OIDC_USER_CACHE_PREFIX
    )
    if not isinstance(prefix, str) or not prefix:
        return DEFAULT_OIDC_USER_CACHE_PREFIX
    return prefix


def _oidc_redis_enabled(settings: Any) -> bool:
    backend = _normalize_oidc_backend(settings)
    if backend == "memory":
        return False
    with _lock:
        if _oidc_injected_client is not None:
            return True
    return bool(_oidc_redis_url(settings))


def _oidc_redis_in_backoff() -> bool:
    with _lock:
        return _monotonic() < _oidc_failure_until


def _get_oidc_redis_client(settings: Any) -> Any:
    global _oidc_redis_client, _oidc_redis_client_url
    with _lock:
        if _oidc_injected_client is not None:
            return _oidc_injected_client
    url = _oidc_redis_url(settings)
    if not url:
        return None
    with _lock:
        if _oidc_redis_client is not None and _oidc_redis_client_url == url:
            return _oidc_redis_client
        import redis

        timeout = _redis_timeout(settings)
        client = redis.Redis.from_url(
            url,
            socket_connect_timeout=timeout,
            socket_timeout=timeout,
            decode_responses=True,
        )
        _oidc_redis_client = client
        _oidc_redis_client_url = url
        return client


def _record_oidc_failure(exc: BaseException, settings: Any) -> None:
    global _oidc_failure_until, _oidc_last_warning_at
    now = _monotonic()
    with _lock:
        _oidc_failure_until = now + max(0.0, _failure_backoff(settings))
        if now - _oidc_last_warning_at >= DEFAULT_WARNING_INTERVAL_SECONDS:
            _oidc_last_warning_at = now
            logger.warning(
                "OIDC user cache Redis backend unavailable (%s); using local memory/DB fallback",
                type(exc).__name__,
            )


def _record_oidc_success() -> None:
    global _oidc_failure_until
    with _lock:
        _oidc_failure_until = 0.0


def oidc_user_cache_redis_key(subject: str, settings: Any = None) -> str:
    """返回 OIDC subject 对应的共享 Redis key（测试/观测用）。"""
    settings = _resolve_settings(settings)
    normalized = str(subject).strip()
    return f"{_oidc_redis_prefix(settings)}{normalized}"


def oidc_user_cache_epoch_key(settings: Any = None) -> str:
    """返回 OIDC 用户缓存全局失效代次 key。"""
    settings = _resolve_settings(settings)
    configured = getattr(
        settings, "oidc_user_cache_epoch_key", DEFAULT_OIDC_USER_CACHE_EPOCH_KEY
    )
    if not isinstance(configured, str) or not configured.strip():
        return DEFAULT_OIDC_USER_CACHE_EPOCH_KEY
    return configured.strip()


def oidc_user_cache_invalidation_channel(settings: Any = None) -> str:
    """返回 OIDC 用户缓存 pub/sub 失效频道。"""
    settings = _resolve_settings(settings)
    configured = getattr(
        settings, "oidc_user_cache_channel", DEFAULT_OIDC_USER_CACHE_CHANNEL
    )
    if not isinstance(configured, str) or not configured.strip():
        return DEFAULT_OIDC_USER_CACHE_CHANNEL
    return configured.strip()


def oidc_user_cache_invalidation_mode(settings: Any = None) -> str:
    """返回失效传播模式：epoch / pubsub / both（非法值回退默认 epoch）。"""
    settings = _resolve_settings(settings)
    raw = str(
        getattr(
            settings,
            "oidc_user_cache_invalidation",
            DEFAULT_OIDC_USER_CACHE_INVALIDATION,
        )
        or DEFAULT_OIDC_USER_CACHE_INVALIDATION
    ).strip().lower()
    return raw if raw in _VALID_OIDC_INVALIDATION_MODES else DEFAULT_OIDC_USER_CACHE_INVALIDATION


def get_oidc_user_cache_pubsub_client(settings: Any = None) -> Any:
    """返回用于 pub/sub 订阅的同步 Redis 客户端（不发起网络调用）。

    - 注入 fake 客户端时直接复用（测试）；
    - 真实 Redis 使用独立客户端（避免与请求路径共享 socket_timeout 影响阻塞读取）。
    """
    settings = _resolve_settings(settings)
    if not _oidc_redis_enabled(settings):
        return None
    global _oidc_pubsub_client, _oidc_pubsub_client_url
    with _lock:
        if _oidc_injected_client is not None:
            return _oidc_injected_client
    url = _oidc_redis_url(settings)
    if not url:
        return None
    with _lock:
        if _oidc_pubsub_client is not None and _oidc_pubsub_client_url == url:
            return _oidc_pubsub_client
        import redis

        timeout = _redis_timeout(settings)
        client = redis.Redis.from_url(
            url,
            socket_connect_timeout=timeout,
            socket_timeout=None,
            decode_responses=True,
        )
        _oidc_pubsub_client = client
        _oidc_pubsub_client_url = url
        return client


def _normalize_oidc_epoch_value(value: Any) -> Optional[str]:
    """归一化 Redis epoch 值：None=缺失；非负整数转规范十进制；其余视为损坏。"""
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray)):
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError:
            return OIDC_EPOCH_INVALID
    if isinstance(value, bool):
        return OIDC_EPOCH_INVALID
    text = str(value).strip()
    if not text:
        return OIDC_EPOCH_INVALID
    try:
        numeric = int(text)
    except ValueError:
        return OIDC_EPOCH_INVALID
    if numeric < 0:
        return OIDC_EPOCH_INVALID
    return str(numeric)


def oidc_user_cache_epoch_get(settings: Any = None) -> tuple[bool, Optional[str]]:
    """读取全局失效代次。

    返回 ``(available, token)``：
    - available=False：Redis 未启用/处于故障 backoff/读失败 -> 调用方回退本地内存缓存；
    - available=True, token=None：key 尚未建立（等价初始代次）；
    - available=True, token=<十进制字符串>：当前代次；
    - available=True, token="invalid"：epoch 值损坏（调用方不应信任本地缓存）。
    """
    settings = _resolve_settings(settings)
    if not _oidc_redis_enabled(settings):
        return False, None
    if _oidc_redis_in_backoff():
        return False, None
    try:
        client = _get_oidc_redis_client(settings)
        if client is None:
            return False, None
        raw = client.get(oidc_user_cache_epoch_key(settings))
    except Exception as exc:
        _record_oidc_failure(exc, settings)
        return False, None
    _record_oidc_success()
    return True, _normalize_oidc_epoch_value(raw)


def _encode_expected_epoch_arg(expected_epoch: Any) -> str:
    if expected_epoch is None:
        return _OIDC_EPOCH_MISSING_ARG
    if expected_epoch == OIDC_EPOCH_INVALID:
        return _OIDC_EPOCH_INVALID_ARG
    return str(expected_epoch).strip()


def _normalize_expected_epoch_token(expected_epoch: Any) -> Optional[str]:
    if expected_epoch is None:
        return None
    if isinstance(expected_epoch, str) and expected_epoch == OIDC_EPOCH_INVALID:
        return OIDC_EPOCH_INVALID
    return _normalize_oidc_epoch_value(expected_epoch)


def _cas_result_stored(result: Any) -> bool:
    if isinstance(result, (bytes, bytearray)):
        try:
            result = result.decode("ascii")
        except UnicodeDecodeError:
            return False
    try:
        return int(result) == 1
    except (TypeError, ValueError):
        return False


def _is_redis_watch_error(exc: BaseException) -> bool:
    """判断异常是否为 redis WatchError（redis 为可选依赖，延迟导入）。"""
    try:
        from redis.exceptions import WatchError
    except ImportError:  # pragma: no cover - redis 通常已安装
        return False
    return isinstance(exc, WatchError)


def _cleanup_oidc_pipeline(pipe: Any) -> None:
    """释放 WATCH/MULTI 事务 pipeline（尽力 UNWATCH 并 reset，不掩盖异常）。"""
    if pipe is None:
        return
    unwatch = getattr(pipe, "unwatch", None)
    if callable(unwatch):
        try:
            unwatch()
        except Exception:
            pass
    reset = getattr(pipe, "reset", None)
    if callable(reset):
        try:
            reset()
        except Exception:
            pass


def _oidc_guarded_write_transactional(
    client: Any,
    epoch_key: str,
    key: str,
    payload: str,
    ttl_ms: int,
    expected_epoch: Any,
) -> Optional[str]:
    """用 WATCH/MULTI/EXEC 乐观事务实现 epoch CAS 写入。

    返回 ``None`` 表示客户端不支持 pipeline/watch（调用方回退 GET/compare/SET）；
    否则返回 ``OIDC_WRITE_STORED`` 或 ``OIDC_WRITE_EPOCH_MISMATCH``（epoch 不匹配、
    WATCH 中止或 EXEC 返回空结果时均不写入）。
    """
    pipeline_factory = getattr(client, "pipeline", None)
    if not callable(pipeline_factory):
        return None
    pipe = None
    try:
        pipe = pipeline_factory(transaction=True)
        watch = getattr(pipe, "watch", None)
        multi = getattr(pipe, "multi", None)
        if not callable(watch) or not callable(multi):
            return None
        watch(epoch_key)
        raw_current = pipe.get(epoch_key)
        current = _normalize_oidc_epoch_value(raw_current)
        expected = _normalize_expected_epoch_token(expected_epoch)
        if current != expected:
            return OIDC_WRITE_EPOCH_MISMATCH
        multi()
        pipe.set(key, payload, px=ttl_ms)
        result = pipe.execute()
    except (AttributeError, NotImplementedError):
        return None
    except Exception as exc:
        if _is_redis_watch_error(exc):
            return OIDC_WRITE_EPOCH_MISMATCH
        raise
    finally:
        _cleanup_oidc_pipeline(pipe)
    if not result:
        return OIDC_WRITE_EPOCH_MISMATCH
    return OIDC_WRITE_STORED


def _oidc_user_cache_guarded_write(
    client: Any,
    key: str,
    payload: str,
    ttl_ms: int,
    settings: Any,
    expected_epoch: Any,
) -> str:
    """在 epoch 保护下写入共享缓存。

    依次尝试：
    1. Redis Lua EVAL 原子比较 epoch 后 SET PX（真实 Redis 首选）；
    2. 无 ``eval`` / eval 抛 ``NotImplementedError``/``AttributeError`` 时，
       若客户端支持 ``pipeline``/``watch`` 则使用 WATCH epoch + MULTI SET PX + EXEC
       乐观事务（并发修改 epoch 导致 WATCH 中止时返回 ``epoch_mismatch`` 且不写入）；
    3. 仅当客户端既无 EVAL 也无事务能力（legacy/minimal 客户端）时，回退为
       get epoch -> 比较 -> set（非原子，仅剩支持该路径的旧客户端才存在该窗口）。
    """
    epoch_key = oidc_user_cache_epoch_key(settings)
    expected_arg = _encode_expected_epoch_arg(expected_epoch)
    eval_fn = getattr(client, "eval", None)
    if callable(eval_fn):
        try:
            result = eval_fn(
                _OIDC_EPOCH_CAS_LUA,
                2,
                epoch_key,
                key,
                expected_arg,
                payload,
                ttl_ms,
            )
        except (AttributeError, NotImplementedError):
            pass
        else:
            return (
                OIDC_WRITE_STORED
                if _cas_result_stored(result)
                else OIDC_WRITE_EPOCH_MISMATCH
            )
    transactional = _oidc_guarded_write_transactional(
        client, epoch_key, key, payload, ttl_ms, expected_epoch
    )
    if transactional is not None:
        return transactional
    logger.debug(
        "OIDC cache guarded write using non-atomic GET/compare/SET fallback "
        "(Redis client lacks EVAL and WATCH/MULTI)"
    )
    raw_current = client.get(epoch_key)
    current = _normalize_oidc_epoch_value(raw_current)
    expected = _normalize_expected_epoch_token(expected_epoch)
    if current != expected:
        return OIDC_WRITE_EPOCH_MISMATCH
    client.set(key, payload, px=ttl_ms)
    return OIDC_WRITE_STORED


def oidc_user_cache_write(
    subject: str,
    state: dict[str, bool],
    now: float,
    ttl: float,
    settings: Any = None,
    *,
    expected_epoch: Any = _UNSET,
) -> str:
    """写入 OIDC 用户状态共享缓存，返回写入结果状态。

    - ``expected_epoch`` 未传（``_UNSET``）：旧语义无条件 SET PX；
    - 传入读取 DB 前捕获的 epoch token（``None`` 表示 key 缺失，``"invalid"``
      表示损坏值，或十进制字符串）：使用 CAS 仅当 epoch 未变化时写入，
    epoch 已变化返回 ``OIDC_WRITE_EPOCH_MISMATCH`` 且不写共享缓存。
    Redis 故障进入 backoff 并返回 ``OIDC_WRITE_UNAVAILABLE``，不向上抛出。
    """
    settings = _resolve_settings(settings)
    if ttl <= 0 or not _oidc_redis_enabled(settings):
        return OIDC_WRITE_SKIPPED
    if _oidc_redis_in_backoff():
        return OIDC_WRITE_UNAVAILABLE
    normalized = str(subject).strip()
    if not normalized:
        return OIDC_WRITE_SKIPPED
    ttl_ms = max(1, int(float(ttl) * 1000))
    key = f"{_oidc_redis_prefix(settings)}{normalized}"
    epoch_key = oidc_user_cache_epoch_key(settings)
    try:
        client = _get_oidc_redis_client(settings)
        if client is None:
            return OIDC_WRITE_UNAVAILABLE
        if expected_epoch is _UNSET:
            # 无条件写入：捕获当前 epoch 作为条目版本，便于后续原子读校验。
            raw_epoch = client.get(epoch_key)
            epoch_arg = _encode_expected_epoch_arg(
                _normalize_oidc_epoch_value(raw_epoch)
            )
            payload = _build_oidc_user_cache_payload(state, now, ttl, epoch_arg)
            client.set(key, payload, px=ttl_ms)
            outcome = OIDC_WRITE_STORED
        else:
            epoch_arg = _encode_expected_epoch_arg(expected_epoch)
            payload = _build_oidc_user_cache_payload(state, now, ttl, epoch_arg)
            outcome = _oidc_user_cache_guarded_write(
                client, key, payload, ttl_ms, settings, expected_epoch
            )
    except Exception as exc:
        _record_oidc_failure(exc, settings)
        return OIDC_WRITE_UNAVAILABLE
    _record_oidc_success()
    return outcome


def oidc_user_cache_set(
    subject: str,
    state: dict[str, bool],
    now: float,
    ttl: float,
    settings: Any = None,
    *,
    expected_epoch: Any = _UNSET,
) -> bool:
    """尽力写入 OIDC 用户状态共享缓存（带 px TTL）；成功返回 True。

    传入 ``expected_epoch`` 时只在与当前 epoch 一致时写入（CAS/回退比较）。
    """
    return (
        oidc_user_cache_write(
            subject,
            state,
            now,
            ttl,
            settings=settings,
            expected_epoch=expected_epoch,
        )
        == OIDC_WRITE_STORED
    )


def _build_oidc_user_cache_payload(
    state: dict[str, bool], now: float, ttl: float, epoch_arg: str
) -> str:
    return json.dumps(
        {
            "version": _OIDC_USER_CACHE_VERSION,
            "exists": bool(state.get("exists", False)),
            "disabled": bool(state.get("disabled", False)),
            "expires_at": round(float(now) + float(ttl), 3),
            "epoch": epoch_arg,
        },
        sort_keys=True,
        separators=(",", ":"),
    )


def _parse_oidc_user_cache_entry(
    value: Any, now: float
) -> Optional[tuple[dict[str, bool], bool, Optional[str]]]:
    """解析共享缓存 JSON -> (state, has_epoch_field, epoch_token) 或 None。

    格式非法/版本不符/已过期/epoch 字段非法返回 None（忽略）。
    ``epoch`` 编码与 CAS token 一致：``"__missing__"`` -> None（epoch key 缺失）、
    ``"__invalid__"`` -> ``"invalid"``（epoch 损坏）、其余为规范十进制字符串。
    旧版条目缺少 ``epoch`` 字段时返回 has_epoch_field=False，由调用方按模式决定是否接受。
    """
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray)):
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError:
            return None
    if not isinstance(value, str):
        return None
    try:
        payload = json.loads(value)
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    version = payload.get("version")
    if isinstance(version, bool) or version != _OIDC_USER_CACHE_VERSION:
        return None
    exists = payload.get("exists")
    disabled = payload.get("disabled")
    if not isinstance(exists, bool) or not isinstance(disabled, bool):
        return None
    if not exists and disabled:
        return None
    expires_at = payload.get("expires_at")
    if isinstance(expires_at, bool) or not isinstance(expires_at, (int, float)):
        return None
    if float(expires_at) <= float(now):
        return None
    has_epoch_field = "epoch" in payload
    epoch_token: Optional[str] = None
    if has_epoch_field:
        raw_epoch = payload.get("epoch")
        if not isinstance(raw_epoch, str):
            return None
        if raw_epoch == _OIDC_EPOCH_MISSING_ARG:
            epoch_token = None
        elif raw_epoch == _OIDC_EPOCH_INVALID_ARG:
            epoch_token = OIDC_EPOCH_INVALID
        else:
            normalized = _normalize_oidc_epoch_value(raw_epoch)
            if normalized is None or normalized == OIDC_EPOCH_INVALID:
                return None
            epoch_token = normalized
    return {"exists": exists, "disabled": disabled}, has_epoch_field, epoch_token


def _warn_oidc_cache_ignored() -> None:
    """限流告警：共享缓存条目损坏/过期/epoch 失配（不打印原始值）。"""
    global _oidc_last_warning_at
    warning = _monotonic()
    with _lock:
        should_warn = warning - _oidc_last_warning_at >= DEFAULT_WARNING_INTERVAL_SECONDS
        if should_warn:
            _oidc_last_warning_at = warning
    if should_warn:
        logger.warning("OIDC user cache entry ignored (corrupt or stale)")


def _decode_read_epoch_value(raw: Any) -> Optional[str]:
    """解码原子读脚本返回的 epoch；Lua 用整数 0 作为 epoch 缺失哨兵。"""
    if raw is None:
        return None
    if isinstance(raw, bool):
        return OIDC_EPOCH_INVALID
    if isinstance(raw, int) and raw == 0:
        return None
    return _normalize_oidc_epoch_value(raw)


_OIDC_TRANSACTIONAL_READ_ATTEMPTS = 3


def _read_oidc_entry_and_epoch_transactional(
    client: Any, key: str, epoch_key: str
) -> Optional[tuple[Any, Any, bool]]:
    """用 WATCH/MULTI/EXEC 读取一致的 ``(entry, epoch)`` 快照。

    返回 ``None`` 表示客户端不支持 pipeline/watch（调用方回退 GET/GET）。
    WATCH 中止（WatchError 或 EXEC 返回空结果）时重试有限次数，仍失败按安全
    未命中处理（不返回不一致/陈旧快照）。
    """
    pipeline_factory = getattr(client, "pipeline", None)
    if not callable(pipeline_factory):
        return None
    for _attempt in range(_OIDC_TRANSACTIONAL_READ_ATTEMPTS):
        pipe = None
        try:
            pipe = pipeline_factory(transaction=True)
            watch = getattr(pipe, "watch", None)
            multi = getattr(pipe, "multi", None)
            if not callable(watch) or not callable(multi):
                return None
            watch(key, epoch_key)
            multi()
            pipe.get(key)
            pipe.get(epoch_key)
            result = pipe.execute()
        except (AttributeError, NotImplementedError):
            return None
        except Exception as exc:
            if _is_redis_watch_error(exc):
                continue
            raise
        finally:
            _cleanup_oidc_pipeline(pipe)
        if not isinstance(result, (list, tuple)) or len(result) < 2:
            # EXEC 被 WATCH 中止或返回空结果：重试（最终按安全 miss 处理）。
            continue
        raw_entry, raw_epoch = result[0], result[1]
        if raw_entry is None:
            return None, None, False
        return raw_entry, raw_epoch, True
    return None, None, False


def _read_oidc_entry_and_epoch(
    client: Any, key: str, epoch_key: str
) -> tuple[Any, Any, bool]:
    """读取共享条目与当前 epoch。

    依次尝试：
    1. Lua EVAL 原子返回 ``[entry, epoch]``（缺失返回 None / epoch 缺失为 0）；
    2. 无 ``eval`` / eval 抛 AttributeError/NotImplementedError 时，若客户端支持
       ``pipeline``/``watch`` 则 WATCH entry+epoch 后 MULTI GET entry + GET epoch +
       EXEC 获取一致快照（WATCH 中止重试有限次数后安全 miss）；
    3. 仅当客户端既无 EVAL 也无事务能力（legacy/minimal 客户端）时回退为
       GET entry -> GET epoch（非原子，存在极小交错窗口）。
    """
    eval_fn = getattr(client, "eval", None)
    if callable(eval_fn):
        try:
            result = eval_fn(_OIDC_EPOCH_READ_LUA, 2, key, epoch_key)
        except (AttributeError, NotImplementedError):
            pass
        else:
            if result is None:
                return None, None, False
            if isinstance(result, (list, tuple)) and len(result) >= 2:
                return result[0], result[1], True
            return None, None, False
    transactional = _read_oidc_entry_and_epoch_transactional(client, key, epoch_key)
    if transactional is not None:
        return transactional
    logger.debug(
        "OIDC cache read using non-atomic GET entry/GET epoch fallback "
        "(Redis client lacks EVAL and WATCH/MULTI)"
    )
    raw_entry = client.get(key)
    if raw_entry is None:
        return None, None, False
    raw_epoch = client.get(epoch_key)
    return raw_entry, raw_epoch, True


def oidc_user_cache_read(
    subject: str,
    now: float,
    settings: Any = None,
    *,
    epoch_guard: Optional[bool] = None,
) -> tuple[Optional[dict[str, bool]], bool, Optional[str]]:
    """原子读取共享 OIDC 用户状态并按写入口径校验条目 epoch。

    返回 ``(state, epoch_read, current_epoch_token)``：
    - state=None：未命中/过期/损坏/旧版缺 epoch（epoch 模式）/epoch 失配/Redis 故障；
    - epoch_read=True：本次读到了当前 epoch token（即使条目失配也返回），供调用方刷新 CAS token；
    - current_epoch_token 与 ``oidc_user_cache_epoch_get`` 口径一致
      （None=缺失、``"invalid"``=损坏、十进制字符串）。
    """
    settings = _resolve_settings(settings)
    if epoch_guard is None:
        epoch_guard = oidc_user_cache_invalidation_mode(settings) in ("epoch", "both")
    if not _oidc_redis_enabled(settings):
        return None, False, None
    if _oidc_redis_in_backoff():
        return None, False, None
    normalized = str(subject).strip()
    if not normalized:
        return None, False, None
    key = f"{_oidc_redis_prefix(settings)}{normalized}"
    epoch_key = oidc_user_cache_epoch_key(settings)
    try:
        client = _get_oidc_redis_client(settings)
        if client is None:
            return None, False, None
        if epoch_guard:
            raw_entry, raw_epoch, has_epoch = _read_oidc_entry_and_epoch(
                client, key, epoch_key
            )
            current_token = (
                _decode_read_epoch_value(raw_epoch)
                if raw_entry is not None and has_epoch
                else None
            )
        else:
            raw_entry = client.get(key)
            current_token = None
            has_epoch = False
    except Exception as exc:
        _record_oidc_failure(exc, settings)
        return None, False, None
    _record_oidc_success()
    if raw_entry is None:
        return None, False, None
    entry = _parse_oidc_user_cache_entry(raw_entry, now)
    if entry is None:
        _warn_oidc_cache_ignored()
        if epoch_guard and has_epoch:
            return None, True, current_token
        return None, False, None
    state, has_entry_epoch, entry_epoch_token = entry
    if epoch_guard:
        if not has_epoch:
            return None, False, None
        if not has_entry_epoch:
            # 旧版条目缺少 epoch：epoch 模式下不可信，按未命中回源 DB。
            _warn_oidc_cache_ignored()
            return None, True, current_token
        if entry_epoch_token != current_token:
            _warn_oidc_cache_ignored()
            return None, True, current_token
        return state, True, current_token
    return state, False, None


def oidc_user_cache_get(
    subject: str,
    now: float,
    settings: Any = None,
    *,
    epoch_guard: Optional[bool] = None,
) -> Optional[dict[str, bool]]:
    """查询共享 OIDC 用户状态缓存；未命中/过期/损坏/epoch 失配/Redis 故障返回 None。"""
    state, _, _ = oidc_user_cache_read(
        subject, now, settings=settings, epoch_guard=epoch_guard
    )
    return state


def oidc_user_cache_delete(
    subjects: Iterable[str],
    settings: Any = None,
) -> int:
    """尽力删除共享缓存 key；Redis 不可用返回 0 并限流告警（不抛出）。"""
    settings = _resolve_settings(settings)
    if not _oidc_redis_enabled(settings):
        return 0
    if _oidc_redis_in_backoff():
        return 0
    keys = [
        f"{_oidc_redis_prefix(settings)}{str(subject).strip()}"
        for subject in subjects
        if isinstance(subject, str) and subject.strip()
    ]
    if not keys:
        return 0
    try:
        client = _get_oidc_redis_client(settings)
        if client is None:
            return 0
        deleted = int(client.delete(*keys) or 0)
    except Exception as exc:
        _record_oidc_failure(exc, settings)
        return 0
    _record_oidc_success()
    return deleted


def _oidc_invalidation_payload(subjects: list[str]) -> str:
    """构造 pub/sub 失效事件（只含归一化 subject 列表与版本，不含凭据）。"""
    return json.dumps(
        {"version": _OIDC_USER_CACHE_VERSION, "subjects": subjects},
        sort_keys=True,
        separators=(",", ":"),
    )


def oidc_user_cache_invalidate(
    subjects: Iterable[str],
    settings: Any = None,
) -> int:
    """跨实例失效：删除共享 key + 递增全局 epoch + 发布 pub/sub 事件。

    每个 Redis 子操作独立 best effort，单个失败不阻断其余操作；任一失败进入
    backoff 并限流告警，不向上抛出。返回删除的共享 key 数。
    """
    settings = _resolve_settings(settings)
    if not _oidc_redis_enabled(settings):
        return 0
    if _oidc_redis_in_backoff():
        return 0
    normalized: list[str] = []
    for subject in subjects:
        if isinstance(subject, str):
            name = subject.strip()
            if name and name not in normalized:
                normalized.append(name)
    if not normalized:
        return 0
    prefix = _oidc_redis_prefix(settings)
    keys = [f"{prefix}{name}" for name in normalized]
    try:
        client = _get_oidc_redis_client(settings)
    except Exception as exc:
        _record_oidc_failure(exc, settings)
        return 0
    if client is None:
        return 0

    errors: list[BaseException] = []
    deleted = 0
    try:
        deleted = int(client.delete(*keys) or 0)
    except Exception as exc:
        errors.append(exc)

    # 递增全局 epoch（真实 Redis 客户端支持 incr；旧 fake 无 incr 时跳过保持兼容）。
    try:
        incr = getattr(client, "incr", None)
        if callable(incr):
            epoch_key = oidc_user_cache_epoch_key(settings)
            try:
                incr(epoch_key)
            except Exception as incr_exc:
                setter = getattr(client, "set", None)
                if callable(setter):
                    try:
                        # epoch 损坏时重置为初始代次，避免 INCR 永久报错。
                        setter(epoch_key, "1")
                    except Exception:
                        errors.append(incr_exc)
                else:
                    errors.append(incr_exc)
    except Exception as exc:
        errors.append(exc)

    # 发布失效事件（无 publish 能力的旧 fake 跳过）。
    try:
        publish = getattr(client, "publish", None)
        if callable(publish):
            publish(
                oidc_user_cache_invalidation_channel(settings),
                _oidc_invalidation_payload(normalized),
            )
    except Exception as exc:
        errors.append(exc)

    if errors:
        _record_oidc_failure(errors[0], settings)
    else:
        _record_oidc_success()
    return deleted


def oidc_user_cache_backend_status(settings: Any = None) -> dict[str, Any]:
    """返回 OIDC 用户状态缓存后端观测状态（不含 Redis URL 凭据）。"""
    settings = _resolve_settings(settings)
    backend = _normalize_oidc_backend(settings)
    enabled = _oidc_redis_enabled(settings)
    with _lock:
        now = _monotonic()
        in_backoff = now < _oidc_failure_until
        remaining = max(0.0, _oidc_failure_until - now)
        injected = _oidc_injected_client is not None
        initialized = _oidc_redis_client is not None
    return {
        "backend": backend,
        "redis_enabled": enabled,
        "redis_available": bool(enabled and not in_backoff),
        "redis_in_backoff": in_backoff,
        "redis_failure_backoff_remaining": remaining,
        "redis_url_configured": bool(_oidc_redis_url(settings)),
        "redis_prefix": _oidc_redis_prefix(settings),
        "redis_client_injected": injected,
        "redis_client_initialized": initialized,
        "invalidation_mode": oidc_user_cache_invalidation_mode(settings),
        "epoch_key": oidc_user_cache_epoch_key(settings),
        "invalidation_channel": oidc_user_cache_invalidation_channel(settings),
    }


def revocation_backend_status(settings: Any = None) -> dict[str, Any]:
    """返回吊销后端观测状态（测试/诊断用，不含 Redis URL 凭据）。"""
    settings = _resolve_settings(settings)
    backend = _normalize_backend(settings)
    enabled = _redis_enabled(settings)
    with _lock:
        now = _monotonic()
        in_backoff = now < _failure_until
        remaining = max(0.0, _failure_until - now)
        injected = _injected_client is not None
        initialized = _redis_client is not None
        written = len(_written_keys)
    return {
        "backend": backend,
        "redis_enabled": enabled,
        "redis_available": bool(enabled and not in_backoff),
        "redis_in_backoff": in_backoff,
        "redis_failure_backoff_remaining": remaining,
        "redis_url_configured": bool(_redis_url(settings)),
        "redis_prefix": _redis_prefix(settings),
        "redis_client_injected": injected,
        "redis_client_initialized": initialized,
        "redis_keys_written": written,
    }
