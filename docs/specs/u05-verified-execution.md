# U5 Verified execution (Phase 3, increment 3.1)

**Phase:** P3 Glass · **Upgrades:** U5, U19 (rollback only) · **Catalog:** none (foundation for 89)

## Behavior

Every tool run follows **preflight → act → verify → commit or roll back → report**:

1. **Preflight.** The tool's `Postcondition.prepare(args)` records whatever the check needs from
   before the action. For example, `files.move` records which filesystem object the source is.
2. **Act.** The handler runs, as today, behind policy and a capability token.
3. **Verify.** `PendingCheck.confirm(result)` checks the declared postcondition against the
   real system. The runner returns `Verified` or `Unverified`, and never a bare outcome.
4. **Commit or roll back.** A verified action is journaled and recorded as before. For an
   unverified action, the gateway records `action.executed` (it did run), then rolls back:
   - **With an undo the policy allows without a second factor:** runs it through the same token
     path, as a compensating action, and that undo is itself verified.
   - **When the undo needs confirmation:** keeps the action on the undo stack, so "undo that"
     can reverse it once confirmed.
   - **When there is no undo:** nothing can be rolled back.

   Last, it appends `action.unverified` with the rollback result.
5. **Report.** The gateway raises `ActionNotVerifiedError(tool, rollback)`. The daemon turns it
   into an `Unconfirmed` outcome, and the user hears or reads one of:

| `rollback` | Spoken / CLI |
|---|---|
| `rolled_back` | "I couldn't confirm that worked, so I undid it." |
| `awaiting_undo` | "I couldn't confirm that worked. Say undo that to reverse it." |
| `failed` | "I couldn't confirm that worked, and undoing it failed too." |
| `not_possible` | "I couldn't confirm that worked." |

A tool cannot be registered without a postcondition: `ToolRegistry` refuses it when it is
built, so invariant 3 is enforced by the constructor rather than by an if-chain.

### Postconditions of the Phase 1 tools

| Tool | Checked after the action |
|---|---|
| `files.create_folder` | The returned path is a directory |
| `files.remove_empty_folder` | The returned path no longer exists |
| `files.move` | The source is gone, and the destination is **the same filesystem object** (device and inode) the source was before the move |
| `system.set_volume` | Reading back gives the new level (now also for `delta`), or the requested mute state |
| `apps.open` | A process of the entry's `Exec` program is running, polled for up to 3 s |
| `notes.create` | The returned file exists and contains the note body |
| `system.type_text` | The typer exited cleanly (process-level only; see limits) |

The move check compares device and inode, not content hashes. `LocalFileStore.move` is an
atomic `rename`, which keeps both, so the check is exact, costs O(1) for files and folders of
any size, and never reads file contents.

## Proof

- `tests/unit/action/test_postconditions.py`: for each tool, the check passes on the real
  effect and fails on a faked or missing one.
- `tests/unit/action/test_tools.py`:
  - rollback runs the undo and reports `rolled_back`;
  - a refused rollback stays undoable;
  - a failed rollback reports `failed`;
  - an unverified compensation is not rolled back again.
- `tests/unit/glassbox/test_journal_rebuild.py`: a rolled-back action is not on the rebuilt
  undo stack.
- `tests/safety/test_false_done.py`: every Phase 1 tool, run against fakes that silently skip
  the effect, is reported as unconfirmed, never as done. **False-done count: 0.**

## Threat check (sdlc 6.2)

1. **Untrusted input:** none new. Postconditions read local state the action itself changed.
2. **New sink:** none. Rollback reuses existing compensating tools through policy and a token.
3. **Worst case from a hijacked model:** it cannot use rollback to run an undo that would
   otherwise need a second factor. A tier 3 compensation is never run automatically
   (`awaiting_undo`).
4. **Data class:** `action.unverified` stores the tool, its tiers and the rollback result in
   plaintext metadata. Our own fixed failure text goes in the encrypted payload. No user
   content is added.
5. **Undo:** rolled-back actions leave the undo stack, and the Ledger rebuild agrees, because
   the compensating `action.executed` event pops them.

## Limits and follow-ups

- **Retry once on another method** (U5) was built in 3.9 (ADR 0026). Volume (`pactl`, then
  `wpctl`) and app launching (`gtk-launch`, then `gio launch`) have a second method. A method
  that could not act is retried at once. One that acted but was not confirmed is rolled back,
  and retried only if the rollback was confirmed.
- **`apps.open`** checks that the process is running, not that its window is visible (Phase 6,
  screen understanding). `Exec` lines that start through `flatpak`, `snap` or `env` wrappers
  name no checkable program, so these launches report `not_possible` honestly rather than
  claiming success.
- **`system.type_text`** cannot see the typed text until screen reading exists (Phase 6).
- **`notes.create`** and `apps.open` still have no undo; that is the undo manager (3.2).
