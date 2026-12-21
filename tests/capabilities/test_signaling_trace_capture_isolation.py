"""SignalingTrace 抓包按 case_id/capture_id 分区隔离回归测试（Plan §3.2/§3.3）。"""

import asyncio
import json
import struct
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.capabilities import signaling_trace_plugin as signaling_module
from app.capabilities.signaling_trace_plugin import SignalingTracePlugin


def _pcap_bytes() -> bytes:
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
    _next_pid = 4000
    instances: list["_FakeTcpdump"] = []

    def __init__(self, cmd, **kwargs):
        type(self)._next_pid += 1
        self.cmd = cmd
        self.pid = type(self)._next_pid
        self.terminated = False
        self.waited = False
        self.wait_calls: list = []
        output_file = Path(cmd[cmd.index("-w") + 1])
        output_file.write_bytes(PCAP_BYTES)
        self.instances.append(self)

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        self.wait_calls.append(timeout)
        self.waited = True
        return 0


def _tshark_packet(method: str = "INVITE"):
    return {
        "_source": {
            "layers": {
                "frame": {"frame.time_epoch": "1700000000.125"},
                "ip": {"ip.src": "198.51.100.8", "ip.dst": "198.51.100.1"},
                "udp": {"udp.srcport": "5060", "udp.dstport": "5060"},
                "sip": {
                    "sip.Method": method,
                    "sip.Request-URI": "sip:633001@198.51.100.1",
                },
            }
        }
    }


def _completed(stdout, returncode=0, stderr=""):
    return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr=stderr)


@pytest.mark.asyncio
async def test_concurrent_captures_are_partitioned_by_case_id(plugin, monkeypatch):
    _FakeTcpdump.instances.clear()
    monkeypatch.setattr(signaling_module.subprocess, "Popen", _FakeTcpdump)

    start_a = await plugin.execute(
        "start_capture", case_id="TC-A", interface="eth0", port=5070
    )
    start_b = await plugin.execute(
        "start_capture", case_id="TC-B", interface="eth0", port=5071
    )

    assert start_a["status"] == "started"
    assert start_b["status"] == "started"
    assert start_a["pid"] != start_b["pid"]
    assert start_a["pcap_file"] != start_b["pcap_file"]
    assert Path(start_a["pcap_file"]).is_file()
    assert Path(start_b["pcap_file"]).is_file()
    by_pid = {proc.pid: proc for proc in _FakeTcpdump.instances}
    proc_a = by_pid[start_a["pid"]]
    proc_b = by_pid[start_b["pid"]]

    def fake_run(cmd, **kwargs):
        source = cmd[cmd.index("-r") + 1]
        method = "INVITE" if source == start_a["pcap_file"] else "BYE"
        return _completed(json.dumps([_tshark_packet(method)]))

    monkeypatch.setattr(signaling_module.subprocess, "run", fake_run)

    traces_a = await plugin.execute("parse_pcap", pcap_file=start_a["pcap_file"])
    traces_b = await plugin.execute("parse_pcap", pcap_file=start_b["pcap_file"])
    assert [trace["method"] for trace in traces_a] == ["INVITE"]
    assert [trace["method"] for trace in traces_b] == ["BYE"]
    assert [t["method"] for t in await plugin.execute("get_traces", case_id="TC-A")] == ["INVITE"]
    assert [t["method"] for t in await plugin.execute("get_traces", case_id="TC-B")] == ["BYE"]
    assert await plugin.execute("get_traces") == []

    stop_a = await plugin.execute("stop_capture", case_id="TC-A")
    assert stop_a == {"status": "stopped", "pid": proc_a.pid}
    assert proc_a.terminated is True and proc_a.waited is True
    assert proc_b.terminated is False and proc_b.waited is False
    assert plugin._process is None

    clear_a = await plugin.execute("clear", case_id="TC-A")
    assert clear_a == {"status": "cleared", "count": 1}
    assert await plugin.execute("get_traces", case_id="TC-A") == []
    assert [t["method"] for t in await plugin.execute("get_traces", case_id="TC-B")] == ["BYE"]

    stop_b = await plugin.execute("stop_capture", case_id="TC-B")
    assert stop_b == {"status": "stopped", "pid": proc_b.pid}
    assert proc_b.terminated is True and proc_b.waited is True
    assert await plugin.execute("stop_capture", case_id="TC-A") == {"status": "not_running"}


@pytest.mark.asyncio
async def test_teardown_stops_all_partition_captures(plugin, monkeypatch):
    _FakeTcpdump.instances.clear()
    monkeypatch.setattr(signaling_module.subprocess, "Popen", _FakeTcpdump)

    await plugin.execute("start_capture", case_id="A")
    await plugin.execute("start_capture", case_id="B")
    assert len(_FakeTcpdump.instances) == 2

    await plugin.teardown()

    assert all(proc.terminated and proc.waited for proc in _FakeTcpdump.instances)
    assert plugin._captures["A"].process is None
    assert plugin._captures["B"].process is None
    assert plugin._process is None


@pytest.mark.asyncio
async def test_parse_and_stop_wait_are_dispatched_through_to_thread(
    plugin, tmp_path, monkeypatch
):
    _FakeTcpdump.instances.clear()
    monkeypatch.setattr(signaling_module.subprocess, "Popen", _FakeTcpdump)

    calls = []
    real_to_thread = asyncio.to_thread

    async def recording_to_thread(func, *args, **kwargs):
        calls.append((func, args, kwargs))
        return await real_to_thread(func, *args, **kwargs)

    # 仅替换本插件模块内引用的 asyncio，避免影响全局事件循环工具。
    monkeypatch.setattr(
        signaling_module,
        "asyncio",
        SimpleNamespace(to_thread=recording_to_thread),
    )

    await plugin.execute("start_capture", case_id="TC-1")
    process = _FakeTcpdump.instances[-1]
    stop_result = await plugin.execute("stop_capture", case_id="TC-1")
    assert stop_result == {"status": "stopped", "pid": process.pid}
    assert any(
        getattr(func, "__self__", None) is process
        and getattr(func, "__name__", "") == "wait"
        and kwargs.get("timeout") == 5
        for func, _args, kwargs in calls
    )

    source = tmp_path / "capture.pcap"
    source.write_bytes(PCAP_BYTES)
    seen_run_kwargs = {}

    def fake_run(cmd, **kwargs):
        seen_run_kwargs.update(kwargs)
        assert cmd == ["tshark", "-r", str(source), "-T", "json", "-Y", "sip"]
        return _completed(json.dumps([_tshark_packet("INVITE")]))

    monkeypatch.setattr(signaling_module.subprocess, "run", fake_run)
    calls.clear()

    traces = await plugin.execute("parse_pcap", pcap_file=str(source), case_id="TC-1")

    assert [trace["method"] for trace in traces] == ["INVITE"]
    assert seen_run_kwargs == {
        "capture_output": True,
        "text": True,
        "timeout": 30,
    }
    assert any(
        func is fake_run
        and kwargs == {"capture_output": True, "text": True, "timeout": 30}
        for func, _args, kwargs in calls
    )
    assert [
        trace["method"]
        for trace in await plugin.execute("get_traces", case_id="TC-1")
    ] == ["INVITE"]
