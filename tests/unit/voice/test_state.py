"""The voice state machine (blueprint section 9.3)."""

from __future__ import annotations

import pytest

from orvane.voice.state import Effect, VoiceInput, VoiceState, step

IDLE = VoiceState.IDLE
LISTENING = VoiceState.LISTENING
THINKING = VoiceState.THINKING
SPEAKING = VoiceState.SPEAKING


def test_a_full_turn_walks_idle_listening_thinking_speaking_idle() -> None:
    activated = step(IDLE, VoiceInput.ACTIVATE)
    ended = step(activated.after, VoiceInput.TURN_ENDED)
    speaking = step(ended.after, VoiceInput.FIRST_SENTENCE)
    finished = step(speaking.after, VoiceInput.REPLY_FINISHED)

    assert [activated.after, ended.after, speaking.after, finished.after] == [
        LISTENING,
        THINKING,
        SPEAKING,
        IDLE,
    ]
    assert activated.effects == (Effect.OPEN_MIC,)
    assert ended.effects == (Effect.SUBMIT_TURN,)
    assert speaking.effects == ()
    assert finished.effects == (Effect.CLOSE_MIC,)


def test_a_reply_with_nothing_to_say_returns_to_idle_from_thinking() -> None:
    transition = step(THINKING, VoiceInput.REPLY_FINISHED)

    assert transition.after is IDLE
    assert transition.effects == (Effect.CLOSE_MIC,)


def test_barge_in_while_speaking_cuts_speech_and_listens() -> None:
    transition = step(SPEAKING, VoiceInput.BARGE_IN)

    assert transition.after is LISTENING
    assert transition.effects == (Effect.CANCEL_SPEECH, Effect.CANCEL_REPLY)


def test_barge_in_while_thinking_abandons_the_reply_and_listens() -> None:
    transition = step(THINKING, VoiceInput.BARGE_IN)

    assert transition.after is LISTENING
    assert transition.effects == (Effect.CANCEL_REPLY,)


@pytest.mark.parametrize("state", list(VoiceState))
def test_stop_returns_to_idle_from_every_state_and_cancels_everything(state: VoiceState) -> None:
    transition = step(state, VoiceInput.STOP)

    assert transition.accepted
    assert transition.after is IDLE
    assert transition.effects == (
        Effect.CANCEL_SPEECH,
        Effect.CANCEL_REPLY,
        Effect.CANCEL_ACTIONS,
        Effect.CLOSE_MIC,
    )


def test_listening_times_out_to_idle() -> None:
    transition = step(LISTENING, VoiceInput.TIMEOUT)

    assert transition.after is IDLE
    assert transition.effects == (Effect.CLOSE_MIC,)


@pytest.mark.parametrize(
    ("state", "voice_input"),
    [
        (IDLE, VoiceInput.TURN_ENDED),
        (IDLE, VoiceInput.BARGE_IN),
        (IDLE, VoiceInput.REPLY_FINISHED),
        (LISTENING, VoiceInput.FIRST_SENTENCE),
        (LISTENING, VoiceInput.REPLY_FINISHED),
        (LISTENING, VoiceInput.ACTIVATE),
        (SPEAKING, VoiceInput.FIRST_SENTENCE),
        (THINKING, VoiceInput.TURN_ENDED),
    ],
)
def test_stale_or_out_of_place_inputs_are_ignored_without_effects(
    state: VoiceState, voice_input: VoiceInput
) -> None:
    transition = step(state, voice_input)

    assert not transition.accepted
    assert transition.after is state
    assert transition.effects == ()


def test_a_late_playback_report_after_barge_in_does_not_end_the_new_turn() -> None:
    listening = step(SPEAKING, VoiceInput.BARGE_IN).after

    late = step(listening, VoiceInput.REPLY_FINISHED)

    assert late.after is LISTENING
    assert not late.accepted


@pytest.mark.parametrize("state", list(VoiceState))
@pytest.mark.parametrize("voice_input", list(VoiceInput))
def test_every_input_is_defined_in_every_state(state: VoiceState, voice_input: VoiceInput) -> None:
    transition = step(state, voice_input)

    assert transition.before is state
    assert transition.accepted or transition.after is state
