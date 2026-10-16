"""The CLI reports unconfirmed actions in the words voice uses, and exits nonzero."""

from __future__ import annotations

import pytest

from orvane.action.reporting import UNCONFIRMED_MESSAGES
from orvane.action.types import Rollback
from orvane_cli.main import _report_unconfirmed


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
