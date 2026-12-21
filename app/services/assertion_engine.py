"""case-spec-v2 类型化断言执行器。

断言只消费验证上下文中已经采集到的证据，不自行连接设备或查询数据库。
``evidence.required`` 决定最终门禁；optional 断言缺失时保留 skipped 审计明细，
但不会单独把用例判失败。unsupported/证据不足的 required 断言返回 inconclusive，
不能伪装成通过。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from dataclasses import field as dc_field
from typing import Any

from app.services.verifiers.base import VerifyResult

_VAR_RE = re.compile(r"\$\{([^}]+)\}")
_SIP_TOKEN_RE = re.compile(
    r"\b(INVITE|ACK|BYE|CANCEL|REGISTER|OPTIONS|INFO|PRACK|UPDATE|REFER|SUBSCRIBE|NOTIFY|[1-6]\d{2})\b",
    re.IGNORECASE,
)
_INVITE_URI_RE = re.compile(r"^INVITE\s+(\S+)\s+SIP/2\.0", re.IGNORECASE | re.MULTILINE)
_SUPPORTED_TYPES = frozenset({
    "sip_signal", "phone_status", "cdr", "rtp", "device_config", "alarm", "web", "ssh",
    "step_result", "capacity",
})
_RTP_COUNTER_FIELDS = (
    "packets_sent", "packets_received", "packets_lost", "bytes_sent", "bytes_received",
)


@dataclass
class _Check:
    status: str
    message: str
    details: dict[str, Any] = dc_field(default_factory=dict)


@dataclass
class _SipEvidence:
    tokens: list[str] = dc_field(default_factory=list)
    responses: list[str] = dc_field(default_factory=list)
    request_uris: list[str] = dc_field(default_factory=list)
    messages: list[dict[str, Any]] = dc_field(default_factory=list)
    has_ordered_evidence: bool = False
    final_status: str | None = None
    truncated: bool = False
    error: str | None = None


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple | set):
        return list(value)
    return [value]


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _token(value: Any) -> str:
    text = _text(value).upper()
    if re.fullmatch(r"\d{3}", text):
        return text
    return text


def _digits_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return ""
    if isinstance(value, list | tuple):
        return "".join(_digits_text(item) for item in value)
    if isinstance(value, dict):
        for key in ("digits", "digit", "sent_digits", "dtmf_digits"):
            if key in value:
                return _digits_text(value[key])
        return ""
    return str(value).strip()


def _bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    text = _text(value).lower()
    if text in {"true", "1", "yes", "registered", "enabled", "active"}:
        return True
    if text in {"false", "0", "no", "unregistered", "disabled", "inactive"}:
        return False
    return None


def _lookup(variables: dict[str, Any], path: str) -> Any:
    current: Any = variables
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _resolve(value: Any, spec: dict[str, Any]) -> Any:
    variables = {
        "slots": spec.get("slots") or {},
        "review": spec.get("review") or {},
        "env": spec.get("env") or {},
    }
    if isinstance(value, str):
        return _VAR_RE.sub(lambda match: _text(_lookup(variables, match.group(1).strip())), value)
    if isinstance(value, list):
        return [_resolve(item, spec) for item in value]
    if isinstance(value, dict):
        return {key: _resolve(item, spec) for key, item in value.items()}
    return value


def _passed(message: str, **details: Any) -> _Check:
    return _Check("passed", message, details)


def _failed(message: str, **details: Any) -> _Check:
    return _Check("failed", message, details)


def _unavailable(message: str, *, required: bool, reason: str = "evidence_unavailable", **details: Any) -> _Check:
    return _Check(
        "inconclusive" if required else "skipped",
        message,
        {"reason": reason, **details},
    )


def _unsupported(message: str, *, required: bool, **details: Any) -> _Check:
    return _unavailable(
        message,
        required=required,
        reason="unsupported_assertion",
        **details,
    )


def _finish(
    assertion: dict[str, Any],
    *,
    required: bool,
    checks: list[_Check],
    success_message: str,
) -> VerifyResult:
    assertion_id = _text(assertion.get("id")) or "unknown"
    assertion_type = _text(assertion.get("type")) or "unknown"
    details: dict[str, Any] = {
        "assertion_id": assertion_id,
        "assertion_type": assertion_type,
        "required": required,
        "checks": [
            {"status": check.status, "message": check.message, **check.details}
            for check in checks
        ],
    }
    if not checks:
        checks = [_unsupported("断言未声明可执行判据", required=required)]
        details["checks"] = [
            {"status": checks[0].status, "message": checks[0].message, **checks[0].details}
        ]
    failed = [check for check in checks if check.status == "failed"]
    unavailable = [check for check in checks if check.status != "passed" and check.status != "failed"]
    if failed:
        status = "failed"
        message = "; ".join(check.message for check in failed)
    elif unavailable:
        status = "inconclusive" if required else "skipped"
        message = "; ".join(check.message for check in unavailable)
        reason = unavailable[0].details.get("reason")
        if reason:
            details["reason"] = reason
    else:
        status = "passed"
        message = success_message
    return VerifyResult(
        status=status,
        verifier=f"assertion:{assertion_id}",
        message=message,
        details=details,
    )


def _missing_assertion(assertion_id: str, *, required: bool) -> VerifyResult:
    status = "inconclusive" if required else "skipped"
    return VerifyResult(
        status=status,
        verifier=f"assertion:{assertion_id}",
        message=f"evidence 引用的断言不存在: {assertion_id}",
        details={
            "assertion_id": assertion_id,
            "assertion_type": "unknown",
            "required": required,
            "reason": "assertion_missing",
        },
    )


def _subsequence(tokens: list[str], expected: list[str]) -> list[str]:
    missing: list[str] = []
    index = 0
    for wanted in expected:
        while index < len(tokens) and tokens[index] != wanted:
            index += 1
        if index >= len(tokens):
            missing.append(wanted)
        else:
            index += 1
    return missing


def _add_response_code(evidence: _SipEvidence, value: Any) -> None:
    code = _token(value)
    if re.fullmatch(r"[1-6]\d{2}", code):
        evidence.responses.append(code)


def _add_trace(evidence: _SipEvidence, trace: Any) -> None:
    if isinstance(trace, str):
        token = _token(trace)
        if token:
            evidence.has_ordered_evidence = True
            evidence.tokens.append(token)
            _add_response_code(evidence, token)
        return
    if not isinstance(trace, dict):
        return
    evidence.has_ordered_evidence = True
    method = _token(
        trace.get("method") or trace.get("sip_method") or trace.get("request_method") or trace.get("type")
    )
    code = _token(
        trace.get("sip_code")
        or trace.get("status_code")
        or trace.get("response_code")
        or trace.get("code")
        or trace.get("status")
    )
    if method:
        evidence.tokens.append(method)
        _add_response_code(evidence, method)
    if code:
        evidence.tokens.append(code)
        _add_response_code(evidence, code)
    request_uri = trace.get("request_uri") or trace.get("uri")
    if not request_uri and method == "INVITE":
        request_uri = trace.get("to")
    if request_uri:
        evidence.request_uris.append(_text(request_uri))


def _add_raw(evidence: _SipEvidence, raw: Any) -> None:
    if isinstance(raw, list):
        raw = "\n".join(_text(item) for item in raw)
    text = _text(raw)
    if not text:
        return
    evidence.has_ordered_evidence = True
    tokens = [_token(match) for match in _SIP_TOKEN_RE.findall(text)]
    evidence.tokens.extend(tokens)
    for token in tokens:
        _add_response_code(evidence, token)
    evidence.request_uris.extend(_text(match) for match in _INVITE_URI_RE.findall(text))


def _add_events(evidence: _SipEvidence, events: Any) -> None:
    for event in _as_list(events):
        if not isinstance(event, dict):
            continue
        evidence.has_ordered_evidence = True
        method = _token(event.get("sip_method"))
        code = _token(event.get("sip_code"))
        if method:
            evidence.tokens.append(method)
        if code:
            evidence.tokens.append(code)
            _add_response_code(evidence, code)
        state = _text(event.get("state")).lower()
        if state in {"calling", "incoming"}:
            evidence.tokens.append("INVITE")
        elif state == "early":
            evidence.tokens.append(code or "180")
        elif state in {"connecting", "confirmed"}:
            evidence.tokens.extend(("200", "ACK"))
        elif state == "disconnected":
            if re.fullmatch(r"[3-6]\d{2}", code):
                evidence.tokens.append(code)
            evidence.tokens.append("BYE")


def _message_header(message: dict[str, Any], name: str) -> str:
    headers = message.get("headers")
    if isinstance(headers, dict):
        expected = name.lower()
        for key, value in headers.items():
            if str(key).lower() == expected:
                return _text(value)
    return _text(message.get(name.lower().replace("-", "_")))


def _transaction_matches(message: dict[str, Any], transaction: dict[str, Any]) -> bool:
    call_id = _text(message.get("call_id")) or _message_header(message, "Call-ID")
    cseq = _text(message.get("cseq")) or _message_header(message, "CSeq")
    method = _token(message.get("method") or message.get("sip_method"))
    direction = _text(message.get("direction")).lower()
    if transaction.get("call_id") and call_id != _text(transaction["call_id"]):
        return False
    if transaction.get("cseq"):
        expected_cseq = _text(transaction["cseq"])
        if cseq != expected_cseq:
            expected_number = expected_cseq.split(" ", 1)[0]
            actual_number = cseq.split(" ", 1)[0]
            if not expected_number.isdigit() or actual_number != expected_number:
                return False
    if transaction.get("method") and method != _token(transaction["method"]):
        return False
    if transaction.get("direction") and direction != _text(transaction["direction"]).lower():
        return False
    return True


def _add_sip_messages(
    evidence: _SipEvidence,
    messages: Any,
    *,
    truncated: bool = False,
    transaction: dict[str, Any] | None = None,
) -> int:
    added = 0
    for message in _as_list(messages):
        if not isinstance(message, dict):
            continue
        if transaction and not _transaction_matches(message, transaction):
            continue
        evidence.messages.append(message)
        evidence.has_ordered_evidence = True
        method = _token(message.get("method") or message.get("sip_method"))
        code = _token(message.get("status_code") or message.get("sip_code"))
        if method:
            evidence.tokens.append(method)
        if code:
            evidence.tokens.append(code)
            _add_response_code(evidence, code)
            evidence.final_status = code
        request_uri = _text(message.get("request_uri") or message.get("uri"))
        if method == "INVITE" and request_uri:
            evidence.request_uris.append(request_uri)
        added += 1
    evidence.truncated = evidence.truncated or bool(truncated)
    return added


def _step_data(step: dict[str, Any]) -> dict[str, Any]:
    data = step.get("data")
    if not isinstance(data, dict):
        data = step.get("result")
    return data if isinstance(data, dict) else {}


def _sip_evidence(
    context: dict[str, Any],
    transaction: dict[str, Any] | None = None,
) -> _SipEvidence:
    evidence = _SipEvidence(error=_text(context.get("signaling_collection_error")) or None)

    for trace in _as_list(context.get("signaling_traces")):
        if isinstance(trace, dict) and (not transaction or _transaction_matches(trace, transaction)):
            _add_trace(evidence, trace)
        elif not transaction:
            _add_trace(evidence, trace)
    if not transaction:
        _add_raw(evidence, context.get("raw_traces"))
    for event in _as_list(context.get("signal_events")):
        if isinstance(event, dict) and (not transaction or _transaction_matches(event, transaction)):
            _add_events(evidence, [event])
    for events in (context.get("ua_signal_events") or {}).values():
        for event in _as_list(events):
            if isinstance(event, dict) and (not transaction or _transaction_matches(event, transaction)):
                _add_events(evidence, [event])

    context_messages = _add_sip_messages(
        evidence,
        context.get("sip_messages"),
        truncated=bool(context.get("sip_messages_truncated")),
        transaction=transaction,
    )
    if not transaction and not context_messages:
        for token in _as_list(context.get("sip_tokens")):
            normalized = _token(token)
            if normalized:
                evidence.has_ordered_evidence = True
                evidence.tokens.append(normalized)
                _add_response_code(evidence, normalized)
        for code in _as_list(context.get("response_codes")):
            _add_response_code(evidence, code)
        evidence.final_status = _token(
            context.get("final_status")
            or context.get("sip_final_status")
            or context.get("last_response_code")
        ) or evidence.final_status

    for step in context.get("step_results") or []:
        if not isinstance(step, dict):
            continue
        data = _step_data(step)
        for key in ("signaling_traces", "sip_traces", "traces"):
            for trace in _as_list(data.get(key)):
                if isinstance(trace, dict) and (not transaction or _transaction_matches(trace, transaction)):
                    _add_trace(evidence, trace)
                elif not transaction:
                    _add_trace(evidence, trace)
        if not transaction:
            _add_raw(evidence, data.get("raw_traces"))
        for event in _as_list(data.get("signal_events")):
            if isinstance(event, dict) and (not transaction or _transaction_matches(event, transaction)):
                _add_events(evidence, [event])
        step_messages = _add_sip_messages(
            evidence,
            data.get("sip_messages"),
            truncated=bool(data.get("sip_messages_truncated")),
            transaction=transaction,
        )
        if not transaction and not step_messages:
            for token in _as_list(data.get("sip_tokens")):
                normalized = _token(token)
                if normalized:
                    evidence.has_ordered_evidence = True
                    evidence.tokens.append(normalized)
                    _add_response_code(evidence, normalized)
            for code in _as_list(data.get("response_codes")):
                _add_response_code(evidence, code)
            evidence.final_status = _token(
                data.get("final_status")
                or data.get("sip_final_status")
                or data.get("last_response_code")
            ) or evidence.final_status

    if not evidence.has_ordered_evidence:
        evidence.tokens = list(evidence.responses)
    if not evidence.final_status and evidence.responses:
        evidence.final_status = evidence.responses[-1]
    return evidence


_SIP_HEADER_CHECK_KEYS = frozenset({
    "direction", "method", "status_code", "header", "present", "equals", "contains",
})


def _sip_message_method(message: dict[str, Any]) -> str:
    """请求行方法或响应 CSeq 中的方法（用于按事务方法过滤响应报文）。"""
    method = _token(message.get("method") or message.get("sip_method"))
    if method:
        return method
    cseq = _text(message.get("cseq") or _message_header(message, "CSeq"))
    parts = cseq.split()
    if len(parts) >= 2 and parts[0].isdigit():
        return _token(parts[1])
    return ""


def _sip_header_value(message: dict[str, Any], name: str) -> str | None:
    """不区分大小写读取头域；不存在返回 None（区别于存在但为空值）。"""
    headers = message.get("headers")
    if isinstance(headers, dict):
        expected = name.lower()
        for key, value in headers.items():
            if str(key).lower() == expected:
                return _text(value)
    fallback_key = name.lower().replace("-", "_")
    if fallback_key in message:
        return _text(message.get(fallback_key))
    return None


def _sip_header_message_matches(message: dict[str, Any], check: dict[str, Any]) -> bool:
    direction = _text(check.get("direction")).lower()
    if direction and _text(message.get("direction")).lower() != direction:
        return False
    method = _token(check.get("method"))
    if method and _sip_message_method(message) != method:
        return False
    status_code = check.get("status_code")
    if status_code is not None and _text(status_code):
        actual = message.get("status_code")
        if actual is None:
            actual = message.get("sip_code")
        if _text(actual) != _text(status_code):
            return False
    return True


def _sip_header_value_satisfies(value: str | None, check: dict[str, Any], *, present: bool) -> bool:
    if not present:
        return value is None
    if value is None:
        return False
    if "equals" in check and value != _text(check.get("equals")):
        return False
    if "contains" in check:
        needle = _text(check.get("contains"))
        if needle and needle.casefold() not in value.casefold():
            return False
    return True


def _sip_header_names(raw: dict[str, Any]) -> list[str]:
    value = raw.get("header")
    if isinstance(value, str):
        return [_text(value)] if _text(value) else []
    if isinstance(value, list):
        return [_text(item) for item in value if _text(item)]
    return []


def _sip_header_check_satisfied(message: dict[str, Any], raw: dict[str, Any], names: list[str]) -> bool:
    present = raw.get("present", True)
    if not isinstance(present, bool):
        return False
    values = [_sip_header_value(message, name) for name in names]
    if not present:
        return all(value is None for value in values)
    return any(_sip_header_value_satisfies(value, raw, present=True) for value in values)


def _verify_sip_header_checks(
    require: dict[str, Any],
    evidence: _SipEvidence,
    *,
    required: bool,
) -> list[_Check]:
    raw_checks = require.get("header_checks")
    if not isinstance(raw_checks, list) or not raw_checks:
        return [_unsupported("header_checks 必须是非空数组", required=required)]
    checks: list[_Check] = []
    for index, raw in enumerate(raw_checks):
        if not isinstance(raw, dict):
            checks.append(_unsupported(f"header_checks[{index}] 必须是对象", required=required))
            continue
        unknown = sorted(set(raw) - _SIP_HEADER_CHECK_KEYS)
        if unknown:
            checks.append(_unsupported(
                f"header_checks[{index}] 含不支持字段: {', '.join(unknown)}",
                required=required,
            ))
            continue
        names = _sip_header_names(raw)
        if not names:
            checks.append(_unsupported(f"header_checks[{index}].header 不能为空", required=required))
            continue
        header = names[0] if len(names) == 1 else ", ".join(names)
        if "present" in raw and not isinstance(raw.get("present"), bool):
            checks.append(_unsupported(
                f"header_checks[{index}].present 必须是布尔值", required=required
            ))
            continue
        if not evidence.messages:
            checks.append(_unavailable(
                "未采集到结构化 SIP 报文头，无法校验 header_checks",
                required=required,
            ))
            continue
        matched = [
            message for message in evidence.messages
            if _sip_header_message_matches(message, raw)
        ]
        selector = {
            key: raw[key]
            for key in ("direction", "method", "status_code")
            if key in raw and _text(raw[key])
        }
        if not matched:
            if evidence.truncated:
                checks.append(_unavailable(
                    f"SIP 报文已截断，无法确认是否包含满足 {selector} 的报文",
                    required=required,
                    reason="evidence_truncated",
                    header=header,
                ))
            else:
                checks.append(_failed(
                    f"未找到匹配的 SIP 报文以校验头域 {header}: selector={selector}",
                    header=header,
                    selector=selector,
                ))
            continue
        actual_values = [
            f"{name}={value}"
            for message in matched
            for name in names
            if (value := _sip_header_value(message, name)) is not None
        ]
        if any(_sip_header_check_satisfied(message, raw, names) for message in matched):
            checks.append(_passed(
                f"SIP 头域校验通过: {header}",
                header=names,
                selector=selector,
                actual_values=actual_values[:5],
            ))
        elif evidence.truncated:
            checks.append(_unavailable(
                f"SIP 报文已截断，无法排除被截断报文满足头域 {header}",
                required=required,
                reason="evidence_truncated",
                header=names,
                actual_values=actual_values[:5],
            ))
        else:
            checks.append(_failed(
                f"SIP 头域 {header} 不满足期望: selector={selector}, actual={actual_values[:5]}",
                header=names,
                selector=selector,
                expected={k: v for k, v in raw.items() if k != "header"},
                actual_values=actual_values[:5],
            ))
    return checks


def _verify_sip_absent_responses(
    require: dict[str, Any],
    evidence: _SipEvidence,
    *,
    required: bool,
) -> list[_Check]:
    raw = require.get("response_absent")
    if not isinstance(raw, (list, tuple, str, int)) or raw in ("", None):
        return [_unsupported("response_absent 必须是非空数组", required=required)]
    forbidden = [_token(item) for item in _as_list(raw) if _token(item)]
    if not forbidden:
        return [_unsupported("response_absent 必须是非空数组", required=required)]
    if not evidence.responses and not evidence.has_ordered_evidence:
        return [_unavailable("未采集到 SIP 响应码", required=required)]
    present = [code for code in forbidden if code in evidence.responses]
    if present:
        return [_failed(
            f"SIP 响应码不应出现: {', '.join(present)}",
            forbidden_response=forbidden,
            response_codes=evidence.responses,
        )]
    if evidence.truncated:
        return [_unavailable(
            "SIP 报文已截断，无法确认被禁响应码未出现",
            required=required,
            reason="evidence_truncated",
            forbidden_response=forbidden,
        )]
    return [_passed(
        "未出现被禁 SIP 响应码",
        forbidden_response=forbidden,
        response_codes=evidence.responses,
    )]


def _verify_sip(assertion: dict[str, Any], context: dict[str, Any], *, required: bool) -> list[_Check]:
    require = assertion.get("require") or {}
    sequence = assertion.get("require_sequence")
    transaction = assertion.get("transaction")
    if not isinstance(require, dict):
        return [_unsupported("sip_signal.require 必须是对象", required=required)]
    if transaction is not None:
        if not isinstance(transaction, dict) or not transaction:
            return [_unsupported("transaction 必须是非空对象", required=required)]
        unknown_transaction = sorted(set(transaction) - {"call_id", "cseq", "method", "direction"})
        if unknown_transaction:
            return [_unsupported(
                f"不支持的 transaction 字段: {', '.join(unknown_transaction)}",
                required=required,
            )]
    evidence = _sip_evidence(context, transaction=transaction)
    checks: list[_Check] = []

    if sequence is not None:
        if not isinstance(sequence, list) or not sequence:
            checks.append(_unsupported("require_sequence 必须是非空数组", required=required))
        else:
            expected = [_token(item) for item in sequence]
            if evidence.truncated:
                checks.append(_unavailable(
                    "SIP 结构化消息已截断，无法确认完整有序序列",
                    required=required,
                    reason="evidence_truncated",
                    response_codes=evidence.responses,
                ))
            elif not evidence.tokens:
                message = f"未采集到 SIP 信令证据{(': ' + evidence.error) if evidence.error else ''}"
                checks.append(_unavailable(message, required=required))
            elif not evidence.has_ordered_evidence and any(not re.fullmatch(r"[1-6]\d{2}", item) for item in expected):
                checks.append(_unavailable(
                    "仅有 SIP 响应码证据，缺少可验证有序序列的方法轨迹",
                    required=required,
                    response_codes=evidence.responses,
                ))
            else:
                missing = _subsequence(evidence.tokens, expected)
                if missing:
                    checks.append(_failed(
                        f"SIP 有序子序列不匹配，缺少: {', '.join(missing)}",
                        expected_sequence=expected,
                        detected_tokens=evidence.tokens,
                    ))
                else:
                    checks.append(_passed(
                        "SIP 有序子序列匹配",
                        expected_sequence=expected,
                        detected_tokens=evidence.tokens,
                    ))

    if "response" in require:
        expected_values = [_token(item) for item in _as_list(require.get("response"))]
        matched = any(value in evidence.responses for value in expected_values)
        if matched:
            checks.append(_passed("SIP 响应码匹配", response_codes=evidence.responses))
        elif evidence.truncated:
            checks.append(_unavailable(
                "SIP 结构化消息已截断，无法排除期望响应码出现在未采集部分",
                required=required,
                reason="evidence_truncated",
                expected_response=expected_values,
                response_codes=evidence.responses,
            ))
        elif not evidence.responses:
            checks.append(_unavailable("未采集到 SIP 响应码", required=required))
        else:
            checks.append(_failed(
                f"SIP 响应码不匹配: 期望 {expected_values}，实际 {evidence.responses}",
                expected_response=expected_values,
                response_codes=evidence.responses,
            ))

    if "final_status" in require:
        expected_status = _token(require.get("final_status"))
        if not expected_status:
            checks.append(_unsupported("final_status 不能为空", required=required))
        elif evidence.truncated:
            checks.append(_unavailable(
                "SIP 结构化消息已截断，无法确认最终状态",
                required=required,
                reason="evidence_truncated",
                final_status=evidence.final_status,
            ))
        elif not evidence.final_status:
            checks.append(_unavailable("未采集到 SIP 最终状态", required=required))
        elif evidence.final_status != expected_status:
            checks.append(_failed(
                f"SIP 最终状态不匹配: 期望 {expected_status}，实际 {evidence.final_status}",
                expected_final_status=expected_status,
                final_status=evidence.final_status,
            ))
        else:
            checks.append(_passed("SIP 最终状态匹配", final_status=evidence.final_status))

    if "invite_request_uri_equals" in require:
        expected_uri = _text(require.get("invite_request_uri_equals"))
        if not expected_uri:
            checks.append(_unsupported("invite_request_uri_equals 不能为空", required=required))
        elif not evidence.request_uris:
            checks.append(_unavailable("未采集到 INVITE Request-URI", required=required))
        else:
            expected_user = expected_uri.removeprefix("sip:").split("@", 1)[0].split(":", 1)[0]
            matched = any(
                uri == expected_uri
                or uri.removeprefix("sip:").split("@", 1)[0].split(":", 1)[0] == expected_user
                for uri in evidence.request_uris
            )
            if matched:
                checks.append(_passed("INVITE Request-URI 匹配", request_uris=evidence.request_uris))
            elif evidence.truncated:
                checks.append(_unavailable(
                    "SIP 结构化消息已截断，无法确认 INVITE Request-URI",
                    required=required,
                    reason="evidence_truncated",
                    request_uris=evidence.request_uris,
                ))
            else:
                checks.append(_failed(
                    f"INVITE Request-URI 不匹配: 期望 {expected_uri}，实际 {evidence.request_uris}",
                    expected_request_uri=expected_uri,
                    request_uris=evidence.request_uris,
                ))

    sdp_bodies = [
        _text(message.get("body"))
        for message in evidence.messages
        if _text(message.get("body")) and ("v=0" in _text(message.get("body")) or "m=" in _text(message.get("body")))
    ]
    if "sdp_contains" in require:
        expected_values = [_text(item) for item in _as_list(require.get("sdp_contains")) if _text(item)]
        if not expected_values:
            checks.append(_unsupported("sdp_contains 必须是非空字符串或数组", required=required))
        elif not sdp_bodies:
            checks.append(_unavailable("未采集到 SIP SDP 正文", required=required))
        else:
            combined = "\n".join(sdp_bodies)
            missing = [value for value in expected_values if value not in combined]
            if missing:
                if evidence.truncated:
                    checks.append(_unavailable(
                        f"SIP 消息已截断，无法确认 SDP 片段: {', '.join(missing)}",
                        required=required,
                        reason="evidence_truncated",
                    ))
                else:
                    checks.append(_failed(
                        f"SDP 缺少期望片段: {', '.join(missing)}",
                        expected_sdp_contains=expected_values,
                    ))
            else:
                checks.append(_passed("SDP 包含期望片段", expected_sdp_contains=expected_values))

    if "sdp_codecs" in require:
        expected_codecs = {_text(item).upper() for item in _as_list(require.get("sdp_codecs")) if _text(item)}
        if not expected_codecs:
            checks.append(_unsupported("sdp_codecs 必须是非空字符串或数组", required=required))
        elif not sdp_bodies:
            checks.append(_unavailable("未采集到 SIP SDP 正文", required=required))
        else:
            actual_codecs = {
                codec.upper()
                for body in sdp_bodies
                for codec in re.findall(r"a=rtpmap:\d+\s+([A-Za-z0-9-]+)", body, flags=re.IGNORECASE)
            }
            missing = sorted(expected_codecs - actual_codecs)
            if missing:
                if evidence.truncated:
                    checks.append(_unavailable(
                        f"SIP 消息已截断，无法确认 SDP 编码: {', '.join(missing)}",
                        required=required,
                        reason="evidence_truncated",
                    ))
                else:
                    checks.append(_failed(
                        f"SDP 缺少期望编码: {', '.join(missing)}",
                        expected_sdp_codecs=sorted(expected_codecs),
                        actual_sdp_codecs=sorted(actual_codecs),
                    ))
            else:
                checks.append(_passed(
                    "SDP 包含期望编码",
                    expected_sdp_codecs=sorted(expected_codecs),
                    actual_sdp_codecs=sorted(actual_codecs),
                ))

    if "response_absent" in require:
        checks.extend(_verify_sip_absent_responses(require, evidence, required=required))
    if "header_checks" in require:
        checks.extend(_verify_sip_header_checks(require, evidence, required=required))

    supported = {
        "response", "final_status", "invite_request_uri_equals", "sdp_contains", "sdp_codecs",
        "response_absent", "header_checks",
    }
    unknown = sorted(set(require) - supported)
    if unknown:
        checks.append(_unsupported(
            f"不支持的 sip_signal.require 字段: {', '.join(unknown)}",
            required=required,
        ))
    return checks


def _registered_value(status: dict[str, Any]) -> bool | None:
    for key in ("registered", "is_registered", "registration_status"):
        if key in status:
            value = _bool(status[key])
            if value is not None:
                return value
    value = _bool(status.get("status"))
    return value if value is not None else None


def _phone_statuses(context: dict[str, Any]) -> list[dict[str, Any]]:
    statuses: dict[str, dict[str, Any]] = {}

    def merge(status: Any, source: str) -> None:
        if not isinstance(status, dict) or not status:
            return
        ua_id = _text(status.get("ua_id") or status.get("extension") or status.get("number"))
        key = ua_id or f"{source}:{len(statuses)}"
        merged = dict(statuses.get(key) or {})
        merged.update(status)
        merged["ua_id"] = ua_id
        merged["evidence_source"] = source
        statuses[key] = merged

    for step in context.get("step_results") or []:
        if not isinstance(step, dict) or step.get("status") != "passed":
            continue
        data = _step_data(step)
        action = _text(step.get("action")).lower()
        if action == "register" and "registered" not in data:
            data = {**data, "registered": True}
        elif action == "unregister" and "registered" not in data:
            data = {**data, "registered": False}
        if "registered" in data or action in {"register", "unregister", "status"}:
            merge(data, "step_result")

    config = context.get("device_config") if isinstance(context.get("device_config"), dict) else {}
    for source in (context, config):
        merge(source.get("phone_status"), "phone_status")
        for status in _as_list(source.get("phone_status_list")):
            merge(status, "phone_status_list")
    return list(statuses.values())


def _dtmf_evidence(context: dict[str, Any]) -> tuple[bool, list[str]]:
    provided = False
    sequences: list[str] = []

    def add(value: Any) -> None:
        nonlocal provided
        provided = True
        sequences.append(_digits_text(value))

    config = context.get("device_config") if isinstance(context.get("device_config"), dict) else {}
    for source in (context, config):
        for key in ("dtmf_digits", "sent_digits", "dtmf_sent_digits"):
            if key in source:
                add(source[key])
    for step in context.get("step_results") or []:
        if not isinstance(step, dict) or step.get("status") != "passed":
            continue
        if _text(step.get("action")).lower() not in {"dtmf", "send_dtmf"}:
            continue
        data = _step_data(step)
        value = None
        for key in ("digits", "sent_digits", "dtmf_digits"):
            if key in data:
                value = data[key]
                break
        if value is None:
            params = step.get("params") if isinstance(step.get("params"), dict) else {}
            value = params.get("digits")
        add(value)

    by_ua: dict[str, str] = {}
    for events in (context.get("ua_signal_events") or {}).values():
        for event in _as_list(events):
            if not isinstance(event, dict) or _text(event.get("state")).lower() != "dtmf":
                continue
            ua_id = _text(event.get("ua_id")) or "unknown"
            by_ua[ua_id] = by_ua.get(ua_id, "") + _digits_text(event)
    for value in by_ua.values():
        add(value)
    return provided, sequences


def _verify_phone(assertion: dict[str, Any], context: dict[str, Any], *, required: bool) -> list[_Check]:
    require = assertion.get("require") or {}
    if not isinstance(require, dict):
        return [_unsupported("phone_status.require 必须是对象", required=required)]
    checks: list[_Check] = []
    if "registered" in require:
        expected = _bool(require.get("registered"))
        if expected is None:
            checks.append(_unsupported("registered 必须是布尔值", required=required))
        else:
            statuses = _phone_statuses(context)
            if not statuses:
                checks.append(_unavailable("未采集到话机注册状态", required=required))
            else:
                values = [_registered_value(status) for status in statuses]
                mismatched = [value for value in values if value is not None and value != expected]
                if mismatched:
                    checks.append(_failed(
                        f"话机注册状态不匹配: 期望 {expected}，实际 {mismatched}",
                        expected_registered=expected,
                        registered_values=values,
                    ))
                elif any(value is None for value in values):
                    checks.append(_unavailable(
                        "部分话机缺少可判读的注册状态",
                        required=required,
                        registered_values=values,
                    ))
                else:
                    checks.append(_passed("话机注册状态匹配", registered_values=values))

    if "dtmf_sent" in require:
        requested = require.get("dtmf_sent")
        expected = _text(context.get("expected_digits"))
        if isinstance(requested, dict):
            expected = _digits_text(requested.get("digits") or requested.get("expected_digits")) or expected
            requested = requested.get("sent", True)
        elif isinstance(requested, str) and requested.strip().lower() in {"true", "false"}:
            requested = requested.strip().lower() == "true"
        elif not isinstance(requested, bool):
            expected = _digits_text(requested) or expected
            requested = True
        if requested is False:
            provided, sequences = _dtmf_evidence(context)
            if not provided:
                checks.append(_unavailable("未采集到 DTMF 发送证据", required=required))
            elif any(sequences):
                checks.append(_failed("不应发送 DTMF，但检测到发送记录", sent_digits=sequences))
            else:
                checks.append(_passed("未检测到 DTMF 发送"))
        else:
            provided, sequences = _dtmf_evidence(context)
            if not provided:
                checks.append(_unavailable("未采集到 DTMF 发送证据", required=required))
            elif expected:
                if expected in sequences:
                    checks.append(_passed("DTMF 发送序列完整", expected_digits=expected, sent_digits=sequences))
                else:
                    checks.append(_failed(
                        f"DTMF 发送序列不完整: 期望 {expected}，实际 {sequences}",
                        expected_digits=expected,
                        sent_digits=sequences,
                    ))
            elif any(sequences):
                checks.append(_passed("检测到 DTMF 发送", sent_digits=sequences))
            else:
                checks.append(_failed("要求发送 DTMF，但实际序列为空", sent_digits=sequences))

    unknown = sorted(set(require) - {"registered", "dtmf_sent"})
    if unknown:
        checks.append(_unsupported(
            f"不支持的 phone_status.require 字段: {', '.join(unknown)}",
            required=required,
        ))
    return checks


def _rtp_count(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        count = value
    elif isinstance(value, float) and value.is_integer():
        count = int(value)
    else:
        text = _text(value)
        if not re.fullmatch(r"\d+", text):
            return None
        count = int(text)
    return count if count >= 0 else None


def _rtp_ratio(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        ratio = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(ratio) or not 0 <= ratio <= 1:
        return None
    return ratio


def _rtp_snapshots(context: dict[str, Any]) -> tuple[bool, list[dict[str, Any]], str | None]:
    """归一化执行器合并快照、按 UA 字典和快照列表。"""
    provided = "rtp_stats" in context or "pcap_stats" in context
    raw = context.get("rtp_stats") or context.get("pcap_stats")
    snapshots: list[dict[str, Any]] = []
    if isinstance(raw, dict):
        if any(field in raw for field in _RTP_COUNTER_FIELDS):
            snapshots = [raw]
        else:
            snapshots = [value for value in raw.values() if isinstance(value, dict)]
    elif isinstance(raw, list | tuple):
        snapshots = [value for value in raw if isinstance(value, dict)]
    error = _text(context.get("rtp_collection_error")) or None
    return provided, snapshots, error


def _verify_rtp(assertion: dict[str, Any], context: dict[str, Any], *, required: bool) -> list[_Check]:
    require = assertion.get("require") or {}
    if not isinstance(require, dict):
        return [_unsupported("rtp.require 必须是对象", required=required)]
    supported = {
        *_RTP_COUNTER_FIELDS,
        "min_packets_sent", "min_packets_received", "max_loss_ratio", "bidirectional",
    }
    unknown = sorted(set(require) - supported)
    if unknown:
        return [_unsupported(f"不支持的 rtp.require 字段: {', '.join(unknown)}", required=required)]
    if not require:
        return [_unsupported("rtp.require 不能为空", required=required)]

    expected_counts: dict[str, int] = {}
    for counter in (*_RTP_COUNTER_FIELDS, "min_packets_sent", "min_packets_received"):
        if counter not in require:
            continue
        expected = _rtp_count(require[counter])
        if expected is None:
            return [_unsupported(f"{counter} 必须是非负整数", required=required)]
        expected_counts[counter] = expected
    max_loss_ratio = None
    if "max_loss_ratio" in require:
        max_loss_ratio = _rtp_ratio(require["max_loss_ratio"])
        if max_loss_ratio is None:
            return [_unsupported("max_loss_ratio 必须是 0 到 1 之间的数值", required=required)]
    expected_bidirectional = None
    if "bidirectional" in require:
        expected_bidirectional = _bool(require["bidirectional"])
        if expected_bidirectional is None:
            return [_unsupported("bidirectional 必须是布尔值", required=required)]

    provided, snapshots, collection_error = _rtp_snapshots(context)
    if not provided or not snapshots:
        return [_unavailable(
            f"未采集到 RTP 统计数据{(': ' + collection_error) if collection_error else ''}",
            required=required,
            reason="collection_failed" if collection_error else "evidence_unavailable",
        )]

    needed_fields = {field for field in _RTP_COUNTER_FIELDS if field in require}
    if "min_packets_sent" in require:
        needed_fields.add("packets_sent")
    if "min_packets_received" in require:
        needed_fields.add("packets_received")
    if max_loss_ratio is not None:
        needed_fields.update(("packets_sent", "packets_lost"))
    if expected_bidirectional is not None:
        needed_fields.update(("packets_sent", "packets_received"))
    missing_fields: list[str] = []
    invalid_fields: list[str] = []
    for field in sorted(needed_fields):
        for snapshot in snapshots:
            if field not in snapshot:
                missing_fields.append(field)
            elif _rtp_count(snapshot[field]) is None:
                invalid_fields.append(field)
    if missing_fields or invalid_fields:
        unreadable = sorted(set(missing_fields + invalid_fields))
        return [_unavailable(
            f"RTP 统计数据缺少或无法判读字段: {', '.join(unreadable)}",
            required=required,
            missing_fields=sorted(set(missing_fields)),
            invalid_fields=sorted(set(invalid_fields)),
            snapshot_count=len(snapshots),
        )]

    # 与 TestExecutor._merge_rtp_snapshots 一致：按字段取最大值，避免同一媒体流重复累计。
    counters = {
        field: max(_rtp_count(snapshot[field]) for snapshot in snapshots)
        for field in _RTP_COUNTER_FIELDS if field in needed_fields
    }
    checks: list[_Check] = []
    for field in _RTP_COUNTER_FIELDS:
        if field not in require:
            continue
        actual = counters[field]
        expected = expected_counts[field]
        if actual != expected:
            checks.append(_failed(
                f"RTP {field} 不匹配: 期望 {expected}，实际 {actual}",
                field=field,
                expected=expected,
                actual=actual,
            ))
        else:
            checks.append(_passed(f"RTP {field} 匹配", field=field, actual=actual))
    for field, minimum_field in (
        ("packets_sent", "min_packets_sent"),
        ("packets_received", "min_packets_received"),
    ):
        if minimum_field not in require:
            continue
        actual = counters[field]
        expected = expected_counts[minimum_field]
        if actual < expected:
            checks.append(_failed(
                f"RTP {field} 不足: 期望至少 {expected}，实际 {actual}",
                field=field,
                expected_min=expected,
                actual=actual,
            ))
        else:
            checks.append(_passed(f"RTP {field} 满足最小值", field=field, actual=actual, expected_min=expected))

    if max_loss_ratio is not None:
        loss_ratios = [
            _rtp_count(snapshot["packets_lost"]) / sent
            for snapshot in snapshots
            if (sent := _rtp_count(snapshot["packets_sent"])) > 0
        ]
        if not loss_ratios:
            checks.append(_unavailable(
                "packets_sent 为 0，无法计算 RTP 丢包率",
                required=required,
                loss_ratio=None,
            ))
        else:
            loss_ratio = max(loss_ratios)
            if loss_ratio > max_loss_ratio:
                checks.append(_failed(
                    f"RTP 丢包率超阈值: 期望不超过 {max_loss_ratio:.2%}，实际 {loss_ratio:.2%}",
                    loss_ratio=loss_ratio,
                    max_loss_ratio=max_loss_ratio,
                ))
            else:
                checks.append(_passed(
                    "RTP 丢包率满足阈值",
                    loss_ratio=loss_ratio,
                    max_loss_ratio=max_loss_ratio,
                ))

    if expected_bidirectional is not None:
        bidirectional = counters["packets_sent"] > 0 and counters["packets_received"] > 0
        if bidirectional != expected_bidirectional:
            checks.append(_failed(
                f"RTP 双向状态不匹配: 期望 {expected_bidirectional}，实际 {bidirectional}",
                bidirectional=bidirectional,
                packets_sent=counters["packets_sent"],
                packets_received=counters["packets_received"],
            ))
        else:
            checks.append(_passed(
                "RTP 双向状态匹配",
                bidirectional=bidirectional,
                packets_sent=counters["packets_sent"],
                packets_received=counters["packets_received"],
            ))
    return checks


def _records(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    return []


def _cdr_evidence(context: dict[str, Any]) -> tuple[bool, list[dict[str, Any]]]:
    provided = False
    records: list[dict[str, Any]] = []
    config = context.get("device_config") if isinstance(context.get("device_config"), dict) else {}
    for source in (context, config):
        for key in ("cdr_list", "cdr_data", "cdr_records"):
            if key in source:
                provided = True
                records.extend(_records(source[key]))
    for step in context.get("step_results") or []:
        if not isinstance(step, dict):
            continue
        data = _step_data(step)
        for key in ("cdr_list", "cdr_data", "cdr_records"):
            if key in data:
                provided = True
                records.extend(_records(data[key]))
    return provided, records


def _record_number(record: dict[str, Any], kind: str) -> tuple[bool, str]:
    keys = ("caller", "calling_number", "from") if kind == "caller" else ("callee", "called_number", "to")
    for key in keys:
        if key in record:
            return True, _text(record[key])
    return False, ""


def _verify_cdr(assertion: dict[str, Any], context: dict[str, Any], *, required: bool) -> list[_Check]:
    require = assertion.get("require") or {}
    if not isinstance(require, dict):
        return [_unsupported("cdr.require 必须是对象", required=required)]
    unknown = sorted(set(require) - {"caller", "callee", "min_records"})
    if unknown:
        return [_unsupported(f"不支持的 cdr.require 字段: {', '.join(unknown)}", required=required)]
    minimum = require.get("min_records", 1)
    if not isinstance(minimum, int) or isinstance(minimum, bool) or minimum < 0:
        return [_unsupported("min_records 必须是非负整数", required=required)]
    provided, records = _cdr_evidence(context)
    if context.get("cdr_collection_error"):
        return [_unavailable(
            f"CDR 采集失败: {context['cdr_collection_error']}",
            required=required,
            reason="collection_failed",
        )]
    if not records:
        if not provided:
            return [_unavailable("未采集到 CDR 话单证据", required=required)]
        if minimum == 0 and not (require.get("caller") or require.get("callee")):
            return [_passed("CDR 条数满足 min_records=0", matched_records=0)]
        if context.get("call_completion_proven") is False:
            return [_unavailable("呼叫完成证据不足，CDR 可能尚未落库", required=required)]
        return [_failed(
            f"CDR 话单数量不足: 期望至少 {minimum} 条，实际 0 条",
            expected_min_records=minimum,
            matched_records=0,
        )]

    missing_fields: list[str] = []
    for kind in ("caller", "callee"):
        if kind in require and not any(_record_number(record, kind)[0] for record in records):
            missing_fields.append(kind)
    if missing_fields:
        return [_unavailable(
            f"CDR 记录缺少字段: {', '.join(missing_fields)}",
            required=required,
        )]

    matched: list[dict[str, Any]] = []
    for record in records:
        if all(
            _record_number(record, kind)[1] == _text(require[kind])
            for kind in ("caller", "callee") if kind in require
        ):
            matched.append(record)
    if len(matched) < minimum:
        return [_failed(
            f"CDR 匹配记录不足: 期望至少 {minimum} 条，实际 {len(matched)} 条",
            expected_min_records=minimum,
            matched_records=len(matched),
            caller=require.get("caller"),
            callee=require.get("callee"),
        )]
    return [_passed(
        f"CDR 断言匹配 {len(matched)} 条记录",
        matched_records=len(matched),
        caller=require.get("caller"),
        callee=require.get("callee"),
    )]


def _device_entries(context: dict[str, Any]) -> tuple[bool, list[dict[str, Any]]]:
    provided = False
    entries: list[dict[str, Any]] = []

    def add(number: Any, *, registered: Any = None, found: Any = None, source: str = "device_config") -> None:
        nonlocal provided
        number_text = _text(number)
        if not number_text:
            return
        provided = True
        entries.append({
            "number": number_text,
            "registered": _bool(registered),
            "found": _bool(found),
            "source": source,
        })

    def walk(value: Any, source: str) -> None:
        if isinstance(value, list):
            for item in value:
                if isinstance(item, str):
                    add(item, source=source)
                else:
                    walk(item, source)
            return
        if not isinstance(value, dict):
            return
        number = value.get("number") or value.get("num") or value.get("extension")
        if number and any(key in value for key in ("registered", "found", "status", "enabled", "ok")):
            add(
                number,
                registered=value.get("registered", value.get("enabled")),
                found=value.get("found", value.get("ok")),
                source=source,
            )
            return
        for key, item in value.items():
            if key in {"numbers", "num_list", "number_status", "number_registrations", "registrations", "statuses"}:
                walk(item, source)
            elif key.isdigit() and isinstance(item, bool | dict):
                walk({"number": key, **item} if isinstance(item, dict) else {"number": key, "registered": item}, source)

    for check in _as_list(context.get("device_config_checks")):
        if not isinstance(check, dict):
            continue
        number = check.get("number")
        registered = check.get("registered")
        found = check.get("found", check.get("ok"))
        if check.get("judge") == "number_registration" and registered is None:
            registered = found
        add(number, registered=registered, found=found, source="device_config_checks")

    for key in ("device_config_evidence", "number_registrations", "registrations", "device_status"):
        if key in context:
            walk(context[key], key)
    config = context.get("device_config") if isinstance(context.get("device_config"), dict) else {}
    if "number" in config and any(key in config for key in ("registered", "status", "enabled", "found")):
        walk(config, "device_config")
    for key in ("device_config_evidence", "number_registrations", "registrations", "device_status", "num_list"):
        if key in config:
            walk(config[key], f"device_config.{key}")
    for key in ("registered_numbers", "numbers"):
        for number in _as_list(config.get(key)):
            add(number, registered=True if key == "registered_numbers" else None, source=f"device_config.{key}")
    if "number" in context and any(key in context for key in ("registered", "status")):
        add(context["number"], registered=context.get("registered", context.get("status")), source="verify_context")
    for status in _phone_statuses(context):
        add(
            status.get("ua_id") or status.get("extension") or status.get("number"),
            registered=_registered_value(status),
            source="phone_status",
        )
    return provided, entries


def _verify_device_config(assertion: dict[str, Any], context: dict[str, Any], *, required: bool) -> list[_Check]:
    require = assertion.get("require") or {}
    if not isinstance(require, dict):
        return [_unsupported("device_config.require 必须是对象", required=required)]
    unknown = sorted(set(require) - {"number", "registered"})
    if unknown:
        return [_unsupported(
            f"不支持的 device_config.require 字段: {', '.join(unknown)}",
            required=required,
        )]
    if not require:
        return [_unsupported("device_config.require 不能为空", required=required)]
    provided, entries = _device_entries(context)
    number = _text(require.get("number"))
    relevant = [entry for entry in entries if not number or entry["number"] == number]
    if number and not relevant:
        if provided:
            return [_failed(f"设备配置中未找到号码 {number}", number=number)]
        return [_unavailable("未采集到设备配置/注册证据", required=required, number=number)]
    if not relevant:
        return [_unavailable("未采集到设备配置/注册证据", required=required)]
    if "registered" not in require:
        return [_passed("设备配置号码存在", number=number, matched_entries=relevant)]
    expected = _bool(require.get("registered"))
    if expected is None:
        return [_unsupported("registered 必须是布尔值", required=required)]
    registered_entries = [entry for entry in relevant if entry.get("registered") is not None]
    if not registered_entries:
        return [_unavailable(
            "设备配置证据缺少注册状态字段",
            required=required,
            registered_values=[],
        )]
    values = [entry.get("registered") for entry in registered_entries]
    if any(value is not None and value != expected for value in values):
        return [_failed(
            f"设备注册状态不匹配: 期望 {expected}，实际 {values}",
            expected_registered=expected,
            registered_values=values,
        )]
    if any(value is None for value in values):
        return [_unavailable(
            "设备配置证据缺少注册状态字段",
            required=required,
            registered_values=values,
        )]
    return [_passed("设备配置号码与注册状态匹配", number=number, registered_values=values)]


def _alarm_evidence(context: dict[str, Any]) -> tuple[bool, list[dict[str, Any]], Any, str | None]:
    provided = False
    alarms: list[dict[str, Any]] = []
    cleared = None
    config = context.get("device_config") if isinstance(context.get("device_config"), dict) else {}
    for source in (context, config):
        if "alarms" in source:
            provided = True
            alarms.extend(_records(source["alarms"]))
        if "alarm_cleared" in source:
            provided = True
            cleared = source["alarm_cleared"]
    for step in context.get("step_results") or []:
        if not isinstance(step, dict):
            continue
        data = _step_data(step)
        for key in ("alarms", "alarm_list"):
            if key in data:
                provided = True
                alarms.extend(_records(data[key]))
    error = _text(context.get("alarm_collection_error")) or None
    return provided, alarms, cleared, error


def _verify_alarm(assertion: dict[str, Any], context: dict[str, Any], *, required: bool) -> list[_Check]:
    require = assertion.get("require") or {}
    if not isinstance(require, dict):
        return [_unsupported("alarm.require 必须是对象", required=required)]
    unknown = sorted(set(require) - {"present", "exists", "type", "alarm_type", "min_records", "cleared", "active"})
    if unknown:
        return [_unsupported(f"不支持的 alarm.require 字段: {', '.join(unknown)}", required=required)]
    if not require:
        return [_unsupported("alarm.require 不能为空", required=required)]
    provided, alarms, cleared, error = _alarm_evidence(context)
    if not provided:
        return [_unavailable(
            f"未采集到告警证据{(': ' + error) if error else ''}",
            required=required,
            reason="collection_failed" if error else "evidence_unavailable",
        )]
    checks: list[_Check] = []
    expected_type = _text(require.get("type") or require.get("alarm_type")).upper()
    matching = [
        alarm for alarm in alarms
        if not expected_type or expected_type in _text(alarm.get("type")).upper()
        or expected_type in _text(alarm.get("message")).upper()
    ]
    minimum = require.get("min_records")
    if minimum is None:
        if expected_type:
            minimum = 1
        elif "present" in require:
            minimum = 1 if _bool(require.get("present")) is True else 0
        elif "exists" in require:
            minimum = 1 if _bool(require.get("exists")) is True else 0
        else:
            minimum = 0
    if not isinstance(minimum, int) or isinstance(minimum, bool) or minimum < 0:
        checks.append(_unsupported("min_records 必须是非负整数", required=required))
    elif len(matching) < minimum:
        checks.append(_failed(
            f"告警数量不足: 期望至少 {minimum} 条，实际 {len(matching)} 条",
            expected_type=expected_type or None,
            matched_records=len(matching),
        ))
    else:
        checks.append(_passed("告警断言匹配", matched_records=len(matching)))
    if "cleared" in require:
        expected = _bool(require.get("cleared"))
        actual = _bool(cleared)
        if expected is None:
            checks.append(_unsupported("cleared 必须是布尔值", required=required))
        elif actual is None:
            checks.append(_unavailable("未采集到告警清除状态", required=required))
        elif actual != expected:
            checks.append(_failed(f"告警清除状态不匹配: 期望 {expected}，实际 {actual}"))
        else:
            checks.append(_passed("告警清除状态匹配"))
    if "active" in require:
        expected = _bool(require.get("active"))
        actual = (not _bool(cleared)) if _bool(cleared) is not None else any(
            _bool(alarm.get("active")) is True for alarm in alarms
        )
        if expected is None:
            checks.append(_unsupported("active 必须是布尔值", required=required))
        elif actual != expected:
            checks.append(_failed(f"告警活跃状态不匹配: 期望 {expected}，实际 {actual}"))
        else:
            checks.append(_passed("告警活跃状态匹配"))
    return checks


def _web_snapshot(context: dict[str, Any]) -> tuple[bool, dict[str, Any], str | None]:
    snapshot = context.get("web_context") if isinstance(context.get("web_context"), dict) else {}
    merged = dict(snapshot)
    for key in ("http_status", "page_title", "title", "page_text", "body_text", "dom_elements", "session_valid", "url", "page_url"):
        if key in context:
            merged[key] = context[key]
    provided = any(key in merged for key in (
        "http_status", "page_title", "title", "page_text", "body_text", "dom_elements", "session_valid", "url", "page_url",
    ))
    return provided, merged, _text(context.get("web_collection_error")) or None


def _verify_web(assertion: dict[str, Any], context: dict[str, Any], *, required: bool) -> list[_Check]:
    require = assertion.get("require") or {}
    if not isinstance(require, dict):
        return [_unsupported("web.require 必须是对象", required=required)]
    supported = {"http_status", "status_code", "title", "page_title", "contains", "text_contains", "url_contains", "selector", "session_valid"}
    unknown = sorted(set(require) - supported)
    if unknown:
        return [_unsupported(f"不支持的 web.require 字段: {', '.join(unknown)}", required=required)]
    provided, snapshot, error = _web_snapshot(context)
    if not provided:
        return [_unavailable(
            f"未采集到 Web 证据{(': ' + error) if error else ''}",
            required=required,
            reason="collection_failed" if error else "evidence_unavailable",
        )]
    checks: list[_Check] = []
    for key in ("http_status", "status_code"):
        if key in require:
            actual = snapshot.get("http_status")
            if actual is None:
                checks.append(_unavailable("未采集到 HTTP 状态码", required=required))
            elif _text(actual) != _text(require[key]):
                checks.append(_failed(f"HTTP 状态码不匹配: 期望 {require[key]}，实际 {actual}"))
            else:
                checks.append(_passed("HTTP 状态码匹配"))
    for key in ("title", "page_title"):
        if key in require:
            actual = _text(snapshot.get("page_title") or snapshot.get("title"))
            if not actual:
                checks.append(_unavailable("未采集到页面标题", required=required))
            elif actual != _text(require[key]):
                checks.append(_failed(f"页面标题不匹配: 期望 {require[key]}，实际 {actual}"))
            else:
                checks.append(_passed("页面标题匹配"))
    page_text = _text(snapshot.get("page_text") or snapshot.get("body_text"))
    for key in ("contains", "text_contains"):
        if key in require:
            expected_values = [_text(item) for item in _as_list(require[key]) if _text(item)]
            missing = [item for item in expected_values if item not in page_text]
            if not page_text:
                checks.append(_unavailable("未采集到页面文本", required=required))
            elif missing:
                checks.append(_failed(f"页面文本缺少: {', '.join(missing)}"))
            else:
                checks.append(_passed("页面文本包含期望内容"))
    if "url_contains" in require:
        actual_url = _text(snapshot.get("page_url") or snapshot.get("url"))
        expected_url = _text(require["url_contains"])
        if not actual_url:
            checks.append(_unavailable("未采集到页面 URL", required=required))
        elif expected_url not in actual_url:
            checks.append(_failed(f"页面 URL 不包含 {expected_url}: {actual_url}"))
        else:
            checks.append(_passed("页面 URL 匹配"))
    if "selector" in require:
        selector = _text(require["selector"])
        elements = snapshot.get("dom_elements")
        if not isinstance(elements, list):
            checks.append(_unavailable("未采集到 DOM 元素证据", required=required))
        elif not any(isinstance(item, dict) and item.get("found") and item.get("selector") == selector for item in elements):
            checks.append(_failed(f"DOM 元素未找到: {selector}"))
        else:
            checks.append(_passed("DOM 元素存在"))
    if "session_valid" in require:
        expected = _bool(require["session_valid"])
        actual = _bool(snapshot.get("session_valid"))
        if expected is None:
            checks.append(_unsupported("session_valid 必须是布尔值", required=required))
        elif actual is None:
            checks.append(_unavailable("未采集到 Session 状态", required=required))
        elif actual != expected:
            checks.append(_failed(f"Session 状态不匹配: 期望 {expected}，实际 {actual}"))
        else:
            checks.append(_passed("Session 状态匹配"))
    return checks


def _ssh_evidence(context: dict[str, Any]) -> tuple[bool, str, str, Any, str | None]:
    provided = "ssh_output" in context
    output = _text(context.get("ssh_output"))
    exit_code = context.get("ssh_exit_code")
    command = _text(context.get("ssh_command"))
    for step in context.get("step_results") or []:
        if not isinstance(step, dict) or _text(step.get("action")).lower() not in {"ssh", "execute"}:
            continue
        data = _step_data(step)
        if "stdout" in data or "exit_code" in data:
            provided = True
            output = "\n---\n".join(filter(None, (output, _text(data.get("stdout")))))
            command = _text(data.get("command")) or command
            if "exit_code" in data:
                exit_code = data["exit_code"]
    return provided, output, command, exit_code, _text(context.get("ssh_collection_error")) or None


def _step_data(step: dict[str, Any]) -> dict[str, Any]:
    data = step.get("data")
    if not isinstance(data, dict):
        data = step.get("result")
    return data if isinstance(data, dict) else {}


def _step_lookup(step: dict[str, Any], path: str) -> Any:
    """在步骤结果的 data/result 中按点路径取值；缺失返回 ``None``。"""
    current: Any = _step_data(step)
    for part in str(path or "").split("."):
        if not part:
            continue
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _step_matches(step: dict[str, Any], target: str, action: str) -> bool:
    if action and _text(step.get("action")) != action:
        return False
    if not target:
        return True
    name = _text(step.get("step"))
    node_id = _text(step.get("node_id"))
    return target in {name, node_id} or target in name


def _verify_step_result(
    assertion: dict[str, Any], context: dict[str, Any], *, required: bool
) -> list[_Check]:
    """按步骤结果判定（配置页/通用页面方法的返回值）。

    断言字段：
    - ``step``：步骤名、节点 id 或名称子串（可选；空=任意步骤）；
    - ``action``：动作过滤（可选，如 ``web_sub``）；
    - ``require.status``：期望步骤状态，默认 ``passed``；
    - ``require.fields``：``{点路径: 期望值}`` 精确匹配（bool 归一化）；
    - ``require.contains``：``{点路径: 子串}``；
    - ``require.min`` / ``require.max``：``{点路径: 数值}``。
    """
    require = assertion.get("require") or {}
    if not isinstance(require, dict):
        return [_unsupported("step_result.require 必须是对象", required=required)]
    supported = {"step", "action", "status", "fields", "contains", "min", "max"}
    unknown = sorted(set(require) - supported)
    if unknown:
        return [_unsupported(
            f"不支持的 step_result.require 字段: {', '.join(unknown)}", required=required
        )]

    target = _text(assertion.get("step") or require.get("step"))
    action = _text(assertion.get("action") or require.get("action"))
    steps = [
        step for step in _as_list(context.get("step_results"))
        if isinstance(step, dict) and _step_matches(step, target, action)
    ]
    if not steps:
        return [_unavailable(
            f"未找到匹配的步骤结果（step={target or '*'}, action={action or '*'}）",
            required=required,
            reason="evidence_unavailable",
        )]

    checks: list[_Check] = []
    expected_status = _text(require.get("status") or "passed")
    statuses = [_text(step.get("status")) for step in steps]
    if any(status != expected_status for status in statuses):
        checks.append(_failed(
            f"步骤状态不匹配: 期望 {expected_status}，实际 {', '.join(statuses)}",
            steps=[_text(step.get("step")) for step in steps],
        ))

    fields = require.get("fields") or {}
    if fields and not isinstance(fields, dict):
        checks.append(_unsupported("step_result.require.fields 必须是对象", required=required))
    elif isinstance(fields, dict):
        for path, expected in fields.items():
            values = [_step_lookup(step, str(path)) for step in steps]
            mismatched = [
                value for value in values
                if not _value_equals(value, expected)
            ]
            if mismatched:
                checks.append(_failed(
                    f"步骤字段 {path} 不匹配: 期望 {expected!r}，实际 {mismatched!r}",
                    field=str(path),
                ))
            else:
                checks.append(_passed(f"步骤字段 {path} 匹配"))

    contains = require.get("contains") or {}
    if contains and not isinstance(contains, dict):
        checks.append(_unsupported("step_result.require.contains 必须是对象", required=required))
    elif isinstance(contains, dict):
        for path, needle in contains.items():
            text = _text(needle)
            values = [_text(_step_lookup(step, str(path))) for step in steps]
            missing = [value for value in values if text not in value]
            if missing:
                checks.append(_failed(
                    f"步骤字段 {path} 未包含 {text!r}: {missing!r}", field=str(path)
                ))
            else:
                checks.append(_passed(f"步骤字段 {path} 包含期望内容"))

    for key, comparator in (("min", _min_ok), ("max", _max_ok)):
        limits = require.get(key) or {}
        if limits and not isinstance(limits, dict):
            checks.append(_unsupported(
                f"step_result.require.{key} 必须是对象", required=required
            ))
            continue
        if not isinstance(limits, dict):
            continue
        for path, expected in limits.items():
            values = [_step_lookup(step, str(path)) for step in steps]
            bad = [
                value for value in values
                if not comparator(value, expected)
            ]
            if bad:
                checks.append(_failed(
                    f"步骤字段 {path} 不满足 {key}={expected}: {bad!r}", field=str(path)
                ))
            else:
                checks.append(_passed(f"步骤字段 {path} 满足 {key}={expected}"))

    if not checks:
        checks.append(_passed("步骤结果存在且状态匹配"))
    return checks


def _value_equals(actual: Any, expected: Any) -> bool:
    if isinstance(expected, bool):
        actual_bool = _bool(actual)
        return actual_bool is not None and actual_bool == expected
    if expected is None:
        return actual is None
    return _text(actual) == _text(expected)


def _min_ok(actual: Any, expected: Any) -> bool:
    try:
        return float(actual) >= float(expected)
    except (TypeError, ValueError):
        return False


def _max_ok(actual: Any, expected: Any) -> bool:
    try:
        return float(actual) <= float(expected)
    except (TypeError, ValueError):
        return False


_CAPACITY_ACTIONS = {"capacity_load", "capacity", "run_capacity_load"}


def _capacity_metrics(context: dict[str, Any]) -> list[dict[str, Any]]:
    """收集容量负载步骤的 metrics（插件返回 ``data.metrics``）。"""
    entries: list[dict[str, Any]] = []
    for step in context.get("step_results") or []:
        if not isinstance(step, dict):
            continue
        if _text(step.get("action")).lower() not in _CAPACITY_ACTIONS:
            continue
        data = _step_data(step)
        metrics = data.get("metrics")
        if isinstance(metrics, dict) and metrics:
            entries.append(metrics)
        elif any(key in data for key in ("attempted", "completed", "failed")):
            entries.append(data)
    return entries


def _capacity_verdict_matches(actual: Any, expected: str) -> bool:
    actual_text = _text(actual).upper()
    expected_text = _text(expected).upper()
    if expected_text == "PASS":
        # PASS_WITH_WARN 是 CDR 双库全通、但 sipp 统计有假象时的既有判定；
        # 容量门禁按“已接通”接受，但保留在 message 中。
        return actual_text in {"PASS", "PASS_WITH_WARN"}
    return actual_text == expected_text


def _verify_capacity(assertion: dict[str, Any], context: dict[str, Any], *, required: bool) -> list[_Check]:
    require = assertion.get("require") or {}
    if not isinstance(require, dict):
        return [_unsupported("capacity.require 必须是对象", required=required)]
    supported = {"min_completed", "max_failed", "min_success_rate", "verdict"}
    unknown = sorted(set(require) - supported)
    if unknown:
        return [_unsupported(f"不支持的 capacity.require 字段: {', '.join(unknown)}", required=required)]
    if not require:
        return [_unsupported("capacity.require 不能为空", required=required)]

    entries = _capacity_metrics(context)
    if not entries:
        return [_unavailable("未采集到容量负载 metrics", required=required)]

    attempted = sum(int(entry.get("attempted") or 0) for entry in entries)
    completed = sum(int(entry.get("completed") or 0) for entry in entries)
    failed = sum(int(entry.get("failed") or 0) for entry in entries)
    success_rate = (completed / attempted) if attempted else 0.0
    checks: list[_Check] = []

    if "verdict" in require:
        expected = _text(require["verdict"])
        bad = [
            _text(entry.get("verdict"))
            for entry in entries
            if not _capacity_verdict_matches(entry.get("verdict"), expected)
        ]
        if bad:
            checks.append(_failed(
                f"容量负载判定不匹配: 期望 {expected}，实际 {bad}",
                expected_verdict=expected,
                actual_verdicts=[_text(entry.get("verdict")) for entry in entries],
            ))
        else:
            checks.append(_passed(
                "容量负载判定匹配",
                verdicts=[_text(entry.get("verdict")) for entry in entries],
            ))

    for key, actual, comparator in (
        ("min_completed", completed, lambda a, e: a >= e),
        ("max_failed", failed, lambda a, e: a <= e),
        ("min_success_rate", success_rate, lambda a, e: a >= e),
    ):
        if key not in require:
            continue
        try:
            expected = float(require[key])
        except (TypeError, ValueError):
            checks.append(_unsupported(f"{key} 必须是数值", required=required))
            continue
        if comparator(actual, expected):
            checks.append(_passed(
                f"容量指标 {key} 满足",
                actual=actual, expected=expected,
                attempted=attempted, completed=completed, failed=failed,
            ))
        else:
            checks.append(_failed(
                f"容量指标 {key} 不满足: 期望 {expected}，实际 {actual}",
                actual=actual, expected=expected,
                attempted=attempted, completed=completed, failed=failed,
                success_rate=round(success_rate, 6),
            ))
    return checks


def _verify_ssh(assertion: dict[str, Any], context: dict[str, Any], *, required: bool) -> list[_Check]:
    require = assertion.get("require") or {}
    if not isinstance(require, dict):
        return [_unsupported("ssh.require 必须是对象", required=required)]
    supported = {"contains", "output_contains", "pattern", "regex", "exit_code", "command_contains"}
    unknown = sorted(set(require) - supported)
    if unknown:
        return [_unsupported(f"不支持的 ssh.require 字段: {', '.join(unknown)}", required=required)]
    provided, output, command, exit_code, error = _ssh_evidence(context)
    if not provided:
        return [_unavailable(
            f"未采集到 SSH 证据{(': ' + error) if error else ''}",
            required=required,
            reason="collection_failed" if error else "evidence_unavailable",
        )]
    checks: list[_Check] = []
    for key in ("contains", "output_contains"):
        if key in require:
            expected_values = [_text(item) for item in _as_list(require[key]) if _text(item)]
            missing = [item for item in expected_values if item not in output]
            if missing:
                checks.append(_failed(f"SSH 输出缺少: {', '.join(missing)}"))
            else:
                checks.append(_passed("SSH 输出包含期望内容"))
    for key in ("pattern", "regex"):
        if key in require:
            patterns = [_text(item) for item in _as_list(require[key]) if _text(item)]
            try:
                missing = [pattern for pattern in patterns if not re.search(pattern, output, re.IGNORECASE | re.MULTILINE)]
            except re.error as exc:
                checks.append(_unsupported(f"SSH 正则无效: {exc}", required=required))
            else:
                if missing:
                    checks.append(_failed(f"SSH 输出未匹配正则: {', '.join(missing)}"))
                else:
                    checks.append(_passed("SSH 输出匹配正则"))
    if "exit_code" in require:
        if exit_code is None:
            checks.append(_unavailable("未采集到 SSH 退出码", required=required))
        elif _text(exit_code) != _text(require["exit_code"]):
            checks.append(_failed(f"SSH 退出码不匹配: 期望 {require['exit_code']}，实际 {exit_code}"))
        else:
            checks.append(_passed("SSH 退出码匹配"))
    if "command_contains" in require:
        expected = _text(require["command_contains"])
        if expected not in command:
            checks.append(_failed(f"SSH 命令不包含 {expected}"))
        else:
            checks.append(_passed("SSH 命令匹配"))
    return checks


class AssertionEngine:
    """执行 case-spec-v2 的 assertions，并保留 required/optional 元数据。"""

    def evaluate(self, spec: dict[str, Any], context: dict[str, Any]) -> list[VerifyResult]:
        if not isinstance(spec, dict):
            return []
        evidence = spec.get("evidence") if isinstance(spec.get("evidence"), dict) else {}
        required_ids = {_text(item) for item in _as_list(evidence.get("required")) if _text(item)}
        optional_ids = {_text(item) for item in _as_list(evidence.get("optional")) if _text(item)}
        assertions = [item for item in _as_list(spec.get("assertions")) if isinstance(item, dict)]
        results: list[VerifyResult] = []
        seen: set[str] = set()

        for assertion in assertions:
            assertion_id = _text(assertion.get("id"))
            if assertion_id and assertion_id in seen:
                continue
            if assertion_id:
                seen.add(assertion_id)
            required = assertion_id in required_ids
            declared = required or assertion_id in optional_ids
            if not declared:
                results.append(VerifyResult(
                    status="skipped",
                    verifier=f"assertion:{assertion_id or 'unknown'}",
                    message="断言未在 evidence.required/optional 中声明，跳过",
                    details={
                        "assertion_id": assertion_id or "unknown",
                        "assertion_type": _text(assertion.get("type")) or "unknown",
                        "required": False,
                        "reason": "not_declared",
                    },
                ))
                continue
            resolved = _resolve(assertion, spec)
            assertion_type = _text(resolved.get("type")).lower()
            if assertion_type not in _SUPPORTED_TYPES:
                result = _finish(
                    resolved,
                    required=required,
                    checks=[_unsupported(
                        f"不支持的断言类型: {assertion_type or 'unknown'}",
                        required=required,
                    )],
                    success_message="断言通过",
                )
            else:
                handlers = {
                    "sip_signal": _verify_sip,
                    "phone_status": _verify_phone,
                    "cdr": _verify_cdr,
                    "rtp": _verify_rtp,
                    "device_config": _verify_device_config,
                    "alarm": _verify_alarm,
                    "web": _verify_web,
                    "ssh": _verify_ssh,
                    "step_result": _verify_step_result,
                    "capacity": _verify_capacity,
                }
                checks = handlers[assertion_type](resolved, context, required=required)
                result = _finish(
                    resolved,
                    required=required,
                    checks=checks,
                    success_message=f"{assertion_type} 断言通过",
                )
            results.append(result)

        for assertion_id in sorted((required_ids | optional_ids) - seen):
            results.append(_missing_assertion(
                assertion_id,
                required=assertion_id in required_ids,
            ))
        return results


def evaluate_assertions(spec: dict[str, Any], context: dict[str, Any]) -> list[VerifyResult]:
    """无状态调用入口，便于验证器/测试复用。"""
    return AssertionEngine().evaluate(spec, context)
