# Roadmap

Process and full phase definitions: [docs/sdlc.md](docs/sdlc.md). Specification: [docs/blueprint.md](docs/blueprint.md).

## Phase 0: Foundation
- [x] Repository skeleton, packaging, pre-commit, CI, `make check`
- [x] AGENTS.md, Cursor rules and prompts installed
- [x] `orvane.common`: error hierarchy and secret-redacting logger
- [x] README, LICENSE, SECURITY.md outline, SDLC, roadmap

## Phase 1: Spark (v0.1)
- [x] Ledger: hash chain, per-subject encryption, crypto-shredding, retention [62 base] (U1)
- [x] Event bus, projections with rebuild, replay (U1)
- [x] Event type registry, data classes, risk tiers, reversibility classes (U19)
- [x] Ollama client by tier, streaming, timing (U3)
- [x] Reflex layer: volume, mute, open app, stop, undo, time (U2); acting on intents arrives with tools
- [x] Tool registry and manifests; five tools with undo
- [x] Policy engine v1 and basic capability tokens (U8)
- [x] Modes skeleton (U13)
- [x] Loopback-only daemon API with keychain client tokens (U21)
- [x] CLI: chat, undo, replay, forget, ledger verify, pipe mode [81]
- [x] "Undo that" for every R0 action [3 base]

## Phase 2: Voice (v0.2)
- [x] Separate audio process, Silero VAD, endpointing, barge-in, state machine, latency waterfall (U18 core)
- [x] Live transcripts; sentence-streamed TTS; terminal + portal push-to-talk and stop (ADR 0016)
- [x] Follow-up Window [13]
- [x] Streaming STT partials via Zipformer (ADR 0017); semantic turn detector
- [x] Dictate Anywhere [19]; Voice Macros [22]
- [x] Model scheduler + Battery-Aware Model Swap [72]
- [x] Echo cancel without PipeWire (in-process NLMS)
- [x] Phase 2b: Rust audio engine (capture, Silero VAD, endpoint, software AEC, voice socket, portal/terminal shortcuts); Python `orvane-audio` remains full dogfood (STT/TTS/dictate typing)

## Phase 3: Glass (v0.3)
- [x] Verified execution (U5): preflight, verify, rollback, `action.unverified`; retry once on a second method (first U4 ladder slice: `pactl`/`wpctl`, `gtk-launch`/`gio`, 3.9)
- [x] Undo manager (U19): Ledger-projected undo stack across sessions, undo by id, notes to Trash
- [x] Outbox [89] (U19): R2 actions held with a countdown, undo cancels, start-up cancels; first R2 tool `files.delete`
- [x] R3 "cannot be undone" path: previews say so, undo refuses, and every R3 action needs the code whatever its tier or mode (3.9)
- [x] Previews and second factor [9]: preview cards, typed approval, out-of-band 6-digit code for tier 3; the system password through polkit where its policy is installed (3.9)
- [x] Kill switch and panic phrase [59]: stop/cancel/panic control phrases, stop key, `orvane stop|panic|resume`, Ledger-backed safe mode
- [x] Explain-Why [57], Secrets Shield [60], Spending Guardrails [63]
- [x] `orvane doctor` [8] and `--security` [94]: hardware tier, model choice, benchmark, `--apply`; self-audit at every start, failing closed
- [x] Red-team suite (`make safety`), exposure test (`make exposure`, own CI step), threat model in `SECURITY.md`

## Phase 4: Web (v0.4) — released

Exit criteria met: injection corpus 0 unconfirmed tier 2/3 actions; today's news with sources; offline answers marked outdated.
- [x] Handles, quarantine, interpreter, taint, flow policy (U7): handles, interpreter, taint and flow policy (4.2); quarantine reads of web pages, answers shown with their source (4.3)
- [x] Egress gate and classifiers (U14): one chokepoint, routes fixed per purpose, SSRF and rebinding checks, outgoing data classified (4.1); Ledger recording with the first web caller (4.3)
- [x] Model manifest (U20): downloaded files pinned by SHA-256 (Phase 2); the runtime's models pinned by digest with `orvane models pin`, checked at every start (4.6)
- [x] Search, fetch, cache, connectivity, read-only browser: fetch (4.3); search through local SearXNG, memory cache, offline answers (4.4); read-only Playwright browser with every request gated (4.5)
- [x] Cloud Router, off by default [90]: Gemini with your own free key (keychain), Public only unless Personal is allowed, never Sensitive or Secret, daily cap metered in the Ledger, local fallback (4.7)

## Phase 5: Reach (v0.5)
- [ ] Channel gateway: Telegram and Gmail [87]
- [ ] HUD [11], Privacy Dashboard [58], Latency Waterfall [77], Cinematic Boot [83]

## Phase 6: Eyes (v0.6)
- [ ] Portal capture, AT-SPI, OCR, vision model [2]
- [ ] Reliability Ladder and drivers (U4), Context Broker (U6)
- [ ] Clarify UI [95], Smart Capture [33], Dev Mode [41]

## Phase 7: Skills (v0.7)
- [ ] Skill SDK, loader, bubblewrap sandbox [4]
- [ ] MCP client and MCP server [88], OpenAI-compatible endpoint [97]
- [ ] Local hub, `skill install`, Detonation Scanner [98]
- [ ] Teach Mode [5], NL Automations [35], Semantic File Search [38], full Modes

## Phase 8: Depth (v0.8)
- [ ] Memory 2.0 [7] (U11), Missions [10] (U10), Attention Manager (U12), Sentinel [6]
- [ ] Multilingual Auto-Switch [14], Language Packs [92]

## Phase 9: Proof (v0.9)
- [ ] OrvaneBench [12], simulator, Break the Glass Box [91]
- [ ] Run Replay [78], Personal Eval Suite [82], chaos and soak tests, Onboarding [96]

## Phase 10: Meridian (v1.0)
- [ ] All L and W1 features done, daily driver, four stable weeks

## Phase 11: Depth drops (v1.x) and Phase 12: Horizon (v2.0)
See docs/sdlc.md Section 5.
