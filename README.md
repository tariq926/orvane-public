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
orvane models download moonshine-base-en-int8 piper-en-us-ljspeech-medium silero-vad-v6
orvane-daemon                       # terminal 1: wait about 5 s for voice to load
orvane-audio                        # terminal 2: the microphone opens once connected
```

Wear headphones, say "What time is it?" and pause; the reply is spoken back. Talk over a
reply to interrupt it. Ctrl-C stops either process cleanly.

Without headphones the speakers leak into the microphone, so interrupting needs louder,
longer speech. PipeWire's echo canceller removes the leak; Orvane uses it when it exists
(ADR 0014). Load it, then restart `orvane-audio`; unload it with `pactl unload-module` and
the number the first command prints:

```bash
pactl load-module module-echo-cancel aec_method=webrtc \
  source_name=echo-cancel-source sink_name=echo-cancel-sink
```

Tests that need the downloaded models: `pytest -m real_models` (with `ORVANE_DATA` set if
the models are not in `~/.local/share/orvane`).

- Design: [docs/blueprint.md](docs/blueprint.md)
- Process and phases: [docs/sdlc.md](docs/sdlc.md)
- Rules for every change, human or AI: [AGENTS.md](AGENTS.md)

## License

[Apache-2.0](LICENSE)
