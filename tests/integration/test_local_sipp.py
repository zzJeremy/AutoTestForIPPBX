"""Opt-in real SIPp smoke test against the local 181 Asterisk endpoint.

Uses SIPp's built-in ``uac`` scenario, so no XML is generated or copied.  This
validates the installed SIPp binary and a real SIP call path; SippRunner command
construction is covered separately by ``tests/protocol/test_sipp_runner.py``.
Enable with::

    IPPBX_LOCAL_ASTERISK=198.51.100.8:15082 \
        venv/bin/python -m pytest tests/integration/test_local_sipp.py -v -s
"""

import asyncio
import os

import pytest

LOCAL_ASTERISK = os.getenv("IPPBX_LOCAL_ASTERISK", "").strip()
pytestmark = [
    pytest.mark.integration,
    pytest.mark.real_sip,
    pytest.mark.skipif(
        not LOCAL_ASTERISK,
        reason="set IPPBX_LOCAL_ASTERISK=host:port to run the real local SIPp smoke test",
    ),
]


@pytest.mark.asyncio
async def test_sipp_embedded_uac_call_against_local_asterisk():
    process = await asyncio.create_subprocess_exec(
        "/opt/sipp/sipp",
        LOCAL_ASTERISK,
        "-sn",
        "uac",
        "-s",
        "8712345678",
        "-i",
        "198.51.100.8",
        "-m",
        "1",
        "-r",
        "1",
        "-rp",
        "1000",
        "-timeout",
        "10",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=20)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()

    assert process.returncode == 0, (
        "SIPp embedded UAC failed against local Asterisk\n"
        + stdout.decode("utf-8", errors="replace")
        + stderr.decode("utf-8", errors="replace")
    )
