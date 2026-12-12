"""NWS Geo Alerts: NWS alerts classified by their geographic relation to home.

Home Assistant imports are deferred into the functions so that the pure-Python modules
(``geo``, ``assess``, ``alerts``, ``lifecycle``, ``const``) stay importable, and unit
testable, without Home Assistant installed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from .coordinator import GeoAlertsCoordinator, NwsGeoConfigEntry


async def async_setup_entry(hass: HomeAssistant, entry: NwsGeoConfigEntry) -> bool:
    """Set up a config entry."""
    from .const import CONF_AREA, CONF_CONTACT, PLATFORMS, build_user_agent
    from .coordinator import GeoAlertsCoordinator
    from .zones import ZoneCache

    zone_cache = ZoneCache(
        hass, entry.data[CONF_AREA], build_user_agent(entry.data[CONF_CONTACT])
    )
    await zone_cache.async_load()  # never raises; the coordinator starts the refresh
    coordinator = GeoAlertsCoordinator(hass, entry, zone_cache)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    _remove_orphan_entities(hass, entry, coordinator)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


def _remove_orphan_entities(
    hass: HomeAssistant, entry: NwsGeoConfigEntry, coordinator: GeoAlertsCoordinator
) -> None:
    """Remove registry entries for event types that are no longer tracked."""
    from homeassistant.helpers import entity_registry as er

    from .const import entity_keys

    wanted = {f"{entry.entry_id}_{key}" for key in entity_keys(coordinator.event_types)}
    registry = er.async_get(hass)
    for reg_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
        if reg_entry.unique_id not in wanted:
            registry.async_remove(reg_entry.entity_id)


async def _async_options_updated(hass: HomeAssistant, entry: NwsGeoConfigEntry) -> None:
    """Reload once after an options change or a reconfigure (data change)."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: NwsGeoConfigEntry) -> bool:
    """Unload a config entry."""
    from .const import PLATFORMS

    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: NwsGeoConfigEntry) -> None:
    """Delete the entry's persisted zone cache when the entry is removed."""
    from .const import CONF_AREA
    from .zones import async_remove_store

    area = entry.data.get(CONF_AREA)
    if area:
        await async_remove_store(hass, area)
