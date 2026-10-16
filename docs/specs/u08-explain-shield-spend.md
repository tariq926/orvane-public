# Explain-Why, Secrets Shield and Spending Guardrails (Phase 3, increment 3.6)

**Phase:** P3 Glass · **Upgrades:** U1 (request events), U8 · **Catalog:** 57, 60, 63

## 1. Secrets Shield [60]

`orvane.common.secrets_shield` finds secrets in text and replaces them with `[secret]`. It
uses precise detectors:
- PEM private keys;
- AWS access keys;
- GitHub, OpenAI, Anthropic, Slack and Google API tokens;
- JWTs and `Bearer` tokens;
- `password: …`, `api_key=…` and similar (the value is replaced, the word kept);
- card numbers that pass the Luhn check.

There are no entropy guesses, so ordinary words and file names are left alone.

**Where it applies:**
- **Before anything is spoken.** Every reply sentence is shielded before synthesis, so a secret is
  never read aloud ("a secret" is said instead).
- **Before anything is shown.** Live and final transcripts, reply text, preview cards and
  Explain-Why answers are shielded.
- **Before a request is recorded.** The `request.received` event stores the shielded text, so a
  password said or typed to Orvane never enters the Ledger.

The planner still receives the user's own words, since it runs locally (the egress gate, U14,
governs anything leaving the machine). Typing a password by dictation still works; only its
preview and record are shielded.

## 2. Explain-Why [57]

**Every request is recorded once its route is known**, as `request.received`:
- **Payload (encrypted, PERSONAL):** the shielded text, the channel (voice or typed), and the
  route (reflex, planner, macro or undo).
- **Metadata:** channel and route only.

Each action it causes points back to it:
- **Actions:** `action.executed` with role ACTION sets `caused_by` to the request.
- **Undos and commits:** these already use `caused_by` for the action they reverse or finish.
- **Approvals:** an approval carries the request it came from, so a granted action points back to
  the original request. `approval.*` events point to it too.

**`orvane why [ACTION]` (`POST /v1/why`), or saying "why did you do that", explains an action
from the record alone, with no model.** For example: *You asked "move my report to the
archive" by voice at 10:32. The planner chose to move ~/report.txt to ~/archive.txt. You approved
it by typing at 10:33. You can undo this.*

What the action used is its preview (shielded). If the request has been forgotten, the
explanation says so instead of guessing.

## 3. Spending Guardrails [63]

**Every tool manifest declares a `spend`; it is a required field**, so no tool can be added without
declaring its cost:
- `none` for the Phase 1 tools;
- `metered` (a fixed cost per call, `unit_cost_minor`);
- `payment` (the amount comes from an argument, `amount_arg`).

Amounts are integers in minor units (cents) of one ISO 4217 currency.

**Caps come from `config/spending.yaml`:** a currency, `daily_cap_minor`, `monthly_cap_minor` and
`code_above_minor`. **The shipped caps are zero**, so nothing can spend until the user sets a
budget (deny by default).

**Before a spending action runs, `SpendingGuard` checks it against the caps:**
- **Over a cap:** refused with `SpendingCapError`, whatever the tier or mode.
- **Any spend at all:** needs an approval, even below tier 2.
- **Above `code_above_minor`:** needs the tier 3 code factor.
- **Unreadable:** a missing, negative or non-integer amount, or a currency other than the
  budget's, is refused.

Spending is recorded in `action.executed` metadata (`spent_minor`, `currency`, both optional).
`SpendProjection` sums it per UTC day and month from the Ledger, so the totals survive restarts.
Metadata is plaintext and is not shredded by a forget, so **forgetting a session cannot reset a
budget**.

## Proof

- `tests/unit/glassbox/test_secrets_shield.py`:
  - every detector, with redaction keeping the surrounding words;
  - no false positives on paths, ids, numbers or prose;
  - Luhn rejects digit runs that merely look like card numbers.
- `tests/unit/glassbox/test_explain.py`:
  - reflex, planner, approved, undo and Outbox actions explained;
  - forgotten requests;
  - secrets shielded in the explanation.
- `tests/unit/glassbox/test_spending.py`:
  - caps per day and month, the zero default, the code threshold;
  - malformed amounts and a wrong currency refused;
  - the projection survives a rebuild and a forget.
- `tests/safety/test_secrets_safety.py`:
  - a secret in a reply is never sent to text-to-speech;
  - never shown in a card;
  - never stored in `request.received`.
- `tests/safety/test_spending_safety.py`:
  - nothing spends with the shipped config;
  - a model cannot raise caps (they come from config, and no tool writes it);
  - forgetting cannot reset what was spent;
  - spending always needs typed approval.

## Threat check (sdlc 6.2)

1. **Untrusted input:** none new. Explanations are rebuilt from the Ledger, never from a model.
2. **New sink:** money, guarded by caps, approval and the code factor. There are still no tools
   that spend.
3. **Worst case from a hijacked model:** it can request a spending tool, which still needs
   typed approval, stays within caps, and needs the code above the threshold. It cannot change
   caps or read secrets aloud.
4. **Data class:** `request.received` is PERSONAL and shielded. Spend metadata is structural
   (an integer and an ISO currency code).
5. **Undo:** unchanged. Spending tools declare their own reversibility; payments are R3.
