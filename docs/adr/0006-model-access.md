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
  results) and always bound generation with `max_tokens`. Responses are parsed strictly from
  newline-delimited JSON with a per-line and per-response size cap; anything else is a protocol
  error.
- **Quarantine has its own entry point.** `extract` takes an output model, sends its JSON schema as
  the runtime's format constraint, carries no tools, and returns only a validated instance. `chat`
  refuses the quarantine tier. Typing makes the safe call the only one available.
- **Every completed call is recorded** as `model.call` by the tier's writer (`model:<tier>`, ADR
  0005) with the exact wire body as the request, so replay detects any change that could alter an
  answer, including a configuration change.
- **Errors never carry content.** Runtime error text is not propagated; messages name the tier and
  the kind of failure.

## Consequences

- Switching models is a configuration change, but it invalidates replays recorded with the old
  configuration, by design.
- The scheduler (Phase 2) can wrap the backend without changing callers.
- A cloud backend (Section 15.4) would be a separate, explicitly routed backend with its own ADR;
  this client cannot be pointed off the machine by configuration.
