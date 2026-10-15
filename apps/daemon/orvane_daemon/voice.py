"""The daemon's voice front end: the voice socket, one session, and spoken replies.

Transcripts go through `handle_utterance`, the same reflex, planner, policy and gateway path
typed text takes. The voice principal is a distinct, unprivileged user principal and nothing
here confirms anything, so a spoken request for a tier 2 or 3 action is refused with a
"confirm it on screen" reply (AGENTS.md invariant 8).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final, final

from orvane.common.clock import MonotonicClock
from orvane.common.log import get_logger
from orvane.kernel.writer import EventWriter
from orvane.voice.errors import TransportError, VoiceError
from orvane.voice.latency import StageMarker
from orvane.voice.ledger import LedgerTurnRecorder
from orvane.voice.ports import SpeechToText, TextToSpeech
from orvane.voice.session import VoiceEngines, VoiceSession
from orvane.voice.transport import VoiceSocketServer
from orvane_daemon.composition import DaemonServices
from orvane_daemon.utterance import (
    Acted,
    Denied,
    NoMatch,
    Replied,
    UtteranceOutcome,
    handle_utterance,
)

VOICE_PRINCIPAL: Final = "user:voice"
VOICE_LEDGER_ACTOR: Final = "user"
RUNTIME_DIR_VARIABLE: Final = "XDG_RUNTIME_DIR"
VOICE_DIRECTORY_NAME: Final = "orvane"

SPOKEN_DONE: Final = "Done."
SPOKEN_NO_MATCH: Final = "Sorry, I don't know how to help with that yet."
SPOKEN_NEEDS_CONFIRMATION: Final = (
    "That needs your confirmation, and I can't take it by voice. Please confirm it on screen."
)
SPOKEN_DENIED: Final = "Sorry, I can't do that."

_log = get_logger(__name__)


class VoiceUnavailableError(VoiceError):
    """The voice socket cannot be placed safely, so voice stays off."""


@dataclass(frozen=True, slots=True)
class SpeechEngines:
    """Transcription and synthesis, opened from verified models by `open_speech_engines`."""

    stt: SpeechToText
    tts: TextToSpeech


@final
class DaemonTurnResponder:
    """A `TurnResponder` that answers transcripts through the daemon's utterance path."""

    def __init__(self, services: DaemonServices) -> None:
        """Bind to the daemon's services; the session is read per turn, so it can change."""
        self._services = services

    async def respond(self, transcript: str, marker: StageMarker) -> str:
        """Carry out `transcript` and return what to say about it.

        Args:
            transcript: What the user said.
            marker: Receives the routing and first-model-text stages.

        Returns:
            Words to speak; refusals and failures are spoken, not raised.
        """
        outcome = await handle_utterance(
            self._services, transcript, principal=VOICE_PRINCIPAL, marker=marker
        )
        return spoken_reply(outcome)


def spoken_reply(outcome: UtteranceOutcome) -> str:
    """Return the words to speak for `outcome`; error details are never read aloud."""
    match outcome:
        case Replied(text=text):
            return text
        case Acted():
            return SPOKEN_DONE
        case NoMatch():
            return SPOKEN_NO_MATCH
        case Denied(needs_confirmation=True):
            return SPOKEN_NEEDS_CONFIRMATION
        case Denied():
            return SPOKEN_DENIED


def voice_directory(environ: Mapping[str, str]) -> Path:
    """Return the private directory for the voice socket.

    Only the per-user runtime directory is used: it is owned by the user, cleared at logout
    and never shared. There is deliberately no fallback to `/tmp`.

    Raises:
        VoiceUnavailableError: `XDG_RUNTIME_DIR` is unset, empty or not absolute.
    """
    runtime = environ.get(RUNTIME_DIR_VARIABLE, "")
    if not runtime or not Path(runtime).is_absolute():
        raise VoiceUnavailableError("XDG_RUNTIME_DIR is not an absolute path")
    return Path(runtime) / VOICE_DIRECTORY_NAME


@final
class VoiceFrontEnd:
    """Owns the voice session and the socket that serves it."""

    def __init__(self, session: VoiceSession, server: VoiceSocketServer) -> None:
        """Pair a session with the server that hands it connections."""
        self.session = session
        self.server = server

    async def aclose(self) -> None:
        """Stop listening, drop the audio process, then cancel turns still running."""
        await self.server.stop()
        await self.session.aclose()


def build_voice(
    services: DaemonServices,
    speech: SpeechEngines,
    *,
    directory: Path,
    clock: MonotonicClock,
) -> VoiceFrontEnd:
    """Assemble the session and socket server; nothing is started or touched yet."""
    recorder = LedgerTurnRecorder(
        EventWriter(services.bus, actor=VOICE_LEDGER_ACTOR),
        session=lambda: services.session,
    )
    engines = VoiceEngines(
        stt=speech.stt,
        tts=speech.tts,
        responder=DaemonTurnResponder(services),
        recorder=recorder,
    )
    session = VoiceSession(engines, clock)
    return VoiceFrontEnd(session, VoiceSocketServer(directory, session.serve))


async def start_voice(
    services: DaemonServices,
    speech: SpeechEngines | None,
    *,
    environ: Mapping[str, str],
    clock: MonotonicClock,
) -> VoiceFrontEnd | None:
    """Start voice if it can run safely; otherwise log why and leave it off.

    Voice is optional, so being unable to start it does not stop the daemon, but the reason
    is always logged as `voice.disabled`.

    Returns:
        The running front end, or None when voice is disabled.
    """
    if speech is None:
        _log.info("voice.disabled", reason="no_speech_engines")
        return None
    try:
        directory = voice_directory(environ)
        voice = build_voice(services, speech, directory=directory, clock=clock)
        await voice.server.start()
    except (VoiceUnavailableError, TransportError) as err:
        _log.warning("voice.disabled", reason=type(err).__name__)
        return None
    _log.info("voice.started")
    return voice
