"""The shared voice-worker loop: frames in, spoken frames out, failures kept to one sentence."""

from __future__ import annotations

import io
import subprocess
import sys

import numpy as np
import pytest
from numpy.typing import NDArray

from orvane.voice import tts_worker
from orvane.voice.errors import ProtocolError
from orvane.voice.tts_pipe import (
    MAX_AUDIO_FRAME_BYTES,
    PipeKind,
    encode_pipe_frame,
    read_pipe_frame_from,
)
from orvane.voice.tts_worker import EXIT_LOAD_FAILED, EXIT_OK, EXIT_PROTOCOL, run_worker, serve


class _Speaker:
    """Says each character as one sample of its code point; refuses "fail"."""

    def speak(self, text: str) -> NDArray[np.int16]:
        if text == "fail":
            raise RuntimeError("cannot")
        return np.array([ord(char) for char in text], dtype=np.int16)


def _requests(*sentences: str) -> io.BytesIO:
    return io.BytesIO(b"".join(encode_pipe_frame(PipeKind.SPEAK, s.encode()) for s in sentences))


def _frames(output: bytes) -> list[tuple[PipeKind, bytes]]:
    source = io.BytesIO(output)
    frames = []
    while (frame := read_pipe_frame_from(source)) is not None:
        frames.append(frame)
    return frames


def _served(source: io.BytesIO) -> list[tuple[PipeKind, bytes]]:
    sink = io.BytesIO()
    serve(_Speaker(), source, sink)
    return _frames(sink.getvalue())


# The loop


def test_the_worker_says_ready_then_answers_each_sentence() -> None:
    frames = _served(_requests("hi", ""))

    assert frames == [
        (PipeKind.READY, b""),
        (PipeKind.AUDIO, np.array([ord("h"), ord("i")], dtype="<i2").tobytes()),
        (PipeKind.END, b""),
        (PipeKind.END, b""),
    ]


def test_a_failed_sentence_is_reported_and_the_next_one_is_spoken() -> None:
    kinds = [kind for kind, _ in _served(_requests("fail", "ok"))]

    assert kinds == [PipeKind.READY, PipeKind.FAILED, PipeKind.AUDIO, PipeKind.END]


class _LongSpeaker:
    """Says anything as one frame's worth of samples plus one."""

    def speak(self, text: str) -> NDArray[np.int16]:
        return np.ones(MAX_AUDIO_FRAME_BYTES // 2 + 1, dtype=np.int16)


def test_long_audio_is_split_into_frames_the_daemon_accepts() -> None:
    sink = io.BytesIO()

    serve(_LongSpeaker(), _requests("A long sentence."), sink)

    frames = _frames(sink.getvalue())

    audio = [body for kind, body in frames if kind is PipeKind.AUDIO]
    assert [len(body) for body in audio] == [MAX_AUDIO_FRAME_BYTES, 2]
    assert frames[-1] == (PipeKind.END, b"")


def test_only_sentences_are_accepted() -> None:
    with pytest.raises(ProtocolError):
        _served(io.BytesIO(encode_pipe_frame(PipeKind.END)))


def test_a_sentence_must_be_utf8() -> None:
    with pytest.raises(ProtocolError):
        _served(io.BytesIO(encode_pipe_frame(PipeKind.SPEAK, b"\xff\xfe")))


def test_a_cut_short_request_is_a_protocol_error() -> None:
    with pytest.raises(ProtocolError):
        _served(io.BytesIO(encode_pipe_frame(PipeKind.SPEAK, b"hello")[:-2]))


# The entry point every worker shares


@pytest.fixture
def pipes(monkeypatch: pytest.MonkeyPatch) -> tuple[io.BytesIO, io.BytesIO]:
    """The worker's stdin and frame output, without touching the test process's descriptors."""
    stdin, frames = io.BytesIO(), io.BytesIO()
    monkeypatch.setattr(tts_worker, "claim_stdout", lambda: frames)
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(stdin))
    return stdin, frames


def test_a_loaded_voice_is_served_until_input_ends(pipes: tuple[io.BytesIO, io.BytesIO]) -> None:
    stdin, frames = pipes
    stdin.write(encode_pipe_frame(PipeKind.SPEAK, b"hi"))
    stdin.seek(0)

    assert run_worker(_Speaker) == EXIT_OK
    assert [kind for kind, _ in _frames(frames.getvalue())] == [
        PipeKind.READY,
        PipeKind.AUDIO,
        PipeKind.END,
    ]


def test_a_voice_that_will_not_load_never_says_ready(pipes: tuple[io.BytesIO, io.BytesIO]) -> None:
    _, frames = pipes

    def broken() -> _Speaker:
        raise FileNotFoundError("/missing/voice.onnx")

    assert run_worker(broken) == EXIT_LOAD_FAILED
    assert frames.getvalue() == b""


def test_a_protocol_violation_ends_the_worker(pipes: tuple[io.BytesIO, io.BytesIO]) -> None:
    stdin, _ = pipes
    stdin.write(b"\xff\x00\x00\x00\x00")
    stdin.seek(0)

    assert run_worker(_Speaker) == EXIT_PROTOCOL


def test_stray_prints_go_to_stderr_and_only_frames_reach_stdout() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from orvane.voice import tts_worker; out = tts_worker.claim_stdout(); "
            "print('stray', flush=True); out.write(b'frame'); out.flush()",
        ],
        capture_output=True,
        check=True,
        timeout=30,
    )

    assert result.stdout == b"frame"
    assert b"stray" in result.stderr
