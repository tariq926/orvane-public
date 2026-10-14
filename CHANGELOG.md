# Changelog

## Unreleased

- Phase 0: repository foundation, Cursor kit, `orvane.common` errors and logging.
- U1 Ledger core (`orvane.kernel`): append-only SQLite event log with a SHA-256 hash chain over
  ciphertext, per-subject ChaCha20-Poly1305 encryption with keys wrapped by a keychain master key,
  crypto-shredding with `redaction` events, retention by data class, tamper and corruption
  detection, and hardened file handling. `orvane.common.clock` adds the injectable clock.
  Spec `docs/specs/u01-ledger.md`; ADRs 0001 to 0003.
- U1 event bus, projections and replay (`orvane.kernel`): `EventBus` tails the Ledger through
  commit listeners with no queue to overflow, and never delivers buffered content forgotten before
  delivery; `ProjectionRunner` keeps `View`s current, swaps rebuilds in whole, clears and rebuilds
  on every forget, clears on failure, and supports read-your-writes with `wait_until_applied`;
  `SessionsProjection`; `RetentionKeeper` turns key expiry into `redaction` events on a timer;
  `ReplayTape` replays recorded `model.call` events and reports the first divergence by index
  only. The Ledger gains `forget_generation`, `time_until_next_expiry` and commit listeners with
  their own lock. Spec `docs/specs/u01-bus-projections-replay.md`.
