"""Redacted diagnostics. Never includes the home location or per-alert distances."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .assess import to_attr
from .const import CONF_CONTACT
from .coordinator import NwsGeoConfigEntry

REDACTED = "**REDACTED**"
TO_REDACT = {CONF_CONTACT}
# With public polygons, these would locate the home.
LOCATION_FIELDS = ("distance_mi", "bearing_deg", "compass")


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: NwsGeoConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data
    data = coordinator.data
    cache = coordinator.zone_cache

    assessments = []
    if data is not None:
        for assessment in data.assessments:
            attr = to_attr(assessment, include_text=False)
            for field in LOCATION_FIELDS:
                attr[field] = REDACTED
            assessments.append(attr)

    return {
        "config": async_redact_data(dict(entry.data), TO_REDACT),
        "options": async_redact_data(dict(entry.options), TO_REDACT),
        "coordinator": {
            "last_success": _iso(data.last_success) if data else None,
            "consecutive_failures": data.consecutive_failures if data else None,
            "last_error": data.last_error if data else None,
            "next_fetch_after": _iso(data.next_fetch_after) if data else None,
        },
        "zone_cache": {
            "zone_count": cache.zone_count,
            "zone_vertex_count": cache.zone_vertex_count,
            "fetched_at": _iso(cache.fetched_at),
            "missing_ugcs_seen": sorted(cache.missing_seen),
        },
        "assessments": assessments,
    }
