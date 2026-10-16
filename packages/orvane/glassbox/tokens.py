"""Capability tokens: scoped, short-lived grants to run one tool invocation (U8 v1)."""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Final, final

from orvane.action.types import Args, ToolInvocation
from orvane.glassbox.errors import TokenExpiredError, TokenMismatchError
from orvane.kernel.canonical import canonical_json

DEFAULT_TTL: Final = timedelta(seconds=120)


def args_digest(args: Args) -> str:
    """Stable digest of tool arguments for token binding."""
    return canonical_json(args).decode("utf-8")


@dataclass(frozen=True, slots=True)
class CapabilityToken:
    """One minted grant."""

    token_id: str
    tool: str
    digest: str
    principal: str
    expires_at: datetime
    uses_remaining: int = 1


@final
@dataclass
class TokenStore:
    """In-memory token store for one daemon process."""

    _tokens: dict[str, CapabilityToken] = field(default_factory=dict)

    def mint(
        self,
        invocation: ToolInvocation,
        *,
        principal: str,
        ttl: timedelta = DEFAULT_TTL,
    ) -> CapabilityToken:
        """Create and store a token authorizing exactly `invocation`."""
        now = datetime.now(tz=UTC)
        token = CapabilityToken(
            token_id=secrets.token_urlsafe(16),
            tool=invocation.tool,
            digest=args_digest(invocation.args),
            principal=principal,
            expires_at=now + ttl,
        )
        self._tokens[token.token_id] = token
        return token

    def revoke_all(self) -> int:
        """Revoke every outstanding token, so none minted before now can be used.

        Returns:
            How many tokens were revoked.
        """
        revoked = len(self._tokens)
        self._tokens.clear()
        return revoked

    def consume(self, invocation: ToolInvocation, *, principal: str, token_id: str) -> None:
        """Consume `token_id` if it authorizes `invocation`.

        Raises:
            TokenMismatchError: If the token is unknown or does not match.
            TokenExpiredError: If the token expired or has no uses left.
        """
        token = self._tokens.get(token_id)
        if token is None:
            raise TokenMismatchError("unknown capability token")
        now = datetime.now(tz=UTC)
        if now >= token.expires_at or token.uses_remaining < 1:
            self._tokens.pop(token_id, None)
            raise TokenExpiredError("capability token expired")
        if token.principal != principal or token.tool != invocation.tool:
            raise TokenMismatchError("capability token does not match this action")
        if token.digest != args_digest(invocation.args):
            raise TokenMismatchError("capability token does not match these arguments")
        remaining = token.uses_remaining - 1
        if remaining == 0:
            del self._tokens[token.token_id]
        else:
            self._tokens[token.token_id] = CapabilityToken(
                token_id=token.token_id,
                tool=token.tool,
                digest=token.digest,
                principal=token.principal,
                expires_at=token.expires_at,
                uses_remaining=remaining,
            )


@final
@dataclass(slots=True)
class BoundTokenGate:
    """Binds one token id for a single runner invocation."""

    store: TokenStore
    token_id: str

    def consume(self, invocation: ToolInvocation, *, principal: str) -> None:
        """Consume the bound token if it matches `invocation`."""
        self.store.consume(invocation, principal=principal, token_id=self.token_id)
