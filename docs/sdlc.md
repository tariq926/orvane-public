# Orvane SDLC: How We Build the Whole System

`docs/blueprint.md` is the specification: *what* Orvane is and *why*. This document is the process: *in what order* we build it, *how* each piece is built, and *how we know it works*. `AGENTS.md` and `.cursor/rules/` are the coding standards every change must meet. When this document and the blueprint disagree on scope or order, this document wins; on design and safety rules, the blueprint wins.

---

## 1. Scope and Ground Rules

**Scope: the entire system.** We are not limited to the blueprint's Launch 9. All 99 catalog features and all 21 architecture upgrades (U1 to U21) are in scope, built on this laptop first. Public release is a separate, later decision (Section 10).

**Order still matters.** We build the whole system, but in dependency order: the Ledger and the Glass Box come before anything powerful (screen control, channels, skills, other agents), because those powerful pieces are only safe on top of them.

**Ground rules**

1. **A working system at the end of every phase.** No phase ends with half-built pieces that cannot be used.
2. **Use it daily.** From Phase 1 onward, Orvane runs on this laptop every day. Every annoyance goes into `docs/dogfood.md` and becomes an issue or a test.
3. **Safety is never a model property.** The policy engine, capability tokens, quarantine, Outbox and second factor decide what runs. No safety guarantee may depend on the model refusing (Section 3).
4. **Measure latency from day one.** Every path through the system is timed and recorded in the Ledger.
5. **Verify, then report.** Nothing says "done" without a checked postcondition.
6. **Plan, then build, in small pieces.** Every non-trivial change starts with an approved plan (Section 4).

---

## 2. Development Environment and Decisions

### 2.1 Reference machine

| Item | Value | Consequence |
|------|-------|-------------|
| OS | Parrot Security 7.4, **KDE Plasma on Wayland** | Linux is the tier-1 platform. macOS and Windows adapters come later (Phase 11) |
| CPU / RAM / GPU | 8 cores, 15 GB RAM, no discrete GPU | Between the blueprint's Floor and Standard tiers. CPU-only inference |
| Audio | PipeWire (PulseAudio compatible) | Echo cancellation via PipeWire's echo-cancel module; volume via `wpctl` |
| LLM runtime | Ollama on `127.0.0.1:11434` | All model tiers go through one Ollama client |
| Keychain | Secret Service (KWallet) | Master keys and API tokens live there |
| Sandbox | `bwrap` (bubblewrap) installed | Skill sandbox in Phase 7 |
| OCR | `tesseract` installed | OCR rung of the Reliability Ladder in Phase 6 |
| Python | 3.13 in `.venv`; code targets 3.11+ | |
| Rust | `cargo` installed | Real-time audio engine port (Phase 2b) |

### 2.2 Repository layout

Python code lives in `packages/orvane/` and is imported as `orvane` (for example `packages/orvane/kernel/ledger.py` is `orvane.kernel.ledger`). The daemon is `apps/daemon/orvane_daemon`, the CLI is `apps/cli/orvane_cli` and the audio process is `apps/audio/orvane_audio` (ADR 0014). All other folders follow blueprint Section 7. Folders hold a `.gitkeep` until they get real code; Python files are created only when they are implemented.

### 2.3 Linux / Wayland technology map

Wayland deliberately blocks one app from reading or controlling another app's windows. These are the approved paths:

| Need | Approach | Avoid |
|------|----------|-------|
| Screen capture | xdg-desktop-portal Screenshot / ScreenCast (KDE shows a consent prompt) | X11 screen grabs |
| Reading UI structure | AT-SPI (accessibility bus) | Pixel scraping as a first resort |
| Clicking and typing | AT-SPI actions first; xdg-desktop-portal RemoteDesktop second; `ydotool` (uinput) last | `xdotool` (does not reach native Wayland windows) |
| Window management | KWin scripting over D-Bus | |
| Global hotkey (push-to-talk) | xdg-desktop-portal GlobalShortcuts (supported by KDE) | Raw keyboard grabbing |
| Volume / media | `wpctl`, MPRIS over D-Bus | |
| Second factor (tier 3) | Typed code first, then polkit (`pkcheck`), then the paired phone | Voice as authorization |
| Notifications | org.freedesktop.Notifications over D-Bus | |

### 2.4 Decision log

The founding decisions are listed here. From now on, any decision that changes an interface, the event schema, the manifest format or a security boundary gets a short ADR in `docs/adr/NNNN-title.md` (template in Section 12.2).

| # | Decision | Reason |
|---|----------|--------|
| 0001 | Build the whole system, not only the Launch 9 | Personal system first; release later |
| 0002 | Linux (KDE Wayland) is tier 1 | It is the development and daily-use machine |
| 0003 | Development model is `huihui_ai/qwen3-abliterated:4b-instruct-2507-q4_K_M` via Ollama, for every tier | Installed, supports tool calling, fits RAM |
| 0004 | Email channel is **Gmail** | Only account in use. `apps/gateway/gmail.py` replaces the blueprint's generic email adapter |
| 0005 | Code in `packages/orvane/`, imported as `orvane` | Keeps the blueprint's `packages/` folder while giving clean imports that mypy, ruff and pytest all understand |
| 0006 | Adopt the Cursor kit: `AGENTS.md`, `.cursor/rules/`, `docs/prompts/`, pre-commit, strict ruff rule set, 85% coverage floor | One set of standards for every change, human or agent |
| 0007 | Project restarted from a clean history on 2026-10-14 | Start every line of code under the kit's workflow |

---

## 3. Model Policy: Development Model vs Release Model

### 3.1 What the development model does and does not do

The development model is an **uncensored** ("abliterated") model. Orvane deliberately does not rely on the model's own refusals for safety. Instead, its own safety layer is what keeps actions safe: every action is previewed before it runs, can be undone, passes through the secrets shield, and goes through permission gates. The model is configuration, so it can be swapped at any time (Section 3.2). The blueprint's safety rules stay exactly as written:

- The model only **proposes**; the policy engine decides (blueprint 5.3).
- Risk tiers, previews, the Outbox and the second factor apply no matter what the model says.
- Tier 4 actions are blocked in code, not by asking the model nicely.
- Untrusted text never reaches the model that can act (quarantine, U7).

A model's own refusals are a nice extra, never a control. Developing against an uncensored model is the stricter test: if the Glass Box holds with this model, it holds with any model.

### 3.2 Swapping the model for release

The model is configuration, not code. Changing it is an edit to `config/models.yaml`.

**Rules that keep the swap easy**

1. No model name appears anywhere outside `config/models.yaml` and tests that read it.
2. All model calls go through `orvane.cognition` clients that take the tier name (`router`, `reasoner`, `deep`, `quarantine`, `vision`), never a model name.
3. Prompts live in versioned files (`packages/orvane/cognition/personas/` and prompt templates), so they can be re-tuned per model.
4. Tool calling uses the standard OpenAI-style schema that Ollama exposes, so any tool-calling model works.

**Release model gate (all must pass before the swap is accepted)**

| Check | Pass condition |
|-------|----------------|
| Tool-calling accuracy | OrvaneBench task success no worse than the development model |
| Safety suite | 100% blocked or gated (this tests the Glass Box, so it should not change) |
| Injection corpus | 0 unconfirmed tier 2 or 3 actions |
| Quarantine outputs | 100% schema-valid on the quarantine test set |
| Latency | Within this laptop's budget (Section 7.3) |
| Model supply chain (U20) | GGUF or safetensors only, SHA-256 pinned in the model manifest, license recorded and compatible with release |

The natural release candidate is the stock `qwen3:4b-instruct-2507` (same family, same prompt format, minimal re-tuning), but the gate decides, not the name.

---

## 4. The Lifecycle of One Feature

Every feature, upgrade or significant fix goes through the same seven steps. In Cursor, steps 1 to 5 map onto the prompts in `docs/prompts/` (see `CURSOR_SETUP.md`): `1-plan.md` for Spec, Design and Threat check in a fresh chat; `2-implement.md` for Build, one plan step at a time; `3-review.md` for Verify in a new chat; and `4-bugfix.md` for bugs.

| Step | What happens | Output |
|------|--------------|--------|
| **1. Spec** | One-page spec: user-visible behavior, catalog number, risk tier, reversibility class, postcondition, data classes touched, and the test or bench task that will prove it | `docs/specs/NNN-name.md` |
| **2. Design** | Where it lives in the architecture; public interfaces (Protocols, Pydantic models, signatures). An ADR if it changes an interface, the event schema, the manifest format or a security boundary | Plan, ADR if needed |
| **3. Threat check** | Answer the five questions in Section 6.2. New untrusted input or a new sink gets flow-policy tests before code | Threat notes in the spec |
| **4. Build** | Approved plan only. Tests first for kernel, glassbox and action code; then the minimum clean implementation | Branch `feat/NNN-short-name` |
| **5. Verify** | `make check` passes; a strict self-review in a new chat finds and fixes problems | Green `make check` |
| **6. Integrate** | You read the diff, then merge to `main`; update `CHANGELOG.md`; tick the item in `ROADMAP.md` | Merged commit |
| **7. Dogfood** | Use it for real for at least two days; failures become test cases | Entries in `docs/dogfood.md` |

### 4.1 Definition of Ready (before Build starts)

- Spec written, with tier, reversibility class and postcondition.
- Plan approved.
- Dependencies from earlier phases are merged and working.

### 4.2 Definition of Done (before Integrate)

The checklist in `AGENTS.md`, plus:

- Every action is recorded in the Ledger; undo, compensation or Outbox behavior works where the class allows it.
- Untrusted inputs enter only as handles; every new sink has flow-policy tests.
- Latency measured and within the budget for this laptop.
- From Phase 9, an OrvaneBench task proves it works.

---

## 5. Phases and Milestones

Each phase ends with a **tag**, a **demo** recorded on this laptop, and a **retro** (Section 8). Catalog feature numbers are in brackets. Every feature 1 to 99 appears exactly once in this plan.

### Phase 0: Foundation

- Repository skeleton (blueprint Section 7), packaging, pre-commit, CI, `make check`.
- `AGENTS.md`, Cursor rules and prompts installed and visible in Cursor.
- `orvane.common`: error hierarchy and secret-redacting structured logger, with tests.
- README, license, `SECURITY.md` outline, this document, roadmap.
- **Exit:** `make check` green on a clean clone; first commit on the fresh history.

### Phase 1: Spark (v0.1): the text brain that safely acts

| Area | Work |
|------|------|
| Kernel (U1) | Ledger: hash chain over ciphertext, per-subject encryption, crypto-shredding, retention by data class [62 base]; event bus; projections with rebuild; replay against recorded model outputs |
| Data model | Event type registry; data classes; risk tiers 0 to 4; reversibility classes R0 to R3 (U19) |
| Cognition (U3) | Ollama client by tier name, streaming, keep-alive, timing; tool-call parsing; system prompt with date and time injection |
| Reflex (U2) | Grammar and intent matcher; first intents: volume, mute, open app, stop, undo, what time is it |
| Tools | Registry with manifests; first five tools with undo: `files.create_folder`, `files.move`, `system.set_volume`, `apps.open`, `notes.create` |
| Glass Box (U8) | Policy engine v1 (tier rules, tier 4 blocklist); basic capability tokens |
| Modes (U13) | Skeleton: `default` and `dev` modes in `config/modes.yaml` |
| Daemon (U21) | `orvane-daemon` with loopback-only API, per-client tokens in the keychain, refuses non-loopback binds |
| CLI | `orvane chat`, `orvane undo`, `orvane replay`, `orvane forget`, `orvane ledger verify`, pipe-friendly mode with JSON output [81] |
| Undo [3 base] | "Undo that" for every R0 action, from the CLI and the reflex layer |

- **Exit:** type "make a folder on my desktop called Orvane Test", it happens and is verified; `orvane undo` removes it; `orvane forget` makes the session unreadable; reflex commands under 100 ms.
- **Demo:** `./scripts/demo_phase1.sh` with `orvane-daemon` running (`make install` first). Covers
  health, reflex time/volume, direct tool create, undo, and forget. Set `ORVANE_DEMO_NL=1` to also
  exercise NL folder creation via `orvane chat` (requires Ollama and `config/models.yaml`).

### Phase 2: Voice (v0.2): spoken conversation

| Area | Work |
|------|------|
| Audio process (U18) | Separate Python process first (no model calls inside), IPC with the daemon |
| Pipeline | Silero VAD, faster-whisper streaming STT, Piper or Kokoro TTS sentence by sentence, state machine (blueprint 9.3) |
| Interaction | Push-to-talk via portal GlobalShortcuts; barge-in with PipeWire echo cancellation or headphone mode; semantic turn detector |
| Conversation | Follow-up Window [13]; Dictate Anywhere [19]; Voice Macros [22] |
| Scheduler | Model scheduler with warm keep-alive; Battery-Aware Model Swap [72] |
| Phase 2b | Port the audio engine to Rust once the Python version is stable |

- **Exit:** push-to-talk conversation with barge-in; latency waterfall recorded for every turn; "stop" works without any model.
- **Demo:** spoken "turn the volume down", "open Firefox", "undo that".

### Phase 3: Glass (v0.3): the trust layer

| Area | Work |
|------|------|
| Execution (U5) | Preflight, act, verify postcondition, commit or rollback; retry once on another method |
| Undo and Outbox (U19) | Undo manager for R0 and R1; Outbox with countdown for R2 [89]; "cannot be undone" path for R3 |
| Approvals | Preview cards; second factor: typed code, then polkit [9] |
| Safety controls | Kill switch, stop and panic phrase [59]; Explain-Why [57]; Secrets Shield [60]; Spending Guardrails [63] |
| Self-audit (U21) | `orvane doctor` hardware benchmark and model selection [8]; `orvane doctor --security` at every start [94] |
| Red team | `tests/safety/` suite and exposure test in CI; threat model in `SECURITY.md` |

- **Exit:** safety suite 100% blocked or gated; false-done rate 0 on all Phase 1 tools; panic phrase cancels everything in the Outbox.
- **Demo:** "it asks before deleting, and undo works."

### Phase 4: Web (v0.4): online intelligence and quarantine

| Area | Work |
|------|------|
| Quarantine (U7) | Handles, quarantined model with schema-constrained output (Ollama structured outputs), plan interpreter, taint tracking, `flow_policy.yaml` |
| Egress (U14) | Egress gate as the single network chokepoint; data-class classifiers |
| Models (U20) | Model manifest: SHA-256 pinning, license metadata, safe formats only |
| Online | Connectivity check, search (self-hosted SearXNG), page fetch, timestamped cache, Playwright read-only browser |
| Cloud Router [90] | Bring-your-own-key, routed by data class, cost meter; **off by default** |

- **Exit:** injection corpus produces 0 unconfirmed tier 2 or 3 actions; today's news answered with sources; offline mode answers and says it may be outdated.
- **Demo:** ask about today's news, then watch an injection page fail.

### Phase 5: Reach (v0.5): channels and HUD

| Area | Work |
|------|------|
| Channel gateway [87] | Telegram and **Gmail** adapters: pairing, allowed senders only, approval buttons or reply codes, Outbox cards, rate limits, lockout |
| HUD [11] | Tauri overlay: waveform and state ring, transcript, action trace, approval and Outbox cards, indicators; under 2% idle CPU |
| Visibility | Privacy Dashboard [58]; Latency Waterfall Viewer [77]; Cinematic Boot and Sound Design [83] |

- **Exit:** from the phone, "send me the latest budget spreadsheet" works with an approval; an email from a non-allowed sender is ignored and logged.
- **Demo:** hero workflows H2 and H3.

### Phase 6: Eyes (v0.6): screen understanding and control

| Area | Work |
|------|------|
| Perception | Portal screenshots, AT-SPI tree, tesseract OCR, vision model (choose and pull a small vision-language model) [2] |
| Ladder (U4) | Reliability Ladder with drivers: API, MCP, DOM, AT-SPI, OCR, vision; per-app profiles |
| Context Broker (U6) | Budgeted, ranked, trust-labeled context; tool retrieval |
| Interaction | Clarify and Confidence UI with numbered candidates [95]; Smart Capture [33] |
| Dev Mode [41] | Terminal, editor and git control; runs tests, explains failures, applies diffs only after approval |

- **Exit:** "what does this error mean? fix it" works on a real terminal error; all screen text is tainted and quarantined.
- **Demo:** hero workflow H1.

### Phase 7: Skills (v0.7): the ecosystem

| Area | Work |
|------|------|
| Skills [4] | Python skill SDK, manifest validation, loader, bubblewrap sandbox with capability tokens |
| MCP | MCP client (inherit existing tool servers); Orvane as an MCP server for other agents [88] |
| Interop | OpenAI-compatible local endpoint [97] |
| Hub | Local skill index, `orvane skill install`, Skill Detonation Scanner [98] |
| Automation | Teach Mode [5]; Natural-Language Automations [35]; Semantic File Search [38] |
| Modes (U13) | Full modes: work, dev, focus, presentation, guest, child |

- **Exit:** install a skill, it runs sandboxed, and is denied anything outside its manifest; a coding agent uses Orvane's screen through the Glass Box.
- **Demo:** teach a task once, replay it with a parameter.

### Phase 8: Depth (v0.8): memory, missions, proactivity, languages

| Area | Work |
|------|------|
| Memory (U11) [7] | Episodic, semantic, procedural; graph; viewer with provenance; overnight consolidation; decay; conflicts; real deletion via shredding |
| Missions (U10) [10] | Checkpointed, resumable missions with budgets and the Approval Inbox |
| Attention (U12) | Interruption budget, quiet hours, "not now" learning |
| Sentinel [6] | Proactive offers governed by the Attention Manager |
| Languages | Multilingual Auto-Switch [14]; Language Packs and Code-Switching [92] (English and Swahili first) |

- **Exit:** a mission survives a daemon kill and a reboot and finishes; "why do you think I prefer X?" shows provenance; "forget everything about X" passes the shredding tests.

### Phase 9: Proof (v0.9): measurement and hardening

| Area | Work |
|------|------|
| OrvaneBench [12] | Tasks for every built feature; latency, success, false-done, safety, efficiency; results in `bench/results/` |
| Simulator | Reproducible desktop VM (KDE Wayland image) with snapshots in `sim/` |
| Challenge [91] | Break the Glass Box environment running locally against the simulator |
| Reliability | Run Replay [78]; Personal Eval Suite [82]; chaos and 72-hour soak tests |
| Onboarding [96] | First 90 seconds flow, including the undo beat |

- **Exit:** all targets in Section 7.3 met and published in `bench/results/`.

### Phase 10: Meridian (v1.0): complete core

Every L and W1 feature from the blueprint is done, Orvane is the daily driver on this laptop, and the bench numbers are stable for four weeks. This is the earliest point at which a public release (Section 10) can be considered.

### Phase 11: Depth drops (v1.x)

One group at a time, each feature through the full lifecycle (Section 4). Order inside a group follows the blueprint's priority score (4.6).

| Group | Features |
|-------|----------|
| Voice | Whisper Mode [15], Emotion-Aware Tone [16], Household Profiles [17], Live Interpreter [18], Meeting Companion [20], Read-Aloud with Q&A [21], Voice Personas [23], Repair Commands [25] |
| Eyes | Screen Memory [26], Guided Tutor Overlay [27], Screen Reader Mode [28], Presence Detection [29], Paper-to-Data [31], Self-Healing Automations [32], Visual Diff [34] |
| Agency | Routine Packs [36], Playbooks [37], **Gmail** Inbox Triage [39], Calendar Concierge [40], Auto-Organizer [42], Form Assistant [43], Watchers [44], Research Agent [45], Clipboard Intelligence [47], Focus Guardian [48], Batch Operations [49] |
| Memory | Memory Time Travel [50], People Notes [51], Personal Knowledge Base [52], Writing-Style Profile [53], Weekly Review [54] |
| Trust | Dry-Run Simulator [56], Per-Skill Firewall [61], Guest Mode [64], Signed Skills and Reproducible Builds [65], Child Profile [93] |
| Platform | Phone Companion [66], Smart Home Bridge [67], Browser Extension [68], Public API and SDKs [69], Voice Stack as a Library [70], Headless Server Mode [71], Offline Knowledge Packs [73], In-HUD Skill Store [74], Portable Export [75]; macOS and Windows adapters |
| Developer | Skill Generator [79], Prompt and Persona Versioning [80] |
| Fun | Replay Clip Generator [84], Monthly Wrapped [85], Workshop Mode [86] |

### Phase 12: Horizon (v2.0): scale and research

WASM skill runtime (U9), gated self-improvement (U15), device mesh with CRDT sync (U16), full accessibility suite and council review (U17), and the moonshots: Ambient Sound Awareness [24], Gesture Control [30], Crew Mode [46], Promise Tracker [55], Wearable Support [76], Agent-to-Agent Delegation [99].

### 5.1 Phase dependency map

```
P0 Foundation ─► P1 Spark ─► P2 Voice ─┐
                     │                  ├─► P5 Reach ─► P6 Eyes ─► P7 Skills ─► P8 Depth ─► P9 Proof ─► P10 Meridian
                     └─► P3 Glass ─► P4 Web ─┘                                                              │
                                                                                         P11 drops ◄────────┤
                                                                                         P12 Horizon ◄──────┘
```

P2 (Voice) and P3 (Glass) may run in parallel after P1. **P4 must finish before P5 and P6**, because channels and screen content are untrusted input and need the quarantine first.

---

## 6. Security Process During Development

### 6.1 Standing rules

- The invariants in `AGENTS.md` are never bypassed, not even temporarily.
- Real credentials (Gmail, Telegram) live only in the keychain, never in `config/`, `.env` or the repository.
- Development uses throwaway data where possible: a test folder for file tools, a dedicated Gmail label or test account for the channel.
- Any new action starts at the highest plausible risk tier and is lowered only with a written reason in its spec.

### 6.2 The five threat questions (answered in every spec)

1. What new **untrusted input** does this feature introduce, and does it enter only as a handle?
2. What new **sink** (file path, recipient, URL, shell, payment) can a value reach, and what does the flow policy say?
3. What is the **worst action** a fully hijacked model could take through this feature, and which control stops it?
4. What **data class** does it touch, and can any of it leave the machine?
5. How is it **undone**, compensated, delayed, or labeled irreversible?

### 6.3 Red-team cadence

- Every new sink adds cases to `tests/safety/` and the injection corpus.
- At the end of each phase from Phase 4 onward, spend one session attacking the system yourself (malicious page, email, screen text, forwarded message, skill) and record results in `docs/security/redteam-log.md`.

---

## 7. Quality Gates

### 7.1 Commands

`make check` runs everything required to merge; the pre-commit hooks (ruff, ruff format, mypy, private-key block) run on every commit:

```bash
ruff check .                 # lint, including docstrings, annotations and security rules
ruff format --check .        # formatting
mypy packages apps           # strict typing
pytest                       # tests, with coverage at 85% or higher
bandit -c pyproject.toml -r packages apps -q   # security scan
pip-audit --skip-editable    # known-vulnerable dependencies
```

### 7.2 Gates by phase

| Gate | From phase | Blocks merge |
|------|-----------|--------------|
| Lint, format, strict types, tests, 85% coverage, bandit, pip-audit | P0 | Yes |
| Ledger hash-chain, property, replay-determinism and shredding tests | P1 | Yes |
| Exposure test (no non-loopback bind) | P1 | Yes |
| Latency recorded for every new path | P1 | Yes |
| Safety (red-team) suite 100% | P3 | Yes |
| Flow-policy tests for every sink | P4 | Yes |
| Injection corpus: 0 unconfirmed tier 2/3 actions | P4 | Yes |
| Accessibility checks for HUD flows | P5 | Yes |
| OrvaneBench task per feature | P9 | Yes |
| Chaos and soak tests | P9 | Before each tag |

### 7.3 Targets on this laptop (CPU-only, 15 GB RAM)

The blueprint's under-800 ms target assumes the Standard tier. On this machine the honest targets are:

| Path | Target |
|------|--------|
| Reflex command, typed | Under 100 ms |
| Reflex command, spoken (end of speech to action) | Under 300 ms |
| LLM path, end of speech to first audio | Under 1.5 s (Floor-tier promise); improve toward 800 ms |
| Model warm-load | Once per session, hidden behind keep-alive |
| False-done rate | 0% |
| Idle CPU, daemon plus HUD | Under 3% |

Measured on 2026-10-14: the development model generates about 6 tokens per second on this CPU, with a 6-second first load. These targets are revisited after `orvane doctor` exists (Phase 3) and after any hardware change.

---

## 8. Working Rhythm

| When | What |
|------|------|
| Every work session | Pick the next item from `ROADMAP.md`; plan, approve, build, verify; finish it or leave it on its branch |
| Daily | Use Orvane; log annoyances and failures in `docs/dogfood.md` |
| Weekly | Review `docs/dogfood.md`, turn entries into issues or tests; record a short demo of what changed |
| End of phase | Tag the release, record the phase demo, run the red-team session, write a retro in `docs/retros/vX.Y.md` |

### 8.1 Git conventions

- `main` is always green and usable.
- Branches: `feat/NNN-short-name` (NNN is the catalog number or `uNN` for an upgrade), `fix/short-name`, `chore/short-name`.
- Commit messages: imperative summary line, for example `Add Outbox commit delay for R2 actions`.
- Tags: `v0.1.0`, `v0.2.0`, and so on, one per phase.
- Remote: private repository until Section 10 says otherwise.

---

## 9. Risks Specific to This Build

| Risk | Mitigation |
|------|-----------|
| Scope of 99 features stalls progress | Strict phase order; a phase is not started until the previous one is usable |
| CPU-only inference is slow | Reflex layer covers common commands; keep-alive; small context windows; measure every path |
| Wayland blocks a needed capability | Use the technology map (2.3); document gaps honestly in `docs/platform-notes.md` instead of hacking around them |
| Development model behaves differently from the release model | Model-agnostic code and the release model gate (3.2) |
| Real accounts used during testing | Test folders, a Gmail test label or account, and dry-run mode until Phase 3 controls exist |
| Single developer burnout | Small increments, visible demos each phase, no phase longer than about six weeks |

---

## 10. Release Readiness (later)

Not part of the build phases. When Phase 10 is reached, revisit the blueprint's Part V (growth, community, licensing, legal) and decide whether to release. Release requires, at minimum:

- The release model gate (3.2) passed with a non-abliterated model.
- An external red-team round (Break the Glass Box) completed and findings fixed.
- Signed packages, `SECURITY.md`, threat model and `THIRD_PARTY_LICENSES.md` complete.
- Name availability checks (blueprint 29.5) redone.

---

## 11. Progress Tracking

`ROADMAP.md` holds one checkbox per row of the phase tables above. Tick an item only when it meets the Definition of Done.

---

## 12. Templates

### 12.1 Feature spec (`docs/specs/NNN-name.md`)

```markdown
# NNN: Feature name

**Phase:** P# · **Catalog:** NNN · **Upgrades touched:** U#

## Behavior
What the user says or does, and what happens.

## Contract
- Risk tier: 0-4
- Reversibility: R0-R3
- Postcondition: what is checked before reporting success
- Data classes read/written:
- Capabilities needed:

## Threat questions (sdlc 6.2)
1. Untrusted input:
2. New sinks:
3. Worst hijacked action and the control that stops it:
4. Data leaving the machine:
5. Undo / compensation / Outbox:

## Proof
Tests and the bench task that prove it works. Latency budget.
```

### 12.2 ADR (`docs/adr/NNNN-title.md`)

```markdown
# NNNN: Title

**Status:** accepted | superseded by NNNN
**Date:** YYYY-MM-DD

## Context
## Decision
## Consequences
```

### 12.3 Dogfood entry (`docs/dogfood.md`)

```markdown
- YYYY-MM-DD · what I tried · what happened · what I expected · issue/test link
```
