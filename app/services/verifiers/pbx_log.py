"""PBX 日志验证器。

输入来自 ``VerificationRunner`` 注入的 ``pbx_log_summary``（见 session.py）。
它只基于**实际采集/查询到的日志证据**判定，不根据步骤名称反向构造信令。

判定优先级：

1. 显式失败证据（SIP 4xx/5xx/6xx、PRI/SS7 非正常 cause、CDR EndReason）
   → FAIL；若用例预期失败且命中期望值 → PASSED。
2. 通用 ``has_fail`` 文本 / 私有 cause → SUSPECT → INCONCLUSIVE。
3. 缺 INVITE/应答/终局 → INCOMPLETE → INCONCLUSIVE（可能是窗口截断）。
4. 流程完整 → OK → PASSED。
5. 无日志证据 → SKIPPED（模块关闭）或 INCONCLUSIVE（开启但无数据）。
"""

from __future__ import annotations

import re
from typing import Any

from app.services.verifiers.base import BaseVerifier, VerifyResult

__all__ = ["UgLogVerifier"]

_SIP_CODE_RE = re.compile(r"\b([456]\d{2})\b")
_CAUSE_RE = re.compile(r"(?:cause|EndReason|end_reason)\s*[:=#]?\s*(\d{1,3})", re.IGNORECASE)
_FLOW_OK_RULES = {
    "SIP_FLOW_OK",
    "PRI_FLOW_OK",
    "SS7_FLOW_OK",
    "NO1_FLOW_OK",
    "ES_SESSION_OK",
    "ES_SESSION_CDR_OK",
}
_NEGATIVE_HINTS = (
    "未接通",
    "失败",
    "拒绝",
    "无应答",
    "遇忙",
    "超时",
    "空号",
    "拥塞",
    "异常",
    "不通",
    "无200",
    "无 200",
    "busy",
    "no answer",
    "reject",
    "failure",
    "timeout",
    "no route",
)


class UgLogVerifier(BaseVerifier):
    name = "pbx_log"

    async def verify(self, context: dict[str, Any], policy: str = "strict") -> VerifyResult:
        summary = context.get("pbx_log_summary")
        if not isinstance(summary, dict):
            summary = {}
        if not summary or not summary.get("session_key"):
            if not context.get("pbx_log_enabled", True):
                return self._skip("PBX 日志模块未启用")
            error = summary.get("error") if isinstance(summary, dict) else None
            return self._inconclusive(
                f"PBX 日志采集不可用：{error}" if error else "未采集到 PBX 日志会话，无法用日志判定",
                reason="missing_session",
                error=error,
            )

        findings = [item for item in summary.get("findings") or [] if isinstance(item, dict)]
        analysis = summary.get("analysis") or {}
        counts = {
            "ok": int(analysis.get("ok") or 0),
            "fail": int(analysis.get("fail") or 0),
            "incomplete": int(analysis.get("incomplete") or 0),
            "suspect": int(analysis.get("suspect") or 0),
        }
        if not counts["ok"] and not counts["fail"] and not counts["incomplete"] and not counts["suspect"]:
            counts = _count_findings(findings)

        session_status = str(summary.get("status") or "")
        if session_status == "blocked":
            return self._inconclusive(
                summary.get("error") or "设备日志未开启/接收端不可用",
                **_details(summary, findings, counts),
            )
        if summary.get("error") and not findings and not summary.get("event_count"):
            return self._inconclusive(
                f"PBX 日志采集失败：{summary.get('error')}",
                **_details(summary, findings, counts),
            )
        if not findings and not summary.get("event_count"):
            return self._inconclusive(
                "采集窗口内无 PBX 日志证据（不能据此判通过或失败）",
                **_details(summary, findings, counts),
            )

        expected_text = " ".join(
            str(context.get(key) or "")
            for key in (
                "expected_result",
                "verify_points",
                "expected_end_reason",
                "expected_sip_code",
            )
        )
        expected_codes = set(_SIP_CODE_RE.findall(expected_text))
        expected_causes = set(_CAUSE_RE.findall(expected_text))
        negative_text = re.sub(
            r"(无|不|没有|不会|不应)(出现)?(失败|异常|拒绝|超时)", " ", expected_text
        )
        expects_failure = bool(expected_codes or expected_causes) or any(
            hint.lower() in negative_text.lower() for hint in _NEGATIVE_HINTS
        )

        fail_findings = [item for item in findings if item.get("verdict") == "FAIL"]
        suspect_findings = [item for item in findings if item.get("verdict") == "SUSPECT"]
        incomplete_findings = [item for item in findings if item.get("verdict") == "INCOMPLETE"]
        ok_findings = [item for item in findings if item.get("verdict") == "OK"]

        if expects_failure:
            matched = [
                item
                for item in fail_findings
                if _matches_expected(item, expected_codes, expected_causes)
            ]
            if matched:
                return self._result(
                    "passed",
                    f"PBX 日志命中预期失败证据（{len(matched)} 条）",
                    _details(summary, matched, counts),
                )
            if fail_findings:
                return self._result(
                    "failed",
                    "PBX 日志存在失败证据，但与用例预期失败类型不匹配",
                    _details(summary, fail_findings, counts),
                )
            if suspect_findings or incomplete_findings:
                return self._result(
                    "inconclusive",
                    "日志证据不足/可疑，无法确认预期失败",
                    _details(summary, suspect_findings + incomplete_findings, counts),
                )
            return self._result(
                "failed",
                "用例预期失败，但 PBX 日志未发现对应失败证据",
                _details(summary, ok_findings, counts),
            )

        if fail_findings:
            return self._result(
                "inconclusive" if policy == "lenient" else "failed",
                f"PBX 日志发现明确失败证据（{len(fail_findings)} 条）",
                _details(summary, fail_findings, counts),
            )
        if suspect_findings:
            return self._result(
                "inconclusive",
                f"PBX 日志存在可疑证据（{len(suspect_findings)} 条），需人工确认",
                _details(summary, suspect_findings, counts),
            )
        flow_ok = [item for item in ok_findings if item.get("rule_id") in _FLOW_OK_RULES]
        if flow_ok:
            # 同窗口可能有其他呼叫只采到拆线行；只要存在本次呼叫的完整流程，
            # 且没有明确失败/可疑证据，即可通过。仅有 FXS 辅助状态不算通过。
            call_keys = {item.get("call_key") for item in flow_ok if item.get("call_key")}
            calls = len(call_keys) if call_keys else len(flow_ok)
            return self._result(
                "passed",
                f"PBX 日志流程判定正常（{calls} 通呼叫 / {len(flow_ok)} 条完整流程"
                + (f"，另有 {len(incomplete_findings)} 条不完整" if incomplete_findings else "")
                + "）",
                _details(summary, flow_ok, counts),
            )
        if incomplete_findings:
            return self._result(
                "skipped" if policy == "lenient" else "inconclusive",
                f"PBX 日志流程不完整（{len(incomplete_findings)} 条，可能是窗口截断）",
                _details(summary, incomplete_findings, counts),
            )
        if ok_findings:
            return self._result(
                "inconclusive",
                "仅有用户线状态等辅助日志，缺少完整呼叫流程证据",
                _details(summary, ok_findings, counts),
            )
        return self._result(
            "inconclusive",
            "PBX 日志有记录但无可判定流程",
            _details(summary, findings, counts),
        )


def _count_findings(findings: list[dict]) -> dict[str, int]:
    return {
        "ok": sum(1 for item in findings if item.get("verdict") == "OK"),
        "fail": sum(1 for item in findings if item.get("verdict") == "FAIL"),
        "incomplete": sum(1 for item in findings if item.get("verdict") == "INCOMPLETE"),
        "suspect": sum(1 for item in findings if item.get("verdict") == "SUSPECT"),
    }


def _matches_expected(finding: dict, expected_codes: set[str], expected_causes: set[str]) -> bool:
    details = finding.get("details") or {}
    text = f"{finding.get('message') or ''} {details}".lower()
    codes = set(_SIP_CODE_RE.findall(text))
    causes = set(_CAUSE_RE.findall(text))
    if expected_codes and expected_codes & codes:
        return True
    if expected_causes and expected_causes & causes:
        return True
    # 用例只写了"未接通/超时"等定性失败，没有具体数值 → 任意明确失败证据可命中。
    return not expected_codes and not expected_causes


def _details(summary: dict, findings: list[dict], counts: dict) -> dict:
    return {
        "session_key": summary.get("session_key"),
        "session_status": summary.get("status"),
        "source_mode": summary.get("source_mode"),
        "event_count": summary.get("event_count"),
        "finding_count": summary.get("finding_count"),
        "truncated": summary.get("truncated"),
        "archive_path": summary.get("archive_path"),
        "archive_sha256": summary.get("archive_sha256"),
        "counts": counts,
        "findings": findings[:20],
        "analysis": summary.get("analysis") or {},
    }
