# U19 The Outbox (Phase 3, increment 3.3)

**Phase:** P3 Glass · **Upgrades:** U19 (Outbox) · **Catalog:** 89

## Behavior

An R2 (delayable) action happens in two parts:

1. **Now, reversibly.** For example, the file is moved into a private holding area.
2. **After a countdown, irreversibly.** For example, the held file is deleted.

Between the two it waits in the **Outbox**. "Undo that" during the countdown cancels it and puts
everything back exactly.

```
files.delete ── verified ─► held (10 s) ──► files.purge (commit)     undo now: "can't be undone"
                               │
                               └─ "undo that" / cancel ─► files.release (file back, same inode)
```

**How a delayable tool is declared.** Its handler returns a `ToolEffect` with both an `undo` (the
cancel) and a `commit`. The runner refuses an R2 outcome missing either, reporting it as
unverified. The gateway records the run (the commit invocation goes in the encrypted payload),
then starts a timer of `hold_s` (default 10 s).

**When the timer fires:**
- **The action is still waiting:** the commit runs through policy, a token and its
  postcondition, and is recorded with `commits: true` and `caused_by` set to the held action.
  Policy is checked again at commit time; the original confirmation carries over, but a mode
  that no longer allows the commit cancels the action instead.
- **The action was already undone:** the timer does nothing.

Undo and commit are serialized by one lock, so they can never both happen.

**The Outbox's state lives in the Ledger.** It is the undo projection: a waiting action is an undo
entry with a commit.
- A cancel is an ordinary compensation (`caused_by`).
- A commit turns the entry into "cannot be undone", so "undo that" never reaches past it.

**When the daemon starts, it cancels everything left waiting** (`ActionGateway.cancel_held`): the
countdown was never seen through, so nothing irreversible happens. The same call is the hook the
panic phrase (3.4) will use. On shutdown, timers stop and waiting actions are cancelled on the next
start.

**What the user is told.** A delayable action is reported as `Held` ("That happens in 10 seconds.
Say undo to stop it."), not "Done."

### `files.delete`: the first R2 tool

| Tool | Tier / class | Effect | Postcondition |
|---|---|---|---|
| `files.delete` (public) | 3 / R2 | Moves the path into `$ORVANE_DATA/outbox/<random>/` | Gone from its path; the held object is the same (device and inode) |
| `files.release` (internal cancel) | 1 / R0 | Moves it back | Back at its path as the same object; nothing left held |
| `files.purge` (internal commit) | 3 / R3 | Deletes the held object | Nothing left held |

**Guards on `files.delete`:**
- **A link is deleted, never the file it points to.** The path's parent folder is resolved, but
  the final part is not, so for a symbolic link the link itself is held.
- **Protected locations are refused.** The home folder itself, the Orvane data and config folders
  (where the Ledger lives) and the holding area are refused, and so is any folder that contains
  one of them (AGENTS.md: Orvane cannot be used to destroy its own records).
- **Only the holding area is ever touched by commit and cancel.** `files.purge` and
  `files.release` act only on paths inside it, whatever their arguments say.

The default mode allows tiers 0 and 1, so `files.delete` is refused by policy in the shipped
configuration. It becomes usable with a mode that allows tier 3 with confirmation and the second
factor (increment 3.5).

## Proof

- `tests/unit/glassbox/test_outbox.py`:
  - held, then committed when the timer fires;
  - undone within the window, restoring the same inode;
  - undo after commit is refused; a timer after a cancel does nothing;
  - a mode change at commit time cancels;
  - start-up cancels everything left waiting;
  - an R2 tool without a commit is unverified;
  - undo and commit racing produce exactly one outcome.
- `tests/unit/action/test_holding_area.py`:
  - hold, release and purge;
  - protected paths and their ancestors refused;
  - paths outside the holding area refused for release and purge;
  - a symbolic link is held as itself.
- `tests/unit/action/test_ledger_events.py`: events written before this increment, without
  `commits` or `commit`, still validate (migration).
- `tests/safety/test_outbox_safety.py`:
  - delete is refused without confirmation, and from voice;
  - the Ledger's folder and its ancestors cannot be deleted;
  - a forged purge cannot reach outside the holding area;
  - nothing is purged after a cancel.

## Threat check (sdlc 6.2)

1. **Untrusted input:** none new. The deleted path comes from the user or planner as for
   `files.move`, and is checked against the home folder.
2. **New sink:** permanent deletion. It is tier 3: policy needs confirmation, and voice can never
   give it. It is delayed, so it can be cancelled, and it runs only inside the holding area. The
   Ledger, config and holding area are protected.
3. **Worst case from a hijacked model:** it can only request deletion. It cannot confirm it, and
   it cannot reach the Ledger. Even after approval, nothing is destroyed until the countdown ends
   in a live daemon.
4. **Data class:** the encrypted payload stores the deleted path and the holding path. No
   contents are stored. Metadata adds one structural boolean.
5. **Undo:** cancel within the window. After commit, it is reported as "cannot be undone", which
   is honest.

## Limits and follow-ups

- **No live notifications yet.** The countdown and the commit result are not announced (HUD
  cards and spoken notices come with the HUD, Phase 5); a failed commit is logged and the held
  file stays in place until the next start cancels it.
- **Forgotten waiting actions.** If a waiting action is forgotten before it is committed or
  cancelled, its held file stays in the holding area: its path is no longer readable. Reporting
  such orphans belongs to `orvane doctor` (3.7).
- **Moves within one filesystem only.** Holding uses rename, so `files.delete` refuses paths on
  another filesystem than the data folder; the move fails before anything is lost.
