"""PBX 日志解析器回归测试（真实日志形态）。"""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.services.pbx_log.parser import (
    dedupe_key,
    infer_year,
    parse_line,
    sanitize_line,
)

pytestmark = pytest.mark.unit

_NOW = datetime(2026, 9, 29, 12, 0, tzinfo=ZoneInfo("Asia/Shanghai"))


def _parse(raw: str):
    return parse_line(raw, now=_NOW, tz=ZoneInfo("Asia/Shanghai"))


def test_sip_on_call_state_disconnect():
    raw = (
        "[0929 02:11:43'194] BOARD[198.51.100.16] DEV[PBX-6U] [D]on_call_state\n"
        "BOARD[198.51.100.16] DEV[PBX-6U] _disconnect ## uuid #[C50B19F3F4CE8928], "
        "call_id #116, acc_id #973, local recv bye, status_code #200"
    )
    record = _parse(raw)
    assert record is not None
    assert record.protocol == "sip"
    assert record.message == "bye"
    assert record.uuid == "C50B19F3F4CE8928"
    assert record.direction == "receive"
    assert record.extra["sip_code"] == "200"
    assert record.call_key == "uuid:C50B19F3F4CE8928"
    assert record.board_ip == "198.51.100.16"


def test_pri_setup_with_spaces():
    raw = (
        "[0921 21:39:40'640] BOARD[198.51.100.16] DEV[PBX-6U] [D]"
        "UUID[D0070C5DE19800E7],pri(slot:0,E1:2,channel:4,cr:34787) receive setup from fsm"
    )
    record = _parse(raw)
    assert record is not None
    assert record.protocol == "pri"
    assert record.message == "setup"
    assert record.cr == "34787"
    assert record.e1 == "2"
    assert record.channel == "4"
    assert record.call_key == "uuid:D0070C5DE19800E7"


def test_ss7_release():
    raw = (
        "[0923 12:57:45'509] BOARD[198.51.100.16] DEV[PBX-6U] [D]"
        "SS7_IFC send isup rel(call_id:172, direction:1, cic:170,in_out:0,"
        "UUID[100736806E1AE50D]) to fsm"
    )
    record = _parse(raw)
    assert record is not None
    assert record.protocol == "isup"
    assert record.message == "rel"
    assert record.direction == "send"
    assert record.cic == "170"
    assert record.uuid == "100736806E1AE50D"


def test_line_number_with_spaces():
    raw = "[0922 16:54:08'190] BOARD[198.51.100.16] DEV[PBX-6U] [D]slic_fsm_line_id_msg Line[ 58] S06"
    record = _parse(raw)
    assert record is not None
    assert record.line_no == "58"
    assert record.protocol == "fxs"


def test_sanitize_binary_prefix_and_dedupe_tags():
    tagged = "[0929 02:11:43'194] BOARD[198.51.100.16] DEV[PBX-6U] [D]local recv bye, status_code #200"
    untagged = "[0929 02:11:43'194] [D]local recv bye, status_code #200"
    assert sanitize_line("x\x00garbage" + tagged) == tagged
    assert dedupe_key(tagged) == dedupe_key(untagged)


def test_infer_year_cross_boundary():
    now = datetime(2026, 1, 1, tzinfo=ZoneInfo("Asia/Shanghai"))
    assert infer_year(12, 31, now) == 2025


def test_line_number_extracted_from_ss7_dsp_line():
    raw = (
        "[1129 18:10:12'052] [D]SS7_FSM[122] CALLID[-1] "
        "UUID[4010AF9066E8371F]: S03=>S03: DSP RES "
        "(devno:3, Line[165], result:0, codec:0, rtp_port:39996)"
    )
    record = _parse(raw)
    assert record is not None
    assert record.uuid == "4010AF9066E8371F"
    assert record.line_no == "165"
    assert record.protocol == "isup"
