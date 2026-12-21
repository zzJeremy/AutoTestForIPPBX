"""步骤执行（R-03 拆分）。

从 TestExecutor 迁出的步骤循环、UA 解析/自动注册、跳过与成功后状态跟踪逻辑。
行为保持不变；由 TestExecutor 继承混入类调用。
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import TYPE_CHECKING

from app.engine.executor_state import (
    _ACTIVE_UA_ACTIONS,
    _PHONE_STATUS_ACTIONS,
    _RTP_SAMPLE_ACTIONS,
    _UA_REQUIRED_ACTIONS,
    _contains_unresolved_var,
    _plugin_result_error,
    _plugin_result_failed,
)
from app.engine.step_flow import (
    evaluate_when,
    lookup_path,
    substitute_deep,
    substitute_variables,
)
from app.models.test_case import Module
from app.models.test_result import ResultStatus

if TYPE_CHECKING:
    from app.engine.executor import TestContext
    from app.engine.executor_state import _StepRunState
    from app.models.test_case import TestCase

# 保持日志记录器名与原执行器一致，兼容既有日志过滤与 caplog 断言。
logger = logging.getLogger("app.engine.executor")


class StepRunnerMixin:
    """步骤执行与跨步骤状态跟踪。"""

    async def _record_unresolved_steps(
        self, dropped: list[dict], test_case: TestCase, context: TestContext,
        state: "_StepRunState | None" = None,
    ) -> None:
        """逐条写入未识别/绕过步骤的 SKIPPED 结果（结果页/报告可审计）。"""
        for item in dropped:
            reason = item.get("reason") or (
                f"未识别为可执行动作({item.get('action')})，已跳过："
                f"{item.get('description', '')}"
            )
            base_name = item.get("name") or f"step_{item.get('index', '?')}"
            if state is not None:
                state.step_results.append({
                    "step": base_name, "status": "skipped", "duration": 0,
                    "error": reason,
                })
            await context.add_result(
                test_case_id=test_case.id,
                status=ResultStatus.SKIPPED,
                step_name=f"{base_name}_unresolved",
                duration=0,
                error_message=reason,
            )

    async def _run_step(
        self,
        i: int,
        step: dict,
        test_case: TestCase,
        context: TestContext,
        state: "_StepRunState",
    ) -> None:
        """执行一个步骤：广播进度 →（需要 UA 时）解析 UA 并自动注册 → 内置动作或插件动作"""
        step_name = step.get("description") or step.get("name", f"step_{i}")
        plugin_name = step.get("plugin")
        action = step.get("action")
        # 注意：params 是步骤里的同一个字典，后续补参会就地修改（与拆分前一致）
        params = step.get("params", {})

        logger.info(f"  Step {i}: {step_name} ({plugin_name}.{action})")

        # P1.3 运行期守卫：run_when 与 when 同语法，但用执行期变量（capture 结果）
        # 求值，在真正执行前决定是否跳过。开关关闭时保存/激活已阻断含 run_when 的
        # 用例；执行期选择 fail-safe：按 SKIPPED 审计并跳过，绝不误执行本应等待
        # 运行期条件的步骤（宁可少做也不做错）。
        run_when = step.get("run_when")
        if run_when:
            from app.config import get_settings

            if not bool(getattr(get_settings(), "flow_run_when", False)):
                await self._skip_run_when_step(
                    step, i,
                    f"run_when 未启用（IPPBX_FLOW_RUN_WHEN）: {run_when}",
                    test_case, context, state,
                )
                return
            run_when_expr = substitute_variables(str(run_when), state.variables or {})
            if not evaluate_when(run_when_expr, state.variables or {}):
                await self._skip_run_when_step(
                    step, i,
                    f"运行期条件不满足: {run_when_expr}",
                    test_case, context, state,
                )
                return

        # structured-v1 执行期变量替换（改进点2）：result.* 捕获写入 state.variables，
        # 后续步骤的 ${var} 在此兜底替换；替换在 UA 解析之前，保证 from_ua/ua_id 等也生效。
        if state.variables:
            params = substitute_deep(params, state.variables)
            if _contains_unresolved_var(params):
                logger.warning(
                    f"步骤『{step_name}』存在未解析的 ${{var}} 引用（变量未捕获或未定义），按原样文本执行"
                )

        await self._broadcast_progress(
            context, test_case, "running",
            current_step_name=step_name,
            current_step_index=i,
        )

        # 呼叫/挂机/DTMF 等操作的前置条件：UA 必须已注册
        if action in _UA_REQUIRED_ACTIONS:
            ua_id = self._resolve_step_ua_id(step_name, action, params, test_case, context, state)
            await self._auto_register(ua_id, action, params, test_case, context, state)

        # RTP 必须在挂机/断开释放媒体前采样；不能等验证阶段再读（那时全零）。
        if action in {"hangup", "disconnect"} and self._requires_rtp(test_case):
            await self._collect_rtp_stats(
                test_case, context, state,
                ua_id=params.get("ua_id") or params.get("from_ua"),
            )

        if plugin_name == "builtin":
            await self._run_builtin_step(step_name, action, params, test_case, context, state)
            self._consume_capture(step, state)
            return

        await self._run_plugin_step(step_name, plugin_name, action, params, test_case, context, state)
        self._consume_capture(step, state)

    async def _append_skipped(
        self,
        *,
        step_name: str,
        action,
        params: dict,
        duration: float,
        reason: str,
        test_case: TestCase,
        context: TestContext,
        state: "_StepRunState",
        log_message: str,
    ) -> None:
        """把一条步骤 SKIPPED 同时写入运行期状态、DB 结果与操作日志。"""
        state.step_results.append({
            "step": step_name, "status": "skipped", "duration": duration,
            "warning": reason, "action": action, "params": params,
        })
        await context.add_result(
            test_case_id=test_case.id,
            status=ResultStatus.SKIPPED,
            step_name=step_name,
            duration=duration,
            error_message=f"SKIPPED: {reason}",
        )
        await self._push_operation_log(context, log_message, level="warning")

    async def _skip_run_when_step(
        self,
        step: dict,
        index: int,
        reason: str,
        test_case: TestCase,
        context: TestContext,
        state: "_StepRunState",
    ) -> None:
        """run_when 守卫不满足：记一条 SKIPPED（与 UA 回退跳过同构，可审计）。"""
        # step_name 用编译步骤名（flow-v1 即节点 id），保证结果能对回图节点。
        step_name = step.get("name") or f"step_{index}"
        logger.info(
            f"步骤『{step.get('description') or step_name}』跳过：{reason}"
        )
        await self._append_skipped(
            step_name=step_name,
            action=step.get("action"),
            params=step.get("params") or {},
            duration=0,
            reason=reason,
            test_case=test_case,
            context=context,
            state=state,
            log_message=f"步骤跳过({reason}): {step_name}",
        )

    @staticmethod
    def _consume_capture(step: dict, state: "_StepRunState") -> None:
        """structured-v1：步骤成功后消费执行期变量捕获（改进点2）。

        仅处理 result.* 路径（params.* 已在展开期由 step_flow 求值）；
        取值来源为最近一步结果中的 data；值为 None/取不到时不写入变量。
        """
        capture = step.get("capture")
        if not capture or not state.step_results:
            return
        last = state.step_results[-1] or {}
        data = last.get("data")
        if not isinstance(data, dict):
            return
        for var, path in capture.items():
            prefix, _, rest = str(path).partition(".")
            if prefix != "result" or not rest:
                continue
            value = lookup_path(data, rest)
            if value is not None:
                state.variables[var] = value
                logger.info(f"capture {var} = {value} (from {path})")

    @staticmethod
    def _resolve_step_ua_id(
        step_name: str,
        action: str,
        params: dict,
        test_case: TestCase,
        context: TestContext,
        state: "_StepRunState",
    ) -> str:
        """确定本步骤操作的 UA，必要时写回 params["from_ua"] / params["ua_id"]。

        优先级：
        1. test_case.parameters.ua_id（用例定义，最高），同时写入 from_ua
        2. device_config.ua_id，同时写入 from_ua
        3. 步骤参数 from_ua / ua_id
        4. answer/hangup：回退到最近一次 call 的被叫或最近活跃 UA
           （hangup 用于中继入局场景：主叫为外部，挂机应作用于内部被叫 UA）
        5. 步骤描述中括号里的号码，其次任意 3+ 位号码
           （中继入局场景：caller_number 为空，外部号码写在描述里，如
           "外部经SIP中继入局呼叫(631000)" 或 "拨号9633999转接汇接"）
        6. "入局呼叫" 或中继模块：callee_number
        都没有则报错（避免 "UA  not found" 这种晦涩报错）。
        """
        ua_id = None
        from_ua_from_params = params.get("from_ua")
        # answer 操作的是被叫 UA，不能被“主叫账号 ua_id”覆盖：
        # 优先使用步骤显式 ua_id，其次回退到最近一次呼叫的被叫。
        if action == "answer":
            ua_id = params.get("ua_id")
            if ua_id:
                return ua_id
        else:
            if test_case.parameters and isinstance(test_case.parameters, dict):
                ua_id = test_case.parameters.get("ua_id")
                if ua_id and not from_ua_from_params:
                    params["from_ua"] = ua_id
            if not ua_id:
                ua_config = state.device_config or getattr(context, "device_config", None) or {}
                ua_id = ua_config.get("ua_id")
                if ua_id and not from_ua_from_params:
                    params["from_ua"] = ua_id
        if not ua_id:
            ua_id = from_ua_from_params or params.get("ua_id")
        if ua_id:
            return ua_id

        if action in ("answer", "hangup") and (state.last_call_callee or state.last_active_ua):
            ua_id = state.last_call_callee or state.last_active_ua
            params["ua_id"] = ua_id
            logger.info(f"{action} 动作 UA ID 为空，回退到: {ua_id}")
            return ua_id

        desc = step_name or ""
        m = re.search(r'[（(](\d{3,})[）)]', desc) or re.search(r'(\d{3,})', desc)
        if m:
            ua_id = m.group(1)
            params["ua_id"] = ua_id
            logger.info(f"从步骤描述提取 UA ID {ua_id}：{step_name}")
            return ua_id
        if ("入局呼叫" in desc or test_case.module == Module.TRUNK) and test_case.callee_number:
            ua_id = test_case.callee_number
            params["ua_id"] = ua_id
            logger.info(f"中继场景使用 callee_number {ua_id} 作为 UA ID: {step_name}")
            return ua_id
        raise RuntimeError(
            f"步骤『{step_name}』缺少 UA ID（主叫/被叫号码为空），"
            f"无法执行 {action} 动作。请检查测试用例的 "
            f"caller_number/callee_number 配置或步骤描述。"
        )

    async def _clear_case_signal_events(self, test_case, steps=None) -> None:
        """清除本用例涉及 UA 的既有信令事件（跨用例隔离）。

        SipManager 的事件按 UA 累积；同一批次的多个用例复用相同号码时，
        上一用例的 INVITE/487/BYE 会混进本用例的 sip_signal 断言。
        """
        plugin = self.registry.get("SipTerminal")
        if plugin is None:
            return
        uas: set[str] = set()
        for attr in ("caller_number", "callee_number"):
            value = getattr(test_case, attr, None)
            if value:
                uas.add(str(value))
        for step in steps or []:
            params = step.get("params") or {}
            if not isinstance(params, dict):
                continue
            for key in ("ua_id", "from_ua", "extension"):
                value = params.get(key)
                if isinstance(value, str) and value.strip():
                    uas.add(value.strip())
        for ua in sorted(uas):
            try:
                await plugin.execute("clear_signal_events", ua_id=ua)
            except Exception as exc:  # noqa: BLE001 - UA 未注册/插件不支持时不影响执行
                logger.debug("clear_signal_events(%s) failed: %s", ua, exc)

    async def _auto_register(
        self,
        ua_id: str,
        action: str,
        params: dict,
        test_case: TestCase,
        context: TestContext,
        state: "_StepRunState",
    ) -> None:
        """确保 UA 已注册（SipUaSession 自动注册逻辑），每次自动注册记一条结果"""
        outcomes = await state.ua_session.ensure_before_action(ua_id, action, params)
        for outcome in outcomes:
            passed = outcome.status == "passed"
            state.step_results.append(outcome.to_step_result())
            await context.add_result(
                test_case_id=test_case.id,
                status=ResultStatus.PASSED if passed else ResultStatus.FAILED,
                step_name=outcome.step_name,
                duration=outcome.duration,
                error_message=(
                    None if passed
                    else (outcome.error or f"自动注册未成功（{outcome.status}）")
                ),
            )
            if passed:
                state.ua_session.mark_registered(outcome.ua_id)

    async def _run_builtin_step(
        self,
        step_name: str,
        action: str,
        params: dict,
        test_case: TestCase,
        context: TestContext,
        state: "_StepRunState",
    ) -> None:
        step_start = time.time()
        await self._execute_builtin(
            action, params, test_case, context, device_config=state.device_config
        )
        if action == "wait":
            await self._collect_rtp_stats(test_case, context, state)
        if action == "off_hook":
            await self._collect_phone_status(test_case, action, params, None, context, state)
        step_duration = time.time() - step_start
        state.step_results.append(
            {"step": step_name, "status": "passed", "duration": step_duration, "action": action, "params": params}
        )
        await context.add_result(
            test_case_id=test_case.id,
            status=ResultStatus.PASSED,
            step_name=step_name,
            duration=step_duration,
        )

    async def _run_plugin_step(
        self,
        step_name: str,
        plugin_name: str,
        action: str,
        params: dict,
        test_case: TestCase,
        context: TestContext,
        state: "_StepRunState",
    ) -> None:
        plugin = self.registry.get(plugin_name)
        if not plugin:
            raise ValueError(f"Plugin not found: {plugin_name}")

        # 推送操作日志（dispatch 表替代长 if-elif 链）
        ext = params.get("extension") or params.get("from_ua") or params.get("ua_id") or ""
        op_log_builder = self._OP_LOG_BUILDERS.get(action)
        if op_log_builder is not None:
            await self._push_operation_log(context, op_log_builder(ext, params))

        # FUNC-EXEC-002/003: 注入缺失的必需参数
        params = self.step_resolver.inject_missing_params(
            plugin_name, action, params, context, state.launch_results,
        )

        step_start = time.time()
        # 结果记录与状态跟踪也在 try 内：它们出错时同样按步骤失败处理（与拆分前一致）
        try:
            try:
                # 容量负载是分钟级外部编排（SIPp S3 链路），不能套用普通步骤 45s 上限；
                # 只受用例总时限约束，避免长负载被误判为步骤超时。
                if action == "run_capacity_load":
                    if state.case_deadline:
                        step_timeout = max(3.0, state.case_deadline - time.monotonic() - 2.0)
                    else:
                        step_timeout = 3600.0
                else:
                    step_timeout = 45.0
                    if state.case_deadline:
                        remaining = state.case_deadline - time.monotonic() - 2.0
                        step_timeout = min(step_timeout, max(3.0, remaining))
                if step_timeout <= 3.0:
                    raise RuntimeError(f"步骤『{step_name}』跳过：用例剩余时间不足")
                result_data = await asyncio.wait_for(
                    plugin.execute(action, **params), timeout=step_timeout,
                )
            except asyncio.TimeoutError:
                raise RuntimeError(f"步骤『{step_name}』执行超时 ({int(step_timeout)}s)")
            step_duration = time.time() - step_start
            # 显式步骤同样遵守插件返回契约：失败必须记 FAILED，不能只对 register
            # 特判；否则 capacity_load 等返回 success=False 的步骤会被误记 PASSED。
            # 负向 SIPp 场景（expect_failure=true）协议拒绝时 SIPp 返回非 0、
            # 插件 success=False 属预期结果，须交给验证适配器按 expect_status 判定。
            negative_sipp = (
                action == "run_scenario"
                and str(params.get("expect_failure", "")).lower()
                in {"true", "1", "yes"}
            )
            if action != "wait" and not negative_sipp and _plugin_result_failed(action, result_data):
                raise RuntimeError(
                    f"步骤『{step_name}』{action} 返回失败: "
                    f"{_plugin_result_error(action, result_data)}"
                )
            result_data, web_context = await self._capture_plugin_web_context(
                plugin, plugin_name, action, params, result_data, state,
            )
            screenshot_path = (
                web_context.get("screenshot_path")
                if isinstance(web_context, dict) else None
            )
            state.step_results.append({
                "step": step_name, "status": "passed", "duration": step_duration,
                "data": result_data, "action": action, "params": params,
                **({"web_context": web_context} if isinstance(web_context, dict) else {}),
            })
            await context.add_result(
                test_case_id=test_case.id,
                status=ResultStatus.PASSED,
                step_name=step_name,
                duration=step_duration,
                screenshot_path=screenshot_path,
            )
            await self._track_after_success(plugin_name, action, params, result_data, context, state)
            if action in _PHONE_STATUS_ACTIONS:
                await self._collect_phone_status(
                    test_case, action, params, result_data, context, state,
                )
            if action in _RTP_SAMPLE_ACTIONS:
                await self._collect_rtp_stats(test_case, context, state)
        except Exception as e:
            step_duration = time.time() - step_start
            err_str = str(e)
            if self._is_skippable_ua_not_found(err_str, step_name, action, params, test_case):
                await self._record_skipped_step(err_str, step_name, action, params, step_duration, test_case, context, state)
                return
            web_context = None
            if plugin_name == "PBXWeb" and (params.get("device_id") or params.get("page_id")):
                _, web_context = await self._capture_plugin_web_context(
                    plugin, plugin_name, action, params, None, state,
                )
            state.step_results.append({
                "step": step_name, "status": "failed", "duration": step_duration,
                "error": err_str, "action": action, "params": params,
                **({"web_context": web_context} if isinstance(web_context, dict) else {}),
            })
            await context.add_result(
                test_case_id=test_case.id,
                status=ResultStatus.FAILED,
                step_name=step_name,
                duration=step_duration,
                error_message=err_str,
                screenshot_path=(
                    web_context.get("screenshot_path")
                    if isinstance(web_context, dict) else None
                ),
            )
            await self._push_operation_log(context, f"步骤失败: {step_name} - {e}", level="error")
            raise

    async def _track_after_success(
        self,
        plugin_name: str,
        action: str,
        params: dict,
        result_data,
        context: TestContext,
        state: "_StepRunState",
        *,
        emit_log: bool = True,
        track_register_ua: bool = True,
    ) -> None:
        """插件动作成功后更新跨步骤状态。

        ``emit_log``：默认链沿用历史行为不额外推送操作日志时传 False。
        ``track_register_ua``：默认链历史行为不在 register 后更新 last_active_ua。
        """
        # 注册成功后记录到已注册集合（失败返回绝不标记，双保险）
        if (
            action == "register"
            and result_data
            and not _plugin_result_failed(action, result_data)
        ):
            ua_id = result_data.get("ua_id") or result_data.get("extension")
            if ua_id:
                state.ua_session.mark_registered(ua_id)
                if track_register_ua:
                    state.last_active_ua = ua_id
                logger.info(f"UA {ua_id} registered successfully")
                if emit_log:
                    await self._push_operation_log(context, f"SIP REGISTER 成功: 分机 {ua_id}")

        # 呼叫成功：记录被叫号码与真实呼叫参与者，供后续 answer/RTP 采样使用。
        if action == "call" and isinstance(result_data, dict):
            if emit_log:
                await self._push_operation_log(context, "SIP INVITE 成功: 等待响应")
            caller_ua = str(
                result_data.get("ua_id") or result_data.get("from_ua")
                or params.get("from_ua") or params.get("ua_id") or ""
            )
            if caller_ua:
                state.call_uas.add(caller_ua)
            callee_match = re.search(r'sip:(\d+)@', params.get("to_uri", ""))
            if callee_match:
                state.last_call_callee = callee_match.group(1)
                state.call_uas.add(state.last_call_callee)
            if result_data.get("call_id"):
                state.last_call_id = str(result_data["call_id"])
                state.device_config["last_call_id"] = state.last_call_id

        # 最近一次任意 SIP 动作的 UA，供 answer/hangup 在无 call 前序时回退。
        # （例如闹钟提醒场景：先 dtmf 登记闹钟 → 系统回呼 → answer）
        if action in _ACTIVE_UA_ACTIONS:
            active_ua = params.get("from_ua") or params.get("ua_id")
            if active_ua:
                state.last_active_ua = active_ua
        if action == "answer" and isinstance(result_data, dict):
            answered_ua = str(result_data.get("ua_id") or params.get("ua_id") or "")
            if answered_ua:
                state.call_uas.add(answered_ua)

        # FUNC-EXEC-002: 记录 launch 结果（page_id 供后续 navigate 使用）
        if plugin_name == "WebPage" and action == "launch" and result_data:
            state.launch_results.append(result_data)

    @staticmethod
    def _is_skippable_ua_not_found(err_str: str, step_name: str, action: str, params: dict, test_case: TestCase) -> bool:
        """UA 未找到时可以跳过（而不是让整个用例失败）的步骤：

        - 中继入局呼叫：外部号码未注册为 UA，无法模拟入局呼叫
          （后续 CDR/SIP 信令验证仍会执行；_verify 在没有 passed 的 call/answer/hangup
          步骤时会自动跳过 SIP 信令验证）
        - 中继模块且没有主叫（from_ua 为空）的呼叫，如中继汇接用例里的"拨号XXXX"
        - 挂机：UA 已不在 SipManager（通话可能已结束）
        """
        is_ua_not_found = "UA" in err_str and "not found" in err_str
        is_trunk_incoming_call = action == "call" and (
            "入局呼叫" in (step_name or "")
            or (test_case.module == Module.TRUNK and not params.get("from_ua"))
        )
        return is_ua_not_found and (is_trunk_incoming_call or action == "hangup")

    async def _record_skipped_step(
        self,
        err_str: str,
        step_name: str,
        action: str,
        params: dict,
        step_duration: float,
        test_case: TestCase,
        context: TestContext,
        state: "_StepRunState",
    ) -> None:
        logger.warning(f"步骤『{step_name}』UA未找到, 跳过该步骤(action={action}): {err_str}")
        await self._append_skipped(
            step_name=step_name,
            action=action,
            params=params,
            duration=step_duration,
            reason=err_str,
            test_case=test_case,
            context=context,
            state=state,
            log_message=f"步骤跳过(UA未注册): {step_name} - {err_str}",
        )

