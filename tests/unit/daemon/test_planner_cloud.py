"""Cloud fallback logging on the planner path."""

from __future__ import annotations

from orvane.cognition.errors import ModelProtocolError, ModelUnavailableError
from orvane.glassbox.egress_gate import DenialReason, EgressDeniedError, Purpose
from orvane_daemon.planner import _cloud_fallback_log_fields


def test_unavailable_includes_http_status_when_present() -> None:
    failure = ModelUnavailableError("the cloud model refused the call (429)", http_status=429)
    assert _cloud_fallback_log_fields(failure) == {
        "reason": "ModelUnavailableError",
        "http_status": 429,
    }


def test_unavailable_without_http_status_omits_the_field() -> None:
    failure = ModelUnavailableError("the model runtime cannot be reached")
    assert _cloud_fallback_log_fields(failure) == {"reason": "ModelUnavailableError"}


def test_other_model_errors_only_name_the_type() -> None:
    assert _cloud_fallback_log_fields(ModelProtocolError("blocked")) == {
        "reason": "ModelProtocolError"
    }


def test_egress_denial_only_names_the_type() -> None:
    failure = EgressDeniedError(Purpose.CLOUD_PUBLIC, DenialReason.SCHEME)
    assert _cloud_fallback_log_fields(failure) == {"reason": "EgressDeniedError"}
