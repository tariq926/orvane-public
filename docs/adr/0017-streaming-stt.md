# 0017: Streaming Zipformer for live transcript partials

**Status:** accepted  
**Date:** 2026-10-16

## Context

Live transcripts (ADR 0015) re-transcribed the whole turn with Moonshine on every partial
pass. That cost grows with turn length. Phase 2 requires streaming recognition for partials
while keeping Moonshine's accuracy for the final transcript that is acted on (ADR 0012).

## Decision

- **Two models.** Moonshine (offline) remains the sole source of the final transcript.
  A pinned streaming Zipformer transducer (`zipformer-en-streaming-int8`, Apache-2.0) drives
  live `transcript_partial` messages via sherpa-onnx `OnlineRecognizer`.
- **Feed, do not re-decode.** While the user speaks, new PCM is accepted into one online
  stream; `get_result` is read whenever it changes. No full-buffer re-transcription for
  display.
- **Optional.** If the streaming model is missing, partials fall back to ADR 0015
  re-transcription and log `voice.partials_mode=retranscribe`. Finals are unaffected.
- **Endpoint hint.** The online recognizer's `is_endpoint` feeds the semantic turn detector
  (incomplete-phrase hold) used by the audio process when open-mic ending is sensitive.

## Consequences

- Partials can differ from the final Moonshine transcript more often; only the final is acted
  on (unchanged).
- `orvane models download zipformer-en-streaming-int8` is needed for streaming partials.
- sherpa-onnx online APIs are typed in `typings/sherpa_onnx` beside the offline ones.
