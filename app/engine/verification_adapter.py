"""验证收尾适配（R-03 拆分）。

从 TestExecutor 迁出的验证结果检查/合并、SIPP 证据转换、状态映射与结果落库适配。
验证器本体仍在 app/engine/verification.py；本模块只做适配收尾。
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Optional

from app.engine.verification import SIP_METHOD_NAMES, VerificationRunner
from app.models.test_result import ResultStatus, TestResult
from app.services.assertion_engine import AssertionEngine
from app.services.flow_graph.model import FLOW_FORMAT
from app.services.verifiers.base import VerifyResult

if TYPE_CHECKING:
    from app.engine.executor import TestContext
    from app.models.test_case import TestCase

# 保持日志记录器名与原执行器一致，兼容既有日志过滤与 caplog 断言。
logger = logging.getLogger("app.engine.executor")


class VerificationAdapterMixin:
    """验证结果适配与用例收尾。"""

    @staticmethod
    def _warn_fake_pass_risk(
        test_case: TestCase,
        event: str,
        reason: str,
        passed=None,
        step_name: str = "test_complete",
    ) -> None:
        """记录可能导致“假通过”的验证结果（仅告警，不改变判定）。"""
        logger.warning(
            "fake_pass_risk event=%s case_id=%s step=%s passed=%s reason=%s",
            event,
            getattr(test_case, "case_id", None),
            step_name,
            passed,
            reason,
        )

    def _inspect_verify_result(
        self, test_case: TestCase, verify_result, step_results: list[dict] | None = None
    ) -> None:
        """检测缺失/跳过/无正向证据的验证结果并发出结构化告警。"""
        if not isinstance(verify_result, dict):
            self._warn_fake_pass_risk(
                test_case,
                "verification_result_not_mapping",
                f"verification result is not a dict: {type(verify_result).__name__}",
                passed=None,
            )
            return
        if "passed" not in verify_result:
            self._warn_fake_pass_risk(
                test_case,
                "verification_missing_passed",
                "verification result missing 'passed' key",
                passed=None,
            )
            return
        passed = verify_result.get("passed")
        if passed is None:
            self._warn_fake_pass_risk(
                test_case,
                "verification_passed_none",
                "verification 'passed' is None",
                passed=None,
            )
            return
        message = verify_result.get("message") or ""
        if passed is True and ("跳过" in message or "skip" in message.lower()):
            self._warn_fake_pass_risk(
                test_case,
                "verification_skipped",
                f"verification skipped but treated as pass: {message}",
                passed=True,
            )
            return
        # 无正向证据：验证明确给出空 details，且没有任何通过的步骤。
        details = verify_result.get("details")
        if passed is True and isinstance(details, list) and not details:
            has_passed_step = any(
                isinstance(sr, dict) and sr.get("status") == "passed"
                for sr in (step_results or [])
            )
            if not has_passed_step:
                self._warn_fake_pass_risk(
                    test_case,
                    "verification_no_positive_evidence",
                    "verification passed with empty details and no passed steps",
                    passed=True,
                )

    @staticmethod
    def _non_sipp_verify_methods(test_case: TestCase) -> str:
        """SIPp 只接管 SIP 信令判定；设备配置/CDR/话机状态等仍必须执行。"""
        from app.services.case_spec_service import assertions_to_verify_method
        from app.services.verify_methods import split_verify_methods

        sip_aliases = {name.lower() for name in SIP_METHOD_NAMES}
        groups = [getattr(test_case, "verify_method", None)]
        steps = getattr(test_case, "steps", None)
        if isinstance(steps, dict) and steps.get("format") == "case-spec-v2":
            groups.append(assertions_to_verify_method(steps))
        elif isinstance(steps, dict) and steps.get("format") == FLOW_FORMAT:
            # flow-v1 与 case-spec 同构：compiled.assertions → 需要采集的验证方式。
            compiled = steps.get("compiled")
            compiled = compiled if isinstance(compiled, dict) else {}
            if compiled.get("assertions"):
                groups.append(
                    assertions_to_verify_method(
                        {"assertions": compiled.get("assertions") or []}
                    )
                )
        methods: list[str] = []
        for group in groups:
            for method in split_verify_methods(group):
                if method.lower() in sip_aliases or method in methods:
                    continue
                methods.append(method)
        return ",".join(methods)

    @staticmethod
    def _merge_verify_results(sipp_result: dict, extra_result: dict) -> dict:
        """合并 SIPp 与其余 verifier：任何失败/证据不足都不能被 SIPp 通过覆盖。"""
        sipp_passed = sipp_result.get("passed") is True
        extra_passed = extra_result.get("passed")
        extra_status = extra_result.get("status")

        if not sipp_passed:
            status = "failed"
            passed = False
        elif extra_passed is True:
            # 其余 verifier 全部通过，或明确 not_applicable 的中性跳过。
            status = "passed"
            passed = True
        elif extra_status in {"skipped", "inconclusive", "blocked"}:
            status = extra_status
            passed = False
        else:
            # 缺 passed、验证异常等一律 fail-closed，不能被 SIPp 成功掩盖。
            status = "failed"
            passed = False

        details: list[dict] = []
        for result in (sipp_result, extra_result):
            result_details = result.get("details")
            if isinstance(result_details, list):
                details.extend(result_details)
        messages = [
            str(result.get("message"))
            for result in (sipp_result, extra_result)
            if result.get("message")
        ]
        return {
            "passed": passed,
            "status": status,
            "message": "; ".join(messages),
            "details": details,
        }

    @staticmethod
    def _verify_sipp_assertions_only(
        test_case: TestCase,
        step_results: list[dict],
        device_config: Optional[dict],
        sipp_result: dict,
    ) -> Optional[dict]:
        """SIPp-only 用例也执行 case-spec/flow-v1 类型化断言，不能只凭退出码通过。"""
        spec = getattr(test_case, "steps", None)
        if not isinstance(spec, dict):
            return None
        if spec.get("format") == "case-spec-v2":
            spec_for_engine = spec
        elif spec.get("format") == FLOW_FORMAT:
            compiled = spec.get("compiled")
            compiled = compiled if isinstance(compiled, dict) else {}
            spec_for_engine = {
                "assertions": compiled.get("assertions") or [],
                "evidence": compiled.get("evidence") or {},
                "slots": {},
            }
        else:
            return None
        if not spec_for_engine.get("assertions"):
            return None
        config = device_config or {}
        slots = spec_for_engine.get("slots") or {}
        assertion_context = {
            "case_spec": spec_for_engine,
            "step_results": step_results,
            "device_config": config,
            "phone_status_list": config.get("phone_status_list") or [],
            "ua_signal_events": config.get("ua_signal_events") or {},
            "dtmf_digits": config.get("dtmf_digits") or [],
            "cdr_list": config.get("cdr_list") or [],
            "device_config_checks": config.get("device_config_checks") or [],
            "expected_digits": str(slots.get("digits") or ""),
        }
        assertion_results = AssertionEngine().evaluate(spec_for_engine, assertion_context)
        sipp_verifier = VerifyResult(
            status=sipp_result.get("status") or ("passed" if sipp_result.get("passed") else "failed"),
            verifier="SIPp",
            message=sipp_result.get("message") or "",
            details={"raw": sipp_result.get("details") or []},
        )
        return VerificationRunner._summarize_case_spec(
            assertion_results,
            [sipp_verifier],
        )

    async def _finish_with_verification(
        self,
        test_case: TestCase,
        context: TestContext,
        step_results: list[dict],
        start_time: float,
        device_config: Optional[dict] = None,
    ) -> TestResult:
        """B-603：执行验证并写入用例最终结果"""
        # SIPp 协议用例：msg.log/统计 CSV 是 SIP 信令证据，但不接管设备侧断言。
        # 设备配置/CDR/话机状态/PBX日志等声明方式必须继续走 VerificationRunner。
        sipp_result = self._collect_sipp_evidence(test_case, step_results)
        if sipp_result is not None:
            extra_methods = self._non_sipp_verify_methods(test_case)
            if extra_methods:
                extra_result = await self._verify(
                    test_case,
                    context,
                    step_results,
                    device_config=device_config,
                    verify_method=extra_methods,
                )
                verify_result = self._merge_verify_results(sipp_result, extra_result)
            else:
                verify_result = self._verify_sipp_assertions_only(
                    test_case,
                    step_results,
                    device_config,
                    sipp_result,
                ) or sipp_result
        else:
            verify_result = await self._verify(
                test_case, context, step_results, device_config=device_config
            )
        self._inspect_verify_result(test_case, verify_result, step_results)

        duration = time.time() - start_time
        passed = verify_result.get("passed") if isinstance(verify_result, dict) else None
        verify_status = verify_result.get("status") if isinstance(verify_result, dict) else None
        if passed is True and verify_status not in {"skipped", "inconclusive", "blocked"}:
            status = ResultStatus.PASSED
            error_msg = None
        elif passed is not None and verify_status in {"inconclusive", "blocked"}:
            # 验证器明确表示证据不足：执行完成但不能判通过。
            status = ResultStatus.INCONCLUSIVE
            error_msg = "验证证据不足，不能判定通过：" + (
                verify_result.get("message") or "缺少可追溯证据"
            )
        elif passed is not None and verify_status == "skipped":
            # 步骤已执行但关键判据全部没有证据 → INCONCLUSIVE；
            # 完全没执行（无步骤/依赖不可用）才保持 SKIPPED。
            executed = any(
                isinstance(item, dict) and item.get("status") == "passed"
                for item in (step_results or [])
            )
            if executed:
                status = ResultStatus.INCONCLUSIVE
                error_msg = "用例步骤已执行，但关键判据无证据（SKIPPED），不能判定通过"
            else:
                status = ResultStatus.SKIPPED
                error_msg = verify_result.get("message") or "验证未执行（缺少适用动作或证据能力）"
        else:
            status = ResultStatus.FAILED
            message = verify_result.get("message") if isinstance(verify_result, dict) else None
            if passed is None:
                error_msg = "验证结果缺少 passed 字段"
                if message:
                    error_msg = f"{error_msg}: {message}"
            else:
                error_msg = message or "验证未通过"

        result = await context.add_result(
            test_case_id=test_case.id,
            status=status,
            step_name="test_complete",
            duration=duration,
            error_message=error_msg,
            screenshot_path=(
                (device_config or {}).get("web_screenshot_path")
                or (
                    (device_config or {}).get("web_context").get("screenshot_path")
                    if isinstance((device_config or {}).get("web_context"), dict) else None
                )
            ),
        )
        await self._persist_evidence(context, test_case, result, verify_result)
        logger.info(f"Test case {test_case.case_id} {status.value} ({duration:.2f}s)")
        await self._broadcast_progress(context, test_case, status.value)
        return result

    @staticmethod
    def _collect_sipp_evidence(test_case: TestCase, step_results: list[dict]) -> Optional[dict]:
        """把 SIPp 步骤结果转成统一验证结论；非 SIPp 用例返回 None。

        反向用例不能只做 success 取反：超时/工具错误不算预期协议失败；声明了
        expect_status 时必须从 messages.log 的 response_codes 中确认具体状态码。
        """
        for item in step_results or []:
            if not isinstance(item, dict) or item.get("action") != "run_scenario":
                continue
            data = item.get("data")
            if not isinstance(data, dict) or "success" not in data:
                continue

            raw_success = bool(data.get("success"))
            params = item.get("params") or {}
            expect_failure = str(params.get("expect_failure", "")).lower() in {
                "true", "1", "yes"
            }
            steps = getattr(test_case, "steps", None)
            slots = steps.get("slots") if isinstance(steps, dict) else {}
            slots = slots if isinstance(slots, dict) else {}
            expected_status = str(
                slots.get("expect_status") or params.get("expect_status") or ""
            )
            response_codes = [str(code) for code in (data.get("response_codes") or [])]
            sip_tokens = [str(token) for token in (data.get("sip_tokens") or [])]
            final_status = str(data.get("final_status") or (response_codes[-1] if response_codes else ""))
            calls_attempted = int(data.get("calls_attempted") or 0)
            calls_timeout = int(data.get("calls_timeout") or 0)
            error_message = str(data.get("error_message") or "")
            error_lower = error_message.lower()
            execution_failure = (
                calls_attempted <= 0
                or calls_timeout > 0
                or error_lower in {"timeout", "exit signal received", "error"}
                or error_lower.startswith("unknown return code")
            )

            passed = raw_success
            status = "passed" if passed else "failed"
            expected_status_ok = (
                (final_status == expected_status) if final_status
                else expected_status in response_codes
            )

            def _apply_expected_status() -> None:
                """按声明状态码判定；无任何状态码证据时 inconclusive，不假绿。"""
                nonlocal passed, status
                if not response_codes and not final_status:
                    passed, status = False, "inconclusive"
                else:
                    passed, status = expected_status_ok, (
                        "passed" if expected_status_ok else "failed"
                    )

            if expect_failure:
                if raw_success or execution_failure:
                    passed = False
                    status = "failed"
                elif expected_status:
                    _apply_expected_status()
                else:
                    passed = True
                    status = "passed"
            elif raw_success and expected_status:
                _apply_expected_status()

            message = (
                f"SIPp {data.get('scenario_id', '')}: success={raw_success}, "
                f"expect_failure={expect_failure}, expected_status={expected_status or '-'}, "
                f"response_codes={response_codes}, final_status={final_status or '-'}, "
                f"completed={data.get('calls_completed', 0)}, "
                f"failed={data.get('calls_failed', 0)}, timeout={calls_timeout}"
            )
            return {
                "passed": passed,
                "status": status,
                "message": message,
                "details": [
                    {
                        "verifier": "SIPp",
                        "status": status,
                        "message": message,
                        "scenario_id": data.get("scenario_id"),
                        "calls_attempted": data.get("calls_attempted"),
                        "calls_completed": data.get("calls_completed"),
                        "calls_failed": data.get("calls_failed"),
                        "calls_timeout": data.get("calls_timeout"),
                        "expect_failure": expect_failure,
                        "expected_status": expected_status or None,
                        "response_codes": response_codes,
                        "sip_tokens": sip_tokens,
                        "final_status": final_status or None,
                        "error_message": data.get("error_message"),
                        "log_file": data.get("log_file"),
                    }
                ],
            }
        return None

