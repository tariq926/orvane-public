"""The kill switch: stop, panic and safe mode (blueprint 13.3, catalog 59, ADR 0021).

Nothing here is reached by a model. Stop and panic come from reflex control phrases, the audio
process's stop key, or a typed command; resume only from a typed command.

- **Stop** advances the `Brake` epoch, so every action asked for before it is refused; cancels
  everything in the Outbox; revokes outstanding capability tokens; and tells listeners (the
  voice session silences itself).
- **Panic** does the same and turns safe mode on.
- **Safe mode** refuses every action but undo until a typed resume. It is derived from the
  Ledger (the latest `safety.panic` or `safety.resume`), so it survives a restart.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Final, final

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from orvane.common.log import get_logger
from orvane.glassbox.errors import SafeModeError, SafetyError, StoppedError
from orvane.kernel.data_classes import DataClass
from orvane.kernel.event_types import Empty
from orvane.kernel.events import EventDraft, OpenedEvent, SessionId
from orvane.kernel.ledger import Ledger
from orvane.kernel.projections.rebuild import ProjectionRunner, View
from orvane.kernel.registry import EventSpec
from orvane.kernel.writer import EventWriter

if TYPE_CHECKING:
    from orvane.glassbox.gateway import ActionGateway

SAFETY_STOP_EVENT_TYPE: Final = "safety.stop"
SAFETY_PANIC_EVENT_TYPE: Final = "safety.panic"
SAFETY_RESUME_EVENT_TYPE: Final = "safety.resume"

_log = get_logger(__name__)


class StopSource(StrEnum):
    """Where a stop, panic or resume came from."""

    VOICE = "voice"
    """A spoken control phrase, recognised by the reflex layer."""
    KEY = "key"
    """The audio process's stop key."""
    TYPED = "typed"
    """A command typed by the user: the CLI or another authenticated local client."""


def _source(value: object) -> StopSource:
    if isinstance(value, StopSource):
        return value
    if not isinstance(value, str):
        raise TypeError("a stop source must be voice, key or typed")
    return StopSource(value)


class SafetyMeta(BaseModel):
    """Plaintext metadata of a `safety.*` event: structural only."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    source: Annotated[StopSource, BeforeValidator(_source)]
    cancelled: Annotated[int, Field(ge=0)]
    """How many held actions it cancelled."""


SAFETY_EVENT_SPECS: Final = tuple(
    EventSpec(
        event_type=event_type,
        payload=Empty,
        meta=SafetyMeta,
        data_classes=frozenset({DataClass.PUBLIC}),
        actors=r"^(user|system)$",
    )
    for event_type in (SAFETY_STOP_EVENT_TYPE, SAFETY_PANIC_EVENT_TYPE, SAFETY_RESUME_EVENT_TYPE)
)


def safety_draft(
    event_type: str, source: StopSource, *, cancelled: int, session: SessionId
) -> EventDraft:
    """Build the record of one stop, panic or resume."""
    meta = SafetyMeta(source=source, cancelled=cancelled)
    return EventDraft(
        session=session,
        type=event_type,
        data_class=DataClass.PUBLIC,
        payload={},
        meta=meta.model_dump(mode="json"),
    )


@final
class SafeModeProjection:
    """Whether the latest panic has been followed by a resume."""

    def __init__(self) -> None:
        """Start outside safe mode."""
        self.on = False

    def apply(self, event: OpenedEvent) -> None:
        """Follow `safety.panic` and `safety.resume`; ignore everything else."""
        kind = event.record.event.type
        if kind == SAFETY_PANIC_EVENT_TYPE:
            self.on = True
        elif kind == SAFETY_RESUME_EVENT_TYPE:
            self.on = False


@final
class Brake:
    """Decides whether a request may still act: the stop epoch and safe mode."""

    def __init__(self, ledger: Ledger) -> None:
        """Follow safe mode in `ledger`; the stop epoch starts at zero in every process."""
        self._epoch = 0
        self._view: View[SafeModeProjection] = View(SafeModeProjection)
        self._runner = ProjectionRunner(ledger, [self._view])

    @property
    def epoch(self) -> int:
        """How many stops this process has seen; a request remembers it when it begins."""
        return self._epoch

    def advance(self) -> None:
        """Count a stop: every request begun before now is refused from here on."""
        self._epoch += 1

    async def safe_mode(self) -> bool:
        """Whether safe mode is on, as of every event in the Ledger."""
        await self._runner.catch_up()
        return self._view.current.on

    async def admit(self, *, since: int | None, undo: bool) -> None:
        """Refuse a request that a stop overtook, or anything but an undo in safe mode.

        Args:
            since: The epoch when the request began; None for requests not tied to one.
            undo: Whether it asks to undo, which safe mode still allows.

        Raises:
            StoppedError: A stop came after the request began.
            SafeModeError: Safe mode is on and this is not an undo.
        """
        if since is not None and since != self._epoch:
            raise StoppedError("a stop came after this request began")
        if not undo and await self.safe_mode():
            raise SafeModeError("safe mode is on")


@dataclass(frozen=True, slots=True)
class StopReport:
    """What a stop or panic did.

    Attributes:
        cancelled: How many held actions were put back.
        safe_mode: Whether safe mode is now on.
    """

    cancelled: int
    safe_mode: bool


StopListener = Callable[[StopSource], Awaitable[None]]


@final
class KillSwitch:
    """Stops everything, and enters and leaves safe mode, for one gateway."""

    def __init__(
        self,
        gateway: ActionGateway,
        *,
        writer: EventWriter,
        session: Callable[[], SessionId],
    ) -> None:
        """Bind the switch to the gateway it stops and the writer it records with."""
        self._gateway = gateway
        self._writer = writer
        self._session = session
        self._listeners: list[StopListener] = []

    def add_listener(self, listener: StopListener) -> None:
        """Call `listener` with the source of every stop and panic, after the Outbox is empty."""
        self._listeners.append(listener)

    async def stop(self, source: StopSource) -> StopReport:
        """Refuse everything asked for so far, empty the Outbox and silence speech."""
        cancelled = await self._halt()
        await self._record(SAFETY_STOP_EVENT_TYPE, source, cancelled)
        await self._notify(source)
        return StopReport(cancelled=cancelled, safe_mode=await self._gateway.brake.safe_mode())

    async def panic(self, source: StopSource) -> StopReport:
        """Stop everything, then turn safe mode on until a typed resume."""
        cancelled = await self._halt()
        await self._record(SAFETY_PANIC_EVENT_TYPE, source, cancelled)
        await self._notify(source)
        return StopReport(cancelled=cancelled, safe_mode=True)

    async def resume(self, source: StopSource) -> None:
        """Turn safe mode off; only a typed command may.

        Raises:
            SafetyError: `source` is not typed; a voice can be cloned or replayed.
        """
        if source is not StopSource.TYPED:
            raise SafetyError("only a typed command can leave safe mode")
        if await self._gateway.brake.safe_mode():
            await self._record(SAFETY_RESUME_EVENT_TYPE, source, 0)

    async def _halt(self) -> int:
        self._gateway.brake.advance()
        revoked = self._gateway.tokens.revoke_all()
        voided = await self._gateway.void_approvals()
        cancelled = await self._gateway.cancel_held()
        _log.info(
            "safety.halted", cancelled=cancelled, tokens_revoked=revoked, approvals_voided=voided
        )
        return cancelled

    async def _record(self, event_type: str, source: StopSource, cancelled: int) -> None:
        draft = safety_draft(event_type, source, cancelled=cancelled, session=self._session())
        await self._writer.append(draft)

    async def _notify(self, source: StopSource) -> None:
        for listener in self._listeners:
            await listener(source)
