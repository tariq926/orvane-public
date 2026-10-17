# Handles, taint and the flow policy (Phase 4, increment 4.2)

**Phase:** P4 Web · **Upgrades:** U7 · **Blueprint:** U7, 34.6 · **Invariant:** 2

## Why

From 4.3, Orvane reads web pages, and later email, files and the screen. Text from any of them
can carry instructions written by an attacker. Invariant 2 already keeps untrusted text out of
the planner's prompt (`UntrustedText`, `ModelClient.extract`). What is missing is the other
half:
- the planner must still be able to **use** what the quarantine model read (a summary, an
  extracted date);
- a value an attacker wrote must never become a file path, a command or a recipient without
  the user's say.

## Behaviour

**Handles.**
- A `HandleStore` (one per request) holds values that came from outside the trust boundary,
  each with its **sources**, such as `web`.
- The planner sees only the handle (`$h1`) and a label that Orvane wrote, such as "summary of a
  web page", never the value.
- Handles are numbered from `$h1` for each request, with at most 256. A handle that does not
  exist is `UnknownHandleError`.

**Every tool argument declares its sink.** A manifest's `arguments` maps each argument to one of:

| Sink | Meaning | Untrusted value |
|---|---|---|
| `text` | content Orvane writes (a note) | allowed |
| `setting` | a number or switch (volume) | allowed |
| `app` | which application to open | confirm |
| `keystrokes` | text typed into another application | confirm |
| `url` | an address to open or fetch | confirm |
| `recipient` | who receives something | confirm |
| `path` | a file or folder | **denied** |
| `shell` | a command or its arguments | **denied** |
| `payment` | anything that moves money | **denied** |

`display` and `speech`, where Orvane shows or says a value, are sinks too: allowed, with
secrets shielded.

**The flow policy** (`packages/orvane/glassbox/flow_policy.yaml`, blueprint 34.6) ships with the
code, not the user's configuration.
- **It gives each source a taint:** `trusted`, `untrusted`, or `untrusted_instruction` (an MCP
  client's request, treated at least as strictly as `untrusted`). It gives each sink its rule.
- **It must name every source and sink.**
- **Three sinks can never accept untrusted values,** whatever the file says: `path`, `shell`
  and `payment`. Loading a policy that allows them is an error.
- **Tier 2 and 3 are stricter.** An untrusted value that the policy allows into a tool of tier
  2 or higher still needs confirmation (blueprint U7.4).

**The interpreter** stands between the planner and the gateway. For each argument of a planner
tool call:
- **Exactly `$hN`** resolves to the handle's value, and its sources travel with it.
- **A handle inside other text, or inside a list or object,** is refused
  (`HandleInterpolationError`): a value is either trusted or one handle, never a mix.
- **Any other value** is the planner's own and is trusted. The planner has seen only trusted
  text and handle labels.

Then, for every untrusted argument:
- **A denied flow** raises `FlowDeniedError`. It names the tool, argument, sink and source,
  never the value.
- **A flow that needs confirmation** reaches the gateway with its **provenance**. The gateway
  then opens an approval card even where the tier would run unasked. The card says, in plain
  words, which argument came from where ("The text to type comes from a web page, not from
  you."), and its summary shows the value, shielded and sanitised as every preview is.

## Proof

- `tests/unit/glassbox/test_handles.py`: numbering, limits, unknown handles, labels never
  holding values.
- `tests/unit/glassbox/test_flow_policy.py`:
  - the shipped policy names every source and sink;
  - `path`, `shell` and `payment` cannot be loosened;
  - tier 2 and above turn allow into confirm;
  - an unknown taint is refused.
- `tests/unit/glassbox/test_interpreter.py`:
  - trusted literals pass;
  - handles resolve with their sources;
  - interpolation, nesting and unknown handles are refused;
  - a denied flow names no value;
  - a confirmed flow carries provenance.
- `tests/unit/action/test_manifest_arguments.py`: every tool declares a sink for exactly the
  arguments its schema has.
- `tests/safety/test_flow_safety.py`:
  - untrusted values into any `path` are denied;
  - into keystrokes or an app, they open a card naming the source, and nothing runs until it
    is granted;
  - an invented handle from a hijacked model is refused through the real daemon planner.

## Threat check (sdlc 6.2)

1. **Untrusted input:** handle values (from 4.3 on). They reach a tool argument only through
   the interpreter.
2. **New sink:** none. Every existing argument is now classified.
3. **Worst case from a hijacked model:**
   - it can name handles it was shown, and only in whole arguments;
   - a handle into a path, command or payment is refused;
   - a handle into keystrokes, an app, a URL or a recipient needs the user, who is shown
     where the value came from.
4. **Data class:** provenance names sources and arguments, never values. Errors never quote
   values.
5. **Undo:** unchanged.

## Limits

- **No untrusted source exists yet.** The first, `web.fetch`, and quarantine reads that turn
  handles into new handles come in 4.3, as does showing or speaking a handle's value.
- **Nested arguments** (lists, objects) cannot carry handles. No tool takes them yet.
