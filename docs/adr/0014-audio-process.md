# 0014: The audio process: Silero detection, endpointing and barge-in

**Status:** accepted (echo cancellation amended 2026-10-15)  
**Date:** 2026-10-15

## Context

U18 puts capture, playback, voice activity detection and barge-in in their own process, so a
busy daemon never makes audio stutter and the Rust engine (Phase 2b) can replace it behind the
voice socket (ADR 0009). The daemon already turns a turn's audio into a spoken reply; something
has to decide when a turn starts and ends, send only that audio, play the reply, and stop it
when the user talks over it.

The blueprint names Silero VAD for detection. The development machine has no echo canceller
loaded, so without one the reply leaks from the speakers back into the microphone.

## Decision

- **A Python process, `apps/audio` (`orvane-audio`).** It imports `orvane.voice` for the wire
  protocol and the socket, never the daemon's services, and connects with `connect_to_daemon`,
  which refuses a socket served by another user before any microphone audio is sent.
- **One small model.** Silero VAD v6.2.3 (MIT), as ONNX on onnxruntime (MIT), one CPU thread.
  It is pinned in the manifest like every model (ADR 0011), to a full commit on
  `raw.githubusercontent.com` because Silero publishes there rather than on Hugging Face; the
  manifest test accepts exactly that immutable form besides Hugging Face commit URLs. The
  process verifies the file before loading it and will not start without it.
- **Endpointing with hysteresis.** 32 ms frames; a turn starts after 3 frames at 0.5 or above,
  ends after 15 frames (480 ms) below 0.35, and is cut at 30 seconds. The 12 frames before a
  start (384 ms) are sent with it so the first syllable is not lost. Audio outside turns never
  leaves the process.
- **Barge-in is stricter while a reply is audible.** A start then needs 0.8 for 9 frames
  (288 ms). Playback is cut locally before the daemon is told, so interruption does not wait on
  a round trip. Reply audio for any turn but the one owed a reply is dropped as stale.
- **Echo cancellation by default, so headphones are optional.** The streams open on the "pulse"
  device with `PULSE_SOURCE` and `PULSE_SINK` naming PipeWire's `module-echo-cancel` source and
  sink; PortAudio cannot see PipeWire nodes directly. If the user already has such nodes they
  are used and left alone. Otherwise `orvane-audio` loads the module (WebRTC canceller) under
  its own node names, `orvane-echo-cancel-source` and `-sink`, for as long as it runs, and
  unloads exactly that module on exit; a module left by a process killed outright is reused by
  the next start. Without `pactl` or the module the defaults are used and a warning recommends
  headphones. *Amended:* this originally left loading the module to the user, but most use is
  without headphones, the change is temporary, scoped to Orvane's own nodes, and reversed on
  exit, and the user's default devices are untouched.
- **A gentler barge-in when echo is cancelled.** A start over a reply then needs 0.6 for 5
  frames (160 ms) instead of 0.8 for 9; still above an ordinary start, for the canceller's
  residue. On the development laptop, a reply played through its speakers at 70% scored as
  speech in 89% of raw-microphone frames and peaked at 0.04 through the canceller.
- **Real-time callbacks stay trivial.** PortAudio callbacks only copy bytes, handing capture to
  the event loop with `call_soon_threadsafe` and taking playback from a lock-guarded buffer. The
  detector runs in a worker thread so the loop never blocks.
- **The microphone is open only while connected.** The devices are opened for each daemon
  connection and closed when it ends, so nothing is captured, buffered or scored while no
  daemon is listening, and no stale audio is scored when one returns.
- **Clean shutdown.** Ctrl-C, SIGTERM and SIGHUP (closing the terminal) cancel the process's main coroutine
  (`orvane.common.shutdown`), so devices and the echo canceller are released and the daemon's
  workers stopped before exit; the daemon uses the same. A second signal exits at once.
- **Failures are split by who can fix them.** A daemon that is down, restarting or speaking
  garbage is retried with a backoff from 1 to 10 seconds. A missing model, a missing or failing
  device, or a failing detector ends the process with status 1.

## Consequences

- Barge-in works over speakers through PipeWire's canceller. Without PipeWire (or `pactl`) it
  needs about 300 ms of strong speech, and quiet interruptions over loud replies may be missed;
  headphones avoid both. Echo cancellation inside the process, for systems without PipeWire, is
  a follow-up.
- There is no wake word: other people talking nearby start turns too, as on any open
  microphone. Push-to-talk and the stop key are follow-ups.
- "Stop" by voice is not detected here yet; `stop_heard` waits for a stop key (the portal's
  global shortcuts) in a later increment.
- New core dependencies: onnxruntime (MIT), numpy (BSD-3-Clause) and sounddevice (MIT, through
  cffi, MIT-0). sounddevice needs the system PortAudio library at run time; it is imported only
  when a device opens, so the tests and CI run without audio hardware.
- The process is Linux-only for now, like the socket; other platforms come with their adapters.
