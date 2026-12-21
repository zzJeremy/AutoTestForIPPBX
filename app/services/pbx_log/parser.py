"""PBX/IPPBX 单板日志解析。

只做确定性解析：板位、级别、模块、协议消息、呼叫关联键、主被叫号码。
不做流程推断（流程判定在 ``flow.py``），也不依赖设备在线。

日志原文示例（6U 主控，SCM/SLIC/SS7 混合）::

    [0923 16:45:29'451] BOARD[198.51.100.15] DEV[PBX-6U] [D]Lsc_721# Channel[97] ...
    [0923 16:45:29'452] BOARD[198.51.100.15] DEV[PBX-6U] [D]SCM send 200 OK ...
    UUID[200741FE485D01EB],pri(slot:0,E1:2,channel:3,cr:33089) receive setup from fsm
    SS7_IFC send isup rel(call_id:172, direction:1, cic:170,in_out:0,UUID[...]) to fsm

关键约束（来自 shared-knowledge-base / pbx-ssh-ops 与 pbx-log-analyzer 的实测结论）：

- 时间戳无年份（``[MMDD HH:MM:SS'mmm]``），必须按设备时区补年并转 UTC 入库。
- ``BOARD[ip]`` 是 relay 注入的板身份标签；没有标签时源 IP 才是板地址。
- ``cr:`` 是 Q.931 呼叫参考（CRV），不是 CIC；PRI 关联键必须带 E1。
- ``Line[N]`` 是用户线编号；``cic:`` 是 SS7 电路识别码。
- 多行 UDP 包必须保留包边界（``packet_id`` + ``packet_line``），原文逐字入库。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Iterable
from zoneinfo import ZoneInfo

__all__ = [
    "UgLogRecord",
    "dedupe_key",
    "infer_year",
    "parse_line",
    "parse_packet",
    "parse_raw_lines",
    "record_from_spool",
    "sanitize_line",
]

# 设备日志行首时间戳；用于剔除 UDP 载荷里的二进制噪声（实测 tcpdump/中继会混入）
_LINE_HEAD_RE = re.compile(r"\[\d{4} \d{2}:\d{2}:\d{2}'\d{3}\]")
_BOARD_TAG_RE = re.compile(r"\s*BOARD\[[^\]]*\]\s*DEV\[[^\]]*\]\s*")


def sanitize_line(raw: str) -> str:
    """去掉行首二进制噪声，返回从时间戳/BOARD 标签开始的干净行。

    实测中继/tcpdump 载荷会在行首混入 IP 层字节；设备日志一定以
    ``[MMDD HH:MM:SS'mmm]`` 开头，或（续行）以 ``BOARD[`` 开头。
    """
    text = raw.replace("\x00", "")
    head = _LINE_HEAD_RE.search(text)
    if head is not None:
        return text[head.start():]
    board = text.find("BOARD[")
    if board > 0:
        return text[board:]
    return text


def dedupe_key(raw: str) -> str:
    """去重键：剥离时间戳与 BOARD/DEV 标签后的正文。

    同一行会以两种形态出现（板卡本地直发 / 中继打标转发），只差标签；
    不去重会导致每条日志出现两次，呼叫计数翻倍。
    """
    text = sanitize_line(raw).strip()
    text = _LINE_HEAD_RE.sub("", text, count=1).strip()
    text = _BOARD_TAG_RE.sub(" ", text, count=1).strip()
    return " ".join(text.split())

# [MMDD HH:MM:SS'mmm]
_TS_RE = re.compile(r"\[(\d{2})(\d{2}) (\d{2}):(\d{2}):(\d{2})'(\d{3})\]")
_BOARD_RE = re.compile(r"BOARD\[([^\]]+)\]")
_DEV_RE = re.compile(r"DEV\[([^\]]+)\]")
_LEVEL_RE = re.compile(r"\[([DIWEF])\]")
_MODULE_RE = re.compile(r"\b([A-Z][A-Z0-9_]{1,24}_(?:FSM|IFC|MGR))\b")
_FUNC_RE = re.compile(
    r"(?:^|[^A-Za-z0-9_])((?:app|scm|on_call_state|pjsip|dl_s\d{2})_[a-z0-9_]+)\s*[:#]"
)

# SIP
_SIP_STATUS_RE = re.compile(r"SIP/2\.0\s+(\d{3})")
_SIP_METHOD_RE = re.compile(
    r"\b(INVITE|ACK|BYE|CANCEL|REGISTER|OPTIONS|INFO|UPDATE|PRACK|REFER|NOTIFY|SUBSCRIBE|MESSAGE)"
    r"\b\s+sip:",
    re.IGNORECASE,
)
_SIP_LOCAL_RE = re.compile(
    r"\blocal\s+(send|recv|receive)\s+"
    r"(bye|invite|cancel|ack|update|info|refer|notify|message|options|register)\b",
    re.IGNORECASE,
)
# 设备侧 on_call_state 事件：on_call_state_disconnect / _alerting / _confirmed …
_SIP_OCS_RE = re.compile(r"on_call_state[_\s]*([a-z]+)", re.IGNORECASE)
_SIP_STATUS_CODE_RE = re.compile(r"status_code\s*#(\d{3})", re.IGNORECASE)
_SIP_CODE_HASH_RE = re.compile(r"\bcode\s*#(\d{3})", re.IGNORECASE)
# scm_remote_invite / scm_remote_register / scm_remote_bye …
_SCM_FUNC_RE = re.compile(r"\bscm_(?:remote|local)_([a-z][a-z0-9_]+)", re.IGNORECASE)
_SIP_CALL_ID_RE = re.compile(r"Call-ID\s*[:=]\s*([^\s,;]+)", re.IGNORECASE)
_SIP_FROM_RE = re.compile(r"From\s*:[^\n]*?sip:(\d{3,})@", re.IGNORECASE)
_SIP_TO_RE = re.compile(r"To\s*:[^\n]*?sip:(\d{3,})@", re.IGNORECASE)

# PRI (Q.931)
_PRI_E1_RE = re.compile(r"\bE1:\s*(\d+)")
_PRI_CR_RE = re.compile(r"\bcr:\s*(\d+)")
_PRI_CHANNEL_RE = re.compile(r"\bchannel:\s*(\d+)")
_PRI_MSG_RE = re.compile(
    r"\b(?:receive|send|recv|tx|rx)\s+("
    r"setup|call proceeding|call_proceeding|alerting|connect ack|connect_ack|"
    r"connect|disconnect|release complete|release_complete|release|"
    r"status enquiry|status_enquiry|status|restart ack|restart_ack|restart"
    r")\b",
    re.IGNORECASE,
)

# SS7 (ISUP/TUP)
_SS7_RE = re.compile(
    r"SS7_IFC\s+(send|receive)\s+(isup|tup)\s+([a-z]+)\s*\(", re.IGNORECASE
)
_SS7_FREE_RE = re.compile(r"\b(isup|tup)_call_free\b", re.IGNORECASE)
_SS7_TYPE_RE = re.compile(r"(?:isup|tup)_type:\[([A-Za-z]+)\]", re.IGNORECASE)

# 通用字段
_UUID_RE = re.compile(r"uuid\s*#?\s*\[\s*([0-9A-Fa-f][0-9A-Fa-f\-]{5,})\s*\]", re.IGNORECASE)
_CIC_RE = re.compile(r"\bcic:\s*(\d+)", re.IGNORECASE)
_CAUSE_RE = re.compile(r"\bcause:\s*(\d+)", re.IGNORECASE)
_CALL_ID_NUM_RE = re.compile(r"\bcall_id\s*[:#]\s*(\d+)", re.IGNORECASE)
_DIRECTION_RE = re.compile(r"\bdirection:\s*(\d+)", re.IGNORECASE)
_DIRECTION_WORD_RE = re.compile(r"\b(receive|send|recv|tx|rx)\b", re.IGNORECASE)

# NO1
_NO1_FUNC_RE = re.compile(r"\b(app_(?:slm|dcm)_[a-z0-9_]+)\b", re.IGNORECASE)
_NO1_LINE_RE = re.compile(r"(?:Line|PcmTs)\[\s*(\d+)\s*\]", re.IGNORECASE)
_NO1_BWD_RE = re.compile(r"(?:digit\[(\d{1,2})\]|bwd(?:_digit)?\s*[:=]?\s*([a-z0-9]{1,2}))", re.IGNORECASE)
_NO1_TONE_RE = re.compile(r"\btone\s*\[?\s*([0-9a-f]{4})\s*\]?", re.IGNORECASE)

# 用户线（SLIC_FSM）
_FXS_LINE_HINT_RE = re.compile(r"\bLine\[", re.IGNORECASE)
_FXS_STATE_RE = re.compile(r"\bS(\d{2})\b")

# 号码
_CALLER_RE = re.compile(
    r"(?:caller|calling|caller_num|from_num|主叫)\s*[:=]?\s*(\d{3,})", re.IGNORECASE
)
_CALLEE_RE = re.compile(
    r"(?:callee|called|callee_num|to_num|被叫)\s*[:=]?\s*(\d{3,})", re.IGNORECASE
)
_NUMBER_RE = re.compile(r"(?:number|号码)\s*[:=]?\s*(\d{3,})", re.IGNORECASE)

_PLACEHOLDER_UUID_RE = re.compile(r"^[0\-]+$")

_NO1_FUNC_MAP: dict[str, str] = dict(
    (
        ("open_channel", "open_channel"), ("close_channel", "close_channel"),
        ("slm_offhook", "offhook"), ("slm_onhook", "onhook"),
        ("play_mfc", "play_mfc"), ("recv_mfc", "recv_mfc"),
        ("active_rtp", "active_rtp"), ("play_tone", "play_tone"),
        ("recv_tone", "recv_tone"), ("slm_stop_ringing", "stop_ringing"),
        ("slm_start_ringing", "ring"), ("slm_key", "key"),
        ("fx_line_set", "fx_line_set"), ("slm_set_call_state", "set_call_state"),
    )
)

_PRI_MESSAGE_ALIASES: dict[str, str] = {
    "call_proceeding": "call proceeding",
    "release_complete": "release complete",
    "connect_ack": "connect ack",
}


@dataclass(slots=True)
class UgLogRecord:
    """一条已解析日志（原文保留）。"""

    raw: str
    ts: datetime | None = None
    board_ip: str | None = None
    device: str | None = None
    level: str | None = None
    module: str | None = None
    protocol: str | None = None
    message: str | None = None
    direction: str | None = None
    call_key: str | None = None
    uuid: str | None = None
    call_id: str | None = None
    cr: str | None = None
    e1: str | None = None
    channel: str | None = None
    cic: str | None = None
    line_no: str | None = None
    cause: str | None = None
    caller: str | None = None
    callee: str | None = None
    packet_id: str | None = None
    packet_line: int = 0
    extra: dict = field(default_factory=dict)

    def derive_call_key(self, *, truncate_call_id: bool = True) -> None:
        """按强关联键优先级（UUID > SIP Call-ID > PRI CR > Line > CIC）生成 call_key。"""
        if self.uuid:
            self.call_key = f"uuid:{self.uuid}"
        elif self.protocol == "sip" and self.call_id:
            call_id = self.call_id[:80] if truncate_call_id else self.call_id
            self.call_key = f"callid:{call_id}"
        elif self.cr:
            self.call_key = f"cr:{self.e1 or ''}:{self.cr}"
        elif self.line_no:
            self.call_key = f"line:{self.line_no}"
        elif self.cic:
            self.call_key = f"cic:{self.cic}"

    def parsed_fields(self) -> dict:
        """可入库的扩展字段（None 不写，减小 JSON 体积）。"""
        values = {
            "uuid": self.uuid,
            "call_id": self.call_id,
            "cr": self.cr,
            "e1": self.e1,
            "channel": self.channel,
            "cic": self.cic,
            "line": self.line_no,
            "cause": self.cause,
            "packet_id": self.packet_id,
            "packet_line": self.packet_line,
        }
        values.update(self.extra)
        return {key: value for key, value in values.items() if value not in (None, "", [])}


def infer_year(month: int, day: int, now: datetime) -> int:
    """按设备当前时间推断日志年份，处理跨年（12 月/1 月）边界。"""
    year = now.year
    try:
        candidate = datetime(year, month, day, tzinfo=now.tzinfo)
    except ValueError:
        return year
    if candidate - now > timedelta(days=2):
        return year - 1
    if now - candidate > timedelta(days=300):
        return year + 1
    return year


def _parse_timestamp(
    raw: str, now: datetime, tz: ZoneInfo
) -> datetime | None:
    match = _TS_RE.search(raw)
    if not match:
        return None
    month, day, hour, minute, second, millis = (int(part) for part in match.groups())
    year = infer_year(month, day, now.astimezone(tz))
    try:
        local = datetime(
            year, month, day, hour, minute, second, millis * 1000, tzinfo=tz
        )
    except ValueError:
        return None
    return local.astimezone(timezone.utc)


def _clean_uuid(value: str | None) -> str | None:
    if not value:
        return None
    text = value.strip().strip("-")
    if not text or _PLACEHOLDER_UUID_RE.match(text):
        return None
    return text


def _normalize_pri_message(message: str) -> str:
    compact = " ".join(message.lower().split())
    return _PRI_MESSAGE_ALIASES.get(compact, compact)


def _parse_sip(record: UgLogRecord, body: str) -> bool:
    """解析 SIP 行；返回是否识别为 SIP。

    真实设备日志有三类（2026-11 实测）：

    1. ``on_call_state`` + ``_disconnect ## uuid #[..], call_id #116,
       local recv bye, status_code #200``（多物理行，可能跨 UDP 包）
    2. ``scm_remote_invite# ... caller #634080, callee #6800784``
    3. 标准 ``SIP/2.0 200`` / ``INVITE sip:``（SIPp 侧或调试档位）
    """
    # 快速排除：下面所有正则都至少需要其中一个 token；避免在 SS7/PRI 行上白跑 7 次正则。
    lower = body.lower()
    if not any(
        token in lower
        for token in ("sip", "scm_", "on_call_state", "status_code", "code #", "local ")
    ):
        return False
    status = _SIP_STATUS_RE.search(body)
    method_match = _SIP_METHOD_RE.search(body)
    local = _SIP_LOCAL_RE.search(body)
    ocs = _SIP_OCS_RE.search(body)
    status_code = _SIP_STATUS_CODE_RE.search(body)
    scm = _SCM_FUNC_RE.search(body)
    code_hash = _SIP_CODE_HASH_RE.search(body)
    if not any((status, method_match, local, ocs, status_code, scm, code_hash)):
        return False

    record.protocol = "sip"
    call_id_match = _SIP_CALL_ID_RE.search(body)
    if call_id_match:
        record.call_id = call_id_match.group(1).strip().strip("<>")

    # 设备侧 status_code #NNN（拆线事件里的终局码）
    code = next(
        (match.group(1) for match in (status, status_code, code_hash) if match), None
    )
    if code:
        record.extra["sip_code"] = code

    if local:
        record.direction = "send" if local.group(1).lower() == "send" else "receive"
        record.message = local.group(2).lower()
        return True

    if ocs:
        state_name = ocs.group(1).lower()
        record.extra["sip_state"] = state_name
        # on_call_state_disconnect 本身就是终局事件；消息名统一为 disconnect。
        record.message = "disconnect" if state_name == "disconnect" else state_name
        return True

    if method_match:
        record.message = method_match.group(1).lower()
        return True

    if scm:
        name = scm.group(1).lower()
        # scm_local_respond/scm_remote_state 携带 code/status_code（183/200），
        # 必须取响应码，不能只写 "respond/state"。
        if name in {"respond", "state"} and code:
            record.message = code
            return True
        # scm_remote_invite → invite；scm_remote_register → register
        record.message = name
        return True

    if code:
        record.message = code
        return True
    return False


def _parse_pri(record: UgLogRecord, body: str) -> bool:
    """解析 PRI 行；必须同时具备 cr 与 PRI 上下文，避免误吞普通行。"""
    if "cr:" not in body or ("channel:" not in body and "E1:" not in body and "e1:" not in body):
        return False
    cr_match = _PRI_CR_RE.search(body)
    if not cr_match:
        return False
    # 传输截断时可能只剩 "cr:1234"（`pri(` 被截掉）；必须同时有 E1/channel 之一，
    # 否则会把任意带 cr 的行误判为 PRI。
    if not _PRI_E1_RE.search(body) and not _PRI_CHANNEL_RE.search(body):
        return False
    msg_match = _PRI_MSG_RE.search(body)
    if not msg_match:
        return False

    record.protocol = "pri"
    record.cr = cr_match.group(1)
    e1_match = _PRI_E1_RE.search(body)
    if e1_match:
        record.e1 = e1_match.group(1)
    channel_match = _PRI_CHANNEL_RE.search(body)
    if channel_match:
        record.channel = channel_match.group(1)
    record.message = _normalize_pri_message(msg_match.group(1))
    cause_match = _CAUSE_RE.search(body)
    if cause_match:
        record.cause = cause_match.group(1)
    direction_match = _DIRECTION_WORD_RE.search(body)
    if direction_match:
        record.direction = "send" if direction_match.group(1).lower() in {"send", "tx"} else "receive"
    return True


def _parse_ss7(record: UgLogRecord, body: str) -> bool:
    lower = body.lower()
    if not any(token in lower for token in ("ss7", "isup", "tup", "call_free")):
        return False
    match = _SS7_RE.search(body)
    free = _SS7_FREE_RE.search(body)
    fsm_line = "ss7_fsm" in lower
    if not match and not free and not fsm_line:
        return False

    if match:
        record.protocol = match.group(2).lower()
        record.direction = "send" if match.group(1).lower() == "send" else "receive"
        record.message = match.group(3).lower()
    elif free:
        record.protocol = free.group(1).lower()
        record.message = "call_free"
    else:
        record.protocol = "tup" if "tup" in body.lower() else "isup"
        type_match = _SS7_TYPE_RE.search(body)
        record.message = type_match.group(1).lower() if type_match else "ss7_fsm"

    cic_match = _CIC_RE.search(body)
    if cic_match:
        record.cic = cic_match.group(1)
    cause_match = _CAUSE_RE.search(body)
    if cause_match:
        record.cause = cause_match.group(1)
    call_id_match = _CALL_ID_NUM_RE.search(body)
    if call_id_match:
        record.extra["call_id_num"] = call_id_match.group(1)
    direction_match = _DIRECTION_RE.search(body)
    if direction_match:
        record.extra["ss7_direction"] = direction_match.group(1)
    return True


def _parse_no1(record: UgLogRecord, body: str) -> bool:
    if "app_" not in body.lower():
        return False
    func_match = _NO1_FUNC_RE.search(body)
    if not func_match:
        return False
    function = func_match.group(1).lower()
    short = function.split("_", 2)[-1]
    record.protocol = "no1"
    record.message = _NO1_FUNC_MAP.get(short, short)
    line_match = _NO1_LINE_RE.search(body)
    if line_match:
        record.line_no = line_match.group(1)
    backward = _NO1_BWD_RE.search(body)
    if backward:
        value = (backward.group(1) or backward.group(2) or "").lower().lstrip("a")
        if value:
            record.extra["bwd_digit"] = f"a{value}"
    tone = _NO1_TONE_RE.search(body)
    if tone:
        record.extra["tone"] = tone.group(1).lower()
    cause_match = _CAUSE_RE.search(body)
    if cause_match:
        record.cause = cause_match.group(1)
    return True


def _parse_fxs(record: UgLogRecord, body: str) -> bool:
    lower = body.lower()
    if not any(token in lower for token in ("slic_fsm", "onhook", "offhook", "ring", "dtmf")):
        if not _FXS_LINE_HINT_RE.search(body):
            return False
    record.protocol = "fxs"
    line_match = _NO1_LINE_RE.search(body)
    if line_match:
        record.line_no = line_match.group(1)
    if "offhook" in lower or "摘机" in body:
        record.message = "offhook"
    elif "onhook" in lower or "挂机" in body:
        record.message = "onhook"
    elif "ring" in lower or "振铃" in body:
        record.message = "ring"
    elif "answer" in lower or "应答" in body:
        record.message = "answer"
    elif "dtmf" in lower or "dial" in lower or "拨号" in body:
        record.message = "dial"
    else:
        state_match = _FXS_STATE_RE.search(body)
        record.message = f"state_s{state_match.group(1)}" if state_match else "state"
        if state_match:
            record.extra["slic_state"] = state_match.group(1)
    return True


def _extract_numbers(record: UgLogRecord, body: str) -> None:
    caller = _CALLER_RE.search(body)
    callee = _CALLEE_RE.search(body)
    if caller:
        record.caller = caller.group(1)
    if callee:
        record.callee = callee.group(1)
    if not record.caller:
        from_match = _SIP_FROM_RE.search(body)
        if from_match:
            record.caller = from_match.group(1)
    if not record.callee:
        to_match = _SIP_TO_RE.search(body)
        if to_match:
            record.callee = to_match.group(1)
    if not record.caller and not record.callee:
        number = _NUMBER_RE.search(body)
        if number:
            record.caller = number.group(1)


def parse_line(
    raw: str,
    *,
    now: datetime,
    tz: ZoneInfo,
    packet_id: str | None = None,
    packet_line: int = 0,
    fallback: UgLogRecord | None = None,
) -> UgLogRecord | None:
    """解析一行日志。

    ``fallback`` 用于多行包：没有头部的时间戳/板位/模块从上一行继承，
    但原文仍逐字保留，便于证据回放。
    """
    if not raw or not raw.strip():
        return None
    raw = sanitize_line(raw)

    record = UgLogRecord(
        raw=raw.rstrip("\r\n"),
        ts=_parse_timestamp(raw, now, tz),
        packet_id=packet_id,
        packet_line=packet_line,
    )
    if record.ts is None and fallback is not None:
        record.ts = fallback.ts
    if fallback is not None:
        record.board_ip = fallback.board_ip
        record.device = fallback.device
        record.level = fallback.level
        record.module = fallback.module

    board = _BOARD_RE.search(raw)
    if board:
        record.board_ip = board.group(1).strip()
    device = _DEV_RE.search(raw)
    if device:
        record.device = device.group(1).strip()
    level = _LEVEL_RE.search(raw)
    if level:
        record.level = level.group(1).upper()
    module = _MODULE_RE.search(raw)
    if module:
        record.module = module.group(1).upper()
    elif func := _FUNC_RE.search(raw):
        record.module = func.group(1)

    uuid_match = _UUID_RE.search(raw)
    if uuid_match:
        record.uuid = _clean_uuid(uuid_match.group(1))

    body = raw
    parsed = (
        _parse_sip(record, body)
        or _parse_pri(record, body)
        or _parse_ss7(record, body)
        or _parse_no1(record, body)
        or _parse_fxs(record, body)
    )
    if not parsed and not record.ts and not record.board_ip:
        # 既无头部也无协议特征：不是设备日志（例如分隔线/空行）
        return None

    # Line[N]/PcmTs[N] 是跨板 DSP 关联锚点；SS7/PRI 行也常带 Line，
    # 不能只在 NO1/FXS 分支提取。
    if record.line_no is None:
        line_match = _NO1_LINE_RE.search(body)
        if line_match:
            record.line_no = line_match.group(1)

    _extract_numbers(record, body)
    record.derive_call_key()
    return record


def parse_packet(
    data: bytes | str,
    *,
    now: datetime,
    tz: ZoneInfo,
    packet_id: str | None = None,
) -> list[UgLogRecord]:
    """解析一个 UDP 包（可含多行），保留包内行号。"""
    if isinstance(data, bytes):
        text = data.decode("utf-8", errors="replace")
    else:
        text = data
    records: list[UgLogRecord] = []
    previous: UgLogRecord | None = None
    for index, line in enumerate(text.splitlines(), start=1):
        record = parse_line(
            line,
            now=now,
            tz=tz,
            packet_id=packet_id,
            packet_line=index,
            fallback=previous,
        )
        if record is not None:
            records.append(record)
            previous = record
    return records


def parse_raw_lines(
    lines: Iterable[str],
    *,
    now: datetime,
    tz: ZoneInfo,
    packet_id: str | None = None,
) -> list[UgLogRecord]:
    """解析已按包拆好的原始行（spool 回放/ES 回查用）。"""
    records: list[UgLogRecord] = []
    for index, line in enumerate(lines, start=1):
        record = parse_line(
            line, now=now, tz=tz, packet_id=packet_id, packet_line=index
        )
        if record is not None:
            records.append(record)
    return records


def record_from_spool(payload: dict, *, tz: ZoneInfo) -> UgLogRecord | None:
    """从接收端 spool 的 JSON 记录重建（接收端已解析，避免重复解析）。"""
    raw = payload.get("line") or payload.get("raw")
    if not isinstance(raw, str) or not raw.strip():
        return None
    record = UgLogRecord(raw=raw)
    ts = payload.get("ts")
    if isinstance(ts, str):
        try:
            record.ts = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        except ValueError:
            record.ts = None
    if record.ts is None:
        received_at = payload.get("received_at")
        if isinstance(received_at, str):
            try:
                record.ts = datetime.fromisoformat(received_at.replace("Z", "+00:00"))
            except ValueError:
                pass
    for field_name in (
        "board_ip", "device", "level", "module", "protocol", "message",
        "direction", "call_key", "uuid", "call_id", "cr", "e1", "channel",
        "cic", "line_no", "cause", "caller", "callee", "packet_id",
    ):
        value = payload.get(field_name)
        if value not in (None, ""):
            setattr(record, field_name, value)
    packet_line = payload.get("packet_line")
    if isinstance(packet_line, int):
        record.packet_line = packet_line
    for key in ("src_ip", "src_board"):
        if payload.get(key):
            record.extra[key] = payload[key]
    parsed = payload.get("parsed")
    if isinstance(parsed, dict):
        record.extra.update(parsed)
    # 兼容旧 spool/手工导入：payload 只存原文时重新解析补字段。
    if record.message is None or record.protocol is None:
        reparsed = parse_line(raw, now=datetime.now(tz), tz=tz)
        if reparsed is not None:
            for attr in (
                "ts", "board_ip", "device", "level", "module", "protocol",
                "message", "direction", "call_key", "uuid", "call_id", "cr",
                "e1", "channel", "cic", "line_no", "cause", "caller", "callee",
            ):
                if getattr(record, attr) in (None, "") and getattr(reparsed, attr) not in (None, ""):
                    setattr(record, attr, getattr(reparsed, attr))
            for key, value in reparsed.extra.items():
                record.extra.setdefault(key, value)
    if record.call_key is None:
        record.derive_call_key()
    return record
