# Orvane

**Orvane operates your computer by voice and from your phone. It runs locally, it shows you everything before it acts, and it can undo almost anything.**

> Status: early development. Nothing here is usable yet. See [ROADMAP.md](ROADMAP.md).

## What it is

A local-first, voice-native, screen-aware assistant that listens, sees, acts, and can prove what it did.

- **Talk to it.** Full-duplex, interruptible voice that runs on your machine.
- **It sees your screen.** "What does this error mean? Fix it."
- **Message it from your phone.** Telegram and Gmail channels, with approval buttons.
- **Undo almost anything.** Reversible actions undo; sends wait in an Outbox you can cancel; irreversible actions are labeled before you approve.
- **Glass Box safety.** The model only proposes; a policy engine decides. Untrusted text (web pages, emails, screen content) never reaches the model that can act.

## The five promises

1. Nothing leaves your machine unless you enable a cloud, web or channel feature, and you can see when it does.
2. Nothing risky happens silently. Impactful actions are previewed; irreversible ones need a real second factor.
3. Undo is honest.
4. You can see everything it did, and make it forget.
5. Skills, channels and other agents only get what you grant.

## Development

Requires Python 3.11+, and [Ollama](https://ollama.com) for local models.

```bash
python3 -m venv .venv
source .venv/bin/activate
make install   # editable install plus pre-commit hooks
make check     # lint, format, types, tests with coverage, security scan
```

### Trying voice (Linux)

```bash
sudo apt install libportaudio2      # the microphone and speaker library
orvane models download whisper-small-en-int8 piper-en-us-ljspeech-medium silero-vad-v6
# optional streaming partials + Moonshine fallback:
# orvane models download zipformer-en-streaming-int8 moonshine-base-en-int8
# optional, most accurate recognizer (~1 GB, ~2 s slower per turn; used once installed, ADR 0030):
# orvane models download whisper-large-v3-turbo-int8
orvane-daemon                       # terminal 1: wait about 5 s for voice to load
orvane-audio                        # terminal 2: the microphone opens once connected
```

Push-to-talk is the default (ADR 0016). On desktops with xdg-desktop-portal GlobalShortcuts,
**hold Meta+Space** to talk and press **Meta+Esc** to stop (works while another window is
focused; the first run may ask permission). Otherwise, in the `orvane-audio` terminal,
**Space** toggles talk and **Esc** stops. The terminal shows what you are saying (`you: …`)
and the reply (`orvane: …`). You can also talk over a reply to interrupt it. Ctrl-C (or
closing the terminal) stops either process cleanly.

Force terminal keys: `ORVANE_SHORTCUTS=terminal orvane-audio`. Always-on listening:
`ORVANE_MIC_MODE=open orvane-audio` (skips portal GlobalShortcuts so Space keeps working for
typing). After a reply, you have about 30 seconds to speak again without the talk key.
Short action phrases ("open firefox", "volume down") hit the fast reflex path; long chatty
requests go through the model and feel slower.

Headphones are not needed: `orvane-audio` loads PipeWire's echo canceller while it runs, so
the reply coming out of the speakers does not interrupt itself, and unloads it on exit
(ADR 0014). Without PipeWire it warns and falls back to stricter interruption; then wear
headphones to talk over replies.

Tests that need the downloaded models: `pytest -m real_models` (with `ORVANE_DATA` set if
the models are not in `~/.local/share/orvane`).

- Design: [docs/blueprint.md](docs/blueprint.md)
- Process and phases: [docs/sdlc.md](docs/sdlc.md)
- Rules for every change, human or AI: [AGENTS.md](AGENTS.md)

## License

[Apache-2.0](LICENSE)
