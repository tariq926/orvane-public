# 0018: Verified execution outcomes and `action.unverified`

**Status:** accepted
**Date:** 2026-10-16

## Context

Phase 1 verified postconditions with an if-chain keyed on tool names in `action/verify.py`.
A tool with no branch, or one that returned early (`apps.open`, `notes.create`, a volume
`delta`), passed silently, so a failed action could be reported as done. Nothing rolled back a
half-done action, and the Ledger had no way to show that an action ran but was not confirmed.
Phase 3 requires a false-done rate of zero (sdlc 5, blueprint U5).

## Decision

- **Postconditions are objects, not branches.** Each tool registers a `Postcondition` next to
  its handler. Its `prepare(args)` runs before the action and returns a `PendingCheck`, whose
  `confirm(result)` runs after it. `ToolRegistry` requires exactly one postcondition per
  manifest.
- **The runner returns a report, never a bare outcome.** `ActionRunner.run` returns
  `Verified | Unverified`. A failed check is data the gateway must handle, not an exception a
  caller can forget to catch.
- **The gateway decides commit or rollback.** An unverified action is recorded as
  `action.executed` (it ran). Its undo then runs through policy and a capability token, like
  any compensation: it is self-confirming below tier 3, as for "undo that". The gateway then
  appends `action.unverified` and raises `ActionNotVerifiedError(tool, rollback)`.
- **New event type `action.unverified`:**
  - **Metadata (plaintext, structural only):** `tool`, `risk`, `reversibility`,
    `compensating`, and `rollback`, one of `rolled_back`, `awaiting_undo`, `failed` or
    `not_possible`.
  - **Payload (encrypted):** `tool`, plus `check`, the fixed text of the failed postcondition
    (our own string, never user content).
  - **Undo:** none.
- **The undo stack stays consistent with the Ledger by event order.** A completed rollback
  writes a compensating `action.executed`, which `rebuild_undo_journal` already pops. When no
  rollback ran (`awaiting_undo`, or `failed` before the undo acted), there is no compensating
  event, and the in-memory journal keeps the action too.

## Consequences

- The `action.executed` shape is unchanged, so existing Ledgers replay as before.
- False-done is measurable: every `action.unverified` event is a run that was not reported as
  done.
- `AppLauncher.launch` now returns a `LaunchReceipt` naming the programs to look for, and a
  `ProcessProbe` port reads `/proc`. Both are faked in tests.
- Retry on another method waits for Reliability Ladder rungs (U4).
