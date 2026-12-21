"""
验证器基类
所有验证器继承此基类，实现 verify 方法
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Iterable, Iterator, Literal

_CALL_STATES = frozenset({"calling", "incoming", "early", "connecting", "confirmed"})
_DEFAULT_CALL_ACTIONS = frozenset({"call"})


def context_actions(context: dict[str, Any]) -> set[str]:
    """declared_actions + step_results[].action，统一小写去空。"""
    actions = {
        str(action).strip().lower()
        for action in context.get("declared_actions", []) or []
        if action
    }
    actions.update(
        str(step.get("action") or "").strip().lower()
        for step in context.get("step_results", []) or []
        if isinstance(step, dict)
    )
    return actions


def iter_step_events(context: dict[str, Any]) -> Iterator[dict]:
    """遍历 step_results[].data.signal_events 中的字典事件。"""
    for step in context.get("step_results", []) or []:
        if not isinstance(step, dict):
            continue
        data = step.get("data") or step.get("result") or {}
        events = data.get("signal_events") if isinstance(data, dict) else None
        if isinstance(events, list):
            yield from (event for event in events if isinstance(event, dict))


def phone_statuses(context: dict[str, Any]) -> list[dict]:
    """合并 phone_status_list 与单个 phone_status（只保留非空字典）。"""
    statuses = [status for status in context.get("phone_status_list") or [] if isinstance(status, dict)]
    status = context.get("phone_status")
    if isinstance(status, dict):
        statuses.append(status)
    return statuses


def has_call_evidence(
    context: dict[str, Any],
    *,
    call_actions: Iterable[str] = _DEFAULT_CALL_ACTIONS,
) -> bool:
    """是否存在真实呼叫证据（显式标记 / 呼叫动作 / 信令事件 / 话机状态）。"""
    if "call_evidence" in context:
        return bool(context["call_evidence"])
    actions = context_actions(context)
    if context.get("last_call_id") or set(call_actions) & actions:
        return True
    if any(
        str(event.get("state") or "").lower() in _CALL_STATES
        or str(event.get("sip_method") or "").upper() == "INVITE"
        for event in iter_step_events(context)
    ):
        return True
    return any(
        status.get("call_id")
        or str(status.get("call_state") or "").lower() in _CALL_STATES
        for status in phone_statuses(context)
    )


@dataclass
class VerifyResult:
    """验证结果"""

    status: Literal["passed", "failed", "skipped", "inconclusive"]
    verifier: str
    message: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    # 向后兼容：构造时允许传入 passed=，映射为 status。
    # 例：VerifyResult(passed=True, ...) 等价于 VerifyResult(status="passed", ...)
    def __init__(self, status="passed", verifier="", message="", details=None, *, passed=None):
        if passed is not None:
            status = "passed" if passed else "failed"
        if details is None:
            details = {}
        self.status = status
        self.verifier = verifier
        self.message = message
        self.details = details

    @property
    def passed(self) -> bool:
        return self.status == "passed"


class BaseVerifier(ABC):
    """验证器基类"""

    name: str = "base"

    def _result(
        self,
        status: Literal["passed", "failed", "skipped", "inconclusive"],
        message: str = "",
        details: dict[str, Any] | None = None,
    ) -> VerifyResult:
        return VerifyResult(status=status, verifier=self.name, message=message, details=details)

    def _skip(
        self,
        message: str,
        *,
        reason: str | None = None,
        error: object | None = None,
        **details: Any,
    ) -> VerifyResult:
        if reason is not None:
            details["reason"] = reason
        if error is not None:
            details["error"] = str(error)
        return self._result("skipped", message, details)

    def _fail(self, message: str, **details: Any) -> VerifyResult:
        return self._result("failed", message, details)

    def _inconclusive(self, message: str, **details: Any) -> VerifyResult:
        return self._result("inconclusive", message, details)

    @abstractmethod
    async def verify(self, context: dict[str, Any], policy: str = "strict") -> VerifyResult:
        """
        执行验证

        Args:
            context: 验证上下文，包含:
                - test_case: 测试用例对象
                - execution_result: 执行结果数据
                - verify_points: 验证点描述
                - caller_number: 主叫号码
                - callee_number: 被叫号码
                - 其他插件返回的数据
            policy: 验证策略，"strict" 或 "lenient"

        Returns:
            VerifyResult
        """
        ...
