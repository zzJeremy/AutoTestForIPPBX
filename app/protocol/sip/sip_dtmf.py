"""
SIP DTMF 模块

实现 F016 要求的三种 DTMF 发送模式：
- RFC2833（RTP 电话事件，默认）
- SIP INFO
- INBAND（带内音，依赖 M6 媒体引擎）

依据: ADR-003 M5 DTMF
需求: F016 DTMF（带内 / RFC2833 / SIP INFO 三选一可配）
"""

from __future__ import annotations

import asyncio
import enum
import logging
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from app.protocol.sip.sip_call import SipCall
    from app.protocol.sip.sip_endpoint import SipEndpoint

logger = logging.getLogger(__name__)

# pjsua2 可选依赖
_HAS_PJSUA2 = False
try:
    import pjsua2
    _HAS_PJSUA2 = True
except ImportError:
    pjsua2 = None  # type: ignore

# 合法 DTMF 字符
_DTMF_CHARS = set("0123456789*#ABCDabcd")

# DTMF 双音频率表（行频 x 列频），用于 INBAND 模式生成带内音
# 行频：697/770/852/941 Hz；列频：1209/1336/1477/1633 Hz
_DTMF_TONE_FREQ: dict[str, tuple[int, int]] = {
    "1": (697, 1209), "2": (697, 1336), "3": (697, 1477), "A": (697, 1633),
    "4": (770, 1209), "5": (770, 1336), "6": (770, 1477), "B": (770, 1633),
    "7": (852, 1209), "8": (852, 1336), "9": (852, 1477), "C": (852, 1633),
    "*": (941, 1209), "0": (941, 1336), "#": (941, 1477), "D": (941, 1633),
}


class DtmfMode(str, enum.Enum):
    """DTMF 发送模式"""
    RFC2833 = "rfc2833"
    SIP_INFO = "sip_info"
    INBAND = "inband"


class SipDtmf:
    """
    DTMF 发送器。

    统一接口支持三种 DTMF 发送模式，对 M3/M4 透明。
    mock 模式下记录发送的 digits 并触发回调。

    依据: ADR-003 M5 DTMF
    """

    def __init__(
        self,
        call: SipCall,
        endpoint: SipEndpoint,
        mode: DtmfMode = DtmfMode.RFC2833,
        ua_id: str = "",
    ):
        self._call = call
        self._endpoint = endpoint
        self._mode = mode
        self._ua_id = ua_id
        self._callbacks: dict[str, list[Callable]] = {}

        # Mock 模式记录
        self.sent_digits: list[str] = []

    @property
    def mode(self) -> DtmfMode:
        """当前 DTMF 模式（只读）"""
        return self._mode

    def on_dtmf_sent(self, callback: Callable[[dict], None]) -> None:
        """注册 DTMF 发送回调"""
        self._callbacks.setdefault("dtmf_sent", []).append(callback)

    def _emit(self, event: str, data: dict) -> None:
        """触发事件回调"""
        for cb in self._callbacks.get(event, []):
            try:
                cb(data)
            except Exception as e:
                logger.error(f"Dtmf callback error: {event} - {e}")

    @staticmethod
    def validate_digits(digits: str) -> None:
        """
        校验 DTMF 字符合法性。

        Args:
            digits: DTMF 字符串

        Raises:
            ValueError: 包含非法字符
        """
        if not digits:
            return
        invalid = set(digits) - _DTMF_CHARS
        if invalid:
            raise ValueError(
                f"Invalid DTMF characters: {invalid}. "
                f"Allowed: 0-9, *, #, A-D"
            )

    async def send(self, digits: str, duration_ms: int = 200) -> None:
        """
        发送 DTMF。

        Args:
            digits: DTMF 字符串（0-9, *, #, A-D）
            duration_ms: 每个 digit 持续时间（毫秒）

        Raises:
            ValueError: digits 包含非法字符
            RuntimeError: 发送失败
        """
        if not digits:
            return

        self.validate_digits(digits)

        if self._endpoint.mock_mode:
            await self._send_mock(digits, duration_ms)
            return

        # 真实模式
        if self._mode == DtmfMode.RFC2833:
            await self._send_rfc2833(digits, duration_ms)
        elif self._mode == DtmfMode.SIP_INFO:
            await self._send_sip_info(digits, duration_ms)
        elif self._mode == DtmfMode.INBAND:
            await self._send_inband(digits, duration_ms)
        else:
            raise RuntimeError(f"Unknown DTMF mode: {self._mode}")

    async def _send_mock(self, digits: str, duration_ms: int) -> None:
        """Mock 模式发送"""
        self.sent_digits.append(digits)
        data = {
            "ua_id": self._ua_id,
            "call_id": self._call.call_id if self._call else "",
            "digits": digits,
            "mode": self._mode.value,
            "duration_ms": duration_ms,
        }
        self._emit("dtmf_sent", data)
        logger.info(f"[MOCK] DTMF sent: {digits} (mode={self._mode.value})")

    async def _send_rfc2833(self, digits: str, duration_ms: int) -> None:
        """RFC2833 模式发送（逐 digit 发送并加间隔）

        FUNC-036 实测（2026-11-28，TC-SIP-017 trace log）：pjsua2 sendDtmf
        一次传整串 digits 时 6U 转发侧丢 digit（"1234" 只收到 1,2,3），
        改为逐 digit 发送并在 digit 之间留间隔，确保收号完整。
        """
        try:
            pjsip_call = self._call.pjsip_call
            if pjsip_call is None:
                raise RuntimeError("No active pjsua2 call")

            from pjsua2 import CallSendDtmfParam
            method = getattr(pjsua2, "PJSUA_DTMF_METHOD_RFC2833", None)
            if method is None:
                method = pjsua2.DTMF_METHOD_RFC2833

            inter_digit_gap_ms = 300
            for digit in digits:
                prm = CallSendDtmfParam()
                prm.digits = digit
                prm.duration = duration_ms
                prm.method = method
                await self._endpoint.run_in_pjsip_thread(pjsip_call.sendDtmf, prm)
                logger.info(f"DTMF RFC2833 sent: {digit}")
                if len(digits) > 1:
                    await asyncio.sleep(inter_digit_gap_ms / 1000.0)

            data = {
                "ua_id": self._ua_id,
                "call_id": self._call.call_id,
                "digits": digits,
                "mode": "rfc2833",
            }
            self._emit("dtmf_sent", data)
            logger.info(f"DTMF RFC2833 sent: {digits}")

        except Exception as e:
            logger.error(f"DTMF RFC2833 error: {e}")
            raise RuntimeError(f"DTMF RFC2833 send failed: {e}") from e

    async def _send_sip_info(self, digits: str, duration_ms: int) -> None:
        """SIP INFO 模式发送"""
        try:
            pjsip_call = self._call.pjsip_call
            if pjsip_call is None:
                raise RuntimeError("No active pjsua2 call")

            # 对每个 digit 构造 INFO 消息
            for digit in digits:
                body = f"Signal={digit}\r\nDuration={duration_ms}\r\n"

                # 通过 pjsua2 发送 INFO 请求
                # 注意: pjsua2 的 sendRequest 需要 TxMessageHeader
                # 这里使用简化的实现
                from pjsua2 import SipTxOption
                tx_opt = SipTxOption()
                tx_opt.contentType = "application/dtmf-relay"
                tx_opt.msgBody = body

                await self._endpoint.run_in_pjsip_thread(
                    pjsip_call.sendRequest, "INFO", tx_opt
                )
                logger.info(f"DTMF SIP INFO sent: {digit}")

            data = {
                "ua_id": self._ua_id,
                "call_id": self._call.call_id,
                "digits": digits,
                "mode": "sip_info",
            }
            self._emit("dtmf_sent", data)

        except Exception as e:
            logger.error(f"DTMF SIP INFO error: {e}")
            raise RuntimeError(f"DTMF SIP INFO send failed: {e}") from e

    async def _send_inband(self, digits: str, duration_ms: int) -> None:
        """INBAND 模式发送（带内双音）

        逐个 digit 调用 _send_inband_dtmf 生成带内 DTMF 双音。
        失败时记录 warning 并跳过该 digit，不抛 RuntimeError。
        """
        if not _HAS_PJSUA2 or pjsua2 is None:
            logger.warning(
                f"INBAND DTMF unavailable: pjsua2 not loaded (ua={self._ua_id}, "
                f"call={self._call.call_id if self._call else ''}, digits={digits!r})"
            )
            return

        try:
            pjsip_call = self._call.pjsip_call
            if pjsip_call is None:
                logger.warning(
                    f"INBAND DTMF unavailable: no active pjsua2 call "
                    f"(ua={self._ua_id}, digits={digits!r})"
                )
                return

            # 在 PJSIP 线程中逐个发送 digit
            sent: list[str] = []
            for digit in digits:
                ok = await self._endpoint.run_in_pjsip_thread(
                    self._send_inband_dtmf, digit, duration_ms
                )
                if ok:
                    sent.append(digit)

            if sent:
                data = {
                    "ua_id": self._ua_id,
                    "call_id": self._call.call_id,
                    "digits": "".join(sent),
                    "mode": "inband",
                    "duration_ms": duration_ms,
                }
                self._emit("dtmf_sent", data)
                logger.info(f"DTMF INBAND sent: {''.join(sent)}")
        except Exception as e:
            # INBAND 模式不抛 RuntimeError，仅记录失败
            logger.warning(
                f"INBAND DTMF send failed (ua={self._ua_id}, "
                f"digits={digits!r}): {e}"
            )

    def _send_inband_dtmf(self, digit: str, duration_ms: int = 200) -> bool:
        """发送单个 INBAND DTMF 双音（在 PJSIP 线程内同步执行）

        通过 pjsua2 ToneGenerator 生成带内 DTMF 双音并桥接到呼叫音频媒体。
        digit 映射：0-9/*/# 直接发送，A-D 通过 _DTMF_TONE_FREQ 表生成。

        Args:
            digit: 单个 DTMF 字符（0-9, *, #, A-D）
            duration_ms: 音持续时间（毫秒）

        Returns:
            True 成功，False 失败（失败时 logger.warning，不抛异常）
        """
        if not _HAS_PJSUA2 or pjsua2 is None:
            logger.warning(f"INBAND DTMF failed: pjsua2 not available (digit={digit!r})")
            return False

        digit_upper = digit.upper()
        if digit_upper not in _DTMF_TONE_FREQ:
            logger.warning(f"INBAND DTMF failed: invalid digit {digit!r}")
            return False
        return _play_tone_on_call(
            self._call.pjsip_call, digit_upper, duration_ms, "INBAND DTMF"
        )


_TONE_DIGIT_ENUM = {
    "0": "PJSUA_TONE_DIGIT_0", "1": "PJSUA_TONE_DIGIT_1",
    "2": "PJSUA_TONE_DIGIT_2", "3": "PJSUA_TONE_DIGIT_3",
    "4": "PJSUA_TONE_DIGIT_4", "5": "PJSUA_TONE_DIGIT_5",
    "6": "PJSUA_TONE_DIGIT_6", "7": "PJSUA_TONE_DIGIT_7",
    "8": "PJSUA_TONE_DIGIT_8", "9": "PJSUA_TONE_DIGIT_9",
    "*": "PJSUA_TONE_DIGIT_STAR", "#": "PJSUA_TONE_DIGIT_POUND",
    "A": "PJSUA_TONE_DIGIT_A", "B": "PJSUA_TONE_DIGIT_B",
    "C": "PJSUA_TONE_DIGIT_C", "D": "PJSUA_TONE_DIGIT_D",
}


def _digit_to_tone_digit(digit: str):
    """将 DTMF 字符映射为 pjsua2 ToneDigitMapDigit 枚举值（不可用时 None）。"""
    if not _HAS_PJSUA2 or pjsua2 is None:
        return None
    name = _TONE_DIGIT_ENUM.get(digit.upper())
    if name is None:
        return None
    return getattr(pjsua2, name, None)


def _play_tone_on_call(pjsip_call, digit: str, duration_ms: int,
                       log_prefix: str = "DTMF") -> bool:
    """在 PJSIP 线程内向呼叫音频播放单个 DTMF 双音（SipDtmf/SipMedia 共用）。"""
    if not _HAS_PJSUA2 or pjsua2 is None:
        logger.warning(f"{log_prefix} failed: pjsua2 not available (digit={digit!r})")
        return False
    tone_gen = None
    try:
        if pjsip_call is None:
            logger.warning(f"{log_prefix} failed: no active pjsua2 call (digit={digit!r})")
            return False

        call_audio = pjsip_call.getAudioMedia(-1)
        tone_gen = pjsua2.ToneGenerator()
        tone_gen.create()

        # 优先使用 playDtmf 接口，失败时退化为 ToneDigit 双音生成。
        played = False
        if hasattr(tone_gen, "playDtmf"):
            try:
                tone_gen.playDtmf(digit, False)
                played = True
            except Exception as e:
                logger.debug(f"playDtmf fallback to ToneDigit: {e}")
        if not played:
            from pjsua2 import ToneDigit
            tone_digit = ToneDigit()
            tone_digit.digit = _digit_to_tone_digit(digit)
            tone_digit.on = True
            tone_digit.volume = 0
            tone_digit.duration = duration_ms
            tone_gen.play([tone_digit], False)

        tone_gen.startTransmit(call_audio)
        # 简化实现：在 PJSIP 线程内按持续时间阻塞后停止。
        import time as _time
        _time.sleep(duration_ms / 1000.0)
        tone_gen.stopTransmit(call_audio)
        return True
    except Exception as e:
        logger.warning(f"{log_prefix} failed for digit {digit!r}: {e}")
        return False
    finally:
        tone_gen = None


def _require_ascii_digits(value: object, length: int, field: str) -> str:
    """要求参数为指定长度的 ASCII 数字，避免 Unicode 数字绕过 DTMF 校验。"""
    if (
        not isinstance(value, str)
        or len(value) != length
        or not value.isascii()
        or not value.isdigit()
    ):
        raise ValueError(
            f"Invalid {field}={value!r}, must be {length} ASCII digits"
        )
    return value


def _validate_alarm_time(hhmm: object) -> str:
    """校验 24 小时制 HHMM（00:00-23:59）。"""
    value = _require_ascii_digits(hhmm, 4, "hhmm")
    if int(value[:2]) > 23 or int(value[2:]) > 59:
        raise ValueError(f"Invalid alarm time hhmm={value!r}, must be HHMM 00:00-23:59")
    return value


def _validate_dn(dn: object) -> str:
    """校验分机号 DN 为非空 ASCII 数字。"""
    if (
        not isinstance(dn, str)
        or not dn
        or not dn.isascii()
        or not dn.isdigit()
    ):
        raise ValueError(f"Invalid dn={dn!r}, must be non-empty ASCII digits")
    return dn


def _build_change_password(
    old_pwd: object, new_pwd1: object, new_pwd2: object
) -> str:
    """校验并构造 F222 修改业务密码功能码。"""
    old = _require_ascii_digits(old_pwd, 4, "old_pwd")
    new1 = _require_ascii_digits(new_pwd1, 4, "new_pwd1")
    new2 = _require_ascii_digits(new_pwd2, 4, "new_pwd2")
    if new1 != new2:
        raise ValueError("new_pwd1 and new_pwd2 do not match")
    return f"*77*{old}*{new1}*{new2}#"


# --- DTMF 功能码定义（F210/F211/F217/F218 补充业务） ---
# 这些功能码本质上是发送特定 DTMF 序列到 IPPBX，
# 由 IPPBX 解析后执行相应补充业务逻辑。
FEATURE_CODES: dict[str, Callable[..., str]] = {
    # F210 闹钟服务：*55*HHMM# 设置闹钟（HHMM 为 24 小时制时分）
    "alarm_set": lambda hhmm: f"*55*{_validate_alarm_time(hhmm)}#",
    # F210 周期闹钟：*55*HHMM*DD#；DD 语义以设备为准，此处仅保留两位数字
    "alarm_set_periodic": lambda hhmm, dd: (
        f"*55*{_validate_alarm_time(hhmm)}*{_require_ascii_digits(dd, 2, 'dd')}#"
    ),
    # F210 闹钟取消：#55#
    "alarm_cancel": lambda: "#55#",
    # F211 遇忙回叫：*59# 登记
    "callback_on_busy": lambda: "*59#",
    # F211 遇忙回叫取消：#59#
    "callback_on_busy_cancel": lambda: "#59#",
    # F217 指定代接：*11*DN# （DN 为被代接分机号）
    "pickup_specific": lambda dn: f"*11*{_validate_dn(dn)}#",
    # F218 同组代接：*11#
    "pickup_group": lambda: "*11#",
    # F212 呼出限制登记：*54*KSSSS#（K=1/2/3 限制类型，SSSS=4 位密码）
    "call_restriction_register": lambda k, ssss: f"*54*{k}{ssss}#",
    # F213 缩位拨号登记：*51*MN*TN#（MN=2 位缩位码，TN=被缩位号码）
    "abbreviation_register": lambda mn, tn: f"*51*{mn}*{tn}#",
    # F213 缩位拨号撤销单项：#51*MN#
    "abbreviation_cancel_one": lambda mn: f"#51*{mn}#",
    # F213 缩位拨号撤销全部：#51#
    "abbreviation_cancel_all": lambda: "#51#",
    # F213 缩位拨号：**MN
    "abbreviation_dial": lambda mn: f"**{mn}",
    # F214 延时热线登记：*52*DN#（DN=热线号码）
    "delay_hotline_register": lambda dn: f"*52*{dn}#",
    # F214 延时热线撤销：#52#
    "delay_hotline_cancel": lambda: "#52#",
    # F215 立即热线登记：*53*DN#（DTMF 接口，通常由网管配置）
    "instant_hotline_enable": lambda dn: f"*53*{dn}#",
    # F215 立即热线撤销：#53#
    "instant_hotline_cancel": lambda: "#53#",
    # F216 缺席用户服务登记：*50#
    "absent_service_register": lambda: "*50#",
    # F216 缺席用户服务撤销：#50#
    "absent_service_cancel": lambda: "#50#",
    # F219 秘书服务-经理登记：*13*{秘书电话}#
    "secretary_register_manager": lambda secretary_dn: f"*13*{secretary_dn}#",
    # F219 秘书服务-秘书登记：*13*{经理电话}*{密码}#
    "secretary_register_secretary": lambda manager_dn, password: f"*13*{manager_dn}*{password}#",
    # F219 秘书服务撤销：#13#
    "secretary_cancel": lambda: "#13#",
    # F221 撤销所有补充业务：#22*SSSS#（SSSS=4 位业务密码，默认 0000）
    "cancel_all_supplementary": lambda ssss: (
        f"#22*{_require_ascii_digits(ssss, 4, 'ssss')}#"
    ),
    # F222 修改业务密码：*77*{old}*{new1}*{new2}#
    "change_password": _build_change_password,
    # F223 号码查询：*{code}#（默认 7788）
    "number_query": lambda code="7788": f"*{code}#",
    # F224 振铃查号：*{code}#（默认 7799）
    "ring_query": lambda code="7799": f"*{code}#",
}


async def send_feature_code(
    ua_id: str,
    code: str,
    *,
    dtmf: "SipDtmf | None" = None,
    mode: DtmfMode = DtmfMode.RFC2833,
) -> dict:
    """发送 DTMF 功能码（F210/F211/F217/F218）。

    本函数为模块级辅助：上层（SipTerminalPlugin/SipManager）负责获取
    已注册 UA 的活跃 SipCall 并构造 SipDtmf 实例，本函数仅校验 code
    并委托给 SipDtmf.send。

    Args:
        ua_id: 终端 ID（用于日志与结果回传）
        code: 完整 DTMF 功能码（如 ``*55*0830#``）
        dtmf: 已构造的 SipDtmf 实例；若为 None 则仅校验并返回（mock 用途）
        mode: DTMF 发送模式（默认 RFC2833）

    Returns:
        {"ua_id": str, "code": str, "status": "sent" | "validated"}

    Raises:
        ValueError: code 包含非法 DTMF 字符
    """
    SipDtmf.validate_digits(code)
    if dtmf is not None:
        await dtmf.send(code)
        logger.info(f"UA {ua_id} sent feature code: {code} (mode={mode.value})")
        return {"ua_id": ua_id, "code": code, "status": "sent"}
    # 仅校验模式（上层未提供 dtmf 实例，例如 mock 测试）
    logger.info(f"UA {ua_id} feature code validated (no dtmf instance): {code}")
    return {"ua_id": ua_id, "code": code, "status": "validated"}


def build_feature_code(name: str, **kwargs) -> str:
    """按名称构建 DTMF 功能码字符串。

    Args:
        name: FEATURE_CODES 中的键（如 ``"alarm_set"``）
        **kwargs: 功能码参数（如 ``hhmm="0830"``）

    Returns:
        完整 DTMF 功能码字符串

    Raises:
        KeyError: 未知功能码名称
    """
    builder = FEATURE_CODES.get(name)
    if builder is None:
        raise KeyError(f"Unknown feature code: {name}. Available: {list(FEATURE_CODES.keys())}")
    return builder(**kwargs)


# --- F212-F224 补充业务 DTMF 发送接口 ---
# 这些函数为上层（SipSupplementary / SipTerminalPlugin）提供按业务语义命名的
# 异步发送接口；底层复用 send_feature_code + build_feature_code 通用路径。
# 每个函数返回 {"ua_id": str, "code": str, "status": "sent" | "validated"}。


async def _send_named_code(
    ua_id: str,
    name: str,
    *,
    dtmf: "SipDtmf | None" = None,
    mode: DtmfMode = DtmfMode.RFC2833,
    **kwargs,
) -> dict:
    """通用辅助：按 FEATURE_CODES 名称构建并发送功能码。"""
    code = build_feature_code(name, **kwargs)
    return await send_feature_code(ua_id, code, dtmf=dtmf, mode=mode)


# F212 呼出限制（*54*KSSSS#）
async def send_call_restriction_register(
    ua_id: str, k: int, ssss: str, *,
    dtmf: "SipDtmf | None" = None, mode: DtmfMode = DtmfMode.RFC2833,
) -> dict:
    """F212 呼出限制登记：``*54*KSSSS#``（k∈1/2/3，ssss 为 4 位密码）。"""
    if k not in (1, 2, 3):
        raise ValueError(f"Invalid restriction type k={k}, must be 1/2/3")
    if not (len(ssss) == 4 and ssss.isdigit()):
        raise ValueError(f"Invalid password ssss={ssss!r}, must be 4 digits")
    return await _send_named_code(
        ua_id, "call_restriction_register", dtmf=dtmf, mode=mode, k=k, ssss=ssss
    )


# F213 缩位拨号（*51*MN*TN# / **MN / #51*MN# / #51#）
async def send_abbreviation_register(
    ua_id: str, mn: str, tn: str, *,
    dtmf: "SipDtmf | None" = None, mode: DtmfMode = DtmfMode.RFC2833,
) -> dict:
    """F213 缩位拨号登记：``*51*MN*TN#``。"""
    if not (len(mn) == 2 and mn.isdigit()):
        raise ValueError(f"Invalid abbreviation code mn={mn!r}, must be 2 digits")
    if not tn:
        raise ValueError("tn (target number) is required")
    return await _send_named_code(
        ua_id, "abbreviation_register", dtmf=dtmf, mode=mode, mn=mn, tn=tn
    )


async def send_abbreviation_dial(
    ua_id: str, mn: str, *,
    dtmf: "SipDtmf | None" = None, mode: DtmfMode = DtmfMode.RFC2833,
) -> dict:
    """F213 缩位拨号：``**MN``。"""
    if not (len(mn) == 2 and mn.isdigit()):
        raise ValueError(f"Invalid abbreviation code mn={mn!r}, must be 2 digits")
    return await _send_named_code(
        ua_id, "abbreviation_dial", dtmf=dtmf, mode=mode, mn=mn
    )


async def send_abbreviation_cancel(
    ua_id: str, mn: str | None = None, *,
    dtmf: "SipDtmf | None" = None, mode: DtmfMode = DtmfMode.RFC2833,
) -> dict:
    """F213 缩位拨号撤销：``#51*MN#`` 单项，``#51#`` 全部。"""
    if mn is None:
        return await _send_named_code(
            ua_id, "abbreviation_cancel_all", dtmf=dtmf, mode=mode
        )
    if not (len(mn) == 2 and mn.isdigit()):
        raise ValueError(f"Invalid abbreviation code mn={mn!r}, must be 2 digits")
    return await _send_named_code(
        ua_id, "abbreviation_cancel_one", dtmf=dtmf, mode=mode, mn=mn
    )


# F214 延时热线（*52*DN# / #52#）
async def send_delay_hotline_register(
    ua_id: str, dn: str, *,
    dtmf: "SipDtmf | None" = None, mode: DtmfMode = DtmfMode.RFC2833,
) -> dict:
    """F214 延时热线登记：``*52*DN#``。"""
    if not dn:
        raise ValueError("dn (hotline number) is required")
    return await _send_named_code(
        ua_id, "delay_hotline_register", dtmf=dtmf, mode=mode, dn=dn
    )


async def send_delay_hotline_cancel(
    ua_id: str, *,
    dtmf: "SipDtmf | None" = None, mode: DtmfMode = DtmfMode.RFC2833,
) -> dict:
    """F214 延时热线撤销：``#52#``。"""
    return await _send_named_code(
        ua_id, "delay_hotline_cancel", dtmf=dtmf, mode=mode
    )


# F215 立即热线（*53*DN# / #53#）
async def send_instant_hotline_enable(
    ua_id: str, dn: str, *,
    dtmf: "SipDtmf | None" = None, mode: DtmfMode = DtmfMode.RFC2833,
) -> dict:
    """F215 立即热线启用：``*53*DN#``（通常由网管配置）。"""
    if not dn:
        raise ValueError("dn (hotline number) is required")
    return await _send_named_code(
        ua_id, "instant_hotline_enable", dtmf=dtmf, mode=mode, dn=dn
    )


async def send_instant_hotline_cancel(
    ua_id: str, *,
    dtmf: "SipDtmf | None" = None, mode: DtmfMode = DtmfMode.RFC2833,
) -> dict:
    """F215 立即热线撤销：``#53#``。"""
    return await _send_named_code(
        ua_id, "instant_hotline_cancel", dtmf=dtmf, mode=mode
    )


# F216 缺席用户服务（*50# / #50#）
async def send_absent_service_register(
    ua_id: str, *,
    dtmf: "SipDtmf | None" = None, mode: DtmfMode = DtmfMode.RFC2833,
) -> dict:
    """F216 缺席用户服务登记：``*50#``。"""
    return await _send_named_code(
        ua_id, "absent_service_register", dtmf=dtmf, mode=mode
    )


async def send_absent_service_cancel(
    ua_id: str, *,
    dtmf: "SipDtmf | None" = None, mode: DtmfMode = DtmfMode.RFC2833,
) -> dict:
    """F216 缺席用户服务撤销：``#50#``。"""
    return await _send_named_code(
        ua_id, "absent_service_cancel", dtmf=dtmf, mode=mode
    )


# F219 秘书服务（*13*DN# 经理登记 / *13*DN*PWD# 秘书登记 / #13# 撤销）
async def send_secretary_register(
    ua_id: str, manager_dn: str, *,
    dtmf: "SipDtmf | None" = None, mode: DtmfMode = DtmfMode.RFC2833,
) -> dict:
    """F219 秘书服务-经理登记：``*13*{秘书电话}#``。"""
    if not manager_dn:
        raise ValueError("manager_dn (secretary number) is required")
    return await _send_named_code(
        ua_id, "secretary_register_manager", dtmf=dtmf, mode=mode,
        secretary_dn=manager_dn,
    )


async def send_secretary_register_as_secretary(
    ua_id: str, manager_dn: str, password: str, *,
    dtmf: "SipDtmf | None" = None, mode: DtmfMode = DtmfMode.RFC2833,
) -> dict:
    """F219 秘书服务-秘书登记：``*13*{经理电话}*{密码}#``。"""
    if not manager_dn:
        raise ValueError("manager_dn is required")
    if not password:
        raise ValueError("password is required")
    return await _send_named_code(
        ua_id, "secretary_register_secretary", dtmf=dtmf, mode=mode,
        manager_dn=manager_dn, password=password,
    )


async def send_secretary_cancel(
    ua_id: str, *,
    dtmf: "SipDtmf | None" = None, mode: DtmfMode = DtmfMode.RFC2833,
) -> dict:
    """F219 秘书服务撤销：``#13#``。"""
    return await _send_named_code(
        ua_id, "secretary_cancel", dtmf=dtmf, mode=mode
    )


# F221 撤销所有补充业务（#22*SSSS#，默认密码 0000）
async def send_cancel_all_supplementary(
    ua_id: str, ssss: str = "0000", *,
    dtmf: "SipDtmf | None" = None, mode: DtmfMode = DtmfMode.RFC2833,
) -> dict:
    """F221 撤销所有补充业务：``#22*SSSS#``。"""
    _require_ascii_digits(ssss, 4, "ssss")
    return await _send_named_code(
        ua_id, "cancel_all_supplementary", dtmf=dtmf, mode=mode, ssss=ssss
    )


# F222 修改业务密码（*77*OLD*NEW1*NEW2#）
async def send_change_password(
    ua_id: str, old_pwd: str, new_pwd1: str, new_pwd2: str, *,
    dtmf: "SipDtmf | None" = None, mode: DtmfMode = DtmfMode.RFC2833,
) -> dict:
    """F222 修改业务密码：``*77*{old}*{new1}*{new2}#``。"""
    return await _send_named_code(
        ua_id, "change_password", dtmf=dtmf, mode=mode,
        old_pwd=old_pwd, new_pwd1=new_pwd1, new_pwd2=new_pwd2,
    )


# F223 号码查询 + F224 振铃查号
async def send_number_query(
    ua_id: str, code: str = "7788", *,
    dtmf: "SipDtmf | None" = None, mode: DtmfMode = DtmfMode.RFC2833,
) -> dict:
    """F223 号码查询：``*{code}#``，IPPBX 语音播报本机号码。"""
    if not code or not code.isdigit():
        raise ValueError(f"Invalid code={code!r}, must be non-empty digits")
    return await _send_named_code(
        ua_id, "number_query", dtmf=dtmf, mode=mode, code=code
    )


async def send_ring_query(
    ua_id: str, code: str = "7799", *,
    dtmf: "SipDtmf | None" = None, mode: DtmfMode = DtmfMode.RFC2833,
) -> dict:
    """F224 振铃查号：``*{code}#``，IPPBX 振铃提示本机号码。"""
    if not code or not code.isdigit():
        raise ValueError(f"Invalid code={code!r}, must be non-empty digits")
    return await _send_named_code(
        ua_id, "ring_query", dtmf=dtmf, mode=mode, code=code
    )
