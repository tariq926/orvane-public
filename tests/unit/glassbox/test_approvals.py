"""Approvals: the exact previewed action, granted once, by the right factor, before it expires."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from orvane.action.previews import Preview
from orvane.action.registry import load_manifests
from orvane.action.types import ToolInvocation
from orvane.glassbox.approvals import (
    APPROVAL_TTL_S,
    CODE_FROM_TIER,
    MAX_CODE_ATTEMPTS,
    ApprovalBook,
    ApprovalCard,
    ApprovalRequest,
    Approver,
    Factor,
)
from orvane.glassbox.errors import (
    ApprovalExpiredError,
    NoSuchApprovalError,
    SecondFactorRequiredError,
    TypedApprovalRequiredError,
    WrongCodeError,
)

MANIFESTS = {m.id: m for m in load_manifests()}
MOVE = ToolInvocation("files.move", {"source": "a.txt", "destination": "b.txt"})
DELETE = ToolInvocation("files.delete", {"path": "thesis.pdf"})
PREVIEW = Preview(summary="Do the thing", consequence="You can undo this.")


@dataclass
class _Screen:
    """Stands in for the daemon terminal: remembers each code it was shown."""

    codes: list[str] = field(default_factory=list)

    def show(self, card: ApprovalCard, code: str) -> None:
        self.codes.append(code)


class _Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def screen() -> _Screen:
    return _Screen()


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
def book(screen: _Screen, clock: _Clock) -> ApprovalBook:
    return ApprovalBook(screen, clock=clock)


def _open(
    book: ApprovalBook, invocation: ToolInvocation, principal: str = "user:voice"
) -> ApprovalCard:
    return book.open(ApprovalRequest(invocation, MANIFESTS[invocation.tool], principal, PREVIEW))


def test_an_impactful_action_asks_and_shows_no_code(book: ApprovalBook, screen: _Screen) -> None:
    card = _open(book, MOVE)

    assert card.factor is Factor.ASK
    assert card.summary == "Do the thing"
    assert card.approval.startswith("apr_")
    assert card.expires_in_s == int(APPROVAL_TTL_S)
    assert screen.codes == []


def test_asking_is_granted_by_a_typed_yes(book: ApprovalBook) -> None:
    card = _open(book, MOVE)

    granted = book.take(card.approval, approver=Approver.TYPED)

    assert granted.invocation == ToolInvocation(MOVE.tool, MOVE.args, confirmed=True)
    assert granted.card == card


@pytest.mark.parametrize("invocation", [MOVE, DELETE])
def test_a_spoken_yes_never_grants_anything(
    book: ApprovalBook, screen: _Screen, invocation: ToolInvocation
) -> None:
    card = _open(book, invocation, principal="user:voice")
    code = screen.codes[-1] if screen.codes else None

    with pytest.raises(TypedApprovalRequiredError):
        book.take(card.approval, approver=Approver.VOICE, code=code)

    assert book.take(card.approval, approver=Approver.TYPED, code=code)


def test_a_destructive_action_needs_the_code_shown_on_screen(
    book: ApprovalBook, screen: _Screen
) -> None:
    card = _open(book, DELETE)

    assert card.factor is Factor.CODE
    assert len(screen.codes) == 1 and screen.codes[0].isdigit() and len(screen.codes[0]) == 6
    granted = book.take(card.approval, approver=Approver.TYPED, code=screen.codes[0])
    assert granted.invocation.confirmed


def test_an_irreversible_action_needs_the_code_whatever_its_tier(
    book: ApprovalBook, screen: _Screen
) -> None:
    typing = ToolInvocation("system.type_text", {"text": "hello"})
    assert MANIFESTS["system.type_text"].risk < CODE_FROM_TIER

    card = _open(book, typing)

    assert card.factor is Factor.CODE
    assert len(screen.codes) == 1
    with pytest.raises(SecondFactorRequiredError):
        book.take(card.approval, approver=Approver.TYPED)


def test_without_the_code_a_destructive_action_is_not_granted(
    book: ApprovalBook, screen: _Screen
) -> None:
    card = _open(book, DELETE)

    with pytest.raises(SecondFactorRequiredError):
        book.take(card.approval, approver=Approver.TYPED, code=None)

    assert book.take(card.approval, approver=Approver.TYPED, code=screen.codes[0])


def test_voice_never_grants_a_code_even_with_the_right_code(
    book: ApprovalBook, screen: _Screen
) -> None:
    card = _open(book, DELETE)

    with pytest.raises(TypedApprovalRequiredError):
        book.take(card.approval, approver=Approver.VOICE, code=screen.codes[0])


def test_wrong_codes_count_down_and_then_close_the_approval(
    book: ApprovalBook, screen: _Screen
) -> None:
    card = _open(book, DELETE)
    wrong = "000000" if screen.codes[0] != "000000" else "111111"

    for left in range(MAX_CODE_ATTEMPTS - 1, 0, -1):
        with pytest.raises(WrongCodeError) as caught:
            book.take(card.approval, approver=Approver.TYPED, code=wrong)
        assert caught.value.attempts_left == left
    with pytest.raises(WrongCodeError):
        book.take(card.approval, approver=Approver.TYPED, code=wrong)

    with pytest.raises(NoSuchApprovalError):
        book.take(card.approval, approver=Approver.TYPED, code=screen.codes[0])


def test_an_approval_expires(book: ApprovalBook, clock: _Clock) -> None:
    card = _open(book, MOVE)
    clock.now += APPROVAL_TTL_S + 1

    with pytest.raises(ApprovalExpiredError):
        book.take(card.approval, approver=Approver.TYPED)
    with pytest.raises(NoSuchApprovalError):
        book.take(card.approval, approver=Approver.TYPED)


def test_an_approval_is_granted_only_once(book: ApprovalBook) -> None:
    card = _open(book, MOVE)
    book.take(card.approval, approver=Approver.TYPED)

    with pytest.raises(NoSuchApprovalError):
        book.take(card.approval, approver=Approver.TYPED)


def test_declining_and_voiding_close_approvals(book: ApprovalBook) -> None:
    first, second, third = _open(book, MOVE), _open(book, MOVE), _open(book, DELETE)

    assert book.decline(first.approval) == first
    assert book.void_all() == (second, third)
    for card in (first, second, third):
        with pytest.raises(NoSuchApprovalError):
            book.take(card.approval, approver=Approver.TYPED)
    with pytest.raises(NoSuchApprovalError):
        book.decline("apr_unknown")


def test_the_latest_open_approval_of_a_principal_is_found(
    book: ApprovalBook, clock: _Clock
) -> None:
    _open(book, MOVE, principal="user:voice")
    newer = _open(book, MOVE, principal="user:voice")
    _open(book, MOVE, principal="user:local")

    assert book.latest(principal="user:voice") == newer
    clock.now += APPROVAL_TTL_S + 1
    assert book.latest(principal="user:voice") is None
    assert book.cards() == ()


def test_a_card_can_be_looked_at_while_open(book: ApprovalBook) -> None:
    card = _open(book, MOVE)

    assert book.peek(card.approval) == (card, None)
    book.decline(card.approval)
    assert book.peek(card.approval) is None


def test_the_code_appears_nowhere_but_the_screen(book: ApprovalBook, screen: _Screen) -> None:
    card = _open(book, DELETE)
    code = screen.codes[0]

    assert code not in repr(card)
    assert code not in repr(book)
    with pytest.raises(WrongCodeError) as caught:
        book.take(card.approval, approver=Approver.TYPED, code="x")
    assert code not in str(caught.value)


# The system password (polkit) as the strong factor


@pytest.fixture
def system_book(screen: _Screen, clock: _Clock) -> ApprovalBook:
    return ApprovalBook(screen, clock=clock, strong=Factor.SYSTEM)


def test_with_the_system_factor_a_destructive_action_shows_no_code(
    system_book: ApprovalBook, screen: _Screen
) -> None:
    card = _open(system_book, DELETE)

    assert card.factor is Factor.SYSTEM
    assert screen.codes == []


def test_the_system_factor_is_granted_only_after_authentication(
    system_book: ApprovalBook,
) -> None:
    card = _open(system_book, DELETE)

    with pytest.raises(SecondFactorRequiredError):
        system_book.take(card.approval, approver=Approver.TYPED)
    granted = system_book.take(card.approval, approver=Approver.TYPED, system_authenticated=True)

    assert granted.invocation.confirmed


def test_an_impactful_action_still_only_asks_with_the_system_factor(
    system_book: ApprovalBook,
) -> None:
    assert _open(system_book, MOVE).factor is Factor.ASK


def test_ready_checks_an_approval_without_granting_it(
    system_book: ApprovalBook, clock: _Clock
) -> None:
    card = _open(system_book, DELETE)

    with pytest.raises(TypedApprovalRequiredError):
        system_book.ready(card.approval, approver=Approver.VOICE)
    assert system_book.ready(card.approval, approver=Approver.TYPED) == card
    clock.now += APPROVAL_TTL_S + 1
    with pytest.raises(ApprovalExpiredError):
        system_book.ready(card.approval, approver=Approver.TYPED)
    with pytest.raises(NoSuchApprovalError):
        system_book.ready(card.approval, approver=Approver.TYPED)


def test_failed_authentications_count_down_and_then_close_the_approval(
    system_book: ApprovalBook,
) -> None:
    card = _open(system_book, DELETE)

    assert [system_book.not_authenticated(card.approval) for _ in range(MAX_CODE_ATTEMPTS)] == [
        *range(MAX_CODE_ATTEMPTS - 1, -1, -1)
    ]

    with pytest.raises(NoSuchApprovalError):
        system_book.ready(card.approval, approver=Approver.TYPED)


def test_only_a_code_or_the_system_password_can_be_the_strong_factor(screen: _Screen) -> None:
    with pytest.raises(ValueError, match="strong factor"):
        ApprovalBook(screen, strong=Factor.ASK)


# A click in Orvane's own approval window


def test_a_click_in_the_approval_window_grants_like_a_typed_yes(book: ApprovalBook) -> None:
    card = _open(book, MOVE)

    granted = book.take(card.approval, approver=Approver.DESKTOP)

    assert granted.invocation == ToolInvocation(MOVE.tool, MOVE.args, confirmed=True)


def test_a_click_never_replaces_the_system_password(system_book: ApprovalBook) -> None:
    card = _open(system_book, DELETE)

    with pytest.raises(SecondFactorRequiredError):
        system_book.take(card.approval, approver=Approver.DESKTOP)
    granted = system_book.take(card.approval, approver=Approver.DESKTOP, system_authenticated=True)

    assert granted.invocation.confirmed


def test_a_click_never_replaces_the_code_shown_on_screen(
    book: ApprovalBook, screen: _Screen
) -> None:
    card = _open(book, DELETE)

    with pytest.raises(SecondFactorRequiredError):
        book.take(card.approval, approver=Approver.DESKTOP)
    assert book.take(card.approval, approver=Approver.DESKTOP, code=screen.codes[-1])


@pytest.mark.parametrize("invocation", [MOVE, DELETE])
def test_voice_still_never_grants_anything_once_clicks_are_accepted(
    system_book: ApprovalBook, invocation: ToolInvocation
) -> None:
    card = _open(system_book, invocation)

    with pytest.raises(TypedApprovalRequiredError):
        system_book.take(card.approval, approver=Approver.VOICE, system_authenticated=True)
    with pytest.raises(TypedApprovalRequiredError):
        system_book.ready(card.approval, approver=Approver.VOICE)
