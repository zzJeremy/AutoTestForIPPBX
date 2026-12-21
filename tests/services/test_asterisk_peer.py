"""Asterisk trunk peer（AMI Originate）客户端单测：不连真机，用本地假 AMI 服务端。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.services.analog_loop.asterisk_peer import AmiClient, AmiError, read_ami_secret


class FakeAmiServer:
    """最小假 AMI：登录 → Originate → 事件（Newchannel/Newstate Up）→ Hangup。"""

    def __init__(self, *, answer: bool = True, hangup_cause: str = ""):
        self.answer = answer
        self.hangup_cause = hangup_cause
        self.actions: list[dict[str, str]] = []
        self._server: asyncio.AbstractServer | None = None
        self._writers: list[asyncio.StreamWriter] = []

    async def start(self) -> str:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        port = self._server.sockets[0].getsockname()[1]
        return f"127.0.0.1:{port}"

    async def stop(self) -> None:
        for writer in self._writers:
            writer.close()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.append(writer)
        writer.write(b"Asterisk Call Manager/11.0.0\r\n")
        await writer.drain()
        try:
            while True:
                action: dict[str, str] = {}
                while True:
                    line = await reader.readline()
                    if not line:
                        return
                    text = line.decode(errors="replace").strip()
                    if not text:
                        break
                    key, _, value = text.partition(":")
                    action[key.strip()] = value.strip()
                if not action:
                    continue
                self.actions.append(action)
                name = action.get("Action", "")
                if name == "Login":
                    writer.write(b"Response: Success\r\nMessage: Authentication accepted\r\n\r\n")
                    writer.write(b"Event: FullyBooted\r\nPrivilege: system,all\r\n\r\n")
                elif name == "Originate":
                    action_id = action.get("ActionID", "")
                    writer.write(
                        f"Response: Success\r\nActionID: {action_id}\r\n"
                        "Message: Originate successfully queued\r\n\r\n".encode()
                    )
                    channel = "PJSIP/dut-in-00000001"
                    writer.write(
                        "Event: Newchannel\r\nChannel: "
                        f"{channel}\r\nUniqueid: 1.1\r\nCallerIDNum: {action.get('CallerID', '')}\r\n\r\n".encode()
                    )
                    if self.answer:
                        writer.write(
                            f"Event: Newstate\r\nChannel: {channel}\r\nChannelStateDesc: Up\r\n\r\n".encode()
                        )
                    else:
                        writer.write(
                            f"Event: Hangup\r\nChannel: {channel}\r\n"
                            f"Cause: {self.hangup_cause or '3'}\r\n\r\n".encode()
                        )
                elif name == "Hangup":
                    writer.write(b"Response: Success\r\nMessage: Call queued for hangup\r\n\r\n")
                elif name == "Logoff":
                    writer.write(b"Response: Goodbye\r\nMessage: Thanks for all the fish.\r\n\r\n")
                    await writer.drain()
                    return
                await writer.drain()
        finally:
            writer.close()


def test_read_ami_secret_from_file_and_env(tmp_path: Path, monkeypatch):
    conf = tmp_path / "manager.conf"
    conf.write_text("[autotest]\nsecret=hunter2\nread=all\n", encoding="utf-8")
    monkeypatch.delenv("ANALOG_RIG_AMI_SECRET", raising=False)
    assert read_ami_secret(str(conf)) == "hunter2"
    monkeypatch.setenv("ANALOG_RIG_AMI_SECRET", "from-env")
    assert read_ami_secret(str(conf)) == "from-env"
    monkeypatch.delenv("ANALOG_RIG_AMI_SECRET", raising=False)
    assert read_ami_secret(str(tmp_path / "missing.conf")) == ""


async def test_originate_tracks_answer_and_hangup():
    server = FakeAmiServer(answer=True)
    addr = await server.start()
    host, _, port = addr.partition(":")
    try:
        client = AmiClient(host=host, port=int(port), username="u", secret="s")
        await client.connect()
        result = await client.originate(channel="PJSIP/486016@dut-in", caller_id="6801200")
        assert result.accepted and result.channel.startswith("PJSIP/dut-in-")
        up, elapsed, cause = await client.wait_up(result.channel, timeout=2.0)
        assert up and cause == ""
        assert await client.hangup(result.channel) is True
        await client.close()
    finally:
        await server.stop()
    assert server.actions[0]["Action"] == "Login"
    originate = [a for a in server.actions if a["Action"] == "Originate"][0]
    assert originate["Channel"] == "PJSIP/486016@dut-in"
    assert "6801200" in originate["CallerID"]


async def test_wait_up_reports_hangup_cause():
    server = FakeAmiServer(answer=False, hangup_cause="21")
    addr = await server.start()
    host, _, port = addr.partition(":")
    try:
        client = AmiClient(host=host, port=int(port), username="u", secret="s")
        await client.connect()
        result = await client.originate(channel="PJSIP/486016@dut-in", caller_id="6801200")
        up, _, cause = await client.wait_up(result.channel, timeout=2.0)
        assert up is False
        assert cause == "21"
        await client.close()
    finally:
        await server.stop()


async def test_login_rejected_raises():
    async def _handle(reader, writer):
        writer.write(b"Asterisk Call Manager/11.0.0\r\nResponse: Error\r\nMessage: bad\r\n\r\n")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(_handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        client = AmiClient(host="127.0.0.1", port=port, username="u", secret="bad")
        with pytest.raises(AmiError):
            await client.connect()
    finally:
        server.close()
        await server.wait_closed()
