# 0006: Models are reached through one typed, loopback-only, recorded client

**Status:** accepted
**Date:** 2026-10-14

## Context

The planner, router and quarantine reader all need local models (U3). Models are untrusted
producers of text: the development model does not refuse anything, and any model can be steered by
content it reads. Prompts hold the user's private data and must not leave the machine. The local
runtime (Ollama) is permissive: it accepts unknown message roles, generates until told to stop,
and httpx, our HTTP client, honours proxy environment variables by default.

## Decision

- **One client, addressed by tier.** Code asks for `router`, `reasoner`, `deep`, `quarantine` or
  `vision`; model names live only in `config/models.yaml` (docs/sdlc.md 3.2).
- **Loopback only, no detours.** The backend URL must be an `http` loopback IP literal (a hostname
  could resolve elsewhere). The HTTP client is built with `trust_env=False` and no redirects, so
  neither proxies nor redirects can carry prompts elsewhere.
- **Typed at the edge, both ways.** Requests are built from closed types (roles, tool calls, tool
  results), hold only valid Unicode and finite numbers, and always bound generation with
  `max_tokens`. The body is sent as canonical JSON. Responses must be uncompressed (decompression
  would multiply each read before any cap applies) and are parsed strictly from newline-delimited
  JSON, refusing duplicate keys and non-finite numbers, with per-line, per-response and tool-call
  caps, a linear-time line splitter and an overall call deadline. Answers may only call tools the
  request offered. Anything else is a protocol error.
- **Quarantine has its own entry point.** `extract` takes a `QuarantineOutput` model whose
  validator must be closed and bounded (enums, literals, bounded integers, finite floats,
  booleans, dates, capped strings and arrays, closed nested models; never open dictionaries,
  unconstrained values, recursion or validators that bypass type checks). The check walks the
  validator, not the JSON schema, because a JSON schema can claim bounds that validation does not
  enforce. It sends the JSON schema as the runtime's format constraint,
  carries no tools, and returns only an instance validated strictly with undeclared fields
  refused. Bounded strings are still attacker-influenced; they reach the planner as handles (U7).
- **Taint is declared, not inferred.** A call names the untrusted sources in its prompt
  (`untrusted:<source>`). `chat` refuses any (invariant 2), `extract` requires at least one, and
  the label is stamped on the recorded `model.call` event.
- **Every completed call is recorded** as `model.call` by the tier's writer (`model:<tier>`, ADR
  0005) with the exact wire body as the request, so replay detects any change that could alter an
  answer, including a configuration change.
- **Errors never carry content.** Runtime error text is not propagated; messages name the tier and
  the kind of failure. Errors are raised outside `except` blocks, so no chained exception (which
  could hold the request or a validation error quoting the answer) travels with them.

## Consequences

- Switching models is a configuration change, but it invalidates replays recorded with the old
  configuration, by design.
- The scheduler (Phase 2) can wrap the backend without changing callers.
- A cloud backend (Section 15.4) would be a separate, explicitly routed backend with its own ADR;
  this client cannot be pointed off the machine by configuration.
- **Open risk: port squatting.** Loopback rules out other machines, not other local processes. If
  Ollama is not running, any local process that binds its port receives every prompt, including
  Personal and Sensitive ones. The strict parser limits what such a process can do to Orvane, but
  not what it can read. Verifying the process that owns the socket (or moving to a Unix socket
  with checked ownership) is a follow-up for the daemon work (U21).
- A caller cancelled while a completed call is being recorded may leave a record of an answer it
  never received; replay treats it like any other call.
