"""Loopback HTTP routes for the daemon."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Final

from orvane.action.types import ToolInvocation
from orvane.cognition.errors import ModelError
from orvane.common.errors import OrvaneError
from orvane.common.loopback import Request, Response
from orvane.glassbox.errors import ConfirmationRequiredError, GlassBoxError, PolicyDeniedError
from orvane.kernel.events import SessionId, SubjectId
from orvane.kernel.replay import ReplayTape
from orvane.reflex.intent_tools import invocation_for
from orvane.reflex.matcher import Unmatched
from orvane_daemon.auth import authorize
from orvane_daemon.composition import DaemonServices, refresh_undo_journal
from orvane_daemon.planner import PlannerDeps, plan_utterance
from orvane_daemon.routes import Handler, dispatch
from orvane_daemon.stack import new_session_id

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

    async def _undo_route(self, _request: Request) -> Response:
        self._sync_gateway_session()
        return await self._gateway_action(ToolInvocation("__undo__", {}))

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
        self._sync_gateway_session()
        match = self.services.reflex.match(text)
        if isinstance(match, Unmatched):
            return await self._model_or_no_match(text, reason=match.reason.value)
        if match.intent.kind == "time.tell":
            now = datetime.now(tz=UTC).astimezone()
            reply = now.strftime("It is %H:%M on %A, %B %d, %Y.")
            return Response.json(200, {"kind": "reply", "text": reply})
        invocation = invocation_for(match.intent)
        if invocation is None:
            return await self._model_or_no_match(text, reason="no_tool")
        return await self._gateway_action(invocation, deny=(GlassBoxError, OrvaneError))

    async def _model_or_no_match(self, text: str, *, reason: str) -> Response:
        client = self.services.model_client
        if client is None:
            return Response.json(200, {"kind": "no_match", "reason": reason})
        try:
            deps = PlannerDeps(
                client=client,
                gateway=self.services.gateway,
                registry=self.services.registry,
                session=self.services.session,
                principal=PRINCIPAL,
            )
            planned = await plan_utterance(deps, text)
        except ModelError as err:
            return Response.json(200, {"kind": "denied", "reason": type(err).__name__})
        except (GlassBoxError, OrvaneError) as err:
            return Response.json(200, {"kind": "denied", "reason": type(err).__name__})
        if planned.kind == "action" and planned.outcome is not None:
            outcome = planned.outcome
            return Response.json(
                200,
                {"kind": "action", "tool": outcome.manifest.id, "result": outcome.result},
            )
        if planned.kind == "reply" and planned.text:
            return Response.json(200, {"kind": "reply", "text": planned.text})
        return Response.json(200, {"kind": "no_match", "reason": reason})

    async def _gateway_action(
        self,
        invocation: ToolInvocation,
        *,
        deny: tuple[type[BaseException], ...] = (OrvaneError,),
    ) -> Response:
        try:
            outcome = await self.services.gateway.execute(invocation, principal=PRINCIPAL)
        except deny as err:
            return Response.json(200, {"kind": "denied", "reason": type(err).__name__})
        return Response.json(
            200,
            {"kind": "action", "tool": outcome.manifest.id, "result": outcome.result},
        )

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
        except (PolicyDeniedError, OrvaneError) as err:
            return Response.json(200, {"kind": "denied", "reason": type(err).__name__})
        return Response.json(
            200,
            {"kind": "action", "tool": outcome.manifest.id, "result": outcome.result},
        )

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
        refresh_undo_journal(self.services)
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
        refresh_undo_journal(self.services)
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
