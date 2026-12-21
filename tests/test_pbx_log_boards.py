"""板位映射与探测输出解析。"""

import pytest

from app.services.pbx_log.boards import (
    BoardInfo,
    board_name_from_ip,
    boards_for_case,
    merge_boards,
    slot_from_ip,
)
from app.services.pbx_log.probe import (
    _parse_probe_output,
    backplane_addr_for_slot,
    line_card_hosts_for_slot,
)

pytestmark = pytest.mark.unit


def test_board_name_and_slot_from_backplane_ip():
    assert board_name_from_ip("198.51.100.16") == "csu_master"
    assert board_name_from_ip("198.51.100.15") == "csu_backup"
    assert board_name_from_ip("198.51.100.5") == "teu"
    assert board_name_from_ip("198.51.100.61") == "siu"
    assert board_name_from_ip("198.51.100.62") == "miu"
    assert slot_from_ip("198.51.100.62") == 6
    assert board_name_from_ip("198.51.100.63") == "unknown"


def test_merge_probe_and_es_boards_by_name():
    probe = [
        BoardInfo(name="teu", board_type="teu", ssh_ip="198.51.100.4", slot=4, source="probe"),
    ]
    es = [
        BoardInfo(
            name="teu",
            board_type="teu",
            ip="198.51.100.5",
            slot=4,
            source="es",
            model="PBX-6U",
        ),
    ]
    merged = merge_boards(probe, es)
    assert len(merged) == 1
    board = merged[0]
    assert board.ip == "198.51.100.5"
    assert board.ssh_ip == "198.51.100.4"
    assert board.slot == 4


def test_boards_for_case_scope():
    boards, detail = boards_for_case(
        board_type="CSU", caller_interface="E1数字中继", callee_interface="IP用户(SIP)", protocol="PRI(DSS1)"
    )
    assert boards[0] == "csu_master"
    assert "teu" in boards
    assert "E1" in detail["reason"]

    boards, _ = boards_for_case(
        board_type="SIU", caller_interface="FXS模拟用户", callee_interface="IP用户(SIP)", protocol="SIP"
    )
    assert boards[0] == "siu"


def test_parse_probe_output():
    text = """@@TYPE
siu
@@ID
4
@@CONF:csu
[Logger]
disp=0
@@CONF:siu
[Board]
slot=5
[Logger]
disp=2
addr=198.51.100.17
port=5514
SLIC_FSM=1
"""
    board_type, board_id, confs = _parse_probe_output(text)
    assert board_type == "siu"
    assert board_id == 4
    assert "SLIC_FSM=1" in confs["siu"]
    assert "disp=2" in confs["siu"]


def test_interface_board_hosts_follow_main_slot():
    assert line_card_hosts_for_slot(1) == (
        "198.51.100.4", "198.51.100.64", "198.51.100.65"
    )
    assert line_card_hosts_for_slot(2) == (
        "198.51.100.5", "198.51.100.61", "198.51.100.62"
    )
    assert backplane_addr_for_slot(1) == "198.51.100.16"
    assert backplane_addr_for_slot(2) == "198.51.100.17"
