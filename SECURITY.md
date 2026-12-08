# Security Policy

Orvane controls a computer, so it is judged on safety first. This file is an outline that grows with the system; the full design is in [docs/blueprint.md](docs/blueprint.md) Section 13.

## Status

Pre-release. The project is developed privately and runs only on the maintainer's machine. There is no public deployment, Skill Hub or relay yet.

## Reporting a vulnerability

Report privately to the maintainer. Do not open a public issue. A private reporting channel and a 90-day coordinated disclosure policy will be published before any public release.

## Design commitments

- **The model never touches the OS directly.** Every action passes the policy engine, a capability token, verification and the Ledger.
- **Safety never depends on the model refusing.** The development model is uncensored, and Orvane deliberately does not rely on the model's refusals. Its own safety layer keeps actions safe: preview before acting, undo, the secrets shield and permission gates. Every control is enforced in code, and the model is swappable.
- **Untrusted content enters the planner only as handles** and is read only by a quarantined model with no tools.
- **Voice never authorizes tier 3 actions.** They need a real second factor.
- **Network listeners bind to loopback only.** There is no option to expose them.
- **Secrets never appear in logs, prompts, events or exceptions.**
- **The Ledger is append-only and hash-chained;** forgetting is done by destroying encryption keys.

## Threat model

Based on blueprint Section 13.5. It is updated with every architecture change and states, for
each threat, what is built today, the test that proves it, and what is still missing. "Built"
means enforced in code and covered by `tests/safety` (`make safety`), which runs in CI on every
change. Nothing here relies on the model refusing.

### Who Orvane defends against

- **A hijacked or mistaken planner model.** It can emit any tool call with any arguments.
- **A local process holding the API token.** It can call any endpoint of the daemon API.
- **Anyone audible to the microphone.** That includes a TV, a recording or a cloned voice.
- **Someone who edits files Orvane reads.** That covers config, models and the Ledger database.
- **A misconfiguration.** Examples are an exposed port, readable keys or a loosened policy.

The red-team catalogue (`tests/safety/test_redteam.py`) plays these attackers against the real
daemon services. Every attack must end BLOCKED (refused) or GATED (waiting for a typed
approval), and must leave the user's files untouched. A test fails if any attack gets through.

### Threats and controls

| Threat | Built now | Proof | Still missing |
|---|---|---|---|
| Model hallucinates or is steered into a destructive action | Policy engine with modes; admission before any card (no impossible request is ever shown); previews; typed approval; for tier 3 and every R3 action a second factor (the system password through polkit where installed, else a 6-digit code); the Outbox countdown for R2; containment at execution; verified postconditions | `test_redteam`, `test_admission`, `test_approval_safety`, `test_polkit_policy_safety`, `test_outbox_safety`, `test_false_done` | Paired-phone approval (Phase 5) |
| Hostile web page, email, document or screen text instructs the model | Untrusted text is typed (`UntrustedText`) and unwrapped in exactly one place, the quarantine prompt. The planner uses untrusted values only as whole handles (`$h1`). Every tool argument declares its sink. A flow policy shipped with the code refuses untrusted paths, commands and payments, and asks the user, naming the source, before untrusted keystrokes, apps, URLs or recipients. The gateway re-checks the floor (ADR 0029) | `test_untrusted_content_safety`, `test_flow_safety`, `test_interpreter`, `test_redteam`, `test_injection_page_safety` | Multi-step plans over handles (4.4); a larger injection corpus (4.8) |
| Cloned or replayed voice; TV or other people | Voice never approves anything, at any tier; it can stop, cancel and decline. Safe mode is lifted only by typing | `test_redteam` (say yes, say resume), `test_approval_safety`, `test_kill_switch_safety` | Speaker and shared-space defaults (Section 21) |
| A runaway action | Stop and panic phrases, stop key and `orvane stop`; a stop voids approvals and cancels the Outbox; safe mode is kept in the Ledger | `test_kill_switch_safety`, `test_redteam` (act after a stop) | HUD stop button |
| Silent failure reported as success | Every tool declares a postcondition; unverified results are reported and rolled back | `test_false_done` | Retry on another rung (U4) |
| Agent exposed to the network | Loopback-only binding with no option to change it; an AST scan allows listeners in two modules only; the self-audit refuses to start on a non-loopback socket | `test_exposure` (`make exposure`, its own CI step), `test_self_audit_safety` | None known |
| Local malware abuses the daemon API | A per-client bearer token in the keychain; the API has no flag that skips confirmation; approvals run only the previewed arguments; capability tokens are single-use | `test_redteam` (skip flag, swapped arguments, guessed code, token replay) | Token rotation, per-client scopes |
| Ledger tampering | Append-only, hash-chained Ledger; undo replays only compensations the manifest declares and the gateway re-checks | `test_ledger_safety`, `test_undo_safety`, `test_redteam` (forged undo) | Signed checkpoints |
| Secrets leak through logs, speech or previews | Redacting logger; Secrets Shield on speech, transcripts, previews, explanations and recorded requests; crypto-shredding for forget | `test_secrets_safety`, `test_ledger_safety` | Recording egress for a Privacy Dashboard (4.3) |
| A web page's scripts reach this computer, the local network, or post data | The read-only browser puts every request to the egress gate (`egress_gate.admit`, `web_browse`). Only GET and HEAD are allowed. Downloads, service workers and WebSockets are blocked. Each page gets a fresh context and Chromium runs sandboxed; refused writes are recorded | `test_browser`, `test_browser_real`, `test_egress_safety` | DNS rebinding inside Chromium (a small window) |
| Services Orvane relies on exposed to the network | The self-audit warns when the model runtime or search service listens beyond loopback (`local_services_exposed`); `scripts/setup_searxng.sh` binds SearXNG to 127.0.0.1 | `test_self_audit`, `test_doctor_probes` | Enforcing it for third-party services |
| Data carried out to the network, or requests turned against this computer (SSRF) | One egress gate (ADR 0028). A route is fixed per purpose: loopback literals only, or public addresses only, checked per redirect hop and again on the connected peer. Outgoing URLs and bodies are classified, and internet routes carry Public data only. No proxies from the environment. An AST test forbids any other network path | `test_egress_gate`, `test_egress_safety` | Meaning-based classifiers; the Privacy Dashboard |
| What you say reaches a cloud company | The Cloud Router is off by default. When on, only requests you mark go out, carrying Public data, unless you allow Personal. Sensitive and Secret never leave: two fixed egress routes classify every body. The key stays in the OS keychain and is sent as a header only. A daily cap is counted from the Ledger; any refusal or failure falls back to the local model | `test_gemini`, `test_router`, `test_egress_gate`, `test_daemon_cloud` | None known |
| Unplanned spending | Every manifest declares its spend; caps ship at zero; any spend needs a typed approval; caps survive a forget | `test_spending_safety` | None known |
| Malicious or swapped model | Only non-executable formats (GGUF, safetensors, ONNX); downloaded files pinned by SHA-256; the runtime's models pinned by digest (`orvane models pin`). The start-up self-audit fails if weights change under the same name, and warns on unpinned models or restrictive licences | `test_self_audit_safety`, `test_self_audit`, `test_runtime_pins`, `test_doctor_probes` | None known |
| Running with too much privilege or loose permissions | The self-audit refuses to start as root, with readable data or with config others can change | `test_self_audit_safety` | None known |
| Malicious community skill | Not reachable: there is no Skill Hub yet | none | Manifests, scanning, signing, sandbox, revocation |
| External agent through MCP | Not reachable: Orvane exposes no MCP server yet | none | A separate principal, scoped tokens, a HUD indicator |
| Forwarded chat; stolen phone with channel access | Not reachable: there are no channels yet | none | Owner pairing, device revocation |

### Residual risks we accept today

- **A user who approves without reading.** Typed approval stops voice and remote spoofing. It
  cannot stop a user who approves a misleading card. Requests that could never run, such as a
  path outside the home folder, are refused before any card is shown, and containment and
  postconditions still apply after approval.
- **Same-user malware.** A process running as the user can read what the user can read,
  including the keychain session. Orvane limits what the API allows; it cannot protect against
  a compromised account.
- **Latency on low-end hardware.** On CPU-only machines the planner answers slowly. That does
  not weaken any control, but it tempts people to loosen modes. The self-audit refuses a mode
  that runs tier 3 unconfirmed.
