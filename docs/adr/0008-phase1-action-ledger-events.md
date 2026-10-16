# 0008: Phase 1 `action.executed` events

**Status:** accepted; the in-memory journal is superseded by ADR 0019  
**Date:** 2026-10-15

## Context

Spark v0.1 needs a tamper-evident record of tool runs and compensating undo payloads, aligned with
blueprint Ledger semantics, without waiting for the full undo manager (Phase 3).

## Decision

- Register `action.executed` via `EventSpec` in `orvane.action.ledger`, combined with kernel specs
  in the daemon's `EventRegistry`.
- Payload holds `tool`, `args`, and `result` (JSON). Metadata holds only structural fields. Undo
  holds a compensating `{tool, args}` when the tool supplies one.
- The gateway appends through `EventWriter(actor="user")` after a successful run. In-memory
  `ActionJournal` remains the undo stack for Phase 1 CLI latency.

## Consequences

- Golden fixture `tests/golden/events/action.executed.json` pins the shape.
- Rebuilding undo state from the Ledger alone is a follow-up; journal + ledger dual-write is
  intentional for Spark.
