"""The Cloud Router's decision: whether a request's planning may use the cloud model (4.7).

Off unless the user enabled it, set a key and is under today's cap. Then a request the user marks
for the cloud uses it, carrying Public data only, unless the user also allowed Personal data, in
which case every planning call may. Quarantine reads never use it.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import final

from orvane.cloud_router.meter import CloudMeter
from orvane.cloud_router.settings import CloudSettings
from orvane.glassbox.egress_gate import Purpose


@final
class CloudRouter:
    """Chooses the cloud route for a request, or None for the local model."""

    def __init__(
        self, settings: CloudSettings, meter: CloudMeter, *, has_key: Callable[[], bool]
    ) -> None:
        """Decide from `settings`, today's `meter` count, and whether a key is set."""
        self._settings = settings
        self._meter = meter
        self._has_key = has_key

    @property
    def _carries_personal(self) -> bool:
        """Whether the user has allowed Personal data to the cloud (all planning, or voice)."""
        return self._settings.allow_personal or self._settings.prefer_cloud_for_voice

    @property
    def route_purpose(self) -> Purpose:
        """The egress route cloud calls take: Personal when the user allowed it, else Public."""
        return Purpose.CLOUD_PERSONAL if self._carries_personal else Purpose.CLOUD_PUBLIC

    def route(self, *, requested: bool, voice: bool = False) -> Purpose | None:
        """The cloud route for a request, or None to use the local model.

        Args:
            requested: The user asked for the cloud ("ask gemini ...").
            voice: The request came from speech; with `prefer_cloud_for_voice` it uses the cloud.
        """
        if not self._settings.enabled or not self._has_key() or not self._meter.allows():
            return None
        use = (
            requested
            or self._settings.allow_personal
            or (voice and self._settings.prefer_cloud_for_voice)
        )
        return self.route_purpose if use else None
