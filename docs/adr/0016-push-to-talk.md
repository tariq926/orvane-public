# 0016: Push-to-talk and the stop key

**Status:** accepted  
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
- **Portal GlobalShortcuts first.** On Linux desktops that expose
  `org.freedesktop.portal.GlobalShortcuts`, the audio process creates a session and binds
  Meta+Space (talk), Meta+Esc (stop), and Meta+Shift+Space (dictate). Bare Space/Esc are
  not preferred: portals install them as desktop global accels that steal those keys from
  every other app (observed on KDE). Activated / Deactivated drive the client. The first
  run may show a portal permission dialog; until accepted, binding fails and the process
  falls back. Override with `ORVANE_SHORTCUTS=portal|terminal|auto` (default `auto`).
- **Terminal fallback.** When the portal is unavailable (or `ORVANE_SHORTCUTS=terminal`) and
  stdin is a TTY: Space (or Enter) toggles talk; Esc stops. Works only while that terminal is
  focused. If neither source is available and mode is PTT, the process falls back to open mic
  with a warning.
- **Follow-up window.** After a reply has played, ambient voice activity may start the
  next turn for 30 seconds without the talk key (blueprint feature 13), then PTT
  resumes. Stop clears the window.

## Consequences

- Room noise no longer owns the conversation when PTT is active and keys are available.
- Hold-to-talk works while the HUD or another window is focused, once the portal binding is
  accepted; terminals still toggle when the portal is missing.
- Open-mic mode remains for the follow-up window and for environments without shortcuts.
- jeepney is a direct dependency of the audio process for the D-Bus portal client (MIT; already
  pulled in transitively via keyring).
