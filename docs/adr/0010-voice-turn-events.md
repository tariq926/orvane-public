# 0010: Voice turns are recorded in the Ledger as `voice.turn`

**Status:** accepted  
**Date:** 2026-10-15

## Context

U18 sets an end-of-speech to first-audio budget of 800 ms and asks for a latency waterfall per
turn. The voice session already produces a `TurnRecord` (turn number, outcome, stage timings)
for every turn that reached the end of speech. It needs a durable home that later tooling
(the HUD's waterfall, regression tracking) can read, and that follows the Ledger's rules:
append-only, encrypted by data class, shredded with its session.

What a turn says is the user's speech. Timings and outcomes are less sensitive, but they still
show when the user spoke to the assistant.

## Decision

- A new event type, `voice.turn`, registered by `orvane.voice` (`VOICE_EVENT_SPECS`) and added
  to the daemon's registry next to the action events. Its golden lives in
  `tests/golden/voice/`.
- The payload holds the turn number, the outcome (`spoken`, `silent`, `abandoned`, `failed`)
  and the stages reached, in pipeline order, each with its elapsed microseconds. The first
  stage must be `turn_ended`, and stages strictly follow the pipeline; anything else is
  refused at append time.
- It never holds the transcript, the reply, audio, or error messages. Those stay in the action
  and model-call events that already govern them, or nowhere.
- Data class `personal`, so the payload is encrypted under the session key and shredded with
  it. `meta` is empty: nothing about a turn is readable without the key.
- Only `user` may be its actor: a turn is the user's own speech, recorded by the daemon on the
  user's behalf, and no model, skill or channel can claim one.
- Recording is best effort: a failed append is logged by error type and does not break the
  conversation, because the actions the turn caused are recorded by their own events.

## Consequences

- Latency over time can be measured from the Ledger, per session, without keeping anything
  that was said.
- Forgetting a session also forgets when the user talked to Orvane in it.
- Adding a stage later changes the payload's allowed values; older records stay valid because
  stages are only ever added after the existing ones.
