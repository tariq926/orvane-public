# 0031: Kokoro (am_michael) is the voice, in its own worker; raw data tables in the manifest

**Status:** accepted
**Date:** 2026-10-18
**Amends:** ADR 0013 (the voice worker), ADR 0011 (model file formats)

## Context

The user asked for one voice that sounds human and reads every word clearly. Piper's
`en_US-ljspeech-medium` (ADR 0013) is intelligible but synthetic, and it dropped the "th" of
"18th" in a test sentence. Kokoro-82M (Apache-2.0) is widely rated the most natural small voice
and runs through sherpa-onnx, which Orvane already uses. Six Kokoro voices and Piper read the
same sentence (a time, numbers, an ordinal, a place and a brand); every file was transcribed back
with Whisper. `am_michael` (US male) was the only voice with every word right, and the user chose
it after listening.

Measured on the development laptop (i5-10310U, 4 cores), one 3.6 s sentence:

| Kokoro build | Threads | Synthesis |
|---|---|---|
| int8 | 4 | 5.1 s (0.7x real time) |
| fp32 | 2 | 2.5 s (1.4x) |
| fp32 | 4 | 2.1 s (1.7x); 3.1 s (1.2x) under desktop load |

int8 is slower than fp32 on this CPU, so the full-precision model is used.

## Decision

- **The voice.** Kokoro v1.0 fp32, speaker 16 (`am_michael`), speed 1.0, 4 threads. A real-model
  test checks speaker 16 is `am_michael` in the pinned model. It is a default download; Piper
  becomes optional and is used only when Kokoro is not installed. As with the recognizers (ADR
  0030), a voice that is not downloaded is skipped, but one that fails its pins switches voice off.
- **Its own worker program.** `apps/tts_kokoro` (`orvane_tts_kokoro`), GPL-3.0-or-later: sherpa-onnx
  is Apache-2.0, but its native library builds in espeak-ng (GPL-3.0-or-later), which Kokoro uses
  to phonemise words missing from its lexicon. This follows ADR 0013's arm's-length boundary, and
  keeps a CPU-heavy, crash-prone job out of the daemon. The worker speaks the same framed pipe.
- **One worker loop.** The worker side of the pipe (claim stdout, `READY`, answer each `SPEAK`,
  exit codes) and the resampler move from the Piper worker into `orvane.voice.tts_worker` and
  `orvane.voice.resample` (Orvane's own code, moved unchanged), so each worker supplies only how
  to load its voice. `PiperProcess` is renamed `SpeechWorker`; earlier ADRs keep the old name.
- **Pinned per file.** Eleven files from `csukuangfj/kokoro-multi-lang-v1_0` at a commit, each
  byte-identical to the hash-checked `kokoro-multi-lang-v1_0` GitHub release. Only the US-English
  lexicon and the seven espeak-ng tables English needs are pinned, out of 355; synthesis with them
  is byte-identical to the full set, including for invented words.
- **A `data` file format.** The voice table (`voices.bin`) and the espeak-ng tables are raw data,
  read by the runtime's own parser. `data` files end in `.bin` or have no suffix, and are refused
  if they open like a pickle (the PROTO opcode with protocol 2 to 5), an archive (zip, gzip, bzip2,
  xz), an executable or a script. Model weights still load only as ONNX, GGUF or safetensors.

## Consequences

- About 360 MB of disk. The first words of a reply wait for the first sentence to be synthesised:
  about 2 s for a short sentence, more under load; on a busy laptop a long sentence can leave a
  short gap before the next. Synthesising the first clause on its own (and the `generate`
  callback) are the follow-ups if that is too slow.
- Audio stays 16 kHz on the wire; Kokoro's 24 kHz is resampled, which keeps speech clear.
- **Open question, found here:** sherpa-onnx's native library contains espeak-ng whether or not
  text to speech is used, and the daemon already loads it for speech to text (ADR 0012). Whether
  that needs the same arm's-length treatment as ADR 0013 is not settled by this ADR.
