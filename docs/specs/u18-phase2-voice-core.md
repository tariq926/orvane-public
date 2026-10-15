# U18 Phase 2: Voice core (protocol, socket, state machine, latency waterfall)

**Phase:** P2 Voice · **Upgrades:** U18 (subset) · **Blueprint:** sections 5.2, 9.1, 9.3 ·
**ADR:** [0009](../adr/0009-voice-socket.md)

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

## Safety

- A transcript is the user's own utterance and takes the same path as typed text: planner,
  policy, capability token, action, verify, Ledger. Voice is never an authorization factor.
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

## Follow-ups

- Daemon wiring: a `TurnResponder` over the existing utterance path (reflex, planner, policy,
  gateway), a `TurnRecorder` that appends each `TurnRecord` to the Ledger (new event type,
  ADR needed), and starting `VoiceSocketServer` with the session in `orvane-daemon`.
- Stream model text into sentences as it is generated, instead of waiting for the whole reply.
- Audio process: capture and playback, Silero VAD (ONNX), streaming STT, sentence TTS. Library
  and model-format choices need licence review before they are added.
- Push-to-talk through the portal GlobalShortcuts API, barge-in with echo cancellation, the
  follow-up window, voice macros, dictate anywhere, and the model scheduler.
