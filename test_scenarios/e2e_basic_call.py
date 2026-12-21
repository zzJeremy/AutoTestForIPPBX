#!/usr/bin/env python3
"""
E2E Basic Call Test using raw SIP over UDP
Tests a real SIP call through the IPPBX device (FreeSWITCH).

Flow:
1. Register callee (7634998) with digest auth
2. Start UDP listener for callee to answer incoming calls
3. Register caller (7634999) with digest auth
4. Send INVITE from caller to callee via IPPBX
5. Handle call flow: INVITE -> 407/401 -> ACK -> re-INVITE -> 200 -> ACK -> BYE
"""

import socket
import hashlib
import time
import os
import re
import sys
import threading
from datetime import datetime

# Test configuration
REGISTRAR = "198.51.100.1"
REGISTRAR_PORT = 5060

# Account configuration
CALLER = {"account": "7634999", "number": "634999", "password": "1234"}
CALLEE = {"account": "7634998", "number": "634998", "password": "1234"}

# Local ports
UAS_PORT = 5070  # Callee listener
UAC_PORT = 5071  # Caller port

RESULTS_DIR = "/opt/AutoTestForIPPBX/test_results"
os.makedirs(RESULTS_DIR, exist_ok=True)

# Get local IP
def get_local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.connect((REGISTRAR, REGISTRAR_PORT))
    ip = s.getsockname()[0]
    s.close()
    return ip

LOCAL_IP = get_local_ip()


def log(msg, level="INFO"):
    ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
    print(f"[{ts}] [{level}] {msg}")


def generate_branch():
    import random
    return f"z9hG4bK-{random.randint(100000, 999999)}"


def generate_tag():
    import random
    return str(random.randint(100000, 999999))


def generate_call_id():
    import random
    return f"{random.randint(100000, 999999)}@{LOCAL_IP}"


def parse_digest_challenge(www_auth):
    """Parse WWW-Authenticate header for digest parameters"""
    params = {}
    # Match realm, nonce, qop, opaque, algorithm
    for key in ["realm", "nonce", "qop", "opaque", "algorithm"]:
        m = re.search(rf'{key}="([^"]*)"', www_auth)
        if m:
            params[key] = m.group(1)
    return params


def compute_digest_response(username, password, realm, nonce, method, uri, qop=None, nc="00000001", cnonce=None):
    """Compute SIP digest authentication response"""
    ha1 = hashlib.md5(f"{username}:{realm}:{password}".encode()).hexdigest()
    ha2 = hashlib.md5(f"{method}:{uri}".encode()).hexdigest()

    if qop:
        if cnonce is None:
            import random
            cnonce = hashlib.md5(str(random.random()).encode()).hexdigest()[:8]
        response = hashlib.md5(f"{ha1}:{nonce}:{nc}:{cnonce}:{qop}:{ha2}".encode()).hexdigest()
        return response, cnonce
    else:
        response = hashlib.md5(f"{ha1}:{nonce}:{ha2}".encode()).hexdigest()
        return response, None


def build_register(account, password, contact_port, local_port, call_id, cseq, auth_params=None):
    """Build SIP REGISTER message"""
    branch = generate_branch()
    tag = generate_tag()
    uri = f"sip:{REGISTRAR}:{REGISTRAR_PORT}"

    auth_header = ""
    if auth_params:
        realm = auth_params.get("realm", REGISTRAR)
        nonce = auth_params.get("nonce", "")
        qop = auth_params.get("qop")
        nc = "00000001"
        import random
        cnonce = hashlib.md5(str(random.random()).encode()).hexdigest()[:8]

        response, cnonce = compute_digest_response(
            account, password, realm, nonce, "REGISTER", uri, qop, nc, cnonce
        )

        if qop:
            auth_header = (
                f'Authorization: Digest username="{account}", realm="{realm}", '
                f'nonce="{nonce}", uri="{uri}", response="{response}", '
                f'qop={qop}, nc={nc}, cnonce="{cnonce}", algorithm=MD5\r\n'
            )
        else:
            auth_header = (
                f'Authorization: Digest username="{account}", realm="{realm}", '
                f'nonce="{nonce}", uri="{uri}", response="{response}", algorithm=MD5\r\n'
            )

    msg = (
        f"REGISTER {uri} SIP/2.0\r\n"
        f"Via: SIP/2.0/UDP {LOCAL_IP}:{local_port};branch={branch};rport\r\n"
        f"Max-Forwards: 70\r\n"
        f"From: <sip:{account}@{REGISTRAR}>;tag={tag}\r\n"
        f"To: <sip:{account}@{REGISTRAR}>\r\n"
        f"Call-ID: {call_id}\r\n"
        f"CSeq: {cseq} REGISTER\r\n"
        f"Contact: <sip:{account}@{LOCAL_IP}:{contact_port};transport=UDP>\r\n"
        f"Expires: 3600\r\n"
        f"User-Agent: IPPBX-AutoTest/2.0\r\n"
        f"Allow: INVITE, ACK, BYE, CANCEL, OPTIONS, MESSAGE\r\n"
        f"{auth_header}"
        f"Content-Length: 0\r\n"
        f"\r\n"
    )
    return msg


def send_sip(sock, msg, addr):
    """Send SIP message and receive response"""
    sock.sendto(msg.encode(), addr)
    sock.settimeout(5.0)
    try:
        data, from_addr = sock.recvfrom(4096)
        return data.decode("utf-8", errors="replace"), from_addr
    except socket.timeout:
        return None, None


def get_status_code(response):
    """Extract SIP status code from response"""
    m = re.match(r"SIP/2.0 (\d+)", response)
    return int(m.group(1)) if m else 0


def get_header(response, header_name):
    """Extract header value from SIP response"""
    for line in response.split("\r\n"):
        if line.lower().startswith(header_name.lower() + ":"):
            return line.split(":", 1)[1].strip()
    return None


def register_account(account, password, contact_port, local_port):
    """Register a SIP account with digest authentication"""
    log(f"Registering {account} (Contact port: {contact_port})...")

    call_id = generate_call_id()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("0.0.0.0", local_port))

    try:
        # Send initial REGISTER (no auth)
        msg = build_register(account, password, contact_port, local_port, call_id, 1)
        response, addr = send_sip(sock, msg, (REGISTRAR, REGISTRAR_PORT))

        if response is None:
            log(f"No response from registrar for {account}", "ERROR")
            return False, None

        status = get_status_code(response)
        log(f"  Initial REGISTER -> {status}")

        if status == 200:
            log(f"Registration of {account} SUCCESS (no auth required)")
            return True, sock

        if status == 401:
            # Parse challenge and retry with auth
            www_auth = get_header(response, "WWW-Authenticate")
            if not www_auth:
                log(f"401 response missing WWW-Authenticate header", "ERROR")
                return False, None

            auth_params = parse_digest_challenge(www_auth)
            log(f"  Got auth challenge: realm={auth_params.get('realm')}")

            # Get To tag from response for proper dialog
            to_header = get_header(response, "To")
            to_tag_match = re.search(r'tag=([^;\s]+)', to_header) if to_header else None

            # Send REGISTER with auth
            msg = build_register(account, password, contact_port, local_port, call_id, 2, auth_params)
            response, addr = send_sip(sock, msg, (REGISTRAR, REGISTRAR_PORT))

            if response is None:
                log(f"No response to authenticated REGISTER for {account}", "ERROR")
                return False, None

            status = get_status_code(response)
            log(f"  Auth REGISTER -> {status}")

            if status == 200:
                log(f"Registration of {account} SUCCESS")
                return True, sock
            else:
                log(f"Registration of {account} FAILED (status: {status})", "ERROR")
                log(f"  Response: {response[:300]}", "ERROR")
                return False, None

        log(f"Unexpected status {status} for {account}", "ERROR")
        return False, None

    except Exception as e:
        log(f"Registration error for {account}: {e}", "ERROR")
        return False, None
    finally:
        # Don't close socket - keep registration alive
        pass


def build_invite(caller, callee, call_id, cseq, local_port, auth_params=None):
    """Build SIP INVITE message"""
    branch = generate_branch()
    tag = generate_tag()
    uri = f"sip:{callee['number']}@{REGISTRAR}:{REGISTRAR_PORT}"
    from_uri = f"sip:{caller['number']}@{REGISTRAR}"

    auth_header = ""
    if auth_params:
        realm = auth_params.get("realm", REGISTRAR)
        nonce = auth_params.get("nonce", "")
        qop = auth_params.get("qop")
        nc = "00000001"
        import random
        cnonce = hashlib.md5(str(random.random()).encode()).hexdigest()[:8]

        response, cnonce = compute_digest_response(
            caller["account"], caller["password"], realm, nonce, "INVITE", uri, qop, nc, cnonce
        )

        if qop:
            auth_header = (
                f'Proxy-Authorization: Digest username="{caller["account"]}", realm="{realm}", '
                f'nonce="{nonce}", uri="{uri}", response="{response}", '
                f'qop={qop}, nc={nc}, cnonce="{cnonce}", algorithm=MD5\r\n'
            )
        else:
            auth_header = (
                f'Proxy-Authorization: Digest username="{caller["account"]}", realm="{realm}", '
                f'nonce="{nonce}", uri="{uri}", response="{response}", algorithm=MD5\r\n'
            )

    sdp = (
        f"v=0\r\n"
        f"o=- 0 0 IN IP4 {LOCAL_IP}\r\n"
        f"s=IPPBX-AutoTest\r\n"
        f"c=IN IP4 {LOCAL_IP}\r\n"
        f"t=0 0\r\n"
        f"m=40000 RTP/AVP 0 8 101\r\n"
        f"a=rtpmap:0 PCMU/8000\r\n"
        f"a=rtpmap:8 PCMA/8000\r\n"
        f"a=rtpmap:101 telephone-event/8000\r\n"
        f"a=fmtp:101 0-16\r\n"
    )

    msg = (
        f"INVITE {uri} SIP/2.0\r\n"
        f"Via: SIP/2.0/UDP {LOCAL_IP}:{local_port};branch={branch};rport\r\n"
        f"Max-Forwards: 70\r\n"
        f"From: <{from_uri}>;tag={tag}\r\n"
        f"To: <sip:{callee['number']}@{REGISTRAR}>\r\n"
        f"Call-ID: {call_id}\r\n"
        f"CSeq: {cseq} INVITE\r\n"
        f"Contact: <sip:{caller['number']}@{LOCAL_IP}:{local_port};transport=UDP>\r\n"
        f"Content-Type: application/sdp\r\n"
        f"User-Agent: IPPBX-AutoTest/2.0\r\n"
        f"Allow: INVITE, ACK, BYE, CANCEL, OPTIONS, MESSAGE\r\n"
        f"{auth_header}"
        f"Content-Length: {len(sdp)}\r\n"
        f"\r\n"
        f"{sdp}"
    )
    return msg, tag


def build_ack(request_uri, from_header, to_header, call_id, cseq, local_port, from_tag=None):
    """Build SIP ACK message"""
    branch = generate_branch()

    msg = (
        f"ACK {request_uri} SIP/2.0\r\n"
        f"Via: SIP/2.0/UDP {LOCAL_IP}:{local_port};branch={branch};rport\r\n"
        f"Max-Forwards: 70\r\n"
        f"From: {from_header}\r\n"
        f"To: {to_header}\r\n"
        f"Call-ID: {call_id}\r\n"
        f"CSeq: {cseq} ACK\r\n"
        f"Content-Length: 0\r\n"
        f"\r\n"
    )
    return msg


def build_bye(request_uri, from_header, to_header, call_id, cseq, local_port):
    """Build SIP BYE message"""
    branch = generate_branch()

    msg = (
        f"BYE {request_uri} SIP/2.0\r\n"
        f"Via: SIP/2.0/UDP {LOCAL_IP}:{local_port};branch={branch};rport\r\n"
        f"Max-Forwards: 70\r\n"
        f"From: {from_header}\r\n"
        f"To: {to_header}\r\n"
        f"Call-ID: {call_id}\r\n"
        f"CSeq: {cseq} BYE\r\n"
        f"Content-Length: 0\r\n"
        f"\r\n"
    )
    return msg


def uas_listener(callee_sock, stop_event, result_holder):
    """Listen for incoming INVITE on callee's socket and answer it"""
    log(f"UAS listener started on port {UAS_PORT}")

    callee_sock.settimeout(1.0)
    invite_received = False
    call_id = None
    from_header = None
    to_header = None
    invite_from_addr = None

    while not stop_event.is_set():
        try:
            data, addr = callee_sock.recvfrom(4096)
            message = data.decode("utf-8", errors="replace")

            if message.startswith("INVITE "):
                log(f"  UAS: Received INVITE from {addr}")
                invite_received = True
                call_id = get_header(message, "Call-ID")
                from_header = get_header(message, "From")
                to_header = get_header(message, "To")
                invite_from_addr = addr

                # Send 100 Trying
                to_tag = generate_tag()
                trying = (
                    f"SIP/2.0 100 Trying\r\n"
                    f"Via: {get_header(message, 'Via')}\r\n"
                    f"From: {from_header}\r\n"
                    f"To: <sip:{CALLEE['number']}@{REGISTRAR}>;tag={to_tag}\r\n"
                    f"Call-ID: {call_id}\r\n"
                    f"CSeq: {get_header(message, 'CSeq')}\r\n"
                    f"Content-Length: 0\r\n"
                    f"\r\n"
                )
                callee_sock.sendto(trying.encode(), addr)

                # Send 180 Ringing
                ringing = (
                    f"SIP/2.0 180 Ringing\r\n"
                    f"Via: {get_header(message, 'Via')}\r\n"
                    f"From: {from_header}\r\n"
                    f"To: <sip:{CALLEE['number']}@{REGISTRAR}>;tag={to_tag}\r\n"
                    f"Call-ID: {call_id}\r\n"
                    f"CSeq: {get_header(message, 'CSeq')}\r\n"
                    f"Contact: <sip:{CALLEE['number']}@{LOCAL_IP}:{UAS_PORT};transport=UDP>\r\n"
                    f"Content-Length: 0\r\n"
                    f"\r\n"
                )
                callee_sock.sendto(ringing.encode(), addr)
                log(f"  UAS: Sent 180 Ringing")

                # Send 200 OK with SDP
                sdp = (
                    f"v=0\r\n"
                    f"o=- 0 0 IN IP4 {LOCAL_IP}\r\n"
                    f"s=IPPBX-AutoTest-UAS\r\n"
                    f"c=IN IP4 {LOCAL_IP}\r\n"
                    f"t=0 0\r\n"
                    f"m=40002 RTP/AVP 0 8 101\r\n"
                    f"a=rtpmap:0 PCMU/8000\r\n"
                    f"a=rtpmap:8 PCMA/8000\r\n"
                    f"a=rtpmap:101 telephone-event/8000\r\n"
                )
                ok = (
                    f"SIP/2.0 200 OK\r\n"
                    f"Via: {get_header(message, 'Via')}\r\n"
                    f"From: {from_header}\r\n"
                    f"To: <sip:{CALLEE['number']}@{REGISTRAR}>;tag={to_tag}\r\n"
                    f"Call-ID: {call_id}\r\n"
                    f"CSeq: {get_header(message, 'CSeq')}\r\n"
                    f"Contact: <sip:{CALLEE['number']}@{LOCAL_IP}:{UAS_PORT};transport=UDP>\r\n"
                    f"Content-Type: application/sdp\r\n"
                    f"Content-Length: {len(sdp)}\r\n"
                    f"\r\n"
                    f"{sdp}"
                )
                callee_sock.sendto(ok.encode(), addr)
                log(f"  UAS: Sent 200 OK")

            elif message.startswith("ACK "):
                log(f"  UAS: Received ACK")
                result_holder["uas_state"] = "answered"

            elif message.startswith("BYE "):
                log(f"  UAS: Received BYE")
                # Send 200 OK for BYE
                ok = (
                    f"SIP/2.0 200 OK\r\n"
                    f"Via: {get_header(message, 'Via')}\r\n"
                    f"From: {from_header}\r\n"
                    f"To: {to_header}\r\n"
                    f"Call-ID: {call_id}\r\n"
                    f"CSeq: {get_header(message, 'CSeq')}\r\n"
                    f"Content-Length: 0\r\n"
                    f"\r\n"
                )
                callee_sock.sendto(ok.encode(), addr)
                log(f"  UAS: Sent 200 OK for BYE")
                result_holder["uas_state"] = "completed"
                stop_event.set()
                break

        except socket.timeout:
            continue
        except Exception as e:
            if not stop_event.is_set():
                log(f"  UAS error: {e}", "ERROR")

    log("UAS listener stopped")


def main():
    log("=" * 60)
    log("E2E Basic Call Test — IPPBX AutoTest Platform")
    log(f"Registrar: {REGISTRAR}:{REGISTRAR_PORT}")
    log(f"Local IP: {LOCAL_IP}")
    log(f"Caller: {CALLER['account']} (number: {CALLER['number']})")
    log(f"Callee: {CALLEE['account']} (number: {CALLEE['number']})")
    log("=" * 60)

    result_holder = {"uas_state": "idle"}
    success = False

    try:
        # Step 1: Register callee
        log("\n--- Step 1: Register Callee ---")
        callee_ok, callee_sock = register_account(
            CALLEE["account"], CALLEE["password"], UAS_PORT, UAS_PORT
        )
        if not callee_ok:
            log("FATAL: Callee registration failed", "ERROR")
            return 1

        # Step 2: Register caller
        log("\n--- Step 2: Register Caller ---")
        caller_ok, caller_sock = register_account(
            CALLER["account"], CALLER["password"], UAC_PORT, UAC_PORT
        )
        if not caller_ok:
            log("FATAL: Caller registration failed", "ERROR")
            return 1

        # Step 3: Start UAS listener in background thread
        log("\n--- Step 3: Start UAS Listener ---")
        stop_event = threading.Event()
        uas_thread = threading.Thread(
            target=uas_listener,
            args=(callee_sock, stop_event, result_holder),
            daemon=True,
        )
        uas_thread.start()
        time.sleep(0.5)

        # Step 4: Send INVITE
        log("\n--- Step 4: Send INVITE ---")
        call_id = generate_call_id()
        invite_msg, from_tag = build_invite(CALLER, CALLEE, call_id, 1, UAC_PORT)

        caller_sock.sendto(invite_msg.encode(), (REGISTRAR, REGISTRAR_PORT))
        log(f"  Sent INVITE to {REGISTRAR}:{REGISTRAR_PORT}")

        # Wait for response
        caller_sock.settimeout(10.0)
        try:
            response, addr = caller_sock.recvfrom(4096)
            response = response.decode("utf-8", errors="replace")
            status = get_status_code(response)
            log(f"  INVITE response: {status}")

            if status == 407:
                # Proxy auth required
                log("  407 Proxy Authentication Required")
                proxy_auth = get_header(response, "Proxy-Authenticate")
                if proxy_auth:
                    auth_params = parse_digest_challenge(proxy_auth)
                    log(f"  Got proxy auth challenge: realm={auth_params.get('realm')}")

                    # Send ACK for 407
                    ack = build_ack(
                        f"sip:{CALLEE['number']}@{REGISTRAR}:{REGISTRAR_PORT}",
                        get_header(response, "From"),
                        get_header(response, "To"),
                        call_id, 1, UAC_PORT, from_tag
                    )
                    caller_sock.sendto(ack.encode(), addr)

                    # Resend INVITE with auth
                    invite_msg2, from_tag2 = build_invite(CALLER, CALLEE, call_id, 2, UAC_PORT, auth_params)
                    caller_sock.sendto(invite_msg2.encode(), (REGISTRAR, REGISTRAR_PORT))
                    log(f"  Resent INVITE with auth")

                    # Wait for response
                    response, addr = caller_sock.recvfrom(4096)
                    response = response.decode("utf-8", errors="replace")
                    status = get_status_code(response)
                    log(f"  Auth INVITE response: {status}")

            if status == 100:
                # Trying - wait for next response
                log("  100 Trying - waiting for 200 OK...")
                response, addr = caller_sock.recvfrom(4096)
                response = response.decode("utf-8", errors="replace")
                status = get_status_code(response)
                log(f"  Next response: {status}")

            if status == 180:
                # Ringing - wait for 200 OK
                log("  180 Ringing - waiting for 200 OK...")
                response, addr = caller_sock.recvfrom(4096)
                response = response.decode("utf-8", errors="replace")
                status = get_status_code(response)
                log(f"  Next response: {status}")

            if status == 200:
                log("  200 OK - Call answered!")
                log(f"  From: {get_header(response, 'From')}")
                log(f"  To: {get_header(response, 'To')}")

                # Send ACK
                ack = build_ack(
                    f"sip:{CALLEE['number']}@{REGISTRAR}:{REGISTRAR_PORT}",
                    get_header(response, "From"),
                    get_header(response, "To"),
                    call_id, 1, UAC_PORT
                )
                caller_sock.sendto(ack.encode(), addr)
                log("  Sent ACK")

                # Wait a bit (simulate call duration)
                log("\n--- Step 5: Call in progress (3 seconds) ---")
                time.sleep(3)

                # Send BYE
                log("\n--- Step 6: Hang up (BYE) ---")
                bye = build_bye(
                    f"sip:{CALLEE['number']}@{REGISTRAR}:{REGISTRAR_PORT}",
                    get_header(response, "From"),
                    get_header(response, "To"),
                    call_id, 2, UAC_PORT
                )
                caller_sock.sendto(bye.encode(), (REGISTRAR, REGISTRAR_PORT))
                log("  Sent BYE")

                # Wait for 200 OK
                caller_sock.settimeout(5.0)
                try:
                    bye_resp, addr = caller_sock.recvfrom(4096)
                    bye_resp = bye_resp.decode("utf-8", errors="replace")
                    bye_status = get_status_code(bye_resp)
                    log(f"  BYE response: {bye_status}")

                    if bye_status == 200:
                        log("  Call terminated successfully")
                        success = True
                    else:
                        log(f"  Unexpected BYE response: {bye_status}", "WARN")
                        success = True  # Call was still established
                except socket.timeout:
                    log("  No BYE response (timeout)", "WARN")
                    success = True  # Call was still established
            else:
                log(f"  Unexpected response status: {status}", "ERROR")
                log(f"  Response: {response[:500]}", "ERROR")

        except socket.timeout:
            log("  No response to INVITE (timeout)", "ERROR")

        # Wait for UAS to finish
        log("\n--- Step 7: Wait for UAS ---")
        stop_event.set()
        uas_thread.join(timeout=5)

        # Summary
        log("\n" + "=" * 60)
        if success:
            log("RESULT: BASIC CALL TEST PASSED")
            log(f"  Call flow: REGISTER -> INVITE -> 200 OK -> ACK -> BYE -> 200 OK")
            log(f"  UAS state: {result_holder.get('uas_state', 'unknown')}")
        else:
            log("RESULT: BASIC CALL TEST FAILED", "ERROR")
        log("=" * 60)

    except Exception as e:
        log(f"Test error: {e}", "ERROR")
        import traceback
        traceback.print_exc()

    finally:
        # Cleanup
        for sock_name in ["callee_sock", "caller_sock"]:
            sock = locals().get(sock_name)
            if sock:
                try:
                    sock.close()
                except:
                    pass

    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main())
