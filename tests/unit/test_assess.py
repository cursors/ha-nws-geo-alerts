"""Tests for assessment (classification, precision) and ranking.

All home points are synthetic. Synthetic-geometry tests use an arbitrary origin far
from the owner (40.0, -100.0). The real fixture is paired only with a synthetic point
chosen from its own polygons and county list; no distances are asserted against it.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from custom_components.nws_geo_alerts import geo
from custom_components.nws_geo_alerts.alerts import Alert, parse_feature
from custom_components.nws_geo_alerts.assess import (
    Assessment,
    Thresholds,
    assess,
    rank,
    to_attr,
    unassessable,
)
from custom_components.nws_geo_alerts.const import EARTH_RADIUS_MI

FIXTURE = Path(__file__).parent.parent / "fixtures" / "real_2026-12-07_pittsburgh.json"
LAT0, LON0 = 40.0, -100.0
MI_PER_DEG_LAT = EARTH_RADIUS_MI * math.pi / 180.0
TH = Thresholds(immediate_mi=5.0, nearby_mi=10.0, regional_mi=20.0)
HOME_UGCS = frozenset({"XXC001", "XXZ001"})


# --- helpers ----------------------------------------------------------------------


def _poly(*rings: list[tuple[float, float]]) -> dict:
    return {"type": "Polygon", "coordinates": [[list(p) for p in r] for r in rings]}


def box_around(lat: float = LAT0, lon: float = LON0, half: float = 0.1) -> dict:
    """A square containing (lat, lon)."""
    return _poly(
        [
            (lon - half, lat - half),
            (lon + half, lat - half),
            (lon + half, lat + half),
            (lon - half, lat + half),
            (lon - half, lat - half),
        ]
    )


def diamond_at(dist_mi: float, north: bool = True) -> dict:
    """A diamond whose nearest vertex lies dist_mi due north (or south) of the origin.

    The nearest point is that vertex on the origin's meridian, so the distance is exact.
    """
    sign = 1.0 if north else -1.0
    v = LAT0 + sign * dist_mi / MI_PER_DEG_LAT
    return _poly(
        [
            (LON0, v),
            (LON0 + 0.1, v + sign * 0.1),
            (LON0, v + sign * 0.2),
            (LON0 - 0.1, v + sign * 0.1),
            (LON0, v),
        ]
    )


def mk(
    ident: str = "a1",
    event: str = "Tornado Warning",
    geometry: Mapping | None = None,
    ugc: Iterable[str] = (),
    **params,
) -> Alert:
    props = {
        "id": ident,
        "event": event,
        "status": "Actual",
        "messageType": "Alert",
        "headline": f"{event} headline",
        "description": "desc",
        "instruction": "take cover",
        "sent": "2026-12-05T16:00:00-06:00",
        "ends": params.pop("ends", "2026-12-05T17:00:00-06:00"),
        "geocode": {"UGC": list(ugc)},
        "parameters": {k: [v] for k, v in params.items()},
    }
    alert = parse_feature({"properties": props, "geometry": geometry})
    assert alert is not None
    return alert


def zones(table: Mapping[str, Mapping]):
    """A zone_lookup callable backed by a dict, mirroring ZoneCache.lookup."""

    def lookup(ugcs: Iterable[str]) -> tuple[list[Mapping], list[str]]:
        found, missing = [], []
        for u in ugcs:
            if u in table:
                found.append(table[u])
            else:
                missing.append(u)
        return found, missing

    return lookup


NO_ZONES = zones({})


def no_name(_ugc: str) -> str | None:
    return None


def run(
    alert: Alert,
    *,
    home: tuple[float, float] = (LAT0, LON0),
    home_ugcs: frozenset[str] = HOME_UGCS,
    thresholds: Thresholds = TH,
    zone_lookup=NO_ZONES,
    zone_name=no_name,
) -> Assessment:
    return assess(
        alert, home[0], home[1], home_ugcs, thresholds, zone_lookup, zone_name
    )


# --- polygon precision -------------------------------------------------------------


def test_property_inside_polygon():
    a = run(mk(geometry=box_around()))
    assert a.classification == "at_home"
    assert a.precision == "polygon"
    assert a.distance_mi == 0.0
    assert a.bearing_deg is None
    assert a.compass is None
    assert a.tier == 0


def test_property_outside_polygon_home_county_listed():
    """The core fix: a polygon that excludes home overrides home-county membership."""
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    alerts = [parse_feature(f) for f in data["features"]]
    # Synthetic point west of both fixture polygons, declared to be in PAC125,
    # a county both alerts list.
    home = (40.35, -80.70)
    for alert in alerts:
        assert alert is not None
        assert geo.relate(home[0], home[1], alert.geometry).inside is False
        a = run(alert, home=home, home_ugcs=frozenset({"PAC125"}))
        assert a.classification != "at_home"
        assert a.precision == "polygon"
        assert a.home_ugc_match is True
        assert a.distance_mi is not None and a.distance_mi > 0
        assert a.compass is not None


def test_on_boundary_is_at_home():
    # The west edge lies on the origin's meridian, so home sits exactly on it.
    edge = _poly(
        [
            (LON0, LAT0 - 0.1),
            (LON0 + 0.2, LAT0 - 0.1),
            (LON0 + 0.2, LAT0 + 0.1),
            (LON0, LAT0 + 0.1),
            (LON0, LAT0 - 0.1),
        ]
    )
    a = run(mk(geometry=edge))
    assert a.classification == "at_home"
    assert a.precision == "polygon"
    assert a.distance_mi == 0.0


def test_adjacent_county_nearby():
    a = run(mk(geometry=diamond_at(7.0), ugc=("XXC002",)))
    assert a.classification == "nearby"
    assert a.precision == "polygon"
    assert a.distance_mi == pytest.approx(7.0, abs=1e-6)
    assert a.bearing_deg == pytest.approx(0.0, abs=1e-6)
    assert a.compass == "N"
    assert a.home_ugc_match is False
    assert a.tier == 1


def test_multipolygon_alert():
    far = diamond_at(30.0)["coordinates"]
    near = diamond_at(8.0, north=False)["coordinates"]
    home_part = box_around()["coordinates"]
    multi_out = {"type": "MultiPolygon", "coordinates": [far, near]}
    a = run(mk(geometry=multi_out))
    assert a.classification == "nearby"
    assert a.distance_mi == pytest.approx(8.0, abs=1e-6)
    assert a.compass == "S"
    multi_in = {"type": "MultiPolygon", "coordinates": [far, home_part]}
    b = run(mk(geometry=multi_in))
    assert b.classification == "at_home"
    assert b.precision == "polygon"


def test_distant_and_regional_thresholds():
    assert run(mk(geometry=diamond_at(3.0))).classification == "immediate"
    assert run(mk(geometry=diamond_at(15.0))).classification == "regional"
    assert run(mk(geometry=diamond_at(50.0))).classification == "distant"
    # Home-UGC match floors an outside polygon at regional, never at_home.
    a = run(mk(geometry=diamond_at(50.0), ugc=("XXC001",)))
    assert a.classification == "regional"
    assert a.home_ugc_match is True
    assert a.distance_mi == pytest.approx(50.0, abs=1e-6)
    near = run(mk(geometry=diamond_at(3.0), ugc=("XXC001",)))
    assert near.classification == "immediate"


def test_threshold_boundary_inclusive():
    geometry = diamond_at(5.0)
    d = geo.relate(LAT0, LON0, geometry).distance_mi
    exact = Thresholds(immediate_mi=d, nearby_mi=d + 5, regional_mi=d + 15)
    assert run(mk(geometry=geometry), thresholds=exact).classification == "immediate"
    nearby_edge = Thresholds(immediate_mi=d / 2, nearby_mi=d, regional_mi=d * 2)
    assert run(mk(geometry=geometry), thresholds=nearby_edge).classification == "nearby"
    reg_edge = Thresholds(immediate_mi=d / 4, nearby_mi=d / 2, regional_mi=d)
    assert run(mk(geometry=geometry), thresholds=reg_edge).classification == "regional"
    beyond = Thresholds(immediate_mi=d / 4, nearby_mi=d / 2, regional_mi=d * 0.999)
    assert run(mk(geometry=geometry), thresholds=beyond).classification == "distant"


# --- zone / unknown precision --------------------------------------------------------


def test_missing_geometry_home_ugc_is_at_home_unknown():
    a = run(mk(geometry=None, ugc=("XXC001", "XXC002")))
    assert a.classification == "at_home"
    assert a.precision == "unknown"
    assert a.distance_mi is None  # at home by UGC only: never "0 miles"
    assert a.bearing_deg is None
    assert a.compass is None
    assert a.home_ugc_match is True


def test_missing_geometry_no_home_ugc_is_regional_unknown():
    a = run(mk(geometry=None, ugc=("XXC002",)))
    assert a.classification == "regional"
    assert a.precision == "unknown"
    assert a.distance_mi is None
    assert a.bearing_deg is None
    assert a.compass is None


def test_no_geometry_no_ugc_is_regional_unknown():
    a = run(mk(geometry=None, ugc=()))
    assert (a.classification, a.precision, a.distance_mi) == ("regional", "unknown", None)


def test_malformed_geometry_falls_back_to_zone():
    bad = {"type": "Polygon", "coordinates": [[["x", 1], [2, 3]]]}
    a = run(mk(geometry=bad, ugc=("XXC002",)), zone_lookup=zones({"XXC002": diamond_at(8.0)}))
    assert a.classification == "nearby"
    assert a.precision == "zone"
    assert a.distance_mi == pytest.approx(8.0, abs=1e-6)
    assert a.compass == "N"


def test_malformed_geometry_no_zone_home_ugc_at_home_unknown():
    bad = {"type": "Point", "coordinates": [LON0, LAT0]}
    a = run(mk(geometry=bad, ugc=("XXC001",)))
    assert a.classification == "at_home"
    assert a.precision == "unknown"
    assert a.distance_mi is None


def test_county_watch_zone_at_home():
    watch = mk(event="Tornado Watch", geometry=None, ugc=("XXC027",))
    a = run(
        watch,
        home_ugcs=frozenset({"XXC027"}),
        zone_lookup=zones({"XXC027": box_around()}),
    )
    assert a.classification == "at_home"
    assert a.precision == "zone"
    assert a.tier == 3


def test_zone_watch_adjacent_county():
    watch = mk(event="Tornado Watch", geometry=None, ugc=("XXC002",))
    a = run(watch, zone_lookup=zones({"XXC002": diamond_at(8.0)}))
    assert a.classification == "nearby"
    assert a.precision == "zone"
    assert a.distance_mi == pytest.approx(8.0, abs=1e-6)
    assert a.home_ugc_match is False
    assert a.tier == 5


def test_zone_uses_nearest_resolved_part():
    table = {"XXC002": diamond_at(18.0), "XXC003": diamond_at(4.0, north=False)}
    a = run(mk(geometry=None, ugc=("XXC002", "XXC003")), zone_lookup=zones(table))
    assert a.classification == "immediate"
    assert a.precision == "zone"
    assert a.distance_mi == pytest.approx(4.0, abs=1e-6)
    assert a.compass == "S"


def test_partial_zone_resolution_is_unknown():
    """Review Focus 2: resolved parts outside + some unresolved is never 'outside'."""
    table = {"XXC002": diamond_at(8.0)}
    a = run(mk(geometry=None, ugc=("XXC002", "XXC009")), zone_lookup=zones(table))
    assert a.precision == "unknown"
    assert a.classification == "regional"
    assert a.distance_mi is None
    assert a.bearing_deg is None
    assert a.compass is None
    # Same, but with a home UGC listed: applicable, location unknown.
    b = run(mk(geometry=None, ugc=("XXC002", "XXC001")), zone_lookup=zones(table))
    assert b.precision == "unknown"
    assert b.classification == "at_home"
    assert b.distance_mi is None
    assert b.bearing_deg is None and b.compass is None


def test_partial_zone_invalid_geometry_counts_as_unresolved():
    table = {"XXC002": diamond_at(8.0), "XXC003": {"type": "Polygon", "coordinates": []}}
    a = run(mk(geometry=None, ugc=("XXC002", "XXC003")), zone_lookup=zones(table))
    assert a.precision == "unknown"
    assert a.classification == "regional"
    assert a.distance_mi is None


def test_partial_zone_home_inside_resolved_part_is_zone_at_home():
    table = {"XXC002": box_around()}
    a = run(mk(geometry=None, ugc=("XXC002", "XXC009")), zone_lookup=zones(table))
    assert a.classification == "at_home"
    assert a.precision == "zone"
    assert a.distance_mi == 0.0


def test_home_ugc_zone_alert_is_at_home():
    """With no polygon, official home-area membership is authoritative for the
    classification, but only geometry that confirms inside gives distance 0."""
    # All resolved, home inside: zone precision, distance 0.
    a = run(
        mk(geometry=None, ugc=("XXC001", "XXC002")),
        zone_lookup=zones({"XXC001": box_around(), "XXC002": diamond_at(30.0)}),
    )
    assert (a.classification, a.precision, a.distance_mi) == ("at_home", "zone", 0.0)
    assert a.bearing_deg is None and a.compass is None
    # All resolved but the cached home-zone shape misses home: still at_home, but the
    # geometry does not confirm inside, so no distance.
    b = run(
        mk(geometry=None, ugc=("XXC001",)),
        zone_lookup=zones({"XXC001": diamond_at(2.0)}),
    )
    assert (b.classification, b.precision, b.distance_mi) == ("at_home", "zone", None)
    assert b.bearing_deg is None and b.compass is None
    # Home UGC unresolved: unknown precision.
    c = run(
        mk(geometry=None, ugc=("XXC001", "XXC002")),
        zone_lookup=zones({"XXC002": diamond_at(30.0)}),
    )
    assert (c.classification, c.precision, c.distance_mi) == ("at_home", "unknown", None)
    assert c.bearing_deg is None and c.compass is None


def test_valid_polygon_overrides_home_ugc_zone():
    # Zone geometry would say inside, but the polygon excludes home.
    a = run(
        mk(geometry=diamond_at(7.0), ugc=("XXC001",)),
        zone_lookup=zones({"XXC001": box_around()}),
    )
    assert a.classification == "nearby"
    assert a.precision == "polygon"
    assert a.home_ugc_match is True


# --- unassessable ------------------------------------------------------------------


def test_unassessable_home_ugc_is_at_home_unknown():
    names = {"XXC001": "Example"}.get
    a = unassessable(mk(geometry=box_around(), ugc=("XXC001", "XXC002")), HOME_UGCS, names)
    assert (a.classification, a.precision) == ("at_home", "unknown")
    assert (a.distance_mi, a.bearing_deg, a.compass) == (None, None, None)
    assert a.home_ugc_match is True
    assert a.home_area_names == ("Example County",)
    assert a.tier == 0


def test_unassessable_without_home_ugc_is_regional_unknown():
    a = unassessable(mk(event="Tornado Watch", ugc=("XXC002",)), HOME_UGCS, no_name)
    assert (a.classification, a.precision, a.distance_mi) == ("regional", "unknown", None)
    assert a.home_ugc_match is False
    assert a.home_area_names == ()
    assert a.tier == 5


def test_unassessable_survives_a_failing_zone_name():
    def broken(_ugc):
        raise RuntimeError("names broken")

    a = unassessable(mk(ugc=("XXC001",)), HOME_UGCS, broken)
    assert a.home_area_names == ("XXC001",)
    assert a.classification == "at_home"


# --- ranking -----------------------------------------------------------------------


def ids(assessments: Iterable[Assessment]) -> list[str]:
    return [a.alert.id for a in assessments]


def test_overlapping_warnings_ranked():
    tor7 = run(mk("tor7", "Tornado Warning", diamond_at(7.0)))
    svr3 = run(mk("svr3", "Severe Thunderstorm Warning", diamond_at(3.0)))
    assert (tor7.classification, svr3.classification) == ("nearby", "immediate")
    assert (tor7.tier, svr3.tier) == (1, 1)
    assert ids(rank([svr3, tor7])) == ["tor7", "svr3"]

    tor12 = run(mk("tor12", "Tornado Warning", diamond_at(12.0)), thresholds=Thresholds(5, 15, 20))
    tor4 = run(mk("tor4", "Tornado Warning", diamond_at(4.0)), thresholds=Thresholds(5, 15, 20))
    assert ids(rank([tor12, tor4])) == ["tor4", "tor12"]

    tor_home = run(mk("tor_home", "Tornado Warning", box_around()))
    svr_home = run(mk("svr_home", "Severe Thunderstorm Warning", box_around()))
    assert ids(rank([svr_home, tor_home])) == ["tor_home", "svr_home"]

    tor3 = run(mk("tor3", "Tornado Warning", diamond_at(3.0)))
    assert ids(rank([tor3, svr_home])) == ["svr_home", "tor3"]


def test_tiers():
    assert run(mk(geometry=box_around())).tier == 0
    assert run(mk(geometry=diamond_at(3.0))).tier == 1
    assert run(mk(geometry=diamond_at(8.0))).tier == 1
    assert run(mk(event="Tornado Watch", geometry=box_around())).tier == 3
    assert run(mk(geometry=diamond_at(15.0))).tier == 4
    assert run(mk(geometry=None, ugc=("XXC002",))).tier == 4  # regional unknown warning
    assert run(mk(event="Tornado Watch", geometry=diamond_at(3.0))).tier == 5
    assert run(mk(event="Flood Advisory", geometry=diamond_at(15.0))).tier == 5
    assert run(mk(geometry=diamond_at(50.0))).tier == 6
    assert run(mk(event="Tornado Watch", geometry=diamond_at(50.0))).tier == 6


def test_tiers_non_warnings_at_home():
    """Advisories and statements at home rank with the not-at-home non-warnings (5);
    watches and other non-warnings at home stay in tier 3."""
    flood_adv = mk(event="Flood Advisory", geometry=box_around())
    assert flood_adv.level == "advisory"
    assert run(flood_adv).tier == 5
    sps = mk(event="Special Weather Statement", geometry=box_around())
    assert sps.level == "statement"
    assert run(sps).tier == 5
    assert run(mk(event="Tornado Watch", geometry=box_around())).tier == 3
    cem = mk(event="Civil Emergency Message", geometry=box_around())
    assert cem.level == "other"
    assert run(cem).tier == 3
    # By the home-UGC rule too.
    assert run(mk(event="Wind Advisory", geometry=None, ugc=("XXC001",))).tier == 5
    assert run(mk(event="Tornado Watch", geometry=None, ugc=("XXC001",))).tier == 3


def test_rank_tiebreakers():
    geom = box_around()
    # Emergency before non-emergency (same event, same tier).
    plain = run(mk("plain", geometry=geom))
    emerg = run(mk("emerg", geometry=geom, tornadoDamageThreat="CATASTROPHIC"))
    assert emerg.alert.is_emergency
    assert ids(rank([plain, emerg])) == ["emerg", "plain"]
    # CONSIDERABLE before none.
    cons = run(mk("cons", geometry=geom, tornadoDamageThreat="CONSIDERABLE"))
    assert ids(rank([plain, cons])) == ["cons", "plain"]
    # Unknown events sort after prioritized events.
    other = run(mk("other", "Extreme Wind Warning", geom))
    ffw = run(mk("ffw", "Flash Flood Warning", geom))
    assert ids(rank([other, ffw])) == ["ffw", "other"]
    # Distance None last.
    known = run(mk("known", geometry=diamond_at(15.0)))
    unknown = run(mk("unknown", geometry=None, ugc=("XXC002",)))
    assert (known.tier, unknown.tier) == (4, 4)
    assert ids(rank([unknown, known])) == ["known", "unknown"]
    # end_time ascending, None last.
    early = run(mk("early", geometry=geom, ends="2026-12-05T16:30:00-06:00"))
    late = run(mk("late", geometry=geom, ends="2026-12-05T18:00:00-06:00"))
    none = run(mk("none", geometry=geom, ends=None))
    assert none.alert.end_time is None
    assert ids(rank([none, late, early])) == ["early", "late", "none"]


def test_watch_preserved_alongside_nearby_warning():
    warning = run(mk("w", "Tornado Warning", diamond_at(7.0)))
    watch = run(
        mk("watch", "Tornado Watch", None, ugc=("XXC001",)),
        zone_lookup=zones({"XXC001": box_around()}),
    )
    ranked = rank([watch, warning])
    assert ids(ranked) == ["w", "watch"]
    assert len(ranked) == 2


# --- to_attr -----------------------------------------------------------------------


ATTR_KEYS = {
    "id", "event", "level", "classification", "precision", "distance_mi",
    "bearing_deg", "compass", "home_ugc_match", "area", "headline", "severity",
    "urgency", "certainty", "office", "sent", "effective", "onset", "ends",
    "motion_from_deg", "motion_toward", "motion_speed_mph", "max_wind_gust_mph",
    "max_hail_in", "tornado_detection", "tornado_damage_threat",
    "thunderstorm_damage_threat", "flash_flood_damage_threat", "is_emergency",
}  # fmt: skip


def test_to_attr_has_no_geometry_and_is_json_serialisable():
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    tor = parse_feature(data["features"][0])
    assert tor is not None
    a = run(tor, home=(40.35, -80.70), home_ugcs=frozenset({"PAC125"}),
            zone_name={"PAC125": "Washington"}.get)  # fmt: skip
    attr = to_attr(a, include_text=False)
    assert set(attr) == ATTR_KEYS
    assert "geometry" not in json.dumps(attr)
    json.dumps(attr)  # no default handler
    assert attr["area"] == "Washington County"
    assert isinstance(attr["ends"], str)
    assert datetime.fromisoformat(attr["ends"]) == tor.end_time
    assert datetime.fromisoformat(attr["sent"]) == tor.sent
    assert attr["distance_mi"] == round(a.distance_mi, 1)
    assert attr["bearing_deg"] == round(a.bearing_deg)
    assert isinstance(attr["bearing_deg"], int)
    assert attr["level"] == "warning"
    assert attr["max_hail_in"] == 0.0

    full = to_attr(a, include_text=True)
    assert set(full) == ATTR_KEYS | {"description", "instruction"}
    assert full["description"] == tor.description
    json.dumps(full)


def test_to_attr_rounding_and_nulls():
    a = run(mk(geometry=diamond_at(7.04)))
    attr = to_attr(a, include_text=False)
    assert attr["distance_mi"] == 7.0
    assert attr["bearing_deg"] == 0
    assert attr["compass"] == "N"
    assert attr["area"] is None
    assert attr["motion_toward"] is None
    u = to_attr(run(mk(geometry=None, ugc=("XXC002",))), include_text=False)
    assert (u["distance_mi"], u["bearing_deg"], u["compass"]) == (None, None, None)
    json.dumps(u)
    # A bearing just under 360 rounds to 0, not 360.
    shifted = replace(a, bearing_deg=359.7)
    assert to_attr(shifted, include_text=False)["bearing_deg"] == 0


def test_to_attr_motion_and_datetimes():
    motion = "2026-12-05T21:45:00-00:00...storm...240DEG...25KT...40.30,-80.50"
    a = run(mk(geometry=diamond_at(7.0), eventMotionDescription=motion))
    attr = to_attr(a, include_text=False)
    assert attr["motion_from_deg"] == 240
    assert attr["motion_toward"] == "ENE"
    assert attr["motion_speed_mph"] == 29
    assert attr["ends"] == datetime(2026, 12, 5, 23, 0, tzinfo=UTC).isoformat()
    assert attr["sent"] == datetime(2026, 12, 5, 22, 0, tzinfo=UTC).isoformat()
    json.dumps(attr)


def test_area_name_county_suffix():
    names = {"XXC001": "Example", "XXZ001": "Example"}.get
    a = run(mk(geometry=box_around(), ugc=("XXZ001", "XXC002", "XXC001")), zone_name=names)
    assert a.home_area_names == ("Example", "Example County")
    assert to_attr(a, include_text=False)["area"] == "Example, Example County"


def test_area_name_unknown_uses_code():
    a = run(mk(geometry=box_around(), ugc=("XXC001",)))
    assert a.home_area_names == ("XXC001",)
    assert to_attr(a, include_text=False)["area"] == "XXC001"


def test_area_none_without_home_match():
    a = run(mk(geometry=box_around(), ugc=("XXC002",)), zone_name=lambda u: "Elsewhere")
    assert a.home_area_names == ()
    assert to_attr(a, include_text=False)["area"] is None
