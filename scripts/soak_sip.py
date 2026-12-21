#!/usr/bin/env python3
"""Long-running real SIP soak test against a reachable SIP peer.

Default target is the local Asterisk test endpoint on 181.  Each iteration uses
a fresh SipUdpClient/socket, performs INVITE -> 200 -> ACK -> BYE, and records a
JSON line.  No mock mode and no generated SIPp XML are used.
"""

import argparse
import asyncio
import json
import resource
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from app.protocol.sip.sip_udp_client import SipUdpClient


async def run(args) -> int:
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + args.duration
    attempted = 0
    passed = 0
    failed = 0
    max_latency = 0.0

    with output.open("a", encoding="utf-8") as log:
        while time.monotonic() < deadline:
            attempted += 1
            started = time.monotonic()
            client = SipUdpClient()
            try:
                result = await client.invite(
                    caller_account=args.caller,
                    callee_number=args.callee,
                    registrar=args.target,
                )
                ok = result.event == "answered" and result.status_code == 200
                if ok:
                    bye = await client.hangup()
                    ok = bye.event in {"disconnected", "bye"} and bye.status_code == 200
                detail = result.message
            except Exception as exc:  # soak must record and continue
                ok = False
                detail = f"{type(exc).__name__}: {exc}"
            finally:
                await client.close()

            latency = time.monotonic() - started
            max_latency = max(max_latency, latency)
            passed += int(ok)
            failed += int(not ok)
            record = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "attempt": attempted,
                "ok": ok,
                "latency_sec": round(latency, 6),
                "detail": detail,
                "maxrss_kb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            }
            log.write(json.dumps(record, ensure_ascii=False) + "\n")
            log.flush()
            if not ok:
                print(json.dumps(record, ensure_ascii=False), flush=True)

            remaining = deadline - time.monotonic()
            if remaining > 0:
                await asyncio.sleep(min(args.interval, remaining))

    asterisk_status = "unknown"
    try:
        asterisk_status = subprocess.check_output(
            ["docker", "inspect", "-f", "{{.State.Status}}", "autotest-asterisk"],
            text=True,
            timeout=5,
        ).strip()
    except Exception:
        pass

    summary = {
        "target": args.target,
        "duration_sec": args.duration,
        "attempted": attempted,
        "passed": passed,
        "failed": failed,
        "max_latency_sec": round(max_latency, 6),
        "maxrss_kb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "asterisk_status": asterisk_status,
        "output": str(output),
    }
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    return 0 if failed == 0 and asterisk_status == "running" else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", default="198.51.100.8:15082")
    parser.add_argument("--caller", default="soak-client")
    parser.add_argument("--callee", default="8712345678")
    parser.add_argument("--duration", type=int, default=86400)
    parser.add_argument("--interval", type=float, default=30.0)
    parser.add_argument(
        "--output",
        default=str(Path(__file__).resolve().parent.parent / "data" / "soak" / "sip-soak.jsonl"),
    )
    args = parser.parse_args()
    if args.duration < 1 or args.interval < 0:
        parser.error("duration must be >=1 and interval must be >=0")
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
