"""Failures of the audio process. Messages never include audio or device output verbatim."""

from __future__ import annotations

from orvane.voice.errors import VoiceError


class AudioError(VoiceError):
    """Base class for audio process failures."""


class AudioConfigError(AudioError):
    """Endpointing settings are out of range or inconsistent."""


class AudioDeviceError(AudioError):
    """The microphone or speaker could not be opened, or stopped working."""


class PortalShortcutsError(AudioError):
    """xdg-desktop-portal GlobalShortcuts could not be opened or bound."""
