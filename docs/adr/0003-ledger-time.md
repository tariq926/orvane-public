# 0003: How the Ledger treats time

**Status:** accepted
**Date:** 2026-10-14

## Context

Retention, key rotation and expiry all depend on the clock, and laptop clocks are wrong sometimes:
a dead CMOS battery, a bad time sync, a manual change. A first design kept a monotonic high-water
time, but a single forward jump then froze Ledger time until the real clock caught up, which
silently disabled retention and rotation. A forward jump cannot be told apart from the laptop
having been switched off for a long time, so no bound on jumps is correct either.

## Decision

- The Ledger trusts the injected clock (the OS clock, normally synchronized). Event timestamps
  record what the clock said; order comes only from sequence numbers and the hash chain.
- Expiry is made permanent when it is first observed: a read that meets an expired key triggers
  retention, which shreds it and records a `redaction` event. Setting the clock back afterwards
  cannot revive the data.
- A key created in the future is never reused for new writes. After a clock correction, new events
  get a fresh key with a normal rotation window and lifetime.

## Consequences

- If the clock goes backwards before an expiry is observed, data stays readable until its lifetime
  is reached again by the clock. This matches "the clock is the truth".
- Events written while the clock was far in the future keep that future expiry. `orvane doctor`
  (Phase 3) will report future-dated keys so the user can forget them.
