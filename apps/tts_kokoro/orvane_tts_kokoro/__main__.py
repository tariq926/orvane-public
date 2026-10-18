# SPDX-License-Identifier: GPL-3.0-or-later
"""Run the worker: `python -m orvane_tts_kokoro --model MODEL.onnx --voices VOICES.bin ...`."""

from orvane_tts_kokoro.worker import main

raise SystemExit(main())
