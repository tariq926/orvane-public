# U01b: Event bus, projections with rebuild, replay

**Phase:** P1 · **Catalog:** 62 (base) · **Upgrades touched:** U1

## Behavior

Builds on the Ledger core (`u01-ledger.md`) so the rest of Orvane can *react to* and *derive state
from* events instead of keeping its own records:

- **Event bus.** Async components subscribe to committed events and receive them in sequence
  order, exactly once per subscription, including events written by other threads, retention and
  forgetting. A subscriber that is slow, or starts late, simply catches up.
- **Projections.** Derived, in-memory views of the Ledger (first one: per-session summaries). They
  can be rebuilt from the Ledger alone at any time, and they follow the bus to stay current.
  When anything is forgotten, every projection is rebuilt, so nothing derived from forgotten data
  survives in memory.
- **Replay.** A recorded session's model calls form a tape. Re-running the session against the tape
  returns the recorded outputs and stops with `ReplayDivergenceError` the moment the code asks the
  model something different from what was recorded. This is the basis of regression tests from
  real sessions and of `orvane replay` (CLI, later in Phase 1).

## Contract

- Risk tier / reversibility: not applicable (kernel infrastructure, no actions).
- Postcondition: a subscription never skips or reorders a committed event; a rebuilt projection
  equals a projection built incrementally from the same events.
- Data classes: reads whatever the Ledger reveals; holds derived state only in memory.
- Capabilities: none beyond the Ledger.

## Design

| Module | Responsibility |
|--------|----------------|
| `orvane.kernel.ledger` (changed) | `head_seq()`; commit listeners called after each commit, outside the lock |
| `orvane.kernel.bus` | `EventBus`: append from async code; `Subscription`, an async iterator that tails the Ledger |
| `orvane.kernel.projections.base` | `Projection` protocol: `reset()` and `apply(event)` |
| `orvane.kernel.projections.rebuild` | `ProjectionRunner`: rebuild, catch up, follow the bus, rebuild on redaction |
| `orvane.kernel.projections.sessions` | `SessionsProjection`: first/last activity and counts per session |
| `orvane.kernel.replay` | `ModelCall` record, `model_call_event()`, `ReplayTape` |

Key decisions:

- **The bus does not queue events; subscriptions tail the Ledger.** The bus only signals "the head
  moved". Each subscription remembers the last sequence number it delivered and reads newer events
  from the Ledger. No queue can overflow, no event can be lost, and order is the chain order. The
  cost is that every subscriber decrypts its own copy, which is cheap for this workload.
- **Commit listeners run after the commit and outside the lock**, so a listener can never delay
  or roll back a write. A failing listener is logged and skipped: the event is already durable,
  and reporting the append as failed would be false.
- **Blocking work leaves the event loop.** Ledger reads run in `asyncio.to_thread`; projection state
  is only mutated on the event-loop thread, so readers on the loop never see a half-applied event.
- **Forgetting rebuilds projections from scratch** instead of asking each projection to find and
  purge derived data. Correct by construction; forgetting is rare. Projections with external
  stores (Phase 8 memory) will add targeted purging by source key id.
- **Replay compares canonical JSON** of each request with the recorded one. A divergence error
  reports the call index, never request content.

## Threat questions (sdlc 6.2)

1. **Untrusted input:** none new. Events may contain untrusted text; projections must not
   interpret it as instructions (the first projection only counts and timestamps).
2. **New sinks:** none. Projections live in memory.
3. **Worst hijacked action:** a component could subscribe and read decrypted events. Subscriptions
   are in-process only; access control for remote clients is the daemon's job (U21).
4. **Data leaving the machine:** none.
5. **Undo / forgetting:** forgetting triggers projection rebuild, so forgotten content disappears
   from derived state as well as from the Ledger.

## Proof

- Bus: delivery in order across writers and threads; late subscribers catch up; session filter;
  redaction events from retention reach subscribers; closing ends subscriptions; cancellation of a
  waiting subscriber is clean; a failing commit listener does not fail the append.
- Projections: rebuild equals incremental application (property-based); forgetting removes
  derived data; following the bus keeps the projection current.
- Replay: exact replay passes; a changed request, an extra call and a missing call each raise
  `ReplayDivergenceError` with the index; a forgotten session cannot be replayed.
