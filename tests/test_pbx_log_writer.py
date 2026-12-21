"""单板 [Logger] 热更新：纯计算/校验（不连设备）。"""

import pytest

from app.services.pbx_log.logger_conf import parse_logger_conf
from app.services.pbx_log.writer import LoggerWriteError, render_board_conf

pytestmark = pytest.mark.unit

TEU_CONF = """[Board]
slot=6

[Logger]
disp=0
file=/dev/null
addr=0.0.0.0
port=10000
DEV=1
DSP=0
MDM=0
SLM=0
MTP2_IFC=0
PRI_IFC=0
SLIC_FSM=0
DL_FSM=0

[Network]
ip=198.51.100.4
"""


def test_render_signaling_profile_for_teu():
    new_text, _, after = render_board_conf(
        TEU_CONF,
        board_type="teu",
        profile="signaling",
        disp=2,
        addr="198.51.100.16",
        port=5514,
    )
    parsed = parse_logger_conf(new_text)
    assert parsed.disp == 2
    assert parsed.addr == "198.51.100.16"
    assert parsed.port == 5514
    assert set(parsed.enabled_modules) == {"MTP2_IFC", "PRI_IFC", "DL_FSM"}
    assert "DEV=0" in new_text
    assert "[Network]" in new_text
    assert after["disp"] == 2


def test_render_rejects_network_without_addr():
    with pytest.raises(LoggerWriteError, match="addr"):
        render_board_conf(
            TEU_CONF, board_type="teu", profile="signaling", disp=2, port=5514
        )


def test_render_rejects_invalid_port():
    with pytest.raises(LoggerWriteError, match="port"):
        render_board_conf(
            TEU_CONF,
            board_type="teu",
            profile="signaling",
            disp=2,
            addr="198.51.100.16",
            port=80,
        )


def test_render_user_line_profile_only_slic():
    new_text, changes, _ = render_board_conf(
        TEU_CONF, board_type="teu", profile="user_line", disp=2,
        addr="198.51.100.16", port=5514,
    )
    parsed = parse_logger_conf(new_text)
    assert set(parsed.enabled_modules) == {"SLIC_FSM", "SLM"}
    assert any("SLIC_FSM" in item for item in changes)


def test_render_preserves_non_utf8_comment_bytes():
    raw = b"# comment \xff\xfe\n[Logger]\ndisp=0\nSCM=0\n"
    text = raw.decode("latin-1")
    new_text, _, _ = render_board_conf(
        text, board_type="csu", profile="signaling", disp=2,
        addr="198.51.100.16", port=5514,
    )
    encoded = new_text.encode("latin-1")
    assert b"\xff\xfe" in encoded
    assert b"disp=2" in encoded
    assert b"SCM=1" in encoded


def test_render_uses_default_platform_target_when_addr_absent():
    new_text, _, after = render_board_conf(
        TEU_CONF, board_type="csu", profile="signaling", disp=2,
        default_addr="198.51.100.3", default_port=5515,
    )
    assert after["addr"] == "198.51.100.3"
    assert after["port"] == 5515
    assert "addr=198.51.100.3" in new_text
