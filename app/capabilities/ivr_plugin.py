"""
IVR 菜单检测插件

覆盖 F701-F704 自动总机（AA）测试需求：
- F701: IVR 欢迎语播放检测
- F702: IVR 按键路由（DTMF 选项转分机）
- F703: IVR 超时回主菜单
- F704: IVR 无效按键回主菜单

实现方式：复用 SipTerminalPlugin 的 register/call/dtmf/hangup 能力，
通过发起呼叫到 IVR 入口号码、发送 DTMF 选项、采集信令事件与媒体状态，
验证 IVR 行为是否符合预期。

F702-F704 采用 fail-closed 判定：CONFIRMED 只能证明呼叫建立，不能证明
路由或菜单行为。判定只接受本次呼叫中由 SIP peer 返回的以下证据：
- ``dtmf`` 动作返回 ``status=sent`` 且 ``digits`` 与请求完全一致；
- 信令事件中的目标分机与 ``target_extension`` 完全一致；
- 信令事件明确包含 timeout / invalid_key 以及 returned_to_menu / main_menu。

调用方传入的 evidence 字段不会参与判定。每次呼叫前必须成功清理旧信令，
避免上一通呼叫的 evidence 造成假通过。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

from app.capabilities.base_plugin import BasePlugin
from app.config import setting_or

logger = logging.getLogger(__name__)

_DTMF_SUCCESS_STATUSES = {"sent", "success", "succeeded", "ok", "dtmf_sent"}
_FAILURE_STATUSES = {"failed", "failure", "error", "unsupported", "cancelled", "canceled"}
_ROUTE_EVENTS = {"transfer", "transferred", "route", "routed", "route_completed", "redirect", "redirected", "refer"}
_MENU_RETURN_EVENTS = {"returned_to_menu", "returned_to_main_menu", "main_menu", "menu_returned", "menu_restored", "menu"}
_TIMEOUT_EVENTS = {"timeout", "timed_out", "ivr_timeout", "menu_timeout", "no_input", "ivr_no_input"}
_INVALID_KEY_EVENTS = {"invalid_key", "invalid_dtmf", "invalid_input"}


def _normalise(value: Any) -> str:
    return str(value or "").strip().lower().replace("-", "_").replace(" ", "_")


def _event_tokens(event: dict) -> set[str]:
    return {
        _normalise(event.get(key))
        for key in ("event", "type", "method", "reason", "result", "status", "action")
        if event.get(key) is not None
    }


def _event_succeeded(event: dict) -> bool:
    status = _normalise(event.get("status"))
    if status in _FAILURE_STATUSES:
        return False
    if event.get("success") is False or event.get("passed") is False:
        return False
    return True


def _extension_from_target(value: Any) -> str:
    """提取 SIP URI 的 user 部分，避免 2002 误匹配 20020。"""
    text = str(value or "").strip().strip("<>")
    if ";" in text:
        text = text.split(";", 1)[0]
    if text.lower().startswith(("sip:", "sips:")):
        text = text.split(":", 1)[1]
    if "@" in text:
        text = text.split("@", 1)[0]
    return text.strip()


def _event_for_call(event: Any, call_id: str) -> bool:
    if not isinstance(event, dict):
        return False
    event_call_id = event.get("call_id")
    # 当前 SipCall.signal_events 不携带 call_id；调用前已清空事件，因此允许无 ID。
    return not event_call_id or str(event_call_id) == call_id


def _extract_events(result: Any) -> list[dict]:
    if isinstance(result, dict):
        events = result.get("signal_events", result.get("events", []))
    elif isinstance(result, list):
        events = result
    else:
        events = []
    return [event for event in events if isinstance(event, dict)] if isinstance(events, list) else []


def _merge_events(*event_lists: list[dict]) -> list[dict]:
    merged: list[dict] = []
    for events in event_lists:
        for event in events:
            if event not in merged:
                merged.append(event)
    return merged


def _dtmf_receipt_is_valid(result: Any, digits: str) -> bool:
    if not isinstance(result, dict):
        return False
    status = _normalise(result.get("status"))
    return (
        status in _DTMF_SUCCESS_STATUSES
        and str(result.get("digits", "")) == str(digits)
        and result.get("success") is not False
    )


def _route_event_matches(event: dict, target_extension: str) -> bool:
    expected_extension = str(target_extension or "").strip()
    if not expected_extension or not _event_succeeded(event):
        return False
    target = next(
        (
            event.get(key)
            for key in (
                "target_extension",
                "target",
                "to_uri",
                "extension",
                "destination",
                "remote_target",
                "route_target",
                "transfer_target",
                "called_number",
            )
            if event.get(key) is not None
        ),
        None,
    )
    if _extension_from_target(target) != expected_extension:
        return False
    tokens = _event_tokens(event)
    return bool(tokens & _ROUTE_EVENTS)


def _menu_returned(event: dict) -> bool:
    if any(event.get(key) is True for key in ("returned_to_menu", "main_menu", "menu_returned", "menu_restored")):
        return True
    return bool(_event_tokens(event) & _MENU_RETURN_EVENTS)


def _timeout_event_matches(event: dict) -> bool:
    return _event_succeeded(event) and bool(_event_tokens(event) & _TIMEOUT_EVENTS) and _menu_returned(event)


def _invalid_key_event_matches(event: dict, invalid_key: str) -> bool:
    if not _event_succeeded(event) or not (_event_tokens(event) & _INVALID_KEY_EVENTS):
        return False
    event_key = event.get("digits", event.get("key", event.get("digit", event.get("invalid_key"))))
    return (event_key is None or str(event_key) == str(invalid_key)) and _menu_returned(event)


class IvrPlugin(BasePlugin):
    """IVR 自动总机菜单检测插件（F701-F704）。

    依赖 SipTerminalPlugin 提供 SIP 注册/呼叫/DTMF 能力，
    本插件负责 IVR 测试编排与结果断言。
    """

    def __init__(self):
        self._sip_plugin: Optional[Any] = None

    @property
    def name(self) -> str:
        return "IvrPlugin"

    @property
    def description(self) -> str:
        return "IVR 自动总机检测：欢迎语、按键路由、超时、无效按键（F701-F704）"

    @property
    def supported_domains(self) -> list[str]:
        return ["ivr"]

    @property
    def supported_actions(self) -> list[str]:
        return [
            "check_welcome",
            "check_dtmf_routing",
            "check_timeout",
            "check_invalid_key",
        ]

    async def setup(self, **kwargs):
        """初始化：从注册表获取 SipTerminalPlugin 引用"""
        registry = kwargs.get("registry")
        if registry is not None:
            self._sip_plugin = registry.get("SipTerminal")
        logger.info("IvrPlugin: Initialized")

    async def teardown(self):
        pass

    def _ensure_sip(self):
        if self._sip_plugin is None:
            # setup 未传 registry 时，从注册时注入的查找器获取（不反向导入 engine）
            self._sip_plugin = self._get_peer("SipTerminal")
        if self._sip_plugin is None:
            raise RuntimeError("SipTerminalPlugin not available, IVR test cannot proceed")

    async def execute(self, action: str, **kwargs) -> Any:
        handlers = {
            "check_welcome": self._check_welcome,
            "check_dtmf_routing": self._check_dtmf_routing,
            "check_timeout": self._check_timeout,
            "check_invalid_key": self._check_invalid_key,
        }
        handler = handlers.get(action)
        if not handler:
            raise ValueError(f"Unsupported action: {action}. Supported: {self.supported_actions}")
        return await handler(**kwargs)

    async def _start_call(self, ua_id: str, ivr_number: str, registrar: str) -> tuple[str | None, str | None]:
        """清理旧事件并发起呼叫；无法隔离本次呼叫时 fail-closed。"""
        try:
            cleared = await self._sip_plugin.execute("clear_signal_events", ua_id=ua_id)
        except Exception as exc:
            return None, f"Unable to clear stale signal events: {exc}"
        clear_status = _normalise(cleared.get("status")) if isinstance(cleared, dict) else ""
        clear_receipt = isinstance(cleared, dict) and (
            isinstance(cleared.get("cleared"), int)
            or cleared.get("success") is True
            or clear_status in {"ok", "success", "cleared"}
        )
        if not clear_receipt or clear_status in _FAILURE_STATUSES:
            return None, "Unable to clear stale signal events: peer returned no positive clear receipt"

        to_uri = f"sip:{ivr_number}@{registrar}"
        try:
            call_result = await self._sip_plugin.execute("call", from_ua=ua_id, to_uri=to_uri)
        except Exception as exc:
            return None, f"IVR call failed: {exc}"
        if not isinstance(call_result, dict) or _normalise(call_result.get("status")) in _FAILURE_STATUSES:
            return None, "IVR call failed: peer returned no successful call result"
        call_id = call_result.get("call_id")
        if not call_id:
            return None, "IVR call returned no call_id; evidence cannot be isolated to this call"
        return str(call_id), None

    async def _collect_events(self, ua_id: str) -> tuple[list[dict], str | None]:
        try:
            result = await self._sip_plugin.execute("get_signal_events", ua_id=ua_id)
            return _extract_events(result), None
        except Exception as exc:
            logger.warning("get_signal_events failed: %s", exc)
            return [], str(exc)

    async def _hangup_and_collect(
        self, ua_id: str, call_id: str, events: list[dict]
    ) -> tuple[list[dict], str | None]:
        cleanup_error = None
        try:
            hangup_result = await self._sip_plugin.execute("hangup", ua_id=ua_id)
            events = _merge_events(events, _extract_events(hangup_result))
        except Exception as exc:
            cleanup_error = str(exc)
            logger.warning("IVR hangup failed: %s", exc)
        return [event for event in events if _event_for_call(event, call_id)], cleanup_error

    @staticmethod
    def _failure_result(
        base: dict,
        result_key: str,
        message: str,
        *,
        signal_events: list[dict] | None = None,
        missing_evidence: list[str] | None = None,
        evidence_error: str | None = None,
        cleanup_error: str | None = None,
    ) -> dict:
        result = {
            **base,
            result_key: False,
            "status": "failed",
            "message": message,
            "signal_events": signal_events or [],
            "evidence": [],
            "missing_evidence": missing_evidence or [],
        }
        if evidence_error:
            result["evidence_error"] = evidence_error
        if cleanup_error:
            result["cleanup_error"] = cleanup_error
        return result

    async def _check_welcome(
        self,
        ua_id: str,
        ivr_number: str,
        registrar: str,
        password: str | None = None,
        wait_seconds: float = 3.0,
        **kwargs,
    ) -> dict:
        """F701: 检测 IVR 欢迎语播放。

        流程：注册 UA → 呼叫 IVR 号码 → 等待媒体建立 → 挂断 → 返回信令事件。
        验证点：本次呼叫是否进入 CONFIRMED 状态。
        """
        password = setting_or(password, "sip_default_password")
        self._ensure_sip()
        await self._ensure_registered(ua_id, password, registrar)
        base = {"ua_id": ua_id, "ivr_number": ivr_number}

        call_id, start_error = await self._start_call(ua_id, ivr_number, registrar)
        if start_error:
            return self._failure_result(base, "welcome_played", start_error, missing_evidence=["call"])
        await asyncio.sleep(wait_seconds)
        events, evidence_error = await self._collect_events(ua_id)
        events, cleanup_error = await self._hangup_and_collect(ua_id, call_id, events)
        confirmed_events = [
            event for event in events if _normalise(event.get("state")) in {"confirmed", "connected"}
        ]
        confirmed = bool(confirmed_events)
        result = {
            **base,
            "call_id": call_id,
            "signal_events": events,
            "welcome_played": confirmed,
            "status": "passed" if confirmed and not cleanup_error else "failed",
            "message": "IVR welcome detected" if confirmed and not cleanup_error else "IVR welcome not confirmed",
            "evidence": confirmed_events,
            "missing_evidence": [] if confirmed else ["confirmed"],
        }
        if evidence_error:
            result["evidence_error"] = evidence_error
        if cleanup_error:
            result["cleanup_error"] = cleanup_error
        return result

    async def _check_dtmf_routing(
        self,
        ua_id: str,
        ivr_number: str,
        registrar: str,
        dtmf_key: str,
        target_extension: str,
        password: str | None = None,
        wait_after_dtmf: float = 3.0,
        **kwargs,
    ) -> dict:
        """F702: 检测 IVR DTMF 按键路由。

        必须同时具有本次呼叫的 DTMF 发送回执和 target_extension 路由证据。
        """
        password = setting_or(password, "sip_default_password")
        self._ensure_sip()
        await self._ensure_registered(ua_id, password, registrar)
        base = {
            "ua_id": ua_id,
            "ivr_number": ivr_number,
            "dtmf_key": dtmf_key,
            "target_extension": target_extension,
        }
        if not str(dtmf_key or "").strip() or not str(target_extension or "").strip():
            return self._failure_result(
                base,
                "routed",
                "DTMF routing failed: dtmf_key and target_extension must be non-empty",
                missing_evidence=["dtmf", "route"],
            )

        call_id, start_error = await self._start_call(ua_id, ivr_number, registrar)
        if start_error:
            return self._failure_result(base, "routed", start_error, missing_evidence=["call"])
        await asyncio.sleep(2.0)  # 等待欢迎语

        dtmf_result = None
        dtmf_error = None
        try:
            dtmf_result = await self._sip_plugin.execute("dtmf", ua_id=ua_id, digits=dtmf_key)
        except Exception as exc:
            dtmf_error = str(exc)
            logger.warning("IVR DTMF failed: %s", exc)
        await asyncio.sleep(wait_after_dtmf)

        events, evidence_error = await self._collect_events(ua_id)
        events, cleanup_error = await self._hangup_and_collect(ua_id, call_id, events)
        dtmf_ok = _dtmf_receipt_is_valid(dtmf_result, dtmf_key)
        route_evidence = [event for event in events if _route_event_matches(event, target_extension)]
        missing: list[str] = []
        if not dtmf_ok:
            missing.append("dtmf")
        if not route_evidence:
            missing.append("route")

        evidence = []
        if dtmf_ok:
            evidence.append({"source": "dtmf", "result": dtmf_result})
        evidence.extend(route_evidence)
        passed = not missing and not cleanup_error
        if passed:
            message = f"DTMF routing to {target_extension} confirmed by peer evidence"
        else:
            parts = [f"missing {', '.join(missing)}"] if missing else []
            if dtmf_error:
                parts.append(f"DTMF error: {dtmf_error}")
            if evidence_error:
                parts.append(f"signal evidence error: {evidence_error}")
            if cleanup_error:
                parts.append(f"hangup error: {cleanup_error}")
            message = "DTMF routing failed: " + "; ".join(parts)
        result = {
            **base,
            "call_id": call_id,
            "dtmf_result": dtmf_result,
            "signal_events": events,
            "routed": passed,
            "status": "passed" if passed else "failed",
            "message": message,
            "evidence": evidence,
            "missing_evidence": missing,
        }
        if dtmf_error:
            result["dtmf_error"] = dtmf_error
        if evidence_error:
            result["evidence_error"] = evidence_error
        if cleanup_error:
            result["cleanup_error"] = cleanup_error
        return result

    async def _check_timeout(
        self,
        ua_id: str,
        ivr_number: str,
        registrar: str,
        timeout_seconds: float = 10.0,
        password: str | None = None,
        **kwargs,
    ) -> dict:
        """F703: 检测 IVR 超时回主菜单。

        仅保持 CONFIRMED 不算回菜单；必须有明确 timeout 与菜单返回事件。
        """
        password = setting_or(password, "sip_default_password")
        self._ensure_sip()
        await self._ensure_registered(ua_id, password, registrar)
        base = {"ua_id": ua_id, "ivr_number": ivr_number, "timeout_seconds": timeout_seconds}

        call_id, start_error = await self._start_call(ua_id, ivr_number, registrar)
        if start_error:
            return self._failure_result(base, "returned_to_menu", start_error, missing_evidence=["call"])
        await asyncio.sleep(timeout_seconds)
        events, evidence_error = await self._collect_events(ua_id)
        events, cleanup_error = await self._hangup_and_collect(ua_id, call_id, events)
        timeout_evidence = [event for event in events if _timeout_event_matches(event)]
        passed = bool(timeout_evidence) and not cleanup_error
        message = (
            "IVR timeout returned to main menu"
            if passed
            else "IVR timeout handling failed: missing timeout/menu-return evidence"
        )
        if evidence_error:
            message += f"; signal evidence error: {evidence_error}"
        if cleanup_error:
            message += f"; hangup error: {cleanup_error}"
        result = {
            **base,
            "call_id": call_id,
            "signal_events": events,
            "returned_to_menu": passed,
            "status": "passed" if passed else "failed",
            "message": message,
            "evidence": timeout_evidence,
            "missing_evidence": [] if timeout_evidence else ["timeout"],
        }
        if evidence_error:
            result["evidence_error"] = evidence_error
        if cleanup_error:
            result["cleanup_error"] = cleanup_error
        return result

    async def _check_invalid_key(
        self,
        ua_id: str,
        ivr_number: str,
        registrar: str,
        invalid_key: str = "0",
        password: str | None = None,
        wait_after_dtmf: float = 3.0,
        **kwargs,
    ) -> dict:
        """F704: 检测 IVR 无效按键回主菜单。

        必须具有匹配按键的 DTMF 发送回执，以及明确 invalid_key 与菜单返回事件。
        """
        password = setting_or(password, "sip_default_password")
        self._ensure_sip()
        await self._ensure_registered(ua_id, password, registrar)
        base = {"ua_id": ua_id, "ivr_number": ivr_number, "invalid_key": invalid_key}

        call_id, start_error = await self._start_call(ua_id, ivr_number, registrar)
        if start_error:
            return self._failure_result(base, "returned_to_menu", start_error, missing_evidence=["call"])
        await asyncio.sleep(2.0)

        dtmf_result = None
        dtmf_error = None
        try:
            dtmf_result = await self._sip_plugin.execute("dtmf", ua_id=ua_id, digits=invalid_key)
        except Exception as exc:
            dtmf_error = str(exc)
            logger.warning("IVR invalid-key DTMF failed: %s", exc)
        await asyncio.sleep(wait_after_dtmf)

        events, evidence_error = await self._collect_events(ua_id)
        events, cleanup_error = await self._hangup_and_collect(ua_id, call_id, events)
        dtmf_ok = _dtmf_receipt_is_valid(dtmf_result, invalid_key)
        invalid_evidence = [event for event in events if _invalid_key_event_matches(event, invalid_key)]
        missing: list[str] = []
        if not dtmf_ok:
            missing.append("dtmf")
        if not invalid_evidence:
            missing.append("invalid_key")

        evidence = []
        if dtmf_ok:
            evidence.append({"source": "dtmf", "result": dtmf_result})
        evidence.extend(invalid_evidence)
        passed = not missing and not cleanup_error
        message = (
            "IVR invalid key returned to main menu"
            if passed
            else "IVR invalid key handling failed: missing " + ", ".join(missing)
        )
        if dtmf_error:
            message += f"; DTMF error: {dtmf_error}"
        if evidence_error:
            message += f"; signal evidence error: {evidence_error}"
        if cleanup_error:
            message += f"; hangup error: {cleanup_error}"
        result = {
            **base,
            "call_id": call_id,
            "dtmf_result": dtmf_result,
            "signal_events": events,
            "returned_to_menu": passed,
            "status": "passed" if passed else "failed",
            "message": message,
            "evidence": evidence,
            "missing_evidence": missing,
        }
        if dtmf_error:
            result["dtmf_error"] = dtmf_error
        if evidence_error:
            result["evidence_error"] = evidence_error
        if cleanup_error:
            result["cleanup_error"] = cleanup_error
        return result

    async def _ensure_registered(self, ua_id: str, password: str, registrar: str) -> None:
        """确保 UA 已注册（幂等）"""
        try:
            status = await self._sip_plugin.execute("status", ua_id=ua_id)
            if status.get("registered") or status.get("status") == "registered":
                return
        except Exception:
            pass
        await self._sip_plugin.execute(
            "register",
            extension=ua_id,
            password=password,
            registrar=registrar,
        )
