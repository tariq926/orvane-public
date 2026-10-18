# 0022: Approvals are server-held cards with an out-of-band typed code for tier 3

**Status:** accepted (amended by ADR 0034: the approval window)
**Date:** 2026-10-16

## Context

Confirmation was a boolean on `ToolInvocation`, settable by any API client as
`"confirmed": true`. So any holder of the local token could skip it, and nothing showed the user
what they were confirming. Blueprint 13.4 instead requires two things:
- a preview of every impactful action;
- for tier 3, a real second factor that neither voice nor a remote principal can supply alone.

## Decision

- **The daemon holds approvals.** `ApprovalBook` (`orvane.glassbox.approvals`) stores the exact
  invocation, the principal who asked, the preview, the factor and an expiry. Callers get an
  `ApprovalCard` and an id. Granting takes only the id (and a code), so arguments cannot change
  between preview and run.
- **Only typing approves.** `ApprovalBook.take` refuses any grant that is not typed
  (`TypedApprovalRequiredError`). This keeps the Phase 2 rule over blueprint 13.2's spoken yes for
  tier 2, by the user's choice: anyone audible to the microphone can say "yes". Voice may decline.
- **The factor follows the tier.** Tier 2 uses **ask**: a typed grant. Tier 3 uses **code**: a
  6-digit code from `secrets`, shown only through a `CodeDisplay` port (the daemon's terminal),
  compared with `hmac.compare_digest`, and closed after three wrong attempts. It is never
  returned, logged, recorded or spoken.
- **The gateway owns the flow.** On a CONFIRM decision it opens an approval and raises
  `ConfirmationRequiredError(card)`. `ActionGateway.approve()` re-checks the brake and policy,
  then runs the stored invocation with `confirmed=True`, through the same token, verify, Outbox
  and Ledger path as everything else. Undo of a tier 3 compensation goes through the same flow.
- **Previews come from `orvane.action.previews`.** Per-tool sentences are followed by the
  reversibility consequence. Control characters are replaced, because previews reach terminals.
- **New events:**
  - `approval.requested`: metadata `tool`, `risk`, `factor`.
  - `approval.decided`: metadata `tool`, `risk`, `factor`, `outcome`.
  - Both have an empty payload and are PUBLIC.
- **The kill switch voids every open approval.**
- **`POST /v1/tool` refuses the `confirmed` field.**

## Consequences

- A local client holding the token can still grant tier 2 approvals. Tier 3 needs whoever can
  see the daemon terminal. A headless daemon cannot approve tier 3 (fail safe) until polkit or
  device pairing exists.
- No spoken confirmation exists at any tier, which is stricter than AGENTS.md invariant 8 requires.
  Revisit if trusted speaker presence (U12) or the HUD makes a spoken yes safe enough.
