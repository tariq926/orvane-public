# U19a: Data model: event type registry, risk tiers, reversibility classes

**Phase:** P1 · **Catalog:** 62 (base) · **Upgrades touched:** U1, U19

## Behavior

Gives Orvane one shared vocabulary for *what an event is* and *how dangerous and recoverable an
action is*, and makes the Ledger refuse anything outside it:

- **Event type registry.** Every event type has a spec: a payload schema, a schema for its
  plaintext `meta`, and the data classes it may carry. The Ledger validates every append against
  the registry and refuses unknown types, payloads or metadata that do not match, and data classes
  the type does not allow. Typos and ad-hoc event shapes can no longer reach the permanent log,
  and readers can parse payloads with the same schemas.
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
| `orvane.kernel.registry` | `EventSpec`, `EventRegistry` (validation, lookup, payload parsing) |
| `orvane.kernel.event_types` | Kernel event schemas: `redaction` (`RedactionMeta`), `model.call` (`ModelCall`) |
| `orvane.kernel.ledger`, `transaction` (changed) | `Ledger(..., registry=)`; every append is validated |
| `orvane.kernel.shred`, `replay` (changed) | Build and read their events through the typed schemas |

Key decisions (ADR 0004):

- **The registry is enforced at the Ledger boundary**, not by convention: every append, including
  the kernel's own redactions, is validated before encryption. Each layer contributes its own specs
  (`EventRegistry(specs)`); the kernel's are always included, so a Ledger can always record a
  redaction. Duplicate types are rejected when the registry is built.
- **Schemas are frozen Pydantic models with `extra="forbid"`, validated in strict JSON mode**, the
  same way stored payloads are decoded, so what is accepted on write is exactly what parses on
  read.
- **Schema evolution:** compatible changes add optional fields with defaults; incompatible changes
  get a new type name. Golden fixtures of every registered kernel type, as first recorded, must
  keep validating; a test fails if a registered type has no fixture.
- **Validation errors never quote content**: they name the event type and list Pydantic error codes
  only, and are not chained to the `ValidationError` (which quotes input).
- **Risk tier rejects booleans.** Strict JSON validation of an `IntEnum` accepts `false` as `0`;
  a boolean tier is refused explicitly.
- `ActionSafety` uses the manifest field names `risk` and `reversibility` (blueprint 34.4), so the
  tools increment can embed it in manifests and `action.*` metadata unchanged.

## Threat questions (sdlc 6.2)

1. **Untrusted input:** event payloads can contain untrusted text; validation treats it as data and
   error messages never echo it.
2. **New sinks:** none.
3. **Worst hijacked action:** a component could try to write malformed or forged events; the
   registry now refuses unknown shapes, and reserved types still need `append_reserved`.
4. **Data leaving the machine:** none.
5. **Undo / forgetting:** unchanged; `redaction` metadata is now schema-checked.

## Proof

- Risk: tier and reversibility values and ordering; contradictory declarations rejected (every
  combination checked); boolean and out-of-range tiers rejected; undeclared default is tier 2/R3;
  unknown fields rejected.
- Registry: duplicate types and Secret-allowing specs rejected at construction; kernel specs always
  present; unknown type, wrong payload, wrong meta and disallowed data class each refused with a
  content-free error before anything is written (Ledger head unchanged); Secret still raises
  `SecretDataRefusedError`; payload parsing returns the typed model.
- Golden fixtures for `redaction` and `model.call` validate; every kernel type has a fixture.
- Redactions written by forgetting and retention conform to `RedactionMeta`.
