"""PBX 跨板日志聚合（CSU 强键 + 接口板 Line/时间窗）。"""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.services.pbx_log.aggregate import aggregate_records
from app.services.pbx_log.parser import parse_line

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 29, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))


def _rec(raw: str, *, ip: str):
    record = parse_line(raw, now=NOW, tz=ZoneInfo("Asia/Shanghai"))
    assert record is not None
    record.board_ip = ip
    record.ts = NOW
    return record


def test_line_records_attach_to_csu_uuid_by_time_window():
    csu = _rec(
        "[1129 18:10:10'052] [D]SS7_FSM[122] CALLID[-1] "
        "UUID[4010AF9066E8371F]: S03=>S03: DSP RES "
        "(devno:3, Line[165], result:1, codec:51, rtp_port:39996)",
        ip="198.51.100.16",
    )
    teu = _rec(
        "[1129 18:10:10'258] [D]app_dcm_cmd_open_channel: "
        "PcmTs[165] DspTs[1083] Connected",
        ip="198.51.100.60",
    )
    teu2 = _rec(
        "[1129 18:10:10'906] [D]app_dcm_cmd_close_channel: "
        "Line[165] Channel[#1] Closed",
        ip="198.51.100.60",
    )
    groups = aggregate_records([csu, teu, teu2])
    assert len(groups) == 1
    group = groups[0]
    assert group.call_key == "uuid:4010AF9066E8371F"
    assert len(group.records) == 3
    assert group.lines == {"165"}
    assert group.boards == {"198.51.100.16", "198.51.100.60"}
    assert teu.extra["aggregated_from"] == "line_time"


def test_unrelated_line_outside_window_stays_separate():
    csu = _rec(
        "[1129 18:10:10'052] [D]UUID[A000000000000001],"
        "pri(slot:0,E1:2,channel:3,cr:1) receive setup",
        ip="198.51.100.16",
    )
    far = _rec(
        "[1129 18:10:20'000] [D]app_dcm_cmd_open_channel: Line[165] SUCCESS",
        ip="198.51.100.60",
    )
    far.ts = NOW + timedelta(seconds=10)
    groups = aggregate_records([csu, far])
    assert len(groups) == 2
    assert far.call_key.startswith("line:")
