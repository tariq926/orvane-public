"""Voice activity detection with Silero VAD on onnxruntime (ADR 0014).

The model reads 32 ms frames of 16 kHz audio and returns the probability that the frame holds
speech. It is recurrent: each call takes the previous call's state and the last 64 samples as
context, so one detector follows one stream, and `reset` starts a new one.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Final, Protocol, final

import numpy as np
import onnxruntime

from orvane.models.store import VerifiedModel
from orvane.voice.errors import SpeechEngineError
from orvane.voice.protocol import SAMPLE_BYTES, SAMPLE_RATE

SILERO_MODEL_ID: Final = "silero-vad-v6"
SILERO_FILE: Final = "silero_vad.onnx"
FRAME_SAMPLES: Final = 512
"""Samples per detection frame: what the model expects at 16 kHz."""
FRAME_BYTES: Final = FRAME_SAMPLES * SAMPLE_BYTES
FRAME_US: Final = FRAME_SAMPLES * 1_000_000 // SAMPLE_RATE
CONTEXT_SAMPLES: Final = 64
_STATE_SHAPE: Final = (2, 1, 128)
_FULL_SCALE: Final = 32768.0
_INPUTS: Final = frozenset({"input", "state", "sr"})

SessionFactory = Callable[[str, onnxruntime.SessionOptions], onnxruntime.InferenceSession]


def _cpu_session(path: str, options: onnxruntime.SessionOptions) -> onnxruntime.InferenceSession:
    return onnxruntime.InferenceSession(path, options, providers=["CPUExecutionProvider"])


class SpeechDetector(Protocol):
    """Scores frames of one audio stream for speech."""

    def probability(self, frame: bytes) -> float:
        """Return how likely `frame` (`FRAME_BYTES` of wire PCM) holds speech, from 0 to 1."""
        ...

    def reset(self) -> None:
        """Forget the stream so far; the next frame starts a new one."""
        ...


@final
class SileroVad:
    """Silero VAD through onnxruntime; the only code that calls into onnxruntime."""

    def __init__(self, session: onnxruntime.InferenceSession) -> None:
        """Score frames with a loaded Silero session."""
        self._session = session
        self._state = np.zeros(_STATE_SHAPE, dtype=np.float32)
        self._context = np.zeros((1, CONTEXT_SAMPLES), dtype=np.float32)
        self._rate = np.array(SAMPLE_RATE, dtype=np.int64)

    @classmethod
    def load(cls, model: VerifiedModel, *, factory: SessionFactory = _cpu_session) -> SileroVad:
        """Load the verified Silero model on one CPU thread; it needs no more.

        Args:
            model: The verified `silero-vad-v6` model.
            factory: Opens the onnxruntime session; replaced in tests.

        Raises:
            SpeechEngineError: `model` is not Silero, or onnxruntime could not load it.
        """
        if model.entry.id != SILERO_MODEL_ID:
            raise SpeechEngineError(f"voice activity detection needs {SILERO_MODEL_ID}")
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        failure: str | None = None
        session: onnxruntime.InferenceSession | None = None
        try:
            session = factory(str(model.path(SILERO_FILE)), options)
        except Exception as err:  # noqa: BLE001 - onnxruntime's load errors (InvalidProtobuf, NoSuchFile, ...) derive straight from Exception with no common base; any of them means no detector, reported by type only
            failure = type(err).__name__
        if session is None:
            raise SpeechEngineError(f"the voice activity model could not be loaded ({failure})")
        if {node.name for node in session.get_inputs()} != _INPUTS:
            raise SpeechEngineError("the voice activity model has unexpected inputs")
        return cls(session)

    def probability(self, frame: bytes) -> float:
        """Return the speech probability of one frame, advancing the stream.

        Raises:
            SpeechEngineError: `frame` is not one frame of whole samples, or the model's
                output is not a probability (NaN fails the range check too).
        """
        if len(frame) != FRAME_BYTES:
            raise SpeechEngineError("a detection frame must be exactly 512 samples")
        samples = np.frombuffer(frame, dtype="<i2").astype(np.float32) / _FULL_SCALE
        window = np.concatenate([self._context, samples[None, :]], axis=1)
        output, self._state = self._session.run(
            None, {"input": window, "state": self._state, "sr": self._rate}
        )
        self._context = window[:, -CONTEXT_SAMPLES:]
        probability = float(output[0, 0])
        if not 0.0 <= probability <= 1.0:
            raise SpeechEngineError("the voice activity model returned an invalid probability")
        return probability

    def reset(self) -> None:
        """Start a new stream: zero state and context."""
        self._state = np.zeros(_STATE_SHAPE, dtype=np.float32)
        self._context = np.zeros((1, CONTEXT_SAMPLES), dtype=np.float32)
