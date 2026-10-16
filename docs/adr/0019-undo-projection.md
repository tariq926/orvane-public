# 0019: The undo stack is a Ledger projection linked by `caused_by`

**Status:** accepted
**Date:** 2026-10-16

## Context

Phase 1 kept undo in an in-memory `ActionJournal`, written alongside the Ledger and rebuilt from
it on start and after a forget (ADR 0008). The two could drift:
- **Restarts and sessions.** A daemon restart or a new session started a fresh session id,
  losing every undo.
- **Silently skipped actions.** The journal skipped actions without an undo, so "undo that" after
  opening an app reversed the action before it.
- **Guessed pairing.** A compensation was matched to "the latest pending entry" by position.
- **Unrecorded actions.** A gateway without a writer ran actions that never reached the Ledger.

Blueprint U1 derives undo from the Ledger, and U19 promises undo "any time from the Ledger".

## Decision

- **`UndoProjection`** (`orvane.glassbox.undo`) is a `Projection` over `action.executed` events
  from all sessions:
  - non-compensating runs of public tools add entries;
  - compensating runs remove the entry whose event id is their `caused_by`;
  - compensations recorded before this ADR have no `caused_by`, and remove the latest entry with
    an undo.
- **Compensations name what they reverse.** The gateway sets `caused_by` on the compensating
  `action.executed`, and on `action.unverified`, to the event id of the action concerned.
  `caused_by` is an existing, plaintext, hash-covered field, so no event schema changes.
- **`UndoHistory`** owns the view and its `ProjectionRunner`. Before every read, the gateway
  awaits `catch_up`, which also clears and rebuilds after a forget. No follower task is needed,
  and reads are always current with the gateway's own writes.
- **`ActionGateway` requires its writer, session and history**, so every action is recorded.
- **"Undo that" acts only on the most recent entry.** An entry without an undo raises
  `NotUndoableError` instead of being skipped.

## Consequences

- `ActionJournal`, `rebuild_undo_journal` and `refresh_undo_journal` are removed; ADR 0008's
  dual write ends.
- Tests run the gateway on a real Ledger (the `open_ledger` fixture).
- Undo reaches across sessions and restarts. "Forget" is the way to drop it.
- The projection holds at most 1,024 entries.
