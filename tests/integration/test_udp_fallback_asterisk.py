"""Opt-in real UDP fallback call smoke test with SipManager stopped.

The local Asterisk ``test-endpoints`` endpoint intentionally has no registration
AOR/auth, so this test exercises the real fallback INVITE/ACK/BYE path directly.
REGISTER fallback behavior is covered by unit tests.
"""

import os

import pytest

from app.capabilities.sip_terminal_plugin import SipTerminalPlugin

LOCAL_ASTERISK = os.getenv("IPPBX_LOCAL_ASTERISK", "").strip()
pytestmark = [
    pytest.mark.integration,
    pytest.mark.real_sip,
    pytest.mark.skipif(
        os.getenv("IPPBX_TEST_UDP_FALLBACK") != "1" or not LOCAL_ASTERISK,
        reason="stop SipManager and set IPPBX_TEST_UDP_FALLBACK=1 and IPPBX_LOCAL_ASTERISK=host:port",
    ),
]


@pytest.mark.asyncio
async def test_plugin_udp_fallback_call_and_hangup():
    plugin = SipTerminalPlugin()
    await plugin.setup(device_config={"sip_registrar": LOCAL_ASTERISK})
    try:
        assert plugin._client is None or not plugin._client._connected, (
            "SipManager must be stopped for this fallback test"
        )
        called = await plugin._execute_udp(
            "call",
            from_ua="autotest-local",
            to_uri=f"sip:8712345678@{LOCAL_ASTERISK}",
            registrar=LOCAL_ASTERISK,
        )
        assert called["status"] == "calling"
        assert called["call_id"] != "unknown"

        hung_up = await plugin._execute_udp("hangup", ua_id="autotest-local")
        assert hung_up["status"] == "hung_up"
    finally:
        await plugin.teardown()
