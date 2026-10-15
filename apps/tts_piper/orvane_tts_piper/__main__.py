# SPDX-License-Identifier: GPL-3.0-or-later
"""Run the worker: `python -m orvane_tts_piper --model VOICE.onnx --config VOICE.onnx.json`."""

from orvane_tts_piper.worker import main

raise SystemExit(main())
