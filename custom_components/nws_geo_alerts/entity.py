"""Base entity and the shared state rule.

Cardinal rule: "no warning" (off, or distance unknown) must never be confused with "the
feed is down" (unavailable). Every platform class computes only its would-be value; the
decision between available, unknown and that value is made here, in ``resolve_state``.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime
from typing import Any

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .assess import Assessment
from .const import DOMAIN
from .coordinator import GeoAlertsCoordinator, GeoAlertsData, NwsGeoConfigEntry

DEVICE_NAME = "NWS"

# Recorder: alert lists, free text and storm motion change often and are large.
UNRECORDED_ATTRIBUTES = frozenset(
    {
        "alerts",
        "description",
        "instruction",
        "headline",
        "motion_from_deg",
        "motion_toward",
        "motion_speed_mph",
    }
)


def is_affirmative(value: Any, negatives: Collection[Any]) -> bool:
    """Return True when ``value`` reports something (on, nonzero, not none).

    ``None`` is never affirmative. ``negatives`` lists the platform's "nothing" values
    (``False`` for binary sensors, ``0`` for counts, ``"none"`` for the priority
    sensor); a distance of 0 (home is inside) is affirmative.
    """
    if value is None:
        return False
    return not any(type(value) is type(neg) and value == neg for neg in negatives)


def resolve_state(stale: bool | None, value: Any, affirmative: bool) -> tuple[bool, Any]:
    """Return ``(available, state value)`` for a would-be ``value``.

    - ``stale is None`` (no success yet, still in the startup grace): available, unknown.
    - fresh: available, the value (``None`` renders as unknown).
    - stale: an affirmative last-known value is kept (with ``stale: true``); anything
      else is unavailable, because a dead feed must never read as all-clear. This also
      covers "no success yet, past the grace".
    """
    if stale is None:
        return True, None
    if not stale:
        return True, value
    if affirmative:
        return True, value
    return False, None


def iso(value: datetime | None) -> str | None:
    """Return an ISO string, or None."""
    return value.isoformat() if value is not None else None


def of_type(data: GeoAlertsData | None, event: str) -> list[Assessment]:
    """Return the (ranked) assessments whose event is exactly ``event``."""
    if data is None:
        return []
    return [a for a in data.assessments if a.alert.event == event]


class GeoAlertsEntity(CoordinatorEntity[GeoAlertsCoordinator]):
    """Base class: explicit entity_id, one service device ("NWS"), the shared state rule.

    Subclasses implement ``_would_be()`` (the value from fresh data) and
    ``_value_attributes()``; set ``_negatives`` to their "nothing" values; and set
    ``_always_available`` for the feed-health entities.
    """

    # Friendly name = device name "NWS" + entity name, e.g. "NWS Tornado Warning at home".
    _attr_has_entity_name = True
    _unrecorded_attributes = UNRECORDED_ATTRIBUTES
    _negatives: Collection[Any] = ()
    _always_available = False

    def __init__(
        self,
        coordinator: GeoAlertsCoordinator,
        entry: NwsGeoConfigEntry,
        platform: str,
        key: str,
        name: str,
    ) -> None:
        super().__init__(coordinator)
        self.entity_id = f"{platform}.{key}"
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_name = name
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=DEVICE_NAME,
            entry_type=DeviceEntryType.SERVICE,
            manufacturer="National Weather Service (data)",
        )
        self._render_now: datetime | None = None

    # --- state rendering --------------------------------------------------------

    @callback
    def async_write_ha_state(self) -> None:
        """Write state with one "now" so available, state and attributes agree."""
        self._render_now = dt_util.utcnow()
        try:
            super().async_write_ha_state()
        finally:
            self._render_now = None

    def _now(self) -> datetime:
        return self._render_now or dt_util.utcnow()

    def _stale(self) -> bool | None:
        data = self.coordinator.data
        if data is None:
            return None
        return data.is_stale(
            self._now(), self.coordinator.stale_after, self.coordinator.started_at
        )

    def _would_be(self) -> Any:
        raise NotImplementedError

    def _value_attributes(self) -> dict[str, Any]:
        return {}

    def _resolve(self) -> tuple[bool, Any]:
        value = self._would_be()
        if self._always_available:
            return True, value
        return resolve_state(self._stale(), value, is_affirmative(value, self._negatives))

    @property
    def available(self) -> bool:
        return self._resolve()[0]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        stale = self._stale()
        attrs = self._value_attributes()
        attrs["stale"] = bool(stale)
        if stale:
            # Present only while stale: constant then, so the recorder stays quiet.
            data = self.coordinator.data
            attrs["data_as_of"] = iso(data.data_as_of if data else None)
        return attrs
