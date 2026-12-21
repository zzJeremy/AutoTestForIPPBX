"""
SIP 补充业务模块

实现 F201–F209 要求的补充业务：
- F201: 来电显示/去电显示
- F202: 呼叫等待
- F203: 呼叫转接（已在 M3 SipCall 实现）
- F204: 三方通话
- F205: 多方会议
- F206: 无条件前转
- F207: 无应答前转
- F208: 遇忙前转
- F209: 免打扰

依据: ADR-003 M4 补充业务
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from app.protocol.sip.sip_account import SipAccount
    from app.protocol.sip.sip_call import SipCall
    from app.protocol.sip.sip_dtmf import SipDtmf

logger = logging.getLogger(__name__)

# 功能码常量表（F206–F209 + F202 + F205）
_FORWARD_UNCONDITIONAL_ACTIVATE = "*57*{target}#"
_FORWARD_UNCONDITIONAL_DEACTIVATE = "#57#"
_FORWARD_NO_ANSWER_ACTIVATE = "*41*{target}#"
_FORWARD_NO_ANSWER_DEACTIVATE = "#41#"
_FORWARD_BUSY_ACTIVATE = "*40*{target}#"
_FORWARD_BUSY_DEACTIVATE = "#40#"
_CALL_WAITING_ACTIVATE = "*58#"
_CALL_WAITING_DEACTIVATE = "#58#"
_DND_ACTIVATE = "*56#"
_DND_DEACTIVATE = "#56#"
_THREE_PARTY_KEY = "3"
_CONFERENCE_ACTIVATE = "*6"

# 合法号码字符（数字+*#+）
_VALID_NUMBER_PATTERN = re.compile(r'^[0-9*#+]+$')


class SipSupplementary:
    """
    SIP 补充业务管理器。

    通过 DTMF 功能码实现前转、呼叫等待、免打扰、三方通话、多方会议。
    mock 模式下所有动作返回 True 并触发合成事件。

    依据: ADR-003 M4 补充业务
    """

    def __init__(
        self,
        ua_id: str,
        account: SipAccount,
        call: SipCall | None = None,
        dtmf: SipDtmf | None = None,
    ):
        self._ua_id = ua_id
        self._account = account
        self._call = call
        self._dtmf = dtmf
        self._callbacks: dict[str, list[Callable]] = {}

        # 状态字段
        self._forward_unconditional_target: str | None = None
        self._forward_no_answer_target: str | None = None
        self._forward_busy_target: str | None = None
        self._call_waiting_enabled: bool = False
        self._dnd_enabled: bool = False
        self._three_party_calls: list[SipCall] = []
        self._conference_members: list[str] = []
        self._in_conference: bool = False

    @property
    def ua_id(self) -> str:
        return self._ua_id

    @property
    def mock_mode(self) -> bool:
        """是否为 mock 模式（委托给 account）"""
        return getattr(self._account, 'mock_mode', True)

    @property
    def forward_unconditional_target(self) -> str | None:
        return self._forward_unconditional_target

    @property
    def forward_no_answer_target(self) -> str | None:
        return self._forward_no_answer_target

    @property
    def forward_busy_target(self) -> str | None:
        return self._forward_busy_target

    @property
    def call_waiting_enabled(self) -> bool:
        return self._call_waiting_enabled

    @property
    def dnd_enabled(self) -> bool:
        return self._dnd_enabled

    @property
    def in_three_party(self) -> bool:
        return len(self._three_party_calls) > 0

    @property
    def in_conference(self) -> bool:
        return self._in_conference

    def on_supplementary_event(self, callback: Callable[[dict], None]) -> None:
        """注册补充业务事件回调"""
        self._callbacks.setdefault("supplementary_event", []).append(callback)

    def _emit(self, event: str, data: dict) -> None:
        """触发事件回调"""
        for cb in self._callbacks.get(event, []):
            try:
                cb(data)
            except Exception as e:
                logger.error(f"Supplementary callback error: {event} - {e}")

    @staticmethod
    def _validate_target(target: str) -> None:
        """校验目标号码合法性"""
        if not target:
            raise ValueError("Target number is required")
        if not _VALID_NUMBER_PATTERN.match(target):
            raise ValueError(f"Invalid target number: {target}. Allowed: digits, *, #, +")

    async def _send_dtmf(self, digits: str) -> None:
        """发送 DTMF 功能码"""
        if self._dtmf is None:
            raise RuntimeError("DTMF sender not available")
        await self._dtmf.send(digits)

    async def _run(self, send, action: str, log: str, *,
                   payload=None, on_success=None, on_error: str | None = None) -> bool:
        """发送成功后更新状态并发事件；任何失败记录日志并返回 False。

        保持原有语义：发送、状态更新、事件、日志都在同一 try 内，异常不外抛。
        """
        try:
            await send()
            if on_success is not None:
                on_success()
            event = {"ua_id": self._ua_id, "action": action}
            if callable(payload):
                payload = payload()
            if payload:
                event.update(payload)
            self._emit("supplementary_event", event)
            logger.info(f"UA {self._ua_id} {log}")
            return True
        except Exception as e:
            logger.error(f"UA {self._ua_id} {on_error or log + ' failed'}: {e}")
            return False

    def _emit_action(self, action: str, log: str, payload: dict | None = None) -> bool:
        """仅发事件的动作（无 DTMF 的网管配置类业务）。"""
        try:
            self._emit("supplementary_event", {
                "ua_id": self._ua_id,
                "action": action,
                **(payload or {}),
            })
            logger.info(f"UA {self._ua_id} {log}")
            return True
        except Exception as e:
            logger.error(f"UA {self._ua_id} {log} failed: {e}")
            return False

    # ---- 来电显示 (F201) ----

    def get_caller_id(self, call: "SipCall | None" = None) -> dict:
        """F201 来电显示：返回指定 call 的 caller_id。

        Args:
            call: 可选，传入外部 SipCall；默认使用构造时传入的 self._call

        Returns:
            {"name": str, "number": str, "anonymous": bool}
            - name: display_name（如 "张三"），无则空字符串
            - number: 主叫号码，无则空字符串
            - anonymous: True 表示主叫隐藏了号码
        """
        target_call = call if call is not None else self._call
        if target_call is None:
            return {"name": "", "number": "", "anonymous": True}
        # 委托给 SipCall.caller_id 属性（由 update_caller_id 缓存）
        return target_call.caller_id

    # ---- 前转业务 (F206–F208) ----

    async def register_forward_unconditional(self, target: str) -> bool:
        """登记无条件前转 (*57*DN#)"""
        self._validate_target(target)
        return await self._run(
            lambda: self._send_dtmf(_FORWARD_UNCONDITIONAL_ACTIVATE.format(target=target)),
            "forward_unconditional_registered",
            f"forward unconditional registered: {target}",
            payload={"target": target},
            on_success=lambda: setattr(self, "_forward_unconditional_target", target),
            on_error="forward unconditional register failed",
        )

    async def cancel_forward_unconditional(self) -> bool:
        """取消无条件前转 (#57#)"""
        return await self._run(
            lambda: self._send_dtmf(_FORWARD_UNCONDITIONAL_DEACTIVATE),
            "forward_unconditional_cancelled",
            "forward unconditional cancelled",
            on_success=lambda: setattr(self, "_forward_unconditional_target", None),
            on_error="forward unconditional cancel failed",
        )

    async def register_forward_no_answer(self, target: str, timeout: int = 15) -> bool:
        """登记无应答前转 (*41*DN#)"""
        self._validate_target(target)
        return await self._run(
            lambda: self._send_dtmf(_FORWARD_NO_ANSWER_ACTIVATE.format(target=target)),
            "forward_no_answer_registered",
            f"forward no-answer registered: {target} (timeout={timeout})",
            payload={"target": target, "timeout": timeout},
            on_success=lambda: setattr(self, "_forward_no_answer_target", target),
            on_error="forward no-answer register failed",
        )

    async def cancel_forward_no_answer(self) -> bool:
        """取消无应答前转 (#41#)"""
        return await self._run(
            lambda: self._send_dtmf(_FORWARD_NO_ANSWER_DEACTIVATE),
            "forward_no_answer_cancelled",
            "forward no-answer cancelled",
            on_success=lambda: setattr(self, "_forward_no_answer_target", None),
            on_error="forward no-answer cancel failed",
        )

    async def register_forward_busy(self, target: str) -> bool:
        """登记遇忙前转 (*40*DN#)"""
        self._validate_target(target)
        return await self._run(
            lambda: self._send_dtmf(_FORWARD_BUSY_ACTIVATE.format(target=target)),
            "forward_busy_registered",
            f"forward busy registered: {target}",
            payload={"target": target},
            on_success=lambda: setattr(self, "_forward_busy_target", target),
            on_error="forward busy register failed",
        )

    async def cancel_forward_busy(self) -> bool:
        """取消遇忙前转 (#40#)"""
        return await self._run(
            lambda: self._send_dtmf(_FORWARD_BUSY_DEACTIVATE),
            "forward_busy_cancelled",
            "forward busy cancelled",
            on_success=lambda: setattr(self, "_forward_busy_target", None),
            on_error="forward busy cancel failed",
        )

    # ---- 呼叫等待 (F202) ----

    async def enable_call_waiting(self) -> bool:
        """启用呼叫等待 (*58#)"""
        return await self._run(
            lambda: self._send_dtmf(_CALL_WAITING_ACTIVATE),
            "call_waiting_enabled",
            "call waiting enabled",
            on_success=lambda: setattr(self, "_call_waiting_enabled", True),
            on_error="enable call waiting failed",
        )

    async def disable_call_waiting(self) -> bool:
        """禁用呼叫等待 (#58#)"""
        return await self._run(
            lambda: self._send_dtmf(_CALL_WAITING_DEACTIVATE),
            "call_waiting_disabled",
            "call waiting disabled",
            on_success=lambda: setattr(self, "_call_waiting_enabled", False),
            on_error="disable call waiting failed",
        )

    # ---- 免打扰 (F209) ----

    async def enable_dnd(self) -> bool:
        """启用免打扰 (*56#)"""
        return await self._run(
            lambda: self._send_dtmf(_DND_ACTIVATE),
            "dnd_enabled",
            "DND enabled",
            on_success=lambda: setattr(self, "_dnd_enabled", True),
            on_error="enable DND failed",
        )

    async def disable_dnd(self) -> bool:
        """禁用免打扰 (#56#)"""
        return await self._run(
            lambda: self._send_dtmf(_DND_DEACTIVATE),
            "dnd_disabled",
            "DND disabled",
            on_success=lambda: setattr(self, "_dnd_enabled", False),
            on_error="disable DND failed",
        )

    # ---- 三方通话 (F204) ----

    async def start_three_party(self, third_call: SipCall) -> bool:
        """
        启动三方通话。

        流程：hold 当前 call → 按 DTMF "3" 触发三方混音。

        Args:
            third_call: 第三方通话对象

        Returns:
            True 成功，False 失败
        """
        if self._call is None:
            raise RuntimeError("No active call for three-party")
        if self._call.state.value != "confirmed":
            raise RuntimeError(f"Current call must be CONFIRMED, got {self._call.state.value}")

        # 按 DTMF "3" 触发三方通话
        return await self._run(
            lambda: self._send_dtmf(_THREE_PARTY_KEY),
            "three_party_started",
            f"three-party started with {third_call.call_id}",
            payload={"third_call_id": third_call.call_id},
            on_success=lambda: self._three_party_calls.append(third_call),
            on_error="start three-party failed",
        )

    # ---- 多方会议 (F205) ----

    async def start_conference(self) -> bool:
        """
        召集会议（把当前通话拉入会议室）。

        通过 DTMF "*6" 实现。

        Returns:
            True 成功，False 失败
        """
        if self._call is None:
            raise RuntimeError("No active call for conference")

        def _join() -> None:
            self._in_conference = True
            self._conference_members.append(self._call.call_id)

        return await self._run(
            lambda: self._send_dtmf(_CONFERENCE_ACTIVATE),
            "conference_started",
            "conference started",
            payload=lambda: {"members": list(self._conference_members)},
            on_success=_join,
            on_error="start conference failed",
        )

    async def leave_conference(self) -> bool:
        """
        离开会议（挂断当前通话）。

        Returns:
            True 成功，False 失败
        """
        if not self._in_conference:
            raise RuntimeError("Not in conference")

        async def _hangup() -> None:
            if self._call:
                await self._call.hangup()

        def _leave() -> None:
            self._in_conference = False
            self._conference_members.clear()

        return await self._run(
            _hangup, "conference_left", "left conference",
            on_success=_leave, on_error="leave conference failed",
        )

    # ---- 呼出限制 (F212) ----

    async def register_call_restriction(self, k: int, ssss: str) -> bool:
        """F212 呼出限制登记（``*54*KSSSS#``）。

        Args:
            k: 限制类型（1=全部限制，2=国内长途，3=国际长途）
            ssss: 4 位业务密码

        Returns:
            True 成功，False 失败
        """
        def _send():
            from app.protocol.sip.sip_dtmf import send_call_restriction_register
            return send_call_restriction_register(self._ua_id, k, ssss, dtmf=self._dtmf)

        return await self._run(
            _send,
            "call_restriction_registered",
            f"call restriction registered: k={k}",
            payload={"restriction_type": k},
            on_error="register_call_restriction failed",
        )

    async def cancel_call_restriction(self, ssss: str) -> bool:
        """F212 呼出限制撤销（``#54*SSSS#``）。

        通过发送撤销密码解除已登记的呼出限制。

        Args:
            ssss: 4 位业务密码

        Returns:
            True 成功，False 失败
        """
        if not (len(ssss) == 4 and ssss.isdigit()):
            raise ValueError(f"Invalid password ssss={ssss!r}, must be 4 digits")
        # 撤销码采用与登记码一致的 K=0 语义，发送 #54*SSSS#
        # 不同 IPPBX 实现差异：部分用 #54#，部分用 #54*SSSS#；这里与登记码对称
        return await self._run(
            lambda: self._send_dtmf(f"#54*{ssss}#"),
            "call_restriction_cancelled",
            "call restriction cancelled",
            on_error="cancel_call_restriction failed",
        )

    # ---- 缺席用户服务 (F216) ----

    async def enable_absent_service(self) -> bool:
        """F216 启用缺席用户服务（``*50#``）。

        启用后呼叫本机将直接转语音信箱或播放缺席提示音。

        Returns:
            True 成功，False 失败
        """
        def _send():
            from app.protocol.sip.sip_dtmf import send_absent_service_register
            return send_absent_service_register(self._ua_id, dtmf=self._dtmf)

        return await self._run(
            _send, "absent_service_enabled", "absent service enabled",
            on_error="enable_absent_service failed",
        )

    async def disable_absent_service(self) -> bool:
        """F216 禁用缺席用户服务（``#50#``）。

        Returns:
            True 成功，False 失败
        """
        def _send():
            from app.protocol.sip.sip_dtmf import send_absent_service_cancel
            return send_absent_service_cancel(self._ua_id, dtmf=self._dtmf)

        return await self._run(
            _send, "absent_service_disabled", "absent service disabled",
            on_error="disable_absent_service failed",
        )

    # ---- 禁止呼出 (F220) ----

    async def enable_call_bar(self) -> bool:
        """F220 启用禁止呼出。

        禁止呼出通常通过网管配置（forwarding_config 模块扩展）下发，
        本方法发布事件通知上层调用 forwarding_config.open_call_bar_via_web
        完成 Web 配置；本身不发 DTMF。

        Returns:
            True 成功，False 失败
        """
        return self._emit_action(
            "call_bar_enabled",
            "call bar enabled (web configuration required)",
            {"note": "configure via web (forwarding_config.open_call_bar_via_web)"},
        )

    async def disable_call_bar(self) -> bool:
        """F220 禁用禁止呼出（通过网管配置撤销）。

        Returns:
            True 成功，False 失败
        """
        return self._emit_action(
            "call_bar_disabled",
            "call bar disabled (web configuration required)",
            {"note": "configure via web (forwarding_config.close_call_bar_via_web)"},
        )

    # ---- 撤销所有补充业务 (F221) ----

    async def cancel_all(self, ssss: str = "0000") -> bool:
        """F221 撤销所有补充业务（``#22*SSSS#``）。

        使用业务密码撤销该号码登记的全部补充业务（前转/呼出限制/热线等）。

        Args:
            ssss: 4 位业务密码（默认 ``0000``）

        Returns:
            True 成功，False 失败
        """
        def _send():
            from app.protocol.sip.sip_dtmf import send_cancel_all_supplementary
            return send_cancel_all_supplementary(self._ua_id, ssss, dtmf=self._dtmf)

        def _reset() -> None:
            # 清空本地缓存的前转/状态
            self._forward_unconditional_target = None
            self._forward_no_answer_target = None
            self._forward_busy_target = None
            self._call_waiting_enabled = False
            self._dnd_enabled = False

        return await self._run(
            _send, "all_supplementary_cancelled", "all supplementary services cancelled",
            on_success=_reset, on_error="cancel_all failed",
        )
