"""
告警验证器
查询 Web 告警 API，匹配告警级别与时间戳
"""

import logging
import re
from typing import Any

from app.services.verifiers.base import BaseVerifier, VerifyResult

logger = logging.getLogger(__name__)

# 只有实际执行了告警触发/查询动作，告警验证才适用。verify_points、expected_result
# 或步骤描述里出现“告警”不能替代动作证据。
ALARM_EVIDENCE_ACTIONS = frozenset({
    "inject_alarm", "trigger_alarm", "check_alarm", "check_alarm_list",
    "get_alarm", "get_alarms", "query_alarm", "query_alarms", "pbx_query_alarm",
    "check_link_status",
})
_ALARM_TYPES = ("LOS", "LOF", "RAI", "AIS", "CRC", "SLIP", "误码", "断电", "温度")
_ALARM_CMD_RE = re.compile(r"\balarms?\b", re.IGNORECASE)
_ALARM_TYPE_RE = re.compile(r'告警\s*["""]?([^\s]+)')


def is_alarm_evidence_step(step: dict[str, Any]) -> bool:
    """判断步骤结果是否代表实际告警触发/查询，不解析自然语言描述。"""
    if not isinstance(step, dict):
        return False
    action = str(step.get("action") or "").strip().lower()
    if action in ALARM_EVIDENCE_ACTIONS:
        return True
    params = step.get("params") or {}
    if action == "web_sub" and isinstance(params, dict):
        sub_action = str(params.get("sub_action") or params.get("action") or "")
        return sub_action in {"查询告警", "pbx_query_alarm"}
    if action in {"ssh", "execute"}:
        command = str(params.get("command") or "") if isinstance(params, dict) else ""
        return bool(_ALARM_CMD_RE.search(command))
    return False


class AlarmVerifier(BaseVerifier):
    """告警验证器"""

    name = "alarm"

    async def verify(self, context: dict[str, Any], policy: str = "strict") -> VerifyResult:
        """
        验证告警状态

        context 额外字段:
            - alarms: list[dict] - 告警列表
            - alarm_cleared: bool - 告警是否已清除
            - expected_alarm_type: str - 期望的告警类型
            - step_results: list[dict] - 步骤执行结果（由 executor 注入），
              会从中自动提取告警相关步骤的输出
            - verify_points: str - 验证点描述

        policy: "strict" - 预期类型不匹配判失败，无告警步骤返回 skipped
                "lenient" - 预期类型不匹配返回 inconclusive (宽松通过)，
                            无告警步骤返回 skipped
        """
        policy = policy or "strict"
        alarms = [
            alarm for alarm in (context.get("alarms") or [])
            if isinstance(alarm, dict)
        ]
        alarm_cleared = context.get("alarm_cleared")
        expected_type = context.get("expected_alarm_type", "")
        verify_points = context.get("verify_points", "")

        step_results = context.get("step_results") or []
        has_alarm_action = any(
            is_alarm_evidence_step(sr) and sr.get("status", "passed") == "passed"
            for sr in step_results if isinstance(sr, dict)
        )
        # 验证方式/验证点提到告警不构成适用性；必须有真实触发/查询动作，
        # 或调用方直接提供已采集的告警证据。
        if not alarms and alarm_cleared is None and not has_alarm_action:
            return self._skip("无实际告警触发/查询动作，跳过验证", reason="not_applicable")

        # 只有确认适用后，verify_points 才可用于提取期望类型。
        if not expected_type and verify_points:
            expected_type = self._extract_alarm_type(verify_points)

        collection_error = context.get("alarm_collection_error")
        if collection_error:
            return self._skip(
                f"告警采集失败: {collection_error}",
                reason="collection_failed",
                error=collection_error,
            )

        # 若未显式传入 alarms，则从真实告警步骤结果中提取数据。
        if not alarms and not alarm_cleared:
            alarms, _ = self._extract_alarm_from_step_results(context)
            alarms = [alarm for alarm in alarms if isinstance(alarm, dict)]
            if not alarms:
                if policy == "lenient":
                    return self._skip(
                        "告警验证跳过（未采集到告警数据）", reason="evidence_unavailable"
                    )
                logger.warning("Alarm action executed but no alarm data collected")
                return self._fail(
                    "告警步骤已执行，但未采集到告警数据 — 可能存在采集失败、"
                    "告警未生成或 IPPBX 故障，请检查告警采集链路"
                )

        # 如果是验证告警清除
        if alarm_cleared is True:
            active_alarms = [alarm for alarm in alarms if alarm.get("active", False)]
            if active_alarms:
                return self._fail(
                    f"告警未清除: {len(active_alarms)} 条活跃告警",
                    active_alarms=active_alarms,
                )
            return self._result("passed", "告警已清除", {"alarms": alarms})

        # 验证告警存在
        if expected_type:
            matching = [a for a in alarms if expected_type.upper() in a.get("type", "").upper()
                        or expected_type.upper() in a.get("message", "").upper()]
            if not matching:
                # strict 模式下告警类型不匹配判失败；lenient 模式下返回
                # inconclusive（宽松通过，但不计入 passed）
                message = (
                    f"告警验证{'失败' if policy == 'strict' else '宽松通过'}: 期望 {expected_type}, "
                    f"实际 {len(alarms)} 条告警，类型不匹配"
                )
                return self._result(
                    "failed" if policy == "strict" else "inconclusive",
                    message,
                    {"alarms": alarms, "expected_type": expected_type},
                )

            return self._result(
                "passed",
                f"找到 {len(matching)} 条 {expected_type} 告警",
                {"matching_alarms": matching},
            )

        # 通用检查：有告警即通过
        return self._result(
            "passed" if alarms else "failed",
            f"告警验证: {len(alarms)} 条告警",
            {"alarms": alarms},
        )

    def _extract_alarm_type(self, verify_points: str) -> str:
        """从验证点描述中提取告警类型"""
        upper = verify_points.upper()
        for alarm_type in _ALARM_TYPES:
            if alarm_type in upper:
                return alarm_type

        match = _ALARM_TYPE_RE.search(verify_points)
        if match:
            candidate = match.group(1).strip().strip("\"“”'").strip("。，；、（）()[]{}：: \t")
            # 只接受已知告警词或看起来像告警码的 ASCII token，避免把
            # “告警列表中的内容完整”这类验收描述误当成期望告警类型。
            if candidate in _ALARM_TYPES:
                return candidate
            if candidate and re.fullmatch(r"[A-Za-z0-9_/\-]{2,32}", candidate):
                return candidate
        return ""

    @staticmethod
    def _extract_alarm_from_step_results(context: dict[str, Any]) -> tuple[list[dict], bool]:
        """从 step_results 中提取告警相关数据。

        告警数据可能来源：
        1. 真实 check_alarm/get_alarms/check_alarm_list 等查询动作的返回
        2. 显式 SSH 告警查询命令的 stdout
        3. 调用方直接注入的 alarms 列表

        Returns:
            (alarms, has_alarm_step)
        """
        step_results = context.get("step_results") or []
        if not isinstance(step_results, list):
            return [], False

        alarms: list[dict] = []
        has_alarm_step = False

        for sr in step_results:
            if not isinstance(sr, dict):
                continue
            if sr.get("status", "passed") != "passed":
                continue
            if not is_alarm_evidence_step(sr):
                continue

            has_alarm_step = True
            data = sr.get("data")
            if isinstance(data, dict):
                # 直接返回 alarms 列表
                if "alarms" in data:
                    items = data["alarms"]
                    if isinstance(items, list):
                        alarms.extend(items)
                elif "rows" in data:
                    items = data["rows"]
                    if isinstance(items, list):
                        alarms.extend(item for item in items if isinstance(item, dict))
                # SSH 输出中可能含告警信息
                elif "stdout" in data:
                    stdout = str(data["stdout"])
                    # 简单解析：每行含 "alarm" 或 "告警" 的视为一条告警
                    for line in stdout.split("\n"):
                        if "alarm" in line.lower() or "告警" in line:
                            alarms.append({
                                "type": "GENERIC",
                                "message": line.strip(),
                                "active": True,
                            })
            elif isinstance(data, list):
                alarms.extend(data)

        return alarms, has_alarm_step
