# The read-only browser (Phase 4, increment 4.5)

**Phase:** P4 Web · **Upgrades:** U7, U14

## Why

Some pages are empty without JavaScript: the HTML is a shell, and scripts fill it in. `web_read`
found nothing on them. A headless browser can render such a page, but a browser makes its own
network requests (scripts, data calls, redirects) that never pass through Orvane's HTTP client.
It must be held to the same egress rules, and must never act on a page.

## Behaviour

**A fallback, never the first try.** `fetch_page` reports `needs_script` when a page's visible
text is under 200 characters and its HTML has scripts. The reader then renders the page in the
browser and reads the rendered HTML through the same pipeline: visible text, focused passages,
`UntrustedText`, quarantine.

**Every request the browser makes meets the egress gate first.** That covers the page itself,
every redirect, script, stylesheet and data request. The new `web_browse` purpose has the same
route as `web_fetch`: HTTPS, global addresses only (literals and resolved names), and Public
data only. Each request is checked by `egress_gate.admit`, the same checks the HTTP transports
use, and recorded as an `egress.request` event. A refused request is aborted.
- `data:` and `blob:` URLs make no network request and are allowed.

**Read-only.**
- **Only `GET` and `HEAD` are allowed,** so no form submission or script can POST anywhere.
- **Downloads, service workers and WebSockets are blocked.** Service workers would bypass
  request interception.
- **Images, fonts and media are not loaded,** for speed.
- **Each page gets a fresh browser context,** discarded afterwards, so nothing persists.
- **Chromium runs with its sandbox on,** with WebRTC limited and DNS prefetching off. Rendering
  waits for the network to go quiet, at most 20 seconds.

**Only if installed.** Playwright and its Chromium are the optional `browser` extra
(`pip install -e '.[browser]' && python -m playwright install chromium`). Without them,
`needs_script` pages say "That page needs a browser to read."

## Proof

- `tests/unit/online/test_browser.py`, with fake routes and no browser:
  - `POST` aborted;
  - loopback, private and metadata addresses aborted;
  - `http://` aborted;
  - images skipped;
  - `data:` allowed;
  - every decision recorded.
- `tests/unit/online/test_fetch.py`: a script shell is `needs_script`; a short plain page is not.
- `tests/integration/test_browser_real.py`, only where Chromium is installed:
  - a script-built page is read;
  - a page's `fetch()` to `127.0.0.1:11434` is aborted;
  - a form submit never leaves.
- `tests/safety/test_egress_safety.py`: Playwright may be imported only by `online/browser.py`,
  whose every request goes through `egress_gate.admit`.

## Threat check (sdlc 6.2)

1. **Untrusted input:** the page and every script on it. They run inside Chromium's sandbox; the
   rendered HTML reaches only the quarantine tier.
2. **New sink:** the browser's network. Every request passes the gate, and only `GET`/`HEAD`
   are allowed.
3. **Worst case from a hostile page:** it can make `GET` requests to public addresses (which the
   Ledger records) and mislead the answer. It cannot reach this computer, the local network,
   cloud metadata or a form, and it cannot persist anything.
4. **Data class:** URLs leaving are classified. Nothing typed by the user enters the page.
5. **Undo:** nothing to undo.

## Limits

- **DNS rebinding.** Chromium resolves names itself after the gate checked them, so a
  rebinding attack has a small window. The httpx path closes it by checking the connected peer;
  the browser cannot, which is why the browser is a fallback and its requests are `GET` only.
- **No interaction.** No clicking, scrolling or logging in, by design.
