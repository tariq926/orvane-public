# Pinning the runtime's models by digest (Phase 4, increment 4.6)

**Phase:** P4 Web · **Upgrades:** U20 · **ADR:** 0011, extended

## Why

The model manifest (ADR 0011) pins every file Orvane downloads, by size and SHA-256. The
models that plan and read run in Ollama instead, and are named by tag only:
`huihui_ai/qwen3-abliterated:4b-instruct-2507-q4_K_M`. An `ollama pull` or a tampered model
store can change the weights behind that name, and Orvane would never know. U20 asks for every
model to be pinned.

## Behaviour

**`orvane models pin`** asks the local Ollama (`/api/tags`, `/api/show`) about each model
`config/models.yaml` uses (the default and every tier's). It writes `config/runtime-pins.yaml`:

```yaml
version: 1
models:
  - name: huihui_ai/qwen3-abliterated:4b-instruct-2507-q4_K_M
    digest: sha256:826762c4…   # Ollama's manifest digest: it covers every layer
    license: Apache-2.0        # from the model's licence text, or "unknown"
```

It prints what changed, so a re-pin after an intended update is visible. A model that is
configured but not installed is reported and not pinned.

**The self-audit's `runtime_models` check runs at every start.** It reads the digests Ollama
reports now, which is a fast local call:
- **FAIL:** a configured model's digest differs from its pin. The weights changed under the
  same name. The fix is to re-pin if the update was intended.
- **WARN:** a configured model is not pinned, or its licence is not a known open licence.
- **SKIP:** Ollama cannot be reached.

**Licences** are recognised from the first lines of Ollama's licence text: Apache-2.0, MIT,
the Llama community licences, Gemma terms, Qwen, and the GPL family. Anything else is
`unknown`, which warns.

## Proof

- `tests/unit/models/test_runtime_pins.py`:
  - the pins file schema, refusing malformed digests and duplicate names;
  - which models are configured;
  - licence recognition;
  - writing pins and reporting changes.
- `tests/unit/glassbox/test_self_audit.py`: a changed digest fails; an unpinned model or an
  unknown licence warns; unreachable is skipped.
- `tests/unit/test_doctor_probes.py`: digests read from a fake Ollama through the egress gate.
- `tests/unit/test_cli_models_pin.py`: `orvane models pin` against a fake Ollama.

## Threat check (sdlc 6.2)

1. **Untrusted input:** Ollama's answers. It is local, but its model store is not Orvane's.
   Digests are validated as `sha256:` plus 64 hex characters, and licence text is only matched,
   never stored.
2. **New sink:** `config/runtime-pins.yaml`, written by a typed command. Config files are
   already protected by the self-audit.
3. **Worst case:** a swapped model fails the start-up audit instead of planning silently.
4. **Data class:** model names and digests only.
5. **Undo:** re-run `orvane models pin`, or restore the file.
