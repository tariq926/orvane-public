# Web search, cache, connectivity and offline answers (Phase 4, increment 4.4)

**Phase:** P4 Web · **Upgrades:** U7, U14, U21 · **Exit:** "today's news answered with sources";
"offline mode answers and says it may be outdated"

## Behaviour

**Search runs through a local SearXNG.** `scripts/setup_searxng.sh` sets it up:
- rootless podman, a pinned image, a Quadlet user service;
- published on `127.0.0.1:8888` only;
- JSON output on, rate limiter off, since it is local and single-user.

`config/search.yaml` names its address, which must be loopback. Without that file, search is
off.

**The egress gate gains `web_search`:** a loopback route (http) that **forwards** to the
internet. Its requests are therefore classified like internet requests, and may carry Public
data only. A query with an email address, phone number or secret in it never leaves.

**The planner gets `web_search(query, question, category, then)`:**
- `category` is `general` or `news`;
- `then` is `show`, `note` or `use`, as for `web_read`;
- `query` is a `url` sink (it leaves the device) and `question` a `text` sink.

The daemon:
1. Searches SearXNG through the gate and keeps at most 6 results. Titles, snippets and
   addresses are web text, so untrusted.
2. Numbers the results (`[1] title — snippet (host, date)`) and wraps them as
   `UntrustedText(source="web")`.
3. Has the quarantine tier answer the question from them. The output is
   `SearchReading(answered, answer ≤ 800 characters, sources: result numbers)`.
4. Keeps the answer as a handle whose origin is the hosts of the cited results. It says
   "From bbc.com and reuters.com: …", or "None of the results say." The planner never sees
   results or answer.

**Cache.** Search results are cached in memory for the daemon's lifetime: 15 minutes for
`news`, 6 hours otherwise. A fresh entry is used without searching. The cache is never written
to disk, so it cannot outlive a forget.

**Offline.** "The web is unreachable" means SearXNG cannot be reached, or it returned no
results while engines reported failures.
- **With a cached result** (stale or not), Orvane answers from it, adding "(saved at 14:05;
  may be outdated.)".
- **Without one,** the reasoner answers from its own knowledge, with no tools, and Orvane
  itself appends "(I'm offline, so this may be outdated.)". The warning never depends on the
  model.

**Self-audit:** `local_services_exposed` warns when the model runtime or the search service
listens beyond loopback. Both are third-party services Orvane talks to, so Orvane warns rather
than refusing to start.

## Proof

- `tests/unit/online/test_search.py`:
  - result parsing and bounds;
  - numbering;
  - the cache, with fresh, stale and per-category entries;
  - telling offline from other failures.
- `tests/unit/glassbox/test_egress_gate.py`: `web_search` is loopback-only and refuses
  personal data in the query.
- `tests/integration/test_daemon_web_search.py`:
  - an answer with its sources;
  - the planner never sees results or answer;
  - cached answers and stale answers marked outdated;
  - offline with no cache answered from knowledge with Orvane's warning;
  - a query carrying personal data refused.
- `tests/unit/glassbox/test_self_audit.py`: services listening beyond loopback are a warning.

## Threat check (sdlc 6.2)

1. **Untrusted input:** result titles, snippets and URLs. They reach only the quarantine tier;
   hosts are shown as sources and never planned with.
2. **New sink:** the search query leaves the device through SearXNG. The `forwards` route
   classifies it, and a query built from a handle would need confirmation, which operations
   refuse.
3. **Worst case from a hijacked page or result:** a misleading answer attributed to the sites
   that said it.
4. **Data class:** queries and results stay in memory. The Ledger records the request (purpose
   and decision, host encrypted) and the quarantine call.
5. **Undo:** nothing to undo.

## Limits

- **The cache does not survive a restart.**
- **Offline knowledge answers are only as current as the model,** which is why Orvane says so.
