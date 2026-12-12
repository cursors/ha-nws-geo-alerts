"""Sensors: per-type nearest distance and bearing, aggregate counts, the highest-priority
property alert and the last successful fetch.

A nonexistent warning is never "0 miles away": with nothing matching, distance and
bearing are unknown. Distance 0 means home is inside the alert.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import UnitOfLength
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .assess import (
    AT_HOME,
    DISTANT,
    IMMEDIATE,
    NEARBY,
    REGIONAL,
    Assessment,
    to_attr,
)
from .const import event_slug
from .coordinator import GeoAlertsCoordinator, NwsGeoConfigEntry
from .entity import GeoAlertsEntity, iso, of_type

PLATFORM = "sensor"
MAX_STATE_LENGTH = 255
# The state: warnings at home, immediate or nearby, and watches and other non-warnings at
# home. Advisories and statements at home are tier 5 (in ``alerts``, never the state).
PRIORITY_MAX_TIER = 3
ALERTS_MAX_TIER = 5  # the ``alerts`` attribute: everything but distant
NONE_STATE = "none"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NwsGeoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors."""
    coordinator = entry.runtime_data
    entities: list[GeoAlertsEntity] = []
    for event in coordinator.event_types:
        entities.append(NearestDistanceSensor(coordinator, entry, event))
        entities.append(NearestBearingSensor(coordinator, entry, event))
    entities += [
        CountSensor(
            coordinator, entry, "property_weather_alert_count",
            "Property weather alert count", frozenset({AT_HOME}),
        ),
        CountSensor(
            coordinator, entry, "nearby_weather_alert_count",
            "Nearby weather alert count", frozenset({IMMEDIATE, NEARBY}),
        ),
        CountSensor(
            coordinator, entry, "regional_weather_alert_count",
            "Regional weather alert count", frozenset({REGIONAL}),
        ),
        HighestPrioritySensor(coordinator, entry),
        LastSuccessSensor(coordinator, entry),
    ]
    async_add_entities(entities)


class _GeoSensor(GeoAlertsEntity, SensorEntity):
    @property
    def native_value(self) -> Any:
        return self._resolve()[1]


def nearest(assessments: list[Assessment]) -> tuple[Assessment | None, Assessment | None]:
    """Return (nearest with a distance, top one without) among the non-distant.

    Only an assessment with a distance supplies a number. A distance of 0 always means
    geometry confirmed home is inside; an alert at home only by the home-UGC rule has no
    distance, so it never reads as 0. The second item is set only when no non-distant
    assessment has a distance. ``assessments`` are ranked, so ties keep rank order.
    """
    candidates = [a for a in assessments if a.classification != DISTANT]
    known = [a for a in candidates if a.distance_mi is not None]
    if known:
        return min(known, key=lambda a: a.distance_mi), None
    without = [a for a in candidates if a.distance_mi is None]
    return None, (without[0] if without else None)


class _NearestSensor(_GeoSensor):
    """Shared selection for the distance and bearing sensors of one event type."""

    def __init__(
        self,
        coordinator: GeoAlertsCoordinator,
        entry: NwsGeoConfigEntry,
        event: str,
        key: str,
        name: str,
    ) -> None:
        super().__init__(coordinator, entry, PLATFORM, key, name)
        self._event = event

    def _nearest(self) -> tuple[Assessment | None, Assessment | None]:
        return nearest(of_type(self.coordinator.data, self._event))

    def _common_attributes(self) -> dict[str, Any]:
        known, unknown = self._nearest()
        top = known or unknown
        return {
            "alert_id": top.alert.id if top else None,
            "ends": iso(top.alert.end_time) if top else None,
            "classification": top.classification if top else None,
            "precision": top.precision if top else None,
            "compass": known.compass if known else None,
        }


class NearestDistanceSensor(_NearestSensor):
    """Miles to the nearest non-distant alert of this type; 0 only when geometry (the
    alert's polygon or its zone geometry) confirms home is inside.

    Unknown when nothing matches, and when no matching alert has a distance (unknown
    geometry, or at home only by the home-UGC rule); the attributes then describe the
    top such alert, for example ``classification: at_home``.
    """

    _attr_device_class = SensorDeviceClass.DISTANCE
    _attr_native_unit_of_measurement = UnitOfLength.MILES
    _attr_suggested_display_precision = 1

    def __init__(
        self, coordinator: GeoAlertsCoordinator, entry: NwsGeoConfigEntry, event: str
    ) -> None:
        slug = event_slug(event)
        super().__init__(
            coordinator, entry, event, f"nearest_{slug}_distance", f"Nearest {event} distance"
        )

    def _would_be(self) -> float | None:
        known, _ = self._nearest()
        if known is None or known.distance_mi is None:
            return None
        return round(float(known.distance_mi), 2)

    def _value_attributes(self) -> dict[str, Any]:
        return self._common_attributes()


class NearestBearingSensor(_NearestSensor):
    """Bearing (degrees) from home to the nearest alert of this type.

    Unknown when home is inside (bearing undefined), and when the nearest has no bearing.
    """

    _attr_native_unit_of_measurement = "°"
    _attr_suggested_display_precision = 0

    def __init__(
        self, coordinator: GeoAlertsCoordinator, entry: NwsGeoConfigEntry, event: str
    ) -> None:
        slug = event_slug(event)
        super().__init__(
            coordinator, entry, event, f"nearest_{slug}_bearing", f"Nearest {event} bearing"
        )

    def _would_be(self) -> int | None:
        known, _ = self._nearest()
        if known is None or known.bearing_deg is None or known.distance_mi == 0:
            return None
        return int(round(known.bearing_deg)) % 360

    def _value_attributes(self) -> dict[str, Any]:
        attrs = self._common_attributes()
        known, _ = self._nearest()
        distance = known.distance_mi if known else None
        attrs["distance_mi"] = round(distance, 1) if distance is not None else None
        return attrs


class CountSensor(_GeoSensor):
    """Number of active alerts (all event types) in the given classifications."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _negatives = (0,)

    def __init__(
        self,
        coordinator: GeoAlertsCoordinator,
        entry: NwsGeoConfigEntry,
        key: str,
        name: str,
        classifications: frozenset[str],
    ) -> None:
        super().__init__(coordinator, entry, PLATFORM, key, name)
        self._classifications = classifications

    def _would_be(self) -> int:
        data = self.coordinator.data
        if data is None:
            return 0
        return sum(1 for a in data.assessments if a.classification in self._classifications)


class HighestPrioritySensor(_GeoSensor):
    """The event of the top-ranked tier 0-3 alert, else ``none``.

    The ``alerts`` attribute (every non-distant alert, with text) is not recorded.
    """

    _negatives = (NONE_STATE,)

    def __init__(self, coordinator: GeoAlertsCoordinator, entry: NwsGeoConfigEntry) -> None:
        super().__init__(
            coordinator,
            entry,
            PLATFORM,
            "highest_priority_property_alert",
            "Highest priority property alert",
        )

    def _top(self) -> Assessment | None:
        data = self.coordinator.data
        if data is None:
            return None
        for a in data.assessments:  # already ranked
            if a.tier <= PRIORITY_MAX_TIER:
                return a
        return None

    def _would_be(self) -> str:
        top = self._top()
        return top.alert.event[:MAX_STATE_LENGTH] if top else NONE_STATE

    def _value_attributes(self) -> dict[str, Any]:
        top = self._top()
        data = self.coordinator.data
        distance = top.distance_mi if top else None
        return {
            "classification": top.classification if top else None,
            "precision": top.precision if top else None,
            "distance_mi": round(distance, 1) if distance is not None else None,
            "compass": top.compass if top else None,
            "ends": iso(top.alert.end_time) if top else None,
            "alert_id": top.alert.id if top else None,
            "level": top.alert.level if top else None,
            "alerts": [
                to_attr(a, include_text=True)
                for a in (data.assessments if data else [])
                if a.tier <= ALERTS_MAX_TIER
            ],
        }


class LastSuccessSensor(_GeoSensor):
    """Time of the last successful feed fetch. Always available."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _always_available = True

    def __init__(self, coordinator: GeoAlertsCoordinator, entry: NwsGeoConfigEntry) -> None:
        super().__init__(
            coordinator,
            entry,
            PLATFORM,
            "geo_weather_alert_last_success",
            "Geo weather alert last success",
        )

    def _would_be(self) -> datetime | None:
        data = self.coordinator.data
        return data.last_success if data else None
