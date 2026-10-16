# 0021: The kill switch is a brake epoch plus Ledger-backed safe mode

**Status:** accepted
**Date:** 2026-10-16

## Context

Blueprint 13.3 and catalog 59 require three things:
- **A kill switch.** The stop key, the word "stop" and a panic phrase halt speech, cancel
  running and waiting actions, and are never detected by a model.
- **A panic that enters safe mode.**
- **No interference from a model.** A model must be able neither to trigger nor to lift any of
  it.

Phase 3's exit criterion is that the panic phrase cancels everything in the Outbox.

## Decision

- **A `Brake` (`orvane.glassbox.safety`) holds an in-memory stop epoch.** Requests capture it
  when they begin and pass it to `ActionGateway.execute(since=...)`, which refuses them with
  `StoppedError` if a stop has moved it since. Actions already inside their handler finish and
  are verified; stopping an OS operation midway would leave it half-done.
- **Safe mode is a projection.** It is the latest of the `safety.panic` and `safety.resume`
  events, read through a `ProjectionRunner` like the undo stack. That way it survives
  restarts, and it is never a mutable flag that could drift from the record.
- **`KillSwitch` orchestrates.**
  - **`stop(source)`:** advances the epoch, cancels the Outbox (`cancel_held`), revokes
    capability tokens, records `safety.stop` and notifies listeners.
  - **`panic(source)`:** does the same, then records `safety.panic`.
  - **`resume(source)`:** accepts only a typed source and records `safety.resume`.
- **Who is notified.** Listeners receive the source. The voice front end registers one that
  silences the session unless the stop was spoken, since a spoken stop is the current turn.
- **New event types `safety.stop`, `safety.panic` and `safety.resume`:**
  - **Metadata:** `source` (voice, key or typed) and `cancelled` (an integer).
  - **Payload:** empty. **Undo:** none. **Data class:** PUBLIC.
- **"Panic" and "emergency stop" are new control phrases** (`IntentKind.PANIC`). They join
  "stop" and "cancel" in the built-in pack, matched exactly before any other intent.

## Consequences

- The gateway depends on the `Brake`. Every request path (reflex, planner, API) passes its
  `since` epoch.
- A panic before a crash keeps the daemon in safe mode after restart, until a typed resume.
- The panic hotkey waits for an audio protocol message in both audio engines.
