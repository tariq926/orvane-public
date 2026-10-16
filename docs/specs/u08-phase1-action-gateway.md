# U8 Phase 1: Policy, capability tokens and the action gateway

**Phase:** P1 Spark · **Upgrades:** U8 (subset), U21

## Behavior

Every native tool invocation goes through `ActionGateway`:

1. `PolicyEngine` checks tier, mode and confirmation.
2. `TokenStore` mints a short-lived capability token bound to principal, tool and args digest.
3. `ActionRunner` consumes the token and runs the handler.
4. `verify` checks postconditions (Phase 1 subset of U5).
5. `ActionJournal` remembers R0 undo invocations.
   Asking to undo confirms a compensation below tier 3; a tier 3 compensation needs explicit
   confirmation (`ToolInvocation.confirmed`), and a refused undo stays on the stack.
6. When a Ledger is wired, `EventWriter(actor="user")` appends `action.executed` with encrypted
   payload/undo and structural metadata (`tool`, `risk`, `reversibility`).

Reflex intents map to tools in `orvane.reflex.intent_tools`; they never call OS adapters directly.

## Proof

- Unit tests: policy deny/confirm, token mismatch, gateway undo, registry validation for
  `action.executed`, loopback bind rejection.
- `make check` includes bandit on subprocess adapters (fixed argv, no shell).

## Follow-ups

- Full U5 verified execution: done in `u05-verified-execution.md`. Tier-2 confirmation UX and
  Outbox remain Phase 3.
- Attribute IPC clients with per-token principals (ADR 0005).
