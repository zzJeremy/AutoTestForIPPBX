"""
测试验证执行。

从 TestExecutor 拆出；M6 将 verify() 拆为可单测的步骤。
strict 策略下“已采集但证据不符”判失败；采集能力缺失显式 skipped，
无对应动作/上下文的验证方式为 neutral skip。
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import math
import re
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import TYPE_CHECKING, Optional

from app.core.device_time import device_now, to_device_naive
from app.services.assertion_engine import AssertionEngine
from app.services.case_spec_service import CASE_SPEC_FORMAT, assertions_to_verify_method
from app.services.flow_graph.model import FLOW_FORMAT
from app.services.verifiers.alarm import is_alarm_evidence_step
from app.services.verify_methods import drop_methods, split_verify_methods

if TYPE_CHECKING:
    from app.engine.executor import TestContext
    from app.models.test_case import TestCase

logger = logging.getLogger(__name__)


SIP_METHOD_NAMES = ("SIP信令", "sip_signal", "自动验证", "自动")
_SIP_METHOD_KEYS = frozenset(name.lower() for name in SIP_METHOD_NAMES)
_SKIP_VALUES = ("none", "无", "skip")
_ALARM_TYPE_KEYWORDS = ("LOS", "AIS", "RAI", "LOF", "LFA", "LOCK")
_ALARM_METHOD_NAMES = frozenset({"告警日志", "alarm"})


def _has_passed_action(step_results: list[dict], actions: tuple[str, ...]) -> bool:
    return any(
        sr.get("action") in actions and sr.get("status") == "passed"
        for sr in step_results
    )


_CALL_EVIDENCE_STATES = frozenset({
    "calling", "incoming", "early", "connecting", "confirmed",
})
_CALL_COMPLETION_STATES = frozenset({"disconnected", "hung_up", "released"})


def _step_events(step_results: list[dict]):
    """Yield 步骤结果中的信令事件；兼容 data/result 两种历史结构。"""
    for sr in step_results if isinstance(step_results, list) else []:
        if not isinstance(sr, dict):
            continue
        data = sr.get("data") or sr.get("result") or {}
        if not isinstance(data, dict):
            continue
        events = data.get("signal_events") or []
        if isinstance(events, list):
            for event in events:
                if isinstance(event, dict):
                    yield event


def _events_show_call(events) -> bool:
    return any(
        str(event.get("state") or "").lower() in _CALL_EVIDENCE_STATES
        or str(event.get("sip_method") or "").upper() == "INVITE"
        for event in events if isinstance(event, dict)
    )


def _events_show_completion(events) -> bool:
    return any(
        str(event.get("state") or "").lower() in _CALL_COMPLETION_STATES
        or str(event.get("sip_method") or "").upper() == "BYE"
        for event in events if isinstance(event, dict)
    )


def _has_observed_call_evidence(step_results: list[dict], verify_context: dict) -> bool:
    """区分真实呼叫与仅由观察文本解析出的 answer/hangup 动作。

    ``call`` 成功本身是主叫侧证据；被叫侧还可用 INVITE/呼叫状态或 call_id 证明。
    单独 hangup/register 不能证明发生过呼叫或存在媒体流。
    """
    if _has_passed_action(step_results, ("call",)):
        return True
    if verify_context.get("last_call_id"):
        return True
    if _events_show_call(_step_events(step_results)):
        return True

    statuses = list(verify_context.get("phone_status_list") or [])
    if isinstance(verify_context.get("phone_status"), dict):
        statuses.append(verify_context["phone_status"])
    for status in statuses:
        if not isinstance(status, dict):
            continue
        if status.get("call_id"):
            return True
        # 当前状态可作为证据；历史事件可能来自同 UA 的上一次呼叫，不能单独引用。
        if str(status.get("call_state") or "").lower() in _CALL_EVIDENCE_STATES:
            return True
    return False


def _call_completion_proven(step_results: list[dict], verify_context: dict) -> bool:
    """CDR 只在呼叫释放后落库；进行中的呼叫不能按“未找到话单”判产品失败。"""
    if _has_passed_action(step_results, ("hangup", "disconnect")):
        return True
    if _events_show_completion(_step_events(step_results)):
        return True
    for status in verify_context.get("phone_status_list") or []:
        if not isinstance(status, dict):
            continue
        if str(status.get("call_state") or "").lower() in _CALL_COMPLETION_STATES:
            return True
    return False


def _has_executed_alarm_action(step_results: list[dict]) -> bool:
    """仅认已成功执行的真实告警动作；声明/期望文本不构成适用性。"""
    return any(
        is_alarm_evidence_step(sr) and sr.get("status", "passed") == "passed"
        for sr in step_results if isinstance(sr, dict)
    )


def _method_selected(verify_method: Optional[str], names) -> bool:
    if not verify_method:
        return False
    return any(
        method.strip().lower() in _name_keys_safe(names)
        for method in _split_methods(verify_method)
    )


@lru_cache(maxsize=512)
def _split_methods(verify_method: Optional[str]) -> tuple[str, ...]:
    """按 ``verify_method`` 字符串缓存拆分结果（同一用例会反复判定多个验证方式）。"""
    return tuple(split_verify_methods(verify_method))


@lru_cache(maxsize=256)
def _name_keys(names) -> frozenset[str]:
    """验证方式别名集合小写化缓存；不可哈希的集合字面量走回退。"""
    return frozenset(str(name).lower() for name in names)


def _name_keys_safe(names) -> frozenset[str]:
    try:
        return _name_keys(names)
    except TypeError:  # 传入 set 等不可哈希容器时不做缓存
        return frozenset(str(name).lower() for name in names)


async def _close_collector(collector) -> None:
    """关闭采集器；清理失败只记录告警，不推翻已取得的证据。

    批次证据池激活时，池内复用的采集器不逐例关闭（由套件收尾统一 close）。
    """
    try:
        from app.services.evidence_pool import get_batch_pool

        pool = get_batch_pool()
        if pool is not None and pool.owns_collector(collector):
            return
    except Exception:  # noqa: BLE001 - 池判断失败按原路径关闭
        pass
    close = getattr(collector, "close", None)
    if not callable(close):
        return
    try:
        result = close()
        if inspect.isawaitable(result):
            await result
    except Exception as exc:
        logger.warning("Evidence collector close failed: %s", exc)


# 与各验证器消费的执行上下文相对应的动作。这里只使用解析后的步骤结果或
# 显式 structured/JSON 步骤，避免把自然语言里的“转接/登录”等词误当成已执行动作。
_PHONE_ACTIONS = frozenset({
    "register", "unregister", "off_hook", "call", "answer", "hangup", "dtmf",
    "forward", "register_forward", "cancel_forward", "feature_code",
    "send_feature_code", "hold", "unhold", "transfer", "disconnect", "cancel",
    "expect_timeout", "expect_4xx", "expect_busy", "expect_status",
})
_WEB_ACTIONS = frozenset({
    "web", "web_sub", "launch", "navigate", "login", "logout", "click", "hover",
    "fill", "screenshot", "get_text", "get_attribute", "wait_for", "evaluate",
    "check_menu", "check_alarm_list", "upload_firmware", "factory_reset",
    "enable_mirror",
})
_WEB_METHOD_NAMES = frozenset({"web网管", "web"})
_SSH_METHOD_NAMES = frozenset({"ssh命令", "ssh"})
_PHONE_METHOD_NAMES = frozenset({"话机状态", "phone_status"})
_RTP_METHOD_NAMES = frozenset({"rtp媒体", "rtp"})
_DEVICE_CONFIG_METHOD_NAMES = frozenset({"设备配置", "device_config"})
_VERIFIER_ASSERTION_TYPES = {
    alias: canonical
    for canonical, aliases in {
        "sip_signal": ("sip信令", "sip_signal", "自动验证", "自动"),
        "cdr": ("cdr话单", "cdr"),
        "rtp": ("rtp媒体", "rtp"),
        "phone_status": ("话机状态", "phone_status"),
        "web": ("web网管", "web"),
        "ssh": ("ssh命令", "ssh"),
        "alarm": ("告警日志", "alarm"),
        "device_config": ("设备配置", "device_config"),
    }.items()
    for alias in aliases
}


async def _open_collector(collector_cls, test_case, repos, device_config, settings):
    """按用例绑定设备构造 CDR/告警采集器；无设备凭据回退全局 settings。

    批次证据池激活时按连接参数 key 复用同一采集器（内部 aiomysql 连接池
    随批次复用，不再每例创建/关闭）；未激活时保持原每例新建语义。
    """
    conn_params = None
    if repos is not None:
        from app.services import device_access

        conn_params = await device_access.db_params_for_case(
            repos, test_case, default_device_id=(device_config or {}).get("device_id")
        )

    def _build():
        return (
            collector_cls.for_conn_params(conn_params, settings)
            if conn_params else collector_cls.from_settings(settings)
        )

    pool = None
    try:
        from app.services.evidence_pool import get_batch_pool

        pool = get_batch_pool()
    except Exception:  # noqa: BLE001
        pool = None
    if pool is None:
        return _build()

    if conn_params:
        host = conn_params.get("host")
        port = conn_params.get("port")
        user = conn_params.get("user")
        password = conn_params.get("password")
        database = conn_params.get("db")
    else:
        host = getattr(settings, "ippbx_mysql_host", "")
        port = getattr(settings, "ippbx_mysql_port", 3306)
        user = getattr(settings, "ippbx_mysql_user", "")
        password = getattr(settings, "ippbx_mysql_password", "")
        database = getattr(settings, "ippbx_mysql_database", "ippbx")
    try:
        port_int = int(port or 3306)
    except (TypeError, ValueError):
        port_int = 3306
    key = (
        getattr(collector_cls, "__name__", str(collector_cls)),
        str(host or ""),
        port_int,
        str(user or ""),
        str(password or ""),
        str(database or "ippbx"),
        str(getattr(settings, "ippbx_cdr_table_prefix", "cdr") or "cdr"),
        int(getattr(settings, "ippbx_cdr_lookback_days", 2) or 2),
        str(getattr(settings, "device_timezone", "") or ""),
    )
    return await pool.get_or_create_collector(key, _build)


def _collection_bounds(verify_context: dict, label: str) -> tuple[datetime, datetime]:
    """取采集窗口；缺失时抛错（由调用方转为 collection_error）。"""
    window = verify_context.get("collection_window") or {}
    since, until = window.get("since"), window.get("until")
    if not isinstance(since, datetime) or not isinstance(until, datetime):
        raise ValueError(f"缺少 {label} 采集执行时间窗口")
    return since, until


def _declared_step_actions(test_case, step_results: list[dict]) -> set[str]:
    """返回已尝试的步骤动作，并补充显式 structured/flow/JSON 步骤声明。

    不重新解析 ``test_steps`` 自然语言：StepParser 会把 Web 文案里的“转接”
    映射为 SIP transfer、把“登录”映射为 SSH，若用于验证必要性会重新制造误判。
    """
    actions: set[str] = set()
    if isinstance(step_results, list):
        for sr in step_results:
            if not isinstance(sr, dict):
                continue
            action = sr.get("action")
            if action:
                actions.add(str(action).strip().lower())

    steps = getattr(test_case, "steps", None)
    explicit_steps: list = []
    if isinstance(steps, dict) and steps.get("format") == "structured-v1":
        raw_steps = steps.get("steps")
        if isinstance(raw_steps, list):
            explicit_steps = raw_steps
    elif isinstance(steps, dict) and steps.get("format") == FLOW_FORMAT:
        # flow-v1：图是权威，只读服务端编译快照；快照缺失时宁可不补声明，
        # 也不能重新解析渲染文本（会重新制造误判）。
        compiled = steps.get("compiled")
        compiled = compiled if isinstance(compiled, dict) else {}
        raw_steps = compiled.get("steps")
        if isinstance(raw_steps, list):
            explicit_steps = raw_steps
    elif not getattr(test_case, "test_steps", None) and isinstance(steps, list):
        # 与 StepResolver 优先级一致：有文本步骤时不采用旧 JSON list 兜底声明。
        explicit_steps = steps
    for step in explicit_steps:
        if not isinstance(step, dict):
            continue
        action = step.get("action")
        if action:
            actions.add(str(action).strip().lower())
    return actions


def _has_web_context(verify_context: dict) -> bool:
    return any((
        verify_context.get("http_status") is not None,
        bool(verify_context.get("page_title")),
        bool(verify_context.get("page_text")),
        bool(verify_context.get("dom_elements")),
        verify_context.get("session_valid") is not None,
    ))


def _has_phone_step_data(step_results: list[dict]) -> bool:
    for sr in step_results if isinstance(step_results, list) else []:
        if not isinstance(sr, dict):
            continue
        data = sr.get("data")
        if not isinstance(data, dict):
            continue
        if not (data.get("ua_id") or data.get("extension") or data.get("from_ua")):
            continue
        if any(key in data for key in ("registered", "call_state", "signal_events")):
            return True
    return False


def _status_has_evidence(status: dict) -> bool:
    """排除只有 ua_id/call_id 的空壳状态，避免阻塞后续真实状态回读。"""
    return bool(
        isinstance(status.get("registered"), bool)
        or status.get("call_state")
        or status.get("call_state_history")
        or status.get("status")
    )


def _method_is_applicable(
    method: str,
    test_case,
    verify_context: dict,
    step_results: list[dict],
    actions: set[str],
) -> bool:
    """验证方式是否既有证据，也有对应的已解析执行动作。"""
    key = method.strip().lower()
    if key in _WEB_METHOD_NAMES:
        return _has_web_context(verify_context) or bool(
            actions & _WEB_ACTIONS or any(action.startswith("pbx_") for action in actions)
        )
    if key in _SSH_METHOD_NAMES:
        return bool(verify_context.get("ssh_output")) or bool(
            actions & {"ssh", "execute"}
        )
    if key in _PHONE_METHOD_NAMES:
        return bool(
            verify_context.get("phone_status")
            or verify_context.get("phone_status_list")
            or verify_context.get("ua_signal_events")
            or actions & _PHONE_ACTIONS
            or _has_phone_step_data(step_results)
        )
    if key in _RTP_METHOD_NAMES:
        # RTP 由执行器在通话保持/挂机前自动采样。只有真实呼叫/正计数媒体
        # 才能证明适用；单独 answer/hangup 可能只是观察文本解析结果。
        has_positive_rtp = False
        for stats in (verify_context.get("rtp_stats"), verify_context.get("pcap_stats")):
            if not isinstance(stats, dict):
                continue
            try:
                has_positive_rtp = has_positive_rtp or any(
                    int(stats.get(field, 0) or 0) > 0
                    for field in ("packets_sent", "packets_received")
                )
            except (TypeError, ValueError):
                continue
        return bool(verify_context.get("pcap_stats")) or has_positive_rtp or (
            _has_observed_call_evidence(step_results, verify_context)
        )
    if key in _ALARM_METHOD_NAMES:
        # 告警验证必须对应实际触发/查询动作；verify_points 中提到 LOS/告警
        # 不代表用例执行过告警动作，不能据此查库或要求告警证据。
        return bool(
            verify_context.get("alarms")
            or verify_context.get("alarm_cleared") is not None
            or _has_executed_alarm_action(step_results)
        )
    if key in _DEVICE_CONFIG_METHOD_NAMES:
        has_number = bool(
            verify_context.get("caller_number") or verify_context.get("callee_number")
        )
        has_business_judge = bool(re.search(
            r"num_business\s*\(", str(verify_context.get("verify_points") or ""),
            re.IGNORECASE,
        ))
        return has_number or has_business_judge
    if key in _SIP_METHOD_KEYS:
        return bool(
            verify_context.get("signaling_traces")
            or verify_context.get("raw_traces")
            or _has_observed_call_evidence(step_results, verify_context)
        )
    if key == "cdr" or "cdr" in key:
        return bool(
            verify_context.get("cdr_list")
            or verify_context.get("cdr_data")
            or _has_observed_call_evidence(step_results, verify_context)
        )
    return True


def _expected_alarm_type(verify_points: str | None) -> str:
    """从验证点中提取期望的告警类型（LOS/AIS/RAI...），没有则返回空串"""
    upper = (verify_points or "").upper()
    for kw in _ALARM_TYPE_KEYWORDS:
        if kw in upper:
            return kw
    return ""


class VerificationRunner:
    """封装 _verify 及 SIP 信令事件采集/转换逻辑。

    执行顺序：
      1. 无验证方法 → 显式跳过
      2. 构建上下文，裁剪无对应动作/上下文的验证方式（neutral skip）
      3. strict 保留所有必需验证；lenient 才裁剪无呼叫/无信令的 SIP、无呼叫的 CDR
      4. 依次采集 CDR / 告警 / 步骤信令 / 设备配置并调用 VerifyService
      5. skipped/inconclusive 不汇总为 passed，但 not_applicable 的 neutral skip 不判失败
      6. 第 4 步起任何异常返回 {"passed": False, "message": "验证异常: ..."}。
    """

    def __init__(self, registry):
        self.registry = registry
        self.assertion_engine = AssertionEngine()

    async def verify(
        self,
        test_case: TestCase,
        context: TestContext,
        step_results: list[dict],
        device_config: Optional[dict] = None,
        verify_method_override: Optional[str] = None,
    ) -> dict:
        """
        B-603: 执行验证

        ``device_config``：用例级设备配置（多设备对呼）；None 回退执行级配置。
        ``verify_method_override``：SIPp 等外部证据源只接管部分验证方式时使用；
        其余声明的 verifier 仍必须执行，不能被 shortcut 一并跳过。
        """
        effective_config = device_config if device_config is not None else context.device_config
        spec = self._case_spec(test_case)
        # flow-v1 的 compiled.assertions 与 case-spec 同构（同一 AssertionEngine 消费）；
        # 仅断言门禁走 case-spec 语义，避免跳过/裁剪提前短路 required 判据。
        assertion_spec = spec or self._flow_assertion_spec(test_case)
        configured_method = verify_method_override or test_case.verify_method
        # 普通 case-spec/flow-v1 路径由 assertions 推导需要采集的验证方式；SIPp override
        # 仍保留其“只接管 SIP、其余方式继续执行”的边界，类型化断言稍后独立合并。
        verify_method = configured_method
        if assertion_spec and verify_method_override is None:
            verify_method = self._merge_verify_methods(
                configured_method,
                assertions_to_verify_method(assertion_spec),
            )
        if not assertion_spec and (not verify_method or verify_method.lower() in _SKIP_VALUES):
            return {"passed": True, "message": "无验证方法，跳过验证"}

        try:
            from app.config import get_settings
            from app.services.verify_service import VerifyService

            service = VerifyService()
            settings = get_settings()
            policy = settings.verify_policy or "strict"

            verify_context = self._base_context(test_case, step_results)
            verify_context["device_config"] = effective_config or {}
            if spec is not None:
                verify_context["case_spec"] = spec
            actions = _declared_step_actions(test_case, step_results)
            verify_context["declared_actions"] = sorted(actions)
            configured_tz = getattr(settings, "device_timezone", None)
            device_timezone = (
                configured_tz if isinstance(configured_tz, str) and configured_tz.strip() else None
            )
            since, until = self._collection_window(
                context, effective_config, device_timezone=device_timezone,
            )
            verify_context["collection_window"] = {"since": since, "until": until}
            # FUNC-036：DTMF 收号证据由 executor 写入 device_config，统一透传给验证器
            verify_context["dtmf_digits"] = list((effective_config or {}).get("dtmf_digits") or [])
            # case-spec/结构化用例的期望收号必须注入通用验证链；否则 PhoneStatusVerifier
            # 只能证明“收到过 DTMF”，无法识别少号/错号（默认链另有注入，不能覆盖显式步骤用例）。
            expected_digits = self._expected_dtmf_digits(test_case)
            if expected_digits:
                verify_context["expected_digits"] = expected_digits
            # 异常分支期望值（expected_status/end_reason）需在 CDR 采集前可见，
            # 否则负向用例会按“正向”过滤掉 Duration=0 的话单。
            self._apply_expected_values(context, verify_context, device_config=effective_config)
            verify_context["call_evidence"] = _has_observed_call_evidence(
                step_results, verify_context
            )
            verify_context["call_completion_proven"] = _call_completion_proven(
                step_results, verify_context
            )

            # 先收集廉价的步骤上下文，再裁剪“方式已选但动作/上下文均不存在”的验证。
            # 抓包也先读入，避免无呼叫动作但存在真实抓包证据时误裁 SIP 验证。
            self._collect_ssh_output(
                test_case, verify_context, step_results, verify_method=verify_method,
            )
            self._collect_web_context(
                test_case, verify_context, step_results,
                device_config=effective_config, verify_method=verify_method,
            )
            self._collect_capture_traces(
                test_case, context, verify_context, device_config=effective_config,
            )
            verify_method, early, not_applicable = self._drop_inapplicable_methods(
                test_case, verify_method, verify_context, step_results
            )
            if early and assertion_spec is None:
                return early
            # case-spec 的 required 判据仍须由 AssertionEngine 明确给出
            # inconclusive，不能被 verifier 的 neutral skip 提前短路。

            if assertion_spec is None:
                verify_method, early = self._skip_sip_without_call_steps(
                    test_case, verify_method, step_results, policy=policy
                )
                if early:
                    return early

            # 执行期快照优先：先回读话机状态（包含挂机后的 call_state），
            # 再采集 CDR，避免因 call_completion_proven 尚未体现电话状态
            # 中挂机/释放信息而导致 CDR 话单尚未落库时误判“呼叫完成证据不足”。
            await self._collect_phone_status(
                test_case, context, verify_context, step_results,
                verify_method=verify_method,
            )
            # 话机状态回读后刷新呼叫完成证据，确保 CDR 判断可采用电话状态中的
            # disconnected/hung_up/released 作为完成标志。
            verify_context["call_completion_proven"] = _call_completion_proven(
                step_results, verify_context
            )

            # CDR/告警/信令/设备配置四路采集互相独立，并发执行；
            # 每路写入各自的上下文拷贝，最后按原串行顺序合并，避免共享 dict 竞争。
            await self._collect_parallel_evidence(
                test_case, context, verify_context, step_results,
                device_config=effective_config, verify_method=verify_method,
            )
            if assertion_spec is None:
                verify_method, early = self._skip_cdr_without_call(
                    test_case, verify_method, verify_context, step_results, policy=policy
                )
                if early:
                    return early

            if assertion_spec is None:
                verify_method, early = self._skip_sip_without_traces(
                    test_case, verify_method, verify_context, step_results, policy=policy
                )
                if early:
                    return early

            self._apply_expected_values(context, verify_context, device_config=effective_config)
            self._collect_pbx_log(
                test_case, verify_context, effective_config, settings,
                verify_method=verify_method,
            )

            results = await service.verify(verify_method, verify_context, policy=policy)
            if assertion_spec is not None:
                # DeviceConfigVerifier 的逐项检查是 AssertionEngine 可直接消费的
                # 设备配置证据；只注入脱敏后的 number/found/registered 字段。
                for result in results:
                    details = getattr(result, "details", None)
                    if isinstance(details, dict) and isinstance(details.get("checks"), list):
                        verify_context["device_config_checks"] = [
                            {
                                key: check.get(key)
                                for key in (
                                    "judge", "label", "number", "registered",
                                    "found", "ok", "status",
                                )
                                if key in check
                            }
                            for check in details["checks"]
                            if isinstance(check, dict)
                        ]
                assertion_results = self.assertion_engine.evaluate(
                    assertion_spec, verify_context
                )
                return self._summarize_case_spec(
                    assertion_results,
                    results,
                    not_applicable=not_applicable,
                )
            summary = self._summarize(results)
            if not_applicable:
                summary["details"].extend(not_applicable)
            return summary
        except Exception as e:
            logger.error(f"Verification failed: {e}")
            return {"passed": False, "message": f"验证异常: {e}"}

    # ------------------------------------------------------------------
    # case-spec 断言合并
    # ------------------------------------------------------------------

    @staticmethod
    def _case_spec(test_case) -> dict | None:
        steps = getattr(test_case, "steps", None)
        if isinstance(steps, dict) and steps.get("format") == CASE_SPEC_FORMAT:
            return steps
        return None

    @staticmethod
    def _flow_assertion_spec(test_case) -> dict | None:
        """flow-v1 的 compiled 断言快照，转换为 AssertionEngine 可消费的 spec。

        只读编译快照：缺失/为空时返回 None（宁可不补断言，也不重新解析 NL）。
        """
        steps = getattr(test_case, "steps", None)
        if not isinstance(steps, dict) or steps.get("format") != FLOW_FORMAT:
            return None
        compiled = steps.get("compiled")
        compiled = compiled if isinstance(compiled, dict) else {}
        assertions = [
            item for item in (compiled.get("assertions") or []) if isinstance(item, dict)
        ]
        if not assertions:
            return None
        return {
            "format": FLOW_FORMAT,
            "assertions": assertions,
            "evidence": compiled.get("evidence")
            if isinstance(compiled.get("evidence"), dict)
            else {},
            # flow 的断言参数已在编译期完成 ${var} 替换，无需 slots。
            "slots": {},
        }

    @staticmethod
    def _merge_verify_methods(*method_groups: Optional[str]) -> str:
        methods: list[str] = []
        for group in method_groups:
            for method in split_verify_methods(group):
                if method.lower() in _SKIP_VALUES:
                    continue
                if method not in methods:
                    methods.append(method)
        return ",".join(methods)

    @staticmethod
    def _result_status(result) -> str:
        status = getattr(result, "status", None)
        if status not in ("passed", "failed", "skipped", "inconclusive"):
            status = "passed" if getattr(result, "passed", False) else "failed"
        return status

    @staticmethod
    def _result_details(results) -> list[dict]:
        details_out: list[dict] = []
        for result in results:
            raw = getattr(result, "details", None)
            item = dict(raw) if isinstance(raw, dict) else {"raw": raw}
            item.setdefault("verifier", getattr(result, "verifier", "unknown"))
            item.setdefault("status", VerificationRunner._result_status(result))
            item.setdefault("message", getattr(result, "message", ""))
            details_out.append(item)
        return details_out

    @staticmethod
    def _summarize_case_spec(
        assertion_results,
        verifier_results,
        *,
        not_applicable: list[dict] | None = None,
    ) -> dict:
        """required 断言门禁 + 既有 verifier 结果合并。

        optional-only 验证方式的失败/缺失不单独决定用例失败；required 断言
        失败优先于 verifier 通过，required 证据不足统一保持 inconclusive。
        """
        required_results = [
            result for result in assertion_results
            if isinstance(getattr(result, "details", None), dict)
            and result.details.get("required") is True
        ]
        required_types = {
            str(result.details.get("assertion_type") or "").strip().lower()
            for result in required_results
        }
        optional_types = {
            str(result.details.get("assertion_type") or "").strip().lower()
            for result in assertion_results
            if isinstance(getattr(result, "details", None), dict)
            and result.details.get("required") is False
            and result.details.get("reason") != "not_declared"
        }
        optional_only = optional_types - required_types

        gating_verifiers = []
        for result in verifier_results:
            verifier = str(getattr(result, "verifier", "")).strip().lower()
            assertion_type = _VERIFIER_ASSERTION_TYPES.get(verifier)
            if assertion_type not in optional_only:
                gating_verifiers.append(result)

        failed_messages = [
            getattr(result, "message", "")
            for result in [*required_results, *gating_verifiers]
            if VerificationRunner._result_status(result) == "failed"
        ]
        if failed_messages:
            status = "failed"
            message = "; ".join(filter(None, failed_messages))
        elif required_results and any(
            VerificationRunner._result_status(result) != "passed" for result in required_results
        ):
            status = "inconclusive"
            message = "; ".join(
                getattr(result, "message", "") for result in required_results
                if VerificationRunner._result_status(result) != "passed"
            )
        else:
            unavailable_verifiers = []
            for result in gating_verifiers:
                result_status = VerificationRunner._result_status(result)
                if result_status not in {"skipped", "inconclusive"}:
                    continue
                details = getattr(result, "details", None)
                if isinstance(details, dict) and details.get("reason") == "not_applicable":
                    continue
                unavailable_verifiers.append(result)
            if unavailable_verifiers:
                status = "inconclusive"
                message = "; ".join(getattr(result, "message", "") for result in unavailable_verifiers)
            elif required_results:
                status = "passed"
                message = f"case-spec required 断言通过 ({len(required_results)}/{len(required_results)})"
            else:
                # 没有 required 判据时不能把“全部 optional 缺失”当成正向通过。
                summary = VerificationRunner._summarize(gating_verifiers)
                summary["details"] = (
                    VerificationRunner._result_details(assertion_results)
                    + VerificationRunner._result_details(verifier_results)
                    + list(not_applicable or [])
                )
                return summary

        return {
            "passed": status == "passed",
            "status": status,
            "message": message,
            "details": (
                VerificationRunner._result_details(assertion_results)
                + VerificationRunner._result_details(verifier_results)
                + list(not_applicable or [])
            ),
        }

    # ------------------------------------------------------------------
    # 验证方式裁剪（返回 (剩余方式, 提前返回的结果或 None)）
    # ------------------------------------------------------------------

    @staticmethod
    def _drop_inapplicable_methods(
        test_case,
        verify_method: str,
        verify_context: dict,
        step_results: list[dict],
    ) -> tuple[str, dict | None, list[dict]]:
        """裁剪未声明对应动作、也没有执行上下文的验证方式。

        返回的 skipped 详情使用 ``reason=not_applicable``，与“动作已声明但证据
        缺失”的 skipped 明确区分；前者是 neutral skip，不能把用例判成 failed。
        """
        methods = split_verify_methods(verify_method)
        actions = _declared_step_actions(test_case, step_results)
        kept: list[str] = []
        skipped: list[dict] = []
        for method in methods:
            if _method_is_applicable(
                method, test_case, verify_context, step_results, actions
            ):
                kept.append(method)
                continue
            reason = f"未声明对应的 {method} 执行动作，且未采集到执行上下文"
            skipped.append({
                "verifier": method,
                "status": "skipped",
                "message": reason,
                "reason": "not_applicable",
            })

        if not skipped:
            return verify_method, None, []
        remaining = ",".join(kept)
        logger.info(
            "用例 %s neutral skip 无对应动作/上下文的验证方式: %s",
            getattr(test_case, "case_id", "?"),
            ", ".join(item["verifier"] for item in skipped),
        )
        if not remaining:
            labels = ", ".join(item["verifier"] for item in skipped)
            return "", {
                "passed": True,
                "status": "skipped",
                "neutral": True,
                "message": f"无对应执行动作，未执行验证: {labels}",
                "details": skipped,
            }, skipped
        return remaining, None, skipped

    @staticmethod
    def _drop_and_skip(
        test_case, verify_method: str, predicate, message: str, log_message: str,
    ):
        """lenient 裁剪一组验证方式；全部被裁剪时返回显式 skipped（不伪装通过）。"""
        remaining, dropped = drop_methods(verify_method, predicate)
        if not dropped:
            return verify_method, None
        logger.info(f"用例 {test_case.case_id} {log_message}")
        if not remaining:
            return verify_method, {
                "passed": False,
                "status": "skipped",
                "message": message,
            }
        return remaining, None

    @staticmethod
    def _skip_sip_without_call_steps(
        test_case, verify_method: str, step_results: list[dict], policy: str = "strict"
    ):
        """无 call/answer/hangup 成功步骤时，lenient 才裁剪 SIP 信令验证。

        strict 下显式选择的验证方式属于必需证据，缺少呼叫步骤必须交由
        SipSignalVerifier 判失败，不能提前返回 passed=True。
        """
        if _has_passed_action(step_results, ("call", "answer", "hangup")):
            return verify_method, None
        if policy != "lenient":
            return verify_method, None
        return VerificationRunner._drop_and_skip(
            test_case, verify_method, lambda m: m in SIP_METHOD_NAMES,
            "无 SIP 呼叫步骤，跳过 SIP 信令验证",
            "无 SIP 呼叫步骤，lenient 跳过 SIP 信令验证",
        )

    @staticmethod
    def _skip_cdr_without_call(
        test_case,
        verify_method: str,
        verify_context: dict,
        step_results: list[dict],
        policy: str = "strict",
    ):
        """没有成功的 call 步骤且未采集到 CDR 时，lenient 才裁剪 CDR 验证。"""
        if verify_context.get("cdr_list") or not verify_method:
            return verify_method, None
        if (
            _has_passed_action(step_results, ("call",))
            or "cdr" not in verify_method.lower()
            or policy != "lenient"
        ):
            return verify_method, None
        return VerificationRunner._drop_and_skip(
            test_case, verify_method, lambda m: "CDR" in m,
            "No call made, skip CDR verification",
            "no call passed, lenient skip CDR verification",
        )

    @staticmethod
    def _skip_sip_without_traces(
        test_case,
        verify_method: str,
        verify_context: dict,
        step_results: list[dict],
        policy: str = "strict",
    ):
        """所有采集途径都没有信令数据时，仅 lenient 显式跳过 SIP 验证。

        strict 必须保留验证方式，让 SipSignalVerifier 因缺少必需证据而失败；
        不能再把采集缺失转换成 passed=True。
        """
        if verify_context.get("signaling_traces") or verify_context.get("raw_traces"):
            return verify_method, None
        if policy != "lenient":
            return verify_method, None
        _, dropped = drop_methods(verify_method, lambda m: m in SIP_METHOD_NAMES)
        if not dropped:
            return verify_method, None
        if _has_passed_action(step_results, ("call",)):
            logger.warning(
                f"用例 {test_case.case_id} 有 call 步骤但未采集到 SIP 信令，"
                f"lenient 策略跳过 SIP 信令验证"
            )
        else:
            logger.info(f"用例 {test_case.case_id} 无实际 call 步骤，lenient 跳过 SIP 信令验证")
        return VerificationRunner._drop_and_skip(
            test_case, verify_method, lambda m: m in SIP_METHOD_NAMES,
            "无 SIP 信令数据采集，跳过 SIP 信令验证",
            "lenient 跳过 SIP 信令验证",
        )

    # ------------------------------------------------------------------
    # 验证上下文构建
    # ------------------------------------------------------------------

    @staticmethod
    def _collection_window(
        context, device_config: Optional[dict] = None, device_timezone: Optional[str] = None,
    ) -> tuple[datetime, datetime]:
        """返回采集窗口（设备本地时间、无时区信息）。

        优先使用本次用例尝试的开始时间；缺失时回退执行记录开始时间，再回退
        TestContext 的 epoch 时间。两者都不可用时收紧为当前时刻，绝不退化为
        无上界的历史查询。
        """
        until = device_now(device_timezone).replace(tzinfo=None)
        config = device_config if isinstance(device_config, dict) else {}
        since = config.get("case_started_at")
        execution = getattr(context, "execution", None)
        if not isinstance(since, datetime):
            since = getattr(execution, "start_time", None) if execution is not None else None
        if not isinstance(since, datetime):
            epoch_start = getattr(context, "_start_time", None)
            if (
                isinstance(epoch_start, (int, float))
                and not isinstance(epoch_start, bool)
                and math.isfinite(epoch_start)
            ):
                since = datetime.fromtimestamp(epoch_start, tz=timezone.utc)
            else:
                since = until
        since = to_device_naive(since, device_timezone)
        return min(since, until), until

    @staticmethod
    def _base_context(test_case, step_results: list[dict]) -> dict:
        return {
            "test_case": test_case,
            "verify_points": getattr(test_case, "verify_points", None) or "",
            "caller_number": getattr(test_case, "caller_number", None) or "",
            "callee_number": getattr(test_case, "callee_number", None) or "",
            "step_results": step_results,
        }

    @staticmethod
    def _expected_dtmf_digits(test_case) -> str:
        """提取本用例期望收号：case-spec slots → 结构化 dtmf 步骤 → parameters。"""
        steps = getattr(test_case, "steps", None)
        if isinstance(steps, dict):
            slots = steps.get("slots") or {}
            if isinstance(slots, dict) and slots.get("digits") not in (None, ""):
                return str(slots["digits"])
            compiled = steps.get("compiled") if isinstance(steps.get("compiled"), dict) else {}
            declared_steps = steps.get("steps") or compiled.get("steps") or []
            for step in declared_steps:
                if not isinstance(step, dict) or step.get("action") not in {"dtmf", "send_dtmf"}:
                    continue
                params = step.get("params") or {}
                if isinstance(params, dict) and params.get("digits") not in (None, ""):
                    return str(params["digits"])
            if steps.get("format") == CASE_SPEC_FORMAT:
                for assertion in steps.get("assertions") or []:
                    if not isinstance(assertion, dict) or assertion.get("type") != "phone_status":
                        continue
                    require = assertion.get("require") or {}
                    if not isinstance(require, dict):
                        continue
                    expected = require.get("dtmf_sent")
                    if isinstance(expected, dict):
                        expected = expected.get("digits") or expected.get("expected_digits")
                    if (
                        isinstance(expected, str)
                        and expected.strip()
                        and expected.strip().lower() not in {"true", "false"}
                    ):
                        return expected.strip()
        parameters = getattr(test_case, "parameters", None)
        if isinstance(parameters, dict):
            for key in ("digits", "dtmf_digits"):
                if parameters.get(key) not in (None, ""):
                    return str(parameters[key])
        return ""

    @staticmethod
    def _ua_ids_for_case(test_case, step_results: list[dict] | None = None) -> set[str]:
        """收集本用例主被叫及步骤中实际涉及的 UA ID。"""
        ua_ids = {
            str(num) for num in (test_case.caller_number, test_case.callee_number) if num
        }
        keys = (
            "extension", "from_ua", "ua_id", "callee", "caller", "target", "number",
        )
        for sr in step_results or []:
            if not isinstance(sr, dict):
                continue
            for source in (sr.get("params"), sr.get("data")):
                if not isinstance(source, dict):
                    continue
                for key in keys:
                    value = source.get(key)
                    if value and str(value).isdigit():
                        ua_ids.add(str(value))
        return ua_ids

    async def _read_status_with_recover(
        self, plugin, ua_id, context, verify_context, errors: list[str],
    ) -> dict:
        """读取一次 UA 状态；空/异常时尝试补注册后重读，返回成功快照或空字典。"""
        try:
            status = await plugin.execute("status", ua_id=ua_id)
            if isinstance(status, dict) and status:
                return dict(status)  # 成功获取的状态快照
            errors.append(f"{ua_id}: 空状态响应")
        except Exception as exc:
            errors.append(f"{ua_id}: {exc}")

        # UA 可能未注册，尝试重新注册后再读取
        if not await self._ensure_ua_registered(plugin, ua_id, context, verify_context):
            return {}
        try:
            status = await plugin.execute("status", ua_id=ua_id)
            if isinstance(status, dict) and status:
                return dict(status)
            errors.append(f"{ua_id}: 空状态响应 (after re-register)")
        except Exception as exc2:
            errors.append(f"{ua_id}: {exc2}")
        return {}

    @staticmethod
    async def _ensure_ua_registered(plugin, ua_id, context, verify_context) -> bool:
        """确保UA已注册，若未注册则尝试注册并返回是否成功"""
        # 1. 先检查是否已经注册
        try:
            status = await plugin.execute("status", ua_id=ua_id)
            if isinstance(status, dict) and (status.get("registered") or status.get("status") == "registered"):
                return True
        except Exception:
            pass  # 忽略注册检查时的异常

        def _lookup(source, key, default=None):
            if isinstance(source, dict):
                return source.get(key, default)
            return getattr(source, key, default)

        # 2. 尝试从上下文中提取注册所需的凭据
        extension = None
        password = None
        registrar = None

        # 优先从 phone_status 或 phone_status_list 中提取
        phone_status_list = _lookup(verify_context, "phone_status_list", []) or []
        if isinstance(phone_status_list, list):
            for status in phone_status_list:
                if isinstance(status, dict) and str(status.get("ua_id")) == str(ua_id):
                    extension = status.get("extension")
                    password = status.get("password")
                    break

        # 如果没找到，尝试从 step_results 中提取
        if not extension:
            for sr in (_lookup(verify_context, "step_results", []) or []):
                if not isinstance(sr, dict):
                    continue
                data = sr.get("data") or sr.get("result") or {}
                if isinstance(data, dict) and str(
                    data.get("ua_id") or data.get("extension") or data.get("from_ua") or ""
                ) == str(ua_id):
                    extension = data.get("extension") or data.get("ua_id")
                    password = data.get("password")
                    break

        # 3. 从 context 中提取（context 可能是 TestContext 对象或 dict）
        if not extension:
            declared_actions = _lookup(context, "declared_actions", {}) or {}
            if isinstance(declared_actions, dict):
                for action, action_params in declared_actions.items():
                    if str(action).lower() == "register" and isinstance(action_params, dict):
                        extension = action_params.get("extension")
                        password = action_params.get("password")
                        registrar = action_params.get("registrar")
                        break
            phone_status = _lookup(verify_context, "phone_status", {}) or {}
            if isinstance(phone_status, dict):
                extension = extension or phone_status.get("extension")
                password = password or phone_status.get("password")
                registrar = registrar or phone_status.get("sip_registrar")

        # 4. 如果仍然没有找到，尝试从 device_config 中提取
        if not extension:
            dc = _lookup(context, "device_config", {}) or {}
            extension = (dc.get("sip_user") or dc.get("sip_extension"))
            password = dc.get("sip_password")
            registrar = dc.get("sip_registrar")

        # 5. 最后尝试使用 ua_id 作为 extension
        if not extension:
            extension = ua_id

        if not password:
            return False

        # 6. 尝试注册
        try:
            await plugin.execute("register", extension=extension, password=password, registrar=registrar)
            try:
                status = await plugin.execute("status", ua_id=ua_id)
                if isinstance(status, dict) and (status.get("registered") or status.get("status") == "registered"):
                    return True
            except Exception:
                pass
            return True
        except Exception as e:
            logger.warning(f"UA {ua_id} registration failed: {e}")
            return False

    async def _collect_phone_status(
        self, test_case, context, verify_context: dict, step_results: list[dict],
        verify_method: Optional[str] = None,
    ) -> None:
        """回读并合并 SipManager 话机状态，补齐执行期快照缺失的 UA。"""
        vm = test_case.verify_method if verify_method is None else verify_method
        if not _method_selected(vm, _PHONE_METHOD_NAMES):
            return

        raw_statuses = list(verify_context.get("phone_status_list") or [])
        if isinstance(verify_context.get("phone_status"), dict):
            raw_statuses.append(verify_context["phone_status"])
        statuses: dict[str, dict] = {
            str(status["ua_id"]): dict(status)
            for status in raw_statuses
            if isinstance(status, dict) and status.get("ua_id")
        }
        ua_events: dict[str, list[dict]] = {
            str(uid): [event for event in events if isinstance(event, dict)]
            for uid, events in (verify_context.get("ua_signal_events") or {}).items()
            if isinstance(events, list)
        }

        plugin = self.registry.get("SipTerminal")
        if plugin is None:
            verify_context["phone_status_collection_error"] = "SipTerminal/SipManager 不可用"
            return

        errors: list[str] = []
        for ua_id in sorted(self._ua_ids_for_case(test_case, step_results)):
            previous = statuses.get(ua_id, {})
            status = await self._read_status_with_recover(
                plugin, ua_id, context, verify_context, errors
            )

            try:
                event_result = await plugin.execute("get_signal_events", ua_id=ua_id)
            except Exception:
                event_result = None
            if isinstance(event_result, dict):
                events = event_result.get("signal_events") or event_result.get("events") or []
            elif isinstance(event_result, list):
                events = event_result
            else:
                events = []
            events = [event for event in events if isinstance(event, dict)] if isinstance(events, list) else []

            snapshot = {**previous, **status}
            snapshot["ua_id"] = str(snapshot.get("ua_id") or ua_id)
            status_value = str(snapshot.get("status") or "")
            if status_value and status_value not in {"registered", "unregistered", "ok"}:
                snapshot.setdefault("call_state", status_value)

            if events:
                merged_events = list(ua_events.get(ua_id, []))
                seen = {
                    (
                        event.get("call_id"), event.get("state"), event.get("sip_code"),
                        event.get("sip_method"), event.get("timestamp"),
                    )
                    for event in merged_events
                }
                for event in events:
                    if isinstance(event, dict):
                        event.setdefault("ua_id", ua_id)
                    key = (
                        event.get("call_id"), event.get("state"), event.get("sip_code"),
                        event.get("sip_method"), event.get("timestamp"),
                    )
                    if key not in seen:
                        merged_events.append(event)
                        seen.add(key)
                ua_events[ua_id] = merged_events
                history = list(snapshot.get("call_state_history") or [])
                for event in merged_events:
                    state = str(event.get("state") or "").lower()
                    if state and state not in {"tsx", "null", "error"} and (
                        not history or history[-1] != state
                    ):
                        history.append(state)
                if history:
                    snapshot["call_state_history"] = history
                    snapshot["call_state"] = history[-1]

            if _status_has_evidence(snapshot):
                statuses[ua_id] = snapshot
            elif previous:
                statuses[ua_id] = previous

        if statuses:
            verify_context["phone_status_list"] = list(statuses.values())
        if ua_events:
            verify_context["ua_signal_events"] = ua_events
        if errors:
            existing = str(verify_context.get("phone_status_collection_error") or "")
            verify_context["phone_status_collection_error"] = "; ".join(filter(None, [
                existing, *errors,
            ]))

    async def _collect_parallel_evidence(
        self,
        test_case,
        context,
        verify_context: dict,
        step_results: list[dict],
        *,
        device_config=None,
        verify_method: Optional[str] = None,
    ) -> None:
        """话机状态之后并发采集 CDR/告警/信令/设备配置，再按原顺序合并字段。"""
        repos = getattr(context, "repos", None)
        base_keys = set(verify_context)
        base_snapshot = dict(verify_context)
        staged = [dict(verify_context) for _ in range(4)]
        outcomes = await asyncio.gather(
            self._collect_cdr(
                test_case, staged[0], repos=repos,
                device_config=device_config, verify_method=verify_method,
            ),
            self._collect_alarms(
                test_case, staged[1], repos=repos,
                device_config=device_config, verify_method=verify_method,
            ),
            self._collect_step_signaling(
                test_case, context, staged[2], step_results,
                verify_method=verify_method,
            ),
            self._collect_device_db(
                test_case, context, staged[3], device_config,
                verify_method=verify_method,
            ),
            return_exceptions=True,
        )
        # 失败语义保持与串行一致：按原采集顺序合并成功结果，遇到首个异常立即抛出。
        for staged_ctx, outcome in zip(staged, outcomes, strict=True):
            if isinstance(outcome, BaseException):
                raise outcome
            for key in list(base_keys):
                if key not in staged_ctx:
                    verify_context.pop(key, None)
            for key, value in staged_ctx.items():
                if key not in base_snapshot or (
                    value is not base_snapshot[key]
                    and value != base_snapshot[key]
                ):
                    verify_context[key] = value

    @staticmethod
    async def _collect_cdr(
        test_case, verify_context: dict, *, repos=None, device_config: Optional[dict] = None,
        verify_method: Optional[str] = None,
    ) -> None:
        """按执行窗口与主被叫采集 CDR；异常写入上下文供验证器判失败。

        多设备：优先用用例绑定设备的 ippbx 库；无设备凭据回退全局 settings。
        """
        vm = test_case.verify_method if verify_method is None else verify_method
        if not _method_selected(vm, ("CDR话单", "cdr")):
            return
        try:
            from app.config import get_settings
            from app.services.cdr_collector import CdrDataCollector

            settings = get_settings()
            collector = await _open_collector(
                CdrDataCollector, test_case, repos, device_config, settings
            )
            since, until = _collection_bounds(verify_context, "CDR")
            # “CDR 5条”类用例需要等最后几条话单落库；只按“非空”提前返回会
            # 在 4/5 条时误判失败。条数期望从 verify_points 解析。
            count_match = re.search(
                r"CDR[^\d]{0,6}(\d+)\s*条", str(test_case.verify_points or "")
            )
            expected_count = int(count_match.group(1)) if count_match else 1
            spec = VerificationRunner._case_spec(test_case)
            if spec:
                for assertion in spec.get("assertions") or []:
                    if not isinstance(assertion, dict) or assertion.get("type") != "cdr":
                        continue
                    require = assertion.get("require") or {}
                    if not isinstance(require, dict):
                        continue
                    try:
                        expected_count = max(expected_count, int(require.get("min_records") or 1))
                    except (TypeError, ValueError):
                        continue
            slack = max(0, int(getattr(settings, "ippbx_cdr_window_slack_sec", 0) or 0))
            query_since = since - timedelta(seconds=slack)
            try:
                # 挂机后设备 CDR 落库存在毫秒级延迟（实测 16:37:57 查询时
                # 00:37:57 的话单尚未提交），单次查询会把已发生的通话误判为
                # “未找到 CDR 话单”。统一走带等待的重试查询。
                cdr_list = await collector.query_with_retry(
                    caller=test_case.caller_number or "",
                    callee=test_case.callee_number or "",
                    expected_end_reason=str(verify_context.get("expected_end_reason") or ""),
                    since=query_since,
                    until=until,
                    max_retries=6,
                    retry_interval=2.0,
                    raise_on_error=True,
                    min_records=expected_count,
                )
            finally:
                await _close_collector(collector)
            verify_context["cdr_list"] = cdr_list
            verify_context.pop("cdr_collection_error", None)
            logger.info(f"CDR 采集完成: {len(cdr_list)} 条记录")
        except Exception as e:
            logger.warning(f"CDR 数据采集失败: {e}")
            verify_context["cdr_list"] = []
            verify_context["cdr_collection_error"] = str(e)

    @staticmethod
    async def _collect_alarms(
        test_case, verify_context: dict, *, repos=None, device_config: Optional[dict] = None,
        verify_method: Optional[str] = None,
    ) -> None:
        """按执行窗口采集告警；仅实际告警触发/查询动作适用。"""
        vm = test_case.verify_method if verify_method is None else verify_method
        if not _method_selected(vm, _ALARM_METHOD_NAMES):
            return
        if not _has_executed_alarm_action(verify_context.get("step_results") or []):
            return
        try:
            from app.config import get_settings
            from app.services.alarm_collector import AlarmCollector

            settings = get_settings()
            alm_collector = await _open_collector(
                AlarmCollector, test_case, repos, device_config, settings
            )
            since, until = _collection_bounds(verify_context, "告警")

            expected_alm_type = _expected_alarm_type(test_case.verify_points)
            # 告警可能需要几秒才写入 DB，带重试查询；窗口上界固定在验证开始前，
            # 防止重试期间其他批次的新告警混入本次结果。
            try:
                alarm_list = await alm_collector.query_with_retry(
                    since=since,
                    until=until,
                    expected_type=expected_alm_type,
                    max_retries=5,
                    retry_interval=2.0,
                    raise_on_error=True,
                )
            finally:
                await _close_collector(alm_collector)
            verify_context["alarms"] = alarm_list
            verify_context.pop("alarm_collection_error", None)
            if expected_alm_type:
                verify_context["expected_alarm_type"] = expected_alm_type
            logger.info(
                f"告警日志采集完成: {len(alarm_list)} 条记录 "
                f"(期望类型={expected_alm_type or '任意'})"
            )
        except Exception as e:
            logger.warning(f"告警日志采集失败: {e}")
            verify_context["alarms"] = []
            verify_context["alarm_collection_error"] = str(e)

    @staticmethod
    def _collect_ssh_output(
        test_case, verify_context: dict, step_results: list[dict],
        verify_method: Optional[str] = None,
    ) -> None:
        """从步骤结果中提取 SSH 命令输出（供 SshVerifier 校验）。

        SshPlugin execute 返回 {stdout, command, ...}，但 step_results 中 action 为 "ssh"
        （StepParser 映射），SshVerifier 默认查找 action=="execute" 会漏掉，
        这里显式提取并以 ssh_output/ssh_command 注入 verify_context。
        """
        vm = test_case.verify_method if verify_method is None else verify_method
        if not (vm and ("SSH命令" in vm or "ssh" in vm.lower())):
            return
        ssh_outputs: list[str] = []
        ssh_commands: list[str] = []
        for sr in step_results:
            if not isinstance(sr, dict):
                continue
            # 匹配 action in ("ssh", "execute")，兼容 StepParser 与直接调用
            if sr.get("action", "") not in ("ssh", "execute"):
                continue
            sr_data = sr.get("data")
            if not isinstance(sr_data, dict):
                continue
            stdout = sr_data.get("stdout", "")
            if stdout and isinstance(stdout, str):
                ssh_outputs.append(stdout)
                cmd = sr_data.get("command", "")
                if cmd:
                    ssh_commands.append(str(cmd))
        if ssh_outputs:
            verify_context["ssh_output"] = "\n---\n".join(ssh_outputs)
            verify_context["ssh_command"] = "; ".join(ssh_commands)
            logger.info(f"SSH 输出采集完成: {len(verify_context['ssh_output'])} 字符")

    @staticmethod
    def _merge_web_snapshot(
        verify_context: dict, snapshot: dict, *, structured: bool = False,
    ) -> None:
        """把统一 Web 快照展平为 WebVerifier 字段，同时保留完整结构化上下文。"""
        if not isinstance(snapshot, dict):
            return
        has_page_evidence = any((
            snapshot.get("page_title"), snapshot.get("url"), snapshot.get("page_url"),
            snapshot.get("page_text"), snapshot.get("body_text"), snapshot.get("dom_elements"),
        ))
        if structured and (has_page_evidence or "web_context" not in verify_context):
            verify_context["web_context"] = snapshot

        if snapshot.get("http_status") is not None:
            verify_context["http_status"] = snapshot["http_status"]
        title = snapshot.get("page_title") or snapshot.get("title")
        if title:
            verify_context["page_title"] = str(title)
        url = snapshot.get("page_url") or snapshot.get("url")
        if url:
            verify_context["page_url"] = str(url)
            verify_context["url"] = str(url)
        page_text = snapshot.get("page_text") or snapshot.get("body_text") or snapshot.get("text")
        if isinstance(page_text, str) and page_text:
            verify_context["page_text"] = page_text
        elements = snapshot.get("dom_elements")
        if isinstance(elements, list) and elements:
            verify_context["dom_elements"] = [
                elem for elem in elements if isinstance(elem, dict)
            ]
        if isinstance(snapshot.get("dom_summary"), dict):
            verify_context["dom_summary"] = snapshot["dom_summary"]
        if isinstance(snapshot.get("session_valid"), bool):
            verify_context["session_valid"] = snapshot["session_valid"]
        for key in ("session_id", "page_id"):
            if snapshot.get(key):
                verify_context[key] = snapshot[key]
        screenshot = snapshot.get("screenshot_path") or snapshot.get("path")
        if screenshot:
            verify_context["screenshot_path"] = str(screenshot)
        if snapshot.get("collection_error"):
            verify_context["web_collection_error"] = str(snapshot["collection_error"])
        elif structured and has_page_evidence:
            verify_context.pop("web_collection_error", None)

    @staticmethod
    def _collect_web_context(
        test_case, verify_context: dict, step_results: list[dict],
        device_config: Optional[dict] = None,
        verify_method: Optional[str] = None,
    ) -> None:
        """从 PBXWeb/WebPage 步骤与 device_config 提取 WebVerifier 可消费的页面上下文。"""
        configured = test_case.verify_method if verify_method is None else verify_method
        vm = str(configured or "").lower()
        if "web" not in vm:
            return

        page_texts: list[str] = []
        dom_elements: list[dict] = []
        step_contexts: list[dict] = []
        for sr in step_results if isinstance(step_results, list) else []:
            if not isinstance(sr, dict):
                continue
            data = sr.get("data") if isinstance(sr.get("data"), dict) else {}
            web_context = sr.get("web_context")
            if not isinstance(web_context, dict):
                web_context = data.get("web_context")
            if isinstance(web_context, dict):
                if (
                    "session_valid" not in web_context
                    and str(data.get("status") or "").lower() in {"logged_in", "success", "ok"}
                ):
                    web_context = {**web_context, "session_valid": True}
                step_contexts.append(web_context)
                continue

            # 兼容旧 WebPage 动作直接返回 title/text/path 的契约。
            action = str(sr.get("action") or "").lower()
            if action not in _WEB_ACTIONS and not action.startswith("pbx_"):
                continue
            snapshot = {
                key: value for key, value in data.items()
                if key not in {"page_text", "body_text", "text", "dom_elements"}
            }
            # 登录页方法返回 {"status": "logged_in", "url": ...}，没有显式
            # session_valid；这里把成功登录归一化为会话有效证据，供 web 断言
            # （require.session_valid）判定，避免只能依赖页面级 http_status。
            if (
                "session_valid" not in snapshot
                and str(data.get("status") or "").lower() in {"logged_in", "success", "ok"}
            ):
                snapshot["session_valid"] = True
            VerificationRunner._merge_web_snapshot(verify_context, snapshot)
            page_text = data.get("page_text") or data.get("text")
            if isinstance(page_text, str) and page_text:
                page_texts.append(page_text)
            elements = data.get("dom_elements")
            if isinstance(elements, list):
                dom_elements.extend(elem for elem in elements if isinstance(elem, dict))

        config = device_config if isinstance(device_config, dict) else {}
        history = config.get("web_context_history")
        contexts = (
            [item for item in history if isinstance(item, dict)]
            if isinstance(history, list) and history else list(step_contexts)
        )
        latest = config.get("web_context")
        if isinstance(latest, dict) and (not contexts or contexts[-1] is not latest):
            contexts.append(latest)
        for web_context in contexts:
            VerificationRunner._merge_web_snapshot(
                verify_context, web_context, structured=True,
            )
        # device_config.web_context_history 优先于 step_contexts；历史快照可能没有
        # session_valid，登录步骤的会话证据不能被历史覆盖掉。
        if any(
            isinstance(item, dict) and item.get("session_valid") is True
            for item in step_contexts
        ):
            verify_context["session_valid"] = True
        if contexts:
            verify_context["web_contexts"] = contexts
        if config.get("web_collection_error"):
            verify_context["web_collection_error"] = str(config["web_collection_error"])

        # 旧 get_text/DOM 检查结果仍保留累加语义，避免结构化改造引入回归。
        if page_texts:
            current = verify_context.get("page_text")
            verify_context["page_text"] = "\n".join(
                ([current] if isinstance(current, str) and current else []) + page_texts
            )
        if dom_elements:
            verify_context["dom_elements"] = (
                list(verify_context.get("dom_elements") or []) + dom_elements
            )

    @staticmethod
    def _collect_capture_traces(
        test_case, context, verify_context: dict,
        device_config: Optional[dict] = None,
    ) -> None:
        """从抓包数据（device_config.capture_data[case_id]）中提取信令追踪"""
        if device_config is None:
            device_config = context.device_config
        device_config = device_config or {}
        capture_errors = device_config.get("capture_errors") or {}
        capture_error = capture_errors.get(test_case.case_id) if isinstance(capture_errors, dict) else None
        # 兼容旧调用方直接注入的全局错误；新执行器按 case_id 隔离。
        capture_error = capture_error or device_config.get("capture_collection_error")
        if capture_error:
            verify_context["signaling_collection_error"] = str(capture_error)
        capture_data = device_config.get("capture_data", {})
        case_capture = capture_data.get(test_case.case_id, {})
        if not case_capture:
            return
        case_error = case_capture.get("collection_error")
        if case_error:
            verify_context["signaling_collection_error"] = str(case_error)
        traces = case_capture.get("traces") or case_capture.get("sip_traces") or []
        if traces:
            verify_context["signaling_traces"] = traces
        raw = case_capture.get("raw_traces") or case_capture.get("raw_data") or ""
        if raw:
            verify_context["raw_traces"] = raw

    @staticmethod
    def _collect_pbx_log(
        test_case,
        verify_context: dict,
        device_config: Optional[dict],
        settings,
        verify_method: Optional[str] = None,
    ) -> None:
        """把执行器已固定的 PBX 日志摘要注入验证上下文。"""
        verify_context["pbx_log_enabled"] = bool(settings.pbx_log_enabled)
        configured = test_case.verify_method if verify_method is None else verify_method
        if not _method_selected(configured, {"PBX日志", "pbx_log"}):
            return
        config = device_config if isinstance(device_config, dict) else {}
        summary = config.get("pbx_log_summary")
        if isinstance(summary, dict):
            verify_context["pbx_log_summary"] = summary
        elif isinstance(config.get("pbx_log_session"), dict):
            verify_context["pbx_log_summary"] = {
                "ok": False,
                "status": "failed",
                "error": (config.get("pbx_log_session") or {}).get("error")
                or "日志会话未完成收尾",
            }

    async def _collect_device_db(
        self, test_case, context, verify_context: dict, device_config: Optional[dict] = None,
        verify_method: Optional[str] = None,
    ) -> None:
        """为「设备配置」验证方式解析 ippbx 库连接参数（按用例绑定设备）。

        写入 verify_context["device_db"] = {host, port, user, password, db}；
        未绑定设备或凭据不可用时写 None（验证器按 policy 判 skipped/inconclusive）。
        """
        from app.services import device_access

        vm = test_case.verify_method if verify_method is None else verify_method
        if not vm or not any(name in vm.lower() for name in ("设备配置", "device_config")):
            return
        if "device_db" in verify_context:
            return
        device_config = device_config or getattr(context, "device_config", None) or {}
        device_id = device_config.get("device_id")
        repos = getattr(context, "repos", None)
        if not device_id or repos is None:
            return
        try:
            device = await repos.device.get(int(device_id))
            if device is None:
                verify_context["device_db"] = None
                return
            credentials = repos.device.decrypt_credentials(
                device, include_sip=False, include_web=False, include_db=True
            )
            verify_context["device_db"] = device_access.db_params_from_device(device, credentials)
        except Exception as exc:
            logger.warning(f"Device db credentials unavailable for config verify: {exc}")
            verify_context["device_db"] = None

    async def _collect_step_signaling(
        self, test_case, context, verify_context: dict, step_results: list[dict],
        verify_method: Optional[str] = None,
    ) -> None:
        """从步骤结果与主被叫 UA 汇聚 SIP 信令；没有时回读并转换。
        主叫侧事件），而呼叫另一侧（被叫）的 200/ACK 事件不会出现在其中；
        单靠步骤事件会误判“缺少 200/ACK”。因此只要用例声明了 SIP 信令验证，
        就同时回读当事 UA 的事件并与步骤事件去重合并。
        """
        if "signaling_traces" in verify_context:
            return
        vm = test_case.verify_method if verify_method is None else verify_method
        wants_sip = _method_selected(vm, SIP_METHOD_NAMES)

        all_signal_events: list[dict] = []
        seen: set[tuple] = set()

        def _add(events: list[dict]) -> None:
            for ev in events:
                if not isinstance(ev, dict):
                    continue
                key = (
                    ev.get("call_id"),
                    ev.get("state"),
                    ev.get("sip_code"),
                    ev.get("sip_method"),
                    ev.get("timestamp"),
                )
                if key in seen:
                    continue
                seen.add(key)
                all_signal_events.append(ev)

        for sr in step_results:
            data = sr.get("data", {})
            if not isinstance(data, dict):
                continue
            # 优先使用真实 SIP 信令事件（来自 pjsua2 回调）。
            # 步骤结果里的 signal_events 不带 UA 归属，必须补上，否则会被
            # 当成用例被叫的信令（前转场景把 C 腿事件误算成 B）。
            events = data.get("signal_events", [])
            if events:
                ua_hint = str(
                    data.get("ua_id") or data.get("from_ua")
                    or data.get("extension") or ""
                )
                for ev in events:
                    if isinstance(ev, dict) and ua_hint:
                        ev.setdefault("ua_id", ua_hint)
                _add(events)
            traces = data.get("traces") or data.get("sip_traces") or []
            if traces:
                verify_context.setdefault("signaling_traces", []).extend(traces)
            raw = data.get("raw_traces") or ""
            if raw:
                verify_context["raw_traces"] = raw

        # 回读当事 UA 事件：补齐另一侧（被叫 200/ACK）与释放事件。
        # 负向场景（忙音/超时不应答）无显式 hangup 时，也靠这里等待释放。
        collection_errors: list[str] = []
        if wants_sip:
            _add(await self.collect_signal_events_from_uas(
                test_case, context, step_results, errors=collection_errors,
            ))

        if all_signal_events and "signaling_traces" not in verify_context:
            converted = self.convert_signal_events_to_traces(all_signal_events, test_case)
            if converted:
                verify_context["signaling_traces"] = converted
        if collection_errors and not (
            verify_context.get("signaling_traces") or verify_context.get("raw_traces")
        ):
            existing = str(verify_context.get("signaling_collection_error") or "")
            verify_context["signaling_collection_error"] = "; ".join(filter(None, [
                existing, *collection_errors,
            ]))

    @staticmethod
    def _apply_expected_values(context, verify_context: dict, device_config: Optional[dict] = None) -> None:
        """传递异常分支的期望值（device_config 为 None 时不再抛 AttributeError）。

        ``device_config``：用例级设备配置优先（多设备对呼时 expected_* 写在
        用例级配置上，不能读共享 context）。
        """
        device_config = device_config if device_config is not None else context.device_config
        device_config = device_config or {}
        if device_config.get("expected_status"):
            verify_context["expected_status"] = device_config["expected_status"]
        if device_config.get("expected_end_reason"):
            verify_context["expected_end_reason"] = device_config["expected_end_reason"]
        if device_config.get("last_call_id"):
            verify_context["last_call_id"] = device_config["last_call_id"]
        # 执行期在通话保持（wait 步骤）采样的 RTP 统计；验证阶段呼叫已释放，
        # 再向 UA 回读只能得到全零，因此必须由执行期透传。
        if device_config.get("rtp_stats"):
            verify_context["rtp_stats"] = device_config["rtp_stats"]
        for key in (
            "rtp_collection_error", "phone_status_list", "ua_signal_events",
            "phone_status_collection_error",
        ):
            if key in device_config:
                verify_context[key] = device_config[key]

    @staticmethod
    def _summarize(results) -> dict:
        statuses = []
        neutral = []
        for result in results:
            result_status = getattr(result, "status", None)
            if result_status not in ("passed", "failed", "skipped", "inconclusive"):
                result_status = "passed" if result.passed else "failed"
            statuses.append(result_status)
            details = getattr(result, "details", None)
            neutral.append(
                result_status in ("skipped", "inconclusive")
                and isinstance(details, dict)
                and details.get("reason") == "not_applicable"
            )

        # not_applicable 表示该验证方式本用例不适用，不是“期望证据缺失”。
        # 它应为 neutral：不判失败，也不能单独冒充正向验证通过。
        effective_statuses = [
            "passed" if is_neutral else status
            for status, is_neutral in zip(statuses, neutral, strict=True)
        ]
        all_passed = bool(statuses) and all(status == "passed" for status in effective_statuses)
        all_neutral = bool(statuses) and all(neutral)
        if any(status == "failed" for status in statuses):
            status = "failed"
        elif all_passed:
            status = "skipped" if all_neutral else "passed"
        else:
            # 普通 skipped/inconclusive 仍不是通过证据；不能汇总成 passed。
            status = "skipped"
        messages = [f"{r.verifier}: {r.message}" for r in results]
        if all_passed and not all_neutral:
            message = "验证通过"
        elif all_neutral:
            message = (
                "无适用验证动作，未执行验证: "
                + ", ".join(str(r.verifier) for r in results)
            )
        else:
            message = "; ".join(messages) if messages else "无验证结果"
        # 每条明细补齐 verifier/status/message，供 result_evidence 追溯；
        # 原有 details 键（含 not_applicable 的 reason）保持不变。
        return {
            "passed": all_passed,
            "status": status,
            "message": message,
            "details": VerificationRunner._result_details(results),
        }

    async def collect_signal_events_from_uas(
        self,
        test_case: "TestCase",
        context: "TestContext",
        step_results: list[dict] | None = None,
        *,
        errors: list[str] | None = None,
    ) -> list[dict]:
        """向 SipManager 回读涉及主被叫 UA 已采集的 SIP 信令事件。

        用于无显式 hangup 步骤的负向场景（忙音/超时不应答）：呼叫过程中
        信令事件已记录在 SipManager，但未被步骤结果带回，导致验证器报
        "未找到 SIP 信令数据"。

        UA ID 收集范围：
        1. test_case.caller_number / callee_number（基础主被叫）
        2. step_results 中各步骤 params 的 UA 相关字段
           （extension/from_ua/ua_id/callee/caller/target），
           覆盖三方呼叫场景（如 "第三方C(631000)呼叫A(634997)"）
           中 callee_number 未包含的第三方主叫号码。
        """
        plugin = self.registry.get("SipTerminal")
        if not plugin or not getattr(plugin, "_client", None):
            logger.info("[DBG] _collect: no plugin/client, return []")
            if errors is not None:
                errors.append("SipTerminal/SipManager 不可用")
            return []

        ua_ids = list(self._ua_ids_for_case(test_case, step_results))

        async def _collect_for_ua(ua_id: str):
            try:
                # FUNC-026 修复：负向场景无显式 hangup 步骤，呼叫释放（BYE/释放）
                # 可能在验证器读取后才完成，导致丢失 disconnected/BYE 事件。
                # 这里先等待 UA 的呼叫真正进入断开态（call_id 清零），再回读事件。
                await self.wait_ua_call_ended(plugin, ua_id)
                result = await plugin.execute("get_signal_events", ua_id=ua_id)
                events = (result or {}).get("signal_events", [])
                return ua_id, events, None
            except Exception as e:
                return ua_id, [], e

        # 逐 UA 并发等待/回读；输出与报错仍按 ua_ids 原顺序合并，语义与串行一致。
        outcomes = await asyncio.gather(
            *(_collect_for_ua(ua_id) for ua_id in ua_ids)
        )
        collected: list[dict] = []
        for ua_id, events, error in outcomes:
            if error is not None:
                logger.debug(f"回读 UA {ua_id} 信令事件失败（忽略）: {error}")
                if errors is not None:
                    errors.append(f"{ua_id}: {error}")
            elif events:
                logger.info(
                    f"从 UA {ua_id} 回读到 {len(events)} 条信令事件: "
                    f"{[(e.get('state'), e.get('sip_code')) for e in events]}"
                )
                collected.extend(events)
        return collected

    @staticmethod
    async def wait_ua_call_ended(plugin, ua_id: str, timeout: float = 15.0) -> None:
        """轮询 UA 信令事件，等待出现断开（disconnected）事件。

        负向场景无显式 hangup 步骤，呼叫释放（BYE/释放）由对端 IPPBX 触发，
        时机不确定。直接轮询已采集的信令事件，直到出现 disconnected 态（或
        tsx BYE）即认为释放完成，再回读完整序列。避免依赖 call_id 状态在并发
        呼叫下被覆盖导致的误判。
        """
        interval = 0.3
        waited = 0.0
        while waited < timeout:
            await asyncio.sleep(interval)
            waited += interval
            try:
                result = await plugin.execute("get_signal_events", ua_id=ua_id)
                events = (result or {}).get("signal_events", []) or []
            except Exception as e:
                logger.debug(f"_wait_ua_call_ended {ua_id} 异常: {e}")
                return
            for ev in events:
                state = ev.get("state", "")
                method = (ev.get("sip_method") or "").upper()
                if state == "disconnected" or method == "BYE":
                    logger.info(f"UA {ua_id} 检测到呼叫释放事件（耗时 {waited:.1f}s），开始回读信令")
                    return
        logger.warning(f"UA {ua_id} 等待呼叫释放事件超时（{timeout}s），仍回读当前已采集事件")

    @staticmethod
    def convert_signal_events_to_traces(events: list[dict], test_case) -> list[dict]:
        """将各 UA 的信号事件转换为 SipSignalVerifier 兼容的 traces。

        关键：每个事件必须按**它自己的 UA** 还原 from/to，不能用用例的
        caller/callee 顶替。否则前转/多方场景里第三方（如 C=489994）收到的
        INVITE 会被写成 B=489995，断言永远匹配不到。

        状态映射:
          calling     -> INVITE（本 UA 主动呼出）
          early       -> 180/183
          connecting  -> 200
          confirmed   -> ACK
          disconnected-> BYE 或 4xx/5xx
        """
        if not events:
            return []

        caller = str(test_case.caller_number or "")
        callee = str(test_case.callee_number or "")
        traces: list[dict] = []

        def _peer_of(ua_id: str) -> str:
            """事件的远端：主叫 UA 呼被叫，其余 UA（被叫/前转目标）对端是主叫。"""
            if ua_id and ua_id != caller:
                return caller
            return callee

        def _trace(method, frm, to, direction: str) -> None:
            traces.append({
                "method": method, "from": frm, "to": to, "direction": direction,
            })

        for ev in events:
            state = str(ev.get("state") or "")
            code = ev.get("sip_code")
            ua_id = str(ev.get("ua_id") or "")
            peer = _peer_of(ua_id)
            # 每个事件按它自己的 UA 还原 from/to，不能用用例主被叫顶替。
            outgoing = "outgoing" if ua_id == caller else "incoming"
            # 事务级事件（来自 onCallTsxState）：直接按 method/code 记录
            if state == "tsx":
                method = (ev.get("sip_method") or "").upper()
                is_uac = str(ev.get("role") or "").upper() == "UAC"
                if method:
                    _trace(method, ua_id if is_uac else peer,
                           peer if is_uac else ua_id,
                           "outgoing" if is_uac else "incoming")
                if code and 100 <= code < 700:
                    _trace(str(code), peer, ua_id, "incoming")
                continue

            if state == "calling":
                _trace("INVITE", ua_id or caller, peer, "outgoing")
            elif state == "incoming":
                _trace("INVITE", peer, ua_id or callee, "incoming")
            elif state == "early":
                _trace(str(code) if code else "180", ua_id, peer, "incoming")
            elif state == "connecting":
                _trace(str(code) if code else "200", ua_id, peer, outgoing)
            elif state == "confirmed":
                _trace(str(code) if code else "200", ua_id or caller, peer,
                       "incoming" if ua_id and ua_id != caller else "outgoing")
                _trace("ACK", ua_id or caller, peer,
                       "outgoing" if not ua_id or ua_id == caller else "incoming")
            elif state == "disconnected":
                try:
                    numeric_code = int(code) if code is not None else 0
                except (TypeError, ValueError):
                    numeric_code = 0
                if 300 <= numeric_code < 700:
                    _trace(str(code), ua_id, peer, "incoming")
                _trace("BYE", ua_id, peer, outgoing)

        return traces
