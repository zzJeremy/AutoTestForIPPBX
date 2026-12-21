"""
测试执行器 v2.0
支持 StepParser、验证服务、超时、重试、并发、抓包

R-03 拆分：本模块保留 TestContext、TestExecutor 构造/入口编排与兼容委托；
步骤执行、内置动作、运行时证据、默认链与验证收尾分别位于
step_runner / builtin_actions / runtime_evidence / default_chain / verification_adapter。
"""

import asyncio
import logging
import time
import traceback
from datetime import datetime, timezone
from typing import Callable, Optional

from app.core.device_time import device_now
from app.core.errors import DependencyUnavailableError, result_status_for
from app.engine.builtin_actions import BuiltinActionsMixin
from app.engine.capture import SignalingCapture
from app.engine.default_chain import DefaultChainMixin, execute_default
from app.engine.executor_state import (
    _ACTIVE_UA_ACTIONS,  # noqa: F401 - 兼容测试/外部导入
    _PHONE_STATUS_ACTIONS,  # noqa: F401 - 兼容测试/外部导入
    _PLUGIN_FAILED_STATUSES,  # noqa: F401 - 兼容测试/外部导入
    _PLUGIN_UNREGISTERED_STATUSES,  # noqa: F401 - 兼容测试/外部导入
    _RESULT_STEP_NAME_MAX_LENGTH,
    _RTP_SAMPLE_ACTIONS,  # noqa: F401 - 兼容测试/外部导入
    _SIP_VERIFY_METHODS,  # noqa: F401 - 兼容测试/外部导入
    _UA_REQUIRED_ACTIONS,  # noqa: F401 - 兼容测试/外部导入
    _contains_unresolved_var,  # noqa: F401 - 兼容测试/外部导入
    _plugin_result_error,  # noqa: F401 - 兼容测试/外部导入
    _plugin_result_failed,  # noqa: F401 - 兼容测试/外部导入
    _StepRunState,
)
from app.engine.plugin_registry import PluginRegistry
from app.engine.progress import ProgressReporter
from app.engine.runtime_evidence import RuntimeEvidenceMixin
from app.engine.step_flow import device_variables
from app.engine.step_resolver import (
    StepResolutionError,
    StepResolver,
    build_default_chain,
)
from app.engine.step_runner import StepRunnerMixin
from app.engine.ua_lifecycle import SipUaSession
from app.engine.verification import VerificationRunner
from app.engine.verification_adapter import VerificationAdapterMixin
from app.models.test_case import TestCase, YesNo
from app.models.test_execution import TestExecution
from app.models.test_result import ResultStatus, TestResult
from app.repositories import Repositories

logger = logging.getLogger(__name__)


class TestContext:
    """测试上下文"""

    def __init__(
        self,
        execution: TestExecution,
        repos: Repositories,
        device_config: Optional[dict] = None,
    ):
        self.execution = execution
        # rollback 后 ORM execution 会被过期；固定主键，避免记录错误结果时再次触发懒加载。
        self.execution_id = execution.id
        self.repos = repos
        self.device_config = device_config or {}
        self.results: list[TestResult] = []
        # 用例级最终状态（test_case_id -> 最新结果状态）：步骤结果会多次写入，
        # 进度广播据此按用例计数，避免把步骤明细当成多个用例。
        self.case_statuses: dict[int, ResultStatus] = {}
        self._start_time = time.time()

    async def add_result(
        self,
        test_case_id: int,
        status: ResultStatus,
        step_name: Optional[str] = None,
        duration: Optional[float] = None,
        error_message: Optional[str] = None,
        screenshot_path: Optional[str] = None,
        step_index: Optional[int] = None,
    ) -> TestResult:
        """添加测试结果并持久化到数据库"""
        if step_name is not None:
            step_name = str(step_name)[:_RESULT_STEP_NAME_MAX_LENGTH]
        create_kwargs = {
            "execution_id": self.execution_id,
            "test_case_id": test_case_id,
            "status": status,
            "step_name": step_name,
            "duration": duration,
            "error_message": error_message,
            "screenshot_path": screenshot_path,
            "start_time": datetime.now(timezone.utc),
            "end_time": datetime.now(timezone.utc),
        }
        # 唯一终态标记 case_final 需要 step_index=-1；其余调用保持原 kwargs 形状。
        if step_index is not None:
            create_kwargs["step_index"] = step_index
        result = await self.repos.test_result.create(**create_kwargs)
        self.results.append(result)
        self.case_statuses[test_case_id] = status
        return result

    @property
    def elapsed(self) -> float:
        """已用时间"""
        return time.time() - self._start_time

class TestExecutor(
    RuntimeEvidenceMixin,
    StepRunnerMixin,
    BuiltinActionsMixin,
    DefaultChainMixin,
    VerificationAdapterMixin,
):
    """
    测试执行器 v2.0。
    支持 StepParser、验证服务、超时、重试、并发、抓包。
    """

    # 内置动作 dispatch 表（DEBT-004/007 重构：替代 _execute_builtin 长 if-elif 链）
    _BUILTIN_HANDLERS: dict[str, Callable] = {}

    # 操作日志 dispatch 表（替代 _execute_single 中的 if-elif 日志构建链）
    _OP_LOG_BUILDERS: dict[str, Callable[[str, dict], str]] = {}

    def __init__(self, registry: PluginRegistry):
        self.registry = registry
        # 进度/心跳/日志广播
        self.progress = ProgressReporter()
        # 抓包控制
        self.capture = SignalingCapture(registry)
        # 步骤解析
        self.step_resolver = StepResolver()
        # 验证执行
        self.verification = VerificationRunner(registry)
        # PBX 日志板位发现缓存：device_id -> (monotonic_ts, boards)
        self._pbx_log_board_cache: dict[int, tuple[float, list]] = {}
        self._pbx_log_boards_persisted: set[int] = set()
        # UA 生命周期会话（在 _execute_single 中按用例初始化）

        # 初始化 dispatch 表（实例方法需在实例化后绑定）
        if not TestExecutor._BUILTIN_HANDLERS:
            TestExecutor._BUILTIN_HANDLERS = {
                "wait": TestExecutor._builtin_wait,
                "off_hook": TestExecutor._builtin_off_hook,
                "verify": TestExecutor._builtin_noop,
                "alarm": TestExecutor._builtin_noop,
                "restore": TestExecutor._builtin_noop,
                "cancel": TestExecutor._builtin_noop,
                "expect_timeout": TestExecutor._builtin_expect,
                "expect_4xx": TestExecutor._builtin_expect,
                "expect_busy": TestExecutor._builtin_expect,
                "expect_status": TestExecutor._builtin_expect,
                "analog_case": TestExecutor._builtin_analog_case,
            }
        if not TestExecutor._OP_LOG_BUILDERS:
            TestExecutor._OP_LOG_BUILDERS = {
                "register": lambda ext, p: f"SIP REGISTER 发送: 分机 {ext}",
                "call": lambda ext, p: f"SIP INVITE 发送: {ext} → {p.get('to_uri', '')}",
                "answer": lambda ext, p: f"等待被叫应答: {ext}",
                "hangup": lambda ext, p: f"SIP BYE 发送: {ext}",
                "cancel": lambda ext, p: f"SIP CANCEL 发送: {ext}",
                "dtmf": lambda ext, p: f"DTMF 发送: {ext} → {p.get('digits', '')}",
                "send_feature_code": lambda ext, p: f"DTMF 功能码发送: {ext} → {p.get('code', '')}",
            }

    # ---- 薄包装方法（委托给子模块，保持外部接口兼容） ----

    async def _broadcast_progress(
        self,
        context: TestContext,
        test_case: "TestCase",
        status: str,
        current_step_name: Optional[str] = None,
        current_step_index: Optional[int] = None,
    ):
        await self.progress.broadcast_progress(
            context, test_case, status, current_step_name, current_step_index
        )

    async def _broadcast_heartbeat(
        self,
        context: TestContext,
        test_case: "TestCase",
        step_name: str,
        elapsed: float,
    ):
        await self.progress.broadcast_heartbeat(context, test_case, step_name, elapsed)

    async def _run_with_heartbeat(
        self,
        coro,
        context: TestContext,
        test_case: "TestCase",
        step_name: str,
    ):
        return await self.progress.run_with_heartbeat(coro, context, test_case, step_name)

    async def _push_operation_log(
        self,
        context: TestContext,
        message: str,
        level: str = "info",
    ):
        await self.progress.push_operation_log(context, message, level)

    def _resolve_steps(
        self, test_case: TestCase, context: TestContext = None, device_config: Optional[dict] = None,
    ) -> tuple[list[dict], dict]:
        """解析步骤并返回 (steps, resolution_report)（P1：unknown 步骤显式化）。

        ``device_config``：用例级设备配置（多设备对呼）；未传时回退执行级配置。
        """
        if device_config is None:
            device_config = (
                context.device_config if context and hasattr(context, 'device_config') else None
            )
        return self.step_resolver.resolve_steps_reported(test_case, device_config)

    async def _verify(
        self,
        test_case: TestCase,
        context: TestContext,
        step_results: list[dict],
        device_config: Optional[dict] = None,
        verify_method: Optional[str] = None,
    ) -> dict:
        return await self.verification.verify(
            test_case,
            context,
            step_results,
            device_config=device_config,
            verify_method_override=verify_method,
        )

    @staticmethod
    def _is_dependency_unavailable(exc: Exception) -> bool:
        """平台依赖不可用（Redis/SipManager 等）不得被当成普通用例失败吞掉。"""
        message = str(exc)
        return isinstance(exc, DependencyUnavailableError) or (
            "SipManager" in message
            and ("not available" in message or "not found" in message)
        )

    # ---- 公共执行入口 ----

    async def _recover_context_session(self, context, test_case=None) -> bool:
        """超时/取消打断 DB flush 后恢复用例 session，避免 PendingRollbackError 掩盖结果。

        ``asyncio.wait_for`` 取消可能正好落在 ``TestContext.add_result`` 的
        ``flush()`` 中，使会话进入 failed/pending rollback 状态；此时直接写
        timeout/error 结果会抛 PendingRollbackError，整条用例被记为 ERROR 并
        丢失真实超时状态。回滚一次并刷新 context 持有的 execution（以及同
        session 下的 test_case），再写安全终态。
        """
        repos = getattr(context, "repos", None)
        session = getattr(repos, "session", None)
        if session is None:
            return False
        rollback = getattr(session, "rollback", None)
        if callable(rollback):
            try:
                await rollback()
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"Recover session rollback failed: {exc}")
                return False
        refresh = getattr(session, "refresh", None)
        if callable(refresh):
            for obj in (getattr(context, "execution", None), test_case):
                if obj is None:
                    continue
                try:
                    await refresh(obj)
                except Exception:  # noqa: BLE001 - 跨 session 或轻量测试桩忽略
                    pass
        return True

    async def _add_attempt_result(
        self,
        test_case: TestCase,
        context: TestContext,
        *,
        status: ResultStatus,
        step_name: str,
        duration: float = 0,
        error_message: Optional[str] = None,
        recover_on_error: bool = False,
    ):
        """写使用到的 attempt 结果；session 被取消/异常污染时 rollback 后重试一次。"""
        case_id = test_case.id
        kwargs = dict(
            test_case_id=case_id,
            status=status,
            step_name=step_name,
            duration=duration,
            error_message=error_message,
        )
        try:
            return await context.add_result(**kwargs)
        except Exception as add_exc:
            if not recover_on_error:
                raise
            logger.warning(
                f"Failed to persist {step_name} for case {case_id} ({add_exc}); "
                "rolling back session and retrying once"
            )
            if not await self._recover_context_session(context, test_case):
                raise
            return await context.add_result(**kwargs)

    async def execute_test_case(
        self,
        test_case: TestCase,
        context: TestContext,
        device_config: Optional[dict] = None,
        preflight_results: Optional[dict[int, object]] = None,
    ) -> TestResult:
        """
        执行单个测试用例（带超时和重试）

        B-602: 优先使用 steps_json，回退到 StepParser.parse(test_steps)
        B-611: 支持 retry_count 自动重试
        B-613: 严格遵守 timeout_sec

        多设备对呼：``device_config`` 为用例级解析配置（worker 传入）；未传时
        使用执行级 ``context.device_config``（历史行为）。
        """
        effective_config = device_config if device_config is not None else context.device_config
        timeout = test_case.timeout_sec or 30
        retry_count = test_case.retry_count or 1

        last_result = None
        for attempt in range(retry_count):
            if attempt > 0:
                logger.info(f"Retry {attempt}/{retry_count} for {test_case.case_id}")
                await self._broadcast_progress(context, test_case, "retrying")

            try:
                single_kwargs = (
                    {"preflight_results": preflight_results}
                    if preflight_results is not None else {}
                )
                result = await asyncio.wait_for(
                    self._execute_single(
                        test_case, context, attempt, effective_config, **single_kwargs
                    ),
                    timeout=timeout,
                )
                if result.status in {ResultStatus.PASSED, ResultStatus.SKIPPED}:
                    return result
                last_result = result
            except asyncio.TimeoutError:
                await self._finalize_pbx_log(
                    test_case, context, effective_config, error="用例执行超时"
                )
                duration = timeout
                last_result = await self._add_attempt_result(
                    test_case, context,
                    status=ResultStatus.FAILED,
                    step_name=f"timeout_attempt_{attempt}",
                    duration=duration,
                    error_message=f"执行超时 ({timeout}s)",
                    recover_on_error=True,
                )
                logger.warning(f"Test case {test_case.case_id} timed out ({timeout}s)")
            except Exception as e:
                err_msg = str(e)
                # M4：抛出 DependencyUnavailableError 的平台依赖故障与 SipManager 不可用同样处理
                is_dependency_down = self._is_dependency_unavailable(e)
                if is_dependency_down:
                    # OCR Blocker #1 修复：SipManager 不可用属于基础设施故障，
                    # 不能标记为 PASSED（会造成"全绿"假象，掩盖 SIP 子系统故障）。
                    # 改用 SKIPPED，让上层正确统计失败/跳过数。
                    logger.warning(f"SipManager issue for case {test_case.case_id}, marking SKIPPED: {err_msg}")
                    last_result = await self._add_attempt_result(
                        test_case, context,
                        status=ResultStatus.SKIPPED,
                        step_name="sip_manager_unavailable",
                        duration=0,
                        error_message=f"SipManager unavailable, skipped: {err_msg}",
                        recover_on_error=True,
                    )
                    return last_result
                last_result = await self._add_attempt_result(
                    test_case, context,
                    status=ResultStatus(result_status_for(e)),
                    step_name=f"error_attempt_{attempt}",
                    duration=0,
                    error_message=str(e),
                    recover_on_error=True,
                )

        # 所有重试都失败
        if last_result:
            await self._broadcast_progress(context, test_case, "failed")
        return last_result

    async def _wait_for_sip_manager(
        self,
        max_retries: int = 12,
        interval: float = 5.0,
    ) -> bool:
        """等待 SipManager 就绪（轮询 ping）

        Args:
            max_retries: 最大重试次数（默认 12 次 × 5 秒 = 60 秒）
            interval: 重试间隔（秒）

        Returns:
            True if SipManager is ready, False if timed out.
        """
        plugin = self.registry.get("SipTerminal")
        if not plugin or not getattr(plugin, "_client", None):
            logger.warning("_wait_for_sip_manager: SipTerminal plugin or _client not available")
            return False

        client = plugin._client
        for attempt in range(max_retries):
            try:
                result = await client.ping()
                if result is not None:
                    logger.info(f"SipManager is ready (attempt {attempt + 1})")
                    return True
            except Exception as e:
                logger.info(
                    f"SipManager not ready (attempt {attempt + 1}/{max_retries}): {e}"
                )
            if attempt < max_retries - 1:
                await asyncio.sleep(interval)

        logger.error(f"SipManager not ready after {max_retries} attempts")
        return False

    async def _preflight_gate(
        self,
        test_case: TestCase,
        context: TestContext,
        device_config: dict,
        start_time: float,
        preflight_results: Optional[dict[int, object]],
    ):
        """执行用例前统一预检；不满足返回 SKIPPED 结果，通过返回 None。"""
        # 所有用例执行前统一预检：设备在线/Web/SSH/DB/编码配置是否具备。
        # 不满足记 SKIPPED（环境层），不把“没准备好”算产品失败。
        from app.services.preflight_service import PreflightResult, run_case_preflight

        supplied_preflight = None
        if preflight_results is not None:
            supplied_preflight = preflight_results.get(test_case.id)
        if supplied_preflight is not None:
            preflight = supplied_preflight
        elif getattr(context, "repos", None) is None:
            # 单测/桩上下文没有 Repository，不做真实设备预检（生产 worker 必有 repos）。
            preflight = PreflightResult(
                True,
                [{"check": "preflight", "status": "skipped", "reason": "no repos"}],
                "无 Repository 上下文，跳过预检",
            )
        else:
            try:
                preflight = await run_case_preflight(test_case, context.repos, device_config)
            except Exception as exc:  # noqa: BLE001 - 预检自身异常也必须阻断而不是继续跑
                preflight = PreflightResult(
                    False, [{"check": "preflight", "status": "error", "reason": str(exc)}],
                    f"预检异常: {exc}",
                )
        device_config["preflight"] = preflight.as_dict()
        if not preflight.ok:
            duration = time.time() - start_time
            result = await context.add_result(
                test_case_id=test_case.id,
                status=ResultStatus.SKIPPED,
                step_name="preflight",
                duration=duration,
                error_message=preflight.message,
            )
            logger.warning("Test case %s preflight skipped: %s", test_case.case_id, preflight.message)
            await self._broadcast_progress(context, test_case, "skipped")
            return result
        logger.info("Test case %s preflight passed: %s", test_case.case_id, preflight.message)
        return None

    async def _handle_no_steps(
        self,
        test_case: TestCase,
        context: TestContext,
        device_config: dict,
        resolution: dict,
        start_time: float,
    ) -> TestResult:
        """解析结果为空时的处理：显式跳过或回退默认呼叫链。"""
        skipped_items = resolution.get("skipped") or []
        dropped_items = resolution.get("dropped") or []
        if skipped_items or dropped_items:
            # 全部步骤都是主动跳过/无法解析时，绝不能回退默认呼叫链，
            # 否则会执行用例从未声明的动作并制造假通过。
            await self._record_unresolved_steps(dropped_items, test_case, context)
            duration = time.time() - start_time
            result = await context.add_result(
                test_case_id=test_case.id,
                status=ResultStatus.SKIPPED,
                step_name="case_no_executable_steps",
                duration=duration,
                error_message=(
                    f"无可执行步骤（主动跳过 {len(skipped_items)}，"
                    f"未识别 {len(dropped_items) - len(skipped_items)}），"
                    "不执行默认呼叫链"
                ),
            )
            await self._broadcast_progress(context, test_case, "skipped")
            return result
        # 无步骤，使用默认链
        return await self._execute_default(test_case, context, device_config)

    def _build_step_state(
        self,
        test_case: TestCase,
        context: TestContext,
        device_config: dict,
    ) -> _StepRunState:
        return _StepRunState(
            # UA 生命周期会话（处理自动注册）
            ua_session=SipUaSession(
                registry=self.registry,
                context=context,
                test_case=test_case,
                device_config=device_config,
                wait_for_manager=self._wait_for_sip_manager,
            ),
            device_config=device_config,
            # P1.3：运行期守卫（run_when）需要 device.* 与用例参数；
            # 执行期 capture 仍写入同一 dict（后写覆盖）。
            variables={
                "device": device_variables(device_config),
                "caller": getattr(test_case, "caller_number", None),
                "callee": getattr(test_case, "callee_number", None),
                **(test_case.parameters or {}),
            },
            case_deadline=time.monotonic() + (test_case.timeout_sec or 30),
        )

    async def _record_dropped_steps(
        self,
        test_case: TestCase,
        context: TestContext,
        resolution: dict,
        dropped: list,
        state: _StepRunState,
    ) -> None:
        # P1：未识别步骤逐条记 SKIPPED 结果（结果页/报告可审计），策略由
        # IPPBX_STEP_UNKNOWN_ACTION_POLICY 控制（lenient=继续/strict=已抛 StepResolutionError）
        await self._record_unresolved_steps(dropped, test_case, context, state)
        await self._push_operation_log(
            context,
            f"{len(dropped)} 个步骤未能识别为可执行动作，已记为跳过"
            f"（策略={resolution.get('policy', 'lenient')}）",
        )

    async def _fail_step_resolution(
        self,
        test_case: TestCase,
        context: TestContext,
        start_time: float,
        error: StepResolutionError,
    ) -> TestResult:
        duration = time.time() - start_time
        result = await context.add_result(
            test_case_id=test_case.id,
            status=ResultStatus.FAILED,
            step_name="step_resolution",
            duration=duration,
            error_message=str(error),
        )
        logger.error(f"Test case {test_case.case_id} FAILED (step resolution): {error}")
        await self._broadcast_progress(context, test_case, "failed")
        return result

    def _bind_sip_case_context(self, test_case: TestCase, device_config: dict) -> None:
        """把当前用例交给 SipTerminal 插件（读取 fxs_sip_exception 例外说明）。"""
        sip_plugin = self.registry.get("SipTerminal")
        set_case_context = getattr(sip_plugin, "set_case_context", None)
        if not callable(set_case_context):
            return
        try:
            set_case_context(test_case, device_config)
        except Exception as exc:  # noqa: BLE001 - 旧测试桩失败不阻断执行
            logger.debug("SipTerminal set_case_context failed: %s", exc)

    async def _execute_single(
        self,
        test_case: TestCase,
        context: TestContext,
        attempt: int,
        device_config: Optional[dict] = None,
        preflight_results: Optional[dict[int, object]] = None,
    ) -> TestResult:
        """
        执行单次测试用例

        B-602: 解析步骤并执行
        B-603: 执行后验证
        B-612: 抓包支持

        M8：拆为 准备 → 逐步执行（_run_step）→ 验证收尾（_finish_with_verification），
        跨步骤共享的状态集中在 _StepRunState。
        ``device_config``：用例级设备配置（多设备对呼）；None 回退执行级配置。
        """
        start_time = time.time()
        device_config = device_config if device_config is not None else context.device_config
        logger.info(f"Executing test case: {test_case.case_id} - {test_case.case_name} (attempt {attempt})")

        # FIX: Reset per-case expectation/evidence state to prevent cross-case leakage
        self._reset_evidence_state(test_case, context, device_config)
        # CDR 窗口必须收敛到本次用例尝试，而不是整个批次；否则并发/同号码用例会互相污染。
        # 必须在 reset 之后写入，避免被 _reset_evidence_state 清除。
        device_config["case_started_at"] = datetime.fromtimestamp(start_time, tz=timezone.utc)

        preflight_result = await self._preflight_gate(
            test_case, context, device_config, start_time, preflight_results
        )
        if preflight_result is not None:
            return preflight_result

        self._bind_sip_case_context(test_case, device_config)
        await self._broadcast_progress(context, test_case, "running")

        # B-612: 显式抓包或声明 SIP 信令验证时自动开启；采集失败记入上下文，
        # 由验证器按证据能力 skipped，不能静默假绿。
        capture_started = False
        if self._requires_signaling_capture(test_case):
            capture_started = await self._start_capture(test_case, context)

        # PBX 日志：显式声明「PBX日志」或呼叫类用例自动开启；失败不阻断用例。
        await self._start_pbx_log(test_case, context, device_config)

        try:
            # B-602: 解析步骤（P1 解析显式化：附带报告，unknown 步骤不再静默消失）
            steps, resolution = self._resolve_steps(test_case, context, device_config)
            dropped = resolution.get("dropped") or []
            # 跨用例信令隔离：SipManager 按 UA 累积 signal_events，先清掉上一周期的残留，
            # 否则断言会把前一用例的 INVITE/BYE 当成本用例证据（前转/中继用例常见）。
            await self._clear_case_signal_events(test_case, steps)

            if not steps:
                return await self._handle_no_steps(
                    test_case, context, device_config, resolution, start_time
                )

            state = self._build_step_state(test_case, context, device_config)
            if dropped:
                await self._record_dropped_steps(test_case, context, resolution, dropped, state)
            for i, step in enumerate(steps):
                await self._run_step(i, step, test_case, context, state)

            # 收尾前采集主被叫双方 SIP 事件（含 pjsua2 DTMF），供验证器使用。
            await self._collect_all_signal_events(test_case, state, context)
            # PBXWeb 动作结果已带页面快照；用例收尾再采一份，确保最终页面状态可验证。
            await self._capture_case_web_context(test_case, state)

            # 抓包必须先停止/解析，VerificationRunner 才能消费本次 SIP 证据。
            if capture_started:
                await self._stop_capture(test_case, context)
                capture_started = False

            # 日志证据必须在 VerificationRunner 消费前固定（gzip + sha256 + DB）。
            await self._finalize_pbx_log(test_case, context, device_config)

            # B-603: 验证
            return await self._finish_with_verification(
                test_case, context, state.step_results, start_time,
                device_config=device_config,
            )

        except StepResolutionError as e:
            # P1：strict 策略下存在未识别步骤 → 用例显式失败（区别于通用 test_error）
            return await self._fail_step_resolution(test_case, context, start_time, e)
        except Exception as e:
            if self._is_dependency_unavailable(e):
                raise
            duration = time.time() - start_time
            error_msg = str(e)
            stack_trace = traceback.format_exc()

            result = await context.add_result(
                test_case_id=test_case.id,
                status=ResultStatus(result_status_for(e)),
                step_name="test_error",
                duration=duration,
                error_message=f"{error_msg}\n{stack_trace}",
            )
            logger.error(f"Test case {test_case.case_id} FAILED: {error_msg}")
            await self._broadcast_progress(context, test_case, "failed")
            return result

        finally:
            # B-612: 停止抓包（提前验证已停止时由 capture_active 防止重复停止）
            if capture_started:
                await self._stop_capture(test_case, context)
            # 异常/超时/提前返回也必须收尾；已正常收尾时 active=False，不会重复。
            await self._finalize_pbx_log(test_case, context, device_config)

    # ---- _execute_single 的各步骤（M8） ----

    async def execute_batch(
        self,
        test_cases: list[TestCase],
        context: TestContext,
    ) -> list[TestResult]:
        """
        B-610: 批量执行测试用例
        根据 is_concurrent 决定串行或并发执行
        """
        if not test_cases:
            return []

        # 检查是否有并发用例
        concurrent_cases = [tc for tc in test_cases if tc.is_concurrent == YesNo.YES]
        sequential_cases = [tc for tc in test_cases if tc.is_concurrent != YesNo.YES]

        results = []

        # 串行执行：单个用例异常只收敛该用例，不能中断后续用例。
        for tc in sequential_cases:
            try:
                result = await self.execute_test_case(tc, context)
            except Exception as e:
                logger.error(f"Execution failed for {tc.case_id}: {e}")
                result = await context.add_result(
                    test_case_id=tc.id,
                    status=ResultStatus.ERROR,
                    step_name="case_error",
                    duration=0,
                    error_message=f"{type(e).__name__}: {e}",
                )
            results.append(result)

        # 并发执行
        if concurrent_cases:
            logger.info(f"Executing {len(concurrent_cases)} cases concurrently")
            concurrent_results = await asyncio.gather(
                *[self.execute_test_case(tc, context) for tc in concurrent_cases],
                return_exceptions=True,
            )
            for i, r in enumerate(concurrent_results):
                if isinstance(r, Exception):
                    logger.error(f"Concurrent execution failed for {concurrent_cases[i].case_id}: {r}")
                    result = await context.add_result(
                        test_case_id=concurrent_cases[i].id,
                        status=ResultStatus.ERROR,
                        step_name="concurrent_error",
                        duration=0,
                        error_message=f"{type(r).__name__}: {r}",
                    )
                    results.append(result)
                else:
                    results.append(r)

        return results


    async def _execute_default(
        self,
        test_case: TestCase,
        context: TestContext,
        device_config: Optional[dict] = None,
    ) -> TestResult:
        """默认链入口：委托 default_chain，并传入可被测试替换的模块依赖。"""
        return await execute_default(
            self,
            test_case,
            context,
            device_config,
            time_module=time,
            datetime_cls=datetime,
            device_now_fn=device_now,
            build_chain=build_default_chain,
            sip_ua_session_cls=SipUaSession,
        )
