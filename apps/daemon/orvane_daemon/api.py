"""Loopback HTTP routes for the daemon."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Final, Literal

from pydantic import JsonValue

from orvane.action.types import UNDO_TOOL, Args, ToolInvocation
from orvane.common.errors import OrvaneError
from orvane.common.loopback import Request, Response
from orvane.glassbox.approvals import Approver
from orvane.glassbox.errors import NothingToExplainError
from orvane.glassbox.explain import Channel, Route, request_draft
from orvane.glassbox.safety import StopSource
from orvane.glassbox.self_audit import AuditReport
from orvane.kernel.events import EventId, SessionId, SubjectId
from orvane.kernel.replay import ReplayTape
from orvane_daemon.auth import authorize
from orvane_daemon.composition import DaemonServices
from orvane_daemon.doctor import run_audit
from orvane_daemon.routes import Handler, dispatch
from orvane_daemon.stack import new_session_id
from orvane_daemon.utterance import (
    NOTHING_TO_EXPLAIN,
    Declined,
    Stopped,
    acted,
    card_body,
    handle_utterance,
    outcome_body,
    refusal,
)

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
                    ("GET", "/v1/approvals"): self._approvals_route,
                    ("POST", "/v1/approve"): self._approve_route,
                    ("POST", "/v1/decline"): self._decline_route,
                    ("POST", "/v1/why"): self._why_route,
                    ("GET", "/v1/doctor/security"): self._security_route,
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
        return Response.json(
            200,
            {
                "status": "ok",
                "session": self.services.session,
                "audit": self.services.audit_status.value,
            },
        )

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
        parsed = _parse_utterance(body)
        if parsed is None:
            return Response.json(400, {"error": "bad request"})
        text, cloud = parsed
        # The cloud flag becomes the words a user would say, so the recorded request shows it.
        outcome = await handle_utterance(
            self.services, f"ask the cloud: {text}" if cloud else text, principal=PRINCIPAL
        )
        return Response.json(200, outcome_body(outcome))

    async def _gateway_action(
        self, invocation: ToolInvocation, *, cause: EventId | None = None
    ) -> Response:
        try:
            outcome = await self.services.gateway.execute(
                invocation, principal=PRINCIPAL, cause=cause
            )
        except OrvaneError as err:
            return Response.json(200, outcome_body(refusal(err)))
        return Response.json(200, outcome_body(acted(outcome, hold_s=self.services.gateway.hold_s)))

    async def _tool(self, body: bytes) -> Response:
        invocation = _parse_tool(body)
        if invocation is None:
            return Response.json(400, {"error": "bad request"})
        self._sync_gateway_session()
        draft = request_draft(
            invocation.tool,
            channel=Channel.TYPED,
            route=Route.DIRECT,
            session=self.services.session,
        )
        cause = (await self.services.gateway.writer.append(draft)).event.id
        return await self._gateway_action(invocation, cause=cause)

    async def _security_route(self, _request: Request) -> Response:
        """Run the full self-audit, model hashes included; it can take a few seconds."""
        report = await run_audit(
            self.services,
            config_dir=self.services.config_dir,
            keychain=self.services.keychain,
            full=True,
        )
        self.services.audit_status = report.status
        return Response.json(200, audit_body(report))

    async def _why_route(self, request: Request) -> Response:
        """Explain an action by id, or the most recent one for an empty body."""
        action = _parse_why(request.body)
        if action is False:
            return Response.json(400, {"error": "bad request"})
        try:
            text = await self.services.gateway.explain(action)
        except NothingToExplainError:
            return Response.json(200, {"kind": "why", "text": NOTHING_TO_EXPLAIN})
        return Response.json(200, {"kind": "why", "text": text})

    async def _approvals_route(self, _request: Request) -> Response:
        cards: list[JsonValue] = [card_body(c) for c in self.services.gateway.approvals.cards()]
        return Response.json(200, {"kind": "approvals", "approvals": cards})

    async def _approve_route(self, request: Request) -> Response:
        """Grant an approval by id, with the code from the daemon terminal for tier 3.

        The body may hold nothing else: the action that runs is the one that was previewed.
        """
        parsed = _parse_grant(request.body, allow_code=True)
        if parsed is None:
            return Response.json(400, {"error": "bad request"})
        approval, code = parsed
        self._sync_gateway_session()
        try:
            outcome = await self.services.gateway.approve(
                approval, approver=Approver.TYPED, principal=PRINCIPAL, code=code
            )
        except OrvaneError as err:
            return Response.json(200, outcome_body(refusal(err)))
        return Response.json(200, outcome_body(acted(outcome, hold_s=self.services.gateway.hold_s)))

    async def _decline_route(self, request: Request) -> Response:
        parsed = _parse_grant(request.body, allow_code=False)
        if parsed is None:
            return Response.json(400, {"error": "bad request"})
        try:
            await self.services.gateway.decline(parsed[0])
        except OrvaneError as err:
            return Response.json(200, outcome_body(refusal(err)))
        return Response.json(200, outcome_body(Declined()))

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
        # What was said in that session is not kept in memory either.
        self.services.conversation.forget(SessionId(session_raw))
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


def _parse_utterance(body: bytes) -> tuple[str, bool] | None:
    try:
        payload = json.loads(body.decode())
        text = payload.get("text")
        cloud = payload.get("cloud", False)
    except (json.JSONDecodeError, KeyError, AttributeError):
        return None
    if not isinstance(text, str) or not isinstance(cloud, bool):
        return None
    return text, cloud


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


_TOOL_KEYS: Final = frozenset({"tool", "args"})
"""What a tool request may hold. `confirmed` is not among them: confirming is granting an
approval (ADR 0022), so no client can skip it by saying so."""


def _parse_tool(body: bytes) -> ToolInvocation | None:
    """Return the requested invocation, or None for a body that is not exactly a tool request."""
    try:
        payload = json.loads(body.decode())
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(payload, dict) or set(payload) - _TOOL_KEYS:
        return None
    tool, args = payload.get("tool"), payload.get("args", {})
    if not isinstance(tool, str) or not isinstance(args, dict):
        return None
    return ToolInvocation(tool, args)


def _parse_grant(body: bytes, *, allow_code: bool) -> tuple[str, str | None] | None:
    """Return the approval id and code of a grant or decline; None for any other body."""
    try:
        payload = json.loads(body.decode())
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    allowed = {"approval", "code"} if allow_code else {"approval"}
    if not isinstance(payload, dict) or set(payload) - allowed:
        return None
    approval, code = payload.get("approval"), payload.get("code")
    if not isinstance(approval, str) or not (code is None or isinstance(code, str)):
        return None
    return approval, code


def _parse_why(body: bytes) -> EventId | Literal[False] | None:
    """Return the action to explain, None for the most recent, or False for a bad body."""
    if not body.strip():
        return None
    try:
        payload = json.loads(body.decode())
    except (json.JSONDecodeError, UnicodeDecodeError):
        return False
    if not isinstance(payload, dict) or set(payload) - {"action"}:
        return False
    action = payload.get("action")
    if action is None:
        return None
    return EventId(action) if isinstance(action, str) else False


def audit_body(report: AuditReport) -> dict[str, JsonValue]:
    """The JSON form of a self-audit: overall status and every finding."""
    findings: list[JsonValue] = [
        {"check": f.check, "status": f.status.value, "detail": f.detail, "fix": f.fix}
        for f in report.findings
    ]
    return {"kind": "audit", "status": report.status.value, "findings": findings}
