"""The CLI reports unconfirmed and undone actions in the words voice uses."""

from __future__ import annotations

import pytest

from orvane.action.reporting import NOTHING_TO_UNDO, UNCONFIRMED_MESSAGES
from orvane.action.types import Rollback
from orvane_cli.main import (
    _card_text,
    _print_stopped,
    _print_undo_list,
    _report,
    _report_cannot_undo,
    _report_held,
    _report_unconfirmed,
)


@pytest.mark.parametrize("rollback", list(Rollback))
def test_each_rollback_is_reported_with_its_message(
    rollback: Rollback, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exited:
        _report_unconfirmed({"kind": "unconfirmed", "tool": "files.move", "rollback": rollback})

    assert exited.value.code == 1
    assert capsys.readouterr().err.strip() == UNCONFIRMED_MESSAGES[rollback]


def test_an_unknown_rollback_is_reported_as_the_most_cautious_message(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        _report_unconfirmed({"kind": "unconfirmed", "rollback": "rewritten"})

    assert capsys.readouterr().err.strip() == UNCONFIRMED_MESSAGES[Rollback.NOT_POSSIBLE]


def test_every_rollback_has_a_message() -> None:
    assert set(UNCONFIRMED_MESSAGES) == set(Rollback)


@pytest.mark.parametrize(
    ("data", "said"),
    [
        ({"tool": None, "reversibility": None}, "There's nothing to undo."),
        ({"tool": "apps.open", "reversibility": "R0"}, "I can't close apps yet."),
        ({"tool": "system.type_text", "reversibility": "R3"}, "That can't be undone."),
        ({"tool": "files.move", "reversibility": "bogus"}, "I can't undo that yet."),
    ],
)
def test_nothing_undone_is_explained_and_exits_nonzero(
    data: dict[str, object], said: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exited:
        _report_cannot_undo({"kind": "cannot_undo", **data})

    assert exited.value.code == 1
    assert capsys.readouterr().err.strip() == said


def test_the_undo_list_shows_ids_and_marks_what_cannot_be_undone(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _print_undo_list(
        {
            "actions": [
                {
                    "action": "evt_2",
                    "tool": "apps.open",
                    "args": {"app_id": "x"},
                    "undoable": False,
                },
                {
                    "action": "evt_1",
                    "tool": "files.create_folder",
                    "args": {"path": "A"},
                    "undoable": True,
                },
                "not an action",
            ]
        }
    )

    assert capsys.readouterr().out.splitlines() == [
        'evt_2  apps.open {"app_id": "x"}  (cannot be undone)',
        'evt_1  files.create_folder {"path": "A"}',
    ]


def test_an_empty_undo_list_says_there_is_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    _print_undo_list({"actions": []})

    assert capsys.readouterr().out.strip() == NOTHING_TO_UNDO


@pytest.mark.parametrize(("seconds", "said"), [(10, "10 seconds"), ("ten", "0 seconds")])
def test_a_held_action_is_announced_with_its_countdown(
    seconds: object, said: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _report_held({"kind": "held", "tool": "files.delete", "seconds": seconds})

    assert said in capsys.readouterr().out


@pytest.mark.parametrize(
    ("data", "said"),
    [
        ({"cancelled": 0, "safe_mode": False}, "Stopped."),
        ({"cancelled": 1, "safe_mode": False}, "Stopped. I cancelled 1 waiting action."),
        ({"cancelled": 3, "safe_mode": False}, "Stopped. I cancelled 3 waiting actions."),
        ({"cancelled": 2, "safe_mode": True}, "Safe mode is on."),
        ({"cancelled": "x"}, "Stopped."),
    ],
)
def test_a_stop_is_reported_in_the_words_voice_uses(
    data: dict[str, object], said: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _print_stopped(data)

    assert capsys.readouterr().out.startswith(said)


CARD = {
    "approval": "apr_1",
    "summary": "Move ~/a.txt to ~/b.txt",
    "consequence": "You can undo this.",
    "factor": "ask",
}


def test_an_approval_card_reads_as_a_sentence() -> None:
    assert _card_text(CARD) == "apr_1  Move ~/a.txt to ~/b.txt. You can undo this. (needs a yes)"
    assert "code on the Orvane screen" in _card_text({**CARD, "factor": "code"})


@pytest.mark.parametrize(
    ("data", "said"),
    [
        ({"kind": "declined"}, "Declined; it will not run."),
        ({"kind": "action"}, "Done."),
        ({"kind": "held", "seconds": 10}, "That happens in 10 seconds."),
    ],
)
def test_a_decided_approval_is_reported(
    data: dict[str, object], said: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _report(data)

    assert capsys.readouterr().out.startswith(said)


@pytest.mark.parametrize(
    ("reason", "said"),
    [
        ("WrongCodeError", "That code does not match."),
        ("NoSuchApprovalError", "That approval is no longer waiting"),
        ("Unheard", "Not done: Unheard."),
    ],
)
def test_a_refused_approval_says_why_and_exits_nonzero(
    reason: str, said: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exited:
        _report({"kind": "denied", "reason": reason})

    assert exited.value.code == 1
    assert capsys.readouterr().err.startswith(said)
