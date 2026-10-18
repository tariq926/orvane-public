"""Approvals: preview cards the user grants, by a factor that fits the tier (blueprint 13.4).

When policy says an action needs confirmation, the gateway opens an approval for the exact
invocation and answers with its card. Granting it needs only the approval's id, so what runs is
what was previewed, and:

- **Ask** (tier 2): a typed grant.
- **Code** (tier 3): a typed grant carrying the six-digit code shown on the Orvane screen
  through `CodeDisplay`. The code is never returned, logged, recorded or spoken, so whoever can
  ask for an action (a model, a channel, an API client) cannot also approve it. Three wrong codes
  close the approval.

Voice never grants anything, at any tier: a television, another person or a replayed recording
can say "yes" as well as the user can. Voice can ask for an action and decline one.

Approvals live in memory for two minutes; a restart, a stop or a panic closes them all.
"""

from __future__ import annotations

import hmac
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Annotated, Final, Protocol, final

from pydantic import BaseModel, BeforeValidator, ConfigDict

from orvane.action.event_types import ToolIdField
from orvane.action.manifest import ToolManifest
from orvane.action.previews import Preview
from orvane.action.types import ToolInvocation
from orvane.glassbox.errors import (
    ApprovalExpiredError,
    NoSuchApprovalError,
    SecondFactorRequiredError,
    TypedApprovalRequiredError,
    WrongCodeError,
)
from orvane.kernel.data_classes import DataClass
from orvane.kernel.event_types import Empty
from orvane.kernel.events import EventDraft, EventId, SessionId
from orvane.kernel.registry import EventSpec
from orvane.kernel.risk import Reversibility, RiskTier

APPROVAL_TTL_S: Final = 120.0
MAX_CODE_ATTEMPTS: Final = 3
CODE_DIGITS: Final = 6
CODE_FROM_TIER: Final = RiskTier.DESTRUCTIVE
APPROVAL_REQUESTED_EVENT_TYPE: Final = "approval.requested"
APPROVAL_DECIDED_EVENT_TYPE: Final = "approval.decided"


class Factor(StrEnum):
    """What it takes to grant an approval."""

    ASK = "ask"
    """A typed yes."""
    CODE = "code"
    """The code shown on the Orvane screen, typed."""
    SYSTEM = "system"
    """A typed yes, then the user's system password in the desktop's polkit dialog."""


STRONG_FACTORS: Final = frozenset({Factor.CODE, Factor.SYSTEM})
"""What tier 3 and irreversible actions may be granted by."""


class Approver(StrEnum):
    """How a grant arrives: typed or clicked are accepted, spoken never is."""

    TYPED = "typed"
    VOICE = "voice"
    DESKTOP = "desktop"
    """A click on Approve in Orvane's own approval window, which shows the card. It is a
    deliberate act at the computer, like typing; it never supplies the code or the system
    password, which a strong factor still needs."""


ACCEPTED_APPROVERS: Final = frozenset({Approver.TYPED, Approver.DESKTOP})
"""Grants that can only come from someone at the computer; a spoken yes is never one."""


class Decision(StrEnum):
    """How an approval ended, as the Ledger records it."""

    APPROVED = "approved"
    DECLINED = "declined"
    EXPIRED = "expired"
    WRONG_CODE = "wrong_code"
    NOT_AUTHENTICATED = "not_authenticated"
    VOIDED = "voided"


@dataclass(frozen=True, slots=True)
class ApprovalCard:
    """The preview card for one approval: everything the user sees, and never the code.

    Attributes:
        approval: The id to grant or decline it by.
        tool: The tool that will run.
        risk: Its tier.
        reversibility: Its class.
        summary: What will happen.
        consequence: How reversible it is.
        factor: What granting it takes.
        expires_in_s: Seconds it stays open from when it was asked for.
    """

    approval: str
    tool: str
    risk: RiskTier
    reversibility: Reversibility
    summary: str
    consequence: str
    factor: Factor
    expires_in_s: int


@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    """What an approval is opened for.

    Attributes:
        invocation: Exactly what will run once granted.
        manifest: Its tool, for the tier, class and id on the card.
        principal: Who asked.
        preview: What the card says.
        cause: The request it came from, for Explain-Why.
        require_code: Ask for the code even below tier 3 (a large spend).
    """

    invocation: ToolInvocation
    manifest: ToolManifest
    principal: str
    preview: Preview
    cause: EventId | None = None
    require_code: bool = False


@dataclass(frozen=True, slots=True)
class Granted:
    """An approval that was granted: the exact invocation to run, now confirmed.

    Attributes:
        invocation: What runs.
        card: What the user saw.
        cause: The request it came from, so the action still points back to it.
    """

    invocation: ToolInvocation
    card: ApprovalCard
    cause: EventId | None


class CodeDisplay(Protocol):
    """Shows a tier 3 approval's code on a screen the user is at, and nowhere else."""

    def show(self, card: ApprovalCard, code: str) -> None:
        """Show `card` with `code`; it must never be logged or sent anywhere."""
        ...


class SystemAuthenticator(Protocol):
    """Asks the operating system for the user's password before an approval is granted."""

    async def authenticate(self, card: ApprovalCard, *, timeout_s: float) -> bool:
        """Show the system's own password dialog for `card`; return whether it was confirmed.

        It returns False, never raises, when the password is refused or the dialog dismissed,
        when no dialog can be shown, or after `timeout_s`: every doubt is a no.
        """
        ...


@dataclass(slots=True)
class _Open:
    card: ApprovalCard
    invocation: ToolInvocation
    principal: str
    deadline: float
    cause: EventId | None
    code: str | None = field(repr=False)
    attempts_left: int = MAX_CODE_ATTEMPTS


@final
class ApprovalBook:
    """The open approvals of one daemon process."""

    def __init__(
        self,
        display: CodeDisplay,
        *,
        clock: Callable[[], float] = time.monotonic,
        ttl_s: float = APPROVAL_TTL_S,
        strong: Factor = Factor.CODE,
    ) -> None:
        """Show codes on `display`; `clock` (monotonic seconds) times expiry.

        Args:
            display: Where codes are shown, out of band.
            clock: Monotonic seconds, for expiry.
            ttl_s: How long an approval stays open.
            strong: The factor tier 3 and irreversible actions need: the code, or the system
                password when the polkit policy is installed.

        Raises:
            ValueError: `strong` is not a strong factor.
        """
        if strong not in STRONG_FACTORS:
            raise ValueError("the strong factor must be the code or the system password")
        self._strong = strong
        self._display = display
        self._clock = clock
        self._ttl_s = ttl_s
        self._open: dict[str, _Open] = {}

    def __repr__(self) -> str:
        """Name the open approvals only; their codes stay out of every representation."""
        return f"ApprovalBook(open={sorted(self._open)})"

    def open(self, request: ApprovalRequest) -> ApprovalCard:
        """Open an approval for exactly `request.invocation`.

        Tier 3 and every irreversible (R3) action always need the strong factor (the code, or
        the system password), since nothing can take them back (blueprint 13.4);
        `request.require_code` asks for it below that too, as a large spend does.
        """
        manifest = request.manifest
        needs_code = (
            manifest.risk >= CODE_FROM_TIER
            or manifest.reversibility is Reversibility.IRREVERSIBLE
            or request.require_code
        )
        factor = self._strong if needs_code else Factor.ASK
        card = ApprovalCard(
            approval=f"apr_{secrets.token_hex(8)}",
            tool=manifest.id,
            risk=manifest.risk,
            reversibility=manifest.reversibility,
            summary=request.preview.summary,
            consequence=request.preview.consequence,
            factor=factor,
            expires_in_s=int(self._ttl_s),
        )
        code = _new_code() if factor is Factor.CODE else None
        self._open[card.approval] = _Open(
            card=card,
            invocation=replace(request.invocation, confirmed=False),
            principal=request.principal,
            deadline=self._clock() + self._ttl_s,
            cause=request.cause,
            code=code,
        )
        if code is not None:
            self._display.show(card, code)
        return card

    def take(
        self,
        approval: str,
        *,
        approver: Approver,
        code: str | None = None,
        system_authenticated: bool = False,
    ) -> Granted:
        """Grant `approval` and close it, returning the confirmed invocation to run.

        Args:
            approval: Which approval.
            approver: How the grant arrived; only typed grants count.
            code: The code, for a `CODE` approval.
            system_authenticated: Whether the system password was just given, for a `SYSTEM`
                approval; only the gateway, after polkit said yes, passes True.

        Raises:
            TypedApprovalRequiredError: The grant was spoken; approvals are typed.
            NoSuchApprovalError: It is not open.
            ApprovalExpiredError: It was not granted in time; it is closed now.
            SecondFactorRequiredError: It needs the code or the system password, not given.
            WrongCodeError: The code is wrong; the last wrong code closes it.
        """
        entry = self._entry(approval, approver=approver)
        if entry.code is not None:
            self._check_code(approval, entry, entry.code, code)
        if entry.card.factor is Factor.SYSTEM and not system_authenticated:
            raise SecondFactorRequiredError("this needs the system password")
        del self._open[approval]
        return Granted(replace(entry.invocation, confirmed=True), entry.card, entry.cause)

    def ready(self, approval: str, *, approver: Approver) -> ApprovalCard:
        """Check that `approval` could be granted by `approver` now, without granting it.

        The gateway asks this before showing a system password dialog, so a spoken yes, or an
        approval that is gone, never puts a dialog in front of the user.

        Raises:
            TypedApprovalRequiredError: The grant was spoken; approvals are typed.
            NoSuchApprovalError: It is not open.
            ApprovalExpiredError: It was not granted in time; it is closed now.
        """
        return self._entry(approval, approver=approver).card

    def not_authenticated(self, approval: str) -> int:
        """Count a failed or dismissed system password; return the attempts left.

        The last failure closes the approval. An approval no longer open has none left.
        """
        entry = self._open.get(approval)
        if entry is None:
            return 0
        entry.attempts_left -= 1
        if entry.attempts_left <= 0:
            del self._open[approval]
        return max(entry.attempts_left, 0)

    def _entry(self, approval: str, *, approver: Approver) -> _Open:
        if approver not in ACCEPTED_APPROVERS:
            raise TypedApprovalRequiredError("approvals are typed or clicked, never spoken")
        entry = self._open.get(approval)
        if entry is None:
            raise NoSuchApprovalError("there is no such approval waiting")
        if self._clock() > entry.deadline:
            del self._open[approval]
            raise ApprovalExpiredError("that approval has expired")
        return entry

    def decline(self, approval: str) -> ApprovalCard:
        """Close `approval` without running it, and return its card.

        Raises:
            NoSuchApprovalError: It is not open.
        """
        entry = self._open.pop(approval, None)
        if entry is None:
            raise NoSuchApprovalError("there is no such approval waiting")
        return entry.card

    def latest(self, *, principal: str) -> ApprovalCard | None:
        """Return the newest unexpired approval `principal` asked for, or None."""
        self._drop_expired()
        for entry in reversed(self._open.values()):
            if entry.principal == principal:
                return entry.card
        return None

    def cards(self) -> tuple[ApprovalCard, ...]:
        """Return every unexpired approval, newest first."""
        self._drop_expired()
        return tuple(entry.card for entry in reversed(self._open.values()))

    def peek(self, approval: str) -> tuple[ApprovalCard, EventId | None] | None:
        """Return the card and request of `approval` while it is open, expired or not."""
        entry = self._open.get(approval)
        return None if entry is None else (entry.card, entry.cause)

    def void_all(self) -> tuple[ApprovalCard, ...]:
        """Close every approval, as a stop does, and return their cards."""
        voided = tuple(entry.card for entry in self._open.values())
        self._open.clear()
        return voided

    def _check_code(self, approval: str, entry: _Open, expected: str, code: str | None) -> None:
        if code is None:
            raise SecondFactorRequiredError("this needs the code shown on the Orvane screen")
        if hmac.compare_digest(code.encode(), expected.encode()):
            return
        entry.attempts_left -= 1
        if entry.attempts_left <= 0:
            del self._open[approval]
        raise WrongCodeError(entry.attempts_left)

    def _drop_expired(self) -> None:
        now = self._clock()
        for approval in [key for key, entry in self._open.items() if now > entry.deadline]:
            del self._open[approval]


def _new_code() -> str:
    return f"{secrets.randbelow(10**CODE_DIGITS):0{CODE_DIGITS}d}"


def _factor(value: object) -> Factor:
    if isinstance(value, Factor):
        return value
    if not isinstance(value, str):
        raise TypeError("a factor must be ask or code")
    return Factor(value)


def _decision(value: object) -> Decision:
    if isinstance(value, Decision):
        return value
    if not isinstance(value, str):
        raise TypeError("a decision must be one of the approval outcomes")
    return Decision(value)


def _approver(value: object) -> Approver | None:
    if value is None or isinstance(value, Approver):
        return value
    if not isinstance(value, str):
        raise TypeError("an approver must be typed, voice or desktop")
    return Approver(value)


def _tier(value: object) -> RiskTier:
    if isinstance(value, RiskTier):
        return value
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("risk tier must be an integer from 0 to 4")
    return RiskTier(value)


class ApprovalRequestedMeta(BaseModel):
    """Plaintext metadata of `approval.requested`: structural only, never the code."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    tool: ToolIdField
    risk: Annotated[RiskTier, BeforeValidator(_tier)]
    factor: Annotated[Factor, BeforeValidator(_factor)]


class ApprovalDecidedMeta(ApprovalRequestedMeta):
    """Plaintext metadata of `approval.decided`; `approver` says how an approval was given."""

    outcome: Annotated[Decision, BeforeValidator(_decision)]
    approver: Annotated[Approver | None, BeforeValidator(_approver)] = None


APPROVAL_EVENT_SPECS: Final = (
    EventSpec(
        event_type=APPROVAL_REQUESTED_EVENT_TYPE,
        payload=Empty,
        meta=ApprovalRequestedMeta,
        data_classes=frozenset({DataClass.PUBLIC}),
        actors=r"^(user|system)$",
    ),
    EventSpec(
        event_type=APPROVAL_DECIDED_EVENT_TYPE,
        payload=Empty,
        meta=ApprovalDecidedMeta,
        data_classes=frozenset({DataClass.PUBLIC}),
        actors=r"^(user|system)$",
    ),
)


def approval_draft(
    card: ApprovalCard,
    *,
    session: SessionId,
    outcome: Decision | None = None,
    cause: EventId | None = None,
    approver: Approver | None = None,
) -> EventDraft:
    """Record that `card` was asked for in request `cause`, or with `outcome`, how it ended.

    `approver`, for an approval that was granted, records whether it was typed or clicked.
    """
    if outcome is None:
        event_type = APPROVAL_REQUESTED_EVENT_TYPE
        meta: BaseModel = ApprovalRequestedMeta(tool=card.tool, risk=card.risk, factor=card.factor)
    else:
        event_type = APPROVAL_DECIDED_EVENT_TYPE
        meta = ApprovalDecidedMeta(
            tool=card.tool, risk=card.risk, factor=card.factor, outcome=outcome, approver=approver
        )
    return EventDraft(
        session=session,
        type=event_type,
        data_class=DataClass.PUBLIC,
        payload={},
        # Decisions without an approver keep the shape they had before it was recorded.
        meta=meta.model_dump(mode="json", exclude_none=True),
        caused_by=cause,
    )
