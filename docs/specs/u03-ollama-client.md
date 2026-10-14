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
  schema as a hard constraint and returns a validated instance of that model, or fails. It cannot
  carry tools, and its result is never free text.
- Every completed call is recorded as a `model.call` event by the tier's own `EventWriter`
  (`model:<tier>`), with the data class the caller declares. A replay backend serves recorded
  responses for the same requests, so a session can be re-run without a model.
- Tier settings (model, temperature, context size) and the backend come from `config/models.yaml`,
  loaded with the strict document loader. The backend URL must be a loopback IP literal.

## Contract

- Not a tool: the client performs no action, it only produces text or typed values for the
  planner, which still goes through policy (invariant 1).
- **Data leaving the machine:** none. The client connects only to a loopback address, ignores
  proxy environment variables and follows no redirects.
- **Errors** (`orvane.cognition.errors`): the model runtime is unreachable, too slow, does not
  have the tier's model, answers outside the protocol, the tier is disabled, or quarantine output
  does not match its model. Messages name the tier and the failure, never prompt or response text.
- Generation is always bounded: every request states `max_tokens`, and responses and stream lines
  are capped in size.

## Design

| Module | Responsibility |
|--------|----------------|
| `orvane.common.clock` (changed) | `MonotonicClock` Protocol and `SystemMonotonicClock` |
| `orvane.cognition.tiers` | `Tier`, `TierSettings`, `OllamaSettings`, `ModelsConfig`, `load_models_config` |
| `orvane.cognition.messages` | `Role`, `ChatMessage`, `ToolSpec`, `ToolCall`, `ChatRequest`, `ExtractionRequest`, `ModelResponse`, `StopReason` |
| `orvane.cognition.errors` | `ModelError` hierarchy |
| `orvane.cognition.backend` | `ModelBackend` Protocol, `ChatBody` wire request, `StreamChunk`, `ReplayBackend` |
| `orvane.cognition.ollama` | `OllamaBackend`: NDJSON streaming over httpx with bounded lines |
| `orvane.cognition.client` | `ModelClient`: tier routing, quarantine rules, timing, recording |

Key decisions (ADR 0006):

- The recorded request is the exact wire body (model, messages, tools, schema, options), so replay
  diverges when anything that shapes the answer changes, including configuration.
- Messages are typed before they reach the runtime: Ollama accepts unknown roles and then
  generates until a timeout.
- The client holds one writer per enabled tier and checks at construction that each writer is
  bound to `model:<tier>`, so miswiring fails at startup.
- A stream the caller abandons is not recorded: no response reached the planner.

## Threat questions (sdlc 6.2)

1. **Untrusted input:** prompt content may carry untrusted text only through `extract` (TQ),
   whose output is schema-constrained and validated; `chat` callers must pass handles (U7). The
   runtime's own output is untrusted too: it is parsed strictly, size-capped and never executed.
2. **New sinks:** HTTP to the loopback model runtime.
3. **Worst hijacked action:** a manipulated model answer. The client returns data only; acting on
   it requires the planner, policy and capability token path.
4. **Data leaving the machine:** none (loopback literal, no proxies, no redirects).
5. **Undo / forgetting:** `model.call` events are encrypted under the session subject and shred
   with it; their retention follows the declared data class.

## Proof

- Config: the shipped `config/models.yaml` loads; missing tiers, unknown keys, non-loopback or
  hostname URLs, other schemes, bad durations and out-of-range settings are refused without
  quoting values.
- Messages: roles are closed; tool calls only on assistant messages; tool results need a tool
  name; requests need at least one message and a positive `max_tokens`.
- Backend: the wire body matches what the live runtime accepted (probed against Ollama 0.30.7);
  streamed deltas, tool calls and stop reasons parse; connection failures, timeouts, missing
  models, other statuses, error lines, malformed or oversized lines, oversized responses and
  streams that end early map to the right errors without content.
- Client: deltas stream in order; timing uses the injected clock; quarantine refuses tools, and
  `chat` refuses the quarantine tier; extraction validates its output; disabled tiers fail
  cleanly; completed calls are recorded once under `model:<tier>` with the declared data class;
  abandoned streams are not; a replayed session reproduces responses and detects divergence.
