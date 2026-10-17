# The egress gate: one network chokepoint (Phase 4, increment 4.1)

**Phase:** P4 Web · **Upgrades:** U14 · **Blueprint:** 13, U14

## Why

Phase 4 starts sending requests to the internet: web fetch, search, and later a cloud model.
Every one of them must be checked the same way, in one place:
- where a request goes;
- what class of data it carries;
- where a redirect sends it next.

The blueprint names this place the egress gate. Today four call sites build their own HTTP
clients (the Ollama client, model downloads, and the CLI's daemon and doctor calls), and each
guards itself differently.

## Behaviour

Every HTTP request leaves through `orvane.glassbox.egress_gate`. A caller names a **purpose**,
never a free destination. Each purpose has a fixed route, in code and not in configuration, so
nothing can loosen it:

| Purpose | Reach | Schemes | Most sensitive data it may carry |
|---|---|---|---|
| `local_model` | loopback | http | Sensitive (it stays on this computer) |
| `daemon_api` | loopback | http | Sensitive |
| `model_download` | internet | https | Public |

Later increments add `web_fetch`, `web_search` (4.3, 4.4) and `cloud_model` (4.7).

**Every request is checked, and every redirect hop again, before any byte is sent:**
- **The scheme** must be one the route allows.
- **Loopback routes** take only a loopback IP literal (`127.0.0.1`, `::1`), never a name, so
  DNS is never involved.
- **Internet routes** never reach this computer or a private network.
  - An IP literal must be a global address. That excludes loopback, private, link-local
    (including cloud metadata at `169.254.169.254`), multicast, reserved, unspecified, and
    IPv4-mapped forms of these.
  - A host name is resolved, and every address it resolves to must be global.
  - After connecting, the peer address is checked again, which defends against DNS rebinding
    between the check and the connection.
- **What leaves.** For an internet route, the URL (decoded) and the body are classified:
  - a secret shape (Secrets Shield) is Secret;
  - an email address or an international phone number is Personal;
  - anything else is Public.

  The request's class is the higher of what the caller declared and what was found, and it
  must not exceed the route's limit. A body that cannot be read before sending (a stream) is
  refused on internet routes.
- **No proxies from the environment.** A `HTTPS_PROXY` variable would silently route around
  the gate. Clients never read proxy settings.

A refusal raises `EgressDeniedError` with a `reason`:
- `scheme`;
- `hostname_not_allowed`;
- `not_loopback`;
- `not_public_address`;
- `unresolved`;
- `data_class`;
- `peer_not_public`;
- `body_unreadable`.

The message names the reason only, never the URL or the body. Refusals are logged by purpose
and reason; a host is never logged.

**One way to make a client:** `egress_gate.client(purpose, ...)` (sync) and
`egress_gate.async_client(purpose, ...)`. A transport can be injected for tests and is gated all
the same. The Ollama client takes its network transport from `egress_gate.async_network(...)`.

## Proof

- `tests/unit/glassbox/test_egress_gate.py`:
  - each route's allowed and refused destinations;
  - every non-public address class, IPv4-mapped forms, and names resolving to private
    addresses;
  - a redirect hop to loopback refused;
  - a peer address checked after connecting;
  - secrets and personal data in URLs and bodies refused;
  - proxies ignored;
  - refusals never quoting the URL.
- `tests/safety/test_egress_safety.py`: an AST scan. No module except `egress_gate.py` builds an
  HTTP client or transport, or calls `httpx` request functions, `urllib.request`,
  `http.client`, `socket.create_connection` or `asyncio.open_connection`. The only allowed
  subclass of an httpx client is the Ollama client, which gets its network from the gate.
- Existing tests for the Ollama client, downloads and the CLI pass through the gate.

## Threat check (sdlc 6.2)

1. **Untrusted input:** the URLs of internet requests, which later come from web pages. Each one
   is checked, every redirect hop included.
2. **New sink:** none. This narrows the existing ones.
3. **Worst case from a hijacked model:** today it cannot choose a URL. From 4.3 it can, and the
   gate is what stops it reaching this computer, the local network, or cloud metadata, or
   carrying personal data out.
4. **Data class:** refusals and logs carry purpose and reason, never hosts, URLs or bodies.
5. **Undo:** none needed; the gate only refuses.

## Limits

- **Recording egress in the Ledger** (for the Privacy Dashboard) starts in 4.3, with the
  daemon's first internet caller.
- **The classifier is pattern-based.** It catches known secret shapes and obvious personal
  identifiers, not every personal fact. The declared class remains the caller's duty, and
  internet routes accept only Public.
