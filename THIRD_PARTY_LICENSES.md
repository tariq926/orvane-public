# Third-party licences

Orvane is licensed under Apache-2.0. This file lists the third-party libraries and model
weights it depends on, with their licences. Model files are pinned in
`config/model-manifest.yaml` (ADR 0011).

## Python libraries

| Library | Licence | Used for |
|---|---|---|
| cryptography | Apache-2.0 OR BSD-3-Clause | Ledger encryption (ADR 0002) |
| keyring | MIT | OS keychain for the Ledger master key |
| pydantic | MIT | Boundary models |
| PyYAML | MIT | Configuration and manifests |
| httpx | BSD-3-Clause | Local model runtime and model downloads |
| sherpa-onnx, sherpa-onnx-core | Apache-2.0 (bundles onnxruntime, MIT) | Speech to text (ADR 0012) |

## The text to speech worker (`apps/tts_piper`, separately licensed)

The worker is a separate program, licensed GPL-3.0-or-later (see `apps/tts_piper/LICENSE`).
It talks to the Apache-2.0 daemon only through a pipe and is not part of the `orvane`
distribution (ADR 0013).

| Library | Licence | Used for |
|---|---|---|
| piper-tts | GPL-3.0-or-later (bundles espeak-ng, GPL-3.0-or-later) | Speech synthesis |
| onnxruntime | MIT | Running the voice |
| numpy | BSD-3-Clause | Resampling to 16 kHz |

## Model weights

| Model | Licence | Source | Used for |
|---|---|---|---|
| `moonshine-base-en-int8` | MIT (Useful Sensors) | [usefulsensors/moonshine](https://github.com/usefulsensors/moonshine), ONNX export by [k2-fsa/sherpa-onnx](https://huggingface.co/csukuangfj/sherpa-onnx-moonshine-base-en-int8) | Speech to text |
| `piper-en-us-ljspeech-medium` | MIT (rhasspy/piper-voices); trained on LJ Speech (public domain) | [rhasspy/piper-voices](https://huggingface.co/rhasspy/piper-voices/tree/main/en/en_US/ljspeech/medium) | Text to speech, in the worker |
