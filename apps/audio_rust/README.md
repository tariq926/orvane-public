# orvane-audio-rust (Phase 2b)

Rust real-time audio engine that can replace `apps/audio` (`orvane-audio`) behind the same
voice socket (`docs/adr/0009-voice-socket.md`, blueprint §9).

## Status

Vertical slice behind the scaffold:

- Mic capture and speaker playback via `cpal` (resampled to 16 kHz mono s16le)
- Silero VAD (`ort` + ONNX)
- Turn endpointing / barge-in thresholds
- In-process NLMS software AEC
- Voice-socket framing matching `orvane.voice.protocol`

Still Python-side: portal GlobalShortcuts, terminal Space/Esc/d HUD, Zipformer streaming STT,
and Dictate Anywhere typing.

## Build / run

Linux needs ALSA headers for the default `hardware` feature (`libasound2-dev`). Without them,
build with `--no-default-features` to exercise protocol / AEC / endpoint unit tests only.

```bash
# Unit tests without ALSA:
cargo test --manifest-path apps/audio_rust/Cargo.toml --no-default-features
# Live engine (ALSA + Silero + daemon socket):
#   sudo apt install libasound2-dev
#   orvane models download silero-vad-v6
cargo run --manifest-path apps/audio_rust/Cargo.toml --features hardware -- \
  "$XDG_RUNTIME_DIR/orvane/voice.sock"
```

Model path: `$ORVANE_DATA/models/silero-vad-v6/silero_vad.onnx` (defaults under
`~/.local/share/orvane`).
