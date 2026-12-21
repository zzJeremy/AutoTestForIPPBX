"""PBX 信令流程判定回归测试。"""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.services.pbx_log.flow import analyze_records
from app.services.pbx_log.parser import parse_line

pytestmark = pytest.mark.unit

_NOW = datetime(2026, 9, 29, 12, 0, tzinfo=ZoneInfo("Asia/Shanghai"))


def _rec(body: str, *, second: int = 0, board: str = "198.51.100.16"):
    raw = (
        f"[0929 10:00:{second:02d}'000] BOARD[{board}] DEV[PBX-6U] [D]{body}"
    )
    record = parse_line(raw, now=_NOW, tz=ZoneInfo("Asia/Shanghai"))
    assert record is not None, raw
    return record


def _verdicts(records):
    result = analyze_records(records)
    return {(item.rule_id, item.verdict) for item in result.findings}, result


def test_sip_complete_flow_ok():
    records = [
        _rec("uuid #[A100000000000001] scm_remote_invite#", second=1),
        _rec("uuid #[A100000000000001] local send status_code #200", second=2),
        _rec("uuid #[A100000000000001] local recv bye, status_code #200", second=3),
    ]
    verdicts, result = _verdicts(records)
    assert ("SIP_FLOW_OK", "OK") in verdicts
    assert result.summary["calls"] == 1


def test_sip_busy_is_fail():
    records = [
        _rec("uuid #[A100000000000002] scm_remote_invite#", second=1),
        _rec("uuid #[A100000000000002] local recv status_code #486", second=2),
    ]
    verdicts, _ = _verdicts(records)
    assert ("SIP_FAILURE_CODE", "FAIL") in verdicts


def test_sip_teardown_only_is_incomplete():
    records = [_rec("uuid #[A100000000000003] local recv bye, status_code #200")]
    verdicts, _ = _verdicts(records)
    assert ("SIP_DEVICE_TEARDOWN_ONLY", "INCOMPLETE") in verdicts


def test_pri_normal_and_abnormal_cause():
    base = [
        _rec("UUID[A200000000000001],pri(slot:0,E1:2,channel:3,cr:34823) receive setup", second=1),
        _rec("UUID[A200000000000001],pri(slot:0,E1:2,channel:3,cr:34823) receive connect", second=2),
        _rec("UUID[A200000000000001],pri(slot:0,E1:2,channel:3,cr:34823) receive release complete cause:16", second=3),
    ]
    verdicts, _ = _verdicts(base)
    assert ("PRI_FLOW_OK", "OK") in verdicts

    base[-1] = _rec("UUID[A200000000000001],pri(slot:0,E1:2,channel:3,cr:34823) receive disconnect cause:17", second=3)
    verdicts, _ = _verdicts(base)
    assert ("PRI_ABNORMAL_CAUSE", "FAIL") in verdicts


def test_pri_alerting_without_connect_is_not_ok():
    records = [
        _rec("UUID[A200000000000002],pri(slot:0,E1:2,channel:3,cr:34824) receive setup", second=1),
        _rec("UUID[A200000000000002],pri(slot:0,E1:2,channel:3,cr:34824) receive alerting", second=2),
        _rec("UUID[A200000000000002],pri(slot:0,E1:2,channel:3,cr:34824) receive release complete cause:16", second=3),
    ]
    verdicts, _ = _verdicts(records)
    assert ("PRI_FLOW_OK", "OK") not in verdicts
    assert ("PRI_RELEASE_BEFORE_ANSWER", "INCOMPLETE") in verdicts


def test_ss7_call_free_is_hard_terminal():
    records = [
        _rec("SS7_IFC receive isup iam(call_id:1,cic:2,UUID[A300000000000001])", second=1),
        _rec("SS7_IFC receive isup anm(call_id:1,cic:2,UUID[A300000000000001])", second=2),
        _rec("isup_call_free: UUID[A300000000000001],call_id:1,cic:2", second=3),
    ]
    verdicts, _ = _verdicts(records)
    assert ("SS7_FLOW_OK", "OK") in verdicts


def test_no1_bwd6_requires_no_active_rtp_to_fail():
    records = [
        _rec("app_slm_open_channel# Line[ 58]", second=1),
        _rec("app_slm_play_mfc# Line[ 58] bwd_digit:6", second=2),
    ]
    verdicts, _ = _verdicts(records)
    assert ("NO1_BWD_A6_NO_ANSWER", "FAIL") in verdicts

    records.append(_rec("app_slm_active_rtp# Line[ 58]", second=3))
    records.append(_rec("app_slm_close_channel# Line[ 58]", second=4))
    verdicts, _ = _verdicts(records)
    assert ("NO1_BWD_A6_NO_ANSWER", "FAIL") not in verdicts
    assert ("NO1_FLOW_OK", "OK") in verdicts


def test_mixed_sip_pri_same_uuid_are_one_chain():
    records = [
        _rec("uuid #[A400000000000001] scm_remote_invite#", second=1),
        _rec("uuid #[A400000000000001] local send status_code #200", second=2),
        _rec("UUID[A400000000000001],pri(slot:0,E1:2,channel:3,cr:34823) receive setup", second=3),
        _rec("UUID[A400000000000001],pri(slot:0,E1:2,channel:3,cr:34823) receive connect", second=4),
        _rec("UUID[A400000000000001],pri(slot:0,E1:2,channel:3,cr:34823) receive release complete cause:16", second=5),
        _rec("uuid #[A400000000000001] local recv bye, status_code #200", second=6),
    ]
    verdicts, result = _verdicts(records)
    assert result.summary["calls"] == 1
    assert ("SIP_FLOW_OK", "OK") in verdicts
    assert ("PRI_FLOW_OK", "OK") in verdicts


def test_relay_double_send_is_deduped():
    tagged = _rec("uuid #[A500000000000001] local recv bye, status_code #200")
    untagged = parse_line(
        "[0929 10:00:00'000] [D]uuid #[A500000000000001] local recv bye, status_code #200",
        now=_NOW,
        tz=ZoneInfo("Asia/Shanghai"),
    )
    assert untagged is not None
    _, result = _verdicts([tagged, untagged])
    assert result.summary["duplicates"] == 1
    assert result.summary["events"] == 1


def test_unsorted_records_are_sorted_before_flow():
    records = [
        _rec("uuid #[A600000000000001] local recv bye, status_code #200", second=3),
        _rec("uuid #[A600000000000001] scm_remote_invite#", second=1),
        _rec("uuid #[A600000000000001] local send status_code #200", second=2),
    ]
    verdicts, result = _verdicts(records)
    assert ("SIP_FLOW_OK", "OK") in verdicts
    assert result.summary["fail"] == 0
