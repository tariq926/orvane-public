# 0023: Requests are recorded and linked; spend is declared, capped and projected

**Status:** accepted
**Date:** 2026-10-16

## Context

- **Explain-Why (catalog 57)** must say why an action happened and what it used. The Ledger
  recorded actions but not what was asked, so the reason could only be guessed.
- **Spending Guardrails (catalog 63)** need hard caps and extra approval for anything that costs
  money. The user chose to build them before any tool spends.

## Decision

- **Every utterance whose route is known is recorded as `request.received`.**
  - **Payload (PERSONAL, encrypted):** the text after the Secrets Shield, the channel and the
    route.
  - **Metadata:** channel and route.
- **Actions point back to their request.** The gateway takes a `cause` and sets it as `caused_by`
  on ACTION runs; approvals carry it, so a granted action keeps its cause. `caused_by` is an
  existing field, already used to link undo and commit runs to the action they act on, so no
  event schema changes.
- **Explanations come only from the record.** `explain()` reads the action, its request and any
  approval decision, and renders a fixed template. No model is involved, so it cannot invent a
  reason.
- **Every manifest declares `spend`.** It is required: `none`, `metered` with `unit_cost_minor`,
  or `payment` with `amount_arg`, in minor units.
- **`SpendingGuard` checks spend before policy:**
  - over a daily or monthly cap from `config/spending.yaml` → refuse;
  - any spend → confirmation;
  - above `code_above_minor` → the code factor.
- **Spend is recorded and summed from the Ledger.** It goes in `action.executed` metadata
  (`spent_minor`, `currency`, both optional, so older events validate). `SpendProjection` sums
  it per UTC day and month.
- **The shipped caps are zero**, so nothing spends until the user sets a budget.

## Consequences

- Forgetting a session forgets its requests, and their actions' explanations say so.
- Spend totals do not drop forgotten actions. Spend is plaintext metadata, which a forget does not
  shred, so forgetting can never reset a budget.
- New tools must state their cost; one that omits `spend` fails manifest validation.
