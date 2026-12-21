"""
Celery 测试任务
支持从数据库读取测试用例并持久化结果
"""

import asyncio
import copy
import inspect
import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ResourceBusyError
from app.models.test_case import TestCase
from app.models.test_execution import ExecutionStatus
from app.repositories import Repositories
from app.workers.celery_app import app

logger = logging.getLogger(__name__)


_SNAPSHOT_SERVICE_NAME = "worker"
_SNAPSHOT_MIN_INTERVAL_SECONDS = 1.0
_snapshot_lock = threading.Lock()
_last_snapshot_monotonic = 0.0


def _write_metrics_snapshot(*, force: bool = False) -> Optional[str]:
    """把 worker 进程指标原子写入快照目录；未配置/失败时静默降级。"""
    global _last_snapshot_monotonic
    try:
        from app.config import get_settings
        from app.core.metrics import resolve_snapshot_dir

        settings = get_settings()
        directory = resolve_snapshot_dir(getattr(settings, "metrics_snapshot_dir", ""))
        if not directory:
            return None
        now = time.monotonic()
        with _snapshot_lock:
            if not force and now - _last_snapshot_monotonic < _SNAPSHOT_MIN_INTERVAL_SECONDS:
                return None
            _last_snapshot_monotonic = now
        from app.core.metrics import get_metrics, snapshot_path

        path = snapshot_path(directory, _SNAPSHOT_SERVICE_NAME)
        get_metrics().write_snapshot(path, _SNAPSHOT_SERVICE_NAME)
        return str(path)
    except Exception:
        logger.debug("metrics: snapshot write failed", exc_info=True)
        return None


def _configure_worker_tracing() -> None:
    """按应用配置启用/关闭 worker 追踪（关闭时 trace_span 为 no-op）。"""
    try:
        from app.config import get_settings
        from app.core import tracing

        settings = get_settings()
        enabled = bool(getattr(settings, "tracing_enabled", False))
        log_path = getattr(settings, "trace_log_path", "")
        log_path = log_path.strip() if isinstance(log_path, str) else ""
        if enabled and not log_path:
            data_dir = getattr(settings, "data_dir", "")
            if isinstance(data_dir, str) and data_dir.strip():
                log_path = str(Path(data_dir.strip()) / "logs" / "traces.jsonl")
        tracing.configure_tracing(enabled=enabled, log_path=log_path, service_name="worker")
    except Exception:
        logger.debug("tracing: worker configure failed", exc_info=True)


def _inc_case_metric(status) -> None:
    """用例完成计数；指标不可用时静默降级，绝不影响执行。"""
    try:
        from app.core.metrics import get_metrics

        get_metrics().inc_execution_case(status)
        _write_metrics_snapshot()
    except Exception:
        logger.debug("metrics: inc_execution_case failed", exc_info=True)


def _inc_execution_metric(status) -> None:
    """执行收敛计数；指标不可用时静默降级，绝不影响执行。"""
    try:
        from app.core.metrics import get_metrics

        get_metrics().inc_execution(status)
        _write_metrics_snapshot(force=True)
    except Exception:
        logger.debug("metrics: inc_execution failed", exc_info=True)


def _result_metric_status(result):
    """提取用例结果的指标状态；异常对象按 error 记录，其余由采集器归一化。"""
    if isinstance(result, BaseException):
        return "error"
    return getattr(result, "status", None)


# FUNC-031/PERF-003：Celery prefork 子进程内复用一个长生命周期 event loop。
#
# 旧实现每个任务都 asyncio.new_event_loop() + close()。这会在 16 并发下反复
# 创建/销毁 loop，并让模块级 asyncio 原语（锁、连接池）反复重新绑定；这也是
# 过去必须使用 NullPool 的原因。prefork worker 每个子进程同一时刻只处理一个
# 任务，因此进程级复用一个 loop 是安全的；任务失败不会关闭 loop。
_worker_loop: asyncio.AbstractEventLoop | None = None
_worker_loop_lock = threading.Lock()


def _get_worker_loop() -> asyncio.AbstractEventLoop:
    """返回当前 worker 进程的长生命周期 event loop（惰性创建）。"""
    global _worker_loop
    loop = _worker_loop
    if loop is None or loop.is_closed():
        with _worker_loop_lock:
            if _worker_loop is None or _worker_loop.is_closed():
                _worker_loop = asyncio.new_event_loop()
                asyncio.set_event_loop(_worker_loop)
            loop = _worker_loop
    return loop


def run_async(coro):
    """在 Celery Worker 中运行异步代码（复用进程级 loop）。"""
    loop = _get_worker_loop()
    if loop.is_running():
        raise RuntimeError(
            "run_async 不能在已运行的 worker event loop 内调用："
            "Celery 同步任务应只从任务入口调用一次"
        )
    return loop.run_until_complete(coro)


# FUNC-014 修复：Celery worker 复用全局 engine，避免每次任务都
# create_async_engine 导致连接泄露。engine 在进程内 lazy 初始化一次，
# 由 _ensure_worker_engine() 保证只创建一次。
_worker_engine = None
_worker_session_factory = None
_worker_engine_lock = asyncio.Lock()


async def _ensure_worker_engine():
    """初始化 worker 进程级 async engine / session factory（单例）。

    FUNC-031 修复：Celery prefork worker 早期实现 run_async() 每次任务创建新
    event loop，连接池中的 asyncpg 连接会绑定到首次创建它的 loop，后续任务
    用新 loop 复用旧连接会报 "Task got Future attached to a different loop"。

    演进（PERF-003）：run_async 现在复用进程级长生命周期 loop，跨 loop 复用
    的根因已消除；但 worker 仍保留 NullPool，避免 16 个 prefork 子进程各自
    持有连接池把 PostgreSQL 连接数顶满（API 侧已使用 20+40 池）。若后续把
    worker 并发降下来，可再评估小容量池（pool_size=2）。
    """
    global _worker_engine, _worker_session_factory
    if _worker_session_factory is not None:
        return _worker_session_factory

    async with _worker_engine_lock:
        if _worker_session_factory is not None:
            return _worker_session_factory

        from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
        from sqlalchemy.pool import NullPool

        from app.config import get_settings
        settings = get_settings()
        if not settings.database_url:
            raise RuntimeError("database_url not configured")

        _worker_engine = create_async_engine(
            settings.database_url,
            poolclass=NullPool,  # 连接预算保护（见上方说明）
        )
        _worker_session_factory = async_sessionmaker(
            _worker_engine, class_=AsyncSession, expire_on_commit=False
        )
        logger.info("Celery worker async engine initialized (NullPool, singleton)")
        return _worker_session_factory


async def _get_db_session() -> AsyncSession:
    """获取数据库 session（FUNC-014 修复：复用全局 engine）

    调用方负责在 finally 中 close session；事务由调用方控制
    （test suite 完成后 commit，异常时 rollback）。
    """
    factory = await _ensure_worker_engine()
    session = factory()
    return session


async def _get_case_db_session() -> AsyncSession:
    """为单个并发用例创建独立 DB session，隔离 flush/query 事务。"""
    return await _get_db_session()


async def _load_test_case(repos: Repositories, case_id: int) -> Optional[TestCase]:
    """从数据库加载测试用例"""
    return await repos.test_case.get(case_id)


@app.task(bind=True, name="app.workers.test_tasks.execute_test_suite")
def execute_test_suite(
    self,
    execution_id: int,
    test_case_ids: list[int],
    device_config: Optional[dict] = None,
):
    """
    执行测试套件

    Args:
        execution_id: 执行记录 ID
        test_case_ids: 测试用例 ID 列表
        device_config: 设备配置
    """
    return run_async(
        _execute_test_suite_async(execution_id, test_case_ids, device_config)
    )


@dataclass
class _SuiteCounts:
    """一次批量执行的计数"""

    passed: int = 0
    failed: int = 0
    errors: int = 0
    skipped: int = 0
    inconclusive: int = 0

    def add_status(self, status) -> None:
        """按单个用例的最终状态计数；异常或未知状态计为 error。"""
        if status == "passed":
            self.passed += 1
        elif status == "failed":
            self.failed += 1
        elif status == "skipped":
            self.skipped += 1
        elif status == "inconclusive":
            # 执行完成但关键判据无证据：不能算通过，也不能静默算跳过。
            self.inconclusive += 1
        else:
            self.errors += 1

    def add(self, result) -> None:
        """按执行器返回的结果计数；异常或没有 status 的返回值计为 error"""
        status = getattr(result, "status", None) if not isinstance(result, BaseException) else None
        self.add_status(status)

    @property
    def all_ok(self) -> bool:
        # 没有任何用例真正通过（例如全部被跳过/证据不足）时不判为 PASSED，避免"全绿"假象
        return (
            self.failed == 0
            and self.errors == 0
            and self.inconclusive == 0
            and self.passed > 0
        )


def _counts_from_execution(execution, resume_from: int) -> _SuiteCounts:
    """恢复已持久化的累计计数；旧数据没有计数时从零开始。"""
    if resume_from <= 0:
        return _SuiteCounts()
    return _SuiteCounts(
        passed=int(getattr(execution, "passed_count", 0) or 0),
        failed=int(getattr(execution, "failed_count", 0) or 0),
        errors=int(getattr(execution, "error_count", 0) or 0),
        skipped=int(getattr(execution, "skipped_count", 0) or 0),
        inconclusive=int(getattr(execution, "inconclusive_count", 0) or 0),
    )


def _counts_payload(counts: _SuiteCounts, total: int) -> dict:
    """任务返回值/事件共用的计数字段。"""
    return {
        "passed": counts.passed,
        "failed": counts.failed,
        "errors": counts.errors,
        "skipped": counts.skipped,
        "total": total,
    }


def _paused_result(execution_id: int, counts: _SuiteCounts, total: int, resume_from: int) -> dict:
    return {
        "execution_id": execution_id,
        "status": ExecutionStatus.PAUSED.value,
        **_counts_payload(counts, total),
        "resumed_from": resume_from,
    }


class _Checkpoint:
    """N007/F011 断点续跑：每完成一个用例推进一次 last_step_index 并提交。

    ``execution``/``counts`` 存在时同步持久化累计计数，暂停后继续不会把
    已通过/失败用例的统计覆盖为 0。
    """

    def __init__(self, repos, session, execution_id: int, start: int, execution=None, counts=None):
        self._repos = repos
        self._session = session
        self._execution_id = execution_id
        self._execution = execution
        self._counts = counts
        self.index = start

    def _snapshot_counts(self, counts) -> None:
        if self._execution is None or counts is None:
            return
        self._counts = counts
        self._execution.passed_count = counts.passed
        self._execution.failed_count = counts.failed
        self._execution.error_count = counts.errors
        self._execution.skipped_count = counts.skipped
        self._execution.inconclusive_count = counts.inconclusive

    async def capture_initial(self) -> None:
        """持久化加载阶段已确认的 skipped/missing 进度，不增加用例序号。"""
        self._snapshot_counts(self._counts)
        if self._execution is not None:
            self._execution.last_step_index = self.index
            self._execution.checkpoint_at = datetime.now(timezone.utc)
            await self._session.commit()

    async def advance(self, counts=None) -> None:
        self.index += 1
        self._snapshot_counts(counts or self._counts)
        if self._execution is not None:
            self._execution.last_step_index = self.index
        try:
            await self._repos.test_execution.update_checkpoint(self._execution_id, self.index)
            await self._session.commit()
        except Exception as ckpt_err:
            logger.warning(f"Checkpoint update failed: {ckpt_err}")
            await self._session.rollback()


def _resume_point(execution, execution_id: int, test_case_ids: list[int]):
    """N007：已有 last_step_index > 0 说明是恢复执行，跳过已完成的前 N 个用例。

    Returns:
        (剩余用例 ID, resume_from, 已全部完成时的返回值或 None)
    """
    resume_from = int(getattr(execution, "last_step_index", 0) or 0)
    if resume_from <= 0:
        return test_case_ids, 0, None
    logger.info(
        f"Execution {execution_id} resuming from step {resume_from} "
        f"(checkpoint_at={getattr(execution, 'checkpoint_at', None)})"
    )
    if resume_from >= len(test_case_ids):
        logger.info(f"Execution {execution_id} already completed (resume_from={resume_from})")
        return test_case_ids, resume_from, {
            "execution_id": execution_id,
            "status": "skipped",
            "passed": 0, "failed": 0, "errors": 0,
            "total": len(test_case_ids),
            "resumed_from": resume_from,
        }
    return test_case_ids[resume_from:], resume_from, None


async def _load_case_map(repos, test_case_ids: list[int]):
    """一次加载用例，返回 (id -> case, 缺失 id 列表)。"""
    case_map = {}
    missing_ids = []
    for case_id in test_case_ids:
        test_case = await _load_test_case(repos, case_id)
        if test_case:
            case_map[case_id] = test_case
        else:
            logger.warning(f"Test case {case_id} not found, skipping")
            missing_ids.append(case_id)
    return case_map, missing_ids


def _canonical_case_ids(test_case_ids: list[int], case_map: dict) -> list[int]:
    """生成与 worker 实际执行顺序一致的 checkpoint 顺序。

    顺序固定为：缺失用例 -> 未激活用例 -> 顺序用例 -> 并发用例，各组内部
    保持提交顺序。N007 必须按这个顺序切片，否则 [并发, 顺序] 交错批次会在
    恢复时跳过或重复用例。
    """
    from app.config import get_settings
    from app.models.test_case import CaseStatus, YesNo

    found = [case_map[case_id] for case_id in test_case_ids if case_id in case_map]
    missing = [case_id for case_id in test_case_ids if case_id not in case_map]
    if get_settings().execute_only_active_cases:
        inactive = [case.id for case in found if case.status != CaseStatus.ACTIVE]
        runnable = [case for case in found if case.status == CaseStatus.ACTIVE]
    else:
        inactive = []
        runnable = found
    sequential = [case.id for case in runnable if case.is_concurrent != YesNo.YES]
    concurrent = [case.id for case in runnable if case.is_concurrent == YesNo.YES]
    return missing + inactive + sequential + concurrent


# ---------------------------------------------------------------------------
# 10x 执行加速：流式资源调度 + case_final 唯一终态（Plan 20261218 §3.1）
# ---------------------------------------------------------------------------

CASE_FINAL_STEP_NAME = "case_final"
CASE_FINAL_STEP_INDEX = -1

# 流式调度/租约相关默认值（可用配置覆盖的项走 settings）
LEASE_RENEW_INTERVAL_SECONDS = 1800.0
LEASE_WAIT_TIMEOUT_SECONDS = 3600.0
LEASE_WAIT_POLL_SECONDS = 5.0


def _config_raw(name: str):
    """读取 get_settings() 的原始属性；异常/缺失返回 None。"""
    try:
        from app.config import get_settings

        return getattr(get_settings(), name, None)
    except Exception:
        return None


def _config_bool(name: str, default: bool) -> bool:
    """布尔开关读取：只有显式 bool（或 True/False）才采信，测试桩缺省回退默认。"""
    value = _config_raw(name)
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in {"1", "true", "yes", "on"}:
        return True
    if isinstance(value, str) and value.strip().lower() in {"0", "false", "no", "off"}:
        return False
    return default


def _config_int(name: str, default: int) -> int:
    value = _config_raw(name)
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return default


def _scheduler_enabled() -> bool:
    """流式资源调度开关。

    真实 ``Settings`` 默认开启；仅用 ``SimpleNamespace/MagicMock`` 桩且未声明
    该字段的旧单测回退旧两阶段路径（保持旧断言与回滚路径语义）。
    """
    return _config_bool("resource_scheduling_enabled", False)


def _status_value(status) -> str:
    """结果状态归一化为小写字符串（枚举取 value，未知回退 error）。"""
    value = getattr(status, "value", status)
    if value is None:
        return "error"
    text = str(value).strip().lower()
    return text or "error"


def _filter_done_cases(canonical_ids, done_ids) -> list[int]:
    """按唯一终态标记（case_final）过滤已完成用例，保留 canonical 顺序。

    ``done_ids`` 接受：
    - ``{case_id: status}`` 映射（case_final 行）
    - ``{label: {case_id, ...}}`` 映射（兼容按终态分组的测试写法）
    - 可迭代的 case_id 集合
    """
    if not done_ids:
        return list(canonical_ids)
    done: set[int] = set()
    if isinstance(done_ids, dict):
        for key, value in done_ids.items():
            if isinstance(value, (set, frozenset, list, tuple)):
                for item in value:
                    try:
                        done.add(int(item))
                    except (TypeError, ValueError):
                        continue
            else:
                key_text = str(key)
                if key_text.lstrip("-").isdigit():
                    try:
                        done.add(int(key_text))
                    except (TypeError, ValueError):
                        pass
    else:
        for item in done_ids:
            try:
                done.add(int(item))
            except (TypeError, ValueError):
                continue
    return [case_id for case_id in canonical_ids if case_id not in done]


def _case_resource_plan(test_case, *, shard_port: Optional[int] = None):
    """纯函数入口：派生用例资源计划（实现位于 engine.case_resources）。"""
    from app.engine.case_resources import case_resource_plan

    return case_resource_plan(test_case, shard_port=shard_port)


def _counts_from_finals(finals: dict) -> _SuiteCounts:
    """按 case_final 终态重建累计计数（每用例至多一行）。"""
    counts = _SuiteCounts()
    for status in (finals or {}).values():
        counts.add_status(_status_value(status))
    return counts


async def _load_case_final_map(repos, execution_id: int) -> dict[int, object]:
    """读取执行批次的 case_final 终态集合（兼容轻量测试桩）。"""
    try:
        loader = getattr(repos.test_result, "list_case_finals", None)
        if not callable(loader):
            return {}
        rows = loader(execution_id)
        if inspect.isawaitable(rows):
            rows = await rows
    except Exception as exc:
        logger.warning(f"Failed to load case_final rows for execution {execution_id}: {exc}")
        return {}
    if isinstance(rows, dict):
        return {int(cid): status for cid, status in rows.items()}
    if not isinstance(rows, (list, tuple)):
        return {}
    finals: dict[int, object] = {}
    for row in rows:
        try:
            case_id, status = row[0], row[1]
            finals[int(case_id)] = status
        except (TypeError, IndexError, ValueError):
            continue
    return finals


async def _record_case_final(
    context,
    case_id: int,
    status,
    *,
    duration: float = 0.0,
    error_message: Optional[str] = None,
) -> str:
    """写唯一终态标记（step_name=case_final, step_index=-1）；返回归一化状态值。"""
    from app.models.test_result import ResultStatus

    value = _status_value(status)
    try:
        enum_status = ResultStatus(value)
    except ValueError:
        enum_status = ResultStatus.ERROR
        value = enum_status.value
    message = str(error_message)[:2000] if error_message else None
    await context.add_result(
        test_case_id=case_id,
        status=enum_status,
        step_name=CASE_FINAL_STEP_NAME,
        step_index=CASE_FINAL_STEP_INDEX,
        duration=round(float(duration or 0.0), 3),
        error_message=message,
    )
    return value


async def _cleanup_shared_rigs() -> None:
    """套件末统一停止共享模拟线路 rig（analog_shared_rig）；失败只告警。"""
    try:
        from app.engine.builtin_actions import cleanup_shared_rigs
    except Exception:
        return
    if not callable(cleanup_shared_rigs):
        return
    try:
        await cleanup_shared_rigs()
    except Exception as exc:
        logger.warning(f"cleanup_shared_rigs failed: {exc}")


# 0B.5 资源租约：批次开始前一次性占用设备与批次内用到的分机号，
# 结束后在 finally 中释放。TTL 覆盖长批次，避免租约在正常执行中过期。
DEVICE_LEASE_TYPE = "device"
EXTENSION_LEASE_TYPE = "extension"
BATCH_LEASE_TTL_SECONDS = 7200

# 设备租约键候选字段（按优先级）
_DEVICE_KEY_FIELDS = (
    "device_id",
    "device_key",
    "device",
    "ip_address",
    "target_ip",
    "ip",
)


async def _resolve_case_device_configs(
    repos,
    test_cases,
    device_config: Optional[dict],
    context,
    execution_id: int,
) -> tuple[list, dict[int, dict], int]:
    """逐用例解析设备配置（用例级绑定 > 执行级设备 > 唯一设备）。

    解析逻辑在 app.engine.case_devices（worker 按分层规则经 engine 使用 services）。

    Returns:
        (可执行用例, 用例ID → 设备配置, 无法解析被跳过的数量)。
        解析失败的用例记 SKIPPED（原因可审计），不阻断批次内其他用例。
    """
    from app.engine.case_devices import resolve_case_device_configs
    from app.models.test_result import ResultStatus

    runnable, configs, failures = await resolve_case_device_configs(
        repos, test_cases, default_config=device_config
    )
    skipped = 0
    for failure in failures:
        test_case = failure["test_case"]
        error = failure["error"]
        logger.warning(
            f"Execution {execution_id}: case {getattr(test_case, 'case_id', '?')} "
            f"device resolution failed: {error}"
        )
        await context.add_result(
            test_case_id=test_case.id,
            status=ResultStatus.SKIPPED,
            step_name="device_unresolved",
            duration=0,
            error_message=str(error),
        )
        skipped += 1
    if skipped:
        await repos.session.commit()
    return runnable, configs, skipped


def _device_lease_key(device_config: Optional[dict]) -> str:
    """从 device_config 推导设备租约键；未配置时回退到全局 registrar/default。"""
    config = device_config or {}
    for field in _DEVICE_KEY_FIELDS:
        value = config.get(field)
        if value not in (None, ""):
            return str(value)

    registrar = ""
    try:
        from app.config import get_settings

        registrar = getattr(get_settings(), "sip_registrar", "") or ""
    except Exception as exc:  # 配置不可读不应阻止执行（回退到 default）
        logger.warning(f"Failed to read sip_registrar for lease key: {exc}")
    return str(registrar or "default")


def _lease_resources(
    device_config: Optional[dict],
    test_cases,
    case_device_configs: Optional[dict[int, dict]] = None,
) -> list[tuple[str, str]]:
    """收集批次需要独占的跨批租约资源：(resource_type, resource_id)。

    10x T-003 细化：由原来的「批级整设备(device:<ip>) + DB 主/被叫号码」细化为
    与进程内资源锁同源的 `(device, <resource>)` 粒度：
      - `("device", "<device_key>:<lock_resource>")`（web / capacity / analog-port /
        forward / analog-trunk / rig-exclusive / sip-call 分片等）；
      - `("extension", "<number>")`（从有效步骤参数派生，不再只读 DB 通用字段）。
    这样两批只要不争用同一设备资源即可并行，冲突批仍走等待/超时口径。
    单口模拟线路分片用例轮转端口在进程内决定，跨批按全部分片端口保守租用。
    多设备对呼：用例级绑定设备（含嵌套 callee_device）与默认设备都纳入对应资源。
    """
    from app.engine.case_resources import case_resource_plan

    resources: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def _add(resource_type: str, resource_id: Optional[str]) -> None:
        if resource_id in (None, ""):
            return
        item = (resource_type, str(resource_id))
        if item not in seen:
            seen.add(item)
            resources.append(item)

    default_key = _device_lease_key(device_config)
    try:
        from app.config import get_settings

        shard_count = max(
            1, int(getattr(get_settings(), "analog_shard_port_count", 8) or 8)
        )
    except Exception:
        shard_count = 8

    for test_case in test_cases:
        case_id = getattr(test_case, "id", None)
        device_keys: list[str] = [default_key]
        cfg = (case_device_configs or {}).get(case_id)
        if isinstance(cfg, dict) and cfg:
            for key in (_device_lease_key(cfg),):
                if key not in device_keys:
                    device_keys.append(key)
            nested = cfg.get("callee_device")
            if isinstance(nested, dict) and nested:
                nested_key = _device_lease_key(nested)
                if nested_key not in device_keys:
                    device_keys.append(nested_key)
        plan = case_resource_plan(test_case)
        locks = list(plan.locks)
        if plan.shard_eligible:
            locks = [
                f"device:analog-port:{index}" for index in range(shard_count)
            ]
        device_locks = [lock for lock in locks if lock.startswith("device:")]
        ext_locks = [lock for lock in locks if lock.startswith("ext:")]
        if not device_locks:
            # 无显式设备动作资源（例如仅注册/信令类用例）：保留最小设备操作租约，
            # 避免同设备无资源键用例跨批无保护并发。
            device_locks = ["device:sip-ua"]
        for lock in device_locks:
            resource = lock.split(":", 1)[1] if ":" in lock else lock
            for key in device_keys:
                _add(DEVICE_LEASE_TYPE, f"{key}:{resource}")
        for lock in ext_locks:
            _add(EXTENSION_LEASE_TYPE, lock.split(":", 1)[1])
        # 兼容无步骤/参数用例（旧测试桩仅有 caller_number/callee_number）
        for attr in ("caller_number", "callee_number"):
            value = getattr(test_case, attr, None)
            if value not in (None, ""):
                _add(EXTENSION_LEASE_TYPE, str(value))
    return resources


async def _acquire_leases(
    repos: Repositories,
    execution_id: int,
    resources: list[tuple[str, str]],
    ttl: int = BATCH_LEASE_TTL_SECONDS,
) -> list[str]:
    """逐项获取租约并统一提交；任一冲突则回滚本次事务（已获取项随事务回滚）。

    Returns:
        租约令牌列表，供 finally 中释放。
    """
    tokens: list[str] = []
    try:
        for resource_type, resource_id in resources:
            lease = await repos.resource_lease.acquire(
                resource_type, resource_id, execution_id, ttl
            )
            tokens.append(lease.token)
        await repos.session.commit()
    except Exception:
        try:
            await repos.session.rollback()
        except Exception as rollback_err:
            logger.warning(f"Lease acquisition rollback failed: {rollback_err}")
        raise
    return tokens


async def _release_leases(
    repos: Optional[Repositories],
    tokens: list[str],
    *,
    execution_id: Optional[int] = None,
) -> int:
    """释放本批次持有的租约并提交；失败只告警（租约最终由 TTL 回收）。

    ``execution_id`` 非空时额外按执行清理全部租约：worker 被重启/恢复后
    checkpoint 之前旧 worker 获取的令牌不在本次 ``tokens`` 中，仅按令牌
    释放会遗留租约阻塞后续批次。
    """
    if repos is None or (not tokens and execution_id is None):
        return 0
    released = 0
    try:
        for token in tokens:
            if await repos.resource_lease.release(token):
                released += 1
        if execution_id is not None:
            release_all = getattr(repos.resource_lease, "release_by_execution", None)
            if callable(release_all):
                result = release_all(execution_id)
                # 单元测试的 MagicMock 返回非 awaitable，真实仓库返回协程。
                if hasattr(result, "__await__"):
                    released += int(await result or 0)
        await repos.session.commit()
    except Exception as exc:
        logger.warning(f"Failed to release resource leases {tokens}: {exc}")
        try:
            await repos.session.rollback()
        except Exception as rollback_err:
            logger.warning(f"Lease release rollback failed: {rollback_err}")
    return released


async def _acquire_leases_waiting(
    repos: Repositories,
    execution_id: int,
    resources: list[tuple[str, str]],
    ttl: int = BATCH_LEASE_TTL_SECONDS,
    *,
    timeout: Optional[float] = None,
    poll_interval: Optional[float] = None,
    sleep=None,
    monotonic=None,
) -> tuple[list[str], Optional[ResourceBusyError]]:
    """冲突时排队等待的租约获取（流式调度路径）。

    旧批级租约在任一资源冲突时整批 SKIPPED；这里改为按 poll_interval 重试
    直到 ``timeout``（默认 LEASE_WAIT_TIMEOUT_SECONDS），超时仍未获取才返回
    最后一个冲突异常，由调用方按既有口径把用例记为 resource_busy。

    Returns:
        (已获取的租约令牌列表, 冲突异常或 None)
    """
    import asyncio as _asyncio

    sleep = sleep or _asyncio.sleep
    monotonic = monotonic or time.monotonic
    wait_timeout = LEASE_WAIT_TIMEOUT_SECONDS if timeout is None else float(timeout)
    interval = LEASE_WAIT_POLL_SECONDS if poll_interval is None else float(poll_interval)
    deadline = monotonic() + max(0.0, wait_timeout)
    last_error: Optional[ResourceBusyError] = None
    while True:
        try:
            tokens = await _acquire_leases(repos, execution_id, resources, ttl)
            return tokens, None
        except ResourceBusyError as exc:
            last_error = exc
            now = monotonic()
            remaining = deadline - now
            if remaining <= 0:
                logger.warning(
                    f"Execution {execution_id} lease wait timed out after "
                    f"{wait_timeout}s: {exc}"
                )
                return [], last_error
            wait = min(max(0.0, interval), remaining)
            logger.info(
                f"Execution {execution_id} resource busy, waiting {wait:.1f}s "
                f"before retry: {exc}"
            )
            await sleep(wait)


async def _renew_leases_once(
    execution_id: int,
    tokens: list[str],
    ttl: int = BATCH_LEASE_TTL_SECONDS,
) -> int:
    """用独立 session 续租一次；返回成功续租的令牌数（失败只告警）。"""
    if not tokens:
        return 0
    session = None
    renewed = 0
    try:
        session = await _get_case_db_session()
        renew_repos = Repositories(session)
        for token in list(tokens):
            try:
                lease = await renew_repos.resource_lease.renew(token, ttl)
            except Exception as exc:
                logger.warning(f"Lease renew failed for token {token}: {exc}")
                continue
            if lease is not None:
                renewed += 1
        await session.commit()
    except Exception as exc:
        logger.warning(f"Execution {execution_id} lease renewal failed: {exc}")
        if session is not None:
            try:
                await session.rollback()
            except Exception:
                pass
    finally:
        if session is not None:
            try:
                await session.close()
            except Exception:
                pass
    logger.info(f"Execution {execution_id} lease renewal: {renewed}/{len(tokens)} renewed")
    return renewed


async def _lease_renew_loop(
    execution_id: int,
    tokens: list[str],
    stop_event,
    *,
    interval: Optional[float] = None,
    ttl: int = BATCH_LEASE_TTL_SECONDS,
) -> None:
    """后台周期续租（>2h 批次不失效）；stop_event 置位后退出。"""
    import asyncio as _asyncio

    if interval is None:
        configured = _config_raw("lease_renew_interval_seconds")
        if isinstance(configured, (int, float)) and not isinstance(configured, bool) and configured > 0:
            interval = float(configured)
        else:
            interval = LEASE_RENEW_INTERVAL_SECONDS
    interval = max(0.01, float(interval))
    while not stop_event.is_set():
        try:
            await _asyncio.wait_for(stop_event.wait(), timeout=interval)
            break
        except _asyncio.TimeoutError:
            pass
        except _asyncio.CancelledError:
            raise
        if stop_event.is_set():
            break
        await _renew_leases_once(execution_id, tokens, ttl)


async def _skip_inactive_cases(test_cases, context, session, execution_id: int):
    """仅「已激活」用例参与执行：其余写一条 SKIPPED 结果并注明原因（开关 execute_only_active_cases）。

    Returns: (可执行的用例, 跳过的数量)
    """
    from app.config import get_settings
    from app.models.test_case import CaseStatus
    from app.models.test_result import ResultStatus

    if not get_settings().execute_only_active_cases:
        return test_cases, 0

    runnable = []
    skipped = 0
    for tc in test_cases:
        if tc.status == CaseStatus.ACTIVE:
            runnable.append(tc)
            continue
        status_label = tc.status.value if hasattr(tc.status, "value") else str(tc.status)
        await context.add_result(
            test_case_id=tc.id,
            status=ResultStatus.SKIPPED,
            step_name="case_not_active",
            duration=0,
            error_message=f"用例状态为「{status_label}」，仅「已激活」用例参与执行",
        )
        skipped += 1
    if skipped:
        logger.info(
            f"Execution {execution_id}: skipped {skipped} non-active case(s), "
            f"{len(runnable)} to run"
        )
        await session.commit()
    return runnable, skipped


async def _execution_state(repos, execution_id: int) -> Optional[ExecutionStatus]:
    """读取数据库中的最新状态；pause/cancel 只在用例边界被 worker 采纳。"""
    fresh = await repos.test_execution.get(execution_id)
    return getattr(fresh, "status", None) if fresh is not None else None


async def _mark_remaining_cancelled(
    cases, context, counts: _SuiteCounts, checkpoint: _Checkpoint, *, record_final: bool = False,
):
    """把因取消而不再执行的用例写成 SKIPPED，不能静默丢失。

    ``record_final=True``（流式调度路径）同时写唯一终态 case_final，保证
    恢复时不会把这些已取消用例当成未完成而重跑。
    """
    from app.models.test_result import ResultStatus

    for test_case in cases:
        counts.skipped += 1
        await context.add_result(
            test_case_id=test_case.id,
            status=ResultStatus.SKIPPED,
            step_name="execution_cancelled",
            duration=0,
            error_message="Execution cancelled by user",
        )
        if record_final:
            await _record_case_final(
                context, test_case.id, ResultStatus.SKIPPED,
                error_message="Execution cancelled by user",
            )
        await checkpoint.advance(counts)


async def _boundary_control(
    repos, execution_id: int, remaining_cases, context, counts: _SuiteCounts,
    checkpoint: _Checkpoint, label: str,
):
    """在用例边界采纳 cancel/pause；返回 ``cancelled``/``paused`` 或 None。"""
    state = await _execution_state(repos, execution_id)
    if state == ExecutionStatus.CANCELLED:
        await _mark_remaining_cancelled(remaining_cases, context, counts, checkpoint)
        return "cancelled"
    if state == ExecutionStatus.PAUSED:
        logger.info(f"Execution {execution_id} paused {label}")
        return "paused"
    return None


async def _recover_case_transaction(repos, execution, remaining_cases=()) -> None:
    """回滚失败的单用例事务，并刷新被 rollback 过期的 ORM 对象。

    结果写入失败（例如 step_name 超长）会让 AsyncSession 进入
    PendingRollbackError 状态。必须先回滚才能记录安全的 case_error；若回滚或
    刷新本身失败，则异常继续上抛，由批次级边界收敛为整批 ERROR。
    """
    await repos.session.rollback()
    # 单元测试常用轻量 session mock；仅真实 AsyncSession 需要刷新过期对象。
    if isinstance(repos.session, AsyncSession):
        if execution is not None:
            await repos.session.refresh(execution)
        for test_case in remaining_cases:
            await repos.session.refresh(test_case)


async def _teardown_sip_case(sip_plugin, case_code: str) -> None:
    """释放当前用例作用域的 SIP call/UA；清理失败不能覆盖用例结果。"""
    if sip_plugin is None:
        return
    try:
        await sip_plugin.teardown_case()
    except Exception as e:
        logger.warning(f"teardown_case for {case_code} failed: {e}")


def _executor_accepts_preflight_results(executor) -> bool:
    """检测 executor.execute_test_case 是否接受 preflight_results 关键字参数。

    真实 TestExecutor 与显式声明该参数的测试替身会被传入批次预检结果；
    旧式桩（仅接受 tc/ctx/device_config 的 lambda）保持原调用形状，
    自动回退到执行器内部逐用例预检。
    """
    method = getattr(executor, "execute_test_case", None)
    if method is None:
        return False
    side_effect = getattr(method, "side_effect", None)
    target = side_effect if callable(side_effect) else method
    try:
        params = inspect.signature(target).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(
        param.name == "preflight_results"
        or param.kind == inspect.Parameter.VAR_KEYWORD
        for param in params
    )


async def _execute_case_scoped(
    executor, test_case, context, case_code: str,
    device_config: Optional[dict], sip_plugin=None,
    preflight_results: Optional[dict] = None,
):
    """执行单个用例；传入 SIP 插件时把 UA/call 生命周期限定在本用例内。

    ``begin_case`` 失败时不执行 teardown（与旧实现一致），异常交由调用方
    记录为该用例的 ERROR，不污染同批次其他用例。
    """
    call_kwargs = {}
    if preflight_results is not None and _executor_accepts_preflight_results(executor):
        call_kwargs["preflight_results"] = preflight_results
    if sip_plugin is None:
        return await executor.execute_test_case(
            test_case, context, device_config=device_config, **call_kwargs,
        )
    sip_scope_started = False
    try:
        sip_plugin.begin_case()
        sip_scope_started = True
        return await executor.execute_test_case(
            test_case, context, device_config=device_config, **call_kwargs,
        )
    finally:
        if sip_scope_started:
            await _teardown_sip_case(sip_plugin, case_code)


async def _run_sequential(
    cases, executor, context, sip_plugin, counts: _SuiteCounts, checkpoint: _Checkpoint,
    repos, execution_id: int, case_device_configs: Optional[dict[int, dict]] = None,
    later_cases=(), preflight_results: Optional[dict] = None,
):
    """顺序执行非并发用例；返回 ``cancelled``/``paused`` 或 None。

    暂停只改变控制状态，不把尚未执行的用例写成 SKIPPED，也不推进 checkpoint。
    """
    from app.core.metrics import normalize_execution_case_status
    from app.core.tracing import trace_span

    try:
        for index, test_case in enumerate(cases):
            control = await _boundary_control(
                repos, execution_id, cases[index:], context, counts, checkpoint,
                f"before test case {test_case.id}",
            )
            if control:
                return control

            # rollback 会过期 ORM 对象，先固定当前用例标识，供异常结果使用。
            case_id = test_case.id
            case_code = getattr(test_case, "case_id", str(case_id))
            started = time.perf_counter()
            try:
                with trace_span(
                    "test_case",
                    {"test_case_id": case_id, "case_id": case_code},
                ) as span:
                    try:
                        result = await _execute_case_scoped(
                            executor, test_case, context, case_code,
                            (case_device_configs or {}).get(case_id), sip_plugin,
                            preflight_results=preflight_results,
                        )
                    except BaseException:
                        span.set_attribute("outcome", "error")
                        span.set_attribute(
                            "duration_ms", round((time.perf_counter() - started) * 1000, 3)
                        )
                        raise
                    outcome = normalize_execution_case_status(_result_metric_status(result))
                    span.set_attribute("outcome", outcome)
                    span.set_attribute(
                        "duration_ms", round((time.perf_counter() - started) * 1000, 3)
                    )
                    if outcome in {"failed", "error", "timeout"}:
                        span.set_status("error")
                        error_message = getattr(result, "error_message", None)
                        if error_message:
                            span.set_attribute("error.message", error_message)
                counts.add(result)
                _inc_case_metric(_result_metric_status(result))
            except Exception as e:
                logger.error(f"Error executing test case {case_code}: {e}")
                # 写结果失败会污染 session；回滚并刷新后续用例后才能继续执行。
                await _recover_case_transaction(
                    repos, checkpoint._execution, [*cases[index + 1:], *later_cases]
                )
                from app.models.test_result import ResultStatus

                await context.add_result(
                    test_case_id=case_id,
                    status=ResultStatus.ERROR,
                    step_name="case_error",
                    duration=0,
                    error_message=f"{type(e).__name__}: {e}",
                )
                counts.errors += 1
                _inc_case_metric("error")
            finally:
                # 每个用例结束后推进断点（SIP 作用域清理由 _execute_case_scoped 负责）。
                await checkpoint.advance(counts)
        return None
    finally:
        _write_metrics_snapshot(force=True)


async def _run_concurrent(
    cases, executor, context, max_concurrent: int, counts: _SuiteCounts,
    checkpoint: _Checkpoint, repos, execution_id: int,
    case_device_configs: Optional[dict[int, dict]] = None,
    sip_plugin=None,
    preflight_results: Optional[dict] = None,
):
    """并发调度标记为并发的用例（受 max_concurrent 限制）。

    每个用例使用独立 DB session/Repositories/TestContext，避免 AsyncSession
    被并发 flush/query。SipTerminal 的 UA/call 资源按用例 ContextVar 隔离
    （每个 asyncio 任务有独立 context，begin_case/teardown_case 只作用于本
    作用域），SipClient 通过 request_id 多路复用并发请求，因此并发用例直接
    重叠执行，不再用整用例锁串行化；同 UA 被另一活动用例占用时由插件显式
    拒绝，保证共享状态安全。每个用例 finally 清理当前作用域的 call/UA。
    结果由各用例事务提交；异常先回滚本用例事务，gather 结束后再由主 session
    串行补写 ERROR 和推进 checkpoint。不中断已启动的用例；gather 全部到达
    用例边界后统一推进 checkpoint，若期间请求暂停则不再启动后续阶段。
    """
    from app.engine.executor import TestContext

    if not cases:
        return None
    control = await _boundary_control(
        repos, execution_id, cases, context, counts, checkpoint, "before concurrent cases"
    )
    if control:
        return control

    logger.info(f"Executing {len(cases)} concurrent test cases with max_concurrent={max_concurrent}")
    sem = asyncio.Semaphore(max_concurrent)
    case_refs = [(tc.id, getattr(tc, "case_id", str(tc.id))) for tc in cases]

    from app.core.metrics import normalize_execution_case_status
    from app.core.tracing import trace_span

    async def _execute_with_semaphore(test_case):
        async with sem:
            case_code = getattr(test_case, "case_id", str(test_case.id))
            started = time.perf_counter()
            with trace_span(
                "test_case",
                {"test_case_id": test_case.id, "case_id": case_code},
            ) as span:
                try:
                    case_session = await _get_case_db_session()
                    try:
                        case_repos = Repositories(case_session)
                        case_execution = await case_repos.test_execution.get(execution_id)
                        if case_execution is None:
                            raise ValueError(f"Execution record {execution_id} not found")
                        effective_config = (case_device_configs or {}).get(test_case.id)
                        if effective_config is None:
                            effective_config = context.device_config
                        # 执行器会写入 expected_* / rtp_stats，不能跨用例共享可变字典。
                        effective_config = dict(effective_config or {})
                        case_context = TestContext(
                            case_execution, case_repos, effective_config
                        )
                        # 不在用例级加 sip_lock：SIP 插件用 ContextVar 隔离每个并发任务的
                        # UA/call 作用域，SipClient 支持并发请求；若两个用例争用同一 UA，
                        # 插件会抛错隔离，而不是让整批 SIP 用例串行化。
                        result = await _execute_case_scoped(
                            executor, test_case, case_context, case_code,
                            effective_config, sip_plugin,
                            preflight_results=preflight_results,
                        )
                        await case_session.commit()
                        outcome = normalize_execution_case_status(
                            _result_metric_status(result)
                        )
                        span.set_attribute("outcome", outcome)
                        span.set_attribute(
                            "duration_ms", round((time.perf_counter() - started) * 1000, 3)
                        )
                        if outcome in {"failed", "error", "timeout"}:
                            span.set_status("error")
                            error_message = getattr(result, "error_message", None)
                            if error_message:
                                span.set_attribute("error.message", error_message)
                        return result
                    except Exception:
                        # 失败只污染当前用例事务；主 session 此时不参与并发操作。
                        await case_session.rollback()
                        raise
                    finally:
                        await case_session.close()
                except BaseException:
                    span.set_attribute("outcome", "error")
                    span.set_attribute(
                        "duration_ms", round((time.perf_counter() - started) * 1000, 3)
                    )
                    raise

    results = await asyncio.gather(*[_execute_with_semaphore(tc) for tc in cases], return_exceptions=True)
    # 并发用例已各自提交/回滚；这里只串行记录异常用例，避免再次污染批次 session。
    statuses = [
        None if isinstance(result, BaseException) else getattr(result, "status", None)
        for result in results
    ]

    from app.models.test_result import ResultStatus

    for (case_id, case_code), result, status in zip(case_refs, results, statuses):
        if isinstance(result, BaseException):
            logger.error(f"Error in concurrent execution for {case_code}: {result}")
            await context.add_result(
                test_case_id=case_id,
                status=ResultStatus.ERROR,
                step_name="concurrent_error",
                duration=0,
                error_message=f"{type(result).__name__}: {result}",
            )
            status = ResultStatus.ERROR.value
        counts.add_status(status)
        _inc_case_metric(status)
        # 并发用例也按完成顺序推进 checkpoint
        await checkpoint.advance(counts)
    _write_metrics_snapshot(force=True)

    state = await _execution_state(repos, execution_id)
    if state == ExecutionStatus.CANCELLED:
        return "cancelled"
    if state == ExecutionStatus.PAUSED:
        logger.info(f"Execution {execution_id} paused after concurrent cases")
        return "paused"
    return None


@dataclass
class _ScheduledCase:
    """流式调度队列条目：用例 + 资源计划。"""

    test_case: object
    plan: object
    phase: int = 2


@dataclass
class _CaseOutcome:
    """单用例隔离执行的收敛结果（只由调度协程写入主 session）。"""

    case_id: int
    status_value: str
    duration: float = 0.0
    error_message: Optional[str] = None
    exception: Optional[BaseException] = None


async def _run_case_isolated(
    executor,
    test_case,
    *,
    execution_id: int,
    main_device_config: Optional[dict],
    case_device_config: Optional[dict],
    sip_plugin,
    preflight_results,
    shard_port: Optional[int],
    analog_lane: int = 0,
    serialize_web_session: bool = False,
) -> _CaseOutcome:
    """在独立 DB session / Repositories / TestContext 内执行单个用例。

    每个 asyncio 任务拥有独立 contextvars：SipTerminal 的用例作用域与
    ``CURRENT_ANALOG_PORT`` 端口分片互不串扰；device_config 深拷贝，避免
    executor 写入 expected_*/rtp_stats 时跨用例污染。本函数不触碰主 session、
    counts 或 checkpoint（由调度协程串行收敛）。
    """
    from app.core.metrics import normalize_execution_case_status
    from app.core.tracing import trace_span

    case_id = test_case.id
    case_code = getattr(test_case, "case_id", str(case_id))
    started = time.perf_counter()
    shard_token = None
    lane_token = None
    if shard_port is not None:
        try:
            from app.engine.builtin_actions import CURRENT_ANALOG_PORT

            shard_token = CURRENT_ANALOG_PORT.set(int(shard_port))
        except Exception:
            shard_token = None
    try:
        from app.engine.builtin_actions import CURRENT_ANALOG_LANE

        lane_token = CURRENT_ANALOG_LANE.set(int(analog_lane or 0))
    except Exception:
        lane_token = None

    case_session = None
    try:
        with trace_span(
            "test_case", {"test_case_id": case_id, "case_id": case_code},
        ) as span:
            try:
                case_session = await _get_case_db_session()
                try:
                    case_repos = Repositories(case_session)
                    case_execution = await case_repos.test_execution.get(execution_id)
                    if case_execution is None:
                        raise ValueError(f"Execution record {execution_id} not found")
                    effective_config = case_device_config
                    if effective_config is None:
                        effective_config = main_device_config
                    effective_config = copy.deepcopy(effective_config or {})
                    from app.engine.executor import TestContext

                    case_context = TestContext(case_execution, case_repos, effective_config)
                    # 标准 Web 用例由调度器 device:web 串行；进程级 Web 会话锁
                    # 由各 Web 动作（PBXWeb/WebPage.execute）与 FWD API 短持有，
                    # 避免整用例持锁阻塞 FWD 配置（同时保持单管理员会话安全）。
                    result = await _execute_case_scoped(
                        executor, test_case, case_context, case_code,
                        effective_config, sip_plugin,
                        preflight_results=preflight_results,
                    )
                    await case_session.commit()
                    raw_status = _result_metric_status(result)
                    status_value = _status_value(raw_status)
                    duration = time.perf_counter() - started
                    outcome = normalize_execution_case_status(raw_status)
                    span.set_attribute("outcome", outcome)
                    span.set_attribute("duration_ms", round(duration * 1000, 3))
                    if status_value in {"failed", "error", "timeout"}:
                        span.set_status("error")
                        error_message = getattr(result, "error_message", None)
                        if error_message:
                            span.set_attribute("error.message", error_message)
                    return _CaseOutcome(
                        case_id=case_id,
                        status_value=status_value,
                        duration=duration,
                        error_message=getattr(result, "error_message", None),
                    )
                except Exception:
                    # 失败只污染当前用例事务；主 session 不参与并发操作。
                    if case_session is not None:
                        await case_session.rollback()
                    raise
                finally:
                    await case_session.close()
            except BaseException as exc:
                duration = time.perf_counter() - started
                span.set_attribute("outcome", "error")
                span.set_attribute("duration_ms", round(duration * 1000, 3))
                if isinstance(exc, asyncio.CancelledError):
                    raise
                message = f"{type(exc).__name__}: {exc}"
                return _CaseOutcome(
                    case_id=case_id,
                    status_value="error",
                    duration=duration,
                    error_message=message,
                    exception=exc,
                )
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # pragma: no cover - 防御：trace_span 等外层异常
        return _CaseOutcome(
            case_id=case_id,
            status_value="error",
            duration=time.perf_counter() - started,
            error_message=f"{type(exc).__name__}: {exc}",
            exception=exc,
        )
    finally:
        if shard_token is not None:
            try:
                from app.engine.builtin_actions import CURRENT_ANALOG_PORT

                CURRENT_ANALOG_PORT.reset(shard_token)
            except Exception:
                pass
        if lane_token is not None:
            try:
                from app.engine.builtin_actions import CURRENT_ANALOG_LANE

                CURRENT_ANALOG_LANE.reset(lane_token)
            except Exception:
                pass


async def _converge_case_outcome(
    entry: _ScheduledCase,
    outcome: _CaseOutcome,
    context,
    counts: _SuiteCounts,
    checkpoint: _Checkpoint,
    repos,
) -> None:
    """主协程串行收敛：错误明细 → case_final → counts → checkpoint。"""
    from app.models.test_result import ResultStatus

    test_case = entry.test_case
    case_id = test_case.id
    case_code = getattr(test_case, "case_id", str(case_id))
    final_status = _status_value(outcome.status_value)
    try:
        if outcome.exception is not None:
            logger.error(f"Error executing test case {case_code}: {outcome.exception}")
            await context.add_result(
                test_case_id=case_id,
                status=ResultStatus.ERROR,
                step_name="case_error",
                duration=round(float(outcome.duration or 0.0), 3),
                error_message=outcome.error_message,
            )
            final_status = "error"
        await _record_case_final(
            context, case_id, final_status,
            duration=outcome.duration, error_message=outcome.error_message,
        )
    except Exception as exc:
        logger.error(f"Failed to persist result for case {case_code}: {exc}")
        final_status = "error"
        try:
            await _recover_case_transaction(repos, checkpoint._execution, [])
        except Exception as rec_exc:
            logger.error(f"Failed to recover transaction after case {case_code}: {rec_exc}")
        try:
            await _record_case_final(
                context, case_id, ResultStatus.ERROR,
                duration=outcome.duration, error_message=f"{type(exc).__name__}: {exc}",
            )
        except Exception as final_exc:
            logger.error(f"Failed to write case_final for case {case_code}: {final_exc}")

    counts.add_status(final_status)
    _inc_case_metric(final_status)
    try:
        await checkpoint.advance(counts)
    except Exception as exc:  # pragma: no cover - checkpoint.advance 内部已捕获
        logger.warning(f"Checkpoint advance failed after case {case_code}: {exc}")


_CALL_ACTIONS_FOR_PHASE = frozenset({
    "analog_case", "call", "answer", "dtmf", "hold", "unhold", "transfer",
    "off_hook", "on_hook", "hangup",
})
_WEB_READONLY_SUB_ACTIONS = frozenset({
    "登录", "注销", "查询告警", "查询操作日志", "查询话单", "页面方法",
})
_WEB_READONLY_METHODS = frozenset({
    "query", "readback", "get_result", "get_current_time", "get_board_list",
    "get_trace_data", "check_logged_in", "goto",
})
_WEB_READONLY_ACTIONS = frozenset({
    "pbx_query_number", "pbx_query_route", "pbx_query_trunk", "pbx_query_alarm",
    "pbx_query_operation_log", "pbx_query_cdr", "pbx_query_admin_group",
    "pbx_query_admin_user", "pbx_query_remote_config", "pbx_query_white_list",
    "pbx_get_device_status", "pbx_get_call_status", "pbx_screenshot",
})


def _case_schedule_phase(test_case, plan) -> int:
    """调度相位：0=预检/全口并发；1=FWD；2=其余呼叫用例；-1=纯 Web。

    FWD 的 notifyAll 重载会短暂影响设备侧呼叫建立，因此把 35 条 FWD 集中为
    独立相位：期间只并行纯 Web 用例（不触达设备呼叫面），其余模拟线路/呼叫
    用例待 FWD 全部完成并刷新清理后再启动，消除重载与在途呼叫的互扰。
    """
    scenario = str(getattr(plan, "scenario", "") or "")
    if scenario == "precheck":
        return 0
    if scenario == "concurrent_talk":
        return 0
    if scenario == "call_forward":
        return 1
    locks = set(getattr(plan, "locks", ()) or ())
    if "device:web" in locks and not scenario:
        try:
            from app.engine.actions import ACTION_SPECS, resolve_action
            from app.engine.case_resources import iter_case_steps

            mutating = False
            has_call = False
            for action, params in iter_case_steps(test_case):
                raw = str(action or "").strip().lower()
                spec = ACTION_SPECS.get(raw) or resolve_action(raw)
                name = spec.name if spec is not None else raw
                if name == "analog_case":
                    return 2
                if name in _CALL_ACTIONS_FOR_PHASE:
                    has_call = True
                    continue
                if spec is not None and spec.plugin == "SIPp":
                    has_call = True
                    continue
                # Web 用例：识别会修改设备配置/触发 apply 重载的用例，统一提前到
                # 阶段 0（含 PBXVAS/PBXSUP 这类“跑 Web 配置 + 打电话”的用例）。
                # 否则配置 apply/notifyAll 会在阶段 2 打断在途 PEERGW/中继呼叫。
                is_web_action = raw == "web_sub" or (
                    spec is not None
                    and spec.plugin in {"PBXWeb", "WebPage", "web_sub"}
                )
                if is_web_action:
                    sub_action = str((params or {}).get("sub_action") or "").strip()
                    method = str((params or {}).get("method") or "").strip().lower()
                    if sub_action:
                        if sub_action not in _WEB_READONLY_SUB_ACTIONS:
                            mutating = True
                        continue
                    if method:
                        if method not in _WEB_READONLY_METHODS:
                            mutating = True
                        continue
                    if name not in _WEB_READONLY_ACTIONS:
                        mutating = True
            if mutating:
                return 0
            if has_call:
                return 2
            return -1
        except Exception:  # noqa: BLE001 - 保守归入阶段 2
            return 2
    return 2


def _case_phase_rank(plan) -> int:
    """阶段 2 内部优先级：长链路/共享车道场景先启动，避免堆到队尾串行。

    0 tandem；1 occupy_below 出局(port0 串行长链)；2 pri_in/ip_pri_out/
    trunk_inbound 等车道/中继；3 其它呼叫型(SIP/SCN/FLOW/call)；4 单口模拟/
    capacity；只读 Web 为 phase -1，不受此排序阻塞调度扫描。
    """
    scenario = str(getattr(plan, "scenario", "") or "")
    if scenario == "tandem":
        return 0
    if scenario in ("trunk_outbound", "fxs_outbound_dial"):
        return 1
    if scenario in ("pri_in", "ip_pri_out", "trunk_inbound", "sip_in_ip"):
        return 2
    if scenario:
        return 4
    locks = set(getattr(plan, "locks", ()) or ())
    if "device:capacity" in locks:
        return 4
    if getattr(plan, "sip_slot_eligible", False) or any(
        lock.startswith("device:sip-call") for lock in locks
    ):
        return 3
    return 4


async def _flush_shared_forward_runtime() -> None:
    """FWD 相位收尾：确保设备运行时前转配置已清理（notifyAll 一次）。"""
    try:
        from app.engine.builtin_actions import flush_shared_rigs_forward

        await flush_shared_rigs_forward()
    except Exception as exc:  # noqa: BLE001
        logger.warning("flush_shared_forward_runtime failed: %s", exc)


async def _run_resource_scheduled(
    cases, executor, context, counts: _SuiteCounts, checkpoint: _Checkpoint,
    repos, execution_id: int,
    *,
    case_device_configs: Optional[dict[int, dict]] = None,
    sip_plugin=None,
    preflight_results: Optional[dict] = None,
    max_concurrent: int = 1,
):
    """流式资源调度器：槽位空闲且资源键无冲突即启动，完成即收敛并释放锁。

    - 所有用例（含原 is_concurrent=NO）统一走「独立 session/context + 任务内
      ContextVar 隔离」执行；结果、counts、checkpoint、case_final 只由本协程
      串行写入主 session。
    - 锁只由本协程获取/释放，按 plan.locks（字典序）整组占用，不存在死锁。
    - 用例边界采纳 pause/cancel：stop launching，等待 in-flight 结束后返回
      ``paused`` / ``cancelled``；pending 在 paused 时不标跳过、不推进断点。
    """
    if not cases:
        return None

    from app.engine.case_resources import case_resource_plan

    max_slots = max(1, int(max_concurrent or 1))
    state = await _execution_state(repos, execution_id)
    if state == ExecutionStatus.CANCELLED:
        await _mark_remaining_cancelled(
            list(cases), context, counts, checkpoint, record_final=True,
        )
        return "cancelled"
    if state == ExecutionStatus.PAUSED:
        logger.info(f"Execution {execution_id} paused before scheduled cases")
        return "paused"

    # 端口分片只在共享 rig 下生效（与 builtin_actions 的有效端口注入保持一致）
    sharding_active = _config_bool("analog_port_sharding", True) and _config_bool(
        "analog_shared_rig", True
    )
    shard_count = max(1, _config_int("analog_shard_port_count", 8))
    # 非 FWD 场景避开 FWD 车道固定端口对（0..5），使用空闲端口池 6..9。
    from app.engine.case_resources import scheduler_shard_ports

    shard_ports = scheduler_shard_ports(shard_count)
    port_cursor = 0
    pending: list[_ScheduledCase] = []
    for test_case in cases:
        base_plan = case_resource_plan(
            test_case, sharding_enabled=sharding_active, shard_count=shard_count,
        )
        if base_plan.shard_eligible:
            assigned_port = shard_ports[port_cursor % len(shard_ports)]
            port_cursor += 1
            plan = case_resource_plan(
                test_case, shard_port=assigned_port,
                sharding_enabled=True, shard_count=shard_count,
            )
        else:
            plan = base_plan
        pending.append(
            _ScheduledCase(
                test_case=test_case,
                plan=plan,
                phase=_case_schedule_phase(test_case, plan),
            )
        )

    # 相位排序：阶段0（预检/全口并发 + 改配置类 Web）先完成；FWD(1) 独占呼叫面；
    # 其余(2) 待在 FWD 完成后启动；只读 Web(-1) 排在最后，阶段0 之后
    # 利用调度扫描并发执行（FWD 期间被压制，避免干扰）。各相位内保持提交顺序。
    phase_order = {0: 0, 1: 1, 2: 2, -1: 3}
    pending.sort(
        key=lambda item: (
            phase_order.get(item.phase, 2),
            _case_phase_rank(item.plan) if item.phase == 2 else 0,
        )
    )
    fwd_seen = any(item.phase == 1 for item in pending)
    fwd_flushed = False

    lock_owner: dict[str, int] = {}
    running: dict[asyncio.Task, _ScheduledCase] = {}
    stopping: Optional[str] = None
    logger.info(
        f"Executing {len(pending)} test cases via streaming resource scheduler "
        f"(max_concurrent={max_slots}, sharding={sharding_active}, shards={shard_count})"
    )

    def _locks_free(plan) -> bool:
        return all(lock not in lock_owner for lock in plan.locks)

    try:
        while pending or running:
            # 相位切换：FWD 全部完成且无在途预检/全口场景时，刷新设备运行时前转清理
            blocking_early = any(
                item.phase in (0, 1) for item in pending
            ) or any(item.phase in (0, 1) for item in running.values())
            if fwd_seen and not fwd_flushed and not blocking_early:
                await _flush_shared_forward_runtime()
                fwd_flushed = True
            # 1) 尽可能多启动：槽位空闲 + 资源键无冲突
            while pending and len(running) < max_slots and stopping is None:
                from app.engine.case_resources import (
                    SIP_HANDLE_LOCK_PREFIX,
                    SIP_HANDLE_SLOTS,
                )

                picked_index = None
                picked_plan = None
                early_pending = any(
                    item.phase in (0, 1) for item in pending
                ) or any(item.phase in (0, 1) for item in running.values())
                phase0_active = any(
                    item.phase == 0 for item in pending
                ) or any(item.phase == 0 for item in running.values())
                fwd_active = (not phase0_active) and (
                    any(item.phase == 1 for item in pending)
                    or any(item.phase == 1 for item in running.values())
                )
                for index, entry in enumerate(pending):
                    if entry.phase == 2 and early_pending:
                        continue
                    # FWD 必须等阶段0（预检/全口并发/改配置 Web）全部收尾。
                    if entry.phase == 1 and phase0_active:
                        continue
                    # FWD 相位期间暂停只读 Web：避免 Web 会话操作与 FWD 重载/呼叫
                    # 交叉；FWD 完成并刷新清理后再恢复 Web 车道并发。
                    if entry.phase == -1 and fwd_active:
                        continue
                    plan = entry.plan
                    if getattr(plan, "sip_slot_eligible", False):
                        free_slot = None
                        for slot in range(SIP_HANDLE_SLOTS):
                            if f"{SIP_HANDLE_LOCK_PREFIX}{slot}" not in lock_owner:
                                free_slot = slot
                                break
                        if free_slot is None:
                            continue
                        plan = case_resource_plan(
                            entry.test_case,
                            shard_port=plan.shard_port,
                            sharding_enabled=sharding_active,
                            shard_count=shard_count,
                            sip_slot=free_slot,
                        )
                    if _locks_free(plan):
                        picked_index = index
                        picked_plan = plan
                        break
                if picked_index is None:
                    break
                entry = pending.pop(picked_index)
                entry.plan = picked_plan
                test_case = entry.test_case
                for lock in entry.plan.locks:
                    lock_owner[lock] = test_case.id
                task = asyncio.create_task(
                    _run_case_isolated(
                        executor,
                        test_case,
                        execution_id=execution_id,
                        main_device_config=context.device_config,
                        case_device_config=(case_device_configs or {}).get(test_case.id),
                        sip_plugin=sip_plugin,
                        preflight_results=preflight_results,
                        shard_port=entry.plan.shard_port,
                        analog_lane=int((entry.plan.metadata or {}).get("lane", 0) or 0),
                        serialize_web_session=("device:web" in entry.plan.locks),
                    )
                )
                running[task] = entry
                logger.debug(
                    f"Scheduled case {getattr(test_case, 'case_id', test_case.id)} "
                    f"locks={list(entry.plan.locks)} port={entry.plan.shard_port} "
                    f"lane={(entry.plan.metadata or {}).get('lane', 0)}"
                )

            if not running:
                if pending and stopping is None:
                    logger.error(
                        f"Resource scheduler stalled with {len(pending)} pending case(s) "
                        f"and no running task (locks={sorted(lock_owner)})"
                    )
                break

            done, _ = await asyncio.wait(set(running.keys()), return_when=asyncio.FIRST_COMPLETED)
            # 按启动顺序处理本次完成的用例，保证 checkpoint/结果收敛确定性
            ordered_done = [task for task in list(running.keys()) if task in done]
            for task in ordered_done:
                entry = running.pop(task)
                for lock in entry.plan.locks:
                    if lock_owner.get(lock) == entry.test_case.id:
                        lock_owner.pop(lock, None)
                try:
                    outcome = task.result()
                except asyncio.CancelledError:
                    raise
                except BaseException as exc:
                    outcome = _CaseOutcome(
                        case_id=entry.test_case.id,
                        status_value="error",
                        duration=0.0,
                        error_message=f"{type(exc).__name__}: {exc}",
                        exception=exc,
                    )
                await _converge_case_outcome(
                    entry, outcome, context, counts, checkpoint, repos,
                )

            # 用例边界采纳 pause/cancel：不再启动新用例，等待在途用例完成
            if stopping is None and pending:
                state = await _execution_state(repos, execution_id)
                if state == ExecutionStatus.PAUSED:
                    stopping = "paused"
                    logger.info(f"Execution {execution_id} paused at scheduled case boundary")
                elif state == ExecutionStatus.CANCELLED:
                    stopping = "cancelled"
                    logger.info(f"Execution {execution_id} cancelled at scheduled case boundary")
            _write_metrics_snapshot(force=True)
    finally:
        if running:
            for task in list(running):
                task.cancel()
            await asyncio.gather(*running, return_exceptions=True)
            running.clear()
        _write_metrics_snapshot(force=True)

    if stopping == "cancelled":
        if pending:
            await _mark_remaining_cancelled(
                [entry.test_case for entry in pending], context, counts, checkpoint,
                record_final=True,
            )
        return "cancelled"
    if stopping == "paused":
        return "paused"
    return None


async def _publish_progress(
    execution, execution_id: int, event_type: str, status, counts: _SuiteCounts, total: int,
) -> None:
    """广播执行进度事件；事件总线不可用时只告警，不影响状态收敛。"""
    try:
        from app.events.event_bus import get_event_bus
        await get_event_bus().publish("execution:progress", {
            "type": event_type,
            "batch_id": execution.batch_id,
            "execution_id": execution_id,
            "status": getattr(status, "value", status),
            **_counts_payload(counts, total),
        })
    except Exception as e:
        logger.warning(f"Failed to broadcast {event_type} event: {e}")


async def _mark_completed(
    repos: Repositories, execution_id: int, status: ExecutionStatus, counts: _SuiteCounts,
) -> None:
    """收敛终态；仅在存在 inconclusive 时传该参数，保持旧调用的 kwargs 形状。"""
    inconclusive = {"inconclusive": counts.inconclusive} if counts.inconclusive else {}
    await repos.test_execution.mark_completed(
        execution_id,
        status,
        passed=counts.passed,
        failed=counts.failed,
        error_count=counts.errors,
        skipped=counts.skipped,
        **inconclusive,
    )


async def _finalize_execution(
    repos: Repositories, session, execution, execution_id: int,
    status: ExecutionStatus, counts: _SuiteCounts, total: int,
) -> None:
    """写入终态、提交并广播完成事件（正常完成/恢复后收敛共用）。"""
    prior_status = getattr(getattr(execution, "status", None), "value", getattr(execution, "status", None))
    already_terminal = prior_status in {"passed", "failed", "cancelled", "error", "timeout"}
    await _mark_completed(repos, execution_id, status, counts)
    await session.commit()
    if not already_terminal:
        _inc_execution_metric(status)
    _write_metrics_snapshot(force=True)
    await _publish_progress(execution, execution_id, "completed", status, counts, total)


async def _execute_test_suite_async(
    execution_id: int,
    test_case_ids: list[int],
    device_config: Optional[dict] = None,
):
    """套件执行入口：配置追踪并记录整体 test_suite span，再委托实现函数。"""
    _configure_worker_tracing()
    from app.core.metrics import normalize_execution_status
    from app.core.tracing import trace_span

    started = time.perf_counter()
    with trace_span(
        "test_suite",
        {"execution_id": execution_id, "case_count": len(test_case_ids or [])},
    ) as span:
        try:
            result = await _execute_test_suite_async_impl(
                execution_id, test_case_ids, device_config
            )
        except BaseException:
            span.set_attribute("outcome", "error")
            span.set_attribute("duration_ms", round((time.perf_counter() - started) * 1000, 3))
            raise
        status = result.get("status") if isinstance(result, dict) else None
        outcome = normalize_execution_status(status) if status is not None else "ok"
        span.set_attribute("outcome", outcome)
        span.set_attribute("duration_ms", round((time.perf_counter() - started) * 1000, 3))
        if outcome in {"failed", "error"}:
            span.set_status("error")
        return result


async def _execute_test_suite_async_impl(
    execution_id: int,
    test_case_ids: list[int],
    device_config: Optional[dict] = None,
):
    """异步执行测试套件（从数据库读取配置，结果写回数据库）

    M9：拆为 断点恢复 → 加载用例 → 过滤未激活 → 顺序执行 → 并发执行 → 收尾。
    """
    from app.engine.executor import TestContext, TestExecutor
    from app.engine.plugin_registry import get_plugin_registry

    logger.info(f"Starting test suite execution: {execution_id}")

    session = await _get_db_session()
    repos: Optional[Repositories] = None
    lease_tokens: list[str] = []
    lease_renew_task: Optional[asyncio.Task] = None
    lease_stop_event = None
    evidence_pool = None
    try:
        from app.engine.evidence_scope import activate_batch_scope

        # 10x：批次级证据采集池复用（CDR/告警采集器 + DeviceDb），套件末统一关闭。
        evidence_pool = activate_batch_scope()
        repos = Repositories(session)

        total_cases = len(test_case_ids)
        execution = await repos.test_execution.get(execution_id)
        if not execution:
            raise ValueError(f"Execution record {execution_id} not found")
        if execution.status == ExecutionStatus.CANCELLED:
            logger.info(f"Execution {execution_id} already cancelled before start")
            counts = _SuiteCounts(skipped=total_cases)
            _inc_execution_metric(ExecutionStatus.CANCELLED)
            return {
                "execution_id": execution_id,
                "status": ExecutionStatus.CANCELLED.value,
                **_counts_payload(counts, total_cases),
            }
        if execution.status == ExecutionStatus.PAUSED:
            # 暂停状态下被重复投递/worker 重启时不运行、不覆盖 checkpoint。
            counts = _counts_from_execution(
                execution, int(getattr(execution, "last_step_index", 0) or 0)
            )
            _inc_execution_metric(ExecutionStatus.PAUSED)
            return _paused_result(
                execution_id, counts, total_cases,
                int(getattr(execution, "last_step_index", 0) or 0),
            )
        if execution.status in {
            ExecutionStatus.PASSED,
            ExecutionStatus.FAILED,
            ExecutionStatus.ERROR,
            ExecutionStatus.TIMEOUT,
        }:
            # 终态执行被 Celery 延迟重投/人工重复派发时必须幂等 no-op：
            # 不重跑用例、不覆盖 end_time，也不改写既有 case_final/results。
            counts = _SuiteCounts(
                passed=int(getattr(execution, "passed_count", 0) or 0),
                failed=int(getattr(execution, "failed_count", 0) or 0),
                errors=int(getattr(execution, "error_count", 0) or 0),
                skipped=int(getattr(execution, "skipped_count", 0) or 0),
                inconclusive=int(getattr(execution, "inconclusive_count", 0) or 0),
            )
            logger.info(
                f"Execution {execution_id} already terminal ({execution.status.value}); skipping"
            )
            return {
                "execution_id": execution_id,
                "status": execution.status.value,
                **_counts_payload(counts, total_cases),
            }

        # 恢复/worker 重启时优先使用持久化计划；service 提交的原始顺序会在
        # 首次运行前规范为 checkpoint 顺序并随 mark_running 一起提交。
        stored_case_ids = list(getattr(execution, "test_case_ids", None) or [])
        if stored_case_ids:
            test_case_ids = stored_case_ids
        total_cases = len(test_case_ids)
        case_map, _ = await _load_case_map(repos, test_case_ids)
        test_case_ids = _canonical_case_ids(test_case_ids, case_map)
        execution.test_case_ids = list(test_case_ids)

        # 10x：流式调度路径以 case_final 唯一终态恢复（done-set）；无 case_final
        # 且已有 last_step_index 的旧批次继续走旧的指数切片，两者不混用。
        scheduled_mode = False
        finals_map: dict = {}
        if _scheduler_enabled():
            finals_map = await _load_case_final_map(repos, execution_id)
            if finals_map:
                scheduled_mode = True
            else:
                legacy_resume = int(getattr(execution, "last_step_index", 0) or 0)
                scheduled_mode = legacy_resume <= 0

        resume_from = 0
        remaining_ids = list(test_case_ids)
        counts = _SuiteCounts()
        checkpoint: Optional[_Checkpoint] = None
        if scheduled_mode:
            counts = _counts_from_finals(finals_map)
            remaining_ids = _filter_done_cases(test_case_ids, finals_map)
            checkpoint = _Checkpoint(
                repos, session, execution_id, len(finals_map),
                execution=execution, counts=counts,
            )
            if not remaining_ids:
                if counts.passed or counts.failed or counts.errors or counts.skipped or counts.inconclusive:
                    final_status = ExecutionStatus.PASSED if counts.all_ok else ExecutionStatus.FAILED
                    await _finalize_execution(
                        repos, session, execution, execution_id, final_status, counts, total_cases
                    )
                    return {
                        "execution_id": execution_id,
                        "status": final_status.value,
                        **_counts_payload(counts, total_cases),
                    }
                await session.commit()
                return {
                    "execution_id": execution_id,
                    "status": "skipped",
                    "passed": 0, "failed": 0, "errors": 0,
                    "total": total_cases,
                    "resumed_from": len(finals_map),
                }
        else:
            test_case_ids, resume_from, already_done = _resume_point(
                execution, execution_id, test_case_ids
            )
            if already_done:
                counts = _counts_from_execution(execution, resume_from)
                if counts.passed or counts.failed or counts.errors or counts.skipped or counts.inconclusive:
                    # 最后一个用例完成后立即收到暂停：继续时只收敛终态，不重跑。
                    final_status = ExecutionStatus.PASSED if counts.all_ok else ExecutionStatus.FAILED
                    await _finalize_execution(
                        repos, session, execution, execution_id, final_status, counts, total_cases
                    )
                    return {
                        "execution_id": execution_id,
                        "status": final_status.value,
                        **_counts_payload(counts, total_cases),
                    }
                await session.commit()
                return already_done
            remaining_ids = list(test_case_ids)

        await repos.test_execution.mark_running(execution_id)
        # FUNC-014 / DEBT-002 修复：repository 不再自动 commit，需显式提交
        await session.commit()

        registry = get_plugin_registry()
        registry.auto_discover()  # M5 起幂等
        await registry.setup_all(device_config=device_config)

        executor = TestExecutor(registry)
        context = TestContext(execution, repos, device_config)

        remaining_cases = [case_map[case_id] for case_id in remaining_ids if case_id in case_map]
        missing_ids = [case_id for case_id in remaining_ids if case_id not in case_map]
        missing = len(missing_ids)
        before_inactive_ids = [tc.id for tc in remaining_cases]
        test_cases, skipped_inactive = await _skip_inactive_cases(
            remaining_cases, context, session, execution_id
        )
        after_inactive = {tc.id for tc in test_cases}
        inactive_ids = [cid for cid in before_inactive_ids if cid not in after_inactive]
        from app.engine.case_number_healing import heal_case_numbers

        before_heal_ids = [tc.id for tc in test_cases]
        test_cases, skipped_unhealable = await heal_case_numbers(
            repos, test_cases, context, session, execution, execution_id
        )
        after_heal = {tc.id for tc in test_cases}
        unhealable_ids = [cid for cid in before_heal_ids if cid not in after_heal]
        # 多设备对呼：逐用例解析设备配置（用例级绑定优先），失败用例记 SKIPPED
        before_device_ids = [tc.id for tc in test_cases]
        test_cases, case_device_configs, skipped_device = await _resolve_case_device_configs(
            repos, test_cases, device_config, context, execution_id
        )
        after_device = {tc.id for tc in test_cases}
        unresolved_ids = [cid for cid in before_device_ids if cid not in after_device]
        skipped = skipped_inactive + skipped_unhealable + skipped_device

        if scheduled_mode:
            # 加载阶段的跳过/缺失同样写 case_final 唯一终态并推进断点，
            # 恢复时不会重跑；按 canonical 顺序由主 session 串行落库。
            from app.models.test_result import ResultStatus

            skip_records: dict[int, tuple] = {}
            for cid in missing_ids:
                skip_records[cid] = (ResultStatus.ERROR, "Test case not found")
            for cid in inactive_ids:
                skip_records[cid] = (ResultStatus.SKIPPED, "case_not_active")
            for cid in unhealable_ids:
                skip_records[cid] = (ResultStatus.SKIPPED, "case_number_unhealable")
            for cid in unresolved_ids:
                skip_records[cid] = (ResultStatus.SKIPPED, "device_unresolved")
            order_index = {cid: idx for idx, cid in enumerate(test_case_ids)}
            for cid in sorted(skip_records, key=lambda item: order_index.get(item, len(order_index))):
                status_enum, reason = skip_records[cid]
                await _record_case_final(
                    context, cid, status_enum, duration=0.0, error_message=reason,
                )
                counts.add_status(status_enum.value)
                await checkpoint.advance(counts)
        else:
            # 找不到的用例计为 error（M9 修复：原先只有在没有可执行用例时才计入，
            # 部分用例找不到时会被静默丢弃，批次总数与提交的用例数对不上）
            counts = _counts_from_execution(execution, resume_from)
            counts.errors += missing
            counts.skipped += skipped
            # 断点进度从 resume_from 开始；跳过与找不到的用例也计入进度
            checkpoint = _Checkpoint(
                repos, session, execution_id, resume_from + skipped + missing,
                execution=execution, counts=counts,
            )
            if skipped or missing:
                # 不增加 update_checkpoint 调用次数，但要把加载阶段的进度落库，
                # 避免在首个可执行用例前暂停后重复写 SKIPPED 结果。
                await checkpoint.capture_initial()

        lease_conflict: Optional[ResourceBusyError] = None
        if test_cases:
            # 0B.5：执行前获取设备 + 分机租约，防止其他批次/执行并发占用同一资源。
            # 租约在 finally 中释放；多设备对呼：用例级绑定的主叫/被叫设备一并纳入租约。
            resources = _lease_resources(device_config, test_cases, case_device_configs)
            if scheduled_mode:
                # 10x：冲突排队等待（不再整批 SKIPPED），超时才落 resource_busy；
                # 长批次后台周期续租，避免 >2h 批次租约自然过期。
                lease_tokens, wait_error = await _acquire_leases_waiting(
                    repos, execution_id, resources,
                )
                if wait_error is not None:
                    lease_conflict = wait_error
                    logger.warning(
                        f"Execution {execution_id} skipped due to resource conflict: {wait_error}"
                    )
                    from app.models.test_result import ResultStatus

                    for test_case in test_cases:
                        await context.add_result(
                            test_case_id=test_case.id,
                            status=ResultStatus.SKIPPED,
                            step_name="resource_busy",
                            duration=0,
                            error_message=str(wait_error),
                        )
                        await _record_case_final(
                            context, test_case.id, ResultStatus.SKIPPED,
                            error_message=str(wait_error),
                        )
                        counts.add_status(ResultStatus.SKIPPED.value)
                        await checkpoint.advance(counts)
                    await session.commit()
                elif lease_tokens:
                    lease_stop_event = asyncio.Event()
                    lease_renew_task = asyncio.create_task(
                        _lease_renew_loop(execution_id, list(lease_tokens), lease_stop_event)
                    )
            else:
                try:
                    lease_tokens = await _acquire_leases(
                        repos, execution_id, resources,
                    )
                except ResourceBusyError as exc:
                    lease_conflict = exc
                    logger.warning(
                        f"Execution {execution_id} skipped due to resource conflict: {exc}"
                    )
                    from app.models.test_result import ResultStatus

                    for test_case in test_cases:
                        counts.skipped += 1
                        await context.add_result(
                            test_case_id=test_case.id,
                            status=ResultStatus.SKIPPED,
                            step_name="resource_busy",
                            duration=0,
                            error_message=str(exc),
                        )
                    await session.commit()

        control = None
        if lease_conflict is not None:
            pass
        elif test_cases:
            from app.config import get_settings
            from app.engine.preflight import run_batch_preflight, summarize_batch_preflight

            # 批级预检：设备配置解析完成后、执行任何用例前一次性编排预检。
            batch_preflight_results = await run_batch_preflight(
                test_cases, repos,
                case_device_configs=case_device_configs,
                default_device_config=device_config,
            )
            preflight_summary = summarize_batch_preflight(batch_preflight_results)
            logger.info(
                "Execution %s batch preflight: unique_keys=%s ok=%s failed=%s duration_ms=%s",
                execution_id,
                preflight_summary.get("unique_keys"),
                preflight_summary.get("ok_cases"),
                preflight_summary.get("failed_cases"),
                preflight_summary.get("duration_ms"),
            )
            max_concurrent = get_settings().max_concurrent_tests
            if scheduled_mode:
                # 10x 流式资源调度：不再有顺序/并发两阶段屏障。
                control = await _run_resource_scheduled(
                    test_cases, executor, context, counts, checkpoint, repos, execution_id,
                    case_device_configs=case_device_configs,
                    sip_plugin=registry.get("SipTerminal"),
                    preflight_results=batch_preflight_results,
                    max_concurrent=max_concurrent,
                )
            else:
                from app.models.test_case import YesNo

                concurrent_cases = [tc for tc in test_cases if tc.is_concurrent == YesNo.YES]
                sequential_cases = [tc for tc in test_cases if tc.is_concurrent != YesNo.YES]

                control = await _run_sequential(
                    sequential_cases, executor, context, registry.get("SipTerminal"), counts,
                    checkpoint, repos, execution_id,
                    case_device_configs=case_device_configs,
                    later_cases=concurrent_cases,
                    preflight_results=batch_preflight_results,
                )
                if control is None:
                    control = await _run_concurrent(
                        concurrent_cases, executor, context, max_concurrent, counts,
                        checkpoint, repos, execution_id,
                        case_device_configs=case_device_configs,
                        sip_plugin=registry.get("SipTerminal"),
                        preflight_results=batch_preflight_results,
                    )

        await registry.teardown_all()

        state = await _execution_state(repos, execution_id)
        if state == ExecutionStatus.PAUSED:
            await _publish_progress(
                execution, execution_id, "paused", ExecutionStatus.PAUSED, counts, total_cases
            )
            logger.info(
                f"Test suite {execution_id} paused at checkpoint {checkpoint.index}: "
                f"passed={counts.passed}, failed={counts.failed}, "
                f"errors={counts.errors}, skipped={counts.skipped}"
            )
            _inc_execution_metric(ExecutionStatus.PAUSED)
            return _paused_result(execution_id, counts, total_cases, checkpoint.index)

        # mark_completed 内部会同步 total_cases = passed + failed + errors + skipped
        cancelled = control == "cancelled" or state == ExecutionStatus.CANCELLED
        if cancelled:
            final_status = ExecutionStatus.CANCELLED
        else:
            final_status = ExecutionStatus.PASSED if counts.all_ok else ExecutionStatus.FAILED
        await _finalize_execution(
            repos, session, execution, execution_id, final_status, counts, total_cases
        )

        logger.info(
            f"Test suite {execution_id} completed: "
            f"passed={counts.passed}, failed={counts.failed}, "
            f"errors={counts.errors}, skipped={counts.skipped}"
        )

        return {
            "execution_id": execution_id,
            "status": final_status.value,
            **_counts_payload(counts, total_cases),
        }

    except Exception as exc:
        # 异常时回滚，避免半提交状态
        try:
            await session.rollback()
        except Exception:
            pass
        # 兜底：将 execution 状态更新为 ERROR，防止任务异常崩溃后卡在 pending/running
        # FUNC-016 修复：原先异常直接 raise，状态机不收敛，前端无限轮询
        try:
            factory = await _ensure_worker_engine()
            async with factory() as err_session:
                try:
                    err_repos = Repositories(err_session)
                    err_exec = await err_repos.test_execution.get(execution_id)
                    if err_exec and err_exec.status in (ExecutionStatus.PENDING, ExecutionStatus.RUNNING):
                        await err_repos.test_execution.mark_completed(
                            execution_id,
                            ExecutionStatus.ERROR,
                            passed=0,
                            failed=0,
                            error_count=len(test_case_ids),
                        )
                        await err_session.commit()
                        _inc_execution_metric(ExecutionStatus.ERROR)
                        logger.error(f"Execution {execution_id} marked as ERROR due to: {exc}")
                        # 广播错误事件
                        try:
                            from app.events.event_bus import get_event_bus
                            event_bus = get_event_bus()
                            await event_bus.publish("execution:progress", {
                                "type": "completed",
                                "batch_id": err_exec.batch_id,
                                "execution_id": execution_id,
                                "status": "error",
                                "passed": 0,
                                "failed": 0,
                                "errors": len(test_case_ids),
                                "total": len(test_case_ids),
                            })
                        except Exception as pub_err:
                            logger.warning(f"Failed to broadcast error event: {pub_err}")
                except Exception as inner:
                    logger.warning(f"Failed to mark execution {execution_id} as ERROR: {inner}")
                    await err_session.rollback()
        except Exception as outer:
            logger.warning(f"Status fallback for execution {execution_id} failed: {outer}")
        raise
    finally:
        if lease_stop_event is not None:
            lease_stop_event.set()
        if lease_renew_task is not None:
            try:
                await lease_renew_task
            except Exception as renew_err:
                logger.warning(f"Lease renew task stop failed: {renew_err}")
        # 共享模拟线路 rig 在套件末统一停止（异常路径同样兜底；幂等）。
        await _cleanup_shared_rigs()
        # 0B.5：无论成功/失败/取消都释放租约；失败时依赖 TTL 最终回收。
        await _release_leases(repos, lease_tokens, execution_id=execution_id)
        try:
            from app.engine.evidence_scope import close_batch_scope

            await close_batch_scope(evidence_pool)
        except Exception as pool_err:
            logger.warning(f"Close evidence batch scope failed: {pool_err}")
        try:
            from app.events.event_bus import get_event_bus
            bus = get_event_bus()
            if bus._redis:
                await bus.disconnect()
        except Exception:
            pass
        await session.close()


@app.task(name="app.workers.test_tasks.health_check")
def health_check():
    """健康检查任务"""
    return {
        "status": "ok",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@app.task(name="app.workers.test_tasks.run_single_test")
def run_single_test(test_case_id: int, device_config: Optional[dict] = None):
    """执行单个测试用例"""
    return run_async(
        _execute_test_suite_async(0, [test_case_id], device_config)
    )


@app.task(name="app.workers.test_tasks.resume_stale_executions")
def resume_stale_executions(stale_seconds: int = 600):
    """N007 断点续跑：扫描超时未推进的 RUNNING 执行并重新派发

    应由 scheduler 周期性调用（如每 5 分钟）。对每个 stale 执行：
    1. 通过 list_stale_running 查询；
    2. 重新派发 execute_test_suite（task 内会基于 last_step_index 跳过已完成用例）。

    Args:
        stale_seconds: checkpoint_at 距今超过该秒数视为 stale
    """
    async def _resume_async():
        session = await _get_db_session()
        resumed = []
        try:
            repos = Repositories(session)
            stale_executions = await repos.test_execution.list_stale_running(stale_seconds)
            for ex in stale_executions:
                # 反查该 execution 涉及的 test_case_ids
                try:
                    # 防止把查询后已恢复/已进入终态的执行重新派发
                    fresh = await repos.test_execution.get(ex.id)
                    if not fresh or fresh.status != ExecutionStatus.RUNNING:
                        logger.info(
                            f"Skip resuming execution {ex.id}: "
                            f"status={getattr(fresh, 'status', None)}"
                        )
                        continue
                    # 优先使用执行记录持久化的规范用例计划：worker 在首个用例写入结果前
                    # 被杀时 list_case_ids_by_execution 为空，不能据此把可恢复执行误标 ERROR。
                    stored_case_ids = [
                        int(item)
                        for item in (getattr(fresh, "test_case_ids", None) or [])
                        if isinstance(item, int)
                        or (isinstance(item, str) and item.strip().lstrip("-").isdigit())
                    ]
                    case_ids = stored_case_ids or await repos.test_result.list_case_ids_by_execution(ex.id)
                    if not case_ids:
                        logger.info(f"Stale execution {ex.id} has no case_ids, marking as ERROR")
                        await repos.test_execution.update_status(ex.id, ExecutionStatus.ERROR)
                        await session.commit()
                        continue
                    logger.info(f"Resuming stale execution {ex.id} from step {ex.last_step_index}")
                    # 推进 checkpoint_at，避免本轮重新派发后再次被旧查询重复选中
                    await repos.test_execution.update_checkpoint(
                        ex.id, int(fresh.last_step_index or 0)
                    )
                    await session.commit()
                    execute_test_suite.delay(
                        execution_id=ex.id,
                        test_case_ids=case_ids,
                        device_config=ex.device_config,
                    )
                    resumed.append({"execution_id": ex.id, "last_step_index": ex.last_step_index})
                except Exception as e:
                    logger.error(f"Failed to resume execution {ex.id}: {e}")
            return {"resumed": resumed, "count": len(resumed)}
        finally:
            await session.close()

    return run_async(_resume_async())


def _execution_status_value(status) -> str:
    """将 ExecutionStatus / 字符串统一为小写状态值"""
    value = getattr(status, "value", status)
    return str(value)


def _as_utc(value: Optional[datetime]) -> Optional[datetime]:
    """将 datetime 统一为 timezone-aware UTC（naive 视为 UTC）"""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _stale_thresholds(
    pending_stale_seconds: Optional[int],
    running_stale_seconds: Optional[int],
) -> tuple[int, int]:
    """读取 stale 阈值配置，显式参数优先于 settings。"""
    from app.config import get_settings

    settings = get_settings()
    pending = (
        pending_stale_seconds
        if pending_stale_seconds is not None
        else getattr(settings, "execution_stale_pending_seconds", 600)
    )
    running = (
        running_stale_seconds
        if running_stale_seconds is not None
        else getattr(settings, "execution_stale_running_seconds", 3600)
    )
    return max(0, int(pending or 0)), max(0, int(running or 0))


async def _reap_stale_executions_async(
    pending_stale_seconds: Optional[int] = None,
    running_stale_seconds: Optional[int] = None,
):
    """扫描 PENDING/RUNNING 超阈值执行并收敛为 ERROR（不删除记录）。

    判定基准与 repository.list_stale 保持一致：
    - PENDING：created_at
    - RUNNING：COALESCE(checkpoint_at, start_time, created_at)

    单条更新/广播失败只记录日志，不影响其他记录；已进入终态的记录会被跳过，
    因此重复执行是幂等的。
    """
    pending_seconds, running_seconds = _stale_thresholds(
        pending_stale_seconds, running_stale_seconds
    )
    session = await _get_db_session()
    reaped = []
    try:
        repos = Repositories(session)
        stale_executions = await repos.test_execution.list_stale(
            statuses=[ExecutionStatus.PENDING, ExecutionStatus.RUNNING],
            stale_seconds={
                ExecutionStatus.PENDING: pending_seconds,
                ExecutionStatus.RUNNING: running_seconds,
            },
        )

        # 先快照必要字段：单条失败 rollback 会使 ORM 对象过期，
        # 快照可保证后续记录仍能被处理（单条失败不阻断其他）。
        snapshots = []
        for ex in stale_executions:
            snapshots.append({
                "id": ex.id,
                "batch_id": ex.batch_id,
                "status": _execution_status_value(ex.status),
                "notes": ex.notes,
                "start_time": ex.start_time,
                "created_at": ex.created_at,
                "checkpoint_at": ex.checkpoint_at,
                "passed": getattr(ex, "passed_count", 0) or 0,
                "failed": getattr(ex, "failed_count", 0) or 0,
                "errors": getattr(ex, "error_count", 0) or 0,
                "skipped": getattr(ex, "skipped_count", 0) or 0,
                "inconclusive": getattr(ex, "inconclusive_count", 0) or 0,
                "total": getattr(ex, "total_cases", 0) or 0,
            })

        now = datetime.now(timezone.utc)
        for snap in snapshots:
            try:
                status_value = snap["status"]
                if status_value not in ("pending", "running"):
                    # 已是终态（或其他状态），不重复处理
                    continue

                if status_value == "pending":
                    threshold = pending_seconds
                    reference = _as_utc(snap["created_at"])
                else:
                    threshold = running_seconds
                    reference = _as_utc(
                        snap["checkpoint_at"]
                        or snap["start_time"]
                        or snap["created_at"]
                    )

                if reference is None:
                    continue
                if (now - reference).total_seconds() <= threshold:
                    # 查询后已有新进展/尚未超阈值，跳过
                    continue

                duration_reference = _as_utc(
                    snap["start_time"] or snap["created_at"]
                ) or now
                duration = max(0, int((now - duration_reference).total_seconds()))

                suffix = (
                    f" [reaper] stale {status_value.upper()} > {threshold}s"
                )
                notes = (snap["notes"] or "") + suffix

                updated = await repos.test_execution.update(
                    snap["id"],
                    status=ExecutionStatus.ERROR,
                    end_time=now,
                    duration=duration,
                    notes=notes,
                )
                if updated is None:
                    logger.warning(
                        f"Execution {snap['id']} disappeared while reaping, skipped"
                    )
                    continue
                await session.commit()
                _inc_execution_metric(ExecutionStatus.ERROR)

                reaped.append({
                    "id": snap["id"],
                    "batch_id": snap["batch_id"],
                    "previous_status": status_value,
                })
                logger.warning(
                    f"Reaped stale execution {snap['id']} "
                    f"(batch={snap['batch_id']}, previous={status_value}, "
                    f"threshold={threshold}s)"
                )

                # 广播终止事件，让前端停止轮询；失败不影响状态收敛
                try:
                    from app.events.event_bus import get_event_bus
                    event_bus = get_event_bus()
                    await event_bus.publish("execution:progress", {
                        "type": "completed",
                        "batch_id": snap["batch_id"],
                        "execution_id": snap["id"],
                        "status": ExecutionStatus.ERROR.value,
                        "previous_status": status_value,
                        "reason": "stale_reaper",
                        "passed": snap["passed"],
                        "failed": snap["failed"],
                        "errors": snap["errors"],
                        "skipped": snap["skipped"],
                        "total": snap["total"],
                    })
                except Exception as pub_err:
                    logger.warning(
                        f"Failed to broadcast reaper event for execution "
                        f"{snap['id']}: {pub_err}"
                    )
            except Exception as e:
                logger.error(f"Failed to reap execution {snap.get('id')}: {e}")
                try:
                    await session.rollback()
                except Exception:
                    pass

        return {"reaped": reaped, "count": len(reaped)}
    finally:
        await session.close()


@app.task(name="app.workers.test_tasks.reap_stale_executions")
def reap_stale_executions(
    pending_stale_seconds: Optional[int] = None,
    running_stale_seconds: Optional[int] = None,
):
    """自动收敛孤儿/卡死执行：超阈值的 PENDING/RUNNING 置为 ERROR。

    Celery beat 每 300 秒调用一次。阈值默认：
    - PENDING 600 秒（created_at）
    - RUNNING 3600 秒（COALESCE(checkpoint_at, start_time, created_at)）
    """
    return run_async(
        _reap_stale_executions_async(
            pending_stale_seconds=pending_stale_seconds,
            running_stale_seconds=running_stale_seconds,
        )
    )

