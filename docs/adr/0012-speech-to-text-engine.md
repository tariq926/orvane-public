# 0012: Speech to text runs Moonshine through sherpa-onnx in the daemon

**Status:** accepted  
**Date:** 2026-10-15

## Context

The voice session needs a `SpeechToText` (U18). The first candidate, faster-whisper, loads
CTranslate2 model files, a format AGENTS.md invariant 7 does not allow (GGUF, safetensors and
ONNX only). Changing the invariant to fit a library was rejected.

The engine must run locally on a CPU, load ONNX, have a permissive licence compatible with
Apache-2.0, and turn a short utterance into text well within the 800 ms end-of-speech to
first-audio budget.

## Decision

- **Runtime:** sherpa-onnx (Apache-2.0), which runs ONNX speech models on onnxruntime. It
  ships no type information, so `typings/sherpa_onnx/__init__.pyi` types exactly the calls
  Orvane makes, and only `orvane.voice.speech_to_text` imports it.
- **Model:** Moonshine base, English, int8 (MIT, Useful Sensors), pinned in the model manifest
  (ADR 0011) and loaded only from a `VerifiedModel`.
- **Shape:** offline decoding of each whole turn once the audio process reports the end of
  speech. Decoding runs in a worker thread, one turn at a time. PCM is converted to floats with
  the standard library, so the daemon does not need numpy.
- Runtime errors are re-raised as `SpeechEngineError` naming only the error type, because
  sherpa-onnx messages contain full model paths.

## Consequences

- On the development machine, Moonshine base decodes 6.6 seconds of speech in about 0.4
  seconds on two threads, and loads in about 1.3 seconds plus hash verification.
- English only for now; other languages are a manifest entry and a model choice away.
- Streaming recognition (text while the user is still speaking) is a later improvement; the
  `SpeechToText` interface does not change for it.
- A test against the real model runs when it has been downloaded (`-m real_models` with
  `ORVANE_DATA` set) and is skipped otherwise; `make check` does not download models.
