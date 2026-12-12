"""Render the dashboard templates in docs/dashboard-banner.md with Home Assistant's engine.

Synthetic attribute data only: no integration is set up and nothing location-derived is used.
"""

from itertools import product
from pathlib import Path
import re

import pytest

from homeassistant.helpers.template import Template

from custom_components.nws_geo_alerts.assess import _tier

DOC = Path(__file__).parents[2] / "docs" / "dashboard-banner.md"
BANNER, ACTIVE_LIST = re.findall(r"```jinja\n(.*?)```", DOC.read_text(encoding="utf-8"), re.S)

TOP = "sensor.highest_priority_property_alert"
STALE = "binary_sensor.geo_weather_alert_feed_stale"
TIME = re.compile(r"\d{1,2}:\d{2} [AP]M")
FORBIDDEN = re.compile(r"\b(safe|clear|all clear)\b", re.I)


def _alert(event="Tornado Warning", level="warning", classification="at_home", **extra):
    base = {
        "id": f"urn:{event}:{classification}",
        "event": event,
        "level": level,
        "classification": classification,
        "precision": "polygon",
        "distance_mi": 0.0,
        "bearing_deg": None,
        "compass": None,
        "home_ugc_match": False,
        "area": None,
        "headline": f"{event} issued",
        "office": "KXXX",
        "effective": "2026-12-05T16:00:00+00:00",
        "ends": "2026-12-05T23:00:00+00:00",
        "motion_from_deg": None,
        "motion_toward": None,
        "motion_speed_mph": None,
        "max_wind_gust_mph": None,
        "max_hail_in": None,
        "tornado_detection": None,
        "tornado_damage_threat": None,
        "thunderstorm_damage_threat": None,
        "flash_flood_damage_threat": None,
        "is_emergency": False,
        "description": "Text.",
        "instruction": "Take shelter now.",
    }
    base.update(extra)
    return base


def _render(hass, template, alerts=(), *, stale=False, top_state=None, helpers=()):
    state = top_state if top_state is not None else (alerts[0]["event"] if alerts else "none")
    hass.states.async_set(TOP, state, {"alerts": list(alerts)})
    hass.states.async_set(STALE, "on" if stale else "off")
    for entity in (
        "binary_sensor.tornado_warning",
        "binary_sensor.severe_thunderstorm_warning",
        "binary_sensor.flash_flood_warning",
    ):
        hass.states.async_set(entity, "on" if entity in helpers else "off")
    out = Template(template, hass).async_render(parse_result=False)
    assert not FORBIDDEN.search(out), out
    return out


def _rows(out):
    return re.findall(r'<ha-alert alert-type="(\w+)">(.*?)</ha-alert>', out, re.S)


async def test_banner_empty_when_nothing_concerns_home(hass):
    assert _render(hass, BANNER).strip() == ""
    regional = _alert(classification="regional", distance_mi=15.0, compass="N")
    advisory = _alert("Wind Advisory", level="advisory", distance_mi=None, precision="zone")
    assert _render(hass, BANNER, [regional, advisory]).strip() == ""


async def test_banner_at_home_polygon(hass):
    out = _render(hass, BANNER, [_alert()])
    [(kind, text)] = _rows(out)
    assert kind == "error"
    assert text.startswith("**Tornado Warning — AT HOME**<br>Property within warning polygon · Until ")
    assert TIME.search(text)


async def test_banner_at_home_zone_geometry(hass):
    out = _render(hass, BANNER, [_alert(precision="zone")])
    assert "Property within warning area" in out


async def test_banner_at_home_unknown_precision(hass):
    alert = _alert(precision="unknown", distance_mi=None, home_ugc_match=True, area="Example County")
    [(kind, text)] = _rows(_render(hass, BANNER, [alert]))
    assert kind == "error"
    assert text.startswith("**Tornado Warning — Example County**<br>Geographic applicability unknown")


async def test_banner_unknown_area_uses_county_label(hass):
    alert = _alert(precision="unknown", distance_mi=None, home_ugc_match=True, area=None)
    assert "**Tornado Warning — Example County**" in _render(hass, BANNER, [alert])


async def test_banner_immediate_and_nearby_with_details(hass):
    tor = _alert(classification="immediate", distance_mi=7.2, compass="SW", bearing_deg=225)
    svr = _alert(
        "Severe Thunderstorm Warning", classification="nearby", distance_mi=3.4, compass="W",
        max_wind_gust_mph=70, max_hail_in=1.5,
    )
    rows = _rows(_render(hass, BANNER, [tor, svr]))
    assert [r[1].split("<br>")[0] for r in rows] == [
        "**Tornado Warning — 7.2 mi SW**",
        "**Severe Thunderstorm Warning — 3.4 mi W**",
    ]
    assert rows[0][1].split("<br>")[1].startswith("Property outside warning polygon · Until ")
    assert rows[1][1].split("<br>")[1].startswith(
        "Property outside warning polygon · 70 mph wind gusts · 1.5-inch hail · Until "
    )


async def test_banner_zero_hail_is_not_shown(hass):
    svr = _alert("Severe Thunderstorm Warning", max_hail_in=0.0, max_wind_gust_mph=60)
    out = _render(hass, BANNER, [svr])
    assert "hail" not in out and "60 mph wind gusts" in out


async def test_banner_watch_at_home(hass):
    watch = _alert(
        "Tornado Watch", level="watch", precision="zone", distance_mi=0.0,
        home_ugc_match=True, area="Example County",
    )
    [(kind, text)] = _rows(_render(hass, BANNER, [watch]))
    assert kind == "warning"
    assert text.startswith("**Tornado Watch**<br>Example County · Until ")


async def test_banner_no_end_time(hass):
    out = _render(hass, BANNER, [_alert(ends=None)])
    assert "Until" not in out and "Property within warning polygon</ha-alert>" in out


async def test_banner_rows_match_integration_tiers(hass):
    """The banner's filter must agree with the integration's tiers 0 to 3, for every combination."""
    levels = ["warning", "watch", "advisory", "statement", "other"]
    classes = ["at_home", "immediate", "nearby", "regional", "distant"]
    for level, cls in product(levels, classes):
        alert = _alert(f"Event {level} {cls}", level=level, classification=cls, distance_mi=4.0, compass="N")
        shown = bool(_rows(_render(hass, BANNER, [alert])))
        assert shown == (_tier(level, cls) <= 3), (level, cls)


@pytest.mark.parametrize("top_state", ["unavailable", "unknown"])
async def test_banner_unavailable_sensor_counts_as_stale(hass, top_state):
    out = _render(hass, BANNER, top_state=top_state, helpers=("binary_sensor.tornado_warning",))
    rows = _rows(out)
    assert rows[0] == ("warning", rows[0][1]) and "**Weather alerts unavailable**" in rows[0][1]
    assert rows[1] == ("error", "**Tornado Warning — Example County**<br>Geographic applicability unknown")


async def test_banner_stale_shows_county_fallback(hass):
    out = _render(
        hass, BANNER, stale=True,
        helpers=("binary_sensor.severe_thunderstorm_warning", "binary_sensor.flash_flood_warning"),
    )
    rows = _rows(out)
    assert [r[0] for r in rows] == ["warning", "error", "error"]
    assert "Severe Thunderstorm Warning — Example County" in rows[1][1]
    assert "Flash Flood Warning — Example County" in rows[2][1]


async def test_banner_stale_does_not_repeat_a_kept_alert(hass):
    """A stale feed keeps affirmative alerts; the county line for the same event is skipped."""
    out = _render(hass, BANNER, [_alert()], stale=True, helpers=("binary_sensor.tornado_warning",))
    rows = _rows(out)
    assert [r[0] for r in rows] == ["warning", "error"]
    assert "AT HOME" in rows[1][1]


async def test_banner_healthy_feed_ignores_county_helpers(hass):
    out = _render(hass, BANNER, helpers=("binary_sensor.tornado_warning",))
    assert out.strip() == ""


async def test_active_list_renders_every_listed_alert_with_details(hass):
    svr = _alert(
        "Severe Thunderstorm Warning", classification="nearby", distance_mi=3.4, compass="W",
        bearing_deg=270, motion_from_deg=240, motion_speed_mph=29, motion_toward="ENE",
        max_wind_gust_mph=70, max_hail_in=1.75, thunderstorm_damage_threat="CONSIDERABLE",
    )
    advisory = _alert(
        "Wind Advisory", level="advisory", precision="zone", distance_mi=None,
        home_ugc_match=True, area="Example County",
    )
    regional = _alert(classification="regional", precision="unknown", distance_mi=None)
    out = _render(hass, ACTIVE_LIST, [svr, advisory, regional])
    rows = _rows(out)
    assert [r[0] for r in rows] == ["error", "warning", "error"]
    assert rows[0][1].startswith("**Severe Thunderstorm Warning** · Nearby · 3.4 mi W · until ")
    assert rows[1][1].startswith(
        "**Wind Advisory** · At home · Example County, geographic applicability unknown"
    )
    assert rows[2][1].startswith("**Tornado Warning** · Regional · location unknown")
    details = rows[0][1]
    for text in (
        "<details><summary>Details</summary>",
        "Classification: Nearby · precision polygon",
        "Distance: 3.4 mi W (270°)",
        "Storm motion: from 240° at 29 mph (toward ENE)",
        "Hail: 1.75 in",
        "Wind gusts: 70 mph",
        "Damage threat: considerable",
        "Office: KXXX",
        "Take shelter now.",
    ):
        assert text in details, text


async def test_active_list_empty_and_stale(hass):
    assert _render(hass, ACTIVE_LIST).strip() == ""
    out = _render(hass, ACTIVE_LIST, stale=True, helpers=("binary_sensor.tornado_warning",))
    assert [r[0] for r in _rows(out)] == ["warning", "error"]
