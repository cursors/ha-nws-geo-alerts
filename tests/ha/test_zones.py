"""Tests for the zone geometry cache."""

from datetime import timedelta

import pytest

from homeassistant.util import dt as dt_util

from custom_components.nws_geo_alerts import zones as zones_mod
from custom_components.nws_geo_alerts.const import DOMAIN
from custom_components.nws_geo_alerts.zones import ZoneCache

UA = "ha-nws-geo-alerts/0.1.0 (test@example.com)"
LIST = "https://api.weather.gov/zones"
RING = [[-40.0, 10.0], [-40.0, 10.1234567], [-39.9, 10.1], [-40.0, 10.0]]


def _list(ids_names, ztype):
    return {
        "features": [
            {"properties": {"id": i, "name": n, "type": ztype}, "geometry": None}
            for i, n in ids_names
        ]
    }


def _zone(ugc):
    return {
        "properties": {"id": ugc},
        "geometry": {"type": "Polygon", "coordinates": [RING]},
    }


@pytest.fixture(autouse=True)
def no_pause(monkeypatch):
    monkeypatch.setattr(zones_mod, "_PAUSE_SECONDS", 0)


def _mock_ok(mock):
    mock.get(f"{LIST}?area=XX&type=county", json=_list([("XXC001", "Alpha"), ("XXC027", "Bravo")], "county"))
    mock.get(f"{LIST}?area=XX&type=forecast", json=_list([("XXZ029", "Bravo")], "forecast"))
    mock.get(f"{LIST}/county/XXC001", json=_zone("XXC001"))
    mock.get(f"{LIST}/county/XXC027", json=_zone("XXC027"))
    mock.get(f"{LIST}/forecast/XXZ029", json=_zone("XXZ029"))


async def test_initial_fetch_lists_then_fetches_each_zone(hass, aioclient_mock):
    hass.config.latitude = 12.3456
    hass.config.longitude = -45.6789
    _mock_ok(aioclient_mock)
    cache = ZoneCache(hass, "XX", UA)
    await cache.async_refresh_if_needed(dt_util.utcnow())

    urls = [str(c[1]) for c in aioclient_mock.mock_calls]
    assert urls == [
        f"{LIST}?area=XX&type=county",
        f"{LIST}?area=XX&type=forecast",
        f"{LIST}/county/XXC001",
        f"{LIST}/county/XXC027",
        f"{LIST}/forecast/XXZ029",
    ]
    for url in urls:
        assert url.startswith("https://api.weather.gov/zones")
        for bad in ("12.3456", "-45.6789", "12.34", "45.67"):
            assert bad not in url
    assert cache.zone_count == 3
    assert cache.zone_vertex_count == 3 * len(RING)
    assert cache.name("XXC027") == "Bravo"
    found, missing = cache.lookup(["XXC027"])
    assert missing == []
    assert found[0]["coordinates"][0][1] == [-40.0, 10.12346]  # rounded to 5 dp


async def test_user_agent_header_sent(hass, aioclient_mock):
    _mock_ok(aioclient_mock)
    await ZoneCache(hass, "XX", UA).async_refresh_if_needed(dt_util.utcnow())
    assert aioclient_mock.mock_calls
    for call in aioclient_mock.mock_calls:
        assert call[3]["User-Agent"] == UA
        assert call[3]["Accept"] == "application/geo+json"


async def test_persists_and_reloads_from_store(hass, aioclient_mock, hass_storage):
    _mock_ok(aioclient_mock)
    now = dt_util.utcnow()
    await ZoneCache(hass, "XX", UA).async_refresh_if_needed(now)
    saved = hass_storage[f"{DOMAIN}.zones_XX"]["data"]
    assert saved["version"] == 1 and saved["area"] == "XX"
    assert set(saved["zones"]) == {"XXC001", "XXC027", "XXZ029"}

    fresh = ZoneCache(hass, "XX", UA)
    await fresh.async_load()
    assert fresh.zone_count == 3
    assert fresh.zone_vertex_count == 3 * len(RING)
    assert fresh.fetched_at == now


async def test_skips_refresh_before_30_days(hass, aioclient_mock):
    _mock_ok(aioclient_mock)
    now = dt_util.utcnow()
    cache = ZoneCache(hass, "XX", UA)
    await cache.async_refresh_if_needed(now)
    aioclient_mock.clear_requests()
    await cache.async_refresh_if_needed(now + timedelta(days=29))
    assert aioclient_mock.call_count == 0


async def test_refreshes_after_30_days(hass, aioclient_mock):
    _mock_ok(aioclient_mock)
    now = dt_util.utcnow()
    cache = ZoneCache(hass, "XX", UA)
    await cache.async_refresh_if_needed(now)
    first = aioclient_mock.call_count
    later = now + timedelta(days=31)
    await cache.async_refresh_if_needed(later)
    assert aioclient_mock.call_count == 2 * first
    assert cache.fetched_at == later


async def test_failure_keeps_old_cache(hass, aioclient_mock):
    _mock_ok(aioclient_mock)
    now = dt_util.utcnow()
    cache = ZoneCache(hass, "XX", UA)
    await cache.async_refresh_if_needed(now)
    old_geom = {"type": "Polygon", "coordinates": [[[-90.0, 30.0], [-90.0, 30.5], [-89.5, 30.5], [-90.0, 30.0]]]}
    cache._zones["XXC001"]["geometry"] = old_geom

    # One zone fails: its old entry is kept, the rest refresh.
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{LIST}?area=XX&type=county", json=_list([("XXC001", "Alpha"), ("XXC027", "Bravo")], "county"))
    aioclient_mock.get(f"{LIST}?area=XX&type=forecast", json=_list([("XXZ029", "Bravo")], "forecast"))
    aioclient_mock.get(f"{LIST}/county/XXC001", status=500)
    aioclient_mock.get(f"{LIST}/county/XXC027", json=_zone("XXC027"))
    aioclient_mock.get(f"{LIST}/forecast/XXZ029", json=_zone("XXZ029"))
    later = now + timedelta(days=31)
    await cache.async_refresh_if_needed(later)
    assert cache.zone_count == 3
    assert cache.fetched_at == later  # all listed zones are still cached
    assert cache.lookup(["XXC001"])[0] == [old_geom]

    # A failed list request leaves everything untouched and retries in 6 h.
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{LIST}?area=XX&type=county", status=503)
    much_later = later + timedelta(days=31)
    await cache.async_refresh_if_needed(much_later)
    assert cache.zone_count == 3
    assert cache.fetched_at == later
    count = aioclient_mock.call_count
    await cache.async_refresh_if_needed(much_later + timedelta(hours=5))
    assert aioclient_mock.call_count == count
    await cache.async_refresh_if_needed(much_later + timedelta(hours=6))
    assert aioclient_mock.call_count > count


async def test_invalid_geometry_counts_as_failed_zone(hass, aioclient_mock):
    aioclient_mock.get(f"{LIST}?area=XX&type=county", json=_list([("XXC001", "Alpha")], "county"))
    aioclient_mock.get(f"{LIST}?area=XX&type=forecast", json=_list([], "forecast"))
    aioclient_mock.get(f"{LIST}/county/XXC001", json={"geometry": {"type": "Polygon", "coordinates": [[[0, 0]]]}})
    cache = ZoneCache(hass, "XX", UA)
    now = dt_util.utcnow()
    await cache.async_refresh_if_needed(now)
    assert cache.zone_count == 0
    assert cache.zone_vertex_count == 0
    assert cache.fetched_at is None  # invalid geometry counts as failed
    count = aioclient_mock.call_count
    await cache.async_refresh_if_needed(now + timedelta(hours=1))
    assert aioclient_mock.call_count == count


async def test_lookup_reports_missing(hass, aioclient_mock):
    _mock_ok(aioclient_mock)
    cache = ZoneCache(hass, "XX", UA)
    await cache.async_refresh_if_needed(dt_util.utcnow())
    found, missing = cache.lookup(["XXC027", "XXC999", "XXZ999"])
    assert len(found) == 1
    assert missing == ["XXC999", "XXZ999"]
    assert cache.missing_seen == frozenset({"XXC999", "XXZ999"})
    assert cache.name("XXC999") is None


async def test_refresh_never_raises(hass, aioclient_mock):
    import aiohttp

    bodies = [
        {"text": "<html>oops</html>"},
        {"json": [1, 2]},
        {"json": {"nofeatures": True}},
        {"exc": aiohttp.ClientError("boom")},
    ]
    for kwargs in bodies:
        aioclient_mock.clear_requests()
        aioclient_mock.get(f"{LIST}?area=XX&type=county", **kwargs)
        cache = ZoneCache(hass, "XX", UA)
        await cache.async_refresh_if_needed(dt_util.utcnow())
        assert cache.zone_count == 0
        assert cache.fetched_at is None


async def test_empty_listing_keeps_cache(hass, aioclient_mock):
    _mock_ok(aioclient_mock)
    now = dt_util.utcnow()
    cache = ZoneCache(hass, "XX", UA)
    await cache.async_refresh_if_needed(now)
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{LIST}?area=XX&type=county", json={"features": []})
    aioclient_mock.get(f"{LIST}?area=XX&type=forecast", json={"features": []})
    later = now + timedelta(days=31)
    await cache.async_refresh_if_needed(later)
    assert cache.zone_count == 3
    assert cache.fetched_at == now
    count = aioclient_mock.call_count
    await cache.async_refresh_if_needed(later + timedelta(hours=1))
    assert aioclient_mock.call_count == count  # retry scheduled, not immediate


async def test_unlisted_zone_is_kept(hass, aioclient_mock):
    _mock_ok(aioclient_mock)
    now = dt_util.utcnow()
    cache = ZoneCache(hass, "XX", UA)
    await cache.async_refresh_if_needed(now)
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{LIST}?area=XX&type=county", json=_list([("XXC027", "Bravo")], "county"))
    aioclient_mock.get(f"{LIST}?area=XX&type=forecast", json=_list([("XXZ029", "Bravo")], "forecast"))
    aioclient_mock.get(f"{LIST}/county/XXC027", json=_zone("XXC027"))
    aioclient_mock.get(f"{LIST}/forecast/XXZ029", json=_zone("XXZ029"))
    # The unlisted zone is still re-fetched with the rest; NWS no longer serves it.
    aioclient_mock.get(f"{LIST}/county/XXC001", status=404)
    later = now + timedelta(days=31)
    await cache.async_refresh_if_needed(later)
    assert f"{LIST}/county/XXC001" in _urls(aioclient_mock)
    assert cache.zone_count == 3
    assert cache.name("XXC001") == "Alpha"
    assert cache.fetched_at == later  # only listed zones decide freshness


async def test_zone_body_not_dict_is_failed_zone(hass, aioclient_mock, hass_storage):
    _mock_ok(aioclient_mock)
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{LIST}?area=XX&type=county", json=_list([("XXC001", "Alpha"), ("XXC027", "Bravo")], "county"))
    aioclient_mock.get(f"{LIST}?area=XX&type=forecast", json=_list([("XXZ029", "Bravo")], "forecast"))
    aioclient_mock.get(f"{LIST}/county/XXC001", json=[1, 2])
    aioclient_mock.get(f"{LIST}/county/XXC027", json=_zone("XXC027"))
    aioclient_mock.get(f"{LIST}/forecast/XXZ029", json=_zone("XXZ029"))
    cache = ZoneCache(hass, "XX", UA)
    await cache.async_refresh_if_needed(dt_util.utcnow())
    assert cache.zone_count == 2
    assert cache.fetched_at is None
    assert set(hass_storage[f"{DOMAIN}.zones_XX"]["data"]["zones"]) == {"XXC027", "XXZ029"}


async def test_load_corrupt_store_payload_is_empty_cache(hass, hass_storage, caplog):
    hass_storage[f"{DOMAIN}.zones_XX"] = {
        "version": 1,
        "key": f"{DOMAIN}.zones_XX",
        "data": {"version": 1, "area": "XX", "fetched_at": None, "zones": {"XXC027": {"geometry": 5}, "XXZ029": 7}},
    }
    cache = ZoneCache(hass, "XX", UA)
    await cache.async_load()
    assert cache.zone_count == 0  # invalid geometry dropped, non-dict dropped
    assert cache.zone_vertex_count == 0


async def test_load_store_version_mismatch_is_empty_cache(hass, hass_storage):
    hass_storage[f"{DOMAIN}.zones_XX"] = {
        "version": 99,
        "key": f"{DOMAIN}.zones_XX",
        "data": {"zones": {}},
    }
    cache = ZoneCache(hass, "XX", UA)
    await cache.async_load()  # must not raise
    assert cache.zone_count == 0
    assert cache.fetched_at is None


async def test_load_bad_fetched_at_type_never_raises(hass, hass_storage):
    hass_storage[f"{DOMAIN}.zones_XX"] = {
        "version": 1,
        "key": f"{DOMAIN}.zones_XX",
        "data": {
            "version": 1,
            "area": "XX",
            "fetched_at": 12345,
            "zones": {"XXC027": {"name": "Bravo", "geometry": {"type": "Polygon", "coordinates": [RING]}}},
        },
    }
    cache = ZoneCache(hass, "XX", UA)
    await cache.async_load()
    assert cache.fetched_at is None
    assert cache.zone_count == 1
    assert cache.zone_vertex_count == len(RING)


# --- on-demand fetch of UGCs outside the area listing ---------------------------------


def _named_zone(ugc, name):
    body = _zone(ugc)
    body["properties"]["name"] = name
    return body


def _urls(mock):
    return [str(c[1]) for c in mock.mock_calls]


async def _filled(hass, aioclient_mock, now):
    _mock_ok(aioclient_mock)
    cache = ZoneCache(hass, "XX", UA)
    await cache.async_refresh_if_needed(now)
    aioclient_mock.clear_requests()
    return cache


async def test_fetches_out_of_area_ugcs_on_demand(hass, aioclient_mock, hass_storage):
    now = dt_util.utcnow()
    cache = await _filled(hass, aioclient_mock, now)
    aioclient_mock.get(f"{LIST}/forecast/YYZ001", json=_named_zone("YYZ001", "Yankee"))
    aioclient_mock.get(f"{LIST}/county/YYC003", json=_named_zone("YYC003", "Zulu"))

    found, missing = cache.lookup(["XXZ029", "YYZ001", "YYC003"])
    assert len(found) == 1 and missing == ["YYZ001", "YYC003"]
    assert cache.missing_seen == frozenset({"YYZ001", "YYC003"})

    await cache.async_refresh_if_needed(now + timedelta(minutes=1))  # not due for refresh
    assert sorted(_urls(aioclient_mock)) == [
        f"{LIST}/county/YYC003",
        f"{LIST}/forecast/YYZ001",
    ]
    found, missing = cache.lookup(["XXZ029", "YYZ001", "YYC003"])
    assert len(found) == 3 and missing == []
    assert cache.missing_seen == frozenset()
    assert cache.name("YYZ001") == "Yankee"
    assert cache.zone_count == 5
    assert cache.zone_vertex_count == 5 * len(RING)
    saved = hass_storage[f"{DOMAIN}.zones_XX"]["data"]["zones"]
    assert saved["YYC003"]["type"] == "county" and saved["YYZ001"]["type"] == "forecast"


async def test_resolved_zones_leave_missing_seen(hass, aioclient_mock):
    """Codes looked up during the first fill are not reported missing once it lands."""
    _mock_ok(aioclient_mock)
    cache = ZoneCache(hass, "XX", UA)
    assert cache.lookup(["XXC001"])[1] == ["XXC001"]
    await cache.async_refresh_if_needed(dt_util.utcnow())
    assert cache.missing_seen == frozenset()
    assert len(_urls(aioclient_mock)) == 5  # the fill only: nothing fetched twice


async def test_on_demand_failure_backs_off(hass, aioclient_mock):
    now = dt_util.utcnow()
    cache = await _filled(hass, aioclient_mock, now)
    aioclient_mock.get(f"{LIST}/forecast/YYZ001", status=500)

    cache.lookup(["YYZ001"])
    await cache.async_refresh_if_needed(now)
    assert _urls(aioclient_mock) == [f"{LIST}/forecast/YYZ001"]

    cache.lookup(["YYZ001"])
    await cache.async_refresh_if_needed(now + timedelta(hours=1))
    assert len(_urls(aioclient_mock)) == 1  # backing off
    assert cache.missing_seen == frozenset({"YYZ001"})

    cache.lookup(["YYZ001"])
    await cache.async_refresh_if_needed(now + timedelta(hours=6))
    assert len(_urls(aioclient_mock)) == 2


async def test_failed_ugc_not_retried_once_unreferenced(hass, aioclient_mock):
    now = dt_util.utcnow()
    cache = await _filled(hass, aioclient_mock, now)
    aioclient_mock.get(f"{LIST}/forecast/YYZ001", status=404)
    cache.lookup(["YYZ001"])
    await cache.async_refresh_if_needed(now)
    await cache.async_refresh_if_needed(now + timedelta(hours=7))  # no alert lists it now
    assert len(_urls(aioclient_mock)) == 1


async def test_on_demand_never_fetches_invalid_codes(hass, aioclient_mock):
    now = dt_util.utcnow()
    cache = await _filled(hass, aioclient_mock, now)
    cache.lookup(["../x", "YYX001", "yyz001", "YYZ01", "YYZ0011"])
    await cache.async_refresh_if_needed(now)
    assert aioclient_mock.call_count == 0


async def test_on_demand_is_capped_per_run(hass, aioclient_mock):
    now = dt_util.utcnow()
    cache = await _filled(hass, aioclient_mock, now)
    codes = [f"YYZ{n:03d}" for n in range(1, 26)]
    for code in codes:
        aioclient_mock.get(f"{LIST}/forecast/{code}", json=_zone(code))
    cache.lookup(codes)
    await cache.async_refresh_if_needed(now)
    assert aioclient_mock.call_count == zones_mod.MAX_ON_DEMAND == 20
    await cache.async_refresh_if_needed(now)  # the rest, without another lookup
    assert aioclient_mock.call_count == 25
    assert cache.lookup(codes)[1] == []


async def test_30_day_refresh_includes_on_demand_zones(hass, aioclient_mock):
    now = dt_util.utcnow()
    cache = await _filled(hass, aioclient_mock, now)
    aioclient_mock.get(f"{LIST}/forecast/YYZ001", json=_named_zone("YYZ001", "Yankee"))
    cache.lookup(["YYZ001"])
    await cache.async_refresh_if_needed(now)
    aioclient_mock.clear_requests()  # also drops the registered mocks
    _mock_ok(aioclient_mock)
    aioclient_mock.get(f"{LIST}/forecast/YYZ001", json=_named_zone("YYZ001", "Yankee"))

    later = now + timedelta(days=31)
    await cache.async_refresh_if_needed(later)
    assert f"{LIST}/forecast/YYZ001" in _urls(aioclient_mock)
    assert cache.fetched_at == later
    assert cache.name("YYZ001") == "Yankee"
