# U01: Ledger core (append, read, verify, forget, retention)

**Phase:** P1 · **Catalog:** 62 (base) · **Upgrades touched:** U1, U14

## Behavior

Everything Orvane does is recorded as an immutable event in one local, encrypted, hash-chained log.
This increment delivers the storage core that every later component writes to:

- `append` records an event. Its payload (and optional compensating action) is encrypted with a
  per-subject key; the hash chain covers ciphertext plus metadata.
- `get` and `iter_events` return events with their payload revealed, or marked as forgotten when its
  key was shredded or has expired.
- `verify` walks the whole chain and reports the first break: a sequence gap, a wrong `prev_hash`
  or a wrong `hash`.
- `forget_subject` shreds every key of a subject (for example a session) and appends a `redaction`
  event that records *that* something was forgotten, never *what*.
- `enforce_retention` shreds keys whose data-class lifetime has elapsed (Sensitive 7 days,
  Personal 90 days, Public indefinitely). Secret data is refused outright.

Out of scope for this increment (later Phase 1 items): event bus, projections and rebuild, replay,
CLI commands, async facade for the daemon.

## Contract

- Risk tier: not a tool (kernel infrastructure).
- Reversibility: not applicable; the Ledger *is* the undo record.
- Postcondition: `append` returns only after the event is durably committed (`synchronous=FULL`).
- Data classes read/written: Public, Personal, Sensitive. Secret is rejected with
  `SecretDataRefusedError` before anything is written.
- Capabilities needed: one SQLite file under the user's data directory, created with mode `0600`;
  the OS keychain (Secret Service) for the master key.

## Design

| Module | Responsibility |
|--------|----------------|
| `orvane.common.clock` | `Clock` protocol, system clock, epoch-microsecond conversion |
| `orvane.kernel.errors` | Ledger exception hierarchy |
| `orvane.kernel.data_classes` | `DataClass` enum and `RetentionPolicy` |
| `orvane.kernel.events` | Identifiers, `NewEvent` (Pydantic, boundary), `LedgerRecord`, `OpenedEvent` |
| `orvane.kernel.hashchain` | Canonical encoding, event hash, streaming `ChainVerifier` |
| `orvane.kernel.crypto` | `SecretKey`, AEAD seal/open (ChaCha20-Poly1305 with associated data) |
| `orvane.kernel.keychain` | `MasterKeySource` protocol and the OS keychain implementation |
| `orvane.kernel.keys` | Subject keys: creation, rotation, wrapping under the master key, shredding |
| `orvane.kernel.schema` | Connection setup, pragmas, schema migration, append-only triggers |
| `orvane.kernel.shred` | Forgetting a subject and retention enforcement |
| `orvane.kernel.ledger` | `Ledger` facade: transactions, append, read, verify, forget |

Key decisions (see ADR 0001, 0002 and 0003):

- **Timestamps** are integer microseconds since the Unix epoch, so hashing never depends on float
  formatting.
- **Associated data** binds each ciphertext to its event id, key id and role (`payload` or `undo`).
  Copying ciphertext from one event into another fails authentication.
- **Key rotation:** a subject key accepts writes for one rotation period (default one day) and is
  shredded when its data-class lifetime ends. An event is therefore retained for between
  `lifetime - rotation` and `lifetime`, never longer.
- **Expired keys are unreadable immediately**, and a read that notices expiry shreds the key on
  the spot, so a clock set back later cannot revive the data. Event timestamps record the clock;
  order comes only from sequence numbers. Keys created under a future clock are never reused
  (ADR 0003).
- **The master key is created only for a brand-new Ledger.** An existing Ledger whose keychain
  entry is missing fails with `MasterKeyMissingError`, and a sealed check value catches a wrong
  key at open.
- **Failures leave no half-written state.** A failed commit rolls back; a failed rollback closes
  the Ledger. Database errors surface as `LedgerStorageError`.
- **Forgetting reports residue honestly:** receipts say whether the write-ahead log was
  truncated after shredding, and every open truncates it again.
- **File safety:** the directory is owned by the user and made 0700; the database and SQLite side
  files must be the user's own regular, non-hard-linked files. Checks use descriptors, not paths.
- **Keys and events share one SQLite file**, so shredding keys and appending the `redaction` event
  commit atomically. Subject keys are stored wrapped by the master key, so a leftover disk block
  holding a wrapped key is useless without the keychain.
- **Append-only is enforced twice:** the code has no update or delete statements for events, and
  SQLite triggers abort any `UPDATE` or `DELETE` on the events table.
- `redaction` is a reserved event type; only the shredder can emit it, so a caller cannot forge
  deletion records.

## Threat questions (sdlc 6.2)

1. **Untrusted input:** event payloads may contain untrusted text, but they are stored encrypted and
   are never interpreted. `meta` is plaintext and hashed; callers must keep it to structural values
   (tool names, tiers, counts). Taint labels are validated against `untrusted:<source>`.
2. **New sinks:** the SQLite file. Paths come from configuration, never from model output.
3. **Worst hijacked action:** a hijacked component with Python access could try to rewrite history.
   Triggers block in-place edits; `verify` detects any edit, reorder or deletion in the middle of
   the chain. Truncating the tail is not detectable from the chain alone; head anchoring is a
   follow-up (Phase 3, `orvane doctor`).
4. **Data leaving the machine:** none. No network code.
5. **Undo / forgetting:** events are never removed; forgetting is crypto-shredding plus a
   `redaction` event, followed by a WAL checkpoint so freed key pages leave the WAL.

## Proof

- Hash-chain tests: verification passes on an intact chain; detects payload edits, metadata edits,
  reordering, sequence gaps and `prev_hash` breaks.
- Property-based tests (Hypothesis): any sequence of appends verifies and reads back identically.
- Crypto tests: wrong key, wrong associated data and tampered ciphertext all fail.
- Shredding tests: after `forget_subject`, the payload is reported as forgotten, the chain still
  verifies, no plaintext or key material remains in the database file, and the key is never reused.
- Retention tests with a fake clock: expiry boundaries for each data class; Secret is refused.
- Safety tests: SQL `UPDATE`/`DELETE` on events is rejected by the database; `redaction` cannot be
  appended by callers; the database file is created with mode `0600`.
- Latency budget: `append` under 5 ms on this laptop (measured in the test suite as a smoke check,
  not asserted, to keep tests deterministic).
