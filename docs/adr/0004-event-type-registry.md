# 0004: The event type registry is enforced by the Ledger

**Status:** accepted
**Date:** 2026-10-14

## Context

The Ledger is permanent and append-only: a malformed event can never be corrected, only lived
with. Until now any dotted name and any JSON payload could be appended, so a typo in a type name
or a drifting payload shape would silently split one kind of event into several, and readers
(projections, replay, memory) would each guess at payload shapes. The blueprint asks for event
schemas that are versioned and evolve compatibly (`.cursor/rules/30-ledger.mdc`).

## Decision

- Every event type is declared once as an `EventSpec`: payload, metadata and undo schemas, the data
  classes it may carry, optionally the actors that may write it, and whether it is reserved for
  the kernel. Schemas are frozen Pydantic models that forbid unknown fields and are validated in
  strict JSON mode, on the exact bytes that are then stored.
- Metadata schemas must be structural: they are refused if they could hold free text, because
  plaintext metadata can never be forgotten by shredding keys.
- A schema must accept each part unchanged: the Ledger stores what was offered, so an event a
  schema accepts only by rewriting it is refused.
- The `Ledger` requires an `EventRegistry` and validates every append, kernel events included,
  before encrypting. Unknown types are refused (deny by default).
- Each layer contributes the specs of the events it owns; the kernel's own (`redaction`,
  `model.call`) are always part of every registry.
- Evolution: a compatible change adds optional fields with defaults. An incompatible change uses a
  new type name (for example `action.executed.v2`), and readers handle both. Schema versions are
  therefore never stored per event. Golden fixtures of each type as first recorded must keep
  validating.

## Consequences

- Producers build events from typed models, and readers parse payloads with the same schemas.
- Every new event type needs a spec before it can be written, and each layer pins its types with
  golden fixtures the way `tests/unit/kernel/test_event_types.py` pins the kernel's.
- Records written before this ADR were never validated; the Ledger was not in use outside tests,
  so no migration is needed.
