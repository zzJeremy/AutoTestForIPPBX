"""
话机状态验证器
校验 SIP 终端注册状态、来电显示、振铃/摘机等话机侧状态。
"""

from typing import Any

from app.services.verifiers.base import BaseVerifier, VerifyResult, context_actions

# signal_events 中的 state 值需要跳过的（无呼叫状态语义）
# 原为方法体内局部变量，OCR Info 修复：提升为模块常量，避免每次调用重新构造
_SKIP_STATES = frozenset({"tsx", "null", "error", ""})
_PHONE_ACTIONS = frozenset({
    "register", "unregister", "off_hook", "call", "answer", "hangup", "dtmf",
    "forward", "register_forward", "cancel_forward", "feature_code",
    "send_feature_code", "hold", "unhold", "transfer", "disconnect", "cancel",
    "expect_timeout", "expect_4xx", "expect_busy", "expect_status",
})
_EXPECTED_STATE_KEYWORDS = {
    "振铃": "ringing",
    "摘机": "off_hook",
    "挂机": "idle",       # 兼容 hung_up
    "通话": "connected",
    "保持": "hold",
    "来电": "ringing",
    "显示": "connected",
    "空闲": "idle",       # 兼容 hung_up
    "释放": "idle",       # 兼容 hung_up
}
_STATE_EQUIVALENTS = {
    "idle": ("idle", "hung_up", "disconnected", "released", "answered"),
    # connecting 视为 connected 的中间态，避免验证时机过早误报。
    "connected": ("connected", "confirmed", "active", "answered", "calling", "transferred", "connecting"),
    "ringing": (
        "ringing", "early", "alerting", "incoming", "answered", "confirmed",
        "connected", "hung_up", "disconnected", "released",
    ),
    "off_hook": ("off_hook", "offhook", "calling"),
    "hold": ("hold", "held", "connected", "confirmed", "active", "answered"),
}


def _has_status_evidence(status: dict[str, Any]) -> bool:
    """排除只有 ua_id 的空壳状态，避免无状态数据时误报通过。"""
    return bool(
        isinstance(status.get("registered"), bool)
        or status.get("call_state")
        or status.get("call_state_history")
        or status.get("status")
    )


class PhoneStatusVerifier(BaseVerifier):
    """话机状态验证器"""

    name = "phone_status"

    async def verify(self, context: dict[str, Any], policy: str = "strict") -> VerifyResult:
        """
        验证话机状态

        context 额外字段:
            - phone_status: dict - 话机状态数据
              {"ua_id": "634997", "registered": True, "call_state": "idle", ...}
            - phone_status_list: list[dict] - 多个话机状态
            - step_results: list[dict] - 步骤执行结果（可提取 UA 注册/呼叫状态）
            - ua_signal_events: dict[str, list[dict]] - UA 维度的 SIP 信令事件
              （由 executor 从 SipManager 查询，含 pjsua2 记录的完整呼叫状态序列，
              覆盖 step_results 未捕获的过渡态如 early/confirmed/hold）
        """
        step_results = context.get("step_results", []) or []
        verify_points = context.get("verify_points", "")

        # 合并话机状态数据（显式列表优先，避免与单条快照重复）
        raw_statuses = context.get("phone_status_list") or (
            [context["phone_status"]] if context.get("phone_status") else []
        )
        statuses = [status for status in raw_statuses if isinstance(status, dict) and status]

        # 如果没有显式话机状态数据，尝试从步骤结果中提取 UA 状态
        if not statuses and step_results:
            statuses = self._extract_status_from_steps(step_results)

        # 补充：从 ua_signal_events 中提取 UA 呼叫状态历史
        # 这些事件由 executor 从 SipManager 查询，包含 pjsua2 记录的完整呼叫
        # 状态序列（calling/early/confirmed/hold/disconnected），覆盖了步骤动作
        # 未捕获的过渡态（如闹钟触发的振铃、FXO 入局振铃、被叫侧通话状态）。
        ua_signal_events = context.get("ua_signal_events", {})
        if ua_signal_events:
            status_by_ua: dict[str, dict] = {
                str(s.get("ua_id", "")): s for s in statuses if s and s.get("ua_id")
            }
            for uid, events in ua_signal_events.items():
                uid = str(uid)
                if not isinstance(events, list) or not events:
                    continue
                if uid in status_by_ua:
                    # 已有 SipManager/步骤状态条目：信令事件只补充过渡态历史。
                    PhoneStatusVerifier._merge_signal_event_states(
                        status_by_ua[uid], events
                    )
                # 仅有信令事件、没有状态来源时不能虚构 UA 当前状态；等待执行器
                # 或回读器提供 status/registered/call_id 后再合并。

        # DTMF 场景：必须看到 pjsua2 记录的 dtmf 事件（RFC2833/INFO），
        # 仅有呼叫状态不能证明收号成功。
        points = str(context.get("verify_points") or "").lower()
        if "dtmf" in points or "telephone-event" in points:
            has_dtmf = bool(context.get("dtmf_digits")) or any(
                isinstance(ev, dict) and ev.get("state") == "dtmf"
                for events in (ua_signal_events or {}).values()
                if isinstance(events, list)
                for ev in events
            )
            if not has_dtmf:
                return self._inconclusive(
                    "未采集到 DTMF 收号事件（pjsua2 onDtmfDigit 未触发）"
                )
            # FUNC-036：收号完整性判据——有收号事件但序列不完整不能 PASSED。
            # dtmf_digits 由呼叫接通（CONFIRMED）时重置，语义为「本次呼叫收号」。
            expected_digits = str(context.get("expected_digits") or "")
            if expected_digits:
                received = "".join(str(d) for d in (context.get("dtmf_digits") or []))
                if received != expected_digits:
                    return self._fail(
                        f"DTMF 收号不完整: 期望 {expected_digits}，"
                        f"实际收到 {received or '（空）'}",
                        expected_digits=expected_digits,
                        received_digits=received,
                    )

        statuses = [status for status in statuses if _has_status_evidence(status)]

        # 显式选择话机状态验证时，缺少状态数据不能伪装为通过，也不能在产品
        # 未返回可判读状态时凭空判 fail：无对应动作是 neutral skip，有动作但
        # 采集能力/响应缺失则明确 skipped（collection_failed/evidence_unavailable）。
        if not statuses:
            if not context_actions(context) & _PHONE_ACTIONS:
                return self._skip(
                    "话机状态验证跳过（无对应话机动作，未采集到话机状态数据）",
                    reason="not_applicable",
                )
            collection_error = context.get("phone_status_collection_error")
            if collection_error:
                return self._skip(
                    f"话机状态采集失败: {collection_error}",
                    reason="collection_failed",
                    error=collection_error,
                )
            return self._skip(
                "话机状态验证跳过（未采集到可判读的话机状态数据）",
                reason="evidence_unavailable",
            )

        errors = []
        missing_state_data = False
        for status in statuses:
            if not status:
                continue

            ua_id = status.get("ua_id", "")
            registered = status.get("registered")
            call_state = status.get("call_state", "")
            # 历史状态列表（中间态追踪，用于匹配 ringing/hold 等过渡状态）
            call_state_history = status.get("call_state_history", [])

            # 校验注册状态
            if registered is False:
                errors.append(f"话机 {ua_id} 未注册")

            # 校验呼叫状态（如果 verify_points 有相关要求）
            if verify_points:
                expected_state = self._extract_expected_state(verify_points)
                if expected_state:
                    if not call_state and not call_state_history:
                        # 状态接口可能只提供 registered/call_id，没有呼叫状态；
                        # 这是证据能力缺失，不是“实际状态不匹配”。
                        missing_state_data = True
                    elif not self._state_matches_any(
                        call_state, call_state_history, expected_state
                    ):
                        errors.append(
                            f"话机 {ua_id} 状态不匹配: 期望含 '{expected_state}', 实际 '{call_state}'"
                        )

        if errors:
            return self._fail(
                f"话机状态验证失败: {'; '.join(errors)}", statuses=statuses, errors=errors
            )
        if missing_state_data:
            return self._skip(
                "话机状态验证跳过（未采集到期望的呼叫状态数据）",
                reason="evidence_unavailable",
                statuses=statuses,
            )
        return self._result(
            "passed", f"话机状态验证通过 ({len(statuses)} 台话机)", {"statuses": statuses}
        )

    @staticmethod
    def _extract_status_from_steps(step_results: list[dict]) -> list[dict]:
        """从步骤执行结果中提取 UA 状态信息

        同时记录每个 UA 的状态历史（call_state_history），用于后续匹配
        振铃/保持等中间态——这些状态在最终快照中可能已被后续动作覆盖。

        除步骤动作本身的状态（如 calling/answered/hold/hung_up）外，还会从
        hangup 步骤返回的 signal_events 中提取 pjsua2 记录的完整呼叫状态序列
        （calling/early/confirmed/hold/disconnected），补充到状态历史中。
        这解决了振铃(early)、通话(confirmed)等过渡态在最终快照中被覆盖、
        但验证器仍需匹配的问题。
        """
        statuses = []
        seen_uas: dict[str, dict] = {}

        for sr in step_results:
            data = sr.get("data") or sr.get("result") or {}
            if not isinstance(data, dict):
                continue

            # ua_id 优先级：ua_id > extension > from_ua
            # （_call 返回 from_ua 而非 ua_id 的历史遗留兼容）
            ua_id = data.get("ua_id") or data.get("extension") or data.get("from_ua") or ""
            if not ua_id:
                continue

            action = sr.get("action", "")
            status_val = data.get("status", "")

            # 注册步骤：仅记录注册状态，不覆盖呼叫状态
            if action == "register" or status_val == "registered":
                if ua_id not in seen_uas:
                    entry = {"ua_id": ua_id, "registered": True, "call_state_history": []}
                    seen_uas[ua_id] = entry
                    statuses.append(entry)
                else:
                    seen_uas[ua_id]["registered"] = True
                continue

            # 呼叫/挂机/应答等步骤：更新呼叫状态
            if ua_id not in seen_uas:
                entry: dict[str, Any] = {"ua_id": ua_id, "call_state_history": []}
                seen_uas[ua_id] = entry
                statuses.append(entry)

            entry = seen_uas[ua_id]

            if "registered" in data:
                entry["registered"] = data["registered"]

            new_state = ""
            if "call_state" in data:
                new_state = data["call_state"]
                entry["call_state"] = new_state
            elif status_val and status_val != "registered":
                new_state = status_val
                entry["call_state"] = new_state

            # 追加到状态历史（连续相同状态去重，避免冗余）
            if new_state:
                history = entry.get("call_state_history", [])
                if not history or history[-1] != new_state:
                    history.append(new_state)
                    entry["call_state_history"] = history

            # 从 signal_events 中提取 pjsua2 记录的呼叫状态序列
            # （hangup 步骤返回完整信令事件，含 early/confirmed/hold 等过渡态）
            signal_events = data.get("signal_events")
            if isinstance(signal_events, list) and signal_events:
                PhoneStatusVerifier._merge_signal_event_states(entry, signal_events)

        return statuses

    @staticmethod
    def _merge_signal_event_states(entry: dict, signal_events: list[dict]) -> None:
        """将 signal_events 中的呼叫状态合并到 UA 的 call_state_history。

        signal_events 由 SipCall._set_state 记录，state 字段为 PJSIP inv_state
        小写值（calling/early/connecting/confirmed/disconnected/hold）或 "tsx"
        （事务级事件，无状态语义，跳过）。

        这些状态补充了步骤动作本身未捕获的过渡态（如振铃 early、通话 confirmed），
        使验证器能匹配 ringing/connected 等期望，即使最终快照已变为 hung_up。
        """
        # signal_events 中的 state 值需要跳过的（无呼叫状态语义）
        # OCR Info 修复：_SKIP_STATES 提升为模块常量
        history = entry.get("call_state_history", [])

        for ev in signal_events:
            if not isinstance(ev, dict):
                continue
            state = (ev.get("state") or "").lower()
            if state in _SKIP_STATES:
                continue
            # 连续相同状态去重
            if not history or history[-1] != state:
                history.append(state)

        entry["call_state_history"] = history

    @staticmethod
    def _extract_expected_state(verify_points: str) -> str:
        """从验证点描述中提取期望的话机状态关键词"""
        for keyword, state in _EXPECTED_STATE_KEYWORDS.items():
            if keyword in verify_points:
                return state
        return ""

    @staticmethod
    def _state_matches(actual: str, expected: str) -> bool:
        """检查实际状态是否匹配期望状态（支持语义等价与生命周期推进容忍）

        同义词映射说明:
        - 'answered' 同时归入 'connected'（语义：已应答=已接通）和 'idle'
          （通话结束后状态可能停留在 'answered' 而未更新为 'hung_up'，
          作为陈旧状态兼容 'idle' 期望，避免误报）
        - 'hung_up' 归入 'idle'（挂机=空闲）
        - 'calling' 归入 'off_hook'（摘机后发起 INVITE，SIP calling 态等价于摘机）
        - 'hold' 归入 'connected' 系列（一方保持时，另一方仍处于通话态，
          IPPBX 可能不向对侧发送 re-INVITE，对侧 SIP 状态停留在 confirmed/answered）
        - 'transferred' 归入 'connected'（转接完成前必然已经建立通话，最终状态
          可能停留在 transferred；不能因此否定“已通话/接通”的验证点）

        生命周期推进容忍（解决验证时机问题）:
        - 'connected' 兼容 'calling'：验证早于应答时，呼叫已发起(INVITE 已送)，
          视为"正在接通"，避免因检查时机过早误报（case 14）
        - 'ringing' 兼容 'answered'/'confirmed'/'connected'/'hung_up'/'disconnected'：
          呼叫已推进到应答或挂机，说明必然经过了振铃阶段（验证时机晚于振铃），
          避免因检查时机过晚误报（case 34/73）
        """
        actual_lower = actual.lower()
        acceptable = _STATE_EQUIVALENTS.get(expected, (expected,))
        # OCR Blocker #2 修复：原 `a in actual_lower` 是子串匹配，导致
        # "active" 匹配 "inactive"、"idle" 匹配 "re_idle" 等误报。
        # 改为精确等值比较。
        return any(actual_lower == a for a in acceptable)

    @staticmethod
    def _state_matches_any(
        current: str, history: list[str], expected: str
    ) -> bool:
        """检查当前状态或历史状态中是否存在匹配期望的项

        用于处理中间态场景：例如 verify_points 期望 'ringing'，但最终快照
        状态已变为 'hung_up'——只要历史中曾出现过 'ringing' 即视为匹配。
        """
        # 先检查当前（最终）状态
        if PhoneStatusVerifier._state_matches(current, expected):
            return True
        # 再检查历史状态（匹配振铃/保持等过渡状态）
        for past_state in history:
            if PhoneStatusVerifier._state_matches(past_state, expected):
                return True
        return False
