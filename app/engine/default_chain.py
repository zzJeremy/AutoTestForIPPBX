"""默认呼叫链执行与默认验证（R-03 拆分）。

从 TestExecutor 迁出的无步骤用例默认链、CDR 采集与 SIP/CDR 默认验证逻辑。
行为保持不变；由 TestExecutor 继承混入类调用，_execute_default 通过门面薄包装
传入可被测试替换的 build_default_chain/device_now 等运行期依赖。
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Optional

from app.core.device_time import device_now, to_device_naive
from app.core.errors import result_status_for
from app.engine.executor_state import (
    _PHONE_STATUS_ACTIONS,
    _PLUGIN_UNREGISTERED_STATUSES,
    _UA_REQUIRED_ACTIONS,
    _plugin_result_error,
    _plugin_result_failed,
    _StepRunState,
)
from app.engine.step_resolver import build_default_chain
from app.engine.ua_lifecycle import SipUaSession
from app.engine.verification import VerificationRunner, _close_collector, _open_collector
from app.models.test_case import MODULE_TO_DOMAIN
from app.models.test_result import ResultStatus, TestResult

if TYPE_CHECKING:
    from app.engine.executor import TestContext
    from app.models.test_case import TestCase

# 保持日志记录器名与原执行器一致，兼容既有日志过滤与 caplog 断言。
logger = logging.getLogger("app.engine.executor")


def _resolve_default_chain_inputs(executor, test_case, domain, device_config, build_chain):
    """解析默认链所需的设置、验证策略与动作链。"""
    from app.config import get_settings
    from app.core.sip_registrar import first_registrar
    from app.services.device_config import callee_device_config

    settings = get_settings()
    policy = getattr(settings, "verify_policy", "strict") or "strict"
    registrar = (
        (device_config or {}).get("sip_registrar")
        or (device_config or {}).get("registrar")
        or settings.sip_registrar
        or ""
    )
    registrar = first_registrar(str(registrar))
    # 跨机对呼：被叫 UA 注册到对端设备（嵌套 callee_device）
    callee_cfg = callee_device_config(device_config)
    callee_registrar = ""
    if callee_cfg:
        callee_registrar = (
            callee_cfg.get("sip_registrar")
            or callee_cfg.get("registrar")
            or ""
        )
        callee_registrar = first_registrar(str(callee_registrar)) if callee_registrar else ""
    chain = build_chain(
        domain=domain,
        test_case=test_case,
        registrar=registrar,
        device_config=device_config,
        callee_registrar=callee_registrar or None,
    )
    return settings, policy, chain


async def _collect_default_cdr_checked(
    executor,
    domain,
    test_case,
    context,
    device_config,
    settings,
    start_time,
    *,
    time_module,
    datetime_cls,
    device_now_fn,
):
    """采集默认链 CDR；异常收敛为 SKIPPED 结果并返回 (None, result)。"""
    device_tz = getattr(settings, "device_timezone", "Asia/Shanghai")
    try:
        cdr_records = await executor._collect_default_cdr(
            domain,
            test_case,
            since=to_device_naive(
                datetime_cls.fromtimestamp(start_time, tz=timezone.utc),
                device_tz,
            ),
            until=to_device_naive(device_now_fn(device_tz), device_tz),
            repos=getattr(context, "repos", None),
            device_config=device_config,
        )
    except Exception as exc:
        duration = time_module.time() - start_time
        result = await context.add_result(
            test_case_id=test_case.id,
            status=ResultStatus.SKIPPED,
            step_name="default_cdr_collection_failed",
            duration=duration,
            error_message=f"CDR 采集失败: {exc}",
        )
        logger.warning("Default chain CDR collection unavailable: %s", exc)
        return None, result
    return cdr_records, None


def _summarize_default_verification(sip_result, cdr_result, extra_results):
    failed_parts = []
    skipped_parts = []
    for name, result in (("sip_signal", sip_result), ("cdr", cdr_result)):
        if result.status in {"skipped", "inconclusive"}:
            skipped_parts.append(f"{name}: {result.message}")
        elif not result.passed:
            failed_parts.append(f"{name}: {result.message}")
    for result in extra_results:
        if result.status in {"skipped", "inconclusive"}:
            skipped_parts.append(f"{result.verifier}: {result.message}")
        elif not result.passed:
            failed_parts.append(f"{result.verifier}: {result.message}")
    return failed_parts, skipped_parts


async def _record_default_verify_outcome(
    context, test_case, duration, failed_parts, skipped_parts
):
    if failed_parts:
        result = await context.add_result(
            test_case_id=test_case.id,
            status=ResultStatus.FAILED,
            step_name="default_verify_failed",
            duration=duration,
            error_message="; ".join(failed_parts),
        )
        logger.warning(f"Test case {test_case.case_id} default chain FAILED: {'; '.join(failed_parts)}")
        return result
    if skipped_parts:
        return await context.add_result(
            test_case_id=test_case.id,
            status=ResultStatus.SKIPPED,
            step_name="default_verify_skipped",
            duration=duration,
            error_message="; ".join(skipped_parts),
        )
    result = await context.add_result(
        test_case_id=test_case.id,
        status=ResultStatus.PASSED,
        step_name="default_complete",
        duration=duration,
    )
    logger.info(f"Test case {test_case.case_id} default chain PASSED ({duration:.2f}s)")
    return result


async def execute_default(
    executor,
    test_case: TestCase,
    context: TestContext,
    device_config: Optional[dict] = None,
    *,
    time_module=time,
    datetime_cls=datetime,
    device_now_fn=device_now,
    build_chain=build_default_chain,
    sip_ua_session_cls=SipUaSession,
) -> TestResult:
    """
    执行默认测试（无 steps 定义时）。
    按功能域选择插件并调用其域语义默认动作链。

    M8：拆为 选插件 → 执行动作链 → CDR 预采集 → SIP 信令验证 → CDR 验证 → 汇总。
    ``device_config``：用例级设备配置（多设备对呼）；None 回退执行级配置。
    """
    start_time = time_module.time()
    device_config = device_config if device_config is not None else context.device_config
    domain = executor._domain_of(test_case)

    plugin = executor.registry.get_for_domain(domain)
    if not plugin:
        duration = time_module.time() - start_time
        return await context.add_result(
            test_case_id=test_case.id,
            status=ResultStatus.SKIPPED,
            step_name="no_plugin",
            duration=duration,
            error_message=f"No plugin for domain: {domain}",
        )

    # 各域默认步骤链
    settings, policy, chain = _resolve_default_chain_inputs(
        executor, test_case, domain, device_config, build_chain
    )
    if not chain:
        return await executor._default_status_check(plugin, test_case, context, start_time)

    # UA 生命周期会话（处理自动注册前置检查）
    ua_session = sip_ua_session_cls(
        registry=executor.registry,
        context=context,
        test_case=test_case,
        device_config=device_config,
    )

    state = _StepRunState(
        ua_session=ua_session,
        device_config=device_config,
        case_deadline=time_module.monotonic() + (test_case.timeout_sec or 30),
    )

    try:
        hangup_result = await executor._run_default_chain(
            chain, plugin, test_case, context, ua_session, state=state,
        )
        # 默认链同样先停止/解析抓包，再运行内联验证。
        capture_state = (context.device_config.get("capture_states") or {}).get(
            test_case.case_id, {}
        )
        if capture_state.get("active"):
            await executor._stop_capture(test_case, context)
        duration = time_module.time() - start_time

        cdr_records, cdr_failure = await _collect_default_cdr_checked(
            executor, domain, test_case, context, device_config, settings, start_time,
            time_module=time_module, datetime_cls=datetime_cls, device_now_fn=device_now_fn,
        )
        if cdr_failure is not None:
            return cdr_failure
        sip_result = await executor._verify_default_sip_result(
            hangup_result, test_case, context, cdr_records,
            policy=policy, device_config=device_config,
        )
        cdr_result = await executor._verify_default_cdr_result(
            domain, test_case, cdr_records, policy=policy
        )
        extra_results = await executor._verify_default_extra_methods(
            test_case, context, device_config, state, policy,
        )

        failed_parts, skipped_parts = _summarize_default_verification(
            sip_result, cdr_result, extra_results
        )
        return await _record_default_verify_outcome(
            context, test_case, duration, failed_parts, skipped_parts
        )

    except Exception as e:
        duration = time_module.time() - start_time
        result = await context.add_result(
            test_case_id=test_case.id,
            status=ResultStatus(result_status_for(e)),
            step_name="default_error",
            duration=duration,
            error_message=str(e),
        )
        logger.error(f"Test case {test_case.case_id} default chain FAILED: {e}")
        return result


class DefaultChainMixin:
    """默认链与默认验证。"""

    # ---- 默认链（用例没有步骤时） ----

    @staticmethod
    def _domain_of(test_case: TestCase) -> str:
        """兼容新旧字段：module → domain。

        M8 修复：旧 domain 字段是字符串列，原先调用 .value 会抛 AttributeError
        （module 为空、domain 有值时整个用例报错）。
        """
        if test_case.module:
            return MODULE_TO_DOMAIN.get(test_case.module.value, test_case.module.value)
        if test_case.domain:
            return getattr(test_case.domain, "value", test_case.domain)
        return ""

    @staticmethod
    async def _default_status_check(plugin, test_case: TestCase, context: TestContext, start_time: float) -> TestResult:
        """该域没有默认动作链：只查询一次终端状态（必须检查返回值）"""
        duration = time.time() - start_time
        try:
            status = await plugin.execute("status", ua_id=test_case.caller_number or "")
            # 没有返回可判定状态 = 证据不足，不能当 PASSED。
            if not isinstance(status, dict) or not status:
                return await context.add_result(
                    test_case_id=test_case.id,
                    status=ResultStatus.INCONCLUSIVE,
                    step_name="default_status",
                    duration=duration,
                    error_message="状态查询未返回可判定结果（证据不足）",
                )
            status_text = str(status.get("status") or "").strip().lower()
            if (
                _plugin_result_failed("status", status)
                or status.get("registered") is False
                or status_text in _PLUGIN_UNREGISTERED_STATUSES
            ):
                return await context.add_result(
                    test_case_id=test_case.id,
                    status=ResultStatus.FAILED,
                    step_name="default_status",
                    duration=duration,
                    error_message=_plugin_result_error("status", status),
                )
            return await context.add_result(
                test_case_id=test_case.id,
                status=ResultStatus.PASSED,
                step_name="default_status",
                duration=duration,
            )
        except Exception as e:
            return await context.add_result(
                test_case_id=test_case.id,
                status=ResultStatus(result_status_for(e)),
                step_name="default_status",
                duration=duration,
                error_message=str(e),
            )

    async def _run_default_chain(
        self, chain, plugin, test_case: TestCase, context: TestContext, ua_session,
        state: Optional["_StepRunState"] = None,
    ) -> Optional[dict]:
        """按默认链逐步执行，返回 hangup 的结果（含 signal_events），没有则为 None"""
        hangup_result = None
        for step_name, action, params_builder in chain:
            params = params_builder(test_case)

            # 呼叫/挂机等操作的前置条件：UA 必须已注册
            if action in _UA_REQUIRED_ACTIONS:
                ua_id = params.get("from_ua") or params.get("ua_id")
                if ua_id and ua_id not in ua_session.registered_uas:
                    logger.warning(f"UA {ua_id} not registered before {action}, checking registration status...")
                    try:
                        status = await plugin.execute("status", ua_id=ua_id)
                        if status.get("registered") or status.get("status") == "registered":
                            ua_session.mark_registered(ua_id)
                        else:
                            raise RuntimeError(f"UA {ua_id} not registered, cannot execute {action}")
                    except Exception as e:
                        raise RuntimeError(f"UA {ua_id} not registered, cannot execute {action}: {e}")

            if state is not None and action in {"hangup", "disconnect"} and self._requires_rtp(test_case):
                await self._collect_rtp_stats(
                    test_case, context, state,
                    ua_id=params.get("ua_id") or params.get("from_ua"),
                )

            step_start = time.time()
            try:
                # 内置动作（wait 等）不走插件
                if action == "wait":
                    await asyncio.sleep(params.get("duration", 5))
                    result = None
                else:
                    result = await plugin.execute(action, **params)
                step_duration = time.time() - step_start

                # 插件失败可能以 dict 返回而非抛异常（如 SipTerminal 注册超时）。
                # 不能把失败记成 PASSED；抛给下方 except 记录 FAILED 并终止链条，
                # 同时保证 register 失败不会走到 mark_registered。
                if action != "wait" and _plugin_result_failed(action, result):
                    raise RuntimeError(
                        f"步骤『{step_name}』{action} 返回失败: "
                        f"{_plugin_result_error(action, result)}"
                    )

                await context.add_result(
                    test_case_id=test_case.id,
                    status=ResultStatus.PASSED,
                    step_name=step_name,
                    duration=step_duration,
                )

                if action == "wait" and state is not None:
                    await self._collect_rtp_stats(test_case, context, state)

                # 注册成功后记录到已注册集合
                if action == "register" and result:
                    ua_id = result.get("ua_id") or result.get("extension")
                    if ua_id:
                        ua_session.mark_registered(ua_id)
                        logger.info(f"UA {ua_id} registered successfully")

                if state is not None:
                    state.step_results.append({
                        "step": step_name,
                        "action": action,
                        "status": "passed",
                        "duration": step_duration,
                        "params": params,
                        "data": result,
                    })
                    # 与 _run_plugin_step 共用跨步骤状态更新；默认链保持不推送操作日志，
                    # 也不在 register 后更新 last_active_ua（历史行为）。
                    await self._track_after_success(
                        None, action, params, result, context, state,
                        emit_log=False, track_register_ua=False,
                    )
                    if action in _PHONE_STATUS_ACTIONS:
                        await self._collect_phone_status(
                            test_case, action, params, result, context, state,
                        )

                if action == "hangup" and result:
                    hangup_result = result

            except Exception as e:
                step_duration = time.time() - step_start
                await context.add_result(
                    test_case_id=test_case.id,
                    status=ResultStatus.FAILED,
                    step_name=step_name,
                    duration=step_duration,
                    error_message=str(e),
                )
                raise
        return hangup_result

    @staticmethod
    def _wants_default_cdr(domain: str, test_case: TestCase) -> bool:
        return domain == "basic_call" and bool(test_case.caller_number and test_case.callee_number)

    @classmethod
    async def _collect_default_cdr(
        cls,
        domain: str,
        test_case: TestCase,
        *,
        since: datetime,
        until: datetime,
        repos=None,
        device_config: Optional[dict] = None,
    ) -> list:
        """按用例执行窗口与主被叫采集 CDR；采集异常向上传播，不得退化为空通过。

        多设备：优先用用例绑定设备的 ippbx 库；无设备凭据回退全局 settings。
        """
        if not cls._wants_default_cdr(domain, test_case):
            return []
        from app.config import get_settings as _gs
        from app.services.cdr_collector import CdrDataCollector

        settings = _gs()
        collector = await _open_collector(
            CdrDataCollector, test_case, repos, device_config, settings
        )
        count_match = re.search(
            r"CDR[^\d]{0,6}(\d+)\s*条", str(test_case.verify_points or "")
        )
        expected_count = int(count_match.group(1)) if count_match else 1
        config = device_config or {}
        try:
            return await collector.query_with_retry(
                caller=test_case.caller_number,
                callee=test_case.callee_number,
                expected_end_reason=str(config.get("expected_end_reason") or ""),
                since=since,
                until=until,
                max_retries=6,
                retry_interval=2.0,
                raise_on_error=True,
                min_records=expected_count,
            ) or []
        finally:
            await _close_collector(collector)

    async def _verify_default_extra_methods(
        self, test_case: TestCase, context: TestContext, device_config: dict,
        state: "_StepRunState", policy: str,
    ) -> list:
        """默认链补验话机/RTP 等声明方式，不能只验 SIP/CDR 后假绿。"""
        from app.services.verify_methods import split_verify_methods
        from app.services.verify_service import VerifyService

        extra_methods = [
            method for method in split_verify_methods(getattr(test_case, "verify_method", None))
            if method.strip().lower() in {
                "话机状态", "phone_status", "rtp媒体", "rtp",
            }
        ]
        if not extra_methods:
            return []
        verify_context = VerificationRunner._base_context(test_case, state.step_results)
        verify_context["declared_actions"] = sorted({
            str(item.get("action") or "").lower()
            for item in state.step_results if item.get("action")
        })
        for key in (
            "phone_status_list", "ua_signal_events", "phone_status_collection_error",
            "dtmf_digits", "rtp_stats", "rtp_collection_error", "last_call_id",
        ):
            if key in device_config:
                verify_context[key] = device_config[key]
        # FUNC-036：DTMF 收号完整性判据——期望序列来自场景 slots，
        # phone_status 验证器据此校验收号 == 期望（不假绿）。
        slots = (getattr(test_case, "steps", None) or {}).get("slots") or {}
        expected_digits = str(slots.get("digits") or "")
        if expected_digits:
            verify_context["expected_digits"] = expected_digits
        return await VerifyService().verify(extra_methods, verify_context, policy=policy)

    @staticmethod
    def _sip_verify_context(
        test_case: TestCase, traces: list, device_config: dict, cdr_records=None,
    ) -> dict:
        """默认链 SIP 验证上下文：信令轨迹 + 期望值 + 可选 CDR 结局推断。"""
        context = {
            "signaling_traces": traces,
            "test_case": test_case,
            "verify_points": test_case.verify_points or "",
            "caller_number": test_case.caller_number or "",
            "callee_number": test_case.callee_number or "",
        }
        # 注入异常分支期望值（由 _builtin_expect 写入 device_config）
        for key in ("expected_status", "expected_end_reason", "dtmf_digits"):
            if device_config.get(key):
                context[key] = device_config[key]
        if cdr_records:
            context["cdr_list"] = cdr_records
        return context

    @staticmethod
    def _signaling_error_context(test_case, context: TestContext) -> dict:
        """无信令证据时的验证上下文：让 SipSignalVerifier 按采集错误判失败/跳过。"""
        capture_errors = context.device_config.get("capture_errors") or {}
        return {
            "declared_actions": ["call"],
            "signaling_collection_error": (
                capture_errors.get(test_case.case_id)
                or context.device_config.get("capture_collection_error", "")
            ),
        }

    async def _verify_default_sip_result(
        self,
        hangup_result,
        test_case: TestCase,
        context: TestContext,
        cdr_records: list,
        policy: str = "strict",
        device_config: Optional[dict] = None,
    ):
        """从 hangup/抓包证据执行 SIP 验证并保留完整状态。

        传入完整上下文（test_case / verify_points / expected_status / cdr_list），
        使 SipSignalVerifier 能根据 CDR end_reason 与已观测信令自适应推断呼叫结局。
        缺少采集能力时返回 skipped；采集成功但信令不完整仍按 policy 判定。
        """
        from app.services.verifiers.sip_signal import SipSignalVerifier

        verifier = SipSignalVerifier()
        device_config = device_config if device_config is not None else context.device_config
        device_config = device_config or {}
        signal_events = hangup_result.get("signal_events", []) if isinstance(hangup_result, dict) else []
        if not signal_events:
            case_capture = (context.device_config.get("capture_data") or {}).get(
                test_case.case_id, {}
            )
            capture_traces = case_capture.get("traces") or case_capture.get("sip_traces") or []
            if not capture_traces:
                logger.warning("hangup_result 中无 signal_events，且无可用抓包轨迹")
                return await verifier.verify(
                    self._signaling_error_context(test_case, context), policy=policy,
                )
            return await verifier.verify(
                self._sip_verify_context(test_case, capture_traces, device_config),
                policy=policy,
            )

        converted = self.verification.convert_signal_events_to_traces(signal_events, test_case)
        if not converted:
            logger.warning("SIP 信令事件转换为空")
            return await verifier.verify(
                self._signaling_error_context(test_case, context), policy=policy,
            )
        sip_result = await verifier.verify(
            self._sip_verify_context(test_case, converted, device_config, cdr_records),
            policy=policy,
        )
        if not sip_result.passed:
            logger.warning(f"SIP 信令验证未通过: {sip_result.message}")
        return sip_result

    async def _verify_default_sip(
        self,
        hangup_result,
        test_case: TestCase,
        context: TestContext,
        cdr_records: list,
        policy: str = "strict",
        device_config: Optional[dict] = None,
    ):
        """兼容旧调用方：返回 (passed, message)。"""
        result = await self._verify_default_sip_result(
            hangup_result, test_case, context, cdr_records,
            policy=policy, device_config=device_config,
        )
        return result.passed, result.message

    @classmethod
    async def _verify_default_cdr_result(
        cls,
        domain: str,
        test_case: TestCase,
        cdr_records: list,
        policy: str = "strict",
    ):
        """基本呼叫域默认启用 CDR 验证；保留 skipped/failed 状态。"""
        from app.services.verifiers.base import VerifyResult
        from app.services.verifiers.cdr import CdrVerifier

        if not cls._wants_default_cdr(domain, test_case):
            return VerifyResult(passed=True, verifier="cdr", message="")

        try:
            cdr_result = await CdrVerifier().verify(
                {
                    "cdr_list": cdr_records,
                    "caller_number": test_case.caller_number,
                    "callee_number": test_case.callee_number,
                    "verify_points": test_case.verify_points or "",
                    "declared_actions": ["call"],
                    "call_evidence": True,
                    # 默认链已完整执行到验证阶段；未找到话单是产品/落库证据失败，
                    # 不能再降级为“呼叫未完成”。
                    "call_completion_proven": True,
                },
                policy=policy,
            )
            if not cdr_result.passed:
                logger.warning(f"CDR 验证未通过: {cdr_result.message}")
            return cdr_result
        except Exception as exc:
            message = f"CDR 验证异常: {exc}"
            logger.warning(message)
            return VerifyResult(
                status="skipped",
                verifier="cdr",
                message=message,
                details={"reason": "collection_failed", "error": str(exc)},
            )

    @classmethod
    async def _verify_default_cdr(
        cls,
        domain: str,
        test_case: TestCase,
        cdr_records: list,
        policy: str = "strict",
    ):
        """兼容旧调用方：返回 (passed, message)。"""
        result = await cls._verify_default_cdr_result(
            domain, test_case, cdr_records, policy=policy,
        )
        return result.passed, result.message
