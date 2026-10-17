"""The shipped polkit policy grants only the user at an active session, and never keeps a grant."""

from __future__ import annotations

import re
from pathlib import Path

from orvane_daemon.polkit import POLICY_ACTION

POLICY = Path(__file__).resolve().parents[2] / "packaging/polkit/org.orvane.approve.policy"


def _defaults() -> dict[str, str]:
    text = POLICY.read_text(encoding="utf-8")
    return dict(re.findall(r"<(allow_any|allow_inactive|allow_active)>([^<]*)</\1>", text))


def test_the_policy_declares_the_action_the_daemon_checks() -> None:
    assert re.findall(r'<action id="([^"]+)">', POLICY.read_text(encoding="utf-8")) == [
        POLICY_ACTION
    ]


def test_only_an_active_local_session_can_grant_it_with_the_users_own_password() -> None:
    assert _defaults() == {"allow_any": "no", "allow_inactive": "no", "allow_active": "auth_self"}


def test_a_grant_is_never_kept_for_the_next_approval() -> None:
    assert "keep" not in POLICY.read_text(encoding="utf-8").split("<defaults>")[1]
