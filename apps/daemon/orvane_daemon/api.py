"""Loopback HTTP routes for the daemon."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Final

from pydantic import JsonValue

from orvane.action.types import UNDO_TOOL, Args, ToolInvocation
from orvane.common.errors import OrvaneError
from orvane.common.loopback import Request, Response
from orvane.glassbox.errors import ConfirmationRequiredError
from orvane.glassbox.safety import StopSource
from orvane.kernel.events import SessionId, SubjectId
from orvane.kernel.replay import ReplayTape
from orvane_daemon.auth import authorize
from orvane_daemon.composition import DaemonServices
from orvane_daemon.routes import Handler, dispatch
from orvane_daemon.stack import new_session_id
from orvane_daemon.utterance import Stopped, acted, handle_utterance, outcome_body, refusal

PRINCIPAL: Final = "user:daemon-client"
LEDGER_ACTOR: Final = "user"


@dataclass(slots=True)
class DaemonApi:
    """HTTP handler for daemon routes."""

    services: DaemonServices
    client_token: str
    _routes: Handler = field(init=False, repr=False)

    def __post_init__(self) -> None:
        """Build the route table after dataclass init."""
        object.__setattr__(
            self,
            "_routes",
            dispatch(
                {
                    ("GET", "/v1/health"): self._health,
                    ("POST", "/v1/utterance"): self._utterance_route,
                    ("POST", "/v1/undo"): self._undo_route,
                    ("GET", "/v1/undo"): self._undo_list_route,
                    ("POST", "/v1/stop"): self._stop_route,
                    ("POST", "/v1/panic"): self._panic_route,
                    ("POST", "/v1/resume"): self._resume_route,
                    ("POST", "/v1/tool"): self._tool_route,
                    ("POST", "/v1/forget"): self._forget_route,
                    ("POST", "/v1/replay"): self._replay_route,
                    ("POST", "/v1/session/new"): self._new_session_route,
                }
            ),
        )

    async def __call__(self, request: Request) -> Response:
        """Dispatch one HTTP request."""
        if not authorize(request.headers, self.client_token):
            return Response.json(401, {"error": "unauthorized"})
        return await self._routes(request)

    async def _health(self, _request: Request) -> Response:
        return Response.json(200, {"status": "ok", "session": self.services.session})

    async def _utterance_route(self, request: Request) -> Response:
        return await self._utterance(request.body)

    async def _undo_route(self, request: Request) -> Response:
        args = _parse_undo_args(request.body)
        if args is None:
            return Response.json(400, {"error": "bad request"})
        self._sync_gateway_session()
        return await self._gateway_action(ToolInvocation(UNDO_TOOL, args))

    async def _undo_list_route(self, _request: Request) -> Response:
        stack = await self.services.gateway.history.current()
        actions: list[JsonValue] = [
            {
                "action": entry.action,
                "tool": entry.tool,
                "args": entry.args,
                "undoable": entry.undo is not None,
            }
            for entry in stack.entries()
        ]
        return Response.json(200, {"kind": "undo_list", "actions": actions})

    async def _stop_route(self, _request: Request) -> Response:
        report = await self.services.kill_switch.stop(StopSource.TYPED)
        stopped = Stopped(cancelled=report.cancelled, safe_mode=report.safe_mode)
        return Response.json(200, outcome_body(stopped))

    async def _panic_route(self, _request: Request) -> Response:
        report = await self.services.kill_switch.panic(StopSource.TYPED)
        stopped = Stopped(cancelled=report.cancelled, safe_mode=report.safe_mode)
        return Response.json(200, outcome_body(stopped))

    async def _resume_route(self, _request: Request) -> Response:
        """Leave safe mode. This route is the typed factor: no utterance can reach it."""
        await self.services.kill_switch.resume(StopSource.TYPED)
        return Response.json(200, {"kind": "resumed"})

    async def _tool_route(self, request: Request) -> Response:
        return await self._tool(request.body)

    async def _forget_route(self, request: Request) -> Response:
        return await self._forget(request.body)

    async def _replay_route(self, request: Request) -> Response:
        return await self._replay(request.body)

    async def _new_session_route(self, _request: Request) -> Response:
        return await self._new_session()

    async def _utterance(self, body: bytes) -> Response:
        text = _parse_utterance_text(body)
        if text is None:
            return Response.json(400, {"error": "bad request"})
        outcome = await handle_utterance(self.services, text, principal=PRINCIPAL)
        return Response.json(200, outcome_body(outcome))

    async def _gateway_action(self, invocation: ToolInvocation) -> Response:
        try:
            outcome = await self.services.gateway.execute(invocation, principal=PRINCIPAL)
        except OrvaneError as err:
            return Response.json(200, outcome_body(refusal(err)))
        return Response.json(200, outcome_body(acted(outcome, hold_s=self.services.gateway.hold_s)))

    async def _tool(self, body: bytes) -> Response:
        try:
            payload = json.loads(body.decode())
            invocation = ToolInvocation(
                payload["tool"],
                payload.get("args", {}),
                confirmed=bool(payload.get("confirmed", False)),
            )
        except (json.JSONDecodeError, KeyError, TypeError):
            return Response.json(400, {"error": "bad request"})
        self._sync_gateway_session()
        try:
            outcome = await self.services.gateway.execute(invocation, principal=PRINCIPAL)
        except ConfirmationRequiredError:
            return Response.json(200, {"kind": "confirm", "tool": invocation.tool})
        except OrvaneError as err:
            return Response.json(200, outcome_body(refusal(err)))
        return Response.json(200, outcome_body(acted(outcome, hold_s=self.services.gateway.hold_s)))

    async def _forget(self, body: bytes) -> Response:
        session_raw = _parse_session(body)
        if session_raw is None:
            return Response.json(400, {"error": "bad request"})
        subject = SubjectId(session_raw)
        forget_session = self.services.session

        def _forget_sync() -> int:
            receipt = self.services.ledger.forget_subject(
                subject,
                session=forget_session,
                actor=LEDGER_ACTOR,
            )
            return len(receipt.key_ids)

        try:
            keys = await asyncio.to_thread(_forget_sync)
        except OrvaneError as err:
            return Response.json(200, {"kind": "denied", "reason": type(err).__name__})
        return Response.json(
            200,
            {"kind": "forgotten", "session": session_raw, "keys_shredded": keys},
        )

    async def _replay(self, body: bytes) -> Response:
        session_raw = _parse_session(body)
        if session_raw is None:
            return Response.json(400, {"error": "bad request"})
        session = SessionId(session_raw)

        def _load() -> ReplayTape:
            return ReplayTape.load(self.services.ledger, session)

        try:
            tape = await asyncio.to_thread(_load)
        except OrvaneError as err:
            return Response.json(200, {"kind": "denied", "reason": type(err).__name__})
        return Response.json(
            200,
            {
                "kind": "replay",
                "session": session_raw,
                "model_calls": tape.recorded,
            },
        )

    async def _new_session(self) -> Response:
        self.services.session = new_session_id()
        self._sync_gateway_session()
        return Response.json(200, {"kind": "session", "session": self.services.session})

    def _sync_gateway_session(self) -> None:
        self.services.gateway.session = self.services.session


def _parse_utterance_text(body: bytes) -> str | None:
    try:
        payload = json.loads(body.decode())
        text = payload.get("text")
    except (json.JSONDecodeError, KeyError):
        return None
    if not isinstance(text, str):
        return None
    return text


def _parse_session(body: bytes) -> str | None:
    try:
        payload = json.loads(body.decode())
        session = payload.get("session")
    except (json.JSONDecodeError, KeyError):
        return None
    if not isinstance(session, str):
        return None
    return session


def _parse_undo_args(body: bytes) -> Args | None:
    """Return `__undo__` arguments from an undo request: `{}` for the latest, or one action id.

    An empty body asks for the latest action. Anything but an object holding at most a string
    `action` is refused, so no other argument can reach the gateway.
    """
    if not body.strip():
        return {}
    try:
        payload = json.loads(body.decode())
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(payload, dict) or set(payload) - {"action"}:
        return None
    action = payload.get("action")
    if action is None:
        return {}
    return {"action": action} if isinstance(action, str) else None
