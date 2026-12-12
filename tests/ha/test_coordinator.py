"""Tests for the statewide polling coordinator.

All home points are synthetic (40.0, -100.0 and nearby), far from the owner. Cardinal
rule under test: a failed request is never an all-clear.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from email.utils import format_datetime
import logging

import aiohttp
import pytest

from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nws_geo_alerts import coordinator as coord_mod
from custom_components.nws_geo_alerts.const import (
    CONF_AREA,
    CONF_CONTACT,
    CONF_EVENT_TYPES,
    CONF_HOME_UGCS,
    CONF_IMMEDIATE_MI,
    CONF_NEARBY_MI,
    CONF_REGIONAL_MI,
    CONF_SCAN_INTERVAL,
    CONF_STALE_MINUTES,
    DEFAULT_EVENT_TYPES,
    DOMAIN,
    build_user_agent,
)
from custom_components.nws_geo_alerts.coordinator import (
    GeoAlertsCoordinator,
    GeoAlertsData,
)

FEED = "https://api.weather.gov/alerts/active?area=XX"
CONTACT = "test@example.com"
HOME_LAT, HOME_LON = 40.0, -100.0
T0 = datetime(2026, 12, 5, 20, 0, tzinfo=dt_util.UTC)
STALE = timedelta(minutes=5)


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
    status: str = "Actual",
    ugc: tuple[str, ...] = (),
) -> dict:
    ends = ends or T0 + timedelta(hours=1)
    return {
        "type": "Feature",
        "geometry": geometry,
        "properties": {
            "id": ident,
            "event": event,
            "status": status,
            "messageType": "Alert",
            "sent": (T0 - timedelta(minutes=5)).isoformat(),
            "ends": ends.isoformat(),
            "expires": ends.isoformat(),
            "geocode": {"UGC": list(ugc)},
            "parameters": {},
        },
    }


def _body(*features: dict) -> dict:
    return {"type": "FeatureCollection", "features": list(features)}


TOR_HOME = _feature("tor-home", geometry=_box(HOME_LAT, HOME_LON))
SVR_FAR = _feature(
    "svr-regional", "Severe Thunderstorm Warning", geometry=_box(HOME_LAT + 0.3, HOME_LON)
)


class StubZones:
    """A ZoneCache stand-in: no geometry, records refresh calls, optionally blocks."""

    def __init__(self) -> None:
        self.calls: list[datetime] = []
        self.events: list[str] = []
        self.block: asyncio.Event | None = None

    def lookup(self, ugcs):
        self.events.append("lookup")
        return [], list(ugcs)

    def name(self, ugc):
        return None

    async def async_refresh_if_needed(self, now):
        self.calls.append(now)
        self.events.append("upkeep")
        if self.block is not None:
            await self.block.wait()


@pytest.fixture
def home(hass):
    hass.config.latitude = HOME_LAT
    hass.config.longitude = HOME_LON


@pytest.fixture
def start(freezer):
    freezer.move_to(T0)
    return freezer


def _make(hass, options: dict | None = None) -> tuple[GeoAlertsCoordinator, StubZones]:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_AREA: "XX", CONF_HOME_UGCS: ["XXC001", "XXZ001"], CONF_CONTACT: CONTACT},
        options=options or {},
    )
    entry.add_to_hass(hass)
    zones = StubZones()
    return GeoAlertsCoordinator(hass, entry, zones), zones


async def _refresh(coord: GeoAlertsCoordinator) -> GeoAlertsData:
    await coord.async_refresh()
    assert coord.last_update_success  # _async_update_data never raises
    return coord.data


def _ids(data: GeoAlertsData) -> list[str]:
    return [a.alert.id for a in data.assessments]


def _stale(coord: GeoAlertsCoordinator) -> bool | None:
    return coord.data.is_stale(dt_util.utcnow(), coord.stale_after, coord.started_at)


# --- tests ------------------------------------------------------------------------


async def test_success_produces_ranked_assessments(hass, aioclient_mock, home, start):
    expired = _feature("old", ends=T0 - timedelta(minutes=1), geometry=_box(HOME_LAT, HOME_LON))
    test_msg = _feature("test-msg", status="Test", geometry=_box(HOME_LAT, HOME_LON))
    aioclient_mock.get(FEED, json=_body(SVR_FAR, expired, test_msg, TOR_HOME))
    coord, _ = _make(hass)
    data = await _refresh(coord)

    assert _ids(data) == ["tor-home", "svr-regional"]
    assert data.assessments[0].classification == "at_home"
    assert data.assessments[1].classification == "regional"
    assert data.last_success == T0
    assert data.data_as_of == T0
    assert data.last_error is None
    assert data.consecutive_failures == 0
    assert data.next_fetch_after is None
    assert _stale(coord) is False


async def test_request_headers(hass, aioclient_mock, home, start):
    aioclient_mock.get(FEED, json=_body(TOR_HOME))
    coord, _ = _make(hass)
    await _refresh(coord)

    assert aioclient_mock.call_count == 1
    method, url, _, headers = aioclient_mock.mock_calls[0]
    assert method.lower() == "get"
    assert str(url) == "https://api.weather.gov/alerts/active?area=XX"
    assert headers["User-Agent"] == build_user_agent(CONTACT)
    assert CONTACT in headers["User-Agent"]
    assert headers["Accept"] == "application/geo+json"
    assert "If-None-Match" not in headers
    assert "If-Modified-Since" not in headers
    # Privacy: the home location never leaves the house.
    sent = str(url) + " " + " ".join(str(v) for v in headers.values())
    for digits in ("40.0", "-100.0", "100.0", "-100"):
        assert digits not in sent


async def test_304_reuses_previous_body(hass, aioclient_mock, home, start):
    modified = "Sat, 05 Dec 2026 19:59:00 GMT"
    aioclient_mock.get(
        FEED, json=_body(TOR_HOME, SVR_FAR), headers={"ETag": '"v1"', "Last-Modified": modified}
    )
    coord, _ = _make(hass)
    first = await _refresh(coord)

    aioclient_mock.clear_requests()
    aioclient_mock.get(FEED, status=304)
    start.tick(timedelta(seconds=60))
    data = await _refresh(coord)

    assert aioclient_mock.call_count == 1
    headers = aioclient_mock.mock_calls[0][3]
    assert headers["If-None-Match"] == '"v1"'
    assert headers["If-Modified-Since"] == modified
    assert _ids(data) == _ids(first) == ["tor-home", "svr-regional"]
    assert data.last_success == T0 + timedelta(seconds=60)
    assert data.data_as_of == T0 + timedelta(seconds=60)
    assert data.consecutive_failures == 0
    assert data.last_error is None


async def test_feed_failure_while_warning_active(hass, aioclient_mock, home, start):
    aioclient_mock.get(FEED, json=_body(TOR_HOME))
    coord, _ = _make(hass)
    await _refresh(coord)

    aioclient_mock.clear_requests()
    aioclient_mock.get(FEED, status=500)
    for minute in range(1, 11):
        start.move_to(T0 + timedelta(minutes=minute))
        data = await _refresh(coord)
        assert _ids(data) == ["tor-home"]  # never an all-clear
        assert data.assessments[0].classification == "at_home"
        assert data.data_as_of == T0
        assert data.last_success == T0
        assert data.consecutive_failures >= 1
        assert "500" in data.last_error
        assert _stale(coord) is (minute > 5)
    assert aioclient_mock.call_count >= 1


async def test_expiry_while_stale(hass, aioclient_mock, home, start):
    short = _feature("tor-short", geometry=_box(HOME_LAT, HOME_LON), ends=T0 + timedelta(minutes=3))
    aioclient_mock.get(FEED, json=_body(short, SVR_FAR))
    coord, _ = _make(hass)
    await _refresh(coord)

    aioclient_mock.clear_requests()
    aioclient_mock.get(FEED, status=503)
    start.move_to(T0 + timedelta(minutes=2))
    assert _ids(await _refresh(coord)) == ["tor-short", "svr-regional"]
    start.move_to(T0 + timedelta(minutes=3))
    data = await _refresh(coord)
    assert _ids(data) == ["svr-regional"]
    assert data.data_as_of == T0
    assert data.consecutive_failures >= 1


async def test_recovery_after_outage(hass, aioclient_mock, home, start, caplog):
    caplog.set_level(logging.INFO, logger=coord_mod.__name__)
    aioclient_mock.get(FEED, json=_body(TOR_HOME))
    coord, _ = _make(hass)
    await _refresh(coord)

    aioclient_mock.clear_requests()
    aioclient_mock.get(FEED, status=502)
    for _ in range(3):
        start.move_to(coord.data.next_fetch_after or dt_util.utcnow() + timedelta(seconds=60))
        await _refresh(coord)
    assert coord.data.consecutive_failures == 3
    assert aioclient_mock.call_count == 3
    start.move_to(T0 + timedelta(minutes=20))
    assert _stale(coord) is True

    aioclient_mock.clear_requests()
    aioclient_mock.get(FEED, json=_body(SVR_FAR))
    data = await _refresh(coord)  # the backoff (until T0+8 min) has passed
    assert aioclient_mock.call_count == 1
    assert data.consecutive_failures == 0
    assert data.next_fetch_after is None
    assert data.last_error is None
    assert data.last_success == dt_util.utcnow()
    assert _ids(data) == ["svr-regional"]
    assert _stale(coord) is False

    records = [r for r in caplog.records if r.name == coord_mod.__name__]
    warnings = [r for r in records if r.levelno == logging.WARNING]
    infos = [r for r in records if r.levelno == logging.INFO]
    assert len(warnings) == 1 and "502" in warnings[0].getMessage()
    assert len(infos) == 1
    assert not [r for r in records if r.levelno >= logging.ERROR]


@pytest.mark.parametrize(
    ("retry_after", "expected_wait"),
    [
        ("300", 300),
        ("http-date", 300),
        ("soon", 60),
        ("-5", 60),
        ("30", 60),  # the exponential floor still applies
        ("99999999999", 3600),  # clamped to an hour
    ],
)
async def test_429_respects_retry_after(
    hass, aioclient_mock, home, start, retry_after, expected_wait
):
    if retry_after == "http-date":
        retry_after = format_datetime(T0 + timedelta(seconds=300), usegmt=True)
    aioclient_mock.get(FEED, status=429, headers={"Retry-After": retry_after})
    coord, _ = _make(hass)
    data = await _refresh(coord)
    assert data.consecutive_failures == 1
    assert data.next_fetch_after == T0 + timedelta(seconds=expected_wait)
    assert "429" in data.last_error

    aioclient_mock.clear_requests()
    tor = _feature("tor-home", geometry=_box(HOME_LAT, HOME_LON), ends=T0 + timedelta(hours=3))
    aioclient_mock.get(FEED, json=_body(tor))
    for seconds in range(60, expected_wait - 10, 60):
        start.move_to(T0 + timedelta(seconds=seconds))
        await _refresh(coord)
    start.move_to(T0 + timedelta(seconds=expected_wait - 10))
    data = await _refresh(coord)
    assert aioclient_mock.call_count == 0
    assert data.assessments == []
    assert data.last_success is None

    start.move_to(T0 + timedelta(seconds=expected_wait))
    data = await _refresh(coord)
    assert aioclient_mock.call_count == 1
    assert _ids(data) == ["tor-home"]
    assert data.consecutive_failures == 0


async def test_5xx_exponential_backoff_capped_at_900(hass, aioclient_mock, home, start):
    aioclient_mock.get(FEED, status=500)
    coord, _ = _make(hass)
    waits = []
    for n in range(1, 8):
        now = dt_util.utcnow()
        data = await _refresh(coord)
        assert aioclient_mock.call_count == n
        assert data.consecutive_failures == n
        waits.append((data.next_fetch_after - now).total_seconds())
        # Skipped while the backoff holds.
        start.move_to(data.next_fetch_after - timedelta(seconds=10))
        await _refresh(coord)
        assert aioclient_mock.call_count == n
        # Within the 5 s tolerance (timer jitter), the next cycle fetches.
        start.move_to(data.next_fetch_after - timedelta(seconds=4))
    assert waits == [60, 120, 240, 480, 900, 900, 900]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"text": "<html><body>502 Bad Gateway</body></html>"},
        {"json": {}},
        {"json": {"features": None}},
        {"json": {"features": {"0": "x"}}},
        {"json": [1, 2]},
        {"text": '{"type": "FeatureCollection", "features": [{"type": "Feat'},
        {"json": {"features": [{"properties": {}}]}},
        {"json": {"features": [1, 2]}},
        {"json": {"features": [{"properties": {"id": "x"}}]}},
    ],
    ids=[
        "html", "empty-object", "features-null", "features-object", "list", "truncated",
        "features-no-properties", "features-not-objects", "features-no-event",
    ],
)
async def test_200_with_bad_body_is_failure(hass, aioclient_mock, home, start, kwargs):
    aioclient_mock.get(FEED, json=_body(TOR_HOME))
    coord, _ = _make(hass)
    await _refresh(coord)

    aioclient_mock.clear_requests()
    aioclient_mock.get(FEED, **kwargs)
    start.tick(timedelta(seconds=60))
    data = await _refresh(coord)
    assert aioclient_mock.call_count == 1
    assert _ids(data) == ["tor-home"]  # never zero alerts
    assert data.consecutive_failures == 1
    assert data.last_error
    assert data.last_success == T0
    assert data.data_as_of == T0
    assert data.next_fetch_after == T0 + timedelta(seconds=120)


async def test_partial_parse_failure_is_success_and_warns_once_per_streak(
    hass, aioclient_mock, home, start, caplog
):
    caplog.set_level(logging.WARNING, logger=coord_mod.__name__)
    partial = _body(TOR_HOME, {"properties": {"id": "no-event"}}, 7)
    aioclient_mock.get(FEED, json=partial)
    coord, _ = _make(hass)
    for _ in range(2):
        data = await _refresh(coord)
        assert _ids(data) == ["tor-home"]
        assert data.consecutive_failures == 0
        start.tick(timedelta(seconds=60))

    def warnings() -> list[logging.LogRecord]:
        return [
            r
            for r in caplog.records
            if r.name == coord_mod.__name__ and r.levelno == logging.WARNING
        ]

    assert len(warnings()) == 1
    assert "2 of 3" in warnings()[0].getMessage()

    # A clean body ends the streak; the next partial one warns again.
    aioclient_mock.clear_requests()
    aioclient_mock.get(FEED, json=_body(TOR_HOME))
    await _refresh(coord)
    start.tick(timedelta(seconds=60))
    aioclient_mock.clear_requests()
    aioclient_mock.get(FEED, json=partial)
    await _refresh(coord)
    assert len(warnings()) == 2


@pytest.mark.parametrize(
    "exc", [aiohttp.ClientError("boom"), TimeoutError(), aiohttp.ServerDisconnectedError()]
)
async def test_network_error_and_timeout_are_failures(hass, aioclient_mock, home, start, exc):
    aioclient_mock.get(FEED, json=_body(TOR_HOME))
    coord, _ = _make(hass)
    await _refresh(coord)

    aioclient_mock.clear_requests()
    aioclient_mock.get(FEED, exc=exc)
    start.tick(timedelta(seconds=60))
    data = await _refresh(coord)
    assert _ids(data) == ["tor-home"]
    assert data.consecutive_failures == 1
    assert data.last_error
    assert data.data_as_of == T0


async def test_home_change_applies_next_cycle(hass, aioclient_mock, home, start):
    aioclient_mock.get(FEED, json=_body(TOR_HOME))
    coord, _ = _make(hass)
    data = await _refresh(coord)
    assert data.assessments[0].classification == "at_home"

    hass.config.latitude = HOME_LAT + 1.0  # about 69 mi north
    start.tick(timedelta(seconds=60))
    data = await _refresh(coord)
    assert data.assessments[0].classification == "distant"

    # Also applies on a cycle that only recomputes (feed failing, backoff active).
    aioclient_mock.clear_requests()
    aioclient_mock.get(FEED, status=500)
    start.tick(timedelta(seconds=60))
    await _refresh(coord)
    hass.config.latitude = HOME_LAT
    start.tick(timedelta(seconds=10))
    data = await _refresh(coord)
    assert aioclient_mock.call_count == 1  # second cycle was skipped by the backoff
    assert data.assessments[0].classification == "at_home"
    for _, url, _, _ in aioclient_mock.mock_calls:
        assert "40." not in str(url) and "41." not in str(url) and "100" not in str(url)


async def test_restart_unknown_until_first_success(hass, aioclient_mock, home, start):
    aioclient_mock.get(FEED, status=500)
    coord, _ = _make(hass)
    assert coord.started_at == T0
    assert coord.stale_after == STALE
    data = await _refresh(coord)
    assert data.last_success is None
    assert data.data_as_of is None
    assert data.assessments == []
    assert _stale(coord) is None

    start.move_to(T0 + STALE)
    await _refresh(coord)
    assert _stale(coord) is None
    start.move_to(T0 + STALE + timedelta(seconds=1))
    await _refresh(coord)
    assert coord.data.last_success is None
    assert _stale(coord) is True


def test_is_stale_rules():
    started = T0
    never = GeoAlertsData([], None, None, "x", 1, None)
    assert never.is_stale(T0 + STALE, STALE, started) is None
    assert never.is_stale(T0 + STALE + timedelta(seconds=1), STALE, started) is True
    ok = GeoAlertsData([], T0, T0, None, 0, None)
    assert ok.is_stale(T0 + STALE, STALE, started) is False
    assert ok.is_stale(T0 + STALE + timedelta(seconds=1), STALE, started) is True


async def test_assessment_crash_returns_previous_data(
    hass, aioclient_mock, home, start, monkeypatch, caplog
):
    aioclient_mock.get(FEED, json=_body(TOR_HOME, SVR_FAR))
    coord, _ = _make(hass)
    await _refresh(coord)

    def boom(*args, **kwargs):
        raise RuntimeError("assess exploded")

    monkeypatch.setattr(coord_mod, "active_alerts", boom)
    for seconds in (60, 120):
        start.move_to(T0 + timedelta(seconds=seconds))
        data = await _refresh(coord)
        assert _ids(data) == ["tor-home", "svr-regional"]
        assert "assess exploded" in data.last_error
        assert data.data_as_of == T0
    crashes = [r for r in caplog.records if "assess exploded" in str(r.exc_info) or "assess exploded" in r.getMessage()]
    assert len(crashes) == 1  # logged once, not every cycle

    monkeypatch.undo()
    start.move_to(T0 + timedelta(seconds=180))
    data = await _refresh(coord)
    assert data.last_error is None
    assert data.last_success == T0 + timedelta(seconds=180)


async def test_assessment_crash_before_any_data_is_not_all_clear(
    hass, aioclient_mock, home, start, monkeypatch
):
    aioclient_mock.get(FEED, json=_body(TOR_HOME))
    monkeypatch.setattr(coord_mod, "active_alerts", lambda *a, **k: 1 / 0)
    coord, _ = _make(hass)
    data = await _refresh(coord)
    assert data.last_error
    assert data.last_success is None  # unknown, never "off"
    assert _stale(coord) is None


async def test_one_alert_failing_assessment_does_not_hide_the_others(
    hass, aioclient_mock, home, start, monkeypatch, caplog
):
    bad = _feature("bad", geometry=_box(HOME_LAT, HOME_LON), ugc=("XXC001",))
    aioclient_mock.get(FEED, json=_body(TOR_HOME, bad, SVR_FAR))
    real_assess = coord_mod.assess

    def flaky(alert, *args, **kwargs):
        if alert.id == "bad":
            raise RuntimeError("bad alert exploded")
        return real_assess(alert, *args, **kwargs)

    monkeypatch.setattr(coord_mod, "assess", flaky)
    coord, _ = _make(hass)
    for _ in range(2):
        data = await _refresh(coord)
        by_id = {a.alert.id: a for a in data.assessments}
        assert set(by_id) == {"tor-home", "bad", "svr-regional"}
        assert by_id["tor-home"].precision == "polygon"
        assert by_id["tor-home"].classification == "at_home"
        assert by_id["svr-regional"].classification == "regional"
        assert by_id["bad"].precision == "unknown"
        assert by_id["bad"].classification == "at_home"  # home UGC: never "outside"
        assert by_id["bad"].distance_mi is None
        assert data.last_error is None
        assert data.last_success == dt_util.utcnow()
        assert _stale(coord) is False
        start.tick(timedelta(seconds=60))
    logged = [r for r in caplog.records if "bad alert exploded" in str(r.exc_info)]
    assert len(logged) == 1  # once per alert id, not every cycle

    # Assessing works again, then fails again: logged again.
    monkeypatch.setattr(coord_mod, "assess", real_assess)
    data = await _refresh(coord)
    assert {a.alert.id: a.precision for a in data.assessments}["bad"] == "polygon"
    monkeypatch.setattr(coord_mod, "assess", flaky)
    start.tick(timedelta(seconds=60))
    await _refresh(coord)
    logged = [r for r in caplog.records if "bad alert exploded" in str(r.exc_info)]
    assert len(logged) == 2


async def test_zone_refresh_started_without_overlap(hass, aioclient_mock, home, start):
    aioclient_mock.get(FEED, json=_body(TOR_HOME))
    coord, zones = _make(hass)
    zones.block = asyncio.Event()
    await _refresh(coord)
    assert zones.calls == [T0]

    start.tick(timedelta(seconds=60))
    await _refresh(coord)
    assert len(zones.calls) == 1  # previous refresh still running

    zones.block.set()
    for _ in range(5):
        await asyncio.sleep(0)
    start.tick(timedelta(seconds=60))
    await _refresh(coord)
    assert zones.calls == [T0, T0 + timedelta(seconds=120)]


async def test_zone_upkeep_starts_after_the_assessment(hass, aioclient_mock, home, start):
    """Codes first looked up at a tick are fetched by that tick's upkeep, not the next one's."""
    watch = _feature("watch", "Tornado Watch", ugc=("YYZ001",))
    aioclient_mock.get(FEED, json=_body(watch))
    coord, zones = _make(hass)
    await _refresh(coord)
    for _ in range(5):
        await asyncio.sleep(0)
    assert zones.events == ["lookup", "upkeep"]


async def test_options_and_defaults(hass, aioclient_mock, home, start):
    coord, _ = _make(hass)
    assert coord.stale_after == timedelta(minutes=5)
    assert coord.event_types == DEFAULT_EVENT_TYPES
    assert coord.update_interval == timedelta(seconds=60)

    other, _ = _make(
        hass,
        {
            CONF_SCAN_INTERVAL: 30,
            CONF_STALE_MINUTES: 10,
            CONF_EVENT_TYPES: ["Tornado Warning"],
            CONF_IMMEDIATE_MI: 1.0,
            CONF_NEARBY_MI: 2.0,
            CONF_REGIONAL_MI: 30.0,
        },
    )
    assert other.update_interval == timedelta(seconds=60)  # minimum enforced
    assert other.stale_after == timedelta(minutes=10)
    assert other.event_types == ("Tornado Warning",)

    aioclient_mock.get(FEED, json=_body(SVR_FAR))
    data = await _refresh(other)
    assert data.assessments[0].classification == "regional"  # 17 mi <= 30 mi
    far = _feature("far", geometry=_box(HOME_LAT + 0.5, HOME_LON))  # about 31 mi
    aioclient_mock.clear_requests()
    aioclient_mock.get(FEED, json=_body(far))
    start.tick(timedelta(seconds=60))
    assert (await _refresh(other)).assessments[0].classification == "distant"
