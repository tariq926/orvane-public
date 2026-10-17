# 0028: One egress gate, with routes fixed per purpose

**Status:** accepted
**Date:** 2026-10-17

## Context

U14 requires one network chokepoint that enforces data classes. Phase 4 brings the first
requests whose URLs can be influenced by untrusted content (web fetch, search). The classic
attacks on such fetchers are:
- **SSRF:** reaching loopback services such as Ollama or the daemon, the local network, or cloud
  metadata;
- **redirect pivots** to those addresses;
- **DNS rebinding;**
- **exfiltration** of personal data in query strings;
- **proxy variables** that reroute traffic around any check.

## Decision

- **Purposes, not destinations.** Callers name a purpose. The route (reach, schemes, highest
  data class) is a constant table in `orvane.glassbox.egress_gate`, not configuration, so
  nothing on disk can widen it. A new kind of egress is a code change with its own tests.
- **Checked at the transport, per request.** The gate wraps the real transport, so each
  redirect hop is a new, checked request. Callers cannot skip it by setting
  `follow_redirects`.
- **Addresses, not names.** Loopback routes accept only loopback IP literals. Internet routes
  resolve the name and require every address to be global. They check the connected peer's
  address again, which closes the rebinding window for anything the response could carry.
- **Classify what leaves.** Internet requests are classified from the decoded URL and body
  (the Secrets Shield for Secret; email and international phone patterns for Personal). The
  request's class is the higher of what the caller declared and what was found. Streamed
  bodies, which cannot be classified before sending, are refused on internet routes.
- **No environment proxies.** `trust_env=False` everywhere. A deliberate proxy would be a
  route of its own.
- **Enforced structurally.** An AST test forbids building HTTP clients, transports or raw
  connections anywhere but the gate.

## Consequences

- Model downloads no longer honour `HTTPS_PROXY`. Their integrity never depended on the path
  (files are pinned by SHA-256), but anyone who needs a proxy now needs a proxy route.
- A request is checked in microseconds. The DNS lookup for internet routes is one extra
  resolution, normally answered from the system cache.
- The post-connect peer check uses httpx's `network_stream` extension. Transports without it
  (test fakes) are checked by resolution only.
