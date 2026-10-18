# 0030: Whisper large-v3-turbo as an opt-in, preferred speech-to-text model

**Status:** accepted
**Date:** 2026-10-18
**Amends:** ADR 0012

## Context

Whisper small.en (ADR 0012) misheard a Kenyan English speaker on connected phrases. Reading
"Please open Firefox, set the volume to forty percent, and read me today's news", it returned
"…40% Android 2D News"; Moonshine base returned "…40% Android bidet snooze". The microphone was
ruled out: the error was the same on the built-in and the headset microphones, without
clipping. Both models are small and trained mostly on US English.

Measured on the development laptop (i5-10310U, 4 cores), one 5.5 s turn:

| Model | Threads | Decode | Transcript of the end of the sentence |
|---|---|---|---|
| small.en int8 | 2 | 2.5 s | "Android Today's News" |
| large-v3-turbo int8 | 2 | 6.1 s | "and read today's news" |
| large-v3-turbo int8 | 4 | 4.2 s | "and read today's news" |
| large-v3-turbo int8 | 8 | 5.3 s | (same; hyperthreads share cores) |

## Decision

- Add **Whisper large-v3-turbo int8** (MIT, OpenAI; sherpa-onnx export) to the manifest as
  `whisper-large-v3-turbo-int8`, pinned to a commit with SHA-256 for every file (ADR 0011).
  The encoder and decoder hashes match the ones Hugging Face publishes; the tokens file, which
  has no published hash, was hashed on download.
- Mark it **optional**, a new manifest field: a bare `orvane models download` skips it, since it
  is about 1 GB and too slow for floor-tier machines. A bare `orvane models verify` checks it
  once it is installed.
- When installed, the daemon **prefers it**: turbo, then small.en, then Moonshine. A model that is
  not downloaded is skipped. A model that fails its pins is not skipped: voice switches off rather
  than quietly using a different model.
- It decodes with **4 threads**, small.en with 2, the counts measured fastest above.
- It is multilingual, so `language="en"` is forced; other languages remain a later choice
  (Phase 8).

## Consequences

- With turbo installed, a spoken turn takes about 2 s longer to transcribe on a 4-core laptop,
  in exchange for much better accuracy on accents and connected speech.
- About 1 GB of disk. Removing the model directory brings back small.en with no other change.
- Voice audio still never leaves the computer; this keeps speech recognition local, as an
  alternative to sending audio to a cloud model.
