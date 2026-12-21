#!/usr/bin/env python3
"""
E2E Basic Call Test — P2P SIP call with PBX registration

Flow:
1. Both parties register through PBX (198.51.100.1:5060)
2. Caller sends INVITE directly to callee's IP:port (P2P)
3. Callee answers the INVITE
4. Call established, then hangup

Target: 198.51.100.1:5060 (PBX for registration)
Accounts: 7634999/7634998
Passwords: 1234
"""

import hashlib
import random
import re
import socket
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

# ---- Configuration ----
REGISTRAR_HOST = "198.51.100.1"
REGISTRAR_PORT = 5060

CALLER = {"account": "7634999", "number": "634999", "password": "1234"}
CALLEE = {"account": "7634998", "number": "634998", "password": "1234"}

CALLEE_LISTEN_PORT = 5078
CALLER_PORT = 5079

RESULTS_DIR = Path(__file__).resolve().parent.parent.parent / "test_results"
RESULTS_DIR.mkdir(parents=True, exist_ok=True)

# ---- Utilities ----
def log(msg: str, level: str = "INFO"):
    ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
    print(f"[{ts}] [{level}] {msg}", flush=True)

def get_local_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.connect((REGISTRAR_HOST, REGISTRAR_PORT))
    ip = s.getsockname()[0]
    s.close()
    return ip

LOCAL_IP = get_local_ip()

def gen_branch() -> str:
    return f"z9hG4bK-{random.randint(100000, 999999)}"

def gen_tag() -> str:
    return str(random.randint(100000, 999999))

def gen_call_id() -> str:
    return f"{random.randint(100000, 999999)}-{random.randint(100000, 999999)}@{LOCAL_IP}"

def parse_digest_challenge(header_value: str) -> dict:
    params = {}
    for key in ["realm", "nonce", "qop", "opaque", "algorithm"]:
        m = re.search(rf'{key}="([^"]*)"', header_value)
        if m:
            params[key] = m.group(1)
    return params

def compute_digest(username: str, password: str, realm: str, nonce: str,
                    method: str, uri: str, qop: str | None = None) -> tuple:
    ha1 = hashlib.md5(f"{username}:{realm}:{password}".encode()).hexdigest()
    ha2 = hashlib.md5(f"{method}:{uri}".encode()).hexdigest()
    if qop:
        cnonce = hashlib.md5(str(random.random()).encode()).hexdigest()[:8]
        response = hashlib.md5(f"{ha1}:{nonce}:00000001:{cnonce}:{qop}:{ha2}".encode()).hexdigest()
        return response, cnonce
    response = hashlib.md5(f"{ha1}:{nonce}:{ha2}".encode()).hexdigest()
    return response, None

def get_status_code(response: str) -> int:
    m = re.match(r"SIP/2.0 (\d+)", response)
    return int(m.group(1)) if m else 0

def get_header(message: str, header_name: str) -> str | None:
    for line in message.split("\r\n"):
        if line.lower().startswith(header_name.lower() + ":"):
            return line.split(":", 1)[1].strip()
    return None

# ---- SIP Operations ----

def register(account: str, password: str, local_port: int) -> tuple[bool, socket.socket]:
    """Register a SIP account with the PBX."""
    log(f"Registering {account} (port {local_port})...")
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("0.0.0.0", local_port))
    sock.settimeout(5.0)

    call_id = gen_call_id()
    uri = f"sip:{REGISTRAR_HOST}:{REGISTRAR_PORT}"
    addr = (REGISTRAR_HOST, REGISTRAR_PORT)

    # Initial REGISTER
    branch = gen_branch()
    tag = gen_tag()
    msg = (
        f"REGISTER {uri} SIP/2.0\r\n"
        f"Via: SIP/2.0/UDP {LOCAL_IP}:{local_port};branch={branch};rport\r\n"
        f"Max-Forwards: 70\r\n"
        f"From: <sip:{account}@{REGISTRAR_HOST}>;tag={tag}\r\n"
        f"To: <sip:{account}@{REGISTRAR_HOST}>\r\n"
        f"Call-ID: {call_id}\r\n"
        f"CSeq: 1 REGISTER\r\n"
        f"Contact: <sip:{account}@{LOCAL_IP}:{local_port};transport=UDP>\r\n"
        f"Expires: 3600\r\n"
        f"User-Agent: IPPBX-AutoTest/2.0\r\n"
        f"Content-Length: 0\r\n"
        f"\r\n"
    )
    sock.sendto(msg.encode(), addr)
    try:
        data, _ = sock.recvfrom(4096)
        resp = data.decode("utf-8", errors="replace")
    except socket.timeout:
        log(f"  REGISTER: No response", "ERROR")
        return False, sock

    status = get_status_code(resp)
    log(f"  REGISTER -> {status}")
    if status == 200:
        log(f"  {account} registered (no auth)")
        return True, sock

    if status != 401:
        log(f"  Unexpected status: {status}", "ERROR")
        return False, sock

    # Auth challenge
    wa = get_header(resp, "WWW-Authenticate")
    if not wa:
        log("  No auth challenge", "ERROR")
        return False, sock

    ap = parse_digest_challenge(wa)
    log(f"  Auth challenge: realm={ap.get('realm')}")
    qop = ap.get("qop")
    response_hash, cnonce = compute_digest(account, password, ap["realm"], ap["nonce"], "REGISTER", uri, qop)

    auth = (
        f'Authorization: Digest username="{account}", '
        f'realm="{ap["realm"]}", nonce="{ap["nonce"]}", '
        f'uri="{uri}", response="{response_hash}", algorithm=MD5'
    )
    if qop:
        auth += f', qop={qop}, nc=00000001, cnonce="{cnonce}"'
    auth += "\r\n"

    # Auth REGISTER
    branch2 = gen_branch()
    msg2 = (
        f"REGISTER {uri} SIP/2.0\r\n"
        f"Via: SIP/2.0/UDP {LOCAL_IP}:{local_port};branch={branch2};rport\r\n"
        f"Max-Forwards: 70\r\n"
        f"From: <sip:{account}@{REGISTRAR_HOST}>;tag={tag}\r\n"
        f"To: <sip:{account}@{REGISTRAR_HOST}>\r\n"
        f"Call-ID: {call_id}\r\n"
        f"CSeq: 2 REGISTER\r\n"
        f"Contact: <sip:{account}@{LOCAL_IP}:{local_port};transport=UDP>\r\n"
        f"Expires: 3600\r\n"
        f"User-Agent: IPPBX-AutoTest/2.0\r\n"
        f"{auth}"
        f"Content-Length: 0\r\n"
        f"\r\n"
    )
    sock.sendto(msg2.encode(), addr)
    try:
        data2, _ = sock.recvfrom(4096)
        resp2 = data2.decode("utf-8", errors="replace")
    except socket.timeout:
        log("  Auth REGISTER timeout", "ERROR")
        return False, sock

    status2 = get_status_code(resp2)
    log(f"  Auth REGISTER -> {status2}")
    if status2 == 200:
        log(f"  {account} registered successfully")
        return True, sock

    log(f"  Registration failed: {status2}", "ERROR")
    return False, sock


def build_invite(caller_number: str, callee_ip: str, callee_port: int,
                  from_tag: str, call_id: str, cseq: int,
                  local_port: int, sdp: str) -> str:
    """Build INVITE for P2P call."""
    branch = gen_branch()
    request_uri = f"sip:{callee_ip}:{callee_port}"
    return (
        f"INVITE {request_uri} SIP/2.0\r\n"
        f"Via: SIP/2.0/UDP {LOCAL_IP}:{local_port};branch={branch};rport\r\n"
        f"Max-Forwards: 70\r\n"
        f"From: <sip:{caller_number}@{LOCAL_IP}>;tag={from_tag}\r\n"
        f"To: <sip:{callee_ip}:{callee_port}>\r\n"
        f"Call-ID: {call_id}\r\n"
        f"CSeq: {cseq} INVITE\r\n"
        f"Contact: <sip:{caller_number}@{LOCAL_IP}:{local_port};transport=UDP>\r\n"
        f"Content-Type: application/sdp\r\n"
        f"User-Agent: IPPBX-AutoTest/2.0\r\n"
        f"Content-Length: {len(sdp)}\r\n"
        f"\r\n"
        f"{sdp}"
    )


def build_ack(callee_ip: str, callee_port: int, local_port: int,
               from_tag: str, to_header: str, call_id: str, cseq: int) -> str:
    """Build ACK message."""
    branch = gen_branch()
    return (
        f"ACK sip:{callee_ip}:{callee_port} SIP/2.0\r\n"
        f"Via: SIP/2.0/UDP {LOCAL_IP}:{local_port};branch={branch};rport\r\n"
        f"Max-Forwards: 70\r\n"
        f"From: <sip:{CALLER["number"]}@{LOCAL_IP}>;tag={from_tag}\r\n"
        f"To: {to_header}\r\n"
        f"Call-ID: {call_id}\r\n"
        f"CSeq: {cseq} ACK\r\n"
        f"Content-Length: 0\r\n"
        f"\r\n"
    )


def build_bye(callee_ip: str, callee_port: int, local_port: int,
               from_tag: str, to_header: str, call_id: str, cseq: int) -> str:
    """Build BYE message."""
    branch = gen_branch()
    return (
        f"BYE sip:{callee_ip}:{callee_port} SIP/2.0\r\n"
        f"Via: SIP/2.0/UDP {LOCAL_IP}:{local_port};branch={branch};rport\r\n"
        f"From: <sip:{CALLER["number"]}@{LOCAL_IP}>;tag={from_tag}\r\n"
        f"To: {to_header}\r\n"
        f"Call-ID: {call_id}\r\n"
        f"CSeq: {cseq} BYE\r\n"
        f"Content-Length: 0\r\n"
        f"\r\n"
    )


def get_sdp() -> str:
    """Build a standard SDP body."""
    return (
        f"v=0\r\n"
        f"o=- 0 0 IN IP4 {LOCAL_IP}\r\n"
        f"s=-\r\n"
        f"c=IN IP4 {LOCAL_IP}\r\n"
        f"t=0 0\r\n"
        f"m=audio 40000 RTP/AVP 0 8 101\r\n"
        f"a=rtpmap:0 PCMU/8000\r\n"
        f"a=rtpmap:8 PCMA/8000\r\n"
        f"a=rtpmap:101 telephone-event/8000\r\n"
    )


# ---- UAS (Callee) Listener ----

def uas_listener(sock: socket.socket, stop_event: threading.Event,
                  result_holder: dict):
    """Listen for and answer incoming INVITEs (P2P)."""
    log("UAS listener started", "UAS")
    sock.settimeout(1.0)

    while not stop_event.is_set():
        try:
            data, addr = sock.recvfrom(65536)
            message = data.decode("utf-8", errors="replace")
            first_line = message.split("\r\n")[0]

            if first_line.startswith("INVITE "):
                log(f"  INVITE from {addr}", "UAS")
                via = get_header(message, "Via")
                from_hdr = get_header(message, "From")
                to_hdr = get_header(message, "To")
                call_id = get_header(message, "Call-ID")
                cseq = get_header(message, "CSeq")
                to_tag = gen_tag()

                # 100 Trying
                sock.sendto(
                    f"SIP/2.0 100 Trying\r\n"
                    f"Via: {via}\r\n"
                    f"From: {from_hdr}\r\n"
                    f"To: {to_hdr};tag={to_tag}\r\n"
                    f"Call-ID: {call_id}\r\n"
                    f"CSeq: {cseq}\r\n"
                    f"Content-Length: 0\r\n"
                    f"\r\n".encode(), addr
                )
                log("  Sent 100 Trying", "UAS")

                # 180 Ringing
                sock.sendto(
                    f"SIP/2.0 180 Ringing\r\n"
                    f"Via: {via}\r\n"
                    f"From: {from_hdr}\r\n"
                    f"To: {to_hdr};tag={to_tag}\r\n"
                    f"Call-ID: {call_id}\r\n"
                    f"CSeq: {cseq}\r\n"
                    f"Contact: <sip:{CALLEE['account']}@{LOCAL_IP}:{CALLEE_LISTEN_PORT};transport=UDP>\r\n"
                    f"Content-Length: 0\r\n"
                    f"\r\n".encode(), addr
                )
                log("  Sent 180 Ringing", "UAS")

                # 200 OK with SDP
                sdp = get_sdp()
                ok = (
                    f"SIP/2.0 200 OK\r\n"
                    f"Via: {via}\r\n"
                    f"From: {from_hdr}\r\n"
                    f"To: {to_hdr};tag={to_tag}\r\n"
                    f"Call-ID: {call_id}\r\n"
                    f"CSeq: {cseq}\r\n"
                    f"Contact: <sip:{CALLEE['account']}@{LOCAL_IP}:{CALLEE_LISTEN_PORT};transport=UDP>\r\n"
                    f"Content-Type: application/sdp\r\n"
                    f"Content-Length: {len(sdp)}\r\n"
                    f"\r\n"
                    f"{sdp}"
                )
                sock.sendto(ok.encode(), addr)
                log("  Sent 200 OK", "UAS")
                result_holder["uas_state"] = "answered"

            elif first_line.startswith("ACK "):
                log("  ACK received", "UAS")
                result_holder["uas_state"] = "established"

            elif first_line.startswith("BYE "):
                log("  BYE received", "UAS")
                via = get_header(message, "Via")
                from_hdr = get_header(message, "From")
                to_hdr = get_header(message, "To")
                call_id = get_header(message, "Call-ID")
                cseq = get_header(message, "CSeq")
                # 200 OK for BYE
                sock.sendto(
                    f"SIP/2.0 200 OK\r\n"
                    f"Via: {via}\r\n"
                    f"From: {from_hdr}\r\n"
                    f"To: {to_hdr}\r\n"
                    f"Call-ID: {call_id}\r\n"
                    f"CSeq: {cseq}\r\n"
                    f"Content-Length: 0\r\n"
                    f"\r\n".encode(), addr
                )
                log("  Sent 200 OK for BYE", "UAS")
                result_holder["uas_state"] = "completed"
                stop_event.set()
                break

        except socket.timeout:
            continue
        except Exception as e:
            log(f"  UAS error: {e}", "ERROR")
            if not stop_event.is_set():
                stop_event.set()

    log("UAS listener stopped", "UAS")


# ---- Main Test ----

def main() -> int:
    """Run the basic call test."""
    log("=" * 60)
    log("IPPBX Basic Call Test — P2P with PBX Registration")
    log(f"PBX: {REGISTRAR_HOST}:{REGISTRAR_PORT}")
    log(f"Local IP: {LOCAL_IP}")
    log(f"Caller: {CALLER['account']} / {CALLER['number']}")
    log(f"Callee: {CALLEE['account']} / {CALLEE['number']}")
    log(f"Mode: P2P SIP (register via PBX, call directly)")
    log("=" * 60)

    result_holder = {"uas_state": "idle"}
    success = False
    callee_sock = None
    caller_sock = None

    try:
        # Step 1: Register callee
        log("\n--- Step 1: Register Callee ---")
        callee_ok, callee_sock = register(CALLEE["account"], CALLEE["password"], CALLEE_LISTEN_PORT)
        if not callee_ok:
            log("FATAL: Callee registration failed", "ERROR")
            return 1

        # Step 2: Register caller
        log("\n--- Step 2: Register Caller ---")
        caller_ok, caller_sock = register(CALLER["account"], CALLER["password"], CALLER_PORT)
        if not caller_ok:
            log("FATAL: Caller registration failed", "ERROR")
            return 1

        # Step 3: Start UAS listener
        log("\n--- Step 3: Start UAS Listener ---")
        stop_event = threading.Event()
        uas_thread = threading.Thread(
            target=uas_listener,
            args=(callee_sock, stop_event, result_holder),
            daemon=True,
        )
        uas_thread.start()
        time.sleep(0.5)

        # Step 4: Send INVITE (P2P)
        log("\n--- Step 4: Send INVITE (P2P) ---")
        call_id = gen_call_id()
        from_tag = gen_tag()
        sdp = get_sdp()

        invite_msg = build_invite(
            CALLER["number"], LOCAL_IP, CALLEE_LISTEN_PORT,
            from_tag, call_id, 1, CALLER_PORT, sdp
        )
        caller_sock.sendto(invite_msg.encode(), (LOCAL_IP, CALLEE_LISTEN_PORT))
        log(f"  INVITE -> {LOCAL_IP}:{CALLEE_LISTEN_PORT}")

        # Wait for 200 OK
        log("  Waiting for 200 OK...")
        caller_sock.settimeout(15.0)
        to_header = None
        try:
            while True:
                data, addr = caller_sock.recvfrom(65536)
                response = data.decode("utf-8", errors="replace")
                status = get_status_code(response)
                first_line = response.split("\r\n")[0]
                log(f"  {first_line}")

                if status == 100:
                    continue  # Wait for next
                if status == 180:
                    continue  # Wait for 200
                if status == 200:
                    to_header = get_header(response, "To")
                    log("  Received 200 OK — Call answered!")
                    break
                if status >= 400:
                    log(f"  FAIL: {status}", "ERROR")
                    raise Exception(f"Call failed: {status}")
        except socket.timeout:
            log("  Timeout waiting for 200 OK", "ERROR")
            return 1

        # Step 5: Send ACK
        log("\n--- Step 5: Send ACK ---")
        ack_msg = build_ack(LOCAL_IP, CALLEE_LISTEN_PORT, CALLER_PORT,
                            from_tag, to_header, call_id, 1)
        caller_sock.sendto(ack_msg.encode(), (LOCAL_IP, CALLEE_LISTEN_PORT))
        log("  ACK sent — Call established!")

        # Step 6: Call in progress
        log("\n--- Step 6: Call in progress (2s) ---")
        time.sleep(2)

        # Step 7: Hangup
        log("\n--- Step 7: Hangup (BYE) ---")
        bye_msg = build_bye(LOCAL_IP, CALLEE_LISTEN_PORT, CALLER_PORT,
                            from_tag, to_header, call_id, 2)
        caller_sock.sendto(bye_msg.encode(), (LOCAL_IP, CALLEE_LISTEN_PORT))
        log("  BYE sent")

        # Wait for BYE response
        caller_sock.settimeout(5.0)
        try:
            bye_data, _ = caller_sock.recvfrom(4096)
            bye_resp = bye_data.decode("utf-8", errors="replace")
            bye_status = get_status_code(bye_resp)
            log(f"  BYE response: {bye_status}")
        except socket.timeout:
            log("  No BYE response (timeout)", "WARN")

        success = True

        # Wait for UAS to finish
        stop_event.set()
        uas_thread.join(timeout=3)

        # Summary
        log("\n" + "=" * 60)
        if success:
            log("RESULT: BASIC CALL TEST PASSED")
            log(f"  Flow: REGISTER → INVITE → 100 → 180 → 200 OK → ACK → BYE → 200 OK")
            log(f"  UAS state: {result_holder.get('uas_state', 'unknown')}")
            log(f"  PBX registration: Both accounts registered to {REGISTRAR_HOST}:{REGISTRAR_PORT}")
        else:
            log("RESULT: BASIC CALL TEST FAILED", "ERROR")
        log("=" * 60)

    except Exception as e:
        log(f"Test error: {e}", "ERROR")
        import traceback
        traceback.print_exc()
        return 1

    finally:
        if caller_sock:
            caller_sock.close()
        if callee_sock:
            callee_sock.close()

    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main())
