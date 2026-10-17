# Previews and second-factor approvals (Phase 3, increment 3.5)

**Phase:** P3 Glass · **Upgrades:** U8 (approvals), U19 (R3 warning) · **Catalog:** 9 · Blueprint 13.2, 13.4

## Behavior

**When policy says an action needs confirmation, the gateway writes a preview card instead of
refusing.** The card says in plain words what will happen and how reversible it is, and it gets a
short-lived **approval** (`apr_…`, valid for two minutes, single use). The request is answered
with the card. The action runs only when the approval is granted, and then exactly as previewed:
granting takes an approval id (and a code), never new arguments.

| Tier | Factor | Granted by |
|---|---|---|
| 2 Impactful | **Ask** | `orvane approve` (typed) |
| 3 Destructive | **Typed code** | `orvane approve` plus the 6-digit code shown in the Orvane terminal |

**With the polkit policy installed** (`scripts/install_polkit_policy.sh`), tier 3 and R3 cards
need the **system password** instead of the code. The flow is `orvane approve`, then the
desktop's polkit dialog, with no code involved. See ADR 0025.

**Irreversible (R3) actions always need the code** (increment 3.9, blueprint 13.4), whatever
their tier, and they open a card even in a mode that would run their tier unasked. Nothing can
take them back, so a plain yes is not enough. Today that covers `system.type_text` when a model
asks for it, and any payment. Your own dictation in `orvane-audio` does not go through it.

**Voice never approves, at any tier.** This keeps the Phase 2 rule (`u18-phase2-voice-core.md`),
chosen by the user over blueprint 13.2's spoken yes for tier 2. A television, another person or a
replayed recording can say "yes" as well as the user can. Voice can ask for an action, hear its
preview, and decline it ("no"). A spoken "yes" is refused with `TypedApprovalRequiredError`, and
the user is told to type `orvane approve`.

**How the typed code works:**
- **It is shown out of band.** The code appears only on the daemon's own terminal (the HUD
  later). It is never in an API response, a log line, the Ledger or anything spoken. So a client
  or channel that can request an action still cannot approve it. Neither can a model, which has
  no approve tool.
- **It resists guessing.** It is compared in constant time, and three wrong codes close the
  approval.
- **It fails safe when nobody can see it.** If the daemon has no terminal to show the code on,
  a tier 3 action cannot be approved.

**What a preview says.** Each tool's preview names the effect, for example "Move ~/a.txt to
~/Documents/a.txt". The consequence follows from the reversibility class:

| Class | Consequence shown |
|---|---|
| R0 | "You can undo this." |
| R1 | "You can undo this; Orvane will compensate for it." |
| R2 | "It waits 10 seconds in the Outbox, where undo cancels it." |
| R3 | "**This cannot be undone.**" |

**Previews are made safe for terminals.** Arguments can come from a model, so control
characters (including terminal escape codes) are replaced before a preview is shown anywhere.

**Approvals are re-checked and recorded:**
- **Policy is checked again when an approval is granted.** If the mode changed, or a stop or
  panic came since, it is refused.
- **Stop, panic and safe mode void every open approval.**
- **Every decision is in the Ledger.** `approval.requested` and `approval.decided` record the
  tool, tier, factor and outcome: approved, declined, expired, wrong code or voided. The code is
  never recorded.

**The `confirmed` bypass is closed.** `POST /v1/tool` used to take `"confirmed": true` from any
client, which skipped confirmation entirely. That field is now refused (400). Confirmation exists
only as a granted approval.

**Interfaces:**
- **API:** `GET /v1/approvals` (cards, no codes), `POST /v1/approve {approval, code?}`,
  `POST /v1/decline {approval}`.
- **CLI:** `orvane approvals`, `orvane approve [ID] [--code N]` (it prompts for the code),
  `orvane decline [ID]`.
- **Voice:** "no" (or "no thanks", "do not", "leave it") declines the latest approval voice asked
  for. "yes", "confirm", "go ahead" and "do it" are recognised only to answer that approving takes
  typing. Typed into `orvane chat`, the same words approve tier 2.

## Proof

- `tests/unit/glassbox/test_approvals.py`:
  - ask versus code; voice refused at every tier; wrong code, three strikes;
  - expiry, single use, decline and voiding;
  - the code is absent from the card, its `repr` and the error text.
- `tests/unit/action/test_previews.py`:
  - every public tool's preview;
  - the consequences for R0 to R3;
  - control characters and escape codes neutralised.
- `tests/unit/action/test_tools.py`:
  - tier 2 asks and then runs as previewed;
  - tier 3 needs the code;
  - a mode change or a stop after the request refuses the grant;
  - a tier 3 undo goes through an approval.
- `tests/integration`:
  - a voice "move", then "yes", is refused, and the move runs only when approved by typing;
  - a voice "delete", then "yes", is refused;
  - the API approve with a code works; `confirmed` is refused; approval listings carry no codes.
- `tests/safety/test_approval_safety.py`:
  - no model tool can approve;
  - the code never reaches responses, logs or the Ledger;
  - voice never grants anything;
  - the arguments cannot be swapped at grant time;
  - stop voids approvals;
  - brute force is bounded.

## Threat check (sdlc 6.2)

1. **Untrusted input:** model-supplied arguments now reach a display (the preview). They are
   sanitized, and display is an allowed sink for tainted values (U7).
2. **New sink:** none. Approvals only gate existing tools.
3. **Worst case from a hijacked model:** it can request a tier 3 action and so make a card
   appear. It cannot see the code or approve it. A hijacked local client holding the API token
   can approve tier 2 actions (as it could before), but not tier 3 ones without the daemon
   terminal's code.
4. **Data class:** the `approval.*` metadata is structural (tool, tier, factor, outcome). No
   arguments, no code.
5. **Undo:** unchanged. Approval happens before the action, and the action keeps its own undo
   or Outbox.

## Limits and follow-ups

- **polkit (OS authentication) is the strong factor where its policy is installed** (3.9,
  ADR 0025). The code remains the factor without it. Paired-device approval comes with the
  phone (Phase 5).
- **The HUD will show the cards and codes** (Phase 5). Until then the daemon terminal does.
- **The shipped default mode still allows only tiers 0 and 1.** Whether to allow tiers 2 and 3
  with confirmation is a policy choice for the user (see the PR).
