# Changelog

## Unreleased

- Phase 0: repository foundation, Cursor kit, `orvane.common` errors and logging.
- U1 Ledger core (`orvane.kernel`): append-only SQLite event log with a SHA-256 hash chain over
  ciphertext, per-subject ChaCha20-Poly1305 encryption with keys wrapped by a keychain master key,
  crypto-shredding with `redaction` events, retention by data class, tamper and corruption
  detection, and hardened file handling. `orvane.common.clock` adds the injectable clock.
  Spec `docs/specs/u01-ledger.md`; ADRs 0001 to 0003.
