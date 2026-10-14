# 0005: Event attribution is trusted at the process boundary

**Status:** accepted
**Date:** 2026-10-14

## Context

Every event names its actor (`user`, `model:<tier>`, `skill:<name>`, ...), and some readers trust
that name: replay feeds `model.call` responses back to the planner as model output. Event specs
can restrict which actors a type admits (ADR 0004), but the actor is supplied by whoever builds the
event, so a spec rule alone only catches mistakes. Within one Python process nothing can stop code
from constructing any object, so no in-process API can make attribution unforgeable.

## Decision

- **In-process code is trusted.** The daemon process runs only Orvane's own reviewed code. It is
  the only holder of the Ledger, the event bus and the event registry, all created at its
  composition root.
- **Untrusted principals are out of process.** Skills, channels and external agents run in OS
  sandboxes (U8) and talk to the daemon over its loopback IPC API (U21). The daemon authenticates
  each connection and acts for it through an `EventWriter` bound to that principal, which stamps
  the actor on drafts that carry none.
- **In-process components also receive writers, not the Ledger**, so the right attribution is the
  only easy one: the model client holds one writer per tier (`model:<tier>`), the reflex layer one
  for `system`, and so on.
- **Event specs are registered only at the composition root**, from Orvane's own modules. Skills
  cannot add event types.

## Consequences

- Forging an actor requires running code inside the daemon, which is already full compromise.
- U8 and U21 must keep their side of this: no Ledger, bus or registry object is ever passed to a
  sandboxed principal, and the IPC layer derives the principal from the authenticated token, never
  from the request body.
- The metadata free-text guard (ADR 0004) protects against mistakes in reviewed code; it is not
  relied on against hostile spec authors, because there are none in-process.
