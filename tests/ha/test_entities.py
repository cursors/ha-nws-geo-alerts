"""Entity state tests, driven through a mocked feed.

Home points are synthetic (40.0, -100.0), far from the owner. Cardinal rules under test:
"no warning" (off, or distance unknown) is never confused with "feed down"
(unavailable); a nonexistent warning is never "0 miles away"; a dead feed never reads
as all-clear.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest

from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity_platform import async_get_platforms
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.nws_geo_alerts.const import (
    CONF_AREA,
    CONF_CONTACT,
    CONF_HOME_UGCS,
    DEFAULT_EVENT_TYPES,
    DOMAIN,
    entity_keys,
)
from custom_components.nws_geo_alerts.zones import ZoneCache

FEED = "https://api.weather.gov/alerts/active?area=XX"
HOME_LAT, HOME_LON = 40.0, -100.0
T0 = datetime(2026, 12, 5, 20, 0, tzinfo=dt_util.UTC)

TOR_AT_HOME = "binary_sensor.tornado_warning_at_home"
TOR_NEARBY = "binary_sensor.tornado_warning_nearby"
TOR_DIST = "sensor.nearest_tornado_warning_distance"
TOR_BEAR = "sensor.nearest_tornado_warning_bearing"
FFW_AT_HOME = "binary_sensor.flash_flood_warning_at_home"
FFW_DIST = "sensor.nearest_flash_flood_warning_distance"
PROPERTY_COUNT = "sensor.property_weather_alert_count"
NEARBY_COUNT = "sensor.nearby_weather_alert_count"
REGIONAL_COUNT = "sensor.regional_weather_alert_count"
HIGHEST = "sensor.highest_priority_property_alert"
FEED_STALE = "binary_sensor.geo_weather_alert_feed_stale"
LAST_SUCCESS = "sensor.geo_weather_alert_last_success"

# Every Global Constraints entity ID for the default tracked types.
EXPECTED_IDS = {
    "binary_sensor.tornado_warning_at_home",
    "binary_sensor.tornado_warning_nearby",
    "sensor.nearest_tornado_warning_distance",
    "sensor.nearest_tornado_warning_bearing",
    "binary_sensor.severe_thunderstorm_warning_at_home",
    "binary_sensor.severe_thunderstorm_warning_nearby",
    "sensor.nearest_severe_thunderstorm_warning_distance",
    "sensor.nearest_severe_thunderstorm_warning_bearing",
    "binary_sensor.flash_flood_warning_at_home",
    "binary_sensor.flash_flood_warning_nearby",
    "sensor.nearest_flash_flood_warning_distance",
    "sensor.nearest_flash_flood_warning_bearing",
    "sensor.property_weather_alert_count",
    "sensor.nearby_weather_alert_count",
    "sensor.regional_weather_alert_count",
    "sensor.highest_priority_property_alert",
    "binary_sensor.geo_weather_alert_feed_stale",
    "sensor.geo_weather_alert_last_success",
}


# --- helpers ----------------------------------------------------------------------


def _box(lat: float, lon: float, half: float = 0.05) -> dict:
    return {
        "type": "Polygon",
        "coordinates": [
            [
                [lon - half, lat - half],
                [lon + half, lat - half],
                [lon + half, lat + half],
                [lon - half, lat + half],
                [lon - half, lat - half],
            ]
        ],
    }


def _feature(
    ident: str,
    event: str = "Tornado Warning",
    geometry: dict | None = None,
    ends: datetime | None = None,
    ugc: tuple[str, ...] = (),
) -> dict:
    ends = ends or T0 + timedelta(hours=2)
    return {
        "type": "Feature",
        "geometry": geometry,
        "properties": {
            "id": ident,
            "event": event,
            "status": "Actual",
            "messageType": "Alert",
            "sent": (T0 - timedelta(minutes=5)).isoformat(),
            "ends": ends.isoformat(),
            "expires": ends.isoformat(),
            "geocode": {"UGC": list(ugc)},
            "description": "A synthetic test description.",
            "instruction": "A synthetic test instruction.",
            "parameters": {},
        },
    }


def _body(*features: dict) -> dict:
    return {"type": "FeatureCollection", "features": list(features)}


# Synthetic geometry around the synthetic home (distances from geo.relate):
INSIDE = _box(HOME_LAT, HOME_LON)  # home inside
EAST_7_9 = _box(HOME_LAT, HOME_LON + 0.2)  # 7.94 mi, bearing 90 (E): nearby
EAST_18_5 = _box(HOME_LAT, HOME_LON + 0.4)  # 18.52 mi: regional
NORTH_0_7 = _box(HOME_LAT + 0.06, HOME_LON)  # 0.69 mi, bearing 0 (N): immediate
NORTH_65 = _box(HOME_LAT + 1.0, HOME_LON)  # 65.6 mi: distant


@pytest.fixture(autouse=True)
def _setup_env(hass, freezer, monkeypatch):
    freezer.move_to(T0)
    hass.config.latitude = HOME_LAT
    hass.config.longitude = HOME_LON
    hass.config.units = US_CUSTOMARY_SYSTEM

    async def _no_zone_refresh(self, now):
        return None

    monkeypatch.setattr(ZoneCache, "async_refresh_if_needed", _no_zone_refresh)


def _zones(monkeypatch, table: dict[str, dict]) -> None:
    """Serve cached zone geometry from ``table`` (UGC -> geometry)."""

    def lookup(self, ugcs):
        found = [table[u] for u in ugcs if u in table]
        return found, [u for u in ugcs if u not in table]

    monkeypatch.setattr(ZoneCache, "lookup", lookup)


async def _setup(hass, aioclient_mock, **feed: Any) -> MockConfigEntry:
    aioclient_mock.get(FEED, **feed)
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="XX",
        data={CONF_AREA: "XX", CONF_HOME_UGCS: ["XXC001"], CONF_CONTACT: "t@example.com"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _tick(hass, aioclient_mock, freezer, entry, at: timedelta, **feed: Any) -> None:
    """Move to T0 + ``at``, swap the feed response (if given) and run one cycle."""
    freezer.move_to(T0 + at)
    if feed:
        aioclient_mock.clear_requests()
        aioclient_mock.get(FEED, **feed)
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()


def _state(hass, entity_id: str) -> str:
    state = hass.states.get(entity_id)
    assert state is not None, entity_id
    return state.state


def _attrs(hass, entity_id: str) -> dict:
    return dict(hass.states.get(entity_id).attributes)


def _our_states(hass, entry) -> list:
    registry = er.async_get(hass)
    return [
        hass.states.get(e.entity_id)
        for e in er.async_entries_for_config_entry(registry, entry.entry_id)
    ]


def _entities(hass) -> dict:
    found = {}
    for platform in async_get_platforms(hass, DOMAIN):
        found.update(platform.entities)
    return found


# --- tests --------------------------------------------------------------------------


async def test_no_warning_states(hass, aioclient_mock):
    await _setup(hass, aioclient_mock, json=_body())
    for event in ("tornado_warning", "severe_thunderstorm_warning", "flash_flood_warning"):
        assert _state(hass, f"binary_sensor.{event}_at_home") == STATE_OFF
        assert _state(hass, f"binary_sensor.{event}_nearby") == STATE_OFF
        # A nonexistent warning is never "0 miles away".
        assert _state(hass, f"sensor.nearest_{event}_distance") == STATE_UNKNOWN
        assert _state(hass, f"sensor.nearest_{event}_bearing") == STATE_UNKNOWN
    for count in (PROPERTY_COUNT, NEARBY_COUNT, REGIONAL_COUNT):
        assert _state(hass, count) == "0"
    assert _state(hass, HIGHEST) == "none"
    assert _state(hass, FEED_STALE) == STATE_OFF
    assert _state(hass, LAST_SUCCESS) == T0.isoformat()
    assert _attrs(hass, TOR_AT_HOME)["stale"] is False
    assert _attrs(hass, TOR_AT_HOME)["count"] == 0
    assert _attrs(hass, FEED_STALE)["zone_vertex_count"] == 0


async def test_inside_states(hass, aioclient_mock):
    await _setup(hass, aioclient_mock, json=_body(_feature("tor-in", geometry=INSIDE)))
    assert _state(hass, TOR_AT_HOME) == STATE_ON
    assert _attrs(hass, TOR_AT_HOME).items() >= {
        "alert_id": "tor-in",
        "precision": "polygon",
        "count": 1,
        "ends": (T0 + timedelta(hours=2)).isoformat(),
    }.items()
    assert _state(hass, TOR_NEARBY) == STATE_ON  # nearby includes at-home
    assert _state(hass, TOR_DIST) == "0.0"
    assert _state(hass, TOR_BEAR) == STATE_UNKNOWN  # bearing undefined when inside
    assert _attrs(hass, TOR_BEAR)["alert_id"] == "tor-in"
    assert _state(hass, PROPERTY_COUNT) == "1"
    assert _state(hass, NEARBY_COUNT) == "0"
    assert _state(hass, HIGHEST) == "Tornado Warning"
    highest = _attrs(hass, HIGHEST)
    assert highest["classification"] == "at_home"
    assert highest["level"] == "warning"
    assert highest["alert_id"] == "tor-in"
    assert [a["id"] for a in highest["alerts"]] == ["tor-in"]
    assert highest["alerts"][0]["description"] == "A synthetic test description."
    # Other types stay a plain "no warning".
    assert _state(hass, FFW_AT_HOME) == STATE_OFF
    assert _state(hass, FFW_DIST) == STATE_UNKNOWN


async def test_nearby_states(hass, aioclient_mock):
    await _setup(hass, aioclient_mock, json=_body(_feature("tor-e", geometry=EAST_7_9)))
    assert _state(hass, TOR_AT_HOME) == STATE_OFF
    assert _state(hass, TOR_NEARBY) == STATE_ON
    assert _attrs(hass, TOR_NEARBY).items() >= {
        "alert_id": "tor-e", "distance_mi": 7.9, "compass": "E", "count": 1
    }.items()
    assert _state(hass, TOR_DIST) == "7.94"
    dist = _attrs(hass, TOR_DIST)
    assert dist["unit_of_measurement"] == "mi"
    assert dist.items() >= {
        "alert_id": "tor-e", "classification": "nearby", "precision": "polygon", "compass": "E"
    }.items()
    assert _state(hass, TOR_BEAR) == "90"
    assert _attrs(hass, TOR_BEAR).items() >= {"compass": "E", "distance_mi": 7.9}.items()
    assert _state(hass, NEARBY_COUNT) == "1"
    assert _state(hass, PROPERTY_COUNT) == "0"
    assert _state(hass, HIGHEST) == "Tornado Warning"  # tier 1: a nearby warning


async def test_multiple_same_type_nearest_wins(hass, aioclient_mock):
    await _setup(
        hass,
        aioclient_mock,
        json=_body(
            _feature("tor-regional", geometry=EAST_18_5),
            _feature("tor-distant", geometry=NORTH_65),
            _feature("tor-nearby", geometry=EAST_7_9),
            _feature("svr-immediate", "Severe Thunderstorm Warning", geometry=NORTH_0_7),
        ),
    )
    # The closer severe thunderstorm warning does not leak into the tornado sensors.
    assert _state(hass, TOR_DIST) == "7.94"
    assert _attrs(hass, TOR_DIST)["alert_id"] == "tor-nearby"
    assert _state(hass, TOR_BEAR) == "90"
    assert _attrs(hass, TOR_NEARBY)["count"] == 1
    assert _state(hass, "sensor.nearest_severe_thunderstorm_warning_distance") == "0.69"
    assert _state(hass, "sensor.nearest_severe_thunderstorm_warning_bearing") == "0"
    assert _state(hass, NEARBY_COUNT) == "2"
    assert _state(hass, REGIONAL_COUNT) == "1"
    assert _state(hass, PROPERTY_COUNT) == "0"
    # Distant alerts are left out of the alerts list.
    ids = {a["id"] for a in _attrs(hass, HIGHEST)["alerts"]}
    assert ids == {"tor-regional", "tor-nearby", "svr-immediate"}


async def test_unknown_precision_distance_unknown(hass, aioclient_mock):
    # No polygon, no cached zone geometry, not a home UGC: precision unknown.
    await _setup(hass, aioclient_mock, json=_body(_feature("tor-z", ugc=("XXZ999",))))
    assert _state(hass, TOR_DIST) == STATE_UNKNOWN
    assert _attrs(hass, TOR_DIST)["precision"] == "unknown"
    assert _state(hass, TOR_BEAR) == STATE_UNKNOWN
    assert _state(hass, TOR_AT_HOME) == STATE_OFF
    assert _state(hass, REGIONAL_COUNT) == "1"


async def test_stale_keeps_on_and_unavailables_off(hass, aioclient_mock, freezer):
    entry = await _setup(hass, aioclient_mock, json=_body(_feature("tor-in", geometry=INSIDE)))
    await _tick(hass, aioclient_mock, freezer, entry, timedelta(minutes=1), status=500)
    assert _state(hass, FFW_AT_HOME) == STATE_OFF  # failing, but not yet stale
    await _tick(hass, aioclient_mock, freezer, entry, timedelta(minutes=6))

    assert _state(hass, FEED_STALE) == STATE_ON
    assert _attrs(hass, FEED_STALE)["consecutive_failures"] >= 1
    assert _attrs(hass, FEED_STALE)["last_error"] == "HTTP 500"
    assert _state(hass, LAST_SUCCESS) == T0.isoformat()
    # Affirmative last-known values are kept, flagged stale.
    for entity_id, value in (
        (TOR_AT_HOME, STATE_ON),
        (TOR_NEARBY, STATE_ON),
        (TOR_DIST, "0.0"),
        (PROPERTY_COUNT, "1"),
        (HIGHEST, "Tornado Warning"),
    ):
        assert _state(hass, entity_id) == value, entity_id
        assert _attrs(hass, entity_id)["stale"] is True
        assert _attrs(hass, entity_id)["data_as_of"] == T0.isoformat()
    # A dead feed never reads as all-clear.
    for entity_id in (
        FFW_AT_HOME,
        "binary_sensor.flash_flood_warning_nearby",
        FFW_DIST,
        TOR_BEAR,  # unknown (inside) is not affirmative
        NEARBY_COUNT,
        REGIONAL_COUNT,
    ):
        assert _state(hass, entity_id) == STATE_UNAVAILABLE, entity_id

    # Recovery: back to fresh values.
    await _tick(
        hass, aioclient_mock, freezer, entry, timedelta(minutes=10),
        json=_body(_feature("tor-in", geometry=INSIDE)),
    )
    assert _state(hass, FEED_STALE) == STATE_OFF
    assert _state(hass, FFW_AT_HOME) == STATE_OFF
    assert _state(hass, NEARBY_COUNT) == "0"
    assert "data_as_of" not in _attrs(hass, TOR_AT_HOME)


async def test_stale_drops_expired_on(hass, aioclient_mock, freezer):
    short = _feature("tor-short", geometry=INSIDE, ends=T0 + timedelta(minutes=8))
    entry = await _setup(hass, aioclient_mock, json=_body(short))
    await _tick(hass, aioclient_mock, freezer, entry, timedelta(minutes=1), status=500)
    await _tick(hass, aioclient_mock, freezer, entry, timedelta(minutes=6))
    assert _state(hass, TOR_AT_HOME) == STATE_ON
    await _tick(hass, aioclient_mock, freezer, entry, timedelta(minutes=9))
    # Expired while stale: not "off" (the feed is down), and no longer "on".
    for entity_id in (TOR_AT_HOME, TOR_NEARBY, TOR_DIST, PROPERTY_COUNT, HIGHEST):
        assert _state(hass, entity_id) == STATE_UNAVAILABLE, entity_id


async def test_restart_unknown_then_values(hass, aioclient_mock, freezer):
    entry = await _setup(hass, aioclient_mock, status=500)
    # No success yet, inside the startup grace: available but unknown.
    for entity_id in (
        TOR_AT_HOME, TOR_NEARBY, TOR_DIST, TOR_BEAR, PROPERTY_COUNT, HIGHEST,
        FEED_STALE, LAST_SUCCESS,
    ):
        assert _state(hass, entity_id) == STATE_UNKNOWN, entity_id
    await _tick(
        hass, aioclient_mock, freezer, entry, timedelta(minutes=2),
        json=_body(_feature("tor-in", geometry=INSIDE)),
    )
    assert _state(hass, TOR_AT_HOME) == STATE_ON
    assert _state(hass, FFW_AT_HOME) == STATE_OFF
    assert _state(hass, TOR_DIST) == "0.0"
    assert _state(hass, PROPERTY_COUNT) == "1"
    assert _state(hass, FEED_STALE) == STATE_OFF
    assert _state(hass, LAST_SUCCESS) == (T0 + timedelta(minutes=2)).isoformat()


async def test_no_success_past_grace_unavailable(hass, aioclient_mock, freezer):
    entry = await _setup(hass, aioclient_mock, status=500)
    await _tick(hass, aioclient_mock, freezer, entry, timedelta(minutes=6))
    for entity_id in (TOR_AT_HOME, TOR_DIST, TOR_BEAR, PROPERTY_COUNT, HIGHEST):
        assert _state(hass, entity_id) == STATE_UNAVAILABLE, entity_id
    # The feed-health entities stay available.
    assert _state(hass, FEED_STALE) == STATE_ON
    assert _state(hass, LAST_SUCCESS) == STATE_UNKNOWN


async def test_entity_ids_exact(hass, aioclient_mock):
    entry = await _setup(hass, aioclient_mock, json=_body())
    registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(registry, entry.entry_id)
    assert {e.entity_id for e in entries} == EXPECTED_IDS
    for entity_id in EXPECTED_IDS:
        assert hass.states.get(entity_id) is not None, entity_id
    assert {e.unique_id for e in entries} == {
        f"{entry.entry_id}_{key}" for key in entity_keys(DEFAULT_EVENT_TYPES)
    }
    # Entity names are the entity's own; friendly names are "NWS " + that name.
    names = {e.entity_id: e.original_name for e in entries}
    for e in entries:
        assert e.has_entity_name is True
        assert hass.states.get(e.entity_id).name == f"NWS {e.original_name}"
    assert hass.states.get(TOR_AT_HOME).name == "NWS Tornado Warning at home"
    assert hass.states.get(TOR_DIST).name == "NWS Nearest Tornado Warning distance"
    assert hass.states.get(PROPERTY_COUNT).name == "NWS Property weather alert count"
    assert names[TOR_AT_HOME] == "Tornado Warning at home"
    assert names[TOR_NEARBY] == "Tornado Warning nearby"
    assert names[TOR_DIST] == "Nearest Tornado Warning distance"
    assert names[TOR_BEAR] == "Nearest Tornado Warning bearing"
    assert names[PROPERTY_COUNT] == "Property weather alert count"
    assert names[NEARBY_COUNT] == "Nearby weather alert count"
    assert names[REGIONAL_COUNT] == "Regional weather alert count"
    assert names[HIGHEST] == "Highest priority property alert"
    assert names[FEED_STALE] == "Geo weather alert feed stale"
    assert names[LAST_SUCCESS] == "Geo weather alert last success"
    # One service device for all of them.
    device_ids = {e.device_id for e in entries}
    assert len(device_ids) == 1
    device = dr.async_get(hass).async_get(device_ids.pop())
    assert device.name == "NWS"
    assert device.entry_type is dr.DeviceEntryType.SERVICE
    assert device.manufacturer == "National Weather Service (data)"
    assert device.identifiers == {(DOMAIN, entry.entry_id)}


async def test_unrecorded_attributes(hass, aioclient_mock):
    await _setup(hass, aioclient_mock, json=_body(_feature("tor-in", geometry=INSIDE)))
    entities = _entities(hass)
    assert set(entities) == EXPECTED_IDS
    for entity_id, entity in entities.items():
        unrecorded = entity._unrecorded_attributes
        assert {"alerts", "description", "instruction"} <= unrecorded, entity_id
        assert "stale" not in unrecorded
    highest = entities[HIGHEST]._unrecorded_attributes
    for recorded in (
        "classification", "precision", "distance_mi", "compass", "ends", "alert_id", "level"
    ):
        assert recorded not in highest
    assert "alerts" in _attrs(hass, HIGHEST)


async def test_no_geometry_in_any_attribute(hass, aioclient_mock):
    entry = await _setup(
        hass,
        aioclient_mock,
        json=_body(
            _feature("tor-in", geometry=INSIDE),
            _feature("svr-e", "Severe Thunderstorm Warning", geometry=EAST_7_9),
        ),
    )

    def _keys(value: Any) -> set[str]:
        if isinstance(value, dict):
            found = set(value)
            for item in value.values():
                found |= _keys(item)
            return found
        if isinstance(value, (list, tuple)):
            found = set()
            for item in value:
                found |= _keys(item)
            return found
        return set()

    states = _our_states(hass, entry)
    assert len(states) == len(EXPECTED_IDS)
    for state in states:
        keys = _keys(dict(state.attributes))
        assert "coordinates" not in keys, state.entity_id
        assert "geometry" not in keys, state.entity_id


async def test_data_as_of_only_when_stale(hass, aioclient_mock, freezer):
    body = _body(_feature("tor-in", geometry=INSIDE))
    entry = await _setup(hass, aioclient_mock, json=body)
    before = {s.entity_id: dict(s.attributes) for s in _our_states(hass, entry)}
    for entity_id, attrs in before.items():
        assert attrs["stale"] is False, entity_id
        assert "data_as_of" not in attrs, entity_id

    # A fresh tick with the same alerts changes no attribute (recorder stays quiet).
    await _tick(hass, aioclient_mock, freezer, entry, timedelta(minutes=1), json=body)
    after = {s.entity_id: dict(s.attributes) for s in _our_states(hass, entry)}
    assert after == before

    await _tick(hass, aioclient_mock, freezer, entry, timedelta(minutes=2), status=500)
    await _tick(hass, aioclient_mock, freezer, entry, timedelta(minutes=7))
    stale_as_of = (T0 + timedelta(minutes=1)).isoformat()
    attrs = _attrs(hass, TOR_AT_HOME)
    assert attrs["stale"] is True
    assert attrs["data_as_of"] == stale_as_of
    # Constant while stale.
    await _tick(hass, aioclient_mock, freezer, entry, timedelta(minutes=8))
    assert _attrs(hass, TOR_AT_HOME) == attrs


async def test_no_device_class_safety(hass, aioclient_mock):
    entry = await _setup(hass, aioclient_mock, json=_body())
    for state in _our_states(hass, entry):
        assert state.attributes.get("device_class") != "safety", state.entity_id
    for event in ("tornado_warning", "severe_thunderstorm_warning", "flash_flood_warning"):
        assert "device_class" not in _attrs(hass, f"binary_sensor.{event}_at_home")
        assert "device_class" not in _attrs(hass, f"binary_sensor.{event}_nearby")
    assert _attrs(hass, FEED_STALE)["device_class"] == "problem"
    assert _attrs(hass, TOR_DIST)["device_class"] == "distance"
    assert "state_class" not in _attrs(hass, TOR_DIST)
    bearing = _attrs(hass, TOR_BEAR)
    assert "device_class" not in bearing
    assert bearing["unit_of_measurement"] == "°"
    for count in (PROPERTY_COUNT, NEARBY_COUNT, REGIONAL_COUNT):
        assert "device_class" not in _attrs(hass, count)
        assert "unit_of_measurement" not in _attrs(hass, count)
        assert _attrs(hass, count)["state_class"] == "measurement"
    assert _attrs(hass, LAST_SUCCESS)["device_class"] == "timestamp"
    assert "device_class" not in _attrs(hass, HIGHEST)


async def test_unknown_precision_at_home_distance_unknown(hass, aioclient_mock, freezer):
    # No polygon and no cached zone geometry, but a home UGC: at home by the home-UGC
    # rule, precision unknown. Distance 0.0 is only for a geometry-confirmed inside.
    tor = _feature("tor-ugc", ugc=("XXC001",))
    entry = await _setup(hass, aioclient_mock, json=_body(tor))
    assert _state(hass, TOR_AT_HOME) == STATE_ON
    assert _attrs(hass, TOR_AT_HOME)["precision"] == "unknown"
    assert _state(hass, TOR_DIST) == STATE_UNKNOWN
    assert _attrs(hass, TOR_DIST).items() >= {
        "alert_id": "tor-ugc",
        "ends": (T0 + timedelta(hours=2)).isoformat(),
        "classification": "at_home",
        "precision": "unknown",
        "compass": None,
    }.items()
    assert _state(hass, TOR_BEAR) == STATE_UNKNOWN
    assert _attrs(hass, TOR_BEAR)["precision"] == "unknown"
    assert _attrs(hass, TOR_BEAR)["distance_mi"] is None
    assert _state(hass, PROPERTY_COUNT) == "1"
    # No "0 miles" anywhere for an alert matched only by UGC.
    assert _state(hass, TOR_NEARBY) == STATE_ON
    assert _attrs(hass, TOR_NEARBY)["distance_mi"] is None
    highest = _attrs(hass, HIGHEST)
    assert highest["alert_id"] == "tor-ugc"
    assert highest["distance_mi"] is None
    assert [(a["id"], a["distance_mi"]) for a in highest["alerts"]] == [("tor-ugc", None)]

    # Stale: the unknown distance is not affirmative, so it goes unavailable.
    await _tick(hass, aioclient_mock, freezer, entry, timedelta(minutes=1), status=500)
    await _tick(hass, aioclient_mock, freezer, entry, timedelta(minutes=6))
    assert _state(hass, TOR_AT_HOME) == STATE_ON
    assert _state(hass, TOR_DIST) == STATE_UNAVAILABLE


async def test_scheduled_timer_outage_goes_stale(hass, aioclient_mock, freezer):
    """The real scheduled timer, a long Retry-After, and no fetch during the backoff."""
    await _setup(hass, aioclient_mock, json=_body(_feature("tor-in", geometry=INSIDE)))
    assert _state(hass, TOR_AT_HOME) == STATE_ON
    assert _state(hass, FEED_STALE) == STATE_OFF

    aioclient_mock.clear_requests()
    aioclient_mock.get(FEED, status=500, headers={"Retry-After": "3600"})
    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert aioclient_mock.call_count == 1  # the failed fetch that starts the backoff
    assert _attrs(hass, FEED_STALE)["consecutive_failures"] == 1
    assert _state(hass, TOR_AT_HOME) == STATE_ON  # failing, not yet stale

    aioclient_mock.clear_requests()
    aioclient_mock.get(FEED, status=500, headers={"Retry-After": "3600"})
    for _ in range(6):  # to T0 + 7:01, past the 5 min stale_after
        freezer.tick(timedelta(seconds=60))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert aioclient_mock.call_count == 0  # backoff: no request in the window

    assert _state(hass, FEED_STALE) == STATE_ON
    assert _state(hass, TOR_AT_HOME) == STATE_ON
    attrs = _attrs(hass, TOR_AT_HOME)
    assert attrs["stale"] is True
    assert attrs["data_as_of"] == T0.isoformat()
    for entity_id in (
        FFW_AT_HOME,
        "binary_sensor.severe_thunderstorm_warning_at_home",
        NEARBY_COUNT,
        REGIONAL_COUNT,
    ):
        assert _state(hass, entity_id) == STATE_UNAVAILABLE, entity_id
    assert _state(hass, LAST_SUCCESS) == T0.isoformat()


async def test_zone_at_home_outside_resolved_home_zone(hass, aioclient_mock, monkeypatch):
    """Home UGC listed, its zone geometry resolved, but home outside that geometry: at
    home by the home-UGC rule (precision zone), with no distance."""
    _zones(monkeypatch, {"XXC001": EAST_7_9})
    await _setup(hass, aioclient_mock, json=_body(_feature("tor-zone", ugc=("XXC001",))))
    assert _state(hass, TOR_AT_HOME) == STATE_ON
    assert _attrs(hass, TOR_AT_HOME)["precision"] == "zone"
    assert _state(hass, TOR_DIST) == STATE_UNKNOWN
    assert _attrs(hass, TOR_DIST).items() >= {
        "alert_id": "tor-zone",
        "classification": "at_home",
        "precision": "zone",
        "compass": None,
    }.items()
    assert _state(hass, TOR_BEAR) == STATE_UNKNOWN
    assert _attrs(hass, TOR_NEARBY)["distance_mi"] is None
    assert _state(hass, PROPERTY_COUNT) == "1"


async def test_unknown_at_home_and_nearby_polygon(hass, aioclient_mock):
    """An unknown-precision at-home warning does not hide a polygon one 8 mi away."""
    await _setup(
        hass,
        aioclient_mock,
        json=_body(
            _feature("tor-ugc", ugc=("XXC001",)),
            _feature("tor-e", geometry=EAST_7_9),
        ),
    )
    assert _state(hass, TOR_AT_HOME) == STATE_ON
    assert _attrs(hass, TOR_AT_HOME).items() >= {
        "alert_id": "tor-ugc", "precision": "unknown", "count": 1
    }.items()
    assert _state(hass, TOR_DIST) == "7.94"
    assert _attrs(hass, TOR_DIST).items() >= {
        "alert_id": "tor-e", "classification": "nearby", "precision": "polygon", "compass": "E"
    }.items()
    assert _state(hass, TOR_BEAR) == "90"


async def test_advisory_at_home_is_not_the_highest_priority(hass, aioclient_mock):
    await _setup(
        hass, aioclient_mock, json=_body(_feature("wind-adv", "Wind Advisory", geometry=INSIDE))
    )
    assert _state(hass, HIGHEST) == "none"
    assert _state(hass, PROPERTY_COUNT) == "1"
    alerts = _attrs(hass, HIGHEST)["alerts"]
    assert [(a["id"], a["classification"], a["level"]) for a in alerts] == [
        ("wind-adv", "at_home", "advisory")
    ]
