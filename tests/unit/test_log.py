import json
import logging

import pytest

from orvane.common.log import REDACTED, get_logger, redact


def test_non_secret_fields_pass_through_unchanged() -> None:
    assert redact({"tool": "files.move", "rung": 1}) == {"tool": "files.move", "rung": 1}


@pytest.mark.parametrize(
    "field",
    [
        "password",
        "Password",
        "passphrase",
        "secret",
        "client_secret",
        "token",
        "refresh_token",
        "api_key",
        "api-key",
        "apikey",
        "private_key",
        "credential",
        "credentials",
        "Authorization",
        "cookie",
    ],
)
def test_credential_like_fields_are_redacted(field: str) -> None:
    assert redact({field: "value"}) == {field: REDACTED}


def test_nested_credential_fields_are_redacted() -> None:
    clean = redact({"request": {"headers": {"Authorization": "Bearer z"}, "url": "u"}})
    assert clean == {"request": {"headers": {"Authorization": REDACTED}, "url": "u"}}


def test_redact_does_not_modify_its_input() -> None:
    original = {"token": "t", "nested": {"secret": "s"}}
    redact(original)
    assert original == {"token": "t", "nested": {"secret": "s"}}


def test_logger_writes_one_structured_json_object_per_event(
    caplog: pytest.LogCaptureFixture,
) -> None:
    log = get_logger("orvane.test.structured")
    with caplog.at_level(logging.INFO, logger="orvane.test.structured"):
        log.info("action.verified", tool="files.move", rung=1)
    assert [json.loads(r.getMessage()) for r in caplog.records] == [
        {"event": "action.verified", "rung": 1, "tool": "files.move"}
    ]


def test_logger_never_writes_secret_values(caplog: pytest.LogCaptureFixture) -> None:
    log = get_logger("orvane.test.secrets")
    with caplog.at_level(logging.DEBUG, logger="orvane.test.secrets"):
        # Fake credential values; the test proves they never reach the log output.
        log.debug("a", password="pw-123")  # noqa: S106
        log.info("b", api_key="key-456")
        log.warning("c", token="tok-789")  # noqa: S106
        log.error("d", nested={"secret": "sec-000"})
    output = caplog.text
    for value in ("pw-123", "key-456", "tok-789", "sec-000"):
        assert value not in output
    assert [r.levelno for r in caplog.records] == [
        logging.DEBUG,
        logging.INFO,
        logging.WARNING,
        logging.ERROR,
    ]


def test_events_below_the_enabled_level_are_not_formatted(
    caplog: pytest.LogCaptureFixture,
) -> None:
    log = get_logger("orvane.test.quiet")
    with caplog.at_level(logging.WARNING, logger="orvane.test.quiet"):
        log.info("ignored")
    assert caplog.records == []


def test_values_that_are_not_json_are_logged_as_text(caplog: pytest.LogCaptureFixture) -> None:
    log = get_logger("orvane.test.text")
    with caplog.at_level(logging.INFO, logger="orvane.test.text"):
        log.info("path.seen", path=object)
    assert json.loads(caplog.records[0].getMessage())["path"] == str(object)
