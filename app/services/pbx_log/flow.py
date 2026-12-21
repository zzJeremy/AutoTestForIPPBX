"""PBX 四类信令流程判定（SIP / PRI / ISUP / TUP / NO1 + FXS 辅助）。

规则来源：shared-knowledge-base ``pbx-log-analyzer`` 与 ``pbx-ssh-ops`` 的实测校准。
核心口径：

- **OK**：有建立 + 正常终局，无失败标记；
- **FAIL**：明确失败消息、失败 cause、失败音；
- **INCOMPLETE**：缺必选/未接通即中断，可能是窗口截断；
- **SUSPECT**：矛盾/乱序/ Proprietary cause，需人工判断。

避免误报的硬规则：

1. 先按日志时间排序，再判定顺序；ES 中继会回灌历史积压，乱序不等于业务乱序。
2. PRI 主键优先 UUID；cr 会回绕，低并发看似不复用，压测约 11 分钟必复用。
3. SS7 最硬终局是 ``isup_call_free`` / ``tup_call_free``，不能只看 rlc/rlg。
4. timer expired 记 warn（症状），不直接判 FAIL；呼叫仍可能正常释放。
5. 窗口开头首条非 start → info（截断）；已接通无终局 → info（尾部截断）；
   **尚未接通就断**才 warn → INCOMPLETE。
6. NO1 后向 digit 6 只有全程无 ``active_rtp`` 才判 FAIL；否则降级 info。
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterable

from app.services.pbx_log.aggregate import correlate_records
from app.services.pbx_log.parser import UgLogRecord, dedupe_key

__all__ = [
    "AnalysisResult",
    "CallSegment",
    "Finding",
    "analyze_records",
    "evaluate_segment",
    "summarize",
]

# SIP：设备侧常见日志只有 on_call_state_disconnect/bye，缺 INVITE 不直接判失败。
_SIP_START = {"invite"}
_SIP_ANSWER = {"200", "ack", "confirmed", "answer"}
_SIP_FAIL_CODES = (
    400, 401, 402, 403, 404, 405, 406, 407, 408, 410, 415, 420,
    480, 481, 482, 483, 484, 485, 486, 487, 488, 491, 493,
    500, 501, 502, 503, 504, 505, 600, 603, 604, 606,
)
_SIP_TERMINAL = frozenset({"bye", "cancel", "disconnect"}) | frozenset(
    map(str, _SIP_FAIL_CODES)
)

# PRI（Q.931）
_PRI_START = {"setup", "call setup"}
_PRI_ANSWER = {"connect", "connect ack"}
_PRI_TERMINAL = {"release complete", "disconnect", "release", "release_complete"}
_PRI_ALIASES = {
    "call_proceeding": "call proceeding",
    "alerting": "alerting",
    "connect_ack": "connect ack",
    "disconnect_complete": "release complete",
}

# SS7：ISUP / TUP
_SS7_START = {"iam", "initial address"}
_SS7_ANSWER = {"anm", "answer", "anc", "ann"}
_SS7_TERMINAL = {"rlc", "rlg", "clf", "call_free", "release complete"}
_SS7_FAIL_MESSAGES = {"ucl", "cfl", "rst"}

# NO1（中国 1 号）：音频信令，靠 active_rtp 判接通，不靠 ACK
_NO1_START = {"open_channel"}
_NO1_ANSWER = {"active_rtp"}
_NO1_TERMINAL = {"close_channel"}
_NO1_FAIL_TONES = {"130e", "130f"}  # 忙音 / 拥塞音

# Q.850：16/31 正常释放；其余常见 cause 都是明确的失败/拒绝证据。
_Q850_PAIRS = (
    (1, "空号/未分配号码"), (3, "无路由"), (17, "用户忙"), (18, "无用户应答"),
    (19, "无应答"), (21, "呼叫拒绝"), (22, "号码变更"), (28, "无效号码格式"),
    (34, "无可用电路/中继"), (38, "网络故障"), (41, "临时故障"), (42, "交换设备拥塞"),
    (47, "资源不可用"), (55, "来话受限"), (57, "承载能力未授权"), (58, "承载能力不可用"),
    (63, "服务/选路不可用"), (65, "承载能力未实现"), (79, "服务未实现"),
    (87, "非法信道成员"), (88, "目的地址不兼容"), (95, "无效消息"), (96, "缺少必备信息元"),
    (97, "消息类型未实现"), (100, "无效信息元"), (101, "消息与呼叫状态不兼容"),
    (102, "定时器超时恢复"), (111, "协议错误"), (127, "互通错误"),
)
_Q850_NAMES = dict(_Q850_PAIRS)


@dataclass(slots=True)
class Finding:
    """一条可追溯的分析结论。"""

    rule_id: str
    severity: str  # info / warn / error
    verdict: str  # OK / FAIL / INCOMPLETE / SUSPECT
    message: str
    call_key: str | None = None
    board: str | None = None
    event_seq_start: int | None = None
    event_seq_end: int | None = None
    details: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            key: getattr(self, key)
            for key in (
                "rule_id", "severity", "verdict", "message", "call_key", "board",
                "event_seq_start", "event_seq_end", "details",
            )
        }

    def to_row(self, session_id: int) -> dict:
        return {"session_id": session_id, **self.as_dict()}


@dataclass(slots=True)
class CallSegment:
    """按关联键切出的一通呼叫。"""

    call_key: str
    protocol: str
    records: list[UgLogRecord] = field(default_factory=list)
    caller: str | None = None
    callee: str | None = None
    board: str | None = None

    def seq_range(self) -> tuple[int | None, int | None]:
        """一次遍历得到事件序号范围（Finding 定位用）。"""
        seqs = [int(record.extra["_seq"]) for record in self.records if "_seq" in record.extra]
        return (min(seqs), max(seqs)) if seqs else (None, None)


@dataclass(slots=True)
class AnalysisResult:
    findings: list[Finding] = field(default_factory=list)
    segments: list[CallSegment] = field(default_factory=list)
    event_count: int = 0
    deduped_count: int = 0
    summary: dict = field(default_factory=dict)


def _message(record: UgLogRecord) -> str:
    value = (record.message or "").lower()
    return _PRI_ALIASES.get(value, value)


def _int(value: object) -> int | None:
    try:
        return int(str(value)) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _has_call_free(segment: CallSegment) -> bool:
    return any("call_free" in record.raw.lower() for record in segment.records)


def _finding(
    segment: CallSegment,
    rule_id: str,
    severity: str,
    verdict: str,
    message: str,
    **details,
) -> Finding:
    start_seq, end_seq = segment.seq_range()
    return Finding(
        rule_id=rule_id,
        severity=severity,
        verdict=verdict,
        message=message,
        call_key=segment.call_key,
        board=segment.board,
        event_seq_start=start_seq,
        event_seq_end=end_seq,
        details=details,
    )


def _messages(segment: CallSegment) -> set[str]:
    return {_message(record) for record in segment.records}


def _timer_expired(segment: CallSegment) -> bool:
    return any(
        "timer" in record.raw.lower() and "expired" in record.raw.lower()
        for record in segment.records
    )


def _cause_findings(segment: CallSegment, protocol: str, rule_id: str) -> list[Finding]:
    causes = sorted(
        {cause for record in segment.records if (cause := _int(record.cause)) is not None}
    )
    findings: list[Finding] = []
    for cause in (item for item in causes if item not in {0, 16, 31}):
        known = cause in _Q850_NAMES
        findings.append(
            _finding(
                segment,
                rule_id,
                "error" if known else "warn",
                "FAIL" if known else "SUSPECT",
                f"{protocol} cause={cause}（{_Q850_NAMES.get(cause, '未收录/可能是设备私有 cause')}）",
                cause=cause,
            )
        )
    return findings


def _flow_outcome(
    segment: CallSegment,
    protocol: str,
    start: bool,
    answer: bool,
    terminal: bool,
    messages: dict[str, str],
    *,
    teardown: bool = False,
    release: bool = False,
) -> list[Finding]:
    """按 start/answer/terminal 三种证据生成流程完整度结论（各协议共用）。"""
    prefix = protocol.upper()
    if start and answer and terminal:
        return [_finding(segment, f"{prefix}_FLOW_OK", "info", "OK", messages["ok"])]
    if start and not answer and not terminal:
        rule = messages.get("missing_rule", "MISSING_TERMINAL")
        return [_finding(segment, f"{prefix}_{rule}", "warn", "INCOMPLETE", messages["missing"])]
    if start and answer and not terminal:
        return [
            _finding(
                segment,
                f"{prefix}_TRUNCATED_TAIL",
                "info",
                "INCOMPLETE",
                messages["truncated"],
            )
        ]
    if teardown and not start and terminal:
        return [
            _finding(
                segment,
                f"{prefix}_DEVICE_TEARDOWN_ONLY",
                "warn",
                "INCOMPLETE",
                messages["teardown"],
            )
        ]
    if release and start and not answer and terminal:
        return [
            _finding(
                segment,
                f"{prefix}_RELEASE_BEFORE_ANSWER",
                "warn",
                "INCOMPLETE",
                messages["release"],
            )
        ]
    return []


def _evaluate_sip(segment: CallSegment) -> list[Finding]:
    messages = _messages(segment)
    codes = [
        _int(record.extra.get("sip_code"))
        for record in segment.records
        if _int(record.extra.get("sip_code")) is not None
    ]
    codes += [_int(message) for message in messages if message.isdigit()]
    failure_codes = sorted({code for code in codes if code is not None and 400 <= code <= 699})
    findings = [
        _finding(
            segment,
            "SIP_FAILURE_CODE",
            "error",
            "FAIL",
            f"SIP 失败响应码 {code}",
            sip_code=code,
        )
        for code in failure_codes
        # 401/407 可能是鉴权重试；无后续成功时才是失败。
        if not (code in {401, 407} and (200 in messages or "200 ok" in messages))
    ]
    if failure_codes:
        return findings
    return _flow_outcome(
        segment,
        "sip",
        bool(messages & _SIP_START),
        bool(messages & _SIP_ANSWER),
        bool(messages & _SIP_TERMINAL),
        {
            "ok": "SIP 呼叫流程完整",
            "missing": "SIP 仅见 INVITE，未见应答/终局",
            "missing_rule": "MISSING_ANSWER",
            "truncated": "SIP 已接通但采集窗口内未见终局（可能尾部截断）",
            "teardown": "仅见设备侧拆线事件（bye/disconnect），缺少 INVITE/应答证据",
            "release": "SIP 未接通即释放",
        },
        teardown=True,
        release=True,
    )


def _evaluate_pri(segment: CallSegment) -> list[Finding]:
    messages = _messages(segment)
    abnormal = _cause_findings(segment, "PRI Q.850", "PRI_ABNORMAL_CAUSE")
    if abnormal:
        return abnormal
    findings: list[Finding] = []
    if _timer_expired(segment):
        findings.append(
            _finding(segment, "PRI_TIMER_EXPIRED", "warn", "INCOMPLETE", "PRI 定时器超时（症状，需结合终局判断）")
        )
    findings.extend(
        _flow_outcome(
            segment,
            "pri",
            bool(messages & _PRI_START),
            # ALERTING/CALL PROCEEDING 只代表进展，不代表接通。
            bool(messages & _PRI_ANSWER),
            bool(messages & _PRI_TERMINAL),
            {
                "ok": "PRI 呼叫流程完整",
                "missing": "PRI 仅见 SETUP，未见应答/终局",
                "truncated": "PRI 已接通但未见释放完成（可能尾部截断）",
                "release": "PRI 未接通即释放",
            },
            release=True,
        )
    )
    return findings


def _evaluate_ss7(segment: CallSegment) -> list[Finding]:
    messages = _messages(segment)
    abnormal = _cause_findings(segment, "SS7", "SS7_ABNORMAL_CAUSE")
    if abnormal:
        return abnormal
    fail_messages = sorted(messages & _SS7_FAIL_MESSAGES)
    if fail_messages:
        return [
            _finding(segment, "SS7_FAILURE_MESSAGE", "error", "FAIL", f"SS7 失败消息 {message.upper()}")
            for message in fail_messages
        ]
    findings: list[Finding] = []
    if _timer_expired(segment):
        findings.append(
            _finding(segment, "SS7_TIMER_EXPIRED", "warn", "INCOMPLETE", "SS7 定时器超时（症状，不直接判失败）")
        )
    findings.extend(
        _flow_outcome(
            segment,
            "ss7",
            bool(messages & _SS7_START),
            bool(messages & _SS7_ANSWER),
            bool(messages & _SS7_TERMINAL) or _has_call_free(segment),
            {
                "ok": "SS7 呼叫流程完整",
                "missing": "SS7 仅见 IAM，未见应答/终局",
                "truncated": "SS7 已应答但未见 call_free（可能尾部截断）",
                "release": "SS7 未接通即释放",
            },
            release=True,
        )
    )
    return findings


def _evaluate_no1(segment: CallSegment) -> list[Finding]:
    messages = _messages(segment)
    has_answer = bool(messages & _NO1_ANSWER)
    bad_tones = sorted(
        tone
        for record in segment.records
        if (tone := str(record.extra.get("tone") or "").lower()) in _NO1_FAIL_TONES
    )
    if bad_tones:
        return [
            _finding(segment, "NO1_FAILURE_TONE", "error", "FAIL", "NO1 检测到忙音/拥塞音", tones=bad_tones)
        ]
    bad_bwd = any(str(record.extra.get("bwd_digit") or "") == "a6" for record in segment.records)
    if bad_bwd and not has_answer:
        return [
            _finding(segment, "NO1_BWD_A6_NO_ANSWER", "error", "FAIL", "NO1 后向 digit 6 且全程无 active_rtp")
        ]
    findings: list[Finding] = []
    if bad_bwd:
        findings.append(
            _finding(segment, "NO1_BWD_A6_BUT_ANSWERED", "info", "OK", "NO1 后向 digit 6 但最终 active_rtp 接通")
        )
    findings.extend(
        _flow_outcome(
            segment,
            "no1",
            bool(messages & _NO1_START),
            has_answer,
            bool(messages & _NO1_TERMINAL),
            {
                "ok": "NO1 呼叫流程完整",
                "missing": "NO1 未接通且未见终局",
                "truncated": "NO1 已接通但未见 close_channel",
            },
        )
    )
    return findings


def _evaluate_fxs(segment: CallSegment) -> list[Finding]:
    messages = {_message(record) for record in segment.records}
    # FXS 状态机只提供摘挂机/振铃/DTMF 辅助证据，不单独判呼叫成败。
    if messages:
        return [
            _finding(
                segment,
                "FXS_STATE_EVIDENCE",
                "info",
                "OK",
                "用户线状态证据：" + ",".join(sorted(messages)),
            )
        ]
    return []


def evaluate_segment(segment: CallSegment) -> list[Finding]:
    """按协议评估一段呼叫；mixed 段按协议子集分别判定。"""
    protocol = (segment.protocol or "").lower()
    if protocol == "mixed":
        findings: list[Finding] = []
        grouped: dict[str, list[UgLogRecord]] = defaultdict(list)
        for record in segment.records:
            grouped[_protocol_for(record)].append(record)
        for sub_protocol, records in grouped.items():
            findings.extend(
                evaluate_segment(
                    CallSegment(
                        call_key=segment.call_key,
                        protocol=sub_protocol,
                        records=records,
                        caller=segment.caller,
                        callee=segment.callee,
                        board=segment.board,
                    )
                )
            )
        return findings
    if protocol == "sip":
        return _evaluate_sip(segment)
    if protocol == "pri":
        return _evaluate_pri(segment)
    if protocol in {"isup", "tup"}:
        return _evaluate_ss7(segment)
    if protocol == "no1":
        return _evaluate_no1(segment)
    if protocol == "fxs":
        return _evaluate_fxs(segment)
    return []


def _dedupe_records(records: Iterable[UgLogRecord]) -> tuple[list[UgLogRecord], int]:
    seen: set[tuple[datetime | None, str]] = set()
    unique: list[UgLogRecord] = []
    duplicate = 0
    for record in records:
        key = (record.ts, dedupe_key(record.raw))
        if key in seen:
            duplicate += 1
            continue
        seen.add(key)
        unique.append(record)
    unique.sort(
        key=lambda item: (item.ts.timestamp() if item.ts else 0.0, item.extra.get("_seq", 0))
    )
    return unique, duplicate


def _protocol_for(record: UgLogRecord) -> str:
    if record.protocol:
        return record.protocol.lower()
    raw = record.raw.lower()
    if "isup" in raw or "ss7_ifc" in raw:
        return "isup"
    if "tup" in raw:
        return "tup"
    if "pri(" in raw or record.cr is not None:
        return "pri"
    if "slic_fsm" in raw or "slm" in raw:
        return "fxs"
    return "unknown"


def _group_segments(records: list[UgLogRecord]) -> list[CallSegment]:
    groups: dict[tuple[str, str], CallSegment] = {}

    for index, record in enumerate(records, start=1):
        record.extra["_seq"] = index
        protocol = _protocol_for(record)
        key = record.call_key
        if protocol == "pri" and record.cr and not record.uuid:
            key = f"cr:{record.e1 or ''}:{record.cr}"
        if not key:
            continue
        # 同一 UUID 可能跨 SIP/PRI/SS7 多板多段；只按关联键切分，协议在
        # evaluate_segment 内分组，避免把一条完整呼叫误判为多段不完整。
        segment = groups.get(key)
        if segment is None:
            segment = CallSegment(call_key=key, protocol=protocol)
            groups[key] = segment
        elif segment.protocol != protocol:
            segment.protocol = "mixed"
        segment.records.append(record)
        if record.caller and not segment.caller:
            segment.caller = record.caller
        if record.callee and not segment.callee:
            segment.callee = record.callee
        if record.board_ip and not segment.board:
            segment.board = record.board_ip

    return list(groups.values())


def summarize(
    findings: Iterable[Finding],
    *,
    events: int,
    duplicates: int = 0,
    calls: int = 0,
    protocols: dict | None = None,
    boards: dict | None = None,
    **extra,
) -> dict:
    """统一的 verdict 计数与摘要结构（原始事件 / ES 会话共用）。"""
    findings = list(findings)
    verdicts = Counter(finding.verdict for finding in findings)
    summary = {
        "events": events,
        "duplicates": duplicates,
        "calls": calls,
        "protocols": dict(protocols or {}),
        "boards": dict(boards or {}),
        "findings": len(findings),
        "ok": verdicts.get("OK", 0),
        "fail": verdicts.get("FAIL", 0),
        "incomplete": verdicts.get("INCOMPLETE", 0),
        "suspect": verdicts.get("SUSPECT", 0),
        "warnings": sum(1 for finding in findings if finding.severity == "warn"),
    }
    summary.update(extra)
    return summary


def analyze_records(records: Iterable[UgLogRecord]) -> AnalysisResult:
    """去重、按关联键切分、逐呼叫判定，并生成汇总。"""
    materialized = list(records)
    # 先把接口板 Line/PcmTs 记录挂到 CSU UUID/call_id，再切分流程。
    correlate_records(materialized, window_sec=3.0)
    unique, duplicates = _dedupe_records(materialized)
    segments = _group_segments(unique)
    findings: list[Finding] = []
    for segment in segments:
        findings.extend(evaluate_segment(segment))
    summary = summarize(
        findings,
        events=len(unique),
        duplicates=duplicates,
        calls=len(segments),
        protocols=Counter(_protocol_for(record) for record in unique),
        boards=Counter(
            str(record.board_ip or record.extra.get("src_board") or "unknown")
            for record in unique
        ),
    )
    return AnalysisResult(
        findings=findings,
        segments=segments,
        event_count=len(unique),
        deduped_count=duplicates,
        summary=summary,
    )
