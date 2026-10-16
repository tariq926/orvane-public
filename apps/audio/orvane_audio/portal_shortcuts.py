"""xdg-desktop-portal GlobalShortcuts for system-wide hold-to-talk (ADR 0016).

Bind once per process: hold Meta+Space to talk, Meta+Esc to stop, Meta+Shift+Space
to dictate. Bare Space/Esc are never preferred — KDE/GNOME GlobalShortcuts consume
bound keys system-wide and would steal typing. Activated / Deactivated signals drive
the same ShortcutEvent stream as the terminal fallback. The first run may show a
portal dialog; until the user accepts, binding fails and the audio process falls
back to terminal keys or open mic.
"""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import AsyncIterator
from contextlib import ExitStack, suppress
from typing import Final, final

from jeepney import DBusAddress, HeaderFields, MatchRule, Message, MessageType, new_method_call
from jeepney.bus_messages import message_bus
from jeepney.io.asyncio import DBusRouter, open_dbus_router

from orvane.common.log import get_logger
from orvane_audio.errors import PortalShortcutsError
from orvane_audio.shortcuts import ShortcutEvent, ShortcutKind

_log = get_logger(__name__)

PTT_ID: Final = "orvane.ptt"
DICTATE_ID: Final = "orvane.dictate"
STOP_ID: Final = "orvane.stop"
_REQUEST_IFACE: Final = "org.freedesktop.portal.Request"
_GS_IFACE: Final = "org.freedesktop.portal.GlobalShortcuts"
_PORTAL_PATH: Final = "/org/freedesktop/portal/desktop"
_PORTAL_BUS: Final = "org.freedesktop.portal.Desktop"
_CREATE_TIMEOUT_S: Final = 10.0
_BIND_TIMEOUT_S: Final = 120.0
_VARIANT_PAIR_LEN: Final = 2
_ACTIVATED_SHORTCUT_INDEX: Final = 2
_RESPONSE_MIN_FIELDS: Final = 2

_GLOBAL = DBusAddress(_PORTAL_PATH, bus_name=_PORTAL_BUS, interface=_GS_IFACE)


def request_object_path(unique_name: str, handle_token: str) -> str:
    """Build the Request object path the portal will emit Response on."""
    sender = unique_name.removeprefix(":").replace(".", "_")
    return f"/org/freedesktop/portal/desktop/request/{sender}/{handle_token}"


def decode_portal_signal(shortcut_id: str, *, activated: bool) -> ShortcutEvent | None:
    """Map a portal shortcut id and activation to a client event, or None if unknown."""
    if shortcut_id == PTT_ID:
        return ShortcutEvent(ShortcutKind.PTT_DOWN if activated else ShortcutKind.PTT_UP)
    if shortcut_id == DICTATE_ID:
        return ShortcutEvent(ShortcutKind.DICTATE_DOWN if activated else ShortcutKind.DICTATE_UP)
    if shortcut_id == STOP_ID and activated:
        return ShortcutEvent(ShortcutKind.STOP)
    return None


def session_handle_from_results(results: dict[str, object]) -> str:
    """Pull the session object path out of a CreateSession Response results dict."""
    raw = results.get("session_handle")
    if (
        not isinstance(raw, tuple)
        or len(raw) != _VARIANT_PAIR_LEN
        or raw[0] != "s"
        or not isinstance(raw[1], str)
    ):
        raise PortalShortcutsError("CreateSession response had no session handle")
    if not raw[1]:
        raise PortalShortcutsError("CreateSession response had an empty session handle")
    return raw[1]


@final
class PortalShortcuts:
    """Hold Meta+Space to talk and Meta+Esc to stop, system-wide via the portal."""

    def __init__(self) -> None:
        """Prepare queues; call `start` before reading events."""
        self._queue: asyncio.Queue[ShortcutEvent | None] = asyncio.Queue()
        self._router_cm: open_dbus_router | None = None
        self._router: DBusRouter | None = None
        self._stack = ExitStack()
        self._pump_task: asyncio.Task[None] | None = None
        self._session_path: str | None = None
        self._match_rules: list[MatchRule] = []

    async def start(self) -> None:
        """Create a portal session, bind shortcuts, and start listening for presses."""
        self._router_cm = open_dbus_router()
        self._router = await self._router_cm.__aenter__()
        try:
            self._session_path = await self._create_session(self._router)
            await self._bind_shortcuts(self._router, self._session_path)
            activated = await self._subscribe(
                self._router,
                MatchRule(type="signal", interface=_GS_IFACE, member="Activated"),
            )
            deactivated = await self._subscribe(
                self._router,
                MatchRule(type="signal", interface=_GS_IFACE, member="Deactivated"),
            )
            self._pump_task = asyncio.create_task(
                self._pump(activated, deactivated), name="orvane-portal-keys"
            )
        except BaseException:
            await self.aclose()
            raise
        _log.info(
            "audio.shortcuts",
            source="portal",
            ptt="Meta+Space (hold)",
            stop="Meta+Esc",
            dictate="Meta+Shift+Space (hold)",
        )

    async def aclose(self) -> None:
        """Close the portal session and stop delivering events."""
        if self._pump_task is not None:
            self._pump_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._pump_task
            self._pump_task = None
        if self._router is not None and self._session_path is not None:
            with suppress(OSError, PortalShortcutsError):
                await self._close_session(self._router, self._session_path)
        for rule in self._match_rules:
            if self._router is not None:
                with suppress(OSError):
                    await self._router.send_and_get_reply(message_bus.RemoveMatch(rule))
        self._match_rules.clear()
        self._stack.close()
        if self._router_cm is not None:
            with suppress(OSError):
                await self._router_cm.__aexit__(None, None, None)
            self._router_cm = None
            self._router = None
        await self._queue.put(None)

    async def events(self) -> AsyncIterator[ShortcutEvent]:
        """Yield each press and release until `aclose`."""
        while True:
            event = await self._queue.get()
            if event is None:
                return
            yield event

    async def _create_session(self, router: DBusRouter) -> str:
        token = f"orvane_cs_{secrets.token_hex(8)}"
        session_token = f"orvane_sess_{secrets.token_hex(8)}"
        options: dict[str, tuple[str, str]] = {
            "handle_token": ("s", token),
            "session_handle_token": ("s", session_token),
        }
        response = await self._call_with_response(
            router,
            new_method_call(_GLOBAL, "CreateSession", "a{sv}", (options,)),
            handle_token=token,
            wait_s=_CREATE_TIMEOUT_S,
        )
        response_code, results = _unpack_response(response)
        if response_code != 0:
            raise PortalShortcutsError("CreateSession was cancelled or failed")
        if not isinstance(results, dict):
            raise PortalShortcutsError("CreateSession response was malformed")
        return session_handle_from_results(results)

    async def _bind_shortcuts(self, router: DBusRouter, session_path: str) -> None:
        token = f"orvane_bind_{secrets.token_hex(8)}"
        # Prefer chords: a bare SPACE/Escape preferred_trigger is installed as a
        # desktop global accel and blocks those keys in every other app (dogfood).
        shortcuts = [
            (
                PTT_ID,
                {
                    "description": ("s", "Hold to talk to Orvane"),
                    "preferred_trigger": ("s", "<Super>space"),
                },
            ),
            (
                DICTATE_ID,
                {
                    "description": ("s", "Hold to dictate into the focused app"),
                    "preferred_trigger": ("s", "<Super><Shift>space"),
                },
            ),
            (
                STOP_ID,
                {
                    "description": ("s", "Stop Orvane speech and actions"),
                    "preferred_trigger": ("s", "<Super>Escape"),
                },
            ),
        ]
        options: dict[str, tuple[str, str]] = {"handle_token": ("s", token)}
        response = await self._call_with_response(
            router,
            new_method_call(
                _GLOBAL,
                "BindShortcuts",
                "oa(sa{sv})sa{sv}",
                (session_path, shortcuts, "", options),
            ),
            handle_token=token,
            wait_s=_BIND_TIMEOUT_S,
        )
        response_code, _results = _unpack_response(response)
        if response_code != 0:
            raise PortalShortcutsError("BindShortcuts was cancelled or failed")

    async def _close_session(self, router: DBusRouter, session_path: str) -> None:
        session = DBusAddress(
            session_path,
            bus_name=_PORTAL_BUS,
            interface="org.freedesktop.portal.Session",
        )
        reply = await router.send_and_get_reply(new_method_call(session, "Close"))
        _ensure_method_return(reply, "Session.Close")

    async def _subscribe(self, router: DBusRouter, rule: MatchRule) -> asyncio.Queue[Message]:
        await router.send_and_get_reply(message_bus.AddMatch(rule))
        self._match_rules.append(rule)
        return self._stack.enter_context(router.filter(rule, bufsize=64))

    async def _call_with_response(
        self,
        router: DBusRouter,
        call: Message,
        *,
        handle_token: str,
        wait_s: float,
    ) -> Message:
        path = request_object_path(router.unique_name, handle_token)
        rule = MatchRule(
            type="signal",
            interface=_REQUEST_IFACE,
            member="Response",
            path=path,
        )
        await router.send_and_get_reply(message_bus.AddMatch(rule))
        self._match_rules.append(rule)
        with router.filter(rule, bufsize=4) as responses:
            reply = await router.send_and_get_reply(call)
            _ensure_method_return(reply, call.header.fields.get(HeaderFields.member, "portal"))
            try:
                async with asyncio.timeout(wait_s):
                    return await responses.get()
            except TimeoutError as err:
                raise PortalShortcutsError("timed out waiting for a portal Response") from err

    async def _pump(
        self,
        activated: asyncio.Queue[Message],
        deactivated: asyncio.Queue[Message],
    ) -> None:
        while True:
            get_act = asyncio.create_task(activated.get())
            get_deact = asyncio.create_task(deactivated.get())
            done, pending = await asyncio.wait(
                {get_act, get_deact}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            with suppress(asyncio.CancelledError):
                await asyncio.gather(*pending)
            for task in done:
                message = task.result()
                activated_flag = task is get_act
                event = _event_from_signal(message, activated=activated_flag)
                if event is not None:
                    await self._queue.put(event)


def _event_from_signal(message: Message, *, activated: bool) -> ShortcutEvent | None:
    # Activated / Deactivated body: (session_handle, timestamp, shortcut_id, options)
    if len(message.body) <= _ACTIVATED_SHORTCUT_INDEX or not isinstance(
        message.body[_ACTIVATED_SHORTCUT_INDEX], str
    ):
        return None
    return decode_portal_signal(message.body[_ACTIVATED_SHORTCUT_INDEX], activated=activated)


def _unpack_response(message: Message) -> tuple[int, object]:
    if len(message.body) < _RESPONSE_MIN_FIELDS or not isinstance(message.body[0], int):
        raise PortalShortcutsError("portal Response was malformed")
    return message.body[0], message.body[1]


def _ensure_method_return(reply: Message, action: object) -> None:
    if reply.header.message_type == MessageType.method_return:
        return
    name = reply.header.fields.get(HeaderFields.error_name, "unknown")
    raise PortalShortcutsError(f"{action} failed ({name})")


async def try_open_portal() -> PortalShortcuts | None:
    """Bind portal shortcuts, or return None when the desktop cannot provide them."""
    portal = PortalShortcuts()
    try:
        await portal.start()
    except (PortalShortcutsError, OSError, TimeoutError) as err:
        _log.warning(
            "audio.portal_shortcuts_unavailable",
            reason=type(err).__name__,
            advice="falling back to terminal Space/Esc when a TTY is available",
        )
        with suppress(PortalShortcutsError, OSError):
            await portal.aclose()
        return None
    return portal
