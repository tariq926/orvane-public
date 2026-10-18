"""The intents the reflex layer can recognise, defined in code.

Language packs only phrase these intents. What an intent means and the type of each of its slots
are fixed here, so a pack can neither invent an intent nor widen what a slot accepts.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import ClassVar, Final, TypeAlias, TypeVar


class IntentKind(StrEnum):
    """Every intent the reflex layer recognises. Values are the names language packs use."""

    STOP = "stop"
    CANCEL = "cancel"
    PANIC = "panic"
    UNDO = "undo"
    WHY = "why"
    CONFIRM = "confirm"
    DECLINE = "decline"
    TELL_TIME = "time.tell"
    SET_VOLUME = "volume.set"
    VOLUME_UP = "volume.up"
    VOLUME_DOWN = "volume.down"
    MUTE = "volume.mute"
    UNMUTE = "volume.unmute"
    OPEN_APP = "apps.open"
    CLOSE_APP = "apps.close"


class SlotType(StrEnum):
    """What a slot accepts."""

    PERCENT = "percent"
    """A whole percentage from 0 to 100, written `50` or `50%`."""

    APP = "app"
    """An app's name or learned alias, resolved to exactly one installed app."""


CONTROL_KINDS: Final = frozenset({IntentKind.STOP, IntentKind.CANCEL, IntentKind.PANIC})
"""The safety net: built into code for every language, and never shadowed by another intent."""

SIGNATURES: Final[Mapping[IntentKind, Mapping[str, SlotType]]] = MappingProxyType(
    {
        **{kind: MappingProxyType({}) for kind in IntentKind},
        IntentKind.SET_VOLUME: MappingProxyType({"level": SlotType.PERCENT}),
        IntentKind.OPEN_APP: MappingProxyType({"app": SlotType.APP}),
        IntentKind.CLOSE_APP: MappingProxyType({"app": SlotType.APP}),
    }
)
"""The slots each intent takes, by name."""

SLOT_WIDTHS: Final[Mapping[SlotType, tuple[int, int]]] = MappingProxyType(
    {SlotType.PERCENT: (1, 1), SlotType.APP: (1, 4)}
)
"""The fewest and most words each slot type spans, which bounds matching work."""

MAX_PERCENT: Final = 100

_APP_ID: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._!+-]{0,254}")
"""Desktop file ids, bundle ids and application user model ids."""


@dataclass(frozen=True, slots=True)
class Percent:
    """A whole percentage from 0 to 100."""

    value: int

    def __post_init__(self) -> None:
        """Refuse anything but an `int` from 0 to 100 (booleans and floats included)."""
        if type(self.value) is not int or not 0 <= self.value <= MAX_PERCENT:
            raise ValueError(f"percentages must be whole numbers from 0 to {MAX_PERCENT}")


@dataclass(frozen=True, slots=True)
class AppId:
    """The platform's identifier of an installed app."""

    value: str

    def __post_init__(self) -> None:
        """Refuse anything that is not a plain identifier."""
        if not _APP_ID.fullmatch(self.value):
            raise ValueError("app ids must be 1 to 255 identifier characters")


SlotValue: TypeAlias = Percent | AppId


@dataclass(frozen=True, slots=True)
class Stop:
    """Halt speech, cancel running actions and everything waiting to run."""

    kind: ClassVar = IntentKind.STOP


@dataclass(frozen=True, slots=True)
class Cancel:
    """Abandon the current request or pending confirmation."""

    kind: ClassVar = IntentKind.CANCEL


@dataclass(frozen=True, slots=True)
class Panic:
    """Stop everything and enter safe mode until a typed resume."""

    kind: ClassVar = IntentKind.PANIC


@dataclass(frozen=True, slots=True)
class Why:
    """Explain why the most recent action happened (Explain-Why)."""

    kind: ClassVar = IntentKind.WHY


@dataclass(frozen=True, slots=True)
class Confirm:
    """Grant the action waiting for a yes."""

    kind: ClassVar = IntentKind.CONFIRM


@dataclass(frozen=True, slots=True)
class Decline:
    """Refuse the action waiting for a yes."""

    kind: ClassVar = IntentKind.DECLINE


@dataclass(frozen=True, slots=True)
class Undo:
    """Undo the most recent undoable action."""

    kind: ClassVar = IntentKind.UNDO


@dataclass(frozen=True, slots=True)
class TellTime:
    """Say the current local time."""

    kind: ClassVar = IntentKind.TELL_TIME


@dataclass(frozen=True, slots=True)
class SetVolume:
    """Set the output volume to a level."""

    kind: ClassVar = IntentKind.SET_VOLUME
    level: Percent


@dataclass(frozen=True, slots=True)
class VolumeUp:
    """Raise the output volume by one step."""

    kind: ClassVar = IntentKind.VOLUME_UP


@dataclass(frozen=True, slots=True)
class VolumeDown:
    """Lower the output volume by one step."""

    kind: ClassVar = IntentKind.VOLUME_DOWN


@dataclass(frozen=True, slots=True)
class Mute:
    """Mute the output."""

    kind: ClassVar = IntentKind.MUTE


@dataclass(frozen=True, slots=True)
class Unmute:
    """Unmute the output."""

    kind: ClassVar = IntentKind.UNMUTE


@dataclass(frozen=True, slots=True)
class OpenApp:
    """Open an installed app."""

    kind: ClassVar = IntentKind.OPEN_APP
    app: AppId


@dataclass(frozen=True, slots=True)
class CloseApp:
    """Close an app Orvane opened."""

    kind: ClassVar = IntentKind.CLOSE_APP
    app: AppId


Intent: TypeAlias = (
    Stop
    | Cancel
    | Panic
    | Why
    | Confirm
    | Decline
    | Undo
    | TellTime
    | SetVolume
    | VolumeUp
    | VolumeDown
    | Mute
    | Unmute
    | OpenApp
    | CloseApp
)

_WITHOUT_SLOTS: Final[Mapping[IntentKind, Intent]] = MappingProxyType(
    {
        IntentKind.STOP: Stop(),
        IntentKind.CANCEL: Cancel(),
        IntentKind.PANIC: Panic(),
        IntentKind.UNDO: Undo(),
        IntentKind.WHY: Why(),
        IntentKind.CONFIRM: Confirm(),
        IntentKind.DECLINE: Decline(),
        IntentKind.TELL_TIME: TellTime(),
        IntentKind.VOLUME_UP: VolumeUp(),
        IntentKind.VOLUME_DOWN: VolumeDown(),
        IntentKind.MUTE: Mute(),
        IntentKind.UNMUTE: Unmute(),
    }
)


def build_intent(kind: IntentKind, values: Mapping[str, SlotValue]) -> Intent:
    """Return the intent of `kind` with the slot `values`.

    Raises:
        ValueError: If `values` does not hold exactly the slots of `kind`.
        TypeError: If a slot value is not of its slot's type.
    """
    signature = SIGNATURES[kind]
    if values.keys() != signature.keys():
        raise ValueError(f"{kind} takes exactly the slots {sorted(signature)}")
    match kind:
        case IntentKind.SET_VOLUME:
            return SetVolume(level=_slot(values, "level", Percent))
        case IntentKind.OPEN_APP:
            return OpenApp(app=_slot(values, "app", AppId))
        case IntentKind.CLOSE_APP:
            return CloseApp(app=_slot(values, "app", AppId))
        case _:
            return _WITHOUT_SLOTS[kind]


_V = TypeVar("_V", Percent, AppId)


def _slot(values: Mapping[str, SlotValue], name: str, kind: type[_V]) -> _V:
    value = values[name]
    if not isinstance(value, kind):
        raise TypeError(f"the {name} slot takes a {kind.__name__}")
    return value
