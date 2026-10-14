# U19b: Follow-ups: strict documents, attributed writers, typed metadata

**Phase:** P1 · **Upgrades touched:** U1, U8 (groundwork), U19, U21 (groundwork)

## Behavior

Closes the follow-ups recorded in `docs/specs/u19-data-model.md`:

- **Strict documents.** Configuration and manifests (YAML, of which JSON is a subset) are read by
  one loader that refuses what could silently change meaning: duplicate keys (a repeated `risk`
  would override the first), merge keys (`<<`, which override silently), non-string keys, and
  values that are not plain JSON (dates, binary, sets, NaN). It also bounds size and expansion,
  so a document cannot exhaust memory through aliases.
- **Attributed writers.** Components append events through an `EventWriter` bound to their
  principal. They supply an `EventDraft`, which has no actor; the writer stamps it. Code that holds
  a writer cannot attribute an event to anyone else.
- **Typed metadata.** `EventSpec` is generic over its metadata model and offers `parse_meta`.

## Contract

- Not a tool. No new data leaves the machine.
- Loader errors name the source and line, never content: manifests come from third parties.

## Design

| Module | Responsibility |
|--------|----------------|
| `orvane.common.documents` | `load_document(text, source=)`, `read_document(path)`, `DocumentError` |
| `orvane.kernel.events` (changed) | `EventDraft` (no actor) and `NewEvent` share one field definition |
| `orvane.kernel.writer` | `EventSink` Protocol (the async append of `EventBus`), `EventWriter` |
| `orvane.kernel.registry` (changed) | `EventSpec[P_co, M_co]` with `parse_meta` |

Key decisions (ADR 0005):

- **The trust boundary for attribution is the process.** Python cannot stop code in the same
  process from building any `NewEvent`, so in-process code is trusted by definition. Untrusted
  principals (skills, channels, external agents) run out of process (U8) and reach the daemon only
  over its IPC API (U21), which hands each authenticated principal an `EventWriter`. Only the
  daemon's composition root holds the Ledger, the bus and the registry.
- Event specs are registered only at that composition root, from Orvane's own reviewed modules,
  never by skills. This is what makes the metadata guard's residual gaps (permissive patterns,
  numbers carrying identifiers) a review concern rather than an attack surface.
- YAML is parsed with PyYAML's safe loader, subclassed; never `yaml.load` with an unsafe loader.

## Threat questions (sdlc 6.2)

1. **Untrusted input:** third-party manifests. The loader constructs only plain JSON values,
   refuses ambiguity, and caps size, nesting and alias expansion.
2. **New sinks:** none.
3. **Worst hijacked action:** a manifest declaring `risk: 0` after `risk: 3`; refused.
4. **Data leaving the machine:** none.
5. **Undo / forgetting:** unchanged.

## Proof

- Loader: accepts JSON and plain YAML, including anchors and aliases; refuses duplicate keys at
  any depth, merge keys, non-string keys, dates, binary, sets, ordered maps, NaN and infinity,
  multiple documents, malformed syntax, oversized text, deep nesting and alias bombs; errors carry
  no content and are not chained.
- Writer: stamps its actor; a draft has no actor field; invalid actors are refused when the
  writer is created; the appended event reaches the sink exactly once.
- `parse_meta` returns the typed model and refuses malformed metadata without quoting it.
