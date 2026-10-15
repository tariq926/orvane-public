# 0016: Push-to-talk and the stop key

**Status:** accepted (portal binding deferred)  
**Date:** 2026-10-16

## Context

Phase 2's exit criteria require push-to-talk conversation and a "stop" that works without any
model (`docs/sdlc.md`). With an always-open microphone, ambient speech (other people in the
room, TV) starts turns and can interrupt replies — observed during dogfood on the development
laptop. The state machine already accepts `ACTIVATE` and `STOP`; the protocol already has
`StopHeard`; the audio process never sent it.

The SDLC prefers xdg-desktop-portal GlobalShortcuts (hold and release, system-wide) over raw
keyboard grabbing. Terminals only deliver key-down characters, not releases, so a terminal
fallback must toggle rather than hold.

## Decision

- **Push-to-talk is the default** (`ORVANE_MIC_MODE=ptt`). Ambient voice activity does not
  start a turn. While a reply is playing, voice activity may still barge in so the user can
  interrupt without finding the key. `ORVANE_MIC_MODE=open` restores always-on VAD.
- **Talk key starts and ends the turn.** Press (or toggle on) sends `SpeechStarted` / `BargeIn`
  and streams microphone audio; release (or toggle off) sends `SpeechEnded`. Endpoint silence
  detection is not required for PTT turns.
- **Stop key** cancels local playback immediately and sends `StopHeard`; the daemon already
  maps that to `STOP` (cancel speech, reply and actions, close mic). No model is involved.
- **Terminal fallback now.** When `orvane-audio`'s stdin is a TTY: Space (or Enter) toggles
  talk; Esc stops. Works only while that terminal is focused. If neither a TTY nor (later) the
  portal is available and mode is PTT, the process falls back to open mic with a warning.
- **Follow-up window.** After a reply has played, ambient voice activity may start the
  next turn for 30 seconds without the talk key (blueprint feature 13), then PTT
  resumes. Stop clears the window.
- **Portal GlobalShortcuts next.** Preferred binding: hold Space to talk, Escape to stop,
  via `org.freedesktop.portal.GlobalShortcuts` (Activated / Deactivated). Deferred from this
  change because the BindShortcuts request/session dance needs a careful D-Bus client and a
  first-run dialog; the terminal path unblocks Phase 2 dogfood without grabbing the keyboard.

## Consequences

- Room noise no longer owns the conversation when PTT is active and keys are available.
- The user must press Space in the `orvane-audio` terminal to talk until the portal is wired;
  that is awkward when the HUD or another window is focused — the portal follow-up fixes it.
- Open-mic mode remains for the follow-up window (ADR to come) and for environments without
  shortcuts.
