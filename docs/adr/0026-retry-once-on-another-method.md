# 0026: Verified execution retries once on a tool's second method

**Status:** accepted
**Date:** 2026-10-17

## Context

Blueprint U5 says: "If verification fails, Orvane retries once on a different ladder rung,
then rolls back." Until 3.9 no tool had a second method, so this was deferred to U4 (the
Reliability Ladder). Two tools have a real second method on this machine:
- **Volume:** `pactl` and `wpctl`.
- **App launching:** `gtk-launch` and `gio launch`.

## Decision

- **A tool may declare further methods** (`ToolMethod`: name, handler, postcondition) after its
  first. Each method reads its effect back through its own port, so `wpctl`'s change is
  confirmed by `wpctl`. They are bound in `build_registry` from `Fallbacks`, and only for
  commands that are installed.
- **At most two attempts** (`MAX_ATTEMPTS`), and only for requested actions:
  - **A method that could not act** raised before its effect, so the next method is tried at
    once. This also applies to undos, since nothing happened.
  - **A method that acted but was not confirmed** is rolled back first. The next method runs
    only if that rollback was itself confirmed. An action that cannot be rolled back (an
    opened app) is never retried, so a second window is never launched.
- **Every attempt is recorded.** Each run, its `action.unverified` and its rollback are their
  own events. A run on a second method carries `method` in its metadata, which starts the
  personal "what works on this machine" map that U4 describes.
- **Levels are absolute.** The `wpctl` adapter sets exact fractions, never relative steps, so
  a retry cannot apply a change twice.

## Consequences

- Volume and app launching keep working when one tool is missing or broken. The Ledger shows
  which method worked.
- Preferring the method that last worked, and the accessibility, OCR and vision rungs, come
  with perception (Phase 6). This slice does not reorder methods.
