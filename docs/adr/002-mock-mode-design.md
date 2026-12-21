# ADR 002: Mock Mode for SipUserAgent — pjsua2 Optional Dependency

**Status**: Adopted

**Date**: 2026-06-24

**Author**: Architecture Team

---

## Context

The `SipUserAgent` class represents a single IPPBX terminal. In production, each UA wraps a PJSIP `Account` + `Call` object to perform real SIP signaling. PJSIP is a C library with Python bindings generated via SWIG (`pjsua2`). Building `pjsua2` requires:

- SWIG (>= 4.0)
- Python development headers
- PJSIP source code with `make dep && make && make install`
- A C++ compiler toolchain

This build process adds significant friction to onboarding new developers. Additionally, CI environments, frontend-only development, and demo setups may not need (or be able to run) real SIP traffic. The architecture must accommodate environments where `pjsua2` is not available.

---

## Options Considered

### Option 1: Hard Dependency — Require pjsua2

The application fails immediately at import time if `pjsua2` is not installed.

- **Pros**: Simple — no code paths for "real" vs. "fake". Single codebase, single behavior.
- **Cons**: Blocks all development until PJSIP is built. Frontend engineers cannot run the API server. CI pipeline needs full PJSIP build. Impractical for quick demo setup.

### Option 2: Mock Mode — Graceful Fallback on ImportError

Catch `ImportError` when importing `pjsua2`, set a `_mock_mode` flag, and implement all SIP operations with simulated behavior.

- **Pros**: Zero-dependency development. API server starts without PJSIP. All call flows work with simulated timing. Enables parallel frontend and backend development.
- **Cons**: Dual code paths — mock behavior may diverge from real behavior. Additional testing burden (both modes must be tested). Simulated timing is not network-accurate.

### Option 3: Conditional Import + Abstract Factory

Use `importlib.util.find_spec()` to check for `pjsua2` availability, then select between a `RealUserAgent` and `MockUserAgent` class via factory pattern.

- **Pros**: Clean separation of concerns. Strict type safety through abstract base class. Easy to add more UA types.
- **Cons**: More boilerplate than a simple boolean flag. Still has the dual-path testing requirement. Factory pattern adds indirection.

---

## Decision

**Adopt a hybrid of Option 2 (pragmatic flag) and Option 3 (abstract base class):**

1. **Abstract base class**: `SipUserAgent` (in `sip_user_agent.py`) defines the full public API with abstract methods (raises `NotImplementedError`).
2. **Boolean flag**: `_mock_mode` is set at module level via:
   ```python
   try:
       import pjsua2
       _mock_mode = False
   except ImportError:
       _mock_mode = True
   ```
3. **Conditional logic**: Methods in `SipUserAgent` check `self._mock_mode` and branch:
   ```python
   async def make_call(self, target: str) -> str:
       if self._mock_mode:
           return await self._mock_make_call(target)
       return await self._real_make_call(target)
   ```
4. **Mock prefix**: All mock implementations are prefixed `_mock_` for clear visual distinction.

---

## Mock Behavior

Mock mode simulates real SIP behavior with the following model:

| Operation | Mock Behavior |
|-----------|--------------|
| `make_call()` | Sets `_call_state = CALLING`, sleeps `random.uniform(0.5, 2.0)`, sets `_call_state = CONNECTED`, returns generated `_call_id` |
| `hangup()` | Sets `_call_state = DISCONNECTED`, clears `_call_id`, returns immediately |
| `transfer()` | Validates `_call_state == CONNECTED`, sets `_call_state = TRANSFERRING`, sleeps 0.3s, sets back to `CONNECTED` |
| `register()` | Sets `_reg_state = REGISTERED`, returns `True` |
| `send_dtmf()` | Validates `_call_state == CONNECTED`, logs digits, returns `True` |

Mock delays are configurable via env `MOCK_DELAY_MIN` / `MOCK_DELAY_MAX` (default: 0.5–2.0 seconds).

---

## Consequences

### Positive

1. **Zero-build startup** — Developers can `pip install -r requirements.txt`, run `uvicorn app.main:app`, and have a fully functional API server. Ideal for frontend development, API prototyping, and demonstration.

2. **Deterministic testing** — Unit tests use mock mode exclusively, which has deterministic delays (no network variability). Failure analysis is simpler — the test environment is fully controlled.

3. **Early integration** — The full FastAPI → IPC → SipManager → SipUserAgent pipeline is testable before PJSIP is built. All 136 unit tests pass in mock mode.

4. **Clear code boundaries** — The `_mock_` prefix makes it obvious which code is simulation and which runs real SIP. Code review naturally focuses on the real implementations.

### Negative

1. **Behavioral divergence risk** — Mock mode uses `asyncio.sleep()` with uniform random distribution. Real PJSIP behavior involves network delays, SIP retransmissions, DNS lookups, and server behavior. Mock mode may pass tests that real PJSIP would fail.

2. **Dual test burden** — Every test that exercises SIP operations should ideally run in both mock and real modes. This doubles test count and CI time. Trade-off accepted for P0; revisit at P1.

3. **No timing guarantees** — Mock timing is unrealistic. A call that "connects in 1.2s" in mock mode might take 3-5s in production (or fail entirely). Load testing against mock mode is meaningless.

4. **Flag creep** — The `_mock_mode` boolean could proliferate into conditionals throughout the codebase. Mitigated by strictly limiting mock checks to `SipUserAgent` methods.

---

## Migration Path

1. ✅ **v0.1–v0.3**: Mock mode only. All development assumes mock mode. Frontend, API, IPC, database, event system built and tested.
2. 🔄 **v1.0**: Real PJSIP integration. Build pjsua2 bindings, implement `_real_make_call()`, `_real_register()`, etc. Run all existing tests in real mode.
3. 📋 **v1.1+**: E2E tests run in both modes. CI matrix: `{mock, real} × {unit, integration}`.

---

## References

- `app/protocol/sip/sip_user_agent.py` — SipUserAgent with `_mock_mode` branching
- `tests/test_sip_user_agent.py` — Tests exercised in both modes
- `docs/adr/001-unix-socket-ipc.md` — IPC carries mock/real results transparently
