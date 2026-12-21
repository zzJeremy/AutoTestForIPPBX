"""FB01/FA03：信令抓包、解析和 PCAP 导出的真实路径回归测试。"""

import json
import struct
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.capabilities import signaling_trace_plugin as signaling_module
from app.capabilities.signaling_trace_plugin import SignalingTracePlugin
from app.core.errors import DependencyUnavailableError, InvalidInputError, NotFoundError


def _pcap_bytes() -> bytes:
    """构造带一个 UDP 包的最小真实 PCAP 文件内容。"""
    sip = b"INVITE sip:633001@198.51.100.1 SIP/2.0\r\n\r\n"
    udp = struct.pack("!HHHH", 5060, 5060, 8 + len(sip), 0) + sip
    ip = struct.pack(
        "!BBHHHBBH4s4s",
        0x45,
        0,
        20 + len(udp),
        1,
        0,
        64,
        17,
        0,
        bytes([192, 168, 1, 181]),
        bytes([192, 168, 30, 33]),
    ) + udp
    frame = bytes.fromhex("00112233445566778899aabb0800") + ip
    global_header = struct.pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1)
    packet_header = struct.pack("<IIII", 1700000000, 125000, len(frame), len(frame))
    return global_header + packet_header + frame


PCAP_BYTES = _pcap_bytes()


@pytest.fixture
def plugin(tmp_path):
    instance = SignalingTracePlugin()
    instance._pcap_dir = str(tmp_path)
    return instance


class _FakeTcpdump:
    instances = []

    def __init__(self, cmd, **kwargs):
        self.cmd = cmd
        self.pid = 4321
        self.terminated = False
        self.waited = False
        output_file = Path(cmd[cmd.index("-w") + 1])
        output_file.write_bytes(PCAP_BYTES)
        self.instances.append(self)

    def terminate(self):
        self.terminated = True

    def wait(self, timeout):
        assert timeout == 5
        self.waited = True
        return 0


def _tshark_packet():
    return {
        "_source": {
            "layers": {
                "frame": {"frame.time_epoch": "1700000000.125"},
                "ip": {"ip.src": "198.51.100.8", "ip.dst": "198.51.100.1"},
                "udp": {"udp.srcport": "5060", "udp.dstport": "5060"},
                "sip": {
                    "sip.Method": "INVITE",
                    "sip.Request-URI": "sip:633001@198.51.100.1",
                },
            }
        }
    }


def _completed(stdout, returncode=0, stderr=""):
    return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr=stderr)


@pytest.mark.asyncio
async def test_start_capture_missing_tcpdump_fails_closed(plugin, monkeypatch):
    def missing(*args, **kwargs):
        raise FileNotFoundError("tcpdump")

    monkeypatch.setattr(signaling_module.subprocess, "Popen", missing)

    with pytest.raises(DependencyUnavailableError) as exc_info:
        await plugin.execute("start_capture")

    assert exc_info.value.http_status == 503
    assert exc_info.value.details["dependency"] == "tcpdump"
    assert plugin._process is None
    assert not list(Path(plugin._pcap_dir).glob("capture_*.pcap"))


@pytest.mark.asyncio
async def test_start_stop_capture_uses_process_and_real_output_file(plugin, monkeypatch):
    _FakeTcpdump.instances.clear()
    monkeypatch.setattr(signaling_module.subprocess, "Popen", _FakeTcpdump)

    result = await plugin.execute("start_capture", interface="eth0", port=5070)

    assert result["status"] == "started"
    assert result["pid"] == 4321
    assert Path(result["pcap_file"]).read_bytes() == PCAP_BYTES
    process = _FakeTcpdump.instances[-1]
    assert process.cmd == [
        "tcpdump",
        "-i",
        "eth0",
        "-w",
        result["pcap_file"],
        "port",
        "5070",
        "-n",
    ]

    assert await plugin.execute("stop_capture") == {"status": "stopped", "pid": 4321}
    assert process.terminated is True
    assert process.waited is True
    assert plugin._process is None


@pytest.mark.asyncio
async def test_parse_pcap_missing_tshark_does_not_generate_traces(plugin, tmp_path, monkeypatch):
    source = tmp_path / "capture.pcap"
    source.write_bytes(PCAP_BYTES)

    def missing(*args, **kwargs):
        raise FileNotFoundError("tshark")

    monkeypatch.setattr(signaling_module.subprocess, "run", missing)

    with pytest.raises(DependencyUnavailableError) as exc_info:
        await plugin.execute("parse_pcap", pcap_file=str(source))

    assert exc_info.value.http_status == 503
    assert exc_info.value.details["dependency"] == "tshark"
    assert await plugin.execute("get_traces") == []


@pytest.mark.asyncio
async def test_parse_pcap_returns_only_real_tshark_packets(plugin, tmp_path, monkeypatch):
    source = tmp_path / "capture.pcap"
    source.write_bytes(PCAP_BYTES)
    packets = [_tshark_packet(), {"_source": {"layers": {"tcp": {}}}}]

    def fake_run(cmd, **kwargs):
        assert cmd == ["tshark", "-r", str(source), "-T", "json", "-Y", "sip"]
        assert kwargs["capture_output"] is True
        assert kwargs["text"] is True
        assert kwargs["timeout"] == 30
        return _completed(json.dumps(packets))

    monkeypatch.setattr(signaling_module.subprocess, "run", fake_run)

    traces = await plugin.execute("parse_pcap", pcap_file="capture.pcap")

    assert traces == [
        {
            "protocol": "sip",
            "direction": "unknown",
            "source_ip": "198.51.100.8",
            "dest_ip": "198.51.100.1",
            "source_port": "5060",
            "dest_port": "5060",
            "method": "INVITE",
            "status_code": None,
            "raw_message": str(packets[0]["_source"]["layers"]["sip"]),
            "timestamp": datetime.fromtimestamp(1700000000.125, timezone.utc).isoformat(),
        }
    ]
    assert await plugin.execute("get_traces") == traces


@pytest.mark.asyncio
async def test_parse_pcap_empty_tshark_result_is_explicitly_empty(plugin, tmp_path, monkeypatch):
    source = tmp_path / "capture.pcap"
    source.write_bytes(PCAP_BYTES)
    monkeypatch.setattr(signaling_module.subprocess, "run", lambda *args, **kwargs: _completed("[]"))

    assert await plugin.execute("parse_pcap", pcap_file=str(source)) == []
    assert await plugin.execute("get_traces") == []


@pytest.mark.asyncio
async def test_parse_pcap_nonzero_tshark_exit_is_an_error(plugin, tmp_path, monkeypatch):
    source = tmp_path / "capture.pcap"
    source.write_bytes(PCAP_BYTES)
    monkeypatch.setattr(
        signaling_module.subprocess,
        "run",
        lambda *args, **kwargs: _completed("", returncode=2, stderr="bad capture"),
    )

    with pytest.raises(RuntimeError, match="tshark exited with code 2.*bad capture"):
        await plugin.execute("parse_pcap", pcap_file=str(source))


@pytest.mark.asyncio
async def test_parse_pcap_rejects_empty_or_invalid_json(plugin, tmp_path, monkeypatch):
    source = tmp_path / "capture.pcap"
    source.write_bytes(PCAP_BYTES)
    outputs = iter(["", "not-json", '{"not": "a packet list"}'])
    expected_messages = iter(["empty JSON output", "invalid JSON", "JSON array"])

    for output, message in zip(outputs, expected_messages, strict=True):
        monkeypatch.setattr(
            signaling_module.subprocess,
            "run",
            lambda *args, _output=output, **kwargs: _completed(_output),
        )
        with pytest.raises(ValueError, match=message):
            await plugin.execute("parse_pcap", pcap_file=str(source))


@pytest.mark.asyncio
async def test_parse_pcap_missing_file_is_not_found(plugin, tmp_path, monkeypatch):
    def unexpected_run(*args, **kwargs):
        pytest.fail("tshark must not run for a missing file")

    monkeypatch.setattr(signaling_module.subprocess, "run", unexpected_run)

    with pytest.raises(NotFoundError) as exc_info:
        await plugin.execute("parse_pcap", pcap_file=str(tmp_path / "missing.pcap"))

    assert exc_info.value.http_status == 404


@pytest.mark.asyncio
async def test_parse_pcap_rejects_path_traversal(plugin, tmp_path, monkeypatch):
    outside = tmp_path.parent / "outside.pcap"
    outside.write_bytes(PCAP_BYTES)

    def unexpected_run(*args, **kwargs):
        pytest.fail("tshark must not run for a path outside pcap_dir")

    monkeypatch.setattr(signaling_module.subprocess, "run", unexpected_run)

    with pytest.raises(InvalidInputError, match="pcap_dir"):
        await plugin.execute("parse_pcap", pcap_file="../outside.pcap")


@pytest.mark.asyncio
async def test_export_pcap_returns_and_writes_real_bytes(plugin, tmp_path):
    source = tmp_path / "capture.pcap"
    destination = tmp_path / "export.pcap"
    source.write_bytes(PCAP_BYTES)

    result = await plugin.execute(
        "export_pcap", source_file="capture.pcap", output_file="export.pcap"
    )

    assert isinstance(result, bytes)
    assert result == PCAP_BYTES
    assert destination.read_bytes() == PCAP_BYTES


@pytest.mark.asyncio
async def test_export_pcap_without_source_is_not_found(plugin):
    with pytest.raises(NotFoundError) as exc_info:
        await plugin.execute("export_pcap")

    assert exc_info.value.http_status == 404


@pytest.mark.asyncio
async def test_export_pcap_missing_source_is_not_found(plugin, tmp_path):
    with pytest.raises(NotFoundError) as exc_info:
        await plugin.execute("export_pcap", source_file=str(tmp_path / "missing.pcap"))

    assert exc_info.value.http_status == 404


@pytest.mark.asyncio
async def test_export_pcap_rejects_json_masquerading_as_pcap(plugin, tmp_path):
    source = tmp_path / "fake.pcap"
    source.write_text('{"status": "exported"}', encoding="utf-8")

    with pytest.raises(InvalidInputError, match="valid PCAP"):
        await plugin.execute("export_pcap", source_file=str(source))


@pytest.mark.asyncio
async def test_export_pcap_rejects_source_and_destination_outside_pcap_dir(plugin, tmp_path):
    outside = tmp_path.parent / "outside.pcap"
    outside.write_bytes(PCAP_BYTES)
    source = tmp_path / "capture.pcap"
    source.write_bytes(PCAP_BYTES)

    with pytest.raises(InvalidInputError, match="pcap_dir"):
        await plugin.execute("export_pcap", source_file=str(outside))

    with pytest.raises(InvalidInputError, match="pcap_dir"):
        await plugin.execute(
            "export_pcap", source_file=str(source), output_file=str(outside)
        )


@pytest.mark.asyncio
async def test_pcap_paths_reject_symlink_escape(plugin, tmp_path):
    outside = tmp_path.parent / "outside.pcap"
    outside.write_bytes(PCAP_BYTES)
    link = tmp_path / "escape.pcap"
    link.symlink_to(outside)

    with pytest.raises(InvalidInputError, match="pcap_dir"):
        await plugin.execute("parse_pcap", pcap_file=str(link))

    with pytest.raises(InvalidInputError, match="pcap_dir"):
        await plugin.execute("export_pcap", source_file=str(link))


@pytest.mark.asyncio
async def test_export_pcap_merges_multiple_real_captures(plugin, tmp_path, monkeypatch):
    first = tmp_path / "first.pcap"
    second = tmp_path / "second.pcap"
    destination = tmp_path / "merged.pcap"
    first.write_bytes(PCAP_BYTES)
    second.write_bytes(PCAP_BYTES)
    plugin._capture_files = [str(first), str(second)]

    def fake_mergecap(cmd, **kwargs):
        assert cmd[:4] == ["mergecap", "-F", "pcap", "-w"]
        assert cmd[4] == str(destination)
        assert cmd[5:] == [str(first), str(second)]
        Path(cmd[4]).write_bytes(PCAP_BYTES)
        return _completed("")

    monkeypatch.setattr(signaling_module.subprocess, "run", fake_mergecap)

    result = await plugin.execute("export_pcap", output_file=str(destination))

    assert result == PCAP_BYTES
    assert destination.read_bytes() == PCAP_BYTES


@pytest.mark.asyncio
async def test_export_pcap_merge_missing_mergecap_is_dependency_unavailable(
    plugin, tmp_path, monkeypatch
):
    first = tmp_path / "first.pcap"
    second = tmp_path / "second.pcap"
    first.write_bytes(PCAP_BYTES)
    second.write_bytes(PCAP_BYTES)
    plugin._capture_files = [str(first), str(second)]

    def missing(*args, **kwargs):
        raise FileNotFoundError("mergecap")

    monkeypatch.setattr(signaling_module.subprocess, "run", missing)

    with pytest.raises(DependencyUnavailableError) as exc_info:
        await plugin.execute("export_pcap", output_file=str(tmp_path / "merged.pcap"))

    assert exc_info.value.http_status == 503
    assert exc_info.value.details["dependency"] == "mergecap"
