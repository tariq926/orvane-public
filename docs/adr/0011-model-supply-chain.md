# 0011: Model files are hash-pinned in a manifest and verified before use

**Status:** accepted (amended by ADR 0031 on 2026-10-18: the `data` file format)  
**Date:** 2026-10-15

## Context

Real voice needs model files downloaded from the internet: speech to text now, text to speech
and speech detection next. Model files are large binaries, and some formats (pickle-based
checkpoints) run code when loaded. AGENTS.md invariant 7 allows only GGUF, safetensors and
ONNX, and U20 asks for hash-pinned, licence-tagged models.

## Decision

- `config/model-manifest.yaml` lists every model Orvane may load. Each file is pinned by
  relative path, HTTPS URL (pinned to an immutable revision), size, SHA-256 and format. Each
  model records the SPDX licence of its weights.
- The only formats are `onnx`, `gguf`, `safetensors` and `text` (tokenizers and
  configuration, at most 16 MiB). There is no value for pickle or any other executable format,
  so such a file cannot be listed. A file's suffix must match its format.
- Files live in `$ORVANE_DATA/models/<model id>/`. `ModelStore.verify` accepts a model only if
  every file:
  - is a regular file opened without following symlinks, in real directories;
  - is owned by the user and not writable by group or others, like its directories;
  - has exactly the pinned size and SHA-256;
  - begins like its format: ONNX's first `ModelProto` field, the GGUF magic, a plausible
    safetensors JSON header, or UTF-8 text without NUL bytes. A pickle or archive pinned by
    mistake is still refused.
- `orvane models download` streams each file into a private temporary file while hashing it,
  stops once it exceeds the pinned size, and moves it into place only if size and hash match.
  Every request, including each redirect, must be HTTPS. Files that already verify are not
  fetched again; altered or partial ones are replaced. `orvane models verify` re-checks.
- Errors name the model and file, never the store's absolute path or the URL.
- Model runtimes receive paths only from a `VerifiedModel`.

## Consequences

- Changing a model is a reviewed change to the manifest, and a tampered or corrupted file is
  refused instead of loaded.
- Verification hashes every byte, which costs about a second per few hundred megabytes when a
  model loads.
- The pins protect against corruption, other users and a compromised download path. A process
  running as the same user could still swap a file after it was verified; that user can
  already run arbitrary code.
- The manifest is not yet signed (U20 asks for that); signing comes with release packaging.
  The blueprint's `scripts/download_models.py` is the `orvane models download` command instead,
  so it ships with the installed package.
