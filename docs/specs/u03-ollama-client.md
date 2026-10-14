# U3a: Model client by tier, streaming, timing

**Phase:** P1 · **Upgrades touched:** U3, U1 (recording and replay), U7 (quarantine groundwork)

## Behavior

Orvane reaches local models through one client, by tier, never by model name:

| Tier | Use | Call |
|------|-----|------|
| `router` (T1) | intent and routing | `chat` |
| `reasoner` (T2) | planning, tool use, conversation | `chat` |
| `deep` (T3) | long work | `chat` |
| `quarantine` (TQ) | reads untrusted content | `extract` only: typed output, no tools |
| `vision` (TV) | screen understanding | disabled until Phase 6 (`model: null`) |

- `chat(tier, request, context)` streams text deltas, then a completion carrying the full response
  (text, tool calls, stop reason) and its timing: time to first token and total time, from an
  injected monotonic clock.
- `extract(output_model, request, context)` runs the quarantine tier with the output model's JSON
  schema as a hard constraint and returns a validated instance of that model, or fails. The model
  must be a `QuarantineOutput` whose validator is closed and bounded, so the result is never
  open-ended text: only enums, literals, bounded integers, finite floats, booleans, dates, times,
  UUIDs, strings and arrays with a capped maximum length, and closed nested models. The check is
  on the validator (pydantic core schema), not the JSON schema, which can be customised to claim
  bounds that validation lacks. It cannot carry tools.
- Untrusted content has its own type, `UntrustedText(source, text)`, accepted only by
  `ExtractionRequest`: a `ChatRequest` cannot hold it (invariant 2). The taint stamped on the
  record (`untrusted:<source>` per part read) is inferred from the request, never declared by the
  caller. Extraction instructions are Orvane's own and go in the system message; each untrusted
  part is a separate user message.
- Every completed call is recorded as a `model.call` event by the tier's own `EventWriter`
  (`model:<tier>`), with the data class the caller declares. A replay backend serves recorded
  responses for the same requests, so a session can be re-run without a model.
- Tier settings (model, temperature, context size) and the backend come from `config/models.yaml`,
  loaded with the strict document loader. The backend URL must be a loopback IP literal, and
  `backend.trusted_users` names the accounts, besides the user running Orvane, that may own the
  runtime's listening socket.

## Contract

- Not a tool: the client performs no action, it only produces text or typed values for the
  planner, which still goes through policy (invariant 1).
- **Data leaving the machine:** none. The client connects only to a loopback address, ignores
  proxy environment variables and follows no redirects.
- **Errors** (`orvane.cognition.errors`): the model runtime is unreachable, too slow, does not
  have the tier's model, answers outside the protocol, the tier is disabled, or quarantine output
  does not match its model. Messages name the tier and the failure, never prompt or response text.
- Generation is always bounded: every request states `max_tokens`; responses, stream lines and
  tool calls are capped; every call has an overall deadline (15 minutes by default) on top of the
  per-chunk read timeout; and answers may only call tools the request offered.

## Design

| Module | Responsibility |
|--------|----------------|
| `orvane.common.clock` (changed) | `MonotonicClock` Protocol and `SystemMonotonicClock` |
| `orvane.cognition.tiers` | `Tier`, `TierSettings`, `OllamaSettings`, `ModelsConfig`, `load_models_config` |
| `orvane.cognition.messages` | `Role`, `ChatMessage`, `ToolSpec`, `ToolCall`, `ChatRequest`, `UntrustedText`, `ExtractionRequest`, `ModelResponse`, `StopReason` |
| `orvane.cognition.errors` | `ModelError` hierarchy |
| `orvane.cognition.backend` | `ModelBackend` and `RuntimeGuard` Protocols, `ChatBody` wire request, `StreamChunk`, `ReplayBackend` |
| `orvane.cognition.ollama` | `OllamaHttpClient` (guarded) and `OllamaBackend`: NDJSON streaming over httpx with bounded lines |
| `orvane.cognition.runtime_owner` | `RuntimeOwnerGuard`, `runtime_owner_guard`, `system_uid` |
| `orvane.common.listeners` | `listening_uids`: owners of listening sockets from the kernel tables |
| `orvane.cognition.outputs` | `QuarantineOutput` and the closed, bounded schema check |
| `orvane.cognition.client` | `ModelClient`: tier routing, taint and quarantine rules, timing, deadline, recording |

Key decisions (ADR 0006):

- The recorded request is the exact wire body (model, messages, tools, schema, options), so replay
  diverges when anything that shapes the answer changes, including configuration.
- Messages are typed before they reach the runtime: Ollama accepts unknown roles and then
  generates until a timeout.
- The client holds one writer per enabled tier and checks at construction that each writer is
  bound to `model:<tier>`, so miswiring fails at startup.
- A stream the caller abandons is not recorded: no response reached the planner. A caller
  cancelled while the record is being written may leave a record of an answer it never received.
- The runtime's output is untrusted (any local process can bind its port): compressed responses
  are refused, lines are split in linear time, and duplicate keys and non-finite numbers are
  malformed. Errors are raised outside `except` blocks so they carry no chained exception.

## Threat questions (sdlc 6.2)

1. **Untrusted input:** prompt content may carry untrusted text only through `extract` (TQ),
   whose output is closed, bounded, schema-constrained and validated; `chat` requests have no
   type for untrusted content, and its callers must pass handles (U7). The runtime's own output is untrusted
   too: it is parsed strictly, size-capped, time-bounded and never executed. Before every call,
   the owner of the runtime's port must be the user running Orvane or a trusted account, so
   another local user cannot squat on it to read prompts (ADR 0006).
2. **New sinks:** HTTP to the loopback model runtime. Reads of `/proc/net/tcp` and `tcp6`.
3. **Worst hijacked action:** a manipulated model answer. The client returns data only; acting on
   it requires the planner, policy and capability token path.
4. **Data leaving the machine:** none (loopback literal, no proxies, no redirects).
5. **Undo / forgetting:** `model.call` events are encrypted under the session subject and shred
   with it; their retention follows the declared data class.

## Proof

- Config: the shipped `config/models.yaml` loads; missing tiers, unknown keys, non-loopback or
  hostname URLs, IPv4-mapped and scoped IPv6, empty ports, stray `?` or `#`, whitespace and
  control characters, other schemes, bad durations and out-of-range settings are refused without
  quoting values or chaining exceptions.
- Messages: roles are closed; tool calls only on assistant messages; tool results need a tool
  name; requests need at least one message and a positive `max_tokens`; lone surrogates,
  non-finite numbers and JSON nested deeper than 32 levels are refused.
- Backend: the wire body matches what the live runtime accepted (probed against Ollama 0.30.7);
  streamed deltas, tool calls and stop reasons parse; connection failures, timeouts, missing
  models, other statuses, every other HTTP failure, compressed responses, error lines, malformed
  (duplicate keys, non-finite numbers, invalid UTF-8, nesting deep enough to exhaust the decoder)
  or oversized lines and streams that end
  early map to the right errors without content or context; each streamed byte is scanned for a
  newline exactly once, however the stream is chunked.
- Runtime owner: every request through the HTTP client is guarded and nothing is sent if the
  guard refuses; exact, wildcard, dual-stack, IPv4-mapped and mapped-wildcard listeners are
  attributed, other ports, addresses and non-listening sockets ignored; an IPv6-only wildcard
  beside an IPv4 listener cannot block calls; one untrusted IPv4 listener among trusted ones is
  refused; nothing listening is unavailable; missing, unreadable or malformed kernel tables fail
  closed; big-endian tables decode; the user running Orvane and configured accounts are trusted,
  root only if listed, unknown accounts and the overflow user fail at startup; refusals are
  logged; a real listening socket is attributed to its owner.
- Untrusted content: `UntrustedText` is not text, fits no message, request, tool or response
  field, never shows its content in `repr` or errors, and is unwrapped only in the client's
  quarantine prompt builder (structural test).
- Client: deltas stream in order; timing and the deadline use the injected clock; `chat` refuses
  the quarantine tier and records no taint; calls to tools not offered are refused; extraction
  needs a closed `QuarantineOutput`, records the taint of every source it reads, and validates its
  output; disabled tiers fail cleanly; the
  configuration is copied; completed calls are recorded once under `model:<tier>` with the
  declared data class; abandoned streams are not; a replayed session reproduces
  responses and detects divergence.
- Outputs: closed, bounded models are accepted; unbounded or over-cap strings and arrays,
  unbounded integers, non-finite floats, open dictionaries, unconstrained values, permissive
  nested models, recursion, validators that run before or instead of type checks, and JSON
  schemas that claim bounds validation lacks are refused at definition, or at use for models
  completed later.
