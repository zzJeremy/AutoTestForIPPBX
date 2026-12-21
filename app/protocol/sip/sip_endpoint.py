"""
SIP Endpoint 生命周期管理

封装 pjsua2 Endpoint 单例的创建、配置、销毁与线程调度。
所有 PJSIP API 调用必须经此模块的 run_in_pjsip_thread 进入专用单线程 executor，
保证 PJSIP 线程安全。

线程注册策略（设计文档 P0-4）:
- executor 中每个 worker 线程首次执行 PJSIP 调用时自动注册
- 使用模块级常驻 pj_thread_desc 缓冲，进程生命周期内始终有效
- 已注册线程 ID 记录在 _registered_thread_ids，避免重复注册

依据: ADR-003 M1 Endpoint 生命周期
"""

import asyncio
import ctypes  # noqa: F401 — kept for potential future use
import enum
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable, TypeVar

logger = logging.getLogger(__name__)

# ---- 模块级常驻缓冲（设计文档 P0-4）----
# pj_thread_desc 需要在进程生命周期内始终有效，绝不能在栈上分配后随函数返回失效
# 使用模块级 ctypes 缓冲，进程退出前不销毁
# 每个注册线程需要独立的 thread_desc 和 thread_obj
_thread_local = threading.local()
_registered_thread_ids: set[int] = set()
_thread_descs: dict[int, tuple] = {}  # tid -> (desc_buffer, obj_buffer)
_thread_desc_lock = threading.Lock()

# 模块级全局状态：当前活跃的 Endpoint 引用
# 用于 run_in_pjsip_thread 的线程注册，避免闭包捕获 SipEndpoint 实例
# 导致 GC 析构时序问题
_current_endpoint_state = {"ep": None, "mock_mode": True}

# pjsua2 可选依赖
_HAS_PJSUA2 = False
try:
    import pjsua2  # noqa: F401
    _HAS_PJSUA2 = True
except (ImportError, Exception):
    pjsua2 = None  # type: ignore

# pjsua2 SWIG 包装"永生"注册表。
#
# 本项目的内存策略：所有 pjsua2 Account/Call 包装一律 thisown=0，
# C++ 对象由 pjsua 库在 hangup/acc_del/libDestroy 时确定性释放；
# Python 侧代理对象的 C++ 析构函数（__swig_destroy__）绝不执行——
# 因为 pjlib 断言析构必须在已注册线程执行，任意线程（GC 主线程）
# 析构会触发 pjlib assert/segfault（2026-11-25 集成测试间歇
# exit 139 "Garbage-collecting" 实证）。
#
# 但 SWIG director 回调类（_MyCall/_PjsipAccountProxy 等）与 C++
# 对象的生命周期有隐式耦合：GC 回收代理仍可能触碰已释放/存活的
# C++ 状态。治本：把每个创建出的 pjsua2 代理放进永不释放的注册表，
# 让 GC 永远不回收它们。代价是少量代理对象常驻（每 call/account
# 数百字节），C++ 侧内存仍由 pjsua 生命周期管理，进程结束统一归还。
_PJSUA2_KEEPALIVE: list = []

# ---- R-01-A: 观测指标 + 软上限（只告警置位，绝不淘汰/删除对象）----
# 设计见 docs/design/risk-remediation-plan-20261215.md §1.3。
# 任何单对象 LRU/逐条淘汰都会破坏 C++→Python director 绑定或触发
# 非 pjsip 线程 GC 析构（INFRA-002），因此这里只统计与请求进程级回收。
_KEEPALIVE_LOCK = threading.Lock()
_KEEPALIVE_BY_TYPE: dict[str, int] = {}
_KEEPALIVE_CALLS_REGISTERED = 0
_KEEPALIVE_GENERATION = 0
_KEEPALIVE_RECYCLE_REQUESTED = False
_KEEPALIVE_RECYCLE_REASON: str | None = None
_PROCESS_START_MONOTONIC = time.monotonic()

_DEFAULT_MAX_KEEPALIVE = 50000
_DEFAULT_MAX_RSS_MB = 1536
_DEFAULT_RECYCLE_AFTER_CALLS = 20000
_DEFAULT_IDLE_RECYCLE_SECONDS = 300.0
_DEFAULT_RECYCLE_CHECK_SECONDS = 60.0


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except (TypeError, ValueError):
        return default
    return value if value >= 0 else default


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw.strip())
    except (TypeError, ValueError):
        return default
    return value if value >= 0 else default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    return default


def keepalive_thresholds() -> dict:
    """读取 R-01-A 环境变量阈值（每次调用动态读取，便于运维热改测试）。"""
    return {
        "max_keepalive": _env_int("IPPBX_PJSUA2_MAX_KEEPALIVE", _DEFAULT_MAX_KEEPALIVE),
        "max_rss_mb": _env_int("IPPBX_PJSUA2_MAX_RSS_MB", _DEFAULT_MAX_RSS_MB),
        "recycle_after_calls": _env_int(
            "IPPBX_PJSUA2_RECYCLE_AFTER_CALLS", _DEFAULT_RECYCLE_AFTER_CALLS
        ),
        "idle_recycle_seconds": _env_float(
            "IPPBX_PJSUA2_IDLE_RECYCLE_SECONDS", _DEFAULT_IDLE_RECYCLE_SECONDS
        ),
        "recycle_enabled": _env_bool("IPPBX_PJSUA2_RECYCLE_ENABLED", True),
        "recycle_check_seconds": _env_float(
            "IPPBX_PJSUA2_RECYCLE_CHECK_SECONDS", _DEFAULT_RECYCLE_CHECK_SECONDS
        ),
    }


def _read_rss_bytes(proc_status_path: str = "/proc/self/status") -> int:
    """读取进程常驻内存（VmRSS），不可用时返回 0。"""
    try:
        with open(proc_status_path, encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    parts = line.split()
                    if len(parts) >= 2:
                        return max(0, int(parts[1])) * 1024
    except (OSError, ValueError):
        pass
    return 0


def _keepalive_type(obj, tag: str | None = None) -> str:
    if tag:
        return str(tag)
    return type(obj).__name__


def _is_call_type(kind: str) -> bool:
    return "call" in kind.lower()


def _bump_keepalive_generation() -> int:
    global _KEEPALIVE_GENERATION
    with _KEEPALIVE_LOCK:
        _KEEPALIVE_GENERATION += 1
        return _KEEPALIVE_GENERATION


def pjsua2_keepalive(obj, tag: str | None = None) -> None:
    """注册 pjsua2 SWIG 包装为永生引用，禁止 GC 回收（见模块头注释）。

    R-01-A：附带计数与软阈值检测。`tag` 可显式指定类型名，缺省取
    `type(obj).__name__`。超过阈值只置位回收请求并告警一次，
    **绝不删除或淘汰任何对象**（对象仍保留在本注册表中）。
    """
    global _KEEPALIVE_CALLS_REGISTERED
    kind = _keepalive_type(obj, tag)
    with _KEEPALIVE_LOCK:
        _PJSUA2_KEEPALIVE.append(obj)
        _KEEPALIVE_BY_TYPE[kind] = _KEEPALIVE_BY_TYPE.get(kind, 0) + 1
        if _is_call_type(kind):
            _KEEPALIVE_CALLS_REGISTERED += 1
    check_keepalive_thresholds()


def keepalive_stats() -> dict:
    """只读快照：注册表计数、类型分布、RSS、代际、阈值与回收请求状态。"""
    thresholds = keepalive_thresholds()
    rss_bytes = _read_rss_bytes()
    with _KEEPALIVE_LOCK:
        count = len(_PJSUA2_KEEPALIVE)
        by_type = dict(_KEEPALIVE_BY_TYPE)
        calls_registered = _KEEPALIVE_CALLS_REGISTERED
        generation = _KEEPALIVE_GENERATION
        recycle_requested = _KEEPALIVE_RECYCLE_REQUESTED
        recycle_reason = _KEEPALIVE_RECYCLE_REASON
    return {
        "count": count,
        "by_type": by_type,
        "calls_registered": calls_registered,
        "generation": generation,
        "rss_bytes": rss_bytes,
        "rss_mb": round(rss_bytes / (1024 * 1024), 3),
        "uptime_seconds": round(max(0.0, time.monotonic() - _PROCESS_START_MONOTONIC), 3),
        "thresholds": thresholds,
        "recycle_requested": recycle_requested,
        "recycle_reason": recycle_reason,
    }


def check_keepalive_thresholds() -> str | None:
    """软阈值检查：超限时置位 recycle_requested 并 WARNING 一次（不删对象）。

    返回当前生效的回收原因（已请求但未 consume 时返回既有原因），
    未触发/已禁用时返回 None。
    """
    global _KEEPALIVE_RECYCLE_REQUESTED, _KEEPALIVE_RECYCLE_REASON
    stats = keepalive_stats()
    thresholds = stats["thresholds"]
    if not thresholds["recycle_enabled"]:
        return None
    reason = None
    if stats["count"] >= thresholds["max_keepalive"]:
        reason = f"keepalive_count={stats['count']}>={thresholds['max_keepalive']}"
    elif stats["rss_bytes"] >= thresholds["max_rss_mb"] * 1024 * 1024:
        reason = (
            f"rss_bytes={stats['rss_bytes']}>={thresholds['max_rss_mb'] * 1024 * 1024}"
        )
    elif stats["calls_registered"] >= thresholds["recycle_after_calls"]:
        reason = (
            f"calls_registered={stats['calls_registered']}>="
            f"{thresholds['recycle_after_calls']}"
        )
    if reason is None:
        with _KEEPALIVE_LOCK:
            return _KEEPALIVE_RECYCLE_REASON if _KEEPALIVE_RECYCLE_REQUESTED else None
    newly_requested = False
    with _KEEPALIVE_LOCK:
        if not _KEEPALIVE_RECYCLE_REQUESTED:
            _KEEPALIVE_RECYCLE_REQUESTED = True
            _KEEPALIVE_RECYCLE_REASON = reason
            newly_requested = True
        effective = _KEEPALIVE_RECYCLE_REASON
    if newly_requested:
        logger.warning(
            "pjsua2 keepalive soft threshold reached: reason=%s count=%d "
            "rss_bytes=%d generation=%d thresholds=%s; recycle requested "
            "(soft limit only, no objects evicted)",
            effective,
            stats["count"],
            stats["rss_bytes"],
            stats["generation"],
            thresholds,
        )
    return effective


def endpoint_recycle_requested() -> bool:
    with _KEEPALIVE_LOCK:
        return _KEEPALIVE_RECYCLE_REQUESTED


def consume_recycle_request() -> str | None:
    """读取并清除回收请求（供 SipManager 在真正执行回收时调用）。"""
    global _KEEPALIVE_RECYCLE_REQUESTED, _KEEPALIVE_RECYCLE_REASON
    with _KEEPALIVE_LOCK:
        if not _KEEPALIVE_RECYCLE_REQUESTED:
            return None
        reason = _KEEPALIVE_RECYCLE_REASON
        _KEEPALIVE_RECYCLE_REQUESTED = False
        _KEEPALIVE_RECYCLE_REASON = None
        return reason


def reset_keepalive_recycle_request() -> None:
    """仅清除回收请求位与原因（测试/运维复位用，不触碰对象列表）。"""
    global _KEEPALIVE_RECYCLE_REQUESTED, _KEEPALIVE_RECYCLE_REASON
    with _KEEPALIVE_LOCK:
        _KEEPALIVE_RECYCLE_REQUESTED = False
        _KEEPALIVE_RECYCLE_REASON = None


def _reset_keepalive_state_for_tests() -> None:
    """复位计数/代际/请求状态；不主动清空对象列表（避免破坏 GC 安全）。

    测试应同时用 monkeypatch 替换 `_PJSUA2_KEEPALIVE` 为独立列表。
    """
    global _KEEPALIVE_CALLS_REGISTERED, _KEEPALIVE_GENERATION
    global _KEEPALIVE_RECYCLE_REQUESTED, _KEEPALIVE_RECYCLE_REASON
    with _KEEPALIVE_LOCK:
        _KEEPALIVE_BY_TYPE.clear()
        _KEEPALIVE_CALLS_REGISTERED = 0
        _KEEPALIVE_GENERATION = 0
        _KEEPALIVE_RECYCLE_REQUESTED = False
        _KEEPALIVE_RECYCLE_REASON = None

T = TypeVar("T")


def ensure_mock_plugins_allowed() -> None:
    """Reject synthetic SIP behavior unless mock plugins are explicitly enabled.

    Production defaults to ``allow_mock_plugins=False``.  Keeping this guard in
    one helper lets endpoint creation, injected endpoints, and media operations
    fail closed instead of reporting synthetic success.
    """
    from app.config import get_settings

    if not getattr(get_settings(), "allow_mock_plugins", False):
        raise RuntimeError(
            "mock plugins are disabled (allow_mock_plugins=False). "
            "Real SIP endpoints cannot be created; set "
            "IPPBX_ALLOW_MOCK_PLUGINS=true only for local or unit-test usage."
        )


def endpoint_is_alive(endpoint) -> bool:
    """Endpoint 是否仍可安全访问 pjsua2（INFRA-002 守卫，SipCall/SipUserAgent 共用）。

    pjsua2 内部 SIP 工作线程上的回调只判断 Endpoint 是否 RUNNING；mock 模式视为存活。
    """
    if endpoint is None:
        return False
    if endpoint.mock_mode:
        return True
    return getattr(endpoint, "state", None) == EndpointState.RUNNING


def resolve_loop(holder) -> asyncio.AbstractEventLoop | None:
    """取 holder._loop（已关闭/缺失时回退当前 running loop），SipCall/SipUserAgent 共用。"""
    loop = getattr(holder, "_loop", None)
    if loop is not None and not loop.is_closed():
        return loop
    try:
        loop = asyncio.get_running_loop()
        holder._loop = loop
        return loop
    except RuntimeError:
        return None


def _ensure_thread_registered(ep) -> None:
    """确保当前线程已向 PJSIP 注册（设计文档 P0-4）

    每个 executor worker 线程首次调用 PJSIP 时自动注册。
    PJSIP 2.17 的 libRegisterThread(name) 只接受一个 name 参数。

    Args:
        ep: pjsua2.Endpoint 实例
    """
    tid = threading.get_ident()
    if tid in _registered_thread_ids:
        return

    with _thread_desc_lock:
        # Double-check after acquiring lock
        if tid in _registered_thread_ids:
            return

        thread_name = f"pjsip-worker-{tid}"
        try:
            ep.libRegisterThread(thread_name)
            _registered_thread_ids.add(tid)
            logger.info(f"PJSIP thread registered: tid={tid}, name={thread_name}")
        except Exception as e:
            logger.warning(f"libRegisterThread failed for tid={tid}: {e}")
            raise


def _cleanup_thread_registration() -> None:
    """清理线程注册状态（下次 start 时重新注册）"""
    with _thread_desc_lock:
        _registered_thread_ids.clear()
        _thread_descs.clear()


def _is_registered_pjsip_thread() -> bool:
    """当前线程是否已向 PJSIP 注册（用于 GC 安全判断）

    若已注册，可在本线程安全执行 pjsua2 C++ 析构；
    若未注册（如 asyncio 事件循环线程），则禁止调用 pjlib 析构，
    避免 os_core_unix.c:975 / pjsua_call.c:2739 线程断言崩溃（INFRA-002）。
    """
    return threading.get_ident() in _registered_thread_ids


class EndpointState(str, enum.Enum):
    """Endpoint 状态机"""
    UNINITIALIZED = "uninitialized"
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    STOPPED = "stopped"
    ERROR = "error"


@dataclass
class EndpointConfig:
    """Endpoint 配置

    所有字段有默认值，可按需覆盖。
    """
    log_level: int = 4
    log_console_level: int = 3
    clock_rate: int = 16000
    snd_clock_rate: int = 16000
    has_video: bool = False         # OCR blocker #1: 显式赋值
    null_audio_device: bool = True  # 服务器环境无音频设备
    udp_port: int = 0               # 0 = 随机
    tls_port: int | None = None


class SipEndpoint:
    """
    pjsua2 Endpoint 单例管理器。

    职责:
    - 创建/销毁 pjsua2 Endpoint
    - 提供 run_in_pjsip_thread 线程调度
    - 管理 mock 模式开关

    依据: ADR-003 M1 Endpoint 生命周期
    """

    # 类级单例
    _instance: "SipEndpoint | None" = None
    # OCR-SIP-M10 修复：在类定义时创建锁，避免惰性创建竞争条件
    _instance_lock: asyncio.Lock = asyncio.Lock()

    # 默认单线程 executor — PJSIP 要求所有 API 调用在同一线程执行
    _default_executor: ThreadPoolExecutor = ThreadPoolExecutor(
        max_workers=1, thread_name_prefix="pjsip-worker"
    )

    def __init__(self, mock_mode: bool = False, thread_pool_size: int = 1):
        self._mock_mode = mock_mode
        self._state = EndpointState.UNINITIALIZED
        self._ep = None  # pjsua2.Endpoint 实例
        self._has_video = False
        # 根据配置创建线程池（设计文档 §19.4: 默认单线程最安全）
        if thread_pool_size > 1:
            self._executor: ThreadPoolExecutor = ThreadPoolExecutor(
                max_workers=thread_pool_size, thread_name_prefix="pjsip-worker"
            )
            logger.info(f"PJSIP thread pool created with {thread_pool_size} workers")
        else:
            self._executor = self._default_executor

    def __del__(self):
        """防止 SWIG 析构函数在未注册线程上触发 pjlib 崩溃

        pjsua2 Endpoint 的 __swig_destroy__ 会调用 pjlib 函数，
        如果 Python GC 在非 PJSIP 线程上运行析构，会触发断言崩溃。
        """
        if self._ep is not None:
            try:
                self._ep.thisown = 0
            except Exception:
                pass

    @property
    def mock_mode(self) -> bool:
        """是否为 mock 模式"""
        return self._mock_mode

    @property
    def has_video(self) -> bool:
        """Whether video was enabled in the active EndpointConfig."""
        return self._has_video

    @property
    def state(self) -> EndpointState:
        """当前 Endpoint 状态"""
        return self._state

    def keepalive_stats(self) -> dict:
        """当前进程 pjsua2 永生注册表只读快照（R-01-A）。"""
        return keepalive_stats()

    async def start(self, config: EndpointConfig) -> None:
        """初始化 pjsua2 Endpoint

        顺序: libCreate → libInit → transportCreate → libStart → setNullDev
        所有 pjsua2 调用通过 run_in_pjsip_thread。

        幂等: 已 RUNNING 时直接返回。

        Raises:
            RuntimeError: 初始化失败时
        """
        if self._state == EndpointState.RUNNING:
            logger.warning("Endpoint already running, skipping start()")
            return

        if self._state == EndpointState.STARTING:
            raise RuntimeError("Endpoint is already starting")

        self._state = EndpointState.STARTING

        try:
            if self._mock_mode:
                # Mock 模式: 仅切换状态
                ensure_mock_plugins_allowed()
                self._has_video = bool(config.has_video)
                self._state = EndpointState.RUNNING
                _current_endpoint_state["mock_mode"] = True
                _bump_keepalive_generation()
                logger.info("[MOCK] PJSIP Endpoint started")
                return

            if pjsua2 is None:
                raise RuntimeError("pjsua2 not available")

            # 创建 Endpoint 实例
            ep = pjsua2.Endpoint()

            # 配置
            ep_cfg = pjsua2.EpConfig()

            # 媒体配置 — OCR blocker #1: 显式赋值 hasVideo
            media_cfg = ep_cfg.medConfig
            media_cfg.hasVideo = config.has_video
            media_cfg.hasIoQueue = True
            media_cfg.clockRate = config.clock_rate
            media_cfg.sndClockRate = config.snd_clock_rate

            # 日志配置
            ep_cfg.logConfig.level = config.log_level
            ep_cfg.logConfig.consoleLevel = config.log_console_level

            # libCreate → libInit
            await self.run_in_pjsip_thread(ep.libCreate)
            await self.run_in_pjsip_thread(ep.libInit, ep_cfg)

            # 创建 UDP 传输
            tp_cfg = pjsua2.TransportConfig()
            tp_cfg.port = config.udp_port
            await self.run_in_pjsip_thread(
                ep.transportCreate, pjsua2.PJSIP_TRANSPORT_UDP, tp_cfg
            )

            # 可选 TLS 传输
            if config.tls_port is not None:
                tls_cfg = pjsua2.TransportConfig()
                tls_cfg.port = config.tls_port
                await self.run_in_pjsip_thread(
                    ep.transportCreate, pjsua2.PJSIP_TRANSPORT_TLS, tls_cfg
                )

            # libStart
            await self.run_in_pjsip_thread(ep.libStart)

            # 设置 null audio device（服务器环境无音频设备）
            if config.null_audio_device:
                await self.run_in_pjsip_thread(ep.audDevManager().setNullDev)

            self._ep = ep
            self._has_video = bool(config.has_video)
            self._state = EndpointState.RUNNING
            # 更新模块级全局状态
            _current_endpoint_state["ep"] = ep
            _current_endpoint_state["mock_mode"] = False
            _bump_keepalive_generation()
            logger.info("PJSIP Endpoint started")

        except Exception as e:
            self._state = EndpointState.ERROR
            logger.error(f"Failed to start PJSIP Endpoint: {e}")
            raise RuntimeError(f"Failed to start PJSIP Endpoint: {e}") from e

    async def stop(self) -> None:
        """销毁 pjsua2 Endpoint

        顺序: libStopWorkerThreads → libDestroy
        幂等: 非 RUNNING 状态直接返回。
        异常时记录日志但不抛出（关闭路径必须完成）。
        """
        if self._state != EndpointState.RUNNING:
            logger.debug(f"Endpoint not running (state={self._state}), stop() skipped")
            return

        self._state = EndpointState.STOPPING

        if self._mock_mode:
            # Mock 模式: 仅切换状态
            self._state = EndpointState.STOPPED
            self._has_video = False
            _bump_keepalive_generation()
            logger.info("[MOCK] PJSIP Endpoint stopped")
            # 清空单例引用
            SipEndpoint._instance = None
            # 清理线程注册状态
            _cleanup_thread_registration()
            return

        if self._ep is not None and self._ep != "mock":
            ep = self._ep  # 保存引用，libDestroy 后 self._ep 变无效
            try:
                # 使用 run_in_pjsip_thread 确保线程已注册（与 start() 一致）
                await self.run_in_pjsip_thread(ep.libStopWorkerThreads)
            except Exception as e:
                logger.error(f"Error in libStopWorkerThreads: {e}")

            # 排空 executor：等待 pjsip 线程上仍在排队的回调/命令执行完毕，
            # 避免 libDestroy 后仍有任务在 "unknown" 线程调用 pjlib →
            # os_core_unix.c:975 pj_thread_this 断言（INFRA-002）。
            await self._drain_executor()

            try:
                await self.run_in_pjsip_thread(ep.libDestroy)
            except Exception as e:
                logger.error(f"Error in libDestroy: {e}")

            # 防止 SWIG 析构函数在未注册线程上触发 pjlib 崩溃
            # libDestroy 已清理 pjsua2 库，__swig_destroy__ 再次调用会 abort
            try:
                ep.thisown = 0
            except Exception:
                pass

        self._ep = None
        self._has_video = False
        self._state = EndpointState.STOPPED
        # 清空单例引用
        SipEndpoint._instance = None
        # 清理模块级全局状态
        _current_endpoint_state["ep"] = None
        _current_endpoint_state["mock_mode"] = True
        # 关键：libDestroy 完成且 executor 已排空后，才清理线程注册表，
        # 否则仍在排队的回调会在 "unknown" 线程触发 pj_thread_this 断言。
        _cleanup_thread_registration()
        _bump_keepalive_generation()
        logger.info("PJSIP Endpoint stopped")

    async def _drain_executor(self) -> None:
        """排空 pjsip executor 上排队的任务

        在 libDestroy 之前调用，确保所有经 run_in_pjsip_thread 提交、
        但尚未执行的回调（注册状态、呼叫状态等）先执行完，避免它们在
        线程注册表被清空后于 "unknown" 线程触碰 pjlib 而断言崩溃
        （INFRA-002）。
        """
        try:
            executor = self._executor if not self._mock_mode else None
            if executor is None:
                return
            # 提交一个 sentinel 任务，它会在队列中所有先前任务之后执行，
            # 从而自然形成"排空"屏障。
            loop = asyncio.get_running_loop()
            await loop.run_in_executor(executor, lambda: None)
            # 给 pjsua2 内部 worker 线程一点时间回发迟到回调
            await asyncio.sleep(0.2)
        except Exception as e:
            logger.warning(f"_drain_executor error (ignored): {e}")

    async def run_in_pjsip_thread(self, fn: Callable[..., T], *args, **kwargs) -> T:
        """在 PJSIP 专用线程中执行函数

        每个 executor worker 线程首次调用时自动注册到 PJSIP（设计文档 P0-4）。
        使用模块级常驻 pj_thread_desc 缓冲，避免 unknown-thread 崩溃。

        Args:
            fn: 要执行的函数
            *args: 位置参数
            **kwargs: 关键字参数

        Returns:
            fn 的返回值

        Raises:
            RuntimeError: pjsua2.Error 时转换
        """
        loop = asyncio.get_running_loop()

        if self._mock_mode:
            ensure_mock_plugins_allowed()
            # Mock 模式: 使用默认 executor，不依赖 pjsua2
            executor = None
        else:
            executor = self._executor

        try:
            # 直接使用 fn，线程注册在 worker 线程中通过 _ensure_thread_registered 完成
            # 避免 functools.wraps/partial 在 GC 时触发 pjsua2 析构
            # partial 仅捕获 fn 和参数，不捕获 self
            def _safe_call():
                # 使用模块级全局状态进行线程注册
                ep = _current_endpoint_state["ep"]
                mock = _current_endpoint_state["mock_mode"]
                if ep is not None and not mock:
                    _ensure_thread_registered(ep)
                return fn(*args, **kwargs)

            return await loop.run_in_executor(executor, _safe_call)
        except Exception as e:
            # 捕获 pjsua2.Error 转为 RuntimeError
            if pjsua2 is not None and isinstance(e, pjsua2.Error):
                raise RuntimeError(f"PJSIP error: {e}") from e
            raise

    @classmethod
    async def get_instance(cls, config: EndpointConfig | None = None, thread_pool_size: int = 1) -> "SipEndpoint":
        """获取 Endpoint 单例

        首次调用创建实例并 start(config)。
        后续调用返回同一实例。
        并发调用串行化（asyncio.Lock）。
        如果实例处于 STOPPED/ERROR 状态，重新创建。

        Args:
            config: Endpoint 配置，首次调用时必须提供
            thread_pool_size: PJSIP 线程池大小，默认 1（单线程）

        Returns:
            SipEndpoint 单例

        Raises:
            ValueError: 首次调用未提供 config
        """
        async with cls._instance_lock:
            # 检查现有实例状态
            if cls._instance is not None:
                if cls._instance.state in (EndpointState.STOPPED, EndpointState.ERROR):
                    logger.info("Endpoint in terminal state, re-creating")
                    cls._instance = None
                else:
                    return cls._instance

            if config is None:
                raise ValueError("EndpointConfig required for first get_instance() call")

            # 确定 mock 模式（fail-closed：默认禁止隐式 mock）
            mock_mode = not _HAS_PJSUA2
            if mock_mode:
                ensure_mock_plugins_allowed()
            logger.info(f"Creating SipEndpoint: _HAS_PJSUA2={_HAS_PJSUA2}, mock_mode={mock_mode}")
            instance = cls(mock_mode=mock_mode, thread_pool_size=thread_pool_size)
            await instance.start(config)
            cls._instance = instance
            return instance
