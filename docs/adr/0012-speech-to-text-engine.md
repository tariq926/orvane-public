# 0012: Speech to text runs Whisper (preferred) or Moonshine through sherpa-onnx

**Status:** accepted (amended 2026-10-16; amended by ADR 0030 on 2026-10-18: Whisper large-v3-turbo, opt-in, preferred when installed)  
**Date:** 2026-10-15

## Context

The voice session needs a `SpeechToText` (U18). The first candidate, faster-whisper, loads
CTranslate2 model files, a format AGENTS.md invariant 7 does not allow (GGUF, safetensors and
ONNX only). Changing the invariant to fit a library was rejected.

The engine must run locally on a CPU, load ONNX, have a permissive licence compatible with
Apache-2.0, and turn a short utterance into text within a usable end-of-speech to first-audio
budget. Dogfood showed Moonshine base alone mangles short commands and longer conversational
English (e.g. "firefox" → "fireworks"), which is not acceptable for "hear what I say clearly".

## Decision

- **Runtime:** sherpa-onnx (Apache-2.0), which runs ONNX speech models on onnxruntime. It
  ships no type information, so `typings/sherpa_onnx/__init__.pyi` types exactly the calls
  Orvane makes, and only `orvane.voice.speech_to_text` imports it.
- **Preferred finals model:** Whisper small.en int8 (MIT, OpenAI), pinned as
  `whisper-small-en-int8` in the model manifesto (ADR 0011). Clearer on both short commands and
  long sentences than Moonshine base on the development laptop.
- **Fallback:** Moonshine base English int8 (`moonshine-base-en-int8`) when Whisper is not
  downloaded, so a fresh install without the larger model still has voice.
- **Shape:** offline decoding of each whole turn once the audio process reports the end of
  speech. Decoding runs in a worker thread, one turn at a time. Wire PCM is peak-boosted when
  quiet and padded when very short before decode. Floats use the standard library (no numpy).
- Runtime errors are re-raised as `SpeechEngineError` naming only the error type, because
  sherpa-onnx messages contain full model paths.
- Live partials remain Zipformer streaming (ADR 0017); finals always use this offline path.

## Consequences

- Whisper small.en is larger and slower than Moonshine (~0.4 s → typically under ~1.5 s for a
  few seconds of speech on two CPU threads). Accuracy is preferred over the strict 800 ms
  target for finals; latency waterfalls still record the real cost.
- Download with `orvane models download whisper-small-en-int8` (~375 MB).
- English only for Whisper small.en; other languages are a later model choice.
- A test against the real model runs when it has been downloaded (`-m real_models` with
  `ORVANE_DATA` set) and is skipped otherwise; `make check` does not download models.
