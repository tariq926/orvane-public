# 0009: The voice socket between the audio process and the daemon

**Status:** accepted  
**Date:** 2026-10-15

## Context

U18 puts capture, playback, voice activity detection and barge-in in a separate real-time
process. Its only model is the small Silero voice activity detector (ADR 0014); transcription
and synthesis stay behind the daemon. It must stream microphone audio to the daemon and receive
speech to play, with low latency. The blueprint sketches shared-memory ring buffers plus IPC; the Python
stepping stone needs something simpler that the Rust engine (Phase 2b) can keep speaking.

A loopback TCP port would keep out other machines but not other local users: any user can
connect to loopback, and `orvane.common.listeners` exists because of that.

## Decision

- Transport is a Unix stream socket at `<runtime dir>/voice.sock`, normally
  `$XDG_RUNTIME_DIR/orvane/voice.sock`. It is not a network listener, so invariant 5 is
  unaffected, and no option to expose it exists.
- Access is limited to the daemon's own user, three ways: the directory must be a real
  directory owned by that user with mode 0700 (created so, refused otherwise), the socket is
  mode 0600, and every peer's user id is read from the kernel with `SO_PEERCRED` and must
  match. One peer is served at a time.
- A leftover socket is removed only if nothing answers on it; a live socket or any other file is
  never touched.
- Framing is length-prefixed with a kind byte: strict, versioned JSON control messages and raw
  s16le mono 16 kHz PCM audio chunks, each tagged with its turn. Limits are checked from the
  header before a body is read.

## Consequences

- Linux only for now, like the rest of the platform layer; other platforms need their own peer
  credential check before the socket can be used there.
- Audio crosses a socket rather than shared memory: one copy per 20 ms chunk, negligible at
  32 KB/s. The Rust engine can move audio to shared memory later behind the same control
  messages.
