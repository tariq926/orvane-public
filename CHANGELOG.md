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
- U19 data model (`orvane.kernel`): `RiskTier` (0 Observe to 4 Forbidden), `Reversibility` (R0 to
  R3) and `ActionSafety`, which rejects declarations that contradict the tier definitions;
  undeclared actions default to tier 2 and R3. An `EventRegistry` of `EventSpec`s (payload, meta
  and undo schemas, allowed data classes and actors, reserved status) is enforced by the Ledger on
  every append: Secret refused first, unknown types, actors, data classes, oversized or
  unencodable parts and schema mismatches refused with content-free errors, and events a schema
  accepts only by rewriting refused. Metadata schemas that could hold free text are refused when
  declared, because plaintext meta can never be shredded. Kernel events get typed schemas
  (`RedactionMeta`, `ModelCall`) pinned by golden fixtures. `Ledger` now requires `registry=`.
  Spec `docs/specs/u19-data-model.md`; ADR 0004.
- U19 follow-ups: `orvane.common.documents` loads configuration and manifests as plain JSON:
  PyYAML only composes, Orvane types values as JSON does and refuses duplicate keys, non-text
  keys, explicit tags, and plain values some YAML version would not read as text (`yes`, `0755`,
  dates, `<<`). Size, nesting, value count and alias expansion are bounded while parsing; errors
  name the source and line, never content.
  Components append through an `EventWriter` bound to their principal; an `EventDraft` has no
  actor, so attribution is fixed by wiring (ADR 0005). `EventSpec` is generic over its metadata
  model, declares `meta` explicitly and offers `parse_meta`. Adds the `pyyaml` dependency (MIT).
  Spec `docs/specs/u19-follow-ups.md`.
