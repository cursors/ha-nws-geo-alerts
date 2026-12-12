"""Setup, reload and orphan cleanup tests. Home points are synthetic."""

import asyncio
from datetime import timedelta

import pytest

from homeassistant.config_entries import SOURCE_RECONFIGURE, ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

import custom_components.nws_geo_alerts as integration
from custom_components.nws_geo_alerts.const import (
    CONF_AREA,
    CONF_CONTACT,
    CONF_EVENT_TYPES,
    CONF_HOME_UGCS,
    DOMAIN,
    build_user_agent,
    entity_keys,
)
from custom_components.nws_geo_alerts.zones import ZoneCache

FEED = "https://api.weather.gov/alerts/active?area=XX"


def _entry(hass, options=None):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="XX",
        data={CONF_AREA: "XX", CONF_HOME_UGCS: ["XXC001"], CONF_CONTACT: "t@example.com"},
        options=options or {},
    )
    entry.add_to_hass(hass)
    return entry


async def test_setup_does_not_wait_for_zone_cache(hass, aioclient_mock, monkeypatch):
    aioclient_mock.get(FEED, json={"features": []})
    block = asyncio.Event()

    async def _blocked(self, now):
        await block.wait()

    monkeypatch.setattr(ZoneCache, "async_refresh_if_needed", _blocked)
    entry = _entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.zone_cache is not None
    block.set()
    await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_options_change_reloads_and_removes_orphan_entities(hass, aioclient_mock):
    aioclient_mock.get(FEED, json={"features": []})
    entry = _entry(hass, {CONF_EVENT_TYPES: ["Tornado Warning", "Flash Flood Warning"]})
    registry = er.async_get(hass)
    for key in ("tornado_warning_at_home", "flash_flood_warning_at_home", "geo_weather_alert_feed_stale"):
        registry.async_get_or_create(
            "binary_sensor", DOMAIN, f"{entry.entry_id}_{key}", config_entry=entry
        )
    other = MockConfigEntry(domain=DOMAIN, unique_id="TX", data=entry.data)
    other.add_to_hass(hass)
    registry.async_get_or_create(
        "binary_sensor", DOMAIN, f"{other.entry_id}_flash_flood_warning_at_home", config_entry=other
    )

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    first = entry.runtime_data
    ids = {e.unique_id for e in er.async_entries_for_config_entry(registry, entry.entry_id)}
    assert ids == {
        f"{entry.entry_id}_{key}"
        for key in entity_keys(["Tornado Warning", "Flash Flood Warning"])
    }

    hass.config_entries.async_update_entry(
        entry, options={CONF_EVENT_TYPES: ["Tornado Warning"]}
    )
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data is not first  # reloaded
    ids = {e.unique_id for e in er.async_entries_for_config_entry(registry, entry.entry_id)}
    assert ids == {f"{entry.entry_id}_{key}" for key in entity_keys(["Tornado Warning"])}
    assert not any("flash_flood" in unique_id for unique_id in ids)
    assert er.async_entries_for_config_entry(registry, other.entry_id)  # untouched


@pytest.fixture
def setup_calls(monkeypatch) -> list[str]:
    """Count real entry setups (the first one and every reload), and skip the zone fetch."""
    calls: list[str] = []
    real_setup = integration.async_setup_entry

    async def counting(hass, entry):
        calls.append(entry.entry_id)
        return await real_setup(hass, entry)

    async def _no_zone_refresh(self, now):
        return None

    monkeypatch.setattr(integration, "async_setup_entry", counting)
    monkeypatch.setattr(ZoneCache, "async_refresh_if_needed", _no_zone_refresh)
    return calls


def _ugc_only(ident: str, ugc: str) -> dict:
    end = (dt_util.utcnow() + timedelta(days=1)).isoformat()
    return {
        "type": "Feature",
        "geometry": None,
        "properties": {
            "id": ident,
            "event": "Tornado Warning",
            "status": "Actual",
            "messageType": "Alert",
            "sent": dt_util.utcnow().isoformat(),
            "ends": end,
            "expires": end,
            "geocode": {"UGC": [ugc]},
            "parameters": {},
        },
    }


def _feed_user_agents(aioclient_mock) -> list[str]:
    return [
        headers["User-Agent"]
        for _, url, _, headers in aioclient_mock.mock_calls
        if "/alerts/active" in str(url)
    ]


async def test_reconfigure_applies_and_reloads_once(hass, aioclient_mock, setup_calls):
    aioclient_mock.get(FEED, json={"features": [_ugc_only("tor-2", "XXC002")]})
    entry = _entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert len(setup_calls) == 1
    assert entry.runtime_data.data.assessments[0].classification == "regional"
    assert _feed_user_agents(aioclient_mock) == [build_user_agent("t@example.com")]

    aioclient_mock.mock_calls.clear()
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOME_UGCS: "XXC002", CONF_CONTACT: "new@example.com"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert len(setup_calls) == 2  # reloaded exactly once
    assert entry.state is ConfigEntryState.LOADED
    assert entry.unique_id == "XX"
    assert entry.data == {
        CONF_AREA: "XX", CONF_HOME_UGCS: ["XXC002"], CONF_CONTACT: "new@example.com"
    }
    # The new home UGC applies, and the new contact is in the feed request.
    assert entry.runtime_data.data.assessments[0].classification == "at_home"
    assert _feed_user_agents(aioclient_mock) == [build_user_agent("new@example.com")]


async def test_options_change_reloads_exactly_once(hass, aioclient_mock, setup_calls):
    aioclient_mock.get(FEED, json={"features": []})
    entry = _entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert len(setup_calls) == 1
    hass.config_entries.async_update_entry(entry, options={CONF_EVENT_TYPES: ["Tornado Warning"]})
    await hass.async_block_till_done()
    assert len(setup_calls) == 2
    assert entry.state is ConfigEntryState.LOADED


async def test_remove_entry_deletes_zone_store(hass, aioclient_mock, hass_storage, setup_calls):
    key = f"{DOMAIN}.zones_XX"
    hass_storage[key] = {
        "version": 1,
        "key": key,
        "data": {"version": 1, "area": "XX", "fetched_at": None, "zones": {}},
    }
    aioclient_mock.get(FEED, json={"features": []})
    entry = _entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert key in hass_storage

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert key not in hass_storage
