"""The daemon's voice front end: the voice socket, one session, and spoken replies.

Transcripts go through `handle_utterance`, the same reflex, planner, policy and gateway path
typed text takes. The voice principal is a distinct, unprivileged user principal and nothing
here confirms anything, so a spoken request for a tier 2 or 3 action is refused with a
"confirm it on screen" reply (AGENTS.md invariant 8).
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Final, final

from orvane.action.reporting import (
    SAFE_MODE_REFUSAL,
    STOPPED,
    cannot_undo_message,
    held_message,
    stopped_message,
    unconfirmed_message,
)
from orvane.common.clock import MonotonicClock
from orvane.common.log import get_logger
from orvane.common.secrets_shield import SPOKEN_SECRET, shield
from orvane.glassbox.approvals import Factor
from orvane.glassbox.safety import StopSource
from orvane.kernel.writer import EventWriter
from orvane.voice.errors import TransportError, VoiceUnavailableError
from orvane.voice.latency import StageMarker
from orvane.voice.ledger import LedgerTurnRecorder
from orvane.voice.ports import SpeechToText, TextToSpeech
from orvane.voice.sentences import split_sentences
from orvane.voice.session import VoiceEngines, VoiceSession
from orvane.voice.streaming_stt import OnlineEngine
from orvane.voice.transport import VoiceSocketServer, voice_directory
from orvane_daemon.composition import DaemonServices
from orvane_daemon.utterance import (
    VOICE_PRINCIPAL,
    Acted,
    CannotUndo,
    Declined,
    Denied,
    Held,
    NeedsApproval,
    NoMatch,
    Replied,
    Stopped,
    Unconfirmed,
    UtteranceOutcome,
    stream_utterance,
)

VOICE_LEDGER_ACTOR: Final = "user"

SPOKEN_DONE: Final = "Done."
SPOKEN_NO_MATCH: Final = "Sorry, I don't know how to help with that yet."
SPOKEN_NEEDS_CONFIRMATION: Final = (
    "That needs your confirmation, and I can't take it by voice. Please confirm it on screen."
)
SPOKEN_DENIED: Final = "Sorry, I can't do that."
SPOKEN_ASK_YES: Final = "To approve, type orvane approve, or say no."
SPOKEN_ASK_CODE: Final = "To approve, type orvane approve and the code on the Orvane screen."
SPOKEN_ASK_SYSTEM: Final = "To approve, type orvane approve, then enter your password when asked."
SPOKEN_ASK_WINDOW: Final = "I've opened a window for it: click Approve or Decline."
SPOKEN_ASK_WINDOW_SYSTEM: Final = (
    "I've opened a window for it: click Approve, then enter your password when asked."
)
SPOKEN_DECLINED: Final = "Okay, I won't."
_SPOKEN_REFUSALS: Final = MappingProxyType(
    {
        "SafeModeError": SAFE_MODE_REFUSAL,
        "StoppedError": STOPPED,
        "SecondFactorRequiredError": (
            "That needs the code on the Orvane screen. Type orvane approve to give it."
        ),
        "NoSuchApprovalError": "There's nothing waiting for a yes.",
        "InvalidArgumentsError": "I can't do that: it reaches outside what I'm allowed to touch.",
        "ProtectedPathError": "I won't delete that. It's protected.",
        "NotOpenedByOrvaneError": (
            "I didn't open that, so I won't close it. I only close apps I opened."
        ),
        "CloseUnavailableError": "I can't close apps politely on this desktop, so I left it open.",
        "FlowDeniedError": "I won't do that. Part of it came from something you didn't write.",
        "UnknownHandleError": "I won't do that. It referred to something I wasn't given.",
        "HandleInterpolationError": "I won't do that. Outside content was mixed into it.",
        "CannotHoldError": "I didn't delete it: I couldn't keep it safe for undo there.",
        "TypedApprovalRequiredError": (
            "I can't take a yes by voice. Type orvane approve to approve it."
        ),
        "ApprovalExpiredError": "That waited too long, so I didn't do it. Please ask again.",
    }
)
"""Refusals named by their error type that are worth explaining; the rest are just refused."""

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class SpeechEngines:
    """Transcription and synthesis, opened from verified models by `open_speech_engines`."""

    stt: SpeechToText
    tts: TextToSpeech
    streaming: OnlineEngine | None = None


@final
class DaemonTurnResponder:
    """A `TurnResponder` that answers transcripts through the daemon's utterance path."""

    def __init__(self, services: DaemonServices) -> None:
        """Bind to the daemon's services; the session is read per turn, so it can change."""
        self._services = services

    async def stream(self, transcript: str, marker: StageMarker) -> AsyncIterator[str]:
        """Carry out `transcript` and yield sentences as soon as each is ready.

        Every sentence passes the Secrets Shield here, the one way to the speaker, so a secret
        in a reply (a model echoing a password, say) is never read aloud.
        """
        async for sentence in stream_spoken(self._services, transcript, marker):
            yield shield(sentence, replacement=SPOKEN_SECRET)


async def stream_spoken(
    services: DaemonServices, transcript: str, marker: StageMarker
) -> AsyncIterator[str]:
    """Yield words to speak for `transcript`, sentence by sentence.

    Model text is streamed: each sentence is yielded when its end punctuation arrives so
    synthesis can start before the model finishes. Tool and reflex outcomes yield their
    spoken form once, after the action or match completes.
    """
    spoken_from_model = False
    async for item in stream_utterance(
        services, transcript, principal=VOICE_PRINCIPAL, marker=marker
    ):
        if isinstance(item, str):
            spoken_from_model = True
            yield item
            continue
        match item:
            case Replied(text=text) if not spoken_from_model:
                for sentence in split_sentences(text):
                    yield sentence
            case (
                Acted()
                | Held()
                | Stopped()
                | NeedsApproval()
                | Declined()
                | Denied()
                | NoMatch()
                | Replied()
                | Unconfirmed()
                | CannotUndo()
            ):
                if not spoken_from_model:
                    for sentence in split_sentences(spoken_reply(item)):
                        yield sentence


def spoken_reply(outcome: UtteranceOutcome) -> str:
    """Return the words to speak for `outcome`; error details are never read aloud."""
    match outcome:
        case Replied(text=text):
            return text
        case Acted() | Held() | Stopped():
            return _done(outcome)
        case NoMatch():
            return SPOKEN_NO_MATCH
        case Denied(reason=reason, needs_confirmation=needs_confirmation):
            return _refused(reason, needs_confirmation=needs_confirmation)
        case Unconfirmed() | CannotUndo():
            return _not_done(outcome)
        case NeedsApproval() | Declined():
            return _approval(outcome)


def _done(outcome: Acted | Held | Stopped) -> str:
    """The words for something that happened: done, waiting in the Outbox, or stopped."""
    match outcome:
        case Acted():
            return SPOKEN_DONE
        case Held(seconds=seconds):
            return held_message(seconds)
        case Stopped(cancelled=cancelled, safe_mode=safe_mode):
            return stopped_message(cancelled, safe_mode=safe_mode)


def _refused(reason: str, *, needs_confirmation: bool) -> str:
    """The words for a refusal: why, when the reason is one the user can act on."""
    if needs_confirmation:
        return SPOKEN_NEEDS_CONFIRMATION
    return _SPOKEN_REFUSALS.get(reason, SPOKEN_DENIED)


def _approval(outcome: NeedsApproval | Declined) -> str:
    """The words for a preview waiting for a yes, or one refused."""
    if isinstance(outcome, Declined):
        return SPOKEN_DECLINED
    card = outcome.card
    if outcome.window:
        ask = SPOKEN_ASK_WINDOW_SYSTEM if card.factor is Factor.SYSTEM else SPOKEN_ASK_WINDOW
    else:
        ask = {Factor.ASK: SPOKEN_ASK_YES, Factor.CODE: SPOKEN_ASK_CODE}.get(
            card.factor, SPOKEN_ASK_SYSTEM
        )
    return f"{card.summary}. {card.consequence} {ask}"


def _not_done(outcome: Unconfirmed | CannotUndo) -> str:
    """The words for an action that ran but was not confirmed, or an undo that did not run."""
    if isinstance(outcome, Unconfirmed):
        return unconfirmed_message(outcome.rollback)
    return cannot_undo_message(outcome.tool, outcome.reversibility)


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

    async def stop_key() -> None:
        await services.kill_switch.stop(StopSource.KEY)

    engines = VoiceEngines(
        stt=speech.stt,
        tts=speech.tts,
        responder=DaemonTurnResponder(services),
        recorder=recorder,
        streaming=speech.streaming,
        halt=stop_key,
    )
    session = VoiceSession(engines, clock)

    async def silence(source: StopSource) -> None:
        # A spoken stop is the current turn, and a key stop already went quiet: only a stop
        # from elsewhere (typed) still has speech to cut.
        if source is StopSource.TYPED:
            await session.stop()

    services.kill_switch.add_listener(silence)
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
