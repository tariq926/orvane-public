# The Cloud Router: Gemini with your own free key, off by default (Phase 4, increment 4.7)

**Phase:** P4 Web · **Catalog:** 90 · **Upgrades:** U14

## Why

A laptop CPU model is slow. A cloud model is fast and capable, but what is sent to it leaves
the computer. The Cloud Router lets the user opt in, with their own key, for only the data
classes they choose, within a hard daily cap. Gemini's free tier needs no payment: a key from
aistudio.google.com is enough.

**What Orvane will not do:** drive the gemini.google.com website with the user's Google login.
Google's terms forbid automated use of its consumer apps, so the account could be suspended.
It would also put a whole Google session (mail, files) inside Orvane, and it would break
whenever the page changes.

## Behaviour

**`config/cloud.yaml`, off by default:**

```yaml
enabled: false
provider: gemini
model: gemini-3.5-flash
allow_personal: false     # true: planning may use the cloud; what you say is Personal
daily_request_cap: 200    # stays inside the free tier's limits
price_per_million_input_minor: 0
price_per_million_output_minor: 0
```

**The key** is set with `orvane cloud key` (typed, hidden) and kept in the OS keychain only.
It is sent as the `x-goog-api-key` header, never in a URL, a log, an event or an error.

**Routing.** When enabled, and a key is set, and today's requests are under the cap:
- **On request:** the user asks for the cloud explicitly, by starting with "ask gemini" or
  "ask the cloud", or with `orvane chat --cloud` or the API's `"cloud": true`. The planner's
  reasoner calls for that request go to Gemini, through the `cloud_public` route.
- **Automatically:** with `allow_personal: true`, every planner call goes to Gemini through
  `cloud_personal`.
- **Never:** quarantine reads (untrusted content stays local), and anything Sensitive or
  Secret.
- **Otherwise,** and on any cloud failure or cap, the local model answers. A failed cloud call
  falls back once, locally, and says so in the log.

**The egress gate** has two fixed routes to `https://generativelanguage.googleapis.com`:
`cloud_public` (Public only) and `cloud_personal` (up to Personal). Each request's body is
classified, so a secret shape never leaves, and on `cloud_public` neither does an email or
phone number.

**Translation** (`GeminiBackend`):
- system messages become `systemInstruction`;
- user and assistant turns become `contents`, with tool calls as `functionCall` parts and tool
  results as `functionResponse` parts;
- tools become `functionDeclarations`, with JSON-schema keys Gemini does not accept removed;
- `temperature` and `maxOutputTokens` are passed on;
- a blocked or empty answer is a model error, which triggers the local fallback.

Tool calls from Gemini go through the same interpreter and gateway as local ones: the safety
layer is in code, not in the model.

**Meter.** Each cloud call appends `cloud.call`, with plaintext metadata: provider, model,
route, input and output tokens, and cost in minor units (0 on the free tier). The day's count
is rebuilt from the Ledger at start, so a forget never resets the cap. The model call itself is
recorded as usual, under the cloud model's name.

## Proof

- `tests/unit/cloud_router/test_gemini.py`: translation both ways (text, tools, tool calls and
  results, schema cleaning, stop reasons, blocked answers, usage); the key only in a header.
- `tests/unit/cloud_router/test_router.py`:
  - off by default;
  - no key or cap reached means local;
  - explicit requests use `cloud_public`, and `allow_personal` uses `cloud_personal`;
  - the meter is rebuilt from the Ledger.
- `tests/unit/glassbox/test_egress_gate.py`: the cloud routes refuse secrets, and
  `cloud_public` refuses personal data.
- `tests/integration/test_daemon_cloud.py`: "ask gemini …" answered by the cloud backend; with
  the cloud off, the same words are answered locally; a cloud failure falls back.

## Threat check (sdlc 6.2)

1. **Untrusted input:** Gemini's answers. They are treated like a local model's: tool calls go
   through the interpreter and gateway, and the quarantine stays local.
2. **New sink:** Google. It is off by default, Public only unless Personal is allowed, never
   Sensitive or Secret, and every request is classified and recorded.
3. **Worst case:** with Personal allowed, what the user says to Orvane reaches Google, which on
   the free tier may use it to improve its products. That is the user's explicit choice,
   stated in the config file and by `orvane cloud status`.
4. **Data class:** the key is Secret and stays in the keychain. Requests are Public or Personal
   by route.
5. **Undo:** set `enabled: false`; delete the key with `orvane cloud key --delete`.
