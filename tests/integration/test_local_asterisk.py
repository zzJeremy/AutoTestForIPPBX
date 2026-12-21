"""Local real-SIP smoke test against the 181 Asterisk container.

This is intentionally opt-in and never uses mock mode.  Enable it only when the
Asterisk test endpoint is reachable, for example::

    IPPBX_LOCAL_ASTERISK=198.51.100.8:15082 \
        venv/bin/python -m pytest tests/integration/test_local_asterisk.py -v

The Asterisk ``test-endpoints`` endpoint identifies the 181 host by source IP,
answers calls from the ``from-test`` dialplan, and echoes RTP.  No device
credentials or production PBX configuration are required.
"""

import os

import pytest

from app.protocol.sip.sip_udp_client import SipUdpClient

LOCAL_ASTERISK = os.getenv("IPPBX_LOCAL_ASTERISK", "").strip()
pytestmark = [
    pytest.mark.integration,
    pytest.mark.real_sip,
    pytest.mark.skipif(
        not LOCAL_ASTERISK,
        reason="set IPPBX_LOCAL_ASTERISK=host:port to run the real local SIP smoke test",
    ),
]


@pytest.mark.asyncio
async def test_udp_invite_answer_and_hangup_against_local_asterisk():
    client = SipUdpClient()
    try:
        result = await client.invite(
            caller_account="autotest-local",
            callee_number="8712345678",
            registrar=LOCAL_ASTERISK,
        )
        assert result.event == "answered", (
            f"local Asterisk did not answer: event={result.event}, "
            f"code={result.status_code}, message={result.message}"
        )
        assert result.status_code == 200

        bye = await client.hangup()
        assert bye.event == "disconnected", (
            f"BYE was not acknowledged: event={bye.event}, "
            f"code={bye.status_code}, message={bye.message}"
        )
        assert bye.status_code == 200
    finally:
        await client.close()
