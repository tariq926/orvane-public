# U19a: Data model: event type registry, risk tiers, reversibility classes

**Phase:** P1 · **Catalog:** 62 (base) · **Upgrades touched:** U1, U19

## Behavior

Gives Orvane one shared vocabulary for *what an event is* and *how dangerous and recoverable an
action is*, and makes the Ledger refuse anything outside it:

- **Event type registry.** Every event type has a spec: a payload schema, a schema for its
  plaintext `meta`, an optional undo schema, the data classes it may carry, optionally which actors
  may write it, and whether only the kernel may. The Ledger validates every append against the
  registry and refuses unknown types, payloads, metadata or undo records that do not match, data
  classes the type does not allow, and actors it does not admit. Typos and ad-hoc event shapes can
  no longer reach the permanent log, and readers parse payloads with the same schemas.
- **Metadata is structural by construction.** `meta` is stored in plaintext and can never be
  shredded, so a spec whose metadata schema could hold free text (a string or key without an
  anchored pattern, free object keys, any JSON value, extra fields, a validator that can skip the
  schema) is refused when it is declared. Patterns follow Pydantic's default Rust regex engine.
- **Schemas accept values unchanged.** The Ledger stores what was offered, so an event that a
  schema accepts only by rewriting, dropping or ignoring part of it is refused.
- **Risk tiers 0 to 4** (blueprint 13.2): Observe, Reversible, Impactful, Destructive, Forbidden.
  *How impactful* an action is.
- **Reversibility classes R0 to R3** (U19): Reversible, Compensable, Delayable, Irreversible.
  *How recoverable* an action is.
- **`ActionSafety`**: the pair every tool declares. Declarations that contradict the tier
  definitions are rejected: an Observe (tier 0) action has no effect, so it must be R0; a
  Reversible (tier 1) action must be R0 or R1. Undeclared actions get the blueprint's deny-by-
  default pair: tier 2 and R3 (`permissions.yaml`: `default_tier: 2`, `default_reversibility: R3`).
- **Data classes** already exist (`orvane.kernel.data_classes`); specs reference them.

Out of scope: approval decisions derived from tier and reversibility (policy engine, U8), the
Outbox and undo manager (Phase 3), tool manifests and `action.*` event types (tools increment).

## Contract

- Risk tier / reversibility: not a tool (kernel vocabulary).
- Postcondition: no event whose type, payload, metadata or data class violates its registered spec
  is ever committed; validation happens before anything is written.
- Data classes: Secret is still refused first, with `SecretDataRefusedError`; no spec may allow it.
- Capabilities: none.

## Design

| Module | Responsibility |
|--------|----------------|
| `orvane.kernel.risk` | `RiskTier`, `Reversibility`, `ActionSafety`, `UNDECLARED_ACTION_SAFETY` |
| `orvane.kernel.registry` | `EventSpec`, `EventRegistry` (validation, lookup, payload parsing), kernel specs |
| `orvane.kernel.event_types` | Kernel event schemas: `redaction` (`RedactionMeta`), `model.call` (`ModelCall`) |
| `orvane.kernel.structural` | `free_text_location`: proves a metadata schema admits no free text |
| `orvane.kernel.encoded` | `EncodedEvent`, `encode_event`, size limits: the exact bytes validated and stored |
| `orvane.kernel.ledger`, `transaction` (changed) | `Ledger(..., registry=)`; every append is validated; reserved types come from specs |
| `orvane.kernel.shred`, `replay` (changed) | Build and read their events through the typed schemas |

Key decisions (ADR 0004):

- **The registry is enforced at the Ledger boundary**, not by convention: every append, including
  the kernel's own redactions, is validated before encryption. Each layer contributes its own specs
  (`EventRegistry(specs)`); the kernel's are always included, so a Ledger can always record a
  redaction. Duplicate types are rejected when the registry is built.
- **Order of checks:** Secret data first (whatever the type), then the type, reserved status,
  the kernel subject, actor and data class, then encoding and size limits, and only then the
  schemas, so an oversized event is never parsed.
- **What is validated is what is stored:** `EventRegistry.validate` returns the canonical bytes it
  validated (`EncodedEvent`), and the transaction encrypts those same bytes. Schemas are frozen
  Pydantic models with `extra="forbid"`, validated in strict JSON mode, and each part must dump
  back to exactly what was offered (`rewritten_by_schema` otherwise).
- **Actors:** a spec may restrict who its type is attributed to. `model.call` admits only
  `model:<tier>`, because replay feeds recorded responses back to the planner as model output.
  The actor is declared by the writer, so this catches mistaken attribution, not forgery.
- **Reserved types** are declared by their spec (`reserved=True`); `redaction` is the only one
  today.
- **Schema evolution:** compatible changes add optional fields with defaults; incompatible changes
  get a new type name. Golden fixtures of every registered kernel type, as first recorded, must
  keep validating; a test fails if a registered type has no fixture.
- **Validation errors never quote content**: they name the event type and list Pydantic error codes
  only, and are not chained to the `ValidationError` or encoder error (both can quote input). An
  unexpected exception from a schema's own validator refuses the event the same way.
- **Risk tier rejects booleans.** Strict JSON validation of an `IntEnum` accepts `false` as `0`;
  a boolean tier is refused explicitly.
- `ActionSafety` uses the manifest field names `risk` and `reversibility` (blueprint 34.4), so the
  tools increment can embed it in manifests and `action.*` metadata unchanged.

## Threat questions (sdlc 6.2)

1. **Untrusted input:** event payloads can contain untrusted text; validation treats it as data and
   error messages never echo it.
2. **New sinks:** none.
3. **Worst hijacked action:** a component could write malformed or misattributed events, such as
   a model response recorded under a skill. The registry refuses unknown shapes and actors a type
   does not admit, and reserved types still need `append_reserved`. Code that can call
   `Ledger.append` can still claim any actor; binding writers to authenticated principals is a
   follow-up for the policy layer (U8).
4. **Data leaving the machine:** none.
5. **Undo / forgetting:** unchanged; `redaction` metadata is now schema-checked.

## Proof

- Risk: tier and reversibility values and ordering; contradictory declarations rejected (every
  combination checked); boolean and out-of-range tiers rejected; undeclared default is tier 2/R3;
  unknown fields rejected.
- Registry: duplicate types, malformed names or actor patterns, and Secret-allowing specs rejected
  at construction; kernel specs always present; unknown type, wrong payload, meta or undo,
  disallowed data class or actor, unencodable values (NaN, lone surrogates) and misbehaving
  validators each refused with a content-free, unchained error before anything is written
  (Ledger head unchanged); Secret refused first even for reserved, unknown or oversized events;
  spec-reserved types refused to callers and accepted from the kernel.
- Property: whatever the Ledger accepts is stored exactly as offered (payload, undo and meta equal
  the offered values and the validated bytes) and parses to its model when read back.
- Structural metadata: every way a schema can admit free text is located, including unanchored
  value and key patterns, multi-line and verbose regex modes, wrap and plain validators, and
  hand-written schemas; payload and undo schemas are not restricted.
- Rewriting schemas (before-validators, `extra="ignore"`, normalizing validators, booleans turned
  into numbers, failing serializers) refuse the event; defaults and whole numbers for floats are
  not false positives.
- Golden fixtures for `redaction` and `model.call` validate; every kernel type has a fixture; what
  the kernel writes has the fixtures' shape. Redactions from forgetting and retention conform.

## Follow-ups

- Tool manifests (tools increment): parse with a JSON/YAML loader that rejects duplicate keys, so
  a repeated `risk` cannot override the first; embed `ActionSafety`; add `action.*` specs.
- Typed metadata parsing (`parse_meta`) when the first reader needs it.
- Bind writers to authenticated principals (U8), so an actor such as `model:<tier>` cannot be
  claimed by other code holding the Ledger; until then, actor rules catch mistakes only.
