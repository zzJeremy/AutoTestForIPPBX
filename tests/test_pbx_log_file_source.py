"""disp=1 文件日志读取：路径校验、命令、解析与来源构建。"""

from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.services.pbx_log.file_source import (
    build_tail_command,
    parse_file_text,
    sources_from_rows,
    validate_log_path,
)

pytestmark = pytest.mark.unit

_NOW = datetime(2026, 9, 29, 12, 0, tzinfo=ZoneInfo("Asia/Shanghai"))


def test_validate_log_path_rejects_unsafe():
    assert validate_log_path("/examplevendor/data/log/csu.log") == "/examplevendor/data/log/csu.log"
    assert validate_log_path("/dev/null") is None
    assert validate_log_path("/etc/passwd") is None
    assert validate_log_path("/examplevendor/../etc/passwd") is None
    assert validate_log_path("/examplevendor/log; reboot") is None


def test_build_tail_command_quotes_path():
    command = build_tail_command("/examplevendor/data/log/csu.log", 4096)
    assert command == "tail -c 4096 /examplevendor/data/log/csu.log"
    with pytest.raises(ValueError):
        build_tail_command("/etc/passwd")


def test_parse_file_text_marks_source_and_board():
    text = (
        "[0929 10:00:00'000] BOARD[198.51.100.16] DEV[PBX-6U] [D]"
        "UUID[A100000000000001],pri(slot:0,E1:2,channel:3,cr:1) receive setup\n"
        "[0929 10:00:01'000] BOARD[198.51.100.16] DEV[PBX-6U] [D]"
        "UUID[A100000000000001],pri(slot:0,E1:2,channel:3,cr:1) receive connect\n"
    )
    records = parse_file_text(
        text,
        board_name="csu_master",
        board_ip="198.51.100.16",
        now=_NOW,
        tz=ZoneInfo("Asia/Shanghai"),
        packet_id="file:test",
    )
    assert len(records) == 2
    assert {record.protocol for record in records} == {"pri"}
    assert all(record.extra["source"] == "file" for record in records)


def test_sources_from_rows_only_disp1():
    rows = [
        SimpleNamespace(
            board_name="teu",
            board_ip="198.51.100.4",
            logger_config={"disp": 1, "file": "/examplevendor/data/log/teu.log"},
        ),
        SimpleNamespace(
            board_name="siu",
            board_ip="198.51.100.64",
            logger_config={"disp": 2, "file": "/dev/null"},
        ),
        SimpleNamespace(
            board_name="miu",
            board_ip="198.51.100.65",
            logger_config={"disp": 1, "file": "/etc/passwd"},
        ),
    ]
    sources = sources_from_rows(rows, main_host="198.51.100.6")
    assert len(sources) == 1
    assert sources[0].board_name == "teu"
    assert sources[0].use_tunnel is True
