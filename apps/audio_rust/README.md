# orvane-audio-rust (Phase 2b scaffold)

Rust real-time audio engine that will replace `apps/audio` (`orvane-audio`) behind the same
voice socket (`docs/adr/0009-voice-socket.md`, blueprint §9).

## Status

Scaffold only: frame header encoding matching `orvane.voice.protocol`, CI-friendly unit test.
Capture, PipeWire/software AEC, Silero VAD, portal shortcuts and barge-in cut still live in the
Python process until the port lands.

## Build

```bash
cargo test --manifest-path apps/audio_rust/Cargo.toml
cargo run --manifest-path apps/audio_rust/Cargo.toml
```
