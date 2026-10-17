# 0027: The Outbox keeps a holding folder per filesystem

**Status:** accepted (amends ADR 0020)
**Date:** 2026-10-17

## Context

ADR 0020 holds a deleted path by renaming it into `<data>/outbox`. A rename never copies
data and keeps the object whole, but it cannot cross filesystems. So a delete failed, harmlessly
but with only "Not done: ExecutionError", whenever the file sat on another filesystem than the
data folder. Two cases hit this:
- a disk mounted inside home;
- a data folder kept elsewhere. The Phase 3 demo had it in `/tmp`, which is tmpfs.

## Decision

- **The same filesystem, the same as before.** A path on the data folder's filesystem is held
  in `<data>/outbox`.
- **Another filesystem: a folder at its top.** A path on any other filesystem is held in
  `<top>/.orvane-outbox-<uid>`, as the freedesktop Trash keeps `.Trash-<uid>` per disk.
  `<top>` is the highest folder on that filesystem that is still inside home, so it never
  climbs above home.
- **That folder must be this user's own private folder.** It is created with mode 0700. Before
  every hold, release and purge it must be:
  - a real folder, not a link;
  - owned by this user;
  - closed to group and others.

  Otherwise nothing is held there, since on a shared disk someone else could have planted it.
  Release and purge accept only slots of `<data>/outbox` or of such a folder inside home.
- **Mount points are never held,** and holding folders are protected like the Ledger.
- **Refusals say why.** The errors are `ProtectedPathError` (Orvane's own data, settings, a
  holding folder) and `CannotHoldError` (for example a read-only disk). Neither chains the
  `OSError`, which names the path.

## Consequences

- Deleting from any writable disk inside home is held and undoable, as it is on the home disk.
- **A per-disk holding folder is left in place,** at most one per disk. It is hidden and empty
  once its holds finish.
- **The self-audit's `outbox_orphans` check still scans only `<data>/outbox`.** Orphans on
  other disks are not reported yet.
