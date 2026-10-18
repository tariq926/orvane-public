# 0015: Live transcripts and reply text in the audio process's terminal

**Status:** accepted  
**Date:** 2026-10-15

## Context

Talking to Orvane gave no visual feedback: the user could not see what it heard until the
reply showed it had misheard, nor read the reply. The HUD (Tauri) does not exist yet, but the
audio process already runs in the user's terminal. The speech-to-text model (Moonshine, ADR
0012) is not a streaming model, but it is fast: on the development machine one second of
speech transcribes in about 70 ms and six seconds in about 520 ms.

## Decision

- **Pseudo-streaming by re-transcription.** While the user speaks, the daemon transcribes the
  turn's audio so far every 0.3 seconds, once at least a quarter second of new audio has
  arrived (`orvane.voice.live_transcript`). A pass starts only after the previous one ends, so
  slower hardware gets fewer updates instead of a backlog. The final transcript is still made
  once, from the whole turn, after it ends.
- **Transcriptions are serialized.** The session holds a lock around every transcription, and a
  cancelled one keeps the lock until its worker thread actually finishes, so a partial pass
  never runs alongside the final one on the same engine.
- **Three display messages, daemon to audio process.** `transcript_partial` (only when the text
  changes, only while listening), `transcript_final` (always, empty if nothing was said) and
  `reply_text` (each sentence, just before its audio, never for an abandoned reply). Text is at
  most 500 characters, keeping the end with an ellipsis if cut; with worst-case JSON escaping
  that stays inside the 4 KB control-frame limit. The audio process may not send them.
- **The audio process shows them, stale ones dropped.** A partial is shown for the turn being
  spoken or awaiting its reply; final and reply text only for the turn awaiting its reply. On a
  terminal the `you:` line is rewritten in place, trimmed to the width keeping the latest words;
  otherwise only final lines are written.
- **Display text is untrusted.** A reply can quote a web page or email, and a transcript is
  whatever the microphone heard. Every Unicode control and format character (category C) is
  removed before writing, so text cannot move the cursor, change the title, write to the
  clipboard or reorder itself with bidirectional overrides.
- **The terminal never blocks audio.** Rendered text goes through a bounded queue to a writer
  thread; when the terminal stops reading (paused, or a stuck pipe), new text is dropped with
  one warning instead of stalling capture and playback.

## Consequences

- What the user says is now on their screen, as typed text would be; it is still never logged,
  written to disk or sent anywhere but the local audio process over the same-user socket.
- Re-transcribing costs CPU while the user speaks, roughly the turn's length times 70 ms per
  second of audio every 0.3 s; the 30-second turn cap bounds it. A streaming recognizer would
  remove the cost and is the follow-up when one fits the model policy.
- Partial text can differ from the final transcript; only the final one is acted on.
- The terminal view is interim; the HUD will consume the same messages.
- When the terminal is wide enough, `orvane-audio` uses a split-screen session view: the
  sanitized conversation and status on the left, and the coloured portrait on the right, with
  the mouth driven by reply PCM loudness on the playback timeline. Structured logs go to a
  file while that view is open so IDE terminals that merge stderr cannot punch holes in the
  face. Narrow or non-TTY sessions keep the plain scrolling transcript.
