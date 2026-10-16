"""Failures of the voice layer. Messages never quote transcripts or sentences."""

from __future__ import annotations

from orvane.common.errors import OrvaneError


class VoiceError(OrvaneError):
    """Base class for voice layer failures."""


class ProtocolError(VoiceError):
    """A frame between the audio process and the daemon is malformed, oversized or unsupported."""


class ConnectionClosedError(VoiceError):
    """The peer closed the voice connection cleanly, between frames."""


class TransportError(VoiceError):
    """The voice socket cannot be served safely: its directory or path is unsafe or taken."""


class VoiceUnavailableError(VoiceError):
    """The voice socket has no safe place: the per-user runtime directory is not set."""


class PeerNotTrustedError(TransportError):
    """The process at the other end of the voice socket belongs to another user."""


class SpeechEngineError(VoiceError):
    """A speech engine could not load its model, or failed on one request."""


class LatencyMarkError(VoiceError):
    """A latency stage was marked twice, out of order, or with a clock that ran backwards."""
