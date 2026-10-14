# U19b: Follow-ups: strict documents, attributed writers, typed metadata

**Phase:** P1 · **Upgrades touched:** U1, U8 (groundwork), U19, U21 (groundwork)

## Behavior

Closes the follow-ups recorded in `docs/specs/u19-data-model.md`:

- **Strict documents.** Configuration and manifests (YAML or JSON) are read by one loader whose
  result is plain JSON and which refuses what could silently change meaning: duplicate keys (a
  repeated `risk` would override the first), non-text keys, explicit tags, and plain values that
  some YAML version reads as something other than text (`yes`, `y`, `on`, `0755`, `1:30`,
  `2026-10-14`, `<<`, `.nan`), which must be quoted. Plain values are typed as in JSON; integers
  must fit in 64 bits, numbers must be finite, and escaped surrogate pairs join into one
  character as in JSON while lone surrogates are refused. JSON is otherwise accepted with its
  JSON meaning, except for what YAML reads differently or forbids, which is refused rather than
  reinterpreted: tabs outside strings (indentation), raw U+0085, U+2028 and U+2029 (line
  breaks), and raw DEL, C1 controls, U+FFFE and U+FFFF (not allowed in YAML; escape them). Size,
  nesting, value count and alias expansion are bounded while parsing, so no document can exhaust
  memory, CPU or the stack.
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
- PyYAML only reads, parses and composes the node graph; Orvane types plain scalars and builds
  JSON values itself. PyYAML's constructors, which create dates, sets and tagged objects, are
  never used.

## Threat questions (sdlc 6.2)

1. **Untrusted input:** third-party manifests. The loader builds only plain JSON values, refuses
   ambiguity, and caps size, nesting, values and alias expansion while composing; files must be
   regular files and are read with a byte limit.
2. **New sinks:** none.
3. **Worst hijacked action:** a manifest declaring `risk: 0` after `risk: 3`; refused.
4. **Data leaving the machine:** none.
5. **Undo / forgetting:** unchanged.

## Proof

- Loader: accepts JSON with JSON meaning and plain YAML, including anchors and aliases; refuses
  duplicate keys at any depth, merge keys, non-text keys, every explicit tag, each YAML 1.1 and
  1.2 non-text plain form, out-of-range numbers, lone surrogates, YAML-only line breaks, several
  documents, malformed syntax, oversized text and files, FIFOs and directories, nesting past the
  limit (including inputs that crash PyYAML's recursive composer), too many values, alias bombs
  of values and of text, and values that contain themselves; errors carry no content and are not
  chained. A property test holds that any text either loads as JSON or is refused cleanly.
- Writer: stamps its actor; a draft has no actor field; invalid actors are refused when the
  writer is created; the appended event reaches the sink exactly once.
- `parse_meta` returns the typed model and refuses malformed metadata without quoting it.
