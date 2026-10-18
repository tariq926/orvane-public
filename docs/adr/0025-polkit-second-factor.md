# 0025: The system password through polkit, where installed, is the strong approval factor

**Status:** accepted (amended by ADR 0034: the approval window)
**Date:** 2026-10-17

## Context

Tier 3 and irreversible (R3) approvals need a second factor that nothing able to ask for an
action can supply (ADR 0022). Until now the factor was a 6-digit code printed on the daemon's
terminal.
- **It needs a terminal.** A daemon without one cannot approve these actions at all.
- **It is weaker than the user's own password.** The terminal and the API client may share a
  screen.

The plan (sdlc 3) names polkit as the next factor. On this machine it is installed, and the KDE
authentication agent runs in the session.

## Decision

- **polkit replaces the code when its policy is installed.** At start the daemon runs
  `pkaction --action-id org.orvane.approve`. If the policy is there, the approval book's strong
  factor is `Factor.SYSTEM`; otherwise it stays `Factor.CODE`. Nothing else changes; there is no
  setting to choose.
- **Granting checks before it asks.** `orvane approve` (typed) reaches the gateway, which first
  checks that the approval is typed, open and in time (`ApprovalBook.ready`). Only then does it
  run `pkcheck --action-id org.orvane.approve --process <pid>,<start>,<uid>
  --allow-user-interaction` on the daemon process itself. A spoken yes or a stale approval
  therefore never opens a dialog.
- **The policy is strict.** It sets `allow_active=auth_self` and `no` for inactive and remote
  sessions, and never keeps the authorization, so every approval asks again. It is shipped in
  `packaging/polkit/` and installed with `scripts/install_polkit_policy.sh` (sudo, once).
- **Every doubt is a no.** Any exit but 0 is a refusal: not authorized, no agent, dismissed,
  malformed, or an error. So is a dialog still open when the approval expires (it is killed).
  Three failures close the approval and record `not_authenticated`. A `SYSTEM` card with no
  authenticator is never granted.
- **No details are passed.** polkit accepts `--detail` only from trusted callers. The dialog
  shows the policy's fixed message, which points to the card in the Orvane terminal.

## Consequences

- With the policy installed, approving a delete asks for the user's password in the desktop's
  own dialog, and the daemon no longer needs a terminal for approvals.
- The daemon must run inside the user's active graphical session. Started as a system service
  or over SSH it is not active, so polkit refuses, and those approvals fail closed until the
  policy is removed (falling back to the code).
- A local client holding the API token can make a password dialog appear. It cannot answer it,
  and three refusals close that approval.
