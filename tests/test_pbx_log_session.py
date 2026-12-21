"""PBX 日志 spool / 证据归档 / UDP 接收端测试。"""

import asyncio
import gzip
import json
import socket
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app.services.pbx_log.receiver import UgLogReceiver
from app.services.pbx_log.session import read_spool_window, write_archive

pytestmark = pytest.mark.unit


def test_read_spool_window_and_archive(tmp_path: Path):
    spool = tmp_path / "spool"
    spool.mkdir()
    now = datetime.now(timezone.utc)
    day = now.date().isoformat()
    payload = {
        "received_at": now.isoformat(),
        "ts": now.isoformat(),
        "line": "[0929 10:00:00'000] BOARD[198.51.100.16] DEV[PBX-6U] [D]scm_remote_invite#",
        "raw": "[0929 10:00:00'000] BOARD[198.51.100.16] DEV[PBX-6U] [D]scm_remote_invite#",
        "board_ip": "198.51.100.16",
        "protocol": "sip",
        "message": "invite",
        "packet_id": "p1",
        "packet_line": 1,
        "parsed": {},
    }
    (spool / f"{day}.jsonl").write_text(json.dumps(payload) + "\n", encoding="utf-8")
    records, truncated = read_spool_window(
        spool_dir=spool,
        start=now - timedelta(seconds=5),
        end=now + timedelta(seconds=5),
        boards=[],
        board_map={},
        max_events=100,
        tz=ZoneInfo("Asia/Shanghai"),
    )
    assert not truncated
    assert len(records) == 1
    assert records[0].message == "invite"

    archive = tmp_path / "evidence" / "session.jsonl.gz"
    sha256, size = write_archive(archive, records)
    assert len(sha256) == 64
    assert size > 0
    with gzip.open(archive, "rt", encoding="utf-8") as handle:
        line = json.loads(handle.readline())
    assert line["message"] == "invite"


@pytest.mark.asyncio
async def test_udp_receiver_spools_packet(tmp_path: Path):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    receiver = UgLogReceiver(
        host="127.0.0.1",
        port=port,
        spool_dir=tmp_path / "spool",
        state_file=tmp_path / "state.json",
        tz=ZoneInfo("Asia/Shanghai"),
    )
    task = asyncio.create_task(receiver.run())
    for _ in range(50):
        if receiver._sock is not None:
            break
        await asyncio.sleep(0.01)
    assert receiver._sock is not None

    sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sender.sendto(
        b"[0929 10:00:00'000] BOARD[198.51.100.16] DEV[PBX-6U] [D]scm_remote_invite#",
        ("127.0.0.1", port),
    )
    sender.close()

    for _ in range(100):
        if receiver.state.lines:
            break
        await asyncio.sleep(0.01)
    receiver.stop()
    await asyncio.wait_for(task, timeout=2)
    assert receiver.state.packets == 1
    assert receiver.state.lines == 1
    state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert state["ok"] is True
    spool_files = list((tmp_path / "spool").glob("*.jsonl"))
    assert len(spool_files) == 1
    payload = json.loads(spool_files[0].read_text(encoding="utf-8").splitlines()[0])
    assert payload["protocol"] == "sip"
    assert payload["packet_id"]
