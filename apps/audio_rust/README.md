# orvane-audio-rust (Phase 2b)

Rust real-time audio engine that can replace `apps/audio` (`orvane-audio`) behind the same
voice socket (`docs/adr/0009-voice-socket.md`, blueprint §9).

## Status

- Mic capture and speaker playback via `cpal` (resampled to 16 kHz mono s16le)
- Silero VAD (`ort` + ONNX)
- Turn endpointing / barge-in thresholds (open-mic and PTT presets)
- In-process NLMS software AEC
- Voice-socket framing matching `orvane.voice.protocol`
- Terminal Space/Esc/d HUD and portal GlobalShortcuts (Meta+Space / Meta+Esc), same ADR 0016
  contract as Python `orvane-audio`

Still Python-side for full dogfood: Whisper/Zipformer STT, Piper TTS, Dictate Anywhere typing
into the focused app, and the live transcript terminal HUD. Prefer `orvane-audio` until those
are ported or the daemon path is verified end-to-end with this binary.

## Build / run

Linux needs ALSA headers for the default `hardware` feature (`libasound2-dev`). Without them,
build with `--no-default-features` to exercise protocol / AEC / endpoint / shortcut unit tests.

```bash
# Unit tests without ALSA / portal:
cargo test --manifest-path apps/audio_rust/Cargo.toml --no-default-features
# Live engine (ALSA + Silero + portal + daemon socket):
#   sudo apt install libasound2-dev
#   orvane models download silero-vad-v6
cargo run --manifest-path apps/audio_rust/Cargo.toml -- \
  "$XDG_RUNTIME_DIR/orvane/voice.sock"
```

Environment (same as Python):

- `ORVANE_MIC_MODE=ptt|open` (default `ptt`)
- `ORVANE_SHORTCUTS=auto|portal|terminal` (default `auto`)

Model path: `$ORVANE_DATA/models/silero-vad-v6/silero_vad.onnx` (defaults under
`~/.local/share/orvane`).
