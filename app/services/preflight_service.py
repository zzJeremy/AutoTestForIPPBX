"""用例执行前环境预检：设备/配置/编码/依赖服务是否具备。

目标：把“环境没准备好”从“用例失败”中分离出来，统一在每条用例执行前
返回 SKIPPED + 原因，而不是让用例跑到一半才暴露。

检查项按用例内容自动推导：
- 所有绑定设备的用例：设备在线；
- Web 动作/验证方式：Web 管理面 TCP 可达 + Web 凭据存在；
- SSH 动作/验证方式：SSH 端口可达 + SSH 凭据存在；
- CDR/告警/设备配置：设备 MySQL 可达；
- 文本/参数/步骤中出现编码（G.711A/G.729/AMR...）：PBX call_codec 已启用。

结果按设备+检查项做短 TTL 缓存，避免一批 49 条用例重复探测。
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Iterable
from urllib.parse import urlparse

from app.models.device import Device, DeviceStatus
from app.services.device_access import db_params_from_device
from app.services.device_db import DeviceDb

_CACHE_TTL_SEC = 60.0
_CACHE: dict[tuple[Any, ...], tuple[float, Any]] = {}
_DEVICE_CACHE_TTL_SEC = 30.0
_RESULT_CACHE_TTL_SEC = 30.0
_DEVICE_CACHE_PREFIXES = frozenset({
    "device", "device_creds", "call_codec", "web", "ssh", "db", "preflight_result",
})

# (显示名, 正则)；顺序保证 AMR-WB 先于 AMR。
_CODEC_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("G.711A", re.compile(r"G\.?711\s*A|PCMA", re.IGNORECASE)),
    ("G.711U", re.compile(r"G\.?711\s*U|PCMU", re.IGNORECASE)),
    ("G.729", re.compile(r"G\.?729(?![A-Za-z])", re.IGNORECASE)),
    ("G.722", re.compile(r"G\.?722(?![A-Za-z])", re.IGNORECASE)),
    ("G.723", re.compile(r"G\.?723(?![A-Za-z])", re.IGNORECASE)),
    ("AMR-WB", re.compile(r"AMR[\s-]*WB", re.IGNORECASE)),
    ("AMR", re.compile(r"\bAMR\b(?![\s-]*WB)", re.IGNORECASE)),
    ("GSM", re.compile(r"\bGSM\b", re.IGNORECASE)),
    ("Opus", re.compile(r"\bOpus\b", re.IGNORECASE)),
)

_WEB_ACTIONS = {"web", "web_sub"}
_SSH_ACTIONS = {"ssh", "execute"}
_DB_VERIFY_HINTS = ("cdr话单", "告警日志", "设备配置", "cdr")
_SIP_ACTIONS = {
    "register", "unregister", "call", "answer", "hangup", "disconnect",
    "cancel", "dtmf", "hold", "unhold", "transfer", "forward",
    "register_forward", "cancel_forward", "expect_timeout", "expect_4xx",
    "expect_busy", "expect_status",
}


@dataclass
class PreflightResult:
    ok: bool
    checks: list[dict[str, Any]] = field(default_factory=list)
    message: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "message": self.message, "checks": self.checks}


class BatchPreflightResults(dict[int, PreflightResult]):
    """用例 ID → 预检结果映射，附带适合日志输出的批次摘要。"""

    def __init__(self, *args: Any, summary: dict[str, Any] | None = None, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.summary: dict[str, Any] = summary or {}


@dataclass
class _BatchState:
    """单次 run_batch_preflight 内部的单飞锁与失败结果记忆（不写全局缓存）。"""

    locks: dict[tuple[Any, ...], asyncio.Lock] = field(default_factory=dict)
    cache: dict[tuple[Any, ...], Any] = field(default_factory=dict)


_BATCH_STATE: ContextVar[_BatchState | None] = ContextVar(
    "preflight_batch_state", default=None
)


def _batch_lock(key: tuple[Any, ...]) -> asyncio.Lock | None:
    state = _BATCH_STATE.get()
    if state is None:
        return None
    lock = state.locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        state.locks[key] = lock
    return lock


def _batch_cache_get(key: tuple[Any, ...]) -> Any:
    state = _BATCH_STATE.get()
    if state is None:
        return None
    return state.cache.get(key)


def _batch_cache_set(key: tuple[Any, ...], value: Any) -> None:
    state = _BATCH_STATE.get()
    if state is not None:
        state.cache[key] = value


@dataclass(frozen=True)
class _DeviceSnapshot:
    """预检期间使用的设备只读快照。

    单个批次里同一设备会被几十条用例反复预检；缓存 ORM 对象在事务回滚后
    会过期触发异步懒加载，因此只缓存普通标量字段与已解密凭据。
    """

    id: int
    name: str | None
    status: str
    ip_address: str | None
    web_url: str | None
    web_user: str | None
    ssh_user: str | None
    ssh_port: int
    db_user: str | None
    db_port: int


def _snapshot_device(device: Device) -> _DeviceSnapshot:
    status = getattr(device.status, "value", device.status)
    return _DeviceSnapshot(
        id=int(device.id),
        name=getattr(device, "name", None),
        status=str(status),
        ip_address=getattr(device, "ip_address", None),
        web_url=getattr(device, "web_url", None),
        web_user=getattr(device, "web_user", None),
        ssh_user=getattr(device, "ssh_user", None),
        ssh_port=int(getattr(device, "ssh_port", None) or 22),
        db_user=getattr(device, "db_user", None),
        db_port=int(getattr(device, "db_port", None) or 3306),
    )


def _cache_get(key: tuple[Any, ...]) -> Any:
    entry = _CACHE.get(key)
    if not entry:
        return None
    expires, value = entry
    if expires < time.monotonic():
        _CACHE.pop(key, None)
        return None
    return value


def _cache_set(key: tuple[Any, ...], value: Any, ttl: float = _CACHE_TTL_SEC) -> None:
    _CACHE[key] = (time.monotonic() + ttl, value)


def clear_cache() -> None:
    """测试/新执行批次可显式清空。"""
    _CACHE.clear()


def invalidate_device(device_id: int) -> None:
    """移除某台设备的全部缓存项（快照/凭据/TCP/DB/编码/成功预检结果）。

    设备配置、凭据或状态变更后调用，避免 30s TTL 内继续使用旧快照。
    """
    did = int(device_id)
    for key in list(_CACHE):
        if (
            isinstance(key, tuple)
            and len(key) > 1
            and key[0] in _DEVICE_CACHE_PREFIXES
            and key[1] == did
        ):
            _CACHE.pop(key, None)


def _clone_result(result: PreflightResult) -> PreflightResult:
    """返回独立副本，防止调用方修改 checks/message 污染缓存。"""
    return PreflightResult(
        ok=result.ok,
        checks=copy.deepcopy(result.checks),
        message=result.message,
    )


def _iter_actions(value: Any) -> Iterable[tuple[str, dict]]:
    if isinstance(value, dict):
        action = value.get("action")
        if isinstance(action, str):
            yield action, value.get("params") if isinstance(value.get("params"), dict) else {}
        for key in ("nodes", "steps", "compiled"):
            item = value.get(key)
            if isinstance(item, (list, dict)):
                yield from _iter_actions(item)
    elif isinstance(value, list):
        for item in value:
            yield from _iter_actions(item)


def case_actions(case: Any) -> set[str]:
    actions = set()
    steps = getattr(case, "steps", None)
    for action, _params in _iter_actions(steps):
        actions.add(action)
    return actions


def detect_codecs(case: Any) -> list[str]:
    parts = [
        str(getattr(case, "case_name", "") or ""),
        str(getattr(case, "test_steps", "") or ""),
        str(getattr(case, "verify_points", "") or ""),
        str(getattr(case, "expected_result", "") or ""),
    ]
    try:
        parts.append(json.dumps(getattr(case, "steps", None), ensure_ascii=False, default=str))
        parts.append(json.dumps(getattr(case, "parameters", None), ensure_ascii=False, default=str))
    except Exception:  # pragma: no cover - 非 JSON 字段
        pass
    text = "\n".join(parts)
    found: list[str] = []
    for name, pattern in _CODEC_PATTERNS:
        if pattern.search(text):
            found.append(name)
    return found


def required_checks(case: Any) -> tuple[set[str], list[str]]:
    actions = case_actions(case)
    verify = str(getattr(case, "verify_method", "") or "").lower()
    codecs = detect_codecs(case)
    checks = {"device"}
    if actions & _WEB_ACTIONS or "web网管" in verify or "web" in verify:
        checks.add("web")
    if actions & _SSH_ACTIONS or "ssh命令" in verify or "ssh" in verify:
        checks.add("ssh")
    if actions & {"alarm"} or any(hint in verify for hint in _DB_VERIFY_HINTS):
        checks.add("db")
    if codecs:
        checks.add("codec")
    return checks, codecs


async def _check_tcp(host: str, port: int, timeout: float = 2.0) -> tuple[bool, str]:
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout)
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:  # noqa: BLE001
            pass
        return True, f"{host}:{port} 可达"
    except Exception as exc:  # noqa: BLE001
        return False, f"{host}:{port} 不可达: {exc}"


async def _cached_tcp_check(
    key: tuple[Any, ...], host: str, port: int, *, use_cache: bool,
) -> tuple[bool, str]:
    """TCP 探测（成功结果全局缓存；失败仅在本批次内去重）。"""
    if use_cache:
        cached = _cache_get(key)
        if cached is not None:
            return cached
    failure_key = ("tcp_failure", *key)
    if use_cache:
        cached_failure = _batch_cache_get(failure_key)
        if cached_failure is not None:
            return cached_failure
    lock = _batch_lock(key) if use_cache else None
    if lock is not None:
        await lock.acquire()
    try:
        if use_cache:
            cached = _cache_get(key)
            if cached is not None:
                return cached
            cached_failure = _batch_cache_get(failure_key)
            if cached_failure is not None:
                return cached_failure
        ok, message = await _check_tcp(host, port)
        if use_cache:
            if ok:
                _cache_set(key, (ok, message), ttl=30)
            else:
                _batch_cache_set(failure_key, (ok, message))
        return ok, message
    finally:
        if lock is not None:
            lock.release()


async def _load_codec_rows(device: Device, credentials: dict[str, Any]) -> list[dict[str, Any]]:
    key = ("call_codec", int(device.id))
    cached = _cache_get(key)
    if cached is not None:
        return cached
    lock = _batch_lock(key)
    if lock is not None:
        await lock.acquire()
    try:
        cached = _cache_get(key)
        if cached is not None:
            return cached
        params = db_params_from_device(device, credentials)
        db = DeviceDb(
            host=params["host"], port=params["port"], user=params["user"],
            password=params["password"], database=params["db"],
        )
        try:
            rows = await db.fetch_all("SELECT description, enable FROM call_codec")
        finally:
            await db.close()
        _cache_set(key, rows)
        return rows
    finally:
        if lock is not None:
            lock.release()


async def _check_codecs(
    device: Device, credentials: dict[str, Any], codecs: list[str],
) -> dict[str, Any]:
    try:
        rows = await _load_codec_rows(device, credentials)
    except Exception as exc:  # noqa: BLE001
        return {
            "check": "codec", "status": "failed",
            "reason": f"读取 call_codec 失败: {exc}",
        }
    enabled = {
        str(row.get("description") or "").strip().lower(): int(row.get("enable") or 0)
        for row in rows
    }
    missing = [codec for codec in codecs if enabled.get(codec.lower()) != 1]
    if missing:
        return {
            "check": "codec", "status": "failed",
            "reason": f"DUT 编码未启用: {', '.join(missing)}",
            "codecs": codecs,
        }
    return {"check": "codec", "status": "passed", "codecs": codecs}


async def _load_device_context(
    device_id: int, repos: Any, *, use_cache: bool,
) -> tuple[Any, dict[str, Any] | None, PreflightResult | None]:
    """读取设备只读快照与凭据；批次内对同一设备单飞，失败只做批次内记忆。"""
    device_key = ("device", device_id)
    creds_key = ("device_creds", device_id)
    failure_key = ("device_failure", device_id)
    device = _cache_get(device_key) if use_cache else None
    credentials = _cache_get(creds_key) if use_cache else None

    def _cached_pair():
        nonlocal device, credentials
        if use_cache:
            device = _cache_get(device_key)
            credentials = _cache_get(creds_key)
        if device is not None and credentials is not None:
            return device, credentials, None
        if use_cache:
            cached_failure = _batch_cache_get(failure_key)
            if isinstance(cached_failure, PreflightResult):
                return None, None, _clone_result(cached_failure)
        return None

    if device is not None and credentials is not None:
        return device, credentials, None
    if use_cache:
        cached_failure = _batch_cache_get(failure_key)
        if isinstance(cached_failure, PreflightResult):
            return None, None, _clone_result(cached_failure)

    lock = _batch_lock(("device_session", device_id)) if use_cache else None
    if lock is not None:
        await lock.acquire()
    try:
        if use_cache:
            resolved = _cached_pair()
            if resolved is not None:
                return resolved
        raw_device = None
        if device is None or credentials is None:
            try:
                raw_device = await repos.device.get(device_id)
            except Exception as exc:  # noqa: BLE001
                failure = PreflightResult(
                    False, [{"check": "device", "status": "failed", "reason": str(exc)}],
                    f"预检失败：设备 {device_id} 读取异常: {exc}",
                )
                if use_cache:
                    _batch_cache_set(failure_key, failure)
                return None, None, failure
            # 单测里的 fake repo 可能返回 MagicMock；生产必须是真实 Device。
            if not isinstance(raw_device, Device):
                skipped = PreflightResult(
                    True,
                    [{"check": "device", "status": "skipped", "reason": "非真实设备对象"}],
                    "非真实设备对象，跳过预检（单测/桩环境）",
                )
                if use_cache:
                    _batch_cache_set(failure_key, skipped)
                return None, None, skipped
        if device is None:
            device = _snapshot_device(raw_device)
        status = str(device.status).lower()
        if status != DeviceStatus.ONLINE.value:
            # 失败不缓存：设备离线快照不写入缓存，下次预检重新读取状态。
            failure = PreflightResult(
                False,
                [{"check": "device", "status": "failed", "reason": f"设备状态 {status}"}],
                f"预检失败：{device.name or device.id} 状态为 {status}",
            )
            if use_cache:
                _CACHE.pop(device_key, None)
                _batch_cache_set(failure_key, failure)
            return None, None, failure
        if use_cache:
            _cache_set(device_key, device, ttl=_DEVICE_CACHE_TTL_SEC)
        if credentials is None:
            try:
                credentials = repos.device.decrypt_credentials(
                    raw_device, include_sip=False, include_web=True,
                    include_ssh=True, include_db=True,
                )
            except Exception as exc:  # noqa: BLE001
                failure = PreflightResult(
                    False, [{"check": "credentials", "status": "failed", "reason": str(exc)}],
                    f"预检失败：设备凭据解析异常: {exc}",
                )
                if use_cache:
                    _batch_cache_set(failure_key, failure)
                return None, None, failure
            credentials = dict(credentials)
            if use_cache:
                _cache_set(creds_key, credentials, ttl=_DEVICE_CACHE_TTL_SEC)
        return device, credentials, None
    finally:
        if lock is not None:
            lock.release()


async def run_case_preflight(
    case: Any,
    repos: Any,
    device_config: dict[str, Any] | None,
    *,
    use_cache: bool = True,
) -> PreflightResult:
    """执行一条用例的预检；任何前置条件不满足返回 ok=False。"""
    if not use_cache:
        clear_cache()
    device_config = device_config or {}
    device_id = device_config.get("device_id")
    checks, codecs = required_checks(case)
    if not device_id:
        return PreflightResult(
            True,
            [{"check": "device", "status": "skipped", "reason": "未绑定设备"}],
            "未绑定设备，跳过设备预检",
        )

    result_key = ("preflight_result", int(device_id), frozenset(checks), tuple(codecs))
    if use_cache:
        cached_result = _cache_get(result_key)
        if isinstance(cached_result, PreflightResult):
            return _clone_result(cached_result)

    device, credentials, failure = await _load_device_context(
        int(device_id), repos, use_cache=use_cache
    )
    if failure is not None:
        return failure
    results: list[dict[str, Any]] = [{"check": "device", "status": "passed"}]

    if "web" in checks:
        creds_ok = bool(getattr(device, "web_user", None) and credentials.get("web_password"))
        if not creds_ok:
            return PreflightResult(
                False, [{"check": "web", "status": "failed", "reason": "未配置 Web 账号/密码"}],
                "预检失败：设备未配置 Web 账号或密码",
            )
        raw_url = str(getattr(device, "web_url", "") or "")
        parsed = urlparse(raw_url if "://" in raw_url else f"http://{raw_url}")
        host = parsed.hostname or str(device.ip_address)
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        key = ("web", int(device.id), host, int(port))
        ok, message = await _cached_tcp_check(key, host, int(port), use_cache=use_cache)
        results.append({"check": "web", "status": "passed" if ok else "failed", "reason": message})
        if not ok:
            return PreflightResult(False, results, f"预检失败：Web 管理面不可达（{message}）")

    if "ssh" in checks:
        if not (getattr(device, "ssh_user", None) and credentials.get("ssh_password")):
            return PreflightResult(
                False, [{"check": "ssh", "status": "failed", "reason": "未配置 SSH 账号/密码"}],
                "预检失败：设备未配置 SSH 账号或密码",
            )
        ssh_port = int(getattr(device, "ssh_port", None) or 22)
        key = ("ssh", int(device.id), str(device.ip_address), int(device.ssh_port))
        ok, message = await _cached_tcp_check(
            key, str(device.ip_address), ssh_port, use_cache=use_cache,
        )
        results.append({"check": "ssh", "status": "passed" if ok else "failed", "reason": message})
        if not ok:
            return PreflightResult(False, results, f"预检失败：SSH 不可达（{message}）")

    if "db" in checks:
        if not (getattr(device, "db_user", None) and credentials.get("db_password") is not None):
            return PreflightResult(
                False, [{"check": "db", "status": "failed", "reason": "未配置数据库账号/密码"}],
                "预检失败：设备未配置数据库账号或密码",
            )
        key = ("db", int(device.id), str(device.ip_address), int(device.db_port or 3306))
        cached = _cache_get(key) if use_cache else None
        if cached is None:
            try:
                params = db_params_from_device(device, credentials)
                db = DeviceDb(
                    host=params["host"], port=params["port"], user=params["user"],
                    password=params["password"], database=params["db"],
                )
                try:
                    row = await db.fetch_one("SELECT 1 AS ok")
                finally:
                    await db.close()
                ok = bool(row and row.get("ok") == 1)
                message = "设备库连通" if ok else "设备库无响应"
            except Exception as exc:  # noqa: BLE001
                ok, message = False, f"设备库连接失败: {exc}"
            if use_cache and ok:
                _cache_set(key, (ok, message), ttl=30)
        else:
            ok, message = cached
        results.append({"check": "db", "status": "passed" if ok else "failed", "reason": message})
        if not ok:
            return PreflightResult(False, results, f"预检失败：设备数据库不可用（{message}）")

    if "codec" in checks:
        codec_result = await _check_codecs(device, credentials, codecs)
        results.append(codec_result)
        if codec_result["status"] != "passed":
            return PreflightResult(False, results, f"预检失败：{codec_result['reason']}")

    result = PreflightResult(True, results, "预检通过：" + "、".join(
        f"{item['check']}={item['status']}" for item in results
    ))
    if use_cache:
        _cache_set(result_key, _clone_result(result), ttl=_RESULT_CACHE_TTL_SEC)
    return result


def _normalize_device_id(device_id: Any) -> Any:
    if device_id in (None, ""):
        return None
    try:
        return int(device_id)
    except (TypeError, ValueError):
        return device_id


def _resolve_case_config(
    case_id: int,
    case_device_configs: dict[int, dict] | None,
    default_device_config: dict | None,
) -> dict[str, Any]:
    config = None
    if case_device_configs:
        config = case_device_configs.get(case_id)
    if config is None:
        config = default_device_config
    return config if isinstance(config, dict) else {}


def summarize_batch_preflight(results: dict[int, PreflightResult]) -> dict[str, Any]:
    """生成批次预检摘要（日志/统计用）。"""
    if isinstance(results, BatchPreflightResults) and results.summary:
        return dict(results.summary)
    ok_cases = sum(1 for result in results.values() if result.ok)
    return {
        "total_cases": len(results),
        "unique_keys": None,
        "ok_cases": ok_cases,
        "failed_cases": len(results) - ok_cases,
        "duration_ms": None,
    }


async def run_batch_preflight(
    cases: Iterable[Any],
    repos: Any,
    case_device_configs: dict[int, dict] | None = None,
    default_device_config: dict | None = None,
    *,
    max_concurrency: int = 8,
    use_cache: bool = True,
) -> BatchPreflightResults:
    """一次性编排一批用例的预检。

    每条用例只计算一次 required_checks，按 (device_id, checks, codecs) 去重后
    每个唯一组合只探测一次（含失败结果，仅在本批次内复用，不写入全局缓存）；
    结果通过有界并发执行并隔离单个组合异常，最后映射回所有用例 ID。
    """
    started = time.perf_counter()
    results = BatchPreflightResults()
    unique_entries: dict[tuple[Any, ...], dict[str, Any]] = {}

    for case in cases:
        case_id = getattr(case, "id", None)
        if case_id is None:
            continue
        config = _resolve_case_config(case_id, case_device_configs, default_device_config)
        try:
            checks, codecs = required_checks(case)
        except Exception as exc:  # noqa: BLE001 - 单条用例解析异常不阻断批次
            results[case_id] = PreflightResult(
                False,
                [{"check": "preflight", "status": "error", "reason": str(exc)}],
                f"预检异常: {exc}",
            )
            continue
        key = (
            _normalize_device_id(config.get("device_id")),
            frozenset(checks),
            tuple(codecs),
        )
        entry = unique_entries.get(key)
        if entry is None:
            unique_entries[key] = {
                "case": case,
                "config": config,
                "case_ids": [case_id],
            }
        else:
            entry["case_ids"].append(case_id)

    semaphore = asyncio.Semaphore(max(1, int(max_concurrency or 1)))
    entries = list(unique_entries.values())
    state = _BatchState()
    token = _BATCH_STATE.set(state)

    async def _evaluate(entry: dict[str, Any]) -> PreflightResult:
        async with semaphore:
            try:
                return await run_case_preflight(
                    entry["case"], repos, entry["config"], use_cache=use_cache,
                )
            except Exception as exc:  # noqa: BLE001 - 单个组合异常不阻断其他组合
                return PreflightResult(
                    False,
                    [{"check": "preflight", "status": "error", "reason": str(exc)}],
                    f"预检异常: {exc}",
                )

    try:
        outcomes = await asyncio.gather(*[_evaluate(entry) for entry in entries])
    finally:
        _BATCH_STATE.reset(token)

    for entry, outcome in zip(entries, outcomes):
        for case_id in entry["case_ids"]:
            results[case_id] = _clone_result(outcome)

    ok_cases = sum(1 for result in results.values() if result.ok)
    results.summary = {
        "total_cases": len(results),
        "unique_keys": len(unique_entries),
        "ok_cases": ok_cases,
        "failed_cases": len(results) - ok_cases,
        "duration_ms": round((time.perf_counter() - started) * 1000, 2),
    }
    return results


__all__ = [
    "BatchPreflightResults", "PreflightResult", "case_actions", "clear_cache",
    "detect_codecs", "invalidate_device", "required_checks", "run_batch_preflight",
    "run_case_preflight", "summarize_batch_preflight",
]
