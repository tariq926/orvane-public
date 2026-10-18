"""Voice turns through the daemon: real socket, real services, real Ledger, fake speech engines."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

import pytest
from fakes import FakeMonotonicClock
from fakes.daemon import OpenDaemon

from orvane.action.types import Rollback, ToolInvocation
from orvane.cognition.backend import StreamChunk
from orvane.cognition.messages import ToolCall
from orvane.glassbox.approvals import ApprovalCard, Factor
from orvane.kernel.events import Revealed
from orvane.kernel.risk import Reversibility, RiskTier
from orvane.voice.errors import VoiceUnavailableError
from orvane.voice.event_types import VOICE_TURN_EVENT_TYPE, VoiceTurnPayload
from orvane.voice.latency import Stage
from orvane.voice.ledger import VOICE_TURN_SPEC
from orvane.voice.ports import TurnOutcome
from orvane.voice.protocol import (
    AudioChunk,
    ReplyEnded,
    ReplyText,
    SpeechEnded,
    SpeechStarted,
    TranscriptFinal,
    decode_from_daemon,
    encode_frame,
)
from orvane.voice.transport import SOCKET_NAME, read_frame, voice_directory, write_frame
from orvane_daemon.composition import DaemonServices
from orvane_daemon.utterance import (
    Acted,
    CannotUndo,
    Denied,
    Held,
    NeedsApproval,
    NoMatch,
    Replied,
    Stopped,
    Unconfirmed,
    UtteranceOutcome,
)
from orvane_daemon.voice import (
    SPOKEN_DENIED,
    SPOKEN_DONE,
    SPOKEN_NEEDS_CONFIRMATION,
    SPOKEN_NO_MATCH,
    SpeechEngines,
    VoiceFrontEnd,
    spoken_reply,
    start_voice,
)

_TIMEOUT_S = 5.0
_MIC = b"\x01\x00" * 1600
_SPEECH = b"\x00\x00" * 160


class _Speech:
    """Hears a fixed transcript and records every sentence it is asked to say."""

    def __init__(self, transcript: str = "") -> None:
        self.transcript = transcript
        self.heard: list[bytes] = []
        self.said: list[str] = []

    async def transcribe(self, pcm: bytes) -> str:
        self.heard.append(pcm)
        return self.transcript

    async def synthesize(self, sentence: str) -> bytes:
        self.said.append(sentence)
        return _SPEECH

    def engines(self) -> SpeechEngines:
        return SpeechEngines(stt=self, tts=self)


StartVoice = Callable[[DaemonServices, _Speech], Awaitable[VoiceFrontEnd]]


@pytest.fixture
async def start(runtime_dir: Path) -> AsyncIterator[StartVoice]:
    """Starts voice in the private runtime directory, and stops it afterwards."""
    running: list[VoiceFrontEnd] = []

    async def start_one(services: DaemonServices, speech: _Speech) -> VoiceFrontEnd:
        voice = await start_voice(
            services,
            speech.engines(),
            environ={"XDG_RUNTIME_DIR": str(runtime_dir)},
            clock=FakeMonotonicClock(),
        )
        assert voice is not None
        running.append(voice)
        return voice

    yield start_one
    for voice in running:
        await voice.aclose()


@dataclass(frozen=True)
class _Reply:
    """What the daemon sent the audio process for one turn."""

    audio: bytes
    texts: list[TranscriptFinal | ReplyText]


async def _speak_one_turn(voice: VoiceFrontEnd) -> _Reply:
    """Act as the audio process for one turn; return the reply it was sent."""
    reader, writer = await asyncio.open_unix_connection(voice.server.path)
    try:
        for message in (
            SpeechStarted(turn=1),
            AudioChunk(turn=1, pcm=_MIC),
            SpeechEnded(turn=1, endpoint_us=120_000),
        ):
            await write_frame(writer, encode_frame(message))
        audio = b""
        texts: list[TranscriptFinal | ReplyText] = []
        while True:
            received = decode_from_daemon(*await asyncio.wait_for(read_frame(reader), _TIMEOUT_S))
            if received == ReplyEnded(turn=1):
                return _Reply(audio, texts)
            if isinstance(received, TranscriptFinal | ReplyText):
                texts.append(received)
                continue
            assert isinstance(received, AudioChunk)
            audio += received.pcm
    finally:
        writer.close()
        await writer.wait_closed()


async def _recorded_turn(services: DaemonServices) -> VoiceTurnPayload:
    """Wait for the session's `voice.turn` event and return its decrypted payload."""
    async with asyncio.timeout(_TIMEOUT_S):
        async for opened in services.bus.subscribe(session=services.session):
            if opened.record.event.type == VOICE_TURN_EVENT_TYPE:
                assert opened.record.event.actor == "user"
                assert opened.record.event.meta == {}
                assert isinstance(opened.content, Revealed)
                return VOICE_TURN_SPEC.parse_payload(opened.content.payload)
    raise AssertionError("the subscription ended without a voice.turn event")


def _stages(turn: VoiceTurnPayload) -> list[Stage]:
    return [step.stage for step in turn.stages]


# Whole turns over the socket


async def test_a_reflex_turn_is_answered_aloud_and_timed_in_the_ledger(
    open_daemon: OpenDaemon, start: StartVoice
) -> None:
    daemon = open_daemon()
    speech = _Speech("what time is it")
    voice = await start(daemon.services, speech)

    reply = await _speak_one_turn(voice)
    turn = await _recorded_turn(daemon.services)

    assert reply.audio == _SPEECH
    assert speech.heard == [_MIC]
    assert len(speech.said) == 1
    assert speech.said[0].startswith("It is ")
    assert reply.texts == [
        TranscriptFinal(turn=1, text="what time is it"),
        ReplyText(turn=1, text=speech.said[0]),
    ]
    assert turn.turn == 1
    assert turn.outcome is TurnOutcome.SPOKEN
    assert _stages(turn) == [Stage.TURN_ENDED, Stage.TRANSCRIBED, Stage.ROUTED, Stage.FIRST_AUDIO]
    assert turn.stages[0].elapsed_us == 120_000


async def test_a_model_turn_acts_through_policy_and_says_it_is_done(
    open_daemon: OpenDaemon, start: StartVoice
) -> None:
    call = ToolCall(name="files.create_folder", arguments={"path": "Voice Demo"})
    daemon = open_daemon(StreamChunk("", (call,)))
    speech = _Speech("please make a folder called Voice Demo")
    voice = await start(daemon.services, speech)

    await _speak_one_turn(voice)
    turn = await _recorded_turn(daemon.services)

    assert (daemon.home / "Voice Demo").is_dir()
    assert " ".join(speech.said) == SPOKEN_DONE
    assert _stages(turn) == list(Stage)


async def test_voice_cannot_confirm_a_tier_2_action_even_in_dev_mode(
    open_daemon: OpenDaemon, start: StartVoice
) -> None:
    move = {"source": "report.txt", "destination": "archive.txt"}
    daemon = open_daemon(StreamChunk("", (ToolCall(name="files.move", arguments=move),)))
    daemon.services.gateway.mode = daemon.services.modes.get("dev")
    (daemon.home / "report.txt").write_text("quarterly numbers", encoding="utf-8")
    speech = _Speech("move my report to the archive")
    voice = await start(daemon.services, speech)

    await _speak_one_turn(voice)
    turn = await _recorded_turn(daemon.services)

    assert " ".join(speech.said) == (
        "Move ~/report.txt to ~/archive.txt. You can undo this. "
        "To approve, type orvane approve, or say no."
    )
    assert turn.outcome is TurnOutcome.SPOKEN
    assert (daemon.home / "report.txt").is_file()
    assert not (daemon.home / "archive.txt").exists()
    # Policy allows the move with a confirmation; voice was missing only that.
    await daemon.services.gateway.execute(
        ToolInvocation("files.move", dict(move), confirmed=True), principal="user:hud"
    )
    assert (daemon.home / "archive.txt").is_file()


# Starting voice


async def test_without_speech_engines_voice_stays_off(
    open_daemon: OpenDaemon, runtime_dir: Path
) -> None:
    voice = await start_voice(
        open_daemon().services,
        None,
        environ={"XDG_RUNTIME_DIR": str(runtime_dir)},
        clock=FakeMonotonicClock(),
    )

    assert voice is None
    assert await asyncio.to_thread(os.listdir, runtime_dir) == []


async def test_without_a_runtime_dir_voice_stays_off_rather_than_using_tmp(
    open_daemon: OpenDaemon,
) -> None:
    voice = await start_voice(
        open_daemon().services, _Speech().engines(), environ={}, clock=FakeMonotonicClock()
    )

    assert voice is None


@pytest.fixture
def occupied_runtime_dir(runtime_dir: Path) -> Path:
    """A runtime directory whose socket path is taken by a regular file."""
    directory = runtime_dir / "orvane"
    directory.mkdir(mode=0o700)
    (directory / SOCKET_NAME).write_bytes(b"")
    return runtime_dir


async def test_an_unsafe_socket_path_leaves_voice_off_and_the_file_alone(
    open_daemon: OpenDaemon, occupied_runtime_dir: Path
) -> None:
    voice = await start_voice(
        open_daemon().services,
        _Speech().engines(),
        environ={"XDG_RUNTIME_DIR": str(occupied_runtime_dir)},
        clock=FakeMonotonicClock(),
    )

    assert voice is None
    assert (occupied_runtime_dir / "orvane" / SOCKET_NAME).is_file()


@pytest.mark.parametrize("environ", [{}, {"XDG_RUNTIME_DIR": ""}, {"XDG_RUNTIME_DIR": "run"}])
def test_the_socket_lives_only_in_an_absolute_runtime_dir(environ: dict[str, str]) -> None:
    with pytest.raises(VoiceUnavailableError):
        voice_directory(environ)


def test_the_socket_gets_its_own_directory_in_the_runtime_dir(runtime_dir: Path) -> None:
    assert voice_directory({"XDG_RUNTIME_DIR": str(runtime_dir)}) == runtime_dir / "orvane"


# What is said


@pytest.mark.parametrize(
    ("outcome", "said"),
    [
        (Replied("It is noon."), "It is noon."),
        (Acted(tool="files.create_folder", result={"path": "/home/u/x"}), SPOKEN_DONE),
        (NoMatch("no_intent"), SPOKEN_NO_MATCH),
        (
            Denied("ConfirmationRequiredError", needs_confirmation=True),
            SPOKEN_NEEDS_CONFIRMATION,
        ),
        (Denied("PolicyDeniedError"), SPOKEN_DENIED),
        (
            Unconfirmed("files.move", Rollback.ROLLED_BACK),
            "I couldn't confirm that worked, so I undid it.",
        ),
        (
            Unconfirmed("files.move", Rollback.AWAITING_UNDO),
            "I couldn't confirm that worked. Say undo that to reverse it.",
        ),
        (
            Unconfirmed("files.move", Rollback.FAILED),
            "I couldn't confirm that worked, and undoing it failed too.",
        ),
        (Unconfirmed("apps.open", Rollback.NOT_POSSIBLE), "I couldn't confirm that worked."),
        (CannotUndo(None, None), "There's nothing to undo."),
        (Held("files.delete", 10), "That happens in 10 seconds. Say undo to stop it."),
        (Stopped(0, safe_mode=False), "Stopped."),
        (Stopped(2, safe_mode=False), "Stopped. I cancelled 2 waiting actions."),
        (
            Stopped(0, safe_mode=True),
            "Safe mode is on. Everything is stopped. Type orvane resume to continue.",
        ),
        (
            Denied("SafeModeError"),
            "Safe mode is on, so I won't do that. Type orvane resume to continue.",
        ),
        (Denied("StoppedError"), "Stopped."),
        (
            CannotUndo("apps.open", Reversibility.REVERSIBLE),
            "Undo doesn't close apps. Say close and the app's name, and I'll close it.",
        ),
        (CannotUndo("system.type_text", Reversibility.IRREVERSIBLE), "That can't be undone."),
        (CannotUndo("files.move", Reversibility.REVERSIBLE), "I can't undo that yet."),
    ],
)
def test_outcomes_are_spoken_without_error_details(outcome: UtteranceOutcome, said: str) -> None:
    assert spoken_reply(outcome) == said


@pytest.mark.parametrize(
    ("factor", "ask"),
    [
        (Factor.ASK, "To approve, type orvane approve, or say no."),
        (Factor.CODE, "To approve, type orvane approve and the code on the Orvane screen."),
        (Factor.SYSTEM, "To approve, type orvane approve, then enter your password when asked."),
    ],
)
def test_a_waiting_approval_says_how_to_grant_it(factor: Factor, ask: str) -> None:
    card = ApprovalCard(
        approval="apr_1",
        tool="files.delete",
        risk=RiskTier.DESTRUCTIVE,
        reversibility=Reversibility.DELAYABLE,
        summary="Delete ~/a.txt for good",
        consequence="It waits 10 seconds in the Outbox, where undo cancels it.",
        factor=factor,
        expires_in_s=120,
    )

    assert spoken_reply(NeedsApproval(card)) == f"{card.summary}. {card.consequence} {ask}"
