# 0013: Text to speech runs Piper in a separate GPL worker process

**Status:** accepted (amended by ADR 0031 on 2026-10-18: Kokoro is the voice; `PiperProcess` is `SpeechWorker`)  
**Date:** 2026-10-15

## Context

The voice session needs a `TextToSpeech` (U18). Piper gives natural, fast, offline speech from
ONNX voices on a CPU, but `piper-tts` is licensed GPL-3.0-or-later (it links espeak-ng for
phonemes). Orvane is Apache-2.0. Importing Piper into the daemon would make the daemon a
combined work under the GPL.

Piper's own command line cannot serve the session either: it has no way to delimit sentences
on a long-lived process, and starting a process per sentence costs about 2.5 seconds of voice
loading each time.

## Decision

- **A separate program.** `apps/tts_piper` (`orvane_tts_piper`) is its own distribution,
  licensed GPL-3.0-or-later with the full licence text beside it. It is the only code that
  imports `piper`. The `orvane` distribution does not depend on it, and nothing in
  `packages/` or `apps/daemon` imports it.
- **An arm's-length boundary.** The daemon starts the worker as a subprocess with an argument
  vector (no shell) and exchanges only the framed messages of `orvane.voice.tts_pipe` over its
  stdin and stdout: a sentence in, 16 kHz PCM out. This is communication between separate
  programs, not linking. The worker may import Apache-2.0 Orvane code (the framing), which is
  GPL-compatible in that direction.
- **Verified inputs only.** The daemon passes the worker the paths of a `VerifiedModel`, so the
  voice was checked against its manifest pin (ADR 0011) before Piper opens it.
- **The worker is untrusted for availability.** `PiperProcess` waits for a `READY` frame with
  a timeout, bounds every frame by kind and every sentence's audio to 60 seconds, applies a
  per-sentence timeout, and kills the worker on any protocol violation, crash, timeout or
  cancellation; the next sentence starts a fresh worker. A sentence the voice cannot speak gets
  a `FAILED` frame and the worker stays up.
- **Nothing private leaks through it.** Frames carry no error text, the worker's stderr is
  discarded rather than logged, and the worker points its own file descriptor 1 at stderr so a
  stray library print cannot corrupt the frame stream.
- **The voice.** `en_US-ljspeech-medium` (MIT, rhasspy/piper-voices; trained on the
  public-domain LJ Speech dataset). Voices with non-commercial or restrictive dataset terms were
  rejected. The worker resamples its 22,050 Hz output to the wire's 16 kHz with a windowed-sinc
  filter, so the daemon and the audio process see one format.

## Consequences

- Installing voice output means installing the GPL worker (`pip install -e apps/tts_piper`);
  a distribution of Orvane that ships it must meet the GPL for that program, including its
  source. The daemon runs without it and logs `voice.disabled`.
- On the development machine the worker starts in about 2.7 seconds and speaks a 2.3-second
  sentence in about 0.3 seconds. Starting happens with the daemon, not on the first reply.
- Replacing Piper (for example with a permissively licensed engine) means replacing the worker;
  the daemon side only knows the pipe protocol.
- Tests run `PiperProcess` against a real subprocess that misbehaves on purpose (silence,
  crashes, garbage, oversized audio, hangs, lingering on shutdown). A round trip through the
  real voice and the real recognizer runs with `-m real_models` once both are downloaded.
