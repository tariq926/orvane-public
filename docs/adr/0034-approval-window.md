# 0034: Orvane's own approval window; a click grants like a typed yes, and no more

**Status:** accepted
**Date:** 2026-10-18
**Amends:** ADR 0022 (typed grants), ADR 0025 (the polkit factor)

## Context

The user asked for approvals to pop up on the screen, as a system password dialog does for
anonsurf, instead of being typed in a terminal. Two reasons kept them in the terminal (ADR 0025):

1. Only a deliberate act should open the password dialog. If any request could open it, a TV
   saying "delete my files" or a planner steered by a web page could make password dialogs appear
   at will, and people learn to type their password into whatever appears.
2. polkit's dialog cannot say what is being approved: a caller may pass no details, so its
   message is fixed.

## Decision

- **Orvane's own window shows the card.** When an action waits for a yes or the system password,
  the daemon opens `orvane_daemon.approval_window`, a separate Tk program: what will happen, its
  consequence, its risk and reversibility, and, for a tier 3 action, that the password comes
  next. The card goes in on stdin; the answer comes back as the exit status.
- **Only a deliberate click approves.** Decline has the focus and is the default; Return, Space,
  Escape, closing the window and running out of time all decline. Approve can only be clicked: no
  key presses it and it cannot take the focus, so typing elsewhere when the window appears never
  approves. It is disabled for its first 1.5 seconds, so a click already on its way lands on
  nothing.
- **Text is shown, never interpreted.** Tk labels render no markup and every line passes
  `displayable`; kdialog was rejected because Qt renders rich text and its default button cannot
  be set to Decline.
- **A click is `Approver.DESKTOP`**, accepted alongside a typed grant; a spoken one still never is.
  It stands in only for the typed yes: a tier 3 action clicked still needs the system password,
  which the gateway asks for after the click as before, and a code-factor card gets no window,
  since its code is typed in the terminal. The decision event records the approver.
- **The window follows its approval.** If the approval closes another way (typed, expired,
  stopped), its window is closed. Each outcome ends in a desktop notification, its text escaped.
- It is used when the daemon has a display (`DISPLAY` or `WAYLAND_DISPLAY`) and Tk; with
  `ORVANE_APPROVAL_WINDOW=off`, approvals stay in the terminal. Typing `orvane approve` always works.

## Consequences

- An approval now opens a window wherever it was asked for, by voice too. Reason 1 above is met
  by what the window asks for: a deliberate click on a window that says exactly what will happen,
  and for tier 3, the password after it. A voice still cannot approve anything.
- Tests: the approval rules (a click grants like a typed yes and never replaces the code or the
  password; voice still refused), a safety test through the gateway (a clicked tier 3 action runs
  only after the password; a spoken yes never opens the dialog), the window's text and exit
  codes, the window service (approve, decline, refusal notice, closing when moot), and wiring.
