"""ES 聚合会话 + 平台原始事件的统一分析入口。

ES 的 ``ippbx_call_sessions`` 已由现有 ``pbx-session-aggregator.service`` 按
UUID 聚合，字段包括 ``has_invite/has_200/has_bye/has_fail/has_cdr/end_reason``。
本模块把这类摘要转成可追溯的 ``Finding``；当拿到原始事件时，交给
``flow.analyze_records`` 做协议级状态机判定。

注意：``has_fail`` 只是文本中包含 fail/error/reject 的计数，**不是确诊失败**，
一律记 ``SUSPECT``，必须结合 SIP code/cause/原始事件。
"""

from __future__ import annotations

from collections import Counter
from typing import Iterable

from app.services.pbx_log.flow import AnalysisResult, Finding, summarize

__all__ = ["analyze_es_sessions", "combine_analysis"]

_NORMAL_END_REASONS = {"0", "1", "200", "NORMAL", "NORMAL_CLEARING"}


def analyze_es_sessions(sessions: Iterable[dict]) -> AnalysisResult:
    """把 ES 聚合会话转成分析结论。"""
    findings: list[Finding] = []
    segments_summary: list[dict] = []
    protocols: Counter[str] = Counter()
    boards: Counter[str] = Counter()
    total_events = 0
    duplicates = 0

    for session in sessions:
        if not isinstance(session, dict):
            continue
        uid = str(session.get("call_uuid") or session.get("_es_id") or "")
        if not uid:
            continue
        call_key = f"uuid:{uid}"
        caller = session.get("caller_num")
        callee = session.get("callee_num") or session.get("callee_num_prefixed")
        board = session.get("board") or session.get("src_board")
        boards[str(board or "unknown")] += 1
        log_count = int(session.get("log_count") or 0)
        total_events += log_count
        if int(session.get("has_invite") or 0):
            protocols["sip"] += 1
        if session.get("cics"):
            protocols["ss7"] += 1
        segments_summary.append(
            {
                "call_uuid": uid,
                "first": session.get("first"),
                "last": session.get("last"),
                "caller": caller,
                "callee": callee,
                "board": board,
                "log_count": log_count,
            }
        )

        def add(
            rule_id: str,
            severity: str,
            verdict: str,
            message: str,
            **details,
        ) -> None:
            findings.append(
                Finding(
                    rule_id=rule_id,
                    severity=severity,
                    verdict=verdict,
                    message=message,
                    call_key=call_key,
                    board=str(board) if board else None,
                    details={
                        "caller": caller,
                        "callee": callee,
                        "first": session.get("first"),
                        "last": session.get("last"),
                        "boards": session.get("boards"),
                        "source": "ippbx_call_sessions",
                        **details,
                    },
                )
            )

        invite = int(session.get("has_invite") or 0)
        ok200 = int(session.get("has_200") or 0)
        bye = int(session.get("has_bye") or 0)
        fail = int(session.get("has_fail") or 0)
        cdr = bool(session.get("has_cdr"))
        end_reason = str(session.get("end_reason") or "").strip().upper()

        if fail:
            add(
                "ES_SESSION_HAS_FAIL_TEXT",
                "warn",
                "SUSPECT",
                "聚合日志出现 fail/error/reject 文本，需结合原始行确认",
                has_fail=fail,
            )
        if end_reason and end_reason not in _NORMAL_END_REASONS:
            add(
                "ES_SESSION_ABNORMAL_END",
                "error",
                "FAIL",
                f"CDR EndReason={end_reason}（非正常结束）",
                end_reason=end_reason,
            )

        if invite and ok200:
            if bye or cdr:
                add(
                    "ES_SESSION_OK",
                    "info",
                    "OK",
                    "ES 聚合会话显示 INVITE→200 OK 并有 BYE/CDR 终局",
                    has_invite=invite,
                    has_200=ok200,
                    has_bye=bye,
                    has_cdr=cdr,
                )
            else:
                add(
                    "ES_SESSION_TRUNCATED_TAIL",
                    "info",
                    "INCOMPLETE",
                    "ES 会话有 INVITE→200 OK，但窗口内未见 BYE/CDR（可能尾部截断）",
                    has_invite=invite,
                    has_200=ok200,
                )
        elif invite and not ok200:
            add(
                "ES_SESSION_NO_200",
                "warn",
                "INCOMPLETE",
                "ES 会话有 INVITE 但未见 200 OK",
                has_invite=invite,
                has_200=ok200,
                has_bye=bye,
            )
        elif cdr and (not end_reason or end_reason in _NORMAL_END_REASONS):
            add(
                "ES_SESSION_CDR_OK",
                "info",
                "OK",
                "ES 会话有 CDR 且结束原因正常（设备日志未落 INVITE/200 OK）",
                has_cdr=cdr,
                end_reason=end_reason or None,
            )
        elif not invite and (bye or cdr):
            # 设备侧 SCM 常只记录 on_call_state_disconnect，不落 INVITE。
            add(
                "ES_SESSION_TEARDOWN_ONLY",
                "warn",
                "INCOMPLETE",
                "ES 会话仅见拆线/CDR，缺少 INVITE/200 OK 证据",
                has_bye=bye,
                has_cdr=cdr,
            )
        elif fail or end_reason:
            # 已有上面的失败/可疑结论，不重复给流程结论。
            pass
        else:
            add(
                "ES_SESSION_NO_CALL_EVIDENCE",
                "warn",
                "INCOMPLETE",
                "ES 会话未提供 INVITE/200/BYE/CDR 中的有效流程证据",
            )

    summary = summarize(
        findings,
        events=total_events,
        duplicates=duplicates,
        calls=len(segments_summary),
        protocols=protocols,
        boards=boards,
        sessions=len(segments_summary),
    )
    return AnalysisResult(findings=findings, summary=summary, event_count=total_events)


_FLOW_OK_RULES = {"SIP_FLOW_OK", "PRI_FLOW_OK", "SS7_FLOW_OK", "NO1_FLOW_OK"}
# 原始事件已证明流程完整时，ES 摘要的"可能截断/文本含 fail"不再作为结论。
_ES_WEAK_RULES = {
    "ES_SESSION_HAS_FAIL_TEXT",
    "ES_SESSION_NO_CALL_EVIDENCE",
    "ES_SESSION_TEARDOWN_ONLY",
    "ES_SESSION_TRUNCATED_TAIL",
    "ES_SESSION_NO_200",
}


def combine_analysis(*results: AnalysisResult) -> AnalysisResult:
    """合并 ES 摘要分析与原始事件分析，汇总计数取并集（事件数相加）。"""
    findings: list[Finding] = []
    seen: set[tuple[str, str, str]] = set()
    event_count = 0
    duplicates = 0
    calls = 0
    for result in results:
        # 两路证据描述同一批呼叫，取最大值避免重复计数。
        event_count = max(event_count, result.event_count)
        calls = max(calls, int(result.summary.get("calls", 0)))
        duplicates += result.deduped_count
        for finding in result.findings:
            key = (finding.rule_id, finding.call_key or "", finding.message)
            if key in seen:
                continue
            seen.add(key)
            findings.append(finding)
    flow_ok_keys = {
        finding.call_key for finding in findings if finding.rule_id in _FLOW_OK_RULES and finding.call_key
    }
    if flow_ok_keys:
        findings = [
            finding
            for finding in findings
            if not (
                finding.rule_id in _ES_WEAK_RULES
                and finding.verdict in {"INCOMPLETE", "SUSPECT"}
                and finding.call_key in flow_ok_keys
            )
        ]
    summary = summarize(
        findings,
        events=event_count,
        duplicates=duplicates,
        calls=calls,
        protocols=_merge_counter(result.summary.get("protocols", {}) for result in results),
        boards=_merge_counter(result.summary.get("boards", {}) for result in results),
    )
    return AnalysisResult(findings=findings, event_count=event_count, deduped_count=duplicates, summary=summary)


def _merge_counter(values: Iterable[dict]) -> dict[str, int]:
    counter: Counter[str] = Counter()
    for value in values:
        if isinstance(value, dict):
            counter.update({str(key): int(count) for key, count in value.items()})
    return dict(counter)
