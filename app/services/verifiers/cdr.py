"""
CDR 话单验证器
查询 IPPBX CDR 接口，校验主被叫/时长/EndReason
"""

import logging
import re
from typing import Any

from app.services.verifiers.base import (
    BaseVerifier,
    VerifyResult,
    context_actions,
    has_call_evidence,
    iter_step_events,
    phone_statuses,
)

logger = logging.getLogger(__name__)

_CALL_COMPLETION_STATES = frozenset({"disconnected", "hung_up", "released"})

# 未指定 expected_end_reason 时，这些释放原因属于未接通场景的合理结果。
_TOLERATED_END_REASONS = frozenset({
    "TIMEOUT", "CANCELLED", "FAILED", "NO_ANSWER", "NOT_FOUND", "404",
    "UNALLOCATED_NUMBER", "BUSY", "486", "USER_BUSY",
})
# 即使 Duration>0 也容忍（振铃时长计费但呼叫未接通）。
_DURATION_TOLERATED_REASONS = frozenset({"TIMEOUT", "NO_ANSWER"})
_FAILURE_KEYWORDS = ("未接通", "临时故障", "故障", "失败", "异常")
_COUNT_RE = re.compile(r"CDR[^\d]{0,6}(\d+)\s*条")

_ACCEPTABLE_END_REASONS = {
    "TIMEOUT": ["TIMEOUT", "NO_ANSWER", "408", "487", "CANCELLED"],
    "NO_ANSWER": ["TIMEOUT", "NO_ANSWER", "408", "487", "CANCELLED"],
    # CANCELLED 纳入 NOT_FOUND/404：两者同属“呼叫未接通”语义。
    "NOT_FOUND": ["NOT_FOUND", "404", "UNALLOCATED_NUMBER", "TIMEOUT", "FAILED", "488", "CANCELLED", "487"],
    "404": ["NOT_FOUND", "404", "UNALLOCATED_NUMBER", "TIMEOUT", "FAILED", "488", "CANCELLED", "487"],
    "BUSY": ["BUSY", "486", "USER_BUSY", "TIMEOUT", "FAILED", "488"],
    "486": ["BUSY", "486", "USER_BUSY", "TIMEOUT", "FAILED", "488"],
    "488": ["488", "FAILED"],
    "480": ["480", "TIMEOUT", "FAILED"],
}


def _call_completion_proven(context: dict) -> bool:
    if "call_completion_proven" in context:
        return bool(context["call_completion_proven"])
    if context_actions(context) & {"hangup", "disconnect"}:
        return True
    if any(
        str(event.get("state") or "").lower() in _CALL_COMPLETION_STATES
        or str(event.get("sip_method") or "").upper() == "BYE"
        for event in iter_step_events(context)
    ):
        return True
    return any(
        str(status.get("call_state") or "").lower() in _CALL_COMPLETION_STATES
        for status in phone_statuses(context)
    )


class CdrVerifier(BaseVerifier):
    """CDR 话单验证器"""

    name = "cdr"

    async def verify(self, context: dict[str, Any], policy: str = "strict") -> VerifyResult:
        """
        验证 CDR 话单

        context 额外字段:
            - cdr_data: dict - CDR 记录数据
              {"caller": "633001", "callee": "633002", "duration": 10, "end_reason": "NORMAL", ...}
            - 或 cdr_list: list[dict] - 多条 CDR 记录

        policy: "strict" - 零时长且无 end_reason 判定为失败
                "lenient" - 零时长且无 end_reason 跳过（兼容旧行为）
        """
        policy = policy or "strict"
        cdr_data = context.get("cdr_data")
        cdr_list = context.get("cdr_list", [])
        caller = str(context.get("caller_number", "") or "").strip()
        callee = str(context.get("callee_number", "") or "").strip()

        collection_error = context.get("cdr_collection_error")
        if collection_error:
            return self._skip(
                f"CDR 采集失败: {collection_error}",
                reason="collection_failed",
                error=collection_error,
            )

        # 合并 CDR 数据
        records = cdr_list if cdr_list else ([cdr_data] if cdr_data else [])
        records = [record for record in records if isinstance(record, dict) and record]

        if not records:
            if not has_call_evidence(context):
                return self._skip(
                    "CDR 验证跳过（无真实呼叫证据，未采集到 CDR 话单数据）",
                    reason="not_applicable",
                )
            if not _call_completion_proven(context):
                return self._skip(
                    "CDR 验证跳过（呼叫完成证据不足，话单可能尚未落库）",
                    reason="evidence_unavailable",
                )
            if policy == "lenient":
                return self._skip("CDR 验证跳过（未采集到 CDR 话单数据）")
            return self._fail("未找到 CDR 话单数据")

        # 校验主被叫
        errors = []
        # OCR Should-Fix #3 修复：跟踪是否有任何记录真正匹配了 expected_end_reason
        # 否则所有记录都被跳过（多分支成功通话）时 errors=[] 误报 passed=True
        validated_against_negative = False
        # lenient 模式下因「零时长且无 end_reason」被跳过的记录数，
        # 若所有记录均被跳过则整体返回 skipped（不计入通过）。
        lenient_skipped = 0
        missing_expected_end_reason = 0
        non_empty_records = 0
        # 异常分支允许 duration 为 0；该判据对整个调用不变。
        expected_end_reason = context.get("expected_end_reason", "")
        for record in records:
            if not record:
                continue
            non_empty_records += 1

            cdr_caller = str(
                record.get("caller") or record.get("calling_number") or record.get("from", "") or ""
            ).strip()
            cdr_callee = str(
                record.get("callee") or record.get("called_number") or record.get("to", "") or ""
            ).strip()

            if caller and cdr_caller != caller:
                errors.append(f"主叫不匹配: 期望 {caller}, 实际 {cdr_caller}")

            if callee and cdr_callee != callee:
                errors.append(f"被叫不匹配: 期望 {callee}, 实际 {cdr_callee}")

            duration = record.get("duration") or record.get("bill_duration") or 0
            end_reason = record.get("end_reason") or record.get("hangup_cause") or ""
            end_detail = record.get("end_detail") or record.get("EndDetail") or ""
            # 未指定 expected_end_reason 时，Duration=0 且 end_reason 缺失视为异常。
            # 验证策略：strict 下 Duration=0 且 end_reason 缺失判失败；
            # lenient 下跳过该条记录（status=skipped）。
            if duration <= 0 and not expected_end_reason:
                if not end_reason:
                    if policy == "strict":
                        errors.append(f"通话时长异常: {duration}s (end_reason 缺失)")
                    else:
                        # lenient 模式：跳过该条记录，不计入通过
                        lenient_skipped += 1
                        continue
                # strict 模式下，Duration=0 且 end_reason 为 NORMAL/NORMAL_CLEARING
                # 也视为异常（正常通话应有正时长，零时长表示通话未真正建立）。
                elif policy == "strict":
                    if end_reason.upper() in ("NORMAL", "NORMAL_CLEARING"):
                        errors.append(
                            f"通话时长异常: {duration}s (end_reason={end_reason}，"
                            f"正常通话应有正时长)"
                        )
            if expected_end_reason:
                # 异常分支：检查 end_reason 是否匹配期望
                acceptable = self._get_acceptable_end_reasons(expected_end_reason)
                if not end_reason:
                    # 记录存在但缺少判据时不能把“未验证”当成负向期望已满足。
                    missing_expected_end_reason += 1
                    continue
                if end_reason.upper() not in acceptable:
                    # 多分支场景（转接/前转）中，CDR 查询可能返回成功通话分支
                    # （NORMAL_CLEARING + Duration>0），这些是正常接通记录，
                    # 不应按负向期望判定为不匹配，跳过该条记录。
                    if end_reason.upper() in ("NORMAL", "NORMAL_CLEARING") and duration > 0:
                        logger.info(
                            f"跳过成功通话分支: end_reason={end_reason}, "
                            f"duration={duration}s (期望 {expected_end_reason})"
                        )
                        continue
                    # 特殊容忍：CDR 为 NORMAL_CLEARING 且 duration=0
                    # IPPBX 对拦截/未接通/转接等负向场景常以 Q.850 code 16（正常清除）
                    # 释放呼叫，配合 Duration=0 表示呼叫未真正建立有效通话，与任何负向
                    # 期望（NOT_FOUND/BUSY/TIMEOUT 等）一致，降级为容忍。
                    if (end_reason.upper() in ("NORMAL", "NORMAL_CLEARING")
                            and duration <= 0):
                        logger.info(
                            f"结束原因降级容忍: 期望 {expected_end_reason}, "
                            f"实际 {end_reason} (duration={duration}s, "
                            f"等价于未接通场景)"
                        )
                        validated_against_negative = True
                    else:
                        errors.append(f"结束原因不匹配: 期望 {expected_end_reason}, 实际 {end_reason}")
                        validated_against_negative = True
                else:
                    # 记录确实匹配了期望的负向 end_reason
                    validated_against_negative = True
            elif end_reason and end_reason.upper() not in ("NORMAL", "NORMAL_CLEARING", "200"):
                # 未指定 expected_end_reason 时，Duration=0 的记录通常为
                # 转接/取消/未接通的呼叫分支（如盲转时 A-B 分支被正常释放），
                # 这些非 NORMAL_CLEARING 的 end_reason 属于预期行为，不视为异常。
                # NOT_FOUND(404)/BUSY(486) 同为未接通场景的合理释放原因
                # （如 SIP 中继呼叫不存在的号码），与 TIMEOUT/CANCELLED/FAILED/
                # NO_ANSWER 一并容忍；仅 Duration>0 的异常 end_reason 才报错。
                #
                # 特例：TIMEOUT/NO_ANSWER 即使 Duration>0 也应容忍——呼叫振铃
                # 超时场景下，IPPBX 可能记录少量 Duration（振铃时长计费），
                # 但呼叫实际未接通，TIMEOUT 仍是预期的结束原因，不应报错。
                is_tolerated = end_reason.upper() in _TOLERATED_END_REASONS
                is_duration_tolerated = end_reason.upper() in _DURATION_TOLERATED_REASONS
                if not is_tolerated or (duration > 0 and not is_duration_tolerated):
                    errors.append(f"结束原因异常: {end_reason}")
            elif not end_reason and end_detail:
                # EndReason 为空但 EndDetail 包含故障信息（如"未接通-FS 临时故障"）
                if any(kw in end_detail for kw in _FAILURE_KEYWORDS):
                    errors.append(f"EndDetail 包含故障信息: {end_detail}")

        if errors:
            return self._fail(
                f"CDR 验证失败: {'; '.join(errors)}", records=records, errors=errors
            )

        if missing_expected_end_reason:
            return self._skip(
                "CDR 验证跳过（负向期望所需 end_reason 缺失）",
                reason="evidence_unavailable",
                records=records,
                missing_end_reason_records=missing_expected_end_reason,
            )

        # 负向期望场景下，若所有记录都被跳过（均为 NORMAL_CLEARING + Duration>0
        # 的成功通话分支），说明期望的失败场景未在 CDR 中体现，应判失败。
        if expected_end_reason and not validated_against_negative:
            return self._fail(
                f"CDR 验证失败: 期望负向结束原因 {expected_end_reason}，"
                f"但 {len(records)} 条记录均为成功通话分支（NORMAL_CLEARING + Duration>0），"
                f"未找到匹配期望的失败记录",
                records=records,
                errors=["no_record_matched_negative_expectation"],
            )

        # lenient 模式下所有非空记录均被跳过（零时长且无 end_reason）→ skipped。
        if policy != "strict" and lenient_skipped > 0 and lenient_skipped >= non_empty_records:
            return self._skip(
                f"CDR 验证跳过（{lenient_skipped} 条记录时长为 0 且无 end_reason）",
                records=records,
                skipped_records=lenient_skipped,
            )

        # 期望条数（如“CDR 5条”“CDR生成5条记录”）：多轮呼叫用例不能只靠
        # “至少有一条话单”通过，否则重复次数未执行也会误判 PASS。
        count_match = _COUNT_RE.search(str(context.get("verify_points") or ""))
        if count_match:
            expected_count = int(count_match.group(1))
            if len(records) < expected_count:
                return self._fail(
                    f"CDR 验证失败: 期望至少 {expected_count} 条记录，实际 {len(records)} 条",
                    records=records,
                    expected_count=expected_count,
                )

        return self._result("passed", f"CDR 验证通过 ({len(records)} 条记录)", {"records": records})

    def _get_acceptable_end_reasons(self, expected: str) -> list[str]:
        """根据期望的结束原因类别返回可接受的 end_reason 值。

        EndReason 整数仅区分正常/未接通；对负向期望适度放宽，
        将 TIMEOUT/FAILED/CANCELLED 纳入 NOT_FOUND/BUSY 的可接受范围。
        """
        expected_upper = expected.upper()
        return _ACCEPTABLE_END_REASONS.get(expected_upper, [expected_upper])
