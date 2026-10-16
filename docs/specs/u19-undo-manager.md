# U19 Undo manager (Phase 3, increment 3.2)

**Phase:** P3 Glass · **Upgrades:** U19 (undo manager), U1 (undo projection) · **Catalog:** 3

## Behavior

**The undo stack is derived from the Ledger alone.** `UndoProjection` folds `action.executed`
events from every session into the list of actions that can still be reversed:

- A non-compensating run of a public tool adds an entry, whether or not it has an undo.
- A compensating run removes the entry named by its `caused_by`.
- Older compensations, written before `caused_by` was set, remove the latest entry that has an
  undo, which is what the Phase 1 journal did.

The gateway brings the projection up to date (`ProjectionRunner.catch_up`) before it reads it.
As a result:
- **Undo survives a daemon restart and a new session.**
- **A forget clears and rebuilds the stack.** A forgotten action's undo can no longer be read, so
  it cannot be run.
- **The in-memory `ActionJournal` and `rebuild_undo_journal` are gone,** and so are the
  `refresh_undo_journal` calls that kept them in step.

**Every action is recorded.** The gateway now requires its Ledger writer and session; the old
"no writer, no record" path silently skipped the Ledger and is removed (AGENTS.md invariant 4).

**"Undo that" means the most recent action, and only that action.**

| Most recent action | Result | Said |
|---|---|---|
| R0 or R1 with an undo | The undo runs, verified like any action | "Done." |
| Opened an app (no undo yet) | Nothing runs | "I can't close apps yet." |
| R3 (typed text) | Nothing runs | "That can't be undone." |
| None left | Nothing runs | "There's nothing to undo." |

It never reaches past an action it cannot undo to reverse an older one. Older actions are
listed with `orvane undo --list` and reversed with `orvane undo <action id>`
(`GET /v1/undo`, `POST /v1/undo {"action": id}`). They go through the same policy, token and
verification as "undo that".

**Changes to the tools' undos:**
- **`notes.create`** is now undoable. Its undo, the internal tool `notes.trash` (tier 1, R1),
  moves the note to the freedesktop Trash, from which the user can restore it. It refuses any
  path outside the Orvane notes folder.
- **`system.set_volume`** with `muted: false` on an output that was not muted now records a
  no-op undo instead of none. Undoing a no-op is not refused.

## Proof

- `tests/unit/glassbox/test_undo.py`:
  - projection folding: `caused_by` removal, legacy compensations, other event types ignored;
  - sessions combined, forgotten events dropped;
  - a rebuild equals the live projection.
- `tests/unit/action/test_tools.py`:
  - undo after a restart, and undo by id;
  - an app is not closed, and undo does not reach back past it;
  - R3 refused; nothing to undo.
- `tests/unit/action/test_notes_trash.py`: the Trash spec layout, name collisions, and a refused
  path outside the notes folder.
- `tests/unit/glassbox/test_undo_properties.py` (Hypothesis): any sequence of Phase 1 actions, undone
  until nothing is left, returns the folders, files, volume and notes to where they started, and
  the rebuilt projection always equals the live one.
- `tests/safety/test_undo_safety.py`:
  - a forged `notes.trash` cannot trash files outside the notes folder;
  - a tier 3 undo still needs confirmation, by id as well;
  - a forgotten action cannot be undone.

## Threat check (sdlc 6.2)

1. **Untrusted input:** none new. Undo invocations come from encrypted Ledger events that
   Orvane wrote. The action id in `POST /v1/undo` is matched against the projection, never used
   as a path.
2. **New sink:** the Trash. `notes.trash` resolves the path and refuses anything outside the
   notes root, even from a forged undo record. Trashed notes stay on the same filesystem, in the
   user's `$XDG_DATA_HOME/Trash`.
3. **Worst case from a hijacked model:** it can ask to undo any listed action by id. Each undo is
   still policy-checked, and tier 3 needs explicit confirmation. Undo can only run compensations
   Orvane recorded for its own actions.
4. **Data class:** no new events. `GET /v1/undo` returns the user's own action arguments to the
   authenticated loopback client, as `replay` already does.
5. **Undo:** trashed notes can be restored from the Trash by the user.

## Limits and follow-ups

- **Closing an opened app** waits for window control (Phase 6), which can send a normal close so
  the app asks to save work.
- **The stack keeps the 1,024 most recent public actions.** Older ones remain in the Ledger but
  are no longer undoable.
- **The Outbox (R2) and the R3 "cannot be undone" preview** are increments 3.3 and 3.5.
