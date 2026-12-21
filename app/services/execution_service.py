"""
测试执行的提交与重试（M10）

原先写在 app/api/test_api.py 的 run_test / retry_execution 里，两处各有一份
"建执行记录 → 投递 Celery 任务 → 投递失败则标记 ERROR"的逻辑。

本模块不导入 app.workers / app.engine（services 位于它们之下），任务投递函数与
批次号生成函数由 API 层注入，测试时可直接替换。
"""

import logging
from dataclasses import dataclass
from typing import Callable, Optional

from sqlalchemy import update

from app.core.errors import (
    ConflictError,
    DependencyUnavailableError,
    InvalidInputError,
    NotFoundError,
)
from app.models.test_execution import ExecutionStatus, TestExecution, TriggerType
from app.models.test_result import ResultStatus
from app.services.device_config import resolve_current_device_config, resolve_device_config

logger = logging.getLogger(__name__)


class EnqueueFailedError(DependencyUnavailableError):
    """执行任务投递到队列失败（Celery / Redis 不可用）"""

    code = "enqueue_failed"
    public_message = "Failed to enqueue test execution task"


ENQUEUE_FAILED_MESSAGE = "Failed to enqueue test execution task"


@dataclass(frozen=True)
class SubmittedExecution:
    batch_id: str
    execution_id: int
    total_cases: int


@dataclass(frozen=True)
class ExecutionControlResult:
    """F011 暂停/继续结果；changed=False 表示重复请求未改变状态。"""

    batch_id: str
    execution_id: int
    status: str
    last_step_index: int
    changed: bool


class ExecutionService:
    """
    Args:
        repos: Repositories 容器（需要 test_execution / test_result / session）
        enqueue: 投递执行任务，签名同 execute_test_suite.delay(execution_id=, test_case_ids=, device_config=)
        new_batch_id: 生成批次号
    """

    def __init__(self, repos, enqueue: Callable[..., object], new_batch_id: Callable[[], str]):
        self._repos = repos
        self._enqueue = enqueue
        self._new_batch_id = new_batch_id

    async def submit(
        self,
        test_case_ids: list[int],
        device_config: Optional[dict] = None,
        triggered_by: Optional[str] = None,
        notes: Optional[str] = None,
        device_id: Optional[int] = None,
        plan_id: Optional[str] = None,
    ) -> SubmittedExecution:
        """创建执行记录并投递任务。

        传 ``device_id`` 时从 DB 解析设备配置；显式 ``device_config`` 字段覆盖
        解析值。未传设备 ID 且没有显式配置时，按唯一设备自动解析；零设备直接
        失败，多台设备时明确报错要求选择（不静默回退全局默认 3U）。用例上绑定
        的主叫/被叫设备（caller_device_id/callee_device_id）由 worker 在执行期
        按用例解析并覆盖本配置。重试不调用本方法，继续复制原执行记录的完整
        ``device_config``。传 ``plan_id``（测试方案业务 ID）时记录方案触发来源。
        """
        if device_id is None and not device_config:
            resolved_device_config = await resolve_current_device_config(self._repos.device)
        else:
            resolved_device_config = await resolve_device_config(
                self._repos.device,
                device_id=device_id,
                overrides=device_config,
            )
        batch_id = self._new_batch_id()
        return await self._create_and_enqueue(
            batch_id=batch_id,
            case_ids=test_case_ids,
            device_config=resolved_device_config,
            triggered_by=triggered_by or "api",
            notes=notes,
            plan_id=plan_id,
            log_prefix="execution",
        )

    async def retry(
        self,
        batch_id: str,
        test_case_id: Optional[int] = None,
        only_failed: bool = False,
    ) -> SubmittedExecution:
        """按原批次创建新批次重试。

        未传 ``test_case_id`` 且 ``only_failed=False`` 时保持整批重试兼容；
        显式传入 ``test_case_id`` 时仅重试该用例；``only_failed=True`` 时批量
        重试原批次中最新结果为 failed/error/timeout 的全部用例。后两者都只
        接受真实失败的用例。新批次始终复制原 ``device_config``，避免调用方
        重新选择设备导致测试条件漂移。

        Raises:
            NotFoundError: 原批次不存在
            InvalidInputError: 原批次没有结果记录、参数冲突、指定用例不属于/
                未失败，或没有失败用例可批量重试
            EnqueueFailedError: 投递失败
        """
        execution = await self._repos.test_execution.get_by_batch_id(batch_id)
        if not execution:
            raise NotFoundError(f"Execution {batch_id} not found")

        # 通过原执行结果反查 case_ids（去重，保持原执行顺序的稳定）
        original_case_ids = await self._repos.test_result.list_case_ids_by_execution(execution.id)
        if not original_case_ids:
            raise InvalidInputError(f"原执行 {batch_id} 无结果记录，无法重试；请改用 /test/run 接口")

        if test_case_id is not None and only_failed:
            raise InvalidInputError("test_case_id 与 only_failed 不能同时使用")

        latest_by_case: dict[int, object] = {}
        latest_loaded = False

        async def _load_latest() -> dict[int, object]:
            nonlocal latest_loaded
            if latest_loaded:
                return latest_by_case
            # list_by_execution 按结果 ID 倒序；取每个用例最新一条结果，避免
            # 把“中途失败后重试通过”的用例误判为失败。
            results = await self._repos.test_result.list_by_execution(execution.id)
            latest_ids: dict[int, int] = {}
            for position, result in enumerate(results):
                case_id = result.test_case_id
                result_id = getattr(result, "id", position)
                if case_id not in latest_ids or result_id >= latest_ids[case_id]:
                    latest_ids[case_id] = result_id
                    latest_by_case[case_id] = result
            latest_loaded = True
            return latest_by_case

        if test_case_id is None and not only_failed:
            case_ids = list(original_case_ids)
            notes = f"Retry of execution {execution.id} ({batch_id})"
        elif only_failed:
            latest_map = await _load_latest()
            failed_ids = [
                case_id
                for case_id in original_case_ids
                if self._is_retryable_status(latest_map.get(case_id))
            ]
            if not failed_ids:
                raise InvalidInputError(f"原执行 {batch_id} 没有失败/错误/超时用例可重试")
            case_ids = failed_ids
            notes = f"Retry failed cases of execution {execution.id} ({batch_id})"
        else:
            if test_case_id is not None and test_case_id <= 0:
                raise InvalidInputError("test_case_id 必须为正整数")
            if test_case_id not in original_case_ids:
                raise InvalidInputError(f"用例 {test_case_id} 不属于原批次 {batch_id}")

            latest_map = await _load_latest()
            if not self._is_retryable_status(latest_map.get(test_case_id)):
                raise InvalidInputError(f"用例 {test_case_id} 没有失败结果，不能单独重试")
            case_ids = [test_case_id]
            notes = f"Retry test_case_id={test_case_id} of execution {execution.id} ({batch_id})"

        new_batch_id = self._new_batch_id()
        return await self._create_and_enqueue(
            batch_id=new_batch_id,
            case_ids=case_ids,
            device_config=execution.device_config,
            triggered_by="retry",
            notes=notes,
            log_prefix="retry execution",
        )

    @staticmethod
    def _is_retryable_status(result: object) -> bool:
        status = getattr(result, "status", None)
        status = getattr(status, "value", status)
        return status in {
            ResultStatus.FAILED.value,
            ResultStatus.ERROR.value,
            ResultStatus.TIMEOUT.value,
        }

    async def _create_and_enqueue(
        self, *, batch_id, case_ids, device_config, triggered_by, notes, log_prefix,
        plan_id=None,
    ) -> SubmittedExecution:
        """建执行记录 → 提交 → 投递任务（submit/retry 共用）。"""
        execution = await self._repos.test_execution.create(
            batch_id=batch_id,
            status=ExecutionStatus.PENDING,
            trigger_type=TriggerType.MANUAL,
            triggered_by=triggered_by,
            total_cases=len(case_ids),
            device_config=device_config,
            test_case_ids=list(case_ids),
            notes=notes,
            plan_id=plan_id,
        )
        # API-07：先提交，保证 worker 拿到 execution_id 时能读到记录。
        await self._repos.session.commit()
        await self._enqueue_or_mark_error(
            execution.id, case_ids, device_config,
            log_label=f"{log_prefix} {execution.id} (batch {batch_id})",
        )
        return SubmittedExecution(batch_id, execution.id, len(case_ids))

    async def pause(self, batch_id: str) -> ExecutionControlResult:
        """F011：请求暂停；worker 在下一个用例边界前不再启动新用例。

        PENDING/RUNNING -> PAUSED。重复暂停直接返回，不更新 checkpoint。
        条件 UPDATE 避免两个并发暂停请求都写入成功。
        """
        execution = await self._repos.test_execution.get_by_batch_id(batch_id)
        if not execution:
            raise NotFoundError(f"Execution {batch_id} not found")
        changed = await self._transition_status(
            execution,
            target=ExecutionStatus.PAUSED,
            allowed=(ExecutionStatus.PENDING, ExecutionStatus.RUNNING),
        )
        return self._control_result(execution, changed)

    async def resume(self, batch_id: str) -> ExecutionControlResult:
        """F011：从 checkpoint 继续同一批次，不创建新批次。

        仅在 PAUSED -> RUNNING 的竞争成功后投递一次任务；重复继续不会重复
        投递。投递失败恢复 PAUSED，checkpoint 与已有结果保持不变。
        """
        execution = await self._repos.test_execution.get_by_batch_id(batch_id)
        if not execution:
            raise NotFoundError(f"Execution {batch_id} not found")

        current = self._status_value(execution.status)
        if current in {ExecutionStatus.RUNNING.value, ExecutionStatus.PENDING.value}:
            return self._control_result(execution, changed=False)
        if current != ExecutionStatus.PAUSED.value:
            raise ConflictError(f"执行 {batch_id} 当前状态为 {current}，不能继续")

        case_ids = list(getattr(execution, "test_case_ids", None) or [])
        if not case_ids:
            # 兼容迁移前创建、尚无 test_case_ids 字段值的历史批次。
            case_ids = await self._repos.test_result.list_case_ids_by_execution(execution.id)
        if not case_ids:
            raise InvalidInputError(f"暂停执行 {batch_id} 无用例列表，无法继续")

        changed = await self._transition_status(
            execution,
            target=ExecutionStatus.RUNNING,
            allowed=(ExecutionStatus.PAUSED,),
        )
        if not changed:
            return self._control_result(execution, changed=False)

        try:
            self._enqueue(
                execution_id=execution.id,
                test_case_ids=case_ids,
                device_config=execution.device_config,
            )
        except Exception as exc:
            logger.exception(f"Failed to resume execution {execution.id}: {exc}")
            try:
                await self._repos.test_execution.update_status(
                    execution.id, ExecutionStatus.PAUSED
                )
                await self._repos.session.commit()
            except Exception:
                logger.warning(
                    f"Failed to restore execution {execution.id} to PAUSED after enqueue failure"
                )
            raise EnqueueFailedError(ENQUEUE_FAILED_MESSAGE) from exc

        logger.info(f"Celery task enqueued to resume execution {execution.id} (batch {batch_id})")
        return self._control_result(execution, changed=True)

    @staticmethod
    def _status_value(status) -> str:
        return str(getattr(status, "value", status))

    def _control_result(self, execution, changed: bool) -> ExecutionControlResult:
        return ExecutionControlResult(
            batch_id=execution.batch_id,
            execution_id=execution.id,
            status=self._status_value(execution.status),
            last_step_index=int(getattr(execution, "last_step_index", 0) or 0),
            changed=changed,
        )

    async def _transition_status(
        self,
        execution,
        target: ExecutionStatus,
        allowed: tuple[ExecutionStatus, ...],
    ) -> bool:
        """原子状态转换；重复请求返回 False，非法状态抛 409。"""
        current = self._status_value(execution.status)
        if current == target.value:
            return False
        if current not in {status.value for status in allowed}:
            raise ConflictError(f"执行 {execution.batch_id} 当前状态为 {current}，不能暂停/继续")

        result = await self._repos.session.execute(
            update(TestExecution)
            .where(TestExecution.id == execution.id, TestExecution.status.in_(allowed))
            .values(status=target)
        )
        await self._repos.session.commit()
        if result.rowcount == 1:
            execution.status = target
            return True

        # 并发请求可能已抢先完成同一转换；重新读取以区分幂等与非法状态。
        fresh = await self._repos.test_execution.get_by_batch_id(execution.batch_id)
        if fresh and self._status_value(fresh.status) == target.value:
            execution.status = fresh.status
            execution.last_step_index = getattr(fresh, "last_step_index", 0) or 0
            return False
        if fresh is None:
            raise NotFoundError(f"Execution {execution.batch_id} not found")
        raise ConflictError(
            f"执行 {execution.batch_id} 当前状态为 {self._status_value(fresh.status)}，不能暂停/继续"
        )

    async def _enqueue_or_mark_error(
        self, execution_id: int, test_case_ids: list[int], device_config: Optional[dict], log_label: str
    ) -> None:
        """投递任务（FUNC-032：直接 .delay()，不经 BackgroundTasks）；失败时把执行记录标记为 ERROR"""
        try:
            self._enqueue(
                execution_id=execution_id,
                test_case_ids=test_case_ids,
                device_config=device_config,
            )
            logger.info(f"Celery task enqueued for {log_label}")
        except Exception as enqueue_err:
            logger.exception(f"Failed to enqueue Celery task for {log_label}: {enqueue_err}")
            try:
                await self._repos.test_execution.update_status(execution_id, ExecutionStatus.ERROR)
                await self._repos.session.commit()
            except Exception:
                logger.warning(f"Failed to mark {log_label} as ERROR after enqueue failure")
            raise EnqueueFailedError(ENQUEUE_FAILED_MESSAGE) from enqueue_err
