# ADR 001: Unix Socket + JSON-RPC for FastAPI↔SipManager IPC

**Status**: Adopted

**Date**: 2026-06-24

**Author**: Architecture Team

---

## Context

The AutoTestForIPPBX platform requires reliable inter-process communication between the FastAPI HTTP server and the SipManager daemon. SipManager is a separate process (managed by systemd) that owns the lifecycle of `SipUserAgent` instances — each representing an IPPBX terminal.

The FastAPI server receives HTTP requests from the web UI / API clients, translates them into SIP operations, and must forward them to SipManager for execution. The IPC mechanism must:

1. Support bidirectional command-response semantics (request → response)
2. Provide 1:N command routing (one FastAPI → many UAs)
3. Be secure against external access (no network exposure)
4. Have minimal latency (SIP call setup timing is critical)
5. Be simple to implement and debug

---

## Options Considered

### Option 1: HTTP Localhost (127.0.0.1 + auth token)

SipManager exposes an HTTP server on `127.0.0.1:<port>`. FastAPI sends RESTful requests.

- **Pros**: Familiar REST paradigm, debuggable with `curl`, standard tooling
- **Cons**:
  - Port management — must track available ports, avoid conflicts with other services
  - Authentication required — `127.0.0.1` is accessible to any local process; requires bearer token or similar
  - HTTP overhead — full request/response parsing, connection headers, keep-alive management
  - Slightly higher latency than Unix sockets (TCP loopback vs. socket file)
  - HAProxy / nginx in front of FastAPI adds another network hop

### Option 2: Unix Domain Socket + JSON-RPC

SipManager creates a Unix socket at `/run/sipp/manager.sock`. FastAPI connects and sends JSON-RPC messages delimited by newlines.

- **Pros**:
  - No port management — socket file path is fixed
  - Filesystem-level security — `chmod 0o600` restricts to owner
  - No network exposure — socket is purely filesystem-local, unreachable from other hosts
  - Lower latency than TCP loopback (kernel bypass for local communication)
  - Simpler protocol than HTTP — just write JSON, read JSON, no headers
- **Cons**:
  - Less debuggable — need `socat` or `nc -U` instead of `curl`
  - Must manage socket lifecycle — stale socket cleanup on crash
  - No built-in streaming — each request is strictly paired to one response

### Option 3: Shared Memory (multiprocessing.shared_memory)

FastAPI and SipManager communicate through a shared memory region with a lock file.

- **Pros**: Extremely low latency (zero-copy)
- **Cons**:
  - Complex synchronization — lock file arbitration, spin locks
  - Crash recovery — shared memory segments persist after process death
  - Limited payload size — memory mapped region has fixed size
  - No natural request-response pairing — need to implement message framing
  - Hard to debug — `xxd /dev/shm/segment` is not user-friendly

---

## Decision

**Adopt Option 2: Unix Domain Socket + JSON-RPC** with the following specifics:

- **Transport**: `AF_UNIX` `SOCK_STREAM` (stream socket, not datagram)
- **Framing**: Line-delimited JSON — each JSON object is exactly one line (`\n` terminated). No special serialization library; `json.dumps(obj)` + `\n` on write, `readline() + json.loads()` on read.
- **Protocol**: [JSON-RPC 2.0](https://www.jsonrpc.org/specification)
  - Request: `{"jsonrpc": "2.0", "method": "make_call", "params": {"terminal_id": "1001", "target": "2001"}, "id": 1}`
  - Response: `{"jsonrpc": "2.0", "result": {"call_id": "abc123"}, "id": 1}`
  - Error: `{"jsonrpc": "2.0", "error": {"code": -32601, "message": "Method not found"}, "id": 1}`
- **Socket path**: `/run/sipp/manager.sock` (configurable via env `SIP_SOCKET_PATH`)
- **Permissions**: `0o600` (owner read/write only) — FastAPI and SipManager run as same system user
- **Lifecycle**: SipManager creates socket on startup, removes on graceful shutdown, deletes stale socket on restart

---

## Consequences

### Positive

1. **No external attack surface** — the Unix socket is invisible to network scanners. There is no way to reach it from another machine, and (with `0o600`) other local users cannot access it either.

2. **No port conflicts** — the socket file path is a single well-known location. No port scanning, no conflict with PostgreSQL (5432), Redis (6379), or Celery workers.

3. **Low latency** — Unix sockets bypass TCP/IP stack entirely. Benchmarks show ~30% lower latency vs. TCP loopback for short messages (<1KB).

4. **Simple protocol** — JSON-RPC over line-delimited JSON is ~50 lines of Python on each side. No HTTP parsing, no header management, no connection pooling.

5. **Deterministic lifecycle** — FastAPI knows exactly when SipManager is available (socket exists + accept succeeds). No health check polling needed.

### Negative

1. **Lock-based serialization** — Since all IPC passes through a single socket file, concurrent requests must be serialized. The current implementation uses `asyncio.Lock`, which creates a bottleneck at high concurrency. Tracked as open issue (Major).

2. **No built-in discoverability** — Unlike HTTP with OpenAPI, there is no machine-readable schema for available methods. Client and server must share a method contract (enforced manually).

3. **Debugging friction** — Cannot use browser DevTools, `curl`, or Postman. Debugging requires `socat - UNIX-CONNECT:/run/sipp/manager.sock` or a small Python test script.

4. **Stale socket files** — If SipManager crashes (SIGKILL), the socket file remains. The startup sequence must unlink stale sockets before binding. Mitigated by `SipManager.startup()` which checks and removes existing socket.

5. **Single-host only** — Unlike HTTP IPC, Unix sockets cannot be extended to remote communication. This is acceptable — FastAPI and SipManager always co-locate on the same machine.

---

## References

- [JSON-RPC 2.0 Specification](https://www.jsonrpc.org/specification)
- `app/protocol/ipc/client.py` — `SipClient` implementation
- `app/protocol/ipc/server.py` — `JsonRpcServer` implementation
- `app/protocol/sip/sip_manager.py` — SipManager with socket lifecycle management
- `tests/test_ipc_integration.py` — IPC integration tests
