"""The worker loop: frames in, spoken frames out, failures contained to one sentence."""

from __future__ import annotations

import io
import subprocess
import sys
import types
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pytest
from numpy.typing import NDArray
from orvane_tts_piper import worker
from orvane_tts_piper.worker import (
    EXIT_LOAD_FAILED,
    EXIT_OK,
    EXIT_PROTOCOL,
    PiperSpeaker,
    serve,
)

from orvane.voice.errors import ProtocolError
from orvane.voice.protocol import SAMPLE_RATE
from orvane.voice.tts_pipe import (
    MAX_AUDIO_FRAME_BYTES,
    PipeKind,
    encode_pipe_frame,
    read_pipe_frame_from,
)


class _Speaker:
    """Says each character as one sample of its code point; refuses "fail"."""

    def speak(self, text: str) -> NDArray[np.int16]:
        if text == "fail":
            raise RuntimeError("cannot")
        return np.array([ord(char) for char in text], dtype=np.int16)


@dataclass(frozen=True)
class _Chunk:
    sample_rate: int
    audio_int16_array: NDArray[np.int16]


class _Voice:
    def __init__(self, *chunks: _Chunk) -> None:
        self.chunks = chunks
        self.said: list[str] = []

    def synthesize(self, text: str) -> Iterator[_Chunk]:
        self.said.append(text)
        yield from self.chunks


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


# The Piper speaker


def test_phrases_are_joined_and_resampled_to_the_wire_rate() -> None:
    phrase = np.zeros(2205, dtype=np.int16)
    voice = _Voice(_Chunk(22_050, phrase), _Chunk(22_050, phrase))

    spoken = PiperSpeaker(voice).speak("Two phrases. Here.")

    assert len(spoken) == 2 * 2205 * SAMPLE_RATE // 22_050
    assert voice.said == ["Two phrases. Here."]


def test_a_voice_already_at_the_wire_rate_is_unchanged() -> None:
    samples = np.arange(100, dtype=np.int16)

    spoken = PiperSpeaker(_Voice(_Chunk(SAMPLE_RATE, samples))).speak("x")

    assert np.array_equal(spoken, samples)


def test_nothing_to_say_is_empty_audio() -> None:
    assert len(PiperSpeaker(_Voice()).speak("")) == 0


def test_a_voice_that_changes_rate_mid_sentence_fails_the_sentence() -> None:
    samples = np.zeros(10, dtype=np.int16)
    voice = _Voice(_Chunk(22_050, samples), _Chunk(16_000, samples))

    with pytest.raises(ValueError, match="sample rate"):
        PiperSpeaker(voice).speak("x")


# The entry point


@pytest.fixture
def piper_pipes(monkeypatch: pytest.MonkeyPatch) -> tuple[io.BytesIO, io.BytesIO]:
    """The worker's stdin and frame output, without touching the test process's descriptors."""
    stdin, frames = io.BytesIO(), io.BytesIO()
    monkeypatch.setattr(worker, "_claim_stdout", lambda: frames)
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(stdin))
    return stdin, frames


def _fake_piper(monkeypatch: pytest.MonkeyPatch, load: Callable[[Path, Path], object]) -> None:
    """Make `from piper import PiperVoice` find a stand-in whose `load` is `load`."""
    voice_class = types.SimpleNamespace(load=load)
    monkeypatch.setitem(sys.modules, "piper", types.SimpleNamespace(PiperVoice=voice_class))


def test_main_loads_the_voice_and_serves_until_input_ends(
    monkeypatch: pytest.MonkeyPatch, piper_pipes: tuple[io.BytesIO, io.BytesIO]
) -> None:
    stdin, frames = piper_pipes
    stdin.write(encode_pipe_frame(PipeKind.SPEAK, b"hi"))
    stdin.seek(0)
    voice = _Voice(_Chunk(SAMPLE_RATE, np.ones(3, dtype=np.int16)))
    loaded: list[tuple[Path, Path]] = []
    _fake_piper(
        monkeypatch, lambda model, config_path: loaded.append((model, config_path)) or voice
    )

    status = worker.main(["--model", "/m/voice.onnx", "--config", "/m/voice.onnx.json"])

    assert status == EXIT_OK
    assert loaded == [(Path("/m/voice.onnx"), Path("/m/voice.onnx.json"))]
    assert [kind for kind, _ in _frames(frames.getvalue())] == [
        PipeKind.READY,
        PipeKind.AUDIO,
        PipeKind.END,
    ]


def test_main_without_a_loadable_voice_never_says_ready(
    monkeypatch: pytest.MonkeyPatch, piper_pipes: tuple[io.BytesIO, io.BytesIO]
) -> None:
    _, frames = piper_pipes

    def broken(model: Path, config_path: Path) -> object:
        raise FileNotFoundError(model)

    _fake_piper(monkeypatch, broken)

    status = worker.main(["--model", "/missing.onnx", "--config", "/missing.onnx.json"])

    assert status == EXIT_LOAD_FAILED
    assert frames.getvalue() == b""


def test_main_ends_on_a_protocol_violation(
    monkeypatch: pytest.MonkeyPatch, piper_pipes: tuple[io.BytesIO, io.BytesIO]
) -> None:
    stdin, _ = piper_pipes
    stdin.write(b"\xff\x00\x00\x00\x00")
    stdin.seek(0)
    _fake_piper(monkeypatch, lambda model, config_path: _Voice())

    assert worker.main(["--model", "/m.onnx", "--config", "/m.onnx.json"]) == EXIT_PROTOCOL


def test_stray_prints_go_to_stderr_and_only_frames_reach_stdout() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from orvane_tts_piper import worker; out = worker._claim_stdout(); "
            "print('stray', flush=True); out.write(b'frame'); out.flush()",
        ],
        capture_output=True,
        check=True,
        timeout=30,
    )

    assert result.stdout == b"frame"
    assert b"stray" in result.stderr
