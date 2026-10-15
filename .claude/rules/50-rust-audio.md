---
paths:
  - "apps/audio/**/*.rs"
  - "apps/audio/Cargo.toml"
---

# Real-time audio engine (Rust)

- The audio callback is real-time: **no allocation, no locks, no blocking I/O, no logging, no panics** inside it. Use lock-free single-producer single-consumer ring buffers to communicate.
- Heavy work (VAD inference, wake word, resampling beyond trivial) runs on dedicated worker threads, not in the callback.
- Barge-in and "stop" detection must be able to halt playback without waiting on the Python daemon.
- No `unwrap()` or `expect()` outside tests; return `Result` with typed errors (`thiserror`).
- `cargo clippy -- -D warnings` and `cargo fmt --check` must pass. Document every `unsafe` block with a `// SAFETY:` comment.
- IPC messages to the daemon are versioned and defined in one schema shared with the Python side.
- Add latency measurements for any change on the audio path and report them.
