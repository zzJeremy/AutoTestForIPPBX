"""PBX 单板 conf 解析与档位检查。"""

import pytest

from app.services.pbx_log.logger_conf import (
    conf_issues,
    parse_board_section,
    parse_conf,
    parse_logger_conf,
    profile_modules,
)

pytestmark = pytest.mark.unit

CONF = """
[Board]
slot=6
chassis=3
port=9020
cli_port=9003

[Logger]
disp=2
file=/dev/null
addr=198.51.100.15
port=5514
DEV=1
DSP=0
MDM=0
SLM=0
MTP2_IFC=1
PRI_IFC=1
SLIC_FSM=1
DL_FSM=1

[Secure]
telnet_num=0
"""


def test_parse_conf_and_board_section():
    sections = parse_conf(CONF)
    board = parse_board_section(sections)
    assert board.slot == 6
    assert board.cli_port == 9003
    assert sections["Secure"]["telnet_num"] == "0"


def test_parse_logger_conf():
    logger = parse_logger_conf(CONF)
    assert logger.disp == 2
    assert logger.addr == "198.51.100.15"
    assert logger.port == 5514
    assert logger.source_mode == "network"
    assert logger.network_ready
    assert logger.enabled_modules == ("DEV", "DL_FSM", "MTP2_IFC", "PRI_IFC", "SLIC_FSM")


def test_conf_issues_disabled():
    disabled = parse_logger_conf(
        "[Logger]\ndisp=0\nfile=/dev/null\naddr=0.0.0.0\nport=10000\nDEV=1\nSCM=0\n"
    )
    issues = conf_issues(disabled, board_type="csu", profile="minimal")
    assert any("disp=0" in item for item in issues)
    assert any("SCM" in item for item in issues)


def test_profile_modules_teu_has_slic():
    assert "MTP2_IFC" in profile_modules("teu", "normal")
    assert "SLIC_FSM" in profile_modules("teu", "normal")
    assert "SLIC_FSM" in profile_modules("miu", "normal")


def test_update_logger_text_preserves_other_sections():
    from app.services.pbx_log.logger_conf import build_logger_updates, update_logger_text

    updates = build_logger_updates("teu", profile="signaling", disp=2, addr="198.51.100.16", port=5514)
    text, changes = update_logger_text(CONF, updates)
    assert "[Board]" in text and "slot=6" in text
    assert "disp=2" in text
    assert "addr=198.51.100.16" in text
    assert "port=5514" in text
    assert "MTP2_IFC=1" in text
    assert "DEV=0" in text
    assert changes


def test_update_logger_text_inserts_missing_module():
    from app.services.pbx_log.logger_conf import update_logger_text

    text, changes = update_logger_text(
        "[Logger]\ndisp=0\n\n[Secure]\ntelnet_num=0\n", {"SLIC_FSM": "1"}
    )
    assert "SLIC_FSM=1" in text
    assert "[Secure]" in text
    assert changes == ["SLIC_FSM: (absent) -> 1"]
