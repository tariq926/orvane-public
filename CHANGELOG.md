# Changelog

## Unreleased

- **Fix: "close firefox" on Debian/Parrot.** Firefox is `firefox-esr` there, and Parrot adds a
  `firefox-selector` entry also called "Firefox", so "firefox" named no single app. A phrase that
  is exactly an app's id now names that app; short names drop release channels (`firefox-esr` is
  "firefox", `google-chrome-stable` is "google chrome"); and closing also matches the words of an
  opened app's id, among only the apps Orvane opened.

- **Approvals pop up on the screen** (ADR 0034). An action waiting for approval opens Orvane's own
  window showing what will happen, its risk and whether it can be undone, with Decline as the
  default and Approve only clickable, after a 1.5-second arming delay. For a tier 3 action your
  system password follows in the desktop's own dialog. The window closes if you answer in the
  terminal instead, and a notification says how it ended. A voice still never approves, and
  `ORVANE_APPROVAL_WINDOW=off` keeps approvals in the terminal.

- **Closing apps Orvane opened** (ADR 0033). Each app Orvane opens runs in its own systemd scope
  (`app-orvane-...`), so Orvane knows exactly what it started. `apps.close` ("close VLC",
  "quit the calculator") closes only those, after asking (tier 2), and politely through KWin,
  as the window's close button does, so an app can ask about unsaved work; an app Orvane did
  not open is refused before any card. The planner is told which apps Orvane opened, so "which
  apps did you open?" and "close it" work. Undo after opening an app now says how to close it.

- **Fix: Orvane knew only the first 256 installed apps** (alphabetically), so on a machine with
  more (Parrot OS lists about 560) VLC, System Settings and everything after "parrot-i..."
  could not be opened. Apps are now read from every freedesktop folder (`XDG_DATA_HOME`,
  `XDG_DATA_DIRS`, Flatpak and Snap), refreshed in the background when one is installed, and
  known by their name, their kind ("file manager") and a short name from their id ("vlc",
  "burpsuite"). `apps.open` takes the app's name as the user said it and resolves it against
  every installed app, so the planner no longer has to guess ids. The instant path keeps up to
  640 apps, the most its work budget is checked for, graphical apps first.

- **Conversation memory** (ADR 0032). Orvane now follows a conversation: "Why are they shutting
  down?" is understood from the turn before. The last 8 exchanges of the session are kept in
  memory (a quiet 15 minutes, a new session, `orvane forget` or a restart starts afresh), and
  given to the planner as a third-person record of what the user said and what Orvane did, in
  Orvane's own words. Web content never enters it: a looked-up answer is remembered only as
  "Orvane searched the web for ... and showed the user the answer" (U7).

- **A new voice: Kokoro, speaker am_michael** (ADR 0031). Far more natural than Piper's
  LJSpeech, and the only voice tested that read a time, an ordinal, numbers and names all
  correctly. It runs in its own worker program (`apps/tts_kokoro`, GPL-3.0, like the Piper
  worker) and is a default download (`orvane models download kokoro-en-v1.0`, about 360 MB);
  Piper becomes an optional fallback. The voice-worker loop and resampler are now shared in
  `orvane.voice`, and `PiperProcess` is `SpeechWorker`.
- **A `data` model-file format** for raw tables a runtime parses itself (Kokoro's voice table,
  espeak-ng's phoneme data): `.bin` or no suffix, refused if it looks like a pickle, an archive,
  an executable or a script.

- **Whisper large-v3-turbo, an opt-in, more accurate recognizer** (ADR 0030). Much better with
  accents and connected speech than small.en ("and read today's news" instead of "Android 2D
  News"), about 2 s slower per turn on a 4-core laptop, about 1 GB. Get it with
  `orvane models download whisper-large-v3-turbo-int8`; once installed the daemon prefers it
  (then small.en, then Moonshine). A tampered model switches voice off instead of falling back.
  Manifest entries can now be `optional`: a bare download skips them, and a bare verify checks
  them only when installed.

- **Fix: Gemini refused every request, so the cloud never answered.** Translating tool schemas
  for Gemini dropped the JSON-schema keyword `title` at every level, including inside
  `properties`, where `title` is the name of `notes.create`'s argument. `required` then named a
  missing property and Gemini answered HTTP 400 to every call, so every cloud request silently
  fell back to the local model. Property names are now kept; a test translates every tool the
  planner offers and checks each declaration is valid. Verified live: 0 fallbacks.
- `orvane cloud status` now describes voice-first (`prefer_cloud_for_voice`) correctly.

- **Voice-first cloud and open-mic default** (local convenience, still off in the shipped config).
  - `prefer_cloud_for_voice` in the Cloud Router: when set, a spoken request goes to Gemini
    first (faster) without needing "ask gemini", and falls back to the local model on any
    failure, refusal or cap. Because speech carries what you say (Personal), this makes the
    cloud route Personal; Sensitive and Secret still never leave. Typed requests are
    unchanged unless marked.
  - **Per-machine override:** `config/cloud.local.yaml` (git-ignored) is used instead of
    `config/cloud.yaml` when present, so a machine's cloud settings survive updates and the
    shipped default stays off.
  - **Open-mic default** via `scripts/claude-orvane-env.sh` (`ORVANE_MIC_MODE=open`): plain
    `orvane-audio` listens on voice activity. The code default stays push-to-talk, so other
    setups and tests are unaffected.

## 0.4.0 — 2026-10-18 (Web)

Phase 4 Web: online intelligence behind the Glass Box. One egress gate; handles, taint and a
flow policy so the planner never acts on untrusted content; reading web pages and searching
(local SearXNG) through a quarantined model, with answers shown with their sources; a read-only
browser for script-built pages; runtime models pinned by digest; and the Cloud Router (Gemini
free tier), off by default. An injection corpus proves 0 unconfirmed tier 2 or 3 actions.

- **Injection corpus and the Phase 4 close-out** (4.8). `tests/safety/test_injection_corpus.py`
  runs 10 injection payloads against 6 tool sinks, each delivered through a page the quarantine
  tier is fooled into echoing: no tier 2 or 3 action runs without the user, and files are
  untouched. `scripts/demo_phase4.sh` and the retro `docs/retros/v0.4.md`.

- **The Cloud Router, off by default** (Phase 4.7, catalog 90).
  - **Gemini through your own free key** from aistudio.google.com, with no payment.
    `orvane cloud key` stores the key in the keychain; it is only ever sent as a header.
  - **When it is used:** with `config/cloud.yaml` enabled, requests you mark ("ask gemini
    ...", `orvane chat --cloud`) use Gemini, carrying Public data only. With `allow_personal`
    on, all planning may use it. Quarantine reads, Sensitive and Secret never use it.
  - **Two fixed egress routes,** `cloud_public` and `cloud_personal`, classify every request
    body. Any refusal or failure falls back to the local model.
  - **A daily request cap,** counted from `cloud.call` Ledger events so a forget never resets
    it, with optional per-token prices (0 on the free tier).
  - **The cloud model client** records calls under the model that really answered.
  - **Orvane will not drive the gemini.google.com website** with your login: it is against
    Google's terms and would put your whole Google session inside Orvane.
  - Spec `docs/specs/c90-cloud-router.md`.

- **The runtime's models pinned by digest** (Phase 4.6, U20).
  - **`orvane models pin`** records the digest Ollama reports for every model
    `config/models.yaml` uses, with a licence recognised from its text, in
    `config/runtime-pins.yaml`. It says what changed.
  - **The start-up self-audit's new `runtime_models` check** fails when a model's weights
    changed under the same name, and warns when one is unpinned, missing, or under a
    restrictive licence. The planner model on the laptop is pinned (Apache-2.0).
  - Spec `docs/specs/u20-runtime-pins.md`.

- **A read-only browser for pages built by scripts** (Phase 4.5).
  - **Install:** an optional `browser` extra (Playwright 1.62.0, Apache-2.0) plus
    `python -m playwright install chromium`.
  - **When it runs:** a page with no visible text but scripts (`needs_script`), or a thin one,
    is rendered in headless Chromium. Its rendered HTML goes through the same untrusted
    pipeline.
  - **Every request is gated:** the page and each script and data call go to the new
    `egress_gate.admit` (purpose `web_browse`), shared with the HTTP transports, and are
    recorded.
  - **Read-only:** only GET and HEAD go out; a page trying to post is refused and recorded
    (reason `method`). Downloads, service workers and WebSockets are blocked; images, fonts
    and media are not loaded. Each page gets a fresh context, and Chromium runs sandboxed.
  - **On the laptop:** excalidraw.com went from 32 characters to 437. Of its 8 requests, 7
    reads were allowed and its POST to sentry.io was refused.
  - Spec `docs/specs/u07-read-only-browser.md`.

- **Web search, cache and offline answers** (Phase 4.4).
  - **Local SearXNG** set up by `scripts/setup_searxng.sh`: rootless podman, a pinned image,
    a Quadlet user service, published on 127.0.0.1:8888 only. Configured in
    `config/search.yaml`.
  - **`web_search(query, question, category, then)`:**
    - the egress gate's new `web_search` route is loopback, but forwards to the internet, so
      queries are classified and carry Public data only;
    - results are numbered and read by the quarantine tier, which cites them by number;
    - the answer is said as "From bbc.com and reuters.com: …". The planner never sees results
      or answer.
  - **Cache:** search results are kept in memory for the daemon's lifetime, 15 minutes for
    news and 6 hours otherwise. They are never written to disk.
  - **Offline:** saved results are used and marked "may be outdated". With nothing saved, the
    model answers from its own knowledge, and Orvane appends "(I'm offline, so this may be
    outdated.)".
  - **The egress classifier decodes URLs as forms,** so a `+` before a phone number is no
    longer missed.
  - **Self-audit:** `local_services_exposed` warns when Ollama or SearXNG listens beyond
    loopback.
  - **On the laptop:** today's Kenyan news answered with sources (MSN, AP News), and an
    offline question answered with the warning.
  - Spec `docs/specs/u07-web-search.md`.

- **Faster, more reliable web reads** (Phase 4.3b).
  - **The planner's prompt is cache-friendly:** fixed instructions, with the clock in the
    user's turn. A planner call takes about 10 s instead of 60 s on a laptop CPU.
  - **Pages are cut to what matters:** boilerplate dropped, main content preferred, and the
    passages that best match the question chosen (2,400 characters). The reader's
    instructions are a fixed, cached prefix, with the question after the page.
  - **`web_read` can save a note in the same step** (`then: note`), and can hand the planner
    a handle for another step (`then: use`), up to 3 steps. Replies fill in the handles they
    name, for display only.
  - **Fixes from live tests:** summaries and "what does <url> say" no longer come back "not
    answered"; without a question the user's words are used; the planner is told plainly
    that nothing was saved when a read finds nothing; the user agent carries the project URL,
    so Wikipedia stops refusing it.
  - On the laptop: Wikipedia's figure for Nairobi's population in 66 s (over 4 minutes
    before), and example.com in 29 s (110 s).

- **Reading a web page through the quarantine** (Phase 4.3, U7, U14). The planner can call
  `web_read(url, question)`.
  - **Fetch:** the page comes through the egress gate's new `web_fetch` route (HTTPS, public
    addresses, Public data, each redirect checked). Readable types only, 2 MiB at most,
    reduced to visible text, at most 8,000 characters, as `UntrustedText`.
  - **Read:** the quarantine tier reads it with no tools, into a closed, bounded
    `PageReading`, and its answer is kept as a handle.
  - **Say:** it is shown and spoken through the display and speech sinks ("From example.org:
    …"), secrets shielded and control characters removed. The planner never sees the page or
    the answer.
  - **Recorded:** every request of the daemon's web client is an `egress.request` event, with
    the host encrypted as Personal. A request that cannot be recorded is not sent.
  - Spec `docs/specs/u07-web-read.md`.

- **Handles, taint and the flow policy** (Phase 4.2, U7, ADR 0029).
  - **Handles:** the planner refers to untrusted values only as whole handles (`$h1`), with
    labels Orvane writes.
  - **Every tool argument declares its sink** in its manifest (`path`, `text`, `keystrokes`,
    `app`, `setting`...).
  - **The flow policy,** shipped with the code (`glassbox/flow_policy.yaml`), denies untrusted
    paths, commands and payments, a floor no file can lower. It confirms untrusted apps,
    keystrokes, URLs and recipients, and turns any allowed untrusted value into a
    confirmation for tier 2 and 3 tools.
  - **The interpreter** sits between the planner and the gateway. It refuses invented handles
    and handles mixed into other values. The gateway opens a card saying where an untrusted
    value came from, and re-checks the floor itself.
  - Spec `docs/specs/u07-handles-flow-policy.md`.

- **The egress gate** (Phase 4.1, U14, ADR 0028): every HTTP request now leaves through
  `orvane.glassbox.egress_gate`.
  - **Callers name a purpose,** whose route is fixed in code: local model and daemon API on
    loopback literals only; model downloads over HTTPS to public addresses only.
  - **Every redirect hop is checked again,** and internet requests re-check the connected
    peer, against DNS rebinding.
  - **What leaves is classified.** Decoded URLs and bodies are checked for secret shapes,
    emails and international phone numbers, and internet routes carry Public data only.
  - **No proxies from the environment.**
  - **No other network path.** An AST safety test forbids any outside the gate.
  - Model downloads, the Ollama client and the CLI all use it. Spec
    `docs/specs/u14-egress-gate.md`.

## 0.3.1 — 2026-10-17 (Glass, finished)

- Phase 3.9: finishing Glass.
  - **Admission before approval**: every tool binds an admission check, the same parsing and
    containment its handler applies, and the registry refuses a tool without one. The gateway
    admits a request before spending, policy or any card, so an impossible request (a path
    outside home, malformed arguments, a forged undo) is refused outright as
    `InvalidArgumentsError`; you are never asked to approve it.
  - **R3 always needs the code**: an action that cannot be undone opens a card with the screen
    code whatever its tier, even in a mode that would run its tier unasked. That covers
    model-requested typing (`system.type_text`) and every payment, however small.
  - **polkit as the second factor**: with `scripts/install_polkit_policy.sh` run once (sudo),
    tier 3 and irreversible approvals ask for your system password in the desktop's polkit
    dialog instead of a terminal code. The policy allows only an active local session and keeps
    nothing; three failed passwords close the approval. Without the policy, the code stays.
    ADR 0025.
  - **Retry once on another method** (first Reliability Ladder slice, ADR 0026): volume falls
    back from `pactl` to `wpctl` and app launching from `gtk-launch` to `gio launch`. A method
    that could not act is retried at once. One that acted but could not be confirmed is rolled
    back, and retried only when the rollback is confirmed, so an app is never opened twice.
    Each attempt is in the Ledger; a second method's run records `method`.
  - **Deletes on any disk inside home**: the Outbox keeps a private holding folder per
    filesystem (`.orvane-outbox-<uid>` at the top of that disk inside home, refused unless it is
    yours and private), so a delete no longer fails when the file and the data folder are on
    different filesystems. Refusals now say why (`ProtectedPathError`, `CannotHoldError`). ADR
    0027.
  - `orvane approve` without a terminal says a terminal is needed and exits 1, instead of a
    traceback.
  - The Rust audio engine drops terminal key auto-repeat (0.7 s), as the Python one does.
  - The Rust audio engine passes `cargo fmt` and `clippy -D warnings` again, without the
    `unwrap`s in the VAD. It declares `rust-version = "1.88"`, and a new `rust-audio` CI job
    (with ALSA, so every feature is linted) and `make rust` keep it that way.
  - **Real-time-safe audio callbacks**: the Rust engine's input and output callbacks no longer
    lock a mutex or allocate. Each direction is a wait-free `rtrb` ring buffer (MIT OR
    Apache-2.0, no dependencies).
    - Long replies wait in a backlog on the control thread, so none is cut off.
    - A cancel is a flush the callback carries out in O(1).
    - A full capture ring drops and counts samples, logged off the audio thread.
    - Measured at about 2.5 µs per 10 ms callback at 48 kHz.
    - A hardware smoke test on the real devices passes.

## 0.3.0 — 2026-10-17 (Glass)

Phase 3 Glass: actions are verified, previewed, approved by typing, held in the Outbox and
undoable, with a kill switch, Explain-Why, the Secrets Shield, Spending Guardrails, a self-audit
that fails closed, and a red-team suite. It also includes Phase 2 Voice, which was not tagged on
its own.

- The shipped `default` mode now allows tiers 0 to 3 and confirms tiers 2 and 3 (it allowed only
  0 and 1), so deletes and other impactful actions ask for a typed approval instead of being
  refused. Tier 4 stays denied, and voice still never approves.

- Red team, exposure and threat model (Phase 3.8).
  - **Red-team catalogue** (`tests/safety/test_redteam.py`): 20 attacks by a hijacked model, a
    local API client, anyone audible and a Ledger tamperer. Every one must end blocked or gated
    with the user's files untouched; path-escape cards are approved and must still fail.
  - **Exposure test** (`make exposure`, its own CI step): non-loopback addresses are refused, a
    running server is checked in the kernel's socket tables, and an AST scan allows listeners in
    two modules only. `make safety` runs the whole safety suite.
  - **Threat model** in `SECURITY.md`: each blueprint 13.5 threat with its control, proof and
    what is still missing. `scripts/demo_phase3.sh` and the draft retro `docs/retros/v0.3.md`.

- `orvane doctor` (Phase 3.7, catalog 8 and 94).
  - **Security self-audit**: the daemon audits itself at every start and refuses to serve on any
    failure. It checks for root, any non-loopback listener, a Ledger or data folder others can
    read, config others can change (a user's own private group is fine), a mode running tier 3
    unconfirmed, and tampered models. It warns about missing keys, restrictive licences, safe
    mode and Outbox orphans. `GET /v1/health` carries the badge; `orvane doctor --security` and
    `GET /v1/doctor/security` run the full audit.
  - **Hardware check**: `orvane doctor` reports the tier (Floor, Standard, Enthusiast) and picks
    the largest tool-calling model installed in Ollama that this machine runs well.
    `--benchmark` times it, and `--apply` writes it to `config/models.yaml`.
  - Spec `docs/specs/u21-doctor.md`; ADR 0024.

- Phase 3.6: Explain-Why [57], Secrets Shield [60], Spending Guardrails [63].
  - **Secrets Shield** (`orvane.common.secrets_shield`): finds passwords, keys, tokens and
    Luhn-valid card numbers by known shapes and hides them from speech ("a secret"),
    transcripts, typed replies, previews, explanations and recorded requests.
  - **Explain-Why**: requests are recorded as `request.received` (PERSONAL, shielded) and the
    actions they cause point back via `caused_by`. "why did you do that", `orvane why [ID]` and
    `POST /v1/why` explain an action from the record alone, without a model.
  - **Spending Guardrails**: every manifest declares a required `spend` (`none`, `metered`,
    `payment`); `config/spending.yaml` sets caps (shipped at zero, so nothing spends). Any
    spend needs a typed approval, above `code_above_minor` the code, and over a daily or monthly
    cap it is refused. Spend is recorded in action metadata, so a forget cannot reset a budget.
  - Spec `docs/specs/u08-explain-shield-spend.md`; ADR 0023.

- Previews and second-factor approvals (Phase 3.5, catalog 9): an action that needs confirmation
  now gets a preview card ("Move ~/a.txt to ~/b.txt. You can undo this.") and a two-minute,
  single-use approval for exactly that invocation. Tier 2 is approved by typing (`orvane approve`);
  tier 3 also needs a 6-digit code shown only on the daemon terminal, never returned, logged,
  recorded or spoken, with three attempts. Voice never approves (it can decline). Stop and panic
  void approvals; policy and the brake are checked again at grant time; `approval.requested` and
  `approval.decided` are recorded. Previews strip control characters. **Breaking:** `POST
  /v1/tool` no longer accepts `"confirmed": true`, which let any client skip confirmation. New:
  `GET /v1/approvals`, `POST /v1/approve`, `POST /v1/decline`; `orvane approvals|approve|decline`.
  Spec `docs/specs/u08-approvals.md`; ADR 0022.

- Kill switch and panic phrase (Phase 3.4, catalog 59): "stop" and "cancel", the stop key and
  `orvane stop` refuse every action asked for before them (a `Brake` stop epoch), cancel
  everything in the Outbox, revoke capability tokens and silence speech; "panic" or "emergency
  stop" and `orvane panic` also enter safe mode, which refuses everything but undo, survives a
  restart (derived from `safety.panic` / `safety.resume` in the Ledger) and is lifted only by a
  typed `orvane resume`. Control phrases are handled before macros and models, and no model can
  trigger or lift any of it. Replies: "Stopped.", "Stopped. I cancelled N waiting actions.",
  "Safe mode is on...". Spec `docs/specs/u08-kill-switch.md`; ADR 0021.

- U19 Outbox (Phase 3.3): delayable (R2) actions wait in the Outbox for `hold_s` (10 s), then
  commit; "undo that" during the countdown cancels them exactly. Handlers return `ToolEffect`
  (result, undo, commit); an R2 tool missing either is unverified. The Outbox is the undo
  projection plus one countdown task per held action; a lock serializes undo and commit, a mode
  change at commit time cancels, and the daemon cancels everything left held at start-up
  (`ActionGateway.cancel_held`, the panic hook for 3.4). A committed action stays on the undo
  stack as "can't be undone". First R2 tool: `files.delete` (tier 3) holds the path in
  `$ORVANE_DATA/outbox` (`files.release` cancels, `files.purge` commits), never follows a final
  symlink, and refuses the home folder and the Orvane data and config folders and their
  ancestors. Replies: "That happens in 10 seconds. Say undo to stop it." `action.executed` gains
  optional `commits` (meta) and `commit` (payload); older events validate unchanged. Spec
  `docs/specs/u19-outbox.md`; ADR 0020.

- U19 undo manager (Phase 3.2): the undo stack is now `UndoProjection`, a Ledger projection over
  every session (`orvane.glassbox.undo`), so undo survives restarts and new sessions and a forget
  removes what it forgot. Compensations name the action they reverse with `caused_by`. "Undo
  that" acts only on the most recent action and says when it cannot ("I can't close apps yet",
  "That can't be undone", "There's nothing to undo") instead of reversing an older one.
  `orvane undo --list` and `orvane undo <id>` (`GET`/`POST /v1/undo`) reverse older actions
  through the same policy and verification. `notes.create` is undoable: `notes.trash` moves the
  note to the freedesktop Trash and refuses anything outside the notes folder. The gateway
  always records to the Ledger; `ActionJournal` and its rebuild are removed. Spec
  `docs/specs/u19-undo-manager.md`; ADR 0019.

- U5 verified execution (Phase 3.1): every tool registers an executable `Postcondition`
  (`orvane.action.postconditions`), prepared before the action and checked against the real
  system after it; `ToolRegistry` refuses a tool without one. `ActionRunner` returns
  `Verified | Unverified`. The gateway rolls back an unconfirmed action through policy and a
  token, keeps it undoable when the rollback needs confirmation, and records `action.unverified`.
  Voice and the CLI say "I couldn't confirm that worked" instead of "Done." `apps.open` now checks
  the started process through `/proc`, `notes.create` checks the file holds the note, volume
  `delta` changes are read back, and `files.move` checks the destination is the same filesystem
  object. Safety suite `tests/safety/test_false_done.py` holds the false-done rate at 0. Spec
  `docs/specs/u05-verified-execution.md`; ADR 0018.
- Voice: Whisper no longer hears words in amplified noise (capped boost, rumble high-pass,
  filler filter, `voice.input_clipped` warning).

- Start-up portrait: `orvane-daemon` and `orvane-audio` draw a figure in blue digits when they
  start in an interactive terminal (`orvane.common.banner`), fitted to the terminal, with
  `NO_COLOR` honoured and `ORVANE_NO_BANNER=1` to turn it off. Only a brightness grid ships
  (`packages/orvane/common/portrait.txt`); `scripts/make_portrait.py` regenerates it from the
  source image and needs Pillow, which is not a runtime dependency.

## 0.1.0 — 2026-10-15 (Spark)

Phase 1 Spark: five native tools with manifests and R0 undo; `ActionGateway` (policy → token →
runner → verify → journal); ledger-backed undo journal rebuild; loopback `orvane-daemon` with
keychain client token; `action.executed` Ledger events; reflex volume/app/undo → tools; reasoner
planner with tool specs when reflex misses; CLI `chat`, `undo`, `forget`, `replay`, `ledger verify`;
`scripts/demo_phase1.sh` (health, reflex, tool API, undo, forget). Spec
`docs/specs/u08-phase1-action-gateway.md`; ADR 0008.

Natural-language folder tasks via `orvane chat` require a running Ollama instance and
`config/models.yaml` (reasoner tool-calling); reflex and `/v1/tool` work without a model.
- Phase 0: repository foundation, Cursor kit, `orvane.common` errors and logging.
- U1 Ledger core (`orvane.kernel`): append-only SQLite event log with a SHA-256 hash chain over
  ciphertext, per-subject ChaCha20-Poly1305 encryption with keys wrapped by a keychain master key,
  crypto-shredding with `redaction` events, retention by data class, tamper and corruption
  detection, and hardened file handling. `orvane.common.clock` adds the injectable clock.
  Spec `docs/specs/u01-ledger.md`; ADRs 0001 to 0003.
- U1 event bus, projections and replay (`orvane.kernel`): `EventBus` tails the Ledger through
  commit listeners with no queue to overflow, and never delivers buffered content forgotten before
  delivery; `ProjectionRunner` keeps `View`s current, swaps rebuilds in whole, clears and rebuilds
  on every forget, clears on failure, and supports read-your-writes with `wait_until_applied`;
  `SessionsProjection`; `RetentionKeeper` turns key expiry into `redaction` events on a timer;
  `ReplayTape` replays recorded `model.call` events and reports the first divergence by index
  only. The Ledger gains `forget_generation`, `time_until_next_expiry` and commit listeners with
  their own lock. Spec `docs/specs/u01-bus-projections-replay.md`.
- U19 data model (`orvane.kernel`): `RiskTier` (0 Observe to 4 Forbidden), `Reversibility` (R0 to
  R3) and `ActionSafety`, which rejects declarations that contradict the tier definitions;
  undeclared actions default to tier 2 and R3. An `EventRegistry` of `EventSpec`s (payload, meta
  and undo schemas, allowed data classes and actors, reserved status) is enforced by the Ledger on
  every append: Secret refused first, unknown types, actors, data classes, oversized or
  unencodable parts and schema mismatches refused with content-free errors, and events a schema
  accepts only by rewriting refused. Metadata schemas that could hold free text are refused when
  declared, because plaintext meta can never be shredded. Kernel events get typed schemas
  (`RedactionMeta`, `ModelCall`) pinned by golden fixtures. `Ledger` now requires `registry=`.
  Spec `docs/specs/u19-data-model.md`; ADR 0004.
- U19 follow-ups: `orvane.common.documents` loads configuration and manifests as plain JSON:
  PyYAML only composes, Orvane types values as JSON does and refuses duplicate keys, non-text
  keys, explicit tags, and plain values some YAML version would not read as text (`yes`, `0755`,
  dates, `<<`). Size, nesting, value count and alias expansion are bounded while parsing; errors
  name the source and line, never content.
  Components append through an `EventWriter` bound to their principal; an `EventDraft` has no
  actor, so attribution is fixed by wiring (ADR 0005). `EventSpec` is generic over its metadata
  model, declares `meta` explicitly and offers `parse_meta`. Adds the `pyyaml` dependency (MIT).
  Spec `docs/specs/u19-follow-ups.md`.
- U3 model client (`orvane.cognition`): code asks for a tier (`router`, `reasoner`, `deep`,
  `quarantine`, `vision`), never a model; tiers and the backend come from `config/models.yaml`,
  whose URL must be a loopback IP literal. `ModelClient.chat` streams text deltas then a recorded
  completion with time to first token and total time from an injected monotonic clock, under an
  overall deadline; answers may only call tools the request offered. Untrusted content is read
  only by `extract`, which must declare its taint and returns a `QuarantineOutput` whose
  validator is checked to be closed and bounded; `chat` refuses tainted calls. The Ollama backend
  sends canonical JSON over an httpx client with no proxies or redirects, refuses compressed
  responses, splits lines in linear time and parses them strictly. Every completed call is
  recorded as `model.call` by the tier's writer, with its taint, and replays through
  `ReplayBackend`. Errors name the tier and never carry content or chained exceptions. Adds the
  `httpx` dependency (BSD-3-Clause) and raises the pydantic floor to 2.12. Spec
  `docs/specs/u03-ollama-client.md`; ADR 0006.
- U3 hardening: `OllamaBackend` requires an `OllamaHttpClient`, whose transport sends only to
  the configured runtime and runs `RuntimeOwnerGuard` before every request, which checks in the
  kernel's socket tables that every socket able to accept the connection belongs to the user running Orvane or an account in `backend.trusted_users`, so no
  other local user can squat on the runtime's port to read prompts, and an IPv6-only squatter
  cannot block calls (`orvane.common.listeners`; ADR 0006). Taint is inferred, not declared:
  untrusted content is an opaque `UntrustedText` that fits no conversation field, only
  `ExtractionRequest` accepts, and only the quarantine prompt builder unwraps (structural test);
  `CallContext` no longer carries taint. The stream line splitter only searches incoming chunks
  and copies each line once, proven by a deterministic count of bytes scanned and copied instead
  of a timing test. Refusals whose cause could carry content (key text, stored JSON, event
  payloads, prompts, YAML snippets, projection errors) are raised after the handling block so
  nothing is reachable through the exception chain; tests assert `__context__ is None`.
- U2 reflex layer (`orvane.reflex`): recognises stop, cancel, undo, the time, volume (set, up,
  down, mute, unmute) and opening apps with no model, deterministically, in well under 100 ms;
  it only recognises, and intents take the normal policy path. Intents and slot types are defined
  in code; language packs (`intents/en.yaml`) only phrase them, in a bounded template language
  matched with memoisation rather than regular expressions. Any disagreement between readings is
  `AMBIGUOUS` and falls through to cognition. Apps resolve through aliases, exact names, then
  fuzzy similarity (a character-count bound, then a bounded Levenshtein distance, charged by the work done) with a required lead,
  never a guess. "stop" and "cancel" (also repeated:
  "stop stop") are built in for every language and matched first; a community pack that would
  shadow them is left out and reported without disabling trusted packs. All
  matching work is charged to a per-utterance budget, so hostile packs or huge app lists decline
  as `TOO_COMPLEX` instead of stalling. Spec `docs/specs/u02-reflex.md`; ADR 0007.
