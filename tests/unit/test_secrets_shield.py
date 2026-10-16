"""The Secrets Shield finds passwords and keys precisely and leaves everything else alone."""

from __future__ import annotations

import pytest

from orvane.common.secrets_shield import SECRET_MARK, SecretKind, find_secrets, shield

JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.dBjftJeZ4CVPmB92K27uhbUJU1p1r_wW1gFWFOEjXk"
_ARMOUR = "-" * 5
# Built from parts so this fake key never matches the repository's private-key commit hook.
PEM = (
    f"{_ARMOUR}BEGIN OPENSSH PRIVATE KEY{_ARMOUR}\n"
    "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW\n"
    f"{_ARMOUR}END OPENSSH PRIVATE KEY{_ARMOUR}"
)


@pytest.mark.parametrize(
    ("text", "secret", "kind"),
    [
        (f"my key is {PEM} ok", PEM, SecretKind.PRIVATE_KEY),
        ("aws AKIAIOSFODNN7EXAMPLE here", "AKIAIOSFODNN7EXAMPLE", SecretKind.CLOUD_KEY),
        (
            "token ghp_aBcDeFgHiJkLmNoPqRsTuVwXyZ0123456789 used",
            "ghp_aBcDeFgHiJkLmNoPqRsTuVwXyZ0123456789",
            SecretKind.API_TOKEN,
        ),
        (
            "github_pat_11ABCDEFG0123456789_abcdefghijklmnopqrstuvwxyzABCDEFGHIJ",
            "github_pat_11ABCDEFG0123456789_abcdefghijklmnopqrstuvwxyzABCDEFGHIJ",
            SecretKind.API_TOKEN,
        ),
        (
            "use sk-proj-Abc123Def456Ghi789Jkl012Mno345Pqr678 now",
            "sk-proj-Abc123Def456Ghi789Jkl012Mno345Pqr678",
            SecretKind.API_TOKEN,
        ),
        (
            "sk-ant-api03-AbCdEfGhIjKlMnOpQrStUvWxYz0123456789-abc",
            "sk-ant-api03-AbCdEfGhIjKlMnOpQrStUvWxYz0123456789-abc",
            SecretKind.API_TOKEN,
        ),
        (
            "slack xoxb-example-slack-token-for-tests",
            "xoxb-example-slack-token-for-tests",
            SecretKind.API_TOKEN,
        ),
        (
            "maps AIzaSyA1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q key",
            "AIzaSyA1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q",
            SecretKind.CLOUD_KEY,
        ),
        (f"jwt {JWT}", JWT, SecretKind.API_TOKEN),
        (
            "Authorization: Bearer 3f9a8b7c6d5e4f3a2b1c0d9e8f7a6b5c",
            "3f9a8b7c6d5e4f3a2b1c0d9e8f7a6b5c",
            SecretKind.API_TOKEN,
        ),
        ("my password is hunter2!", "hunter2!", SecretKind.PASSWORD),
        ("password: correct horse", "correct", SecretKind.PASSWORD),
        ("API_KEY=abc123def456", "abc123def456", SecretKind.PASSWORD),
        ("the pin is 4921", "4921", SecretKind.PASSWORD),
        ("card 4111 1111 1111 1111 expires", "4111 1111 1111 1111", SecretKind.CARD),
        ("card 4111-1111-1111-1111", "4111-1111-1111-1111", SecretKind.CARD),
    ],
)
def test_each_kind_of_secret_is_found_and_only_it_is_replaced(
    text: str, secret: str, kind: SecretKind
) -> None:
    findings = find_secrets(text)

    assert [(f.kind, text[f.start : f.end]) for f in findings] == [(kind, secret)]
    assert shield(text) == text.replace(secret, SECRET_MARK)


@pytest.mark.parametrize(
    "text",
    [
        "move ~/Documents/report-2026-10-16.pdf to the archive",
        "set the volume to 40",
        "call me at 0712 345 678",
        "order 4111 1111 1111 1112 is not a card",  # fails the Luhn check
        "the session is ses_3f9a8b7c6d5e4f3a and the event evt_" + "a" * 32,
        "open firefox-esr and github.com",
        "what is a password manager?",
        "open the PIN settings",
        "the word token appears here, and so does key",
        "skeleton keys and sk- prefixes alone",
    ],
)
def test_ordinary_text_is_left_alone(text: str) -> None:
    assert find_secrets(text) == ()
    assert shield(text) == text


def test_several_secrets_are_all_replaced_in_order() -> None:
    text = "password: one and AKIAIOSFODNN7EXAMPLE and pin 1234"

    assert shield(text) == f"password: {SECRET_MARK} and {SECRET_MARK} and pin {SECRET_MARK}"


def test_a_different_mark_can_be_used_for_speech() -> None:
    assert shield("my password is hunter2", replacement="a secret") == "my password is a secret"


def test_overlapping_detections_are_replaced_once() -> None:
    text = "password=ghp_aBcDeFgHiJkLmNoPqRsTuVwXyZ0123456789"

    assert shield(text) == f"password={SECRET_MARK}"
