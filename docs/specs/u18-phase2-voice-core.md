# U18 Phase 2: Voice core (protocol, socket, state machine, latency waterfall)

**Phase:** P2 Voice · **Upgrades:** U18 (subset) · **Blueprint:** sections 5.2, 9.1, 9.3 ·
**ADRs:** [0009](../adr/0009-voice-socket.md), [0010](../adr/0010-voice-turn-events.md), [0011](../adr/0011-model-supply-chain.md), [0012](../adr/0012-speech-to-text-engine.md), [0013](../adr/0013-text-to-speech-worker.md)

## Behavior

The voice core is the contract between the audio process and the daemon. It has no audio
hardware, no model and no new dependencies; capture, speech-to-text and text-to-speech plug into
it in later increments.

The audio process runs no models (sdlc Phase 2). It captures and plays sound, detects voice
activity and cuts playback on barge-in or "stop". Speech-to-text and text-to-speech run behind
the daemon, so microphone audio flows to the daemon and synthesized speech flows back as PCM.

- `orvane.voice.protocol`: a frame is a 5-byte header (4-byte big-endian body length, 1-byte
  kind) and a body. `CONTROL` bodies are strict JSON carrying `v` (version `1`), `turn` and
  `type`; `AUDIO` bodies are an 8-byte turn then s16le mono 16 kHz PCM, at most one second.
  - The audio process sends `speech_started`, `speech_ended`, `barge_in`, `stop_heard`,
    `playback_finished` and microphone audio.
  - The daemon sends `cancel_speech`, `reply_ended` and speech audio.
  - Each decoder accepts only its peer's vocabulary. Unknown fields or types, other versions,
    coerced values, odd sample counts and out-of-range lengths are refused with `ProtocolError`
    (lengths from the header, before the body is read). Refusals never quote the frame.
- `orvane.voice.transport`: `read_frame` and `write_frame` over asyncio streams, and
  `VoiceSocketServer`, which serves one audio process on `<runtime dir>/voice.sock` (see ADR
  0009 for the access rules).
- `orvane.voice.state.step(state, input)`: the section 9.3 machine. It returns the next state
  and the effects to carry out (`open_mic`, `submit_turn`, `cancel_speech`, `cancel_reply`,
  `cancel_actions`, `close_mic`). "Stop" applies in every state and cancels speech, the reply
  and running actions, with no model involved. Inputs that do not apply to the current state
  (for example a late `playback_finished` after a barge-in) are ignored, not errors.
- `orvane.voice.latency.TurnTimer`: created when the turn ends, starting with `turn_ended` set
  to the endpoint time the audio process reports in `speech_ended`. The later stages
  (`transcribed`, `routed`, `first_model_text`, `first_audio`) are marked in order; they may be
  skipped (reflex turns have no model stage), never repeated or reordered. The waterfall reports
  per-stage microseconds and flags turns over the 800 ms target.
- `orvane.voice.sentences.split_sentences`: splits a reply at sentence ends and line breaks,
  cutting anything over 400 characters at a word boundary, so speech starts after the first
  sentence is synthesized.
- `orvane.voice.session.VoiceSession`: the daemon side of the conversation, served as the
  socket's connection handler. It drives the state machine from the audio process's messages,
  collects each turn's audio (at most one minute), and when the turn ends runs it in a task:
  transcribe, pass the transcript to the `TurnResponder`, synthesize the reply sentence by
  sentence and stream it back, then send `reply_ended`. Its collaborators are the interfaces in
  `orvane.voice.ports` (`SpeechToText`, `TextToSpeech`, `TurnResponder`, `TurnRecorder`), and an
  optional observer sees every state change (for the HUD).
  - Barge-in, "stop" and disconnects **abandon** a turn instead of cancelling its task:
    anything already under way finishes and is recorded, so the Ledger never misses an action
    that happened and undo still works. An abandoned turn sends nothing more and stops
    synthesizing. Only the current turn's ticket may speak, so a turn from an earlier
    connection can never talk into a later one.
  - Every turn that reached the end of speech produces a `TurnRecord` (turn, outcome, waterfall)
    with outcome `spoken`, `silent`, `abandoned` or `failed`. Engine failures (`OrvaneError`)
    end the turn as `failed` without dropping the connection; logs name only the error type.
- `orvane.voice.ledger`: the `voice.turn` event (ADR 0010) and `LedgerTurnRecorder`, which
  appends each `TurnRecord` to the daemon's current session under the `user` actor. The
  payload holds only the turn number, outcome and stage timings, encrypted as `personal`.
- Daemon wiring (`orvane_daemon.utterance`, `orvane_daemon.voice`):
  - `handle_utterance` is the one path for an utterance, typed or spoken: reflex, then the
    planner, policy, capability token, action and Ledger. `/v1/utterance` and voice both call
    it; the HTTP responses are unchanged. It marks `routed` after the reflex decision, and the
    planner marks `first_model_text` when the model's first output arrives.
  - `DaemonTurnResponder` answers transcripts through it as principal `user:voice` and turns
    the outcome into short speech: the reply itself, "Done.", a no-match apology, or a
    refusal. Error details are never spoken. A confirmation-needing action gets "confirm it
    on screen"; nothing on the voice path can confirm.
  - `open_speech_engines` (`orvane_daemon.speech`) verifies Moonshine and the Piper voice
    against the model manifest (ADR 0011), loads the recognizer (ADR 0012) and starts the
    Piper worker (ADR 0013), and closes the worker on shutdown. A missing model (the fresh
    install) is logged at info, a model that fails verification or will not load at warning;
    either way the daemon runs without voice. `serve_voice` does this in a background task
    beside the API, so the API serves at once while models verify and load (about 5 seconds),
    and shutdown at any point, even mid-load, stops the Piper worker.
  - `start_voice` starts the socket in `$XDG_RUNTIME_DIR/orvane` when speech engines are
    supplied. Without engines, without an absolute runtime directory (there is no `/tmp`
    fallback), or when the socket path is unsafe, voice stays off and `voice.disabled` is
    logged with the reason. The daemon stops the server and the session on shutdown.

## Safety

- A transcript is the user's own utterance and takes the same path as typed text: planner,
  policy, capability token, action, verify, Ledger. Voice is never an authorization factor.
- "Undo" counts as confirming its compensating action only below tier 3. A tier 3
  compensation needs the same explicit confirmation as any tier 3 action, so a spoken undo
  can never run one; a refused undo stays on the stack until it is confirmed on screen.
- Only processes of the same user can reach the voice socket; nothing listens on the network.

## Proof

`tests/unit/voice/`:

- State machine: full-turn walk, barge-in from thinking and speaking, stop from every state,
  stale-input handling, every state-by-input pair defined.
- Protocol: round trips in both directions, every malformed shape refused, refusals unchained
  and free of frame content, header limits per kind, Hypothesis fuzzing of headers and bodies.
- Transport: frames over real sockets, clean close versus truncation, oversized frames refused
  unread, private directory and socket modes, foreign-user peer refused, second peer refused,
  garbage peer dropped while the server keeps serving, stale socket replaced, live socket and
  non-socket files left alone, unsafe directories (open modes, symlink, other owner) refused.
- Latency: endpoint stage, ordering, skipping, duplicate and backwards-clock refusals.
- Sentences: boundaries, word-boundary and hard cuts, and a Hypothesis property that pieces
  are bounded, non-blank and keep every visible character in order.
- Session, over real socket pairs with fake engines: full turns with the expected states and
  waterfall, chunking of long speech, silent turns, barge-in while thinking and while speaking,
  stop while transcribing, thinking and speaking, failures in each engine (logs never quote the
  transcript), recorder failures, stale and out-of-state traffic, the turn-length limit, a
  disconnect mid-turn followed by a fresh connection, and shutdown. The suite runs clean with
  warnings as errors (no leaked sockets or tasks).
- Transport shutdown: a connection accepted just before `stop` is closed and awaited; CPython
  otherwise leaks it (see the comment in `VoiceSocketServer.stop`).
- Ledger event: golden records, malformed and out-of-order stages, metadata and foreign actors
  refused, recorder session tracking, and a round trip through a real encrypted Ledger.

`tests/integration/test_daemon_voice.py`, real daemon services, socket and Ledger with fake
speech engines:

- A reflex turn (the time) and a model turn that creates a folder are spoken and recorded as
  `voice.turn` events with the expected stages.
- Invariant 8: in dev mode, where `files.move` (tier 2) needs a confirmation, a spoken request
  is refused with "confirm it on screen" and nothing moves; the same move succeeds once
  confirmed outside voice.
- Voice stays off without engines, without a runtime directory, and when a file occupies the
  socket path, which it leaves untouched.

`tests/integration/test_daemon_speech.py`: engines open only from verified models and close on
exit, including when cancelled mid-start; voice serves until cancelled and returns early,
closing what it opened, without models or a runtime directory; a fresh install, a missing voice, a tampered model, an unreadable manifest, a recognizer
that will not load and a worker that will not start each leave voice off, and nothing
unverified reaches a loader.

Text to speech (`tests/unit/voice/test_tts_pipe.py`, `test_text_to_speech.py`,
`tests/unit/tts_piper/`): pipe frames round trip on both sides with per-kind limits checked
from the header; `PiperProcess` against a real misbehaving subprocess (never ready, wrong first
frame, garbage, exit, crash, hang, unexpected frames, oversized audio, cancellation, lingering
on shutdown), restart after a crash, and errors and logs that never quote the sentence; the
worker loop, frame splitting, entry point and stdout isolation; resampling that keeps pitch and
loudness, removes what would alias, and clips rather than wraps. With `-m real_models`, the
real voice speaks a sentence that the real recognizer transcribes.

## Follow-ups

- Stream model text into sentences as it is generated, instead of waiting for the whole reply.
- Audio process: capture and playback, Silero VAD (ONNX), endpointing and barge-in.
- Streaming speech to text, so transcription overlaps the user still speaking.
- Push-to-talk through the portal GlobalShortcuts API, barge-in with echo cancellation, the
  follow-up window, voice macros, dictate anywhere, and the model scheduler.
