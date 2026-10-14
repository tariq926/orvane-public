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
  survives in memory. Time-based expiry reaches projections through `RetentionKeeper`, at most
  `max_wait` (default one minute) after a key expires; the Ledger itself never reveals expired
  data, whether or not the keeper has run.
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
| `orvane.kernel.ledger` (changed) | `head_seq()`; commit listeners called after each commit, outside the lock; `forget_generation`; `time_until_next_expiry()` |
| `orvane.kernel.bus` | `EventBus`: append from async code, wake waiters; `Subscription`, an async iterator that tails the Ledger |
| `orvane.kernel.projections.base` | `Projection` protocol: `apply(event)` |
| `orvane.kernel.projections.rebuild` | `View` (current instance of one projection); `ProjectionRunner`: rebuild, catch up, follow the bus, rebuild on redaction, `wait_until_applied` |
| `orvane.kernel.projections.sessions` | `SessionsProjection`: first/last activity and counts per session |
| `orvane.kernel.retention` | `RetentionKeeper`: runs `enforce_retention` when the next key is due |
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
  is only mutated on the event-loop thread. Creating a bus does not touch the database.
- **Buffered plaintext is re-checked before delivery.** A subscription decrypts a batch ahead of
  delivery. The Ledger's `forget_generation` grows inside the commit that shreds keys, before
  listeners run; a subscription that sees it change drops its buffer and reads again, so it never
  hands out content forgotten before delivery. Subscribers that keep derived data must still react
  to `redaction` events, like projections do.
- **Projections live in views and are swapped whole.** A rebuild fills fresh instances (from each
  view's factory) and publishes them together, so readers always see complete state at one
  position. One lock serializes rebuild, catch-up and follow, and events at or below the position
  are skipped, so nothing is applied twice. Following uses the bus only as a wake-up signal.
- **Forgetting rebuilds projections from scratch** instead of asking each projection to find and
  purge derived data. Correct by construction; forgetting is rare. Catch-up compares the Ledger's
  `forget_generation` with the one its views were read under before doing any I/O, and clears
  every view at once if it moved, so forgotten content is unreadable from the moment the runner
  wakes until the rebuild publishes. The remaining window is the bus wake-up after the forget's
  commit (milliseconds). The rebuild runs through the current head, so a burst of redactions costs
  one rebuild. If keys are shredded while a rebuild is reading, it clears every view and restarts.
  Under a continuous stream of forgets the views stay empty (safe) and the rebuild completes once
  forgets pause; giving up instead would stop following during an ordinary burst of forgets.
  Each attempt enforces retention first, so keys already due do not trigger restarts through the
  fill's own reads; this is best-effort, and a refused write (another process holds the lock) is
  logged and skipped rather than failing a read-side rebuild. A `redaction` read from the Ledger also triggers a rebuild, which covers
  forgets made by another process (its shredding does not move this process's generation).
  Projections with external stores (Phase 8 memory) will add targeted purging by source key id.
- **Waiting for read-your-writes.** `wait_until_applied(seq)` waits while at least one follower is
  running; `start_following()` registers the follower synchronously, so waiting right after
  starting is safe. With no follower, or once the last one ends (bus closed, cancelled, or a
  projection failed), waiters get `ProjectionsHaltedError`. A failed or cancelled standalone
  `rebuild()` or `catch_up()` clears the views but does not stop a running follower: followers
  wake on any change of position as well as on commits, so they refill cleared views at once. A
  wait lasts as long as a rebuild takes, which is longer while forgets keep arriving.
- **A view belongs to one runner**, and readers must not keep `view.current` across an `await`.
- **Commit listeners have their own lock**, separate from the lock held during database I/O, so
  creating or closing a bus on the event loop never waits for a scan or a write.
- **`RetentionKeeper` depends on a small Protocol** (`enforce_retention`, `time_until_next_expiry`)
  and uses the Ledger's own clock through it. It waits between `MIN_WAIT` (1 s) and `max_wait`,
  retries after a storage failure, and stops when the Ledger is closed. The daemon (U21) owns
  starting and supervising `RetentionKeeper.run()` and `ProjectionRunner.start_following()`.
- **Failure clears, never half-applies.** If a projection raises, every view is cleared to empty
  at position 0 and `ProjectionFailedError` (projection name and seq only, original exception not
  chained) is raised. A cancelled or failed rebuild also clears, because the views it was replacing
  may hold data that is being forgotten.
- **Replay compares canonical JSON** of each request with the recorded one, after strict JSON
  validation so that, for example, integer keys cannot match recorded string keys. A divergence
  error reports the call index, never request content, and malformed records never chain the
  validation error (it quotes the payload). Model calls must be recorded in the order they are
  made; concurrent calls within one session are not yet replayable deterministically.
- **The data class of a model call is required.** It decides retention; a default could keep a
  call that saw Sensitive data for too long.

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
  waiting subscriber is clean; a failing commit listener does not fail the append; buffered events
  are never delivered after being forgotten; a bus whose loop ended stops listening.
- Projections: following equals rebuilding and keeps no forgotten text (property-based); readers
  see the previous state until a rebuild completes; a burst of redactions costs one rebuild; a
  forget during a rebuild or a catch-up is not missed; forgotten plaintext is unreadable while
  the rebuild runs; a rebuild racing forgets clears and restarts until they pause; a forget by
  another Ledger instance is applied from its redaction; rebuilding while following never
  double-applies; a failing projection and a cancelled rebuild clear every view; waiters are
  released when the last follower stops or a projection fails, keep waiting while any follower
  remains, and are not stopped by a failed standalone rebuild; a view belongs to one runner;
  expiry reaches projections through the retention keeper, which survives storage failures.
- Replay: exact replay passes (property-based); a changed request, an extra call and a missing
  call each raise `ReplayDivergenceError` with the index; non-JSON requests diverge; responses are
  copies; a forgotten session cannot be replayed; malformed records do not leak their content.
- Ledger: a clock failure inside a write leaves the Ledger writable.
