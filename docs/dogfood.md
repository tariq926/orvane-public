# Dogfood Log

Every annoyance or failure from daily use, one line each. Reviewed weekly; entries become issues or test cases (docs/sdlc.md Section 8).

Format: `- YYYY-MM-DD · what I tried · what happened · what I expected · issue/test link`

- 2026-10-16 · Phase 2 exit phrases via open mic / PTT (“turn the volume down”, “open Firefox”, “undo that”) · Moonshine mangled “firefox”→“fireworks”; `web_browser.firefox` gtk-launch failed; KDE GlobalShortcuts with bare Space stole typing; silent terminal (no ready banner / ORVANE_DATA mismatch) · Clear STT, Firefox launches, Meta+Space hold-to-talk, audible ready path · fixed in-tree (Whisper small.en, desktop launch resolve, portal Meta+chords, open-mic endpoint, ready banner); models verified under `$ORVANE_DATA` (whisper + zipformer + piper + silero)
- 2026-10-16 · Typed exit path (`orvane chat`) after daemon start · volume → 40; Firefox launched as `webbrowser.firefox`; `undo that` restored volume to 45 (launch may not be on the undo stack) · Same three phrases spoken end-to-end · re-run with live `orvane-audio` / Whisper when convenient; spoken STT was the original failure mode
- 2026-10-16 · Prefer `orvane-audio-rust` for Space/Esc · Capture/VAD/AEC/socket worked; no PTT HUD · Same ADR 0016 keys as Python · ported terminal + portal into `apps/audio_rust`; STT/TTS/dictate typing still Python dogfood path
- 2026-10-16 · Open-mic speech after the Whisper switch · heard words never said and mangled others · accurate transcripts, silence for noise · mic gain at max (Dmic0 +20 dB, source 150%, room −31 dBFS); STT boost uncapped so noise became words. Fixed: boost capped at 8x, rumble high-pass, Whisper filler/annotation filter, `voice.input_clipped` warning (tests in `tests/unit/voice/test_speech_to_text.py`); source lowered to 100%
