"""Constants for NWS Geo Alerts. Must not import Home Assistant."""

from __future__ import annotations

from collections.abc import Iterable

DOMAIN = "nws_geo_alerts"
PLATFORMS = ("binary_sensor", "sensor")
VERSION = "0.1.2"

# Config entry data keys.
CONF_AREA = "area"
CONF_HOME_UGCS = "home_ugcs"  # stored as list[str]
CONF_CONTACT = "contact"

# Config entry option keys.
CONF_SCAN_INTERVAL = "scan_interval"
CONF_IMMEDIATE_MI = "immediate_mi"
CONF_NEARBY_MI = "nearby_mi"
CONF_REGIONAL_MI = "regional_mi"
CONF_STALE_MINUTES = "stale_minutes"
CONF_EVENT_TYPES = "event_types"

DEFAULT_SCAN_SECONDS = 60
MIN_SCAN_SECONDS = 60
DEFAULT_IMMEDIATE_MI = 5.0
DEFAULT_NEARBY_MI = 10.0
DEFAULT_REGIONAL_MI = 20.0
DEFAULT_STALE_MINUTES = 5

DEFAULT_EVENT_TYPES = (
    "Tornado Warning",
    "Severe Thunderstorm Warning",
    "Flash Flood Warning",
)
EVENT_CATALOG = DEFAULT_EVENT_TYPES + (
    "Flood Warning",
    "Extreme Wind Warning",
    "Snow Squall Warning",
    "Dust Storm Warning",
    "Tornado Watch",
    "Severe Thunderstorm Watch",
    "Flash Flood Watch",
    "Flood Watch",
)
EVENT_PRIORITY = {
    "Tornado Warning": 0,
    "Severe Thunderstorm Warning": 1,
    "Flash Flood Warning": 2,
}
DEFAULT_EVENT_PRIORITY = 9

API_BASE = "https://api.weather.gov"
EARTH_RADIUS_MI = 3958.7613
BOUNDARY_TOLERANCE_MI = 0.0062137


def event_slug(event: str) -> str:
    """Return the entity-id slug for an event name."""
    return event.lower().replace(" ", "_")


def build_user_agent(contact: str) -> str:
    """Return the User-Agent header value."""
    return f"ha-nws-geo-alerts/{VERSION} ({contact})"


def entity_keys(event_types: Iterable[str]) -> list[str]:
    """Return every entity key for the tracked event types (unique_id = entry_id_key)."""
    keys: list[str] = []
    for event in event_types:
        slug = event_slug(event)
        keys += [
            f"{slug}_at_home",
            f"{slug}_nearby",
            f"nearest_{slug}_distance",
            f"nearest_{slug}_bearing",
        ]
    keys += [
        "property_weather_alert_count",
        "nearby_weather_alert_count",
        "regional_weather_alert_count",
        "highest_priority_property_alert",
        "geo_weather_alert_feed_stale",
        "geo_weather_alert_last_success",
    ]
    return keys
