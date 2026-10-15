"""Capability tokens bind one principal, tool and argument digest."""

import pytest

from orvane.action.types import ToolInvocation
from orvane.glassbox.errors import TokenMismatchError
from orvane.glassbox.tokens import BoundTokenGate, TokenStore


def test_token_rejects_mismatched_arguments() -> None:
    store = TokenStore()
    invocation = ToolInvocation("files.create_folder", {"path": "a"})
    token = store.mint(invocation, principal="user:test")
    gate = BoundTokenGate(store, token.token_id)
    with pytest.raises(TokenMismatchError):
        gate.consume(ToolInvocation("files.create_folder", {"path": "b"}), principal="user:test")


def test_token_rejects_wrong_principal() -> None:
    store = TokenStore()
    invocation = ToolInvocation("system.set_volume", {"level": 10})
    token = store.mint(invocation, principal="user:a")
    gate = BoundTokenGate(store, token.token_id)
    with pytest.raises(TokenMismatchError):
        gate.consume(invocation, principal="user:b")
