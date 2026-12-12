"""Binary sensors: per-type at-home and nearby, plus feed staleness.

No ``safety`` device class anywhere: its "Safe" label would imply safety.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .assess import AT_HOME, IMMEDIATE, NEARBY, Assessment
from .const import event_slug
from .coordinator import GeoAlertsCoordinator, NwsGeoConfigEntry
from .entity import GeoAlertsEntity, iso, of_type

PLATFORM = "binary_sensor"
NEARBY_CLASSES = frozenset({AT_HOME, IMMEDIATE, NEARBY})


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NwsGeoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the binary sensors."""
    coordinator = entry.runtime_data
    entities: list[GeoAlertsEntity] = []
    for event in coordinator.event_types:
        entities.append(AtHomeBinarySensor(coordinator, entry, event))
        entities.append(NearbyBinarySensor(coordinator, entry, event))
    entities.append(FeedStaleBinarySensor(coordinator, entry))
    async_add_entities(entities)


class _GeoBinarySensor(GeoAlertsEntity, BinarySensorEntity):
    _negatives = (False,)

    @property
    def is_on(self) -> bool | None:
        return self._resolve()[1]


class AtHomeBinarySensor(_GeoBinarySensor):
    """On while any alert of this event type covers home (classification at_home)."""

    def __init__(
        self, coordinator: GeoAlertsCoordinator, entry: NwsGeoConfigEntry, event: str
    ) -> None:
        super().__init__(
            coordinator, entry, PLATFORM, f"{event_slug(event)}_at_home", f"{event} at home"
        )
        self._event = event

    def _matching(self) -> list[Assessment]:
        return [
            a
            for a in of_type(self.coordinator.data, self._event)
            if a.classification == AT_HOME
        ]

    def _would_be(self) -> bool:
        return bool(self._matching())

    def _value_attributes(self) -> dict[str, Any]:
        matching = self._matching()
        top = matching[0] if matching else None
        return {
            "alert_id": top.alert.id if top else None,
            "ends": iso(top.alert.end_time) if top else None,
            "precision": top.precision if top else None,
            "count": len(matching),
        }


class NearbyBinarySensor(_GeoBinarySensor):
    """On while any alert of this event type is at home, immediate or nearby.

    This **includes at-home**: an alert covering home is also "nearby". The distances
    are the integration's thresholds (by default nearby means within 10 mi).
    """

    def __init__(
        self, coordinator: GeoAlertsCoordinator, entry: NwsGeoConfigEntry, event: str
    ) -> None:
        super().__init__(
            coordinator, entry, PLATFORM, f"{event_slug(event)}_nearby", f"{event} nearby"
        )
        self._event = event

    def _matching(self) -> list[Assessment]:
        return [
            a
            for a in of_type(self.coordinator.data, self._event)
            if a.classification in NEARBY_CLASSES
        ]

    def _would_be(self) -> bool:
        return bool(self._matching())

    def _value_attributes(self) -> dict[str, Any]:
        matching = self._matching()
        top = matching[0] if matching else None
        distance = top.distance_mi if top else None
        return {
            "alert_id": top.alert.id if top else None,
            "distance_mi": round(distance, 1) if distance is not None else None,
            "compass": top.compass if top else None,
            "count": len(matching),
        }


class FeedStaleBinarySensor(_GeoBinarySensor):
    """On when the feed is stale; unknown during the startup grace. Always available."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _always_available = True

    def __init__(self, coordinator: GeoAlertsCoordinator, entry: NwsGeoConfigEntry) -> None:
        super().__init__(
            coordinator,
            entry,
            PLATFORM,
            "geo_weather_alert_feed_stale",
            "Geo weather alert feed stale",
        )

    def _would_be(self) -> bool | None:
        return self._stale()

    def _value_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data
        cache = self.coordinator.zone_cache
        return {
            "consecutive_failures": data.consecutive_failures if data else 0,
            "last_error": data.last_error if data else None,
            "zone_cache_fetched_at": iso(cache.fetched_at),
            "zone_count": cache.zone_count,
            # Changes only when the zone cache loads or refreshes: the recorder stays quiet.
            "zone_vertex_count": cache.zone_vertex_count,
        }
