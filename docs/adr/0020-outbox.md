# 0020: The Outbox is the undo projection plus a commit timer

**Status:** accepted
**Date:** 2026-10-16

## Context

R2 actions are irreversible once committed, but they can wait (blueprint U19). The Outbox has to
do three things:
- hold such an action for a countdown;
- cancel it on "undo";
- commit it afterwards.

It must stay consistent with undo and the Ledger, survive restarts safely, and give the panic
phrase a single place to cancel everything.

## Decision

- **Tool contract.** Handlers return a `ToolEffect(result, undo, commit)` instead of a tuple. An
  R2 tool's effect must carry both `undo` (the cancel) and `commit`. The runner reports one
  missing either as unverified, so it is rolled back rather than held without a way to finish.
- **Events.** Both changes are backward compatible: older events validate unchanged.
  - **`action.executed` payload:** gains an optional `commit` invocation record.
    `ActionUndoRecord` is renamed `InvocationRecord`, since it now describes both.
  - **`action.executed` metadata:** gains `commits: bool = false`. A commit run has
    `commits: true` and `caused_by` set to the held action.
  - **Draft builder:** `action_executed_draft` takes a `RunRole` (`ACTION`, `UNDO`, `COMMIT`)
    instead of a `compensating` flag.
- **State.** No separate store: a waiting action is an undo entry with a commit. A cancel removes
  the entry like any compensation. A commit turns it into an entry that cannot be undone, so
  "undo that" still stops at it (ADR 0019).
- **Timing.** The gateway starts one task per held action, which sleeps `hold_s` and then
  commits. One gateway lock serializes undo and commit. Before committing, the task re-reads the
  projection, so a cancelled action is never committed.
- **Restarts fail safe.** At start, `cancel_held` cancels everything still waiting; nothing
  irreversible happens unless its countdown ran in a live daemon. The panic phrase (3.4) will
  call the same method.

## Consequences

- No new event types. The Outbox is visible in the Ledger and rebuildable from it.
- Every handler returns `ToolEffect`.
- Commits run without a user present, so their failures are logged. They are not yet announced:
  notification belongs to the HUD (Phase 5).
