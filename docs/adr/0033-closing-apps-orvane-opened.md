# 0033: Orvane closes only the apps it opened, politely, through their own systemd scope

**Status:** accepted
**Date:** 2026-10-18

## Context

The user asked for Orvane to know which programs it opened and to close them when asked, but
only those: an app the user opened is never Orvane's to close. Closing must also not lose work.

## Decision

- **Every launch gets its own scope.** `apps.open` starts the app through `systemd-run --user
  --scope --unit=app-orvane-<id>-<random> --description=<desktop id>`, the
  `app-<launcher>-<id>-<random>.scope` naming systemd's desktop integration uses. The app's
  processes live in that scope's control group, so **systemd is the record** of what Orvane
  opened: no state of Orvane's own, and it survives a daemon restart. Without `systemd-run` the
  app opens as before and cannot later be closed.
- **`apps.close`** (tier 2, R1) closes an app by its name or id, and only if a running
  `app-orvane-*` scope holds it. That check is part of admission, so an app Orvane did not open
  is refused before any approval card, with its own sentence ("I didn't open that, so I won't
  close it"). A new `RefusalError` base class keeps such a refusal's type through admission,
  which otherwise reports every failure as malformed arguments.
- **Closing is polite.** A KWin script asks the windows of the scope's processes to close, as
  their close button does (`window.closeWindow()`), so an app with unsaved work can ask first.
  The postcondition then waits up to about 5 seconds for the scope to end; an app still open
  (asking "save changes?") is reported as not closed, never as closed.
- **No forced fallback.** Every other tool has a second method for when the first fails. Here
  the first "failing" usually means the app is asking the user something; killing it then would
  lose the work the question protects. On a desktop without KWin scripting, closing fails and
  nothing is closed.
- **The planner is told** which apps Orvane opened that still run, by their installed names, in
  the request's context line, so "which apps did you open?" and "close it" can be answered.
- The instant path understands "close X", "quit X" and "exit X".

## Consequences

- An app that hands the request to a copy already running (a second Firefox window) leaves its
  scope at once: Orvane did not open that copy, so it is not listed and is never closed.
- Closing works on KDE Plasma (KWin scripting over D-Bus). Other desktops need their own polite
  closer; until then `apps.close` refuses there rather than killing anything.
- Commands are argument vectors, never a shell; a scope name is accepted only if Orvane's
  pattern matches it, and its control group must lie inside the cgroup tree. The KWin script
  holds only process ids.
