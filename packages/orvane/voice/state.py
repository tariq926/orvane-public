"""The voice conversation state machine (blueprint section 9.3).

```
IDLE --activate--> LISTENING --turn end--> THINKING --first sentence--> SPEAKING
  ^                    ^                       |                           |
  |                    +-------barge-in--------+---------------------------+
  +------------- timeout / reply finished / "stop" ---------------------------+
```

`step` is a pure function: it decides the next state and the effects the caller must carry
out (open the microphone, cancel speech, ...), and performs none of them itself, so the whole
machine is tested without audio hardware.

Audio events race with the daemon: a "playback finished" report can arrive after a barge-in has
already started the next turn. An input that does not apply to the current state is therefore
*ignored* (the transition is marked not accepted and has no effects) rather than treated as an
error. "Stop" applies in every state and needs no model, so it always works.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Final


class VoiceState(StrEnum):
    """Where the conversation is."""

    IDLE = "idle"
    LISTENING = "listening"
    THINKING = "thinking"
    SPEAKING = "speaking"


class VoiceInput(StrEnum):
    """Something that happened which may move the conversation on."""

    ACTIVATE = "activate"
    """Push-to-talk, hotkey or wake word."""
    TURN_ENDED = "turn_ended"
    """The user finished speaking and a final transcript is ready."""
    FIRST_SENTENCE = "first_sentence"
    """The first sentence of the reply is ready to speak."""
    REPLY_FINISHED = "reply_finished"
    """The reply has been fully spoken, or there was nothing to say."""
    BARGE_IN = "barge_in"
    """The user started speaking over the assistant."""
    TIMEOUT = "timeout"
    """Nobody spoke while the microphone was open."""
    STOP = "stop"
    """The user said "stop" (or pressed the stop key); recognised without any model."""


class Effect(StrEnum):
    """Work the caller must do as a result of a transition, in the listed order."""

    OPEN_MIC = "open_mic"
    CLOSE_MIC = "close_mic"
    SUBMIT_TURN = "submit_turn"
    CANCEL_SPEECH = "cancel_speech"
    """Cut playback and drop every queued sentence."""
    CANCEL_REPLY = "cancel_reply"
    """Abandon generating the reply to the current turn."""
    CANCEL_ACTIONS = "cancel_actions"
    """Cancel running actions and everything waiting to run."""


@dataclass(frozen=True, slots=True)
class Transition:
    """The outcome of applying one input to one state.

    Attributes:
        before: The state the input was applied to.
        after: The resulting state; equal to `before` when the input was ignored.
        effects: Work the caller must do, in order; empty when the input was ignored.
        accepted: Whether the input applied to `before`.
    """

    before: VoiceState
    after: VoiceState
    effects: tuple[Effect, ...]
    accepted: bool


_STOP_EFFECTS: Final = (
    Effect.CANCEL_SPEECH,
    Effect.CANCEL_REPLY,
    Effect.CANCEL_ACTIONS,
    Effect.CLOSE_MIC,
)

_TABLE: Final[Mapping[tuple[VoiceState, VoiceInput], tuple[VoiceState, tuple[Effect, ...]]]] = (
    MappingProxyType(
        {
            (VoiceState.IDLE, VoiceInput.ACTIVATE): (VoiceState.LISTENING, (Effect.OPEN_MIC,)),
            (VoiceState.LISTENING, VoiceInput.TURN_ENDED): (
                VoiceState.THINKING,
                (Effect.SUBMIT_TURN,),
            ),
            (VoiceState.LISTENING, VoiceInput.TIMEOUT): (VoiceState.IDLE, (Effect.CLOSE_MIC,)),
            (VoiceState.THINKING, VoiceInput.FIRST_SENTENCE): (VoiceState.SPEAKING, ()),
            (VoiceState.THINKING, VoiceInput.REPLY_FINISHED): (
                VoiceState.IDLE,
                (Effect.CLOSE_MIC,),
            ),
            (VoiceState.THINKING, VoiceInput.BARGE_IN): (
                VoiceState.LISTENING,
                (Effect.CANCEL_REPLY,),
            ),
            (VoiceState.SPEAKING, VoiceInput.REPLY_FINISHED): (
                VoiceState.IDLE,
                (Effect.CLOSE_MIC,),
            ),
            (VoiceState.SPEAKING, VoiceInput.BARGE_IN): (
                VoiceState.LISTENING,
                (Effect.CANCEL_SPEECH, Effect.CANCEL_REPLY),
            ),
        }
        | {(state, VoiceInput.STOP): (VoiceState.IDLE, _STOP_EFFECTS) for state in VoiceState}
    )
)


def step(state: VoiceState, voice_input: VoiceInput) -> Transition:
    """Apply one input to the conversation state.

    Args:
        state: The current state.
        voice_input: What just happened.

    Returns:
        The transition to carry out. An input that does not apply to `state` yields a
        transition that is not accepted, leaves the state unchanged and has no effects.
    """
    entry = _TABLE.get((state, voice_input))
    if entry is None:
        return Transition(before=state, after=state, effects=(), accepted=False)
    after, effects = entry
    return Transition(before=state, after=after, effects=effects, accepted=True)
