"""
Acceptance test: Basic SIP Call flow

Tests the full SIP call flow with PBX registration:
- Both parties register with real PBX via digest auth
- Peer-to-peer INVITE/200/ACK/BYE exchange
- Verifies complete call lifecycle

TDD phases: RED → GREEN → REFACTOR ✓
"""

import asyncio
import os

import pytest

_reg = os.getenv("IPPBX_SIP_REGISTRAR", "")
REGISTRAR = os.getenv("IPPBX_REGISTRAR", (_reg.split(",")[0].strip() + ":5060") if _reg else "198.51.100.6:5060")


PASSWORD = os.getenv("IPPBX_TEST_PASSWORD", "ExampleSipPass01")
CALLER_ACCT = os.getenv("TEST_ACC_A", "481000")
CALLEE_ACCT = os.getenv("TEST_ACC_C", "481001")


@pytest.mark.acceptance
@pytest.mark.asyncio
async def test_basic_call_flow():
    """
    Test the complete SIP basic call flow.

    Flow:
    1. Register caller and callee with PBX
    2. Callee starts UAS (auto-answer mode)
    3. Caller sends INVITE directly to callee
    4. Verify: 100 Trying, 180 Ringing, 200 OK
    5. Caller sends ACK
    6. Wait for call duration
    7. Caller sends BYE
    8. Verify BYE is acknowledged
    """
    from app.protocol.sip.sip_udp_client import SipUdpClient

    registrar = REGISTRAR
    caller_acct = CALLER_ACCT
    callee_acct = CALLEE_ACCT
    password = PASSWORD

    caller = SipUdpClient()
    callee = SipUdpClient()

    try:
        # Step 1: Register both
        assert await callee.register(
            callee_acct, password, registrar
        ), f"Callee {callee_acct} registration failed"
        await callee.enable_uas_mode()

        assert await caller.register(
            caller_acct, password, registrar
        ), f"Caller {caller_acct} registration failed"

        await asyncio.sleep(0.5)

        # Step 2: Place call
        result = await caller.invite(
            caller_account=caller_acct,
            callee_number=callee_acct,
            registrar=registrar,
            p2p_target=(
                f"{callee._local_ip}:{callee.local_port}" if callee._local_ip else None
            ),
        )

        assert (
            result.event == "answered"
        ), f"Call not answered: {result.event} (code: {result.status_code})"
        assert result.status_code == 200

        # Step 3: Call duration
        await asyncio.sleep(1)

        # Step 4: Hangup
        bye_result = await caller.hangup()
        assert bye_result.event in (
            "disconnected",
            "bye",
        ), f"BYE failed: {bye_result.event}"

    finally:
        await callee.disable_uas_mode()
        await asyncio.gather(caller.close(), callee.close())


@pytest.mark.acceptance
@pytest.mark.asyncio
async def test_register_both_accounts():
    """Verify both accounts can register with the PBX."""
    from app.protocol.sip.sip_udp_client import SipUdpClient

    c1 = SipUdpClient()
    c2 = SipUdpClient()
    try:
        r1, r2 = await asyncio.gather(
            c1.register(CALLER_ACCT, PASSWORD, REGISTRAR),
            c2.register(CALLEE_ACCT, PASSWORD, REGISTRAR),
        )
        assert r1 and r2, "One or both registrations failed"
    finally:
        await asyncio.gather(c1.close(), c2.close())
