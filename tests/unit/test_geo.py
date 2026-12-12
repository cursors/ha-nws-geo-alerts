"""Tests for the HA-free geometry core.

All home points here are synthetic. The synthetic-geometry tests use an arbitrary
origin far from the owner (40.0, -100.0); the real fixture is paired only with the
synthetic points named in the task brief.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from geographiclib.geodesic import Geodesic

from custom_components.nws_geo_alerts.const import EARTH_RADIUS_MI
from custom_components.nws_geo_alerts.geo import (
    GeoRelation,
    compass_16,
    normalize_geometry,
    project,
    relate,
    relate_union,
)

ORIGIN = (40.0, -100.0)
FIXTURE = Path(__file__).parent.parent / "fixtures" / "real_2026-12-07_pittsburgh.json"
M_PER_MI = 1609.344


# --- helpers (independent spherical trig, not the module under test) -------------


def _dest(
    lat: float, lon: float, bearing_deg: float, dist_mi: float
) -> tuple[float, float]:
    """Spherical destination point; returns (lon, lat) as GeoJSON wants."""
    phi1, lam1 = math.radians(lat), math.radians(lon)
    theta = math.radians(bearing_deg)
    delta = dist_mi / EARTH_RADIUS_MI
    phi2 = math.asin(
        math.sin(phi1) * math.cos(delta)
        + math.cos(phi1) * math.sin(delta) * math.cos(theta)
    )
    lam2 = lam1 + math.atan2(
        math.sin(theta) * math.sin(delta) * math.cos(phi1),
        math.cos(delta) - math.sin(phi1) * math.sin(phi2),
    )
    return (math.degrees(lam2), math.degrees(phi2))


def _xy(
    x_mi: float, y_mi: float, origin: tuple[float, float] = ORIGIN
) -> tuple[float, float]:
    """Local east/north miles around the origin (azimuthal equidistant) to (lon, lat)."""
    if x_mi == 0 and y_mi == 0:
        return (origin[1], origin[0])
    bearing = math.degrees(math.atan2(x_mi, y_mi))
    return _dest(origin[0], origin[1], bearing, math.hypot(x_mi, y_mi))


def _ring(points_xy, close: bool = True) -> list[list[float]]:
    ring = [list(_xy(x, y)) for x, y in points_xy]
    if close:
        ring.append(list(ring[0]))
    return ring


def _square(cx: float, cy: float, half: float) -> list[tuple[float, float]]:
    return [
        (cx - half, cy - half),
        (cx + half, cy - half),
        (cx + half, cy + half),
        (cx - half, cy + half),
    ]


def _polygon(*rings_xy) -> dict:
    return {"type": "Polygon", "coordinates": [_ring(r) for r in rings_xy]}


def _bearing_diff(a: float, b: float) -> float:
    return abs((a - b + 180.0) % 360.0 - 180.0)


# --- basic relations ----------------------------------------------------------------


def test_project_cardinal_directions():
    x, y = project(*ORIGIN, *reversed(_xy(0, 10)))
    assert x == pytest.approx(0, abs=1e-9)
    assert y == pytest.approx(10, abs=1e-9)
    x, y = project(*ORIGIN, *reversed(_xy(7, 0)))
    assert x == pytest.approx(7, abs=1e-9)
    assert y == pytest.approx(0, abs=1e-9)


def test_inside_square():
    rel = relate(*ORIGIN, _polygon(_square(0, 0, 5)))
    assert rel == GeoRelation(inside=True, distance_mi=0.0, bearing_deg=None)
    assert rel.distance_mi == 0
    assert rel.bearing_deg is None


def test_outside_due_south():
    # Square whose north edge lies 10 mi south of home.
    rel = relate(*ORIGIN, _polygon([(-5, -20), (5, -20), (5, -10), (-5, -10)]))
    assert rel is not None and not rel.inside
    assert rel.distance_mi == pytest.approx(10, abs=0.05)
    assert _bearing_diff(rel.bearing_deg, 180.0) <= 1.0
    assert compass_16(rel.bearing_deg) == "S"


def test_on_boundary_vertex_and_edge():
    # Home exactly on a vertex.
    on_vertex = relate(*ORIGIN, _polygon([(0, 0), (5, 0), (5, 5), (0, 5)]))
    assert on_vertex.inside
    assert on_vertex.distance_mi == 0.0 and on_vertex.bearing_deg is None
    # Home 5 m outside the west edge of a square to its east.
    off = 5 / M_PER_MI
    near_edge = relate(
        *ORIGIN, _polygon([(off, -5), (off + 10, -5), (off + 10, 5), (off, 5)])
    )
    assert near_edge.inside
    assert near_edge.distance_mi == 0.0 and near_edge.bearing_deg is None


def test_just_outside_tolerance():
    off = 20 / M_PER_MI
    rel = relate(
        *ORIGIN, _polygon([(off, -5), (off + 10, -5), (off + 10, 5), (off, 5)])
    )
    assert not rel.inside
    assert rel.distance_mi == pytest.approx(0.0124, abs=1e-4)
    assert _bearing_diff(rel.bearing_deg, 90.0) <= 1.0


def test_home_in_hole():
    # Review Focus 3: home inside an interior ring is outside, measured to the hole edge.
    rel = relate(*ORIGIN, _polygon(_square(0, 0, 20), _square(0, 0, 2)))
    assert rel is not None and not rel.inside
    assert rel.distance_mi == pytest.approx(2, abs=0.02)
    assert rel.bearing_deg is not None


def test_in_polygon_with_distant_hole_is_inside():
    rel = relate(*ORIGIN, _polygon(_square(0, 0, 20), _square(10, 10, 2)))
    assert rel.inside


def test_multipolygon_nearest_part_wins():
    geom = {
        "type": "MultiPolygon",
        "coordinates": [
            [_ring(_square(0, 15, 5))],  # south edge 10 mi north
            [_ring(_square(8, 0, 5))],  # west edge 3 mi east
        ],
    }
    rel = relate(*ORIGIN, geom)
    assert not rel.inside
    assert rel.distance_mi == pytest.approx(3, abs=0.02)
    assert _bearing_diff(rel.bearing_deg, 90.0) <= 1.0
    assert compass_16(rel.bearing_deg) == "E"


def test_multipolygon_inside_second_part():
    geom = {
        "type": "MultiPolygon",
        "coordinates": [
            [_ring(_square(0, 30, 5))],
            [_ring(_square(0, 0, 3))],
        ],
    }
    rel = relate(*ORIGIN, geom)
    assert rel == GeoRelation(inside=True, distance_mi=0.0, bearing_deg=None)


TWO_POINT_RING = {"type": "Polygon", "coordinates": [[[-100.0, 40.1], [-99.9, 40.1]]]}
STRING_COORD = {
    "type": "Polygon",
    "coordinates": [[[-100.1, 40.1], ["-99.9", 40.1], [-99.9, 40.2], [-100.1, 40.1]]],
}
LAT_95 = {
    "type": "Polygon",
    "coordinates": [[[-100.1, 40.1], [-99.9, 95.0], [-99.9, 40.2], [-100.1, 40.1]]],
}
GEOMETRY_COLLECTION = {
    "type": "GeometryCollection",
    "geometries": [{"type": "Polygon", "coordinates": [_ring(_square(0, 0, 5))]}],
}


@pytest.mark.parametrize(
    "geometry",
    [
        None,
        {"type": "Point", "coordinates": [-100.0, 40.0]},
        TWO_POINT_RING,
        STRING_COORD,
        LAT_95,
        GEOMETRY_COLLECTION,
    ],
    ids=[
        "none",
        "point",
        "two_point_ring",
        "string_coord",
        "lat_95",
        "geometry_collection",
    ],
)
def test_malformed_returns_none(geometry):
    assert normalize_geometry(geometry) is None
    assert relate(*ORIGIN, geometry) is None


@pytest.mark.parametrize(
    "geometry",
    [
        {"type": "Polygon"},
        {"type": "Polygon", "coordinates": []},
        {"type": "Polygon", "coordinates": "nope"},
        {
            "type": "Polygon",
            "coordinates": [
                [[-100.1, 40.1], [-99.9, 40.1], [-100.1, 40.1], [-99.9, 40.1]]
            ],
        },
        {
            "type": "Polygon",
            "coordinates": [
                [[-100.1, 40.1], [-99.9, 40.1], [-99.9, 40.2], [True, 40.1]]
            ],
        },
        {
            "type": "Polygon",
            "coordinates": [
                [[-180.5, 40.1], [-99.9, 40.1], [-99.9, 40.2], [-180.5, 40.1]]
            ],
        },
        {
            "type": "Polygon",
            "coordinates": [[[float("nan"), 40.1], [-99.9, 40.1], [-99.9, 40.2]]],
        },
        {"type": "MultiPolygon", "coordinates": []},
        {"type": "MultiPolygon", "coordinates": [[[[-100.1, 40.1], [-99.9, 40.1]]]]},
        "Polygon",
    ],
    ids=[
        "no_coords",
        "no_rings",
        "string_coords",
        "two_distinct_points",
        "bool_value",
        "lon_out_of_range",
        "nan",
        "empty_multipolygon",
        "multipolygon_bad_ring",
        "not_a_mapping",
    ],
)
def test_more_malformed_returns_none(geometry):
    assert normalize_geometry(geometry) is None


def test_huge_integer_coordinate_returns_none():
    """An int too large for a float (OverflowError) is invalid, not a crash."""
    geometry = {
        "type": "Polygon",
        "coordinates": [[[10**400, 40.1], [-99.9, 40.1], [-99.9, 40.2], [10**400, 40.1]]],
    }
    assert normalize_geometry(geometry) is None
    assert relate(*ORIGIN, geometry) is None


def test_unclosed_ring_is_closed():
    open_ring = _ring(_square(0, 0, 5), close=False)
    assert len(open_ring) == 4
    norm = normalize_geometry({"type": "Polygon", "coordinates": [open_ring]})
    assert norm is not None
    ring = norm[0][0]
    assert len(ring) == 5
    assert ring[0] == ring[-1]
    assert all(isinstance(p, tuple) and len(p) == 2 for p in ring)
    assert relate(*ORIGIN, {"type": "Polygon", "coordinates": [open_ring]}).inside
    # An unclosed triangle (3 positions) becomes a valid 4-position ring.
    tri = _ring([(-5, -5), (5, -5), (0, 5)], close=False)
    assert len(normalize_geometry({"type": "Polygon", "coordinates": [tri]})[0][0]) == 4


def test_altitude_is_ignored():
    ring = [[lon, lat, 300.0] for lon, lat in _ring(_square(0, 0, 5))]
    norm = normalize_geometry({"type": "Polygon", "coordinates": [ring]})
    assert norm is not None and all(len(p) == 2 for p in norm[0][0])


def test_relate_union():
    inside = _polygon(_square(0, 0, 3))
    north = _polygon(_square(0, 15, 5))  # 10 mi
    east = _polygon(_square(8, 0, 5))  # 3 mi
    assert relate_union(*ORIGIN, []) is None
    assert relate_union(*ORIGIN, [None, {"type": "Point"}]) is None
    rel = relate_union(*ORIGIN, [north, None, east])
    assert not rel.inside and rel.distance_mi == pytest.approx(3, abs=0.02)
    assert relate_union(*ORIGIN, iter([north, inside, east])) == GeoRelation(
        True, 0.0, None
    )


# --- compass -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("bearing", "expected"),
    [
        (0, "N"),
        (11.24, "N"),
        (11.25, "NNE"),
        (348.75, "N"),
        (359.9, "N"),
        (360.0, "N"),
        (-10.0, "N"),
        (22.5, "NNE"),
        (90, "E"),
        (157.5, "SSE"),
        (180, "S"),
        (270, "W"),
        (337.5, "NNW"),
        (348.74, "NNW"),
    ],
)
def test_compass_16_boundaries(bearing, expected):
    assert compass_16(bearing) == expected


# --- WGS84 accuracy ----------------------------------------------------------------

WGS84 = Geodesic.WGS84
# Synthetic homes spread across CONUS latitudes, none near the owner.
WGS_HOMES = [
    (40.0, -100.0),
    (47.0, -120.0),
    (30.0, -85.0),
    (44.0, -72.0),
    (26.0, -81.0),
]


def _ref_nearest_on_edge(home, a, b):
    """True geodesic nearest point on the WGS84 geodesic a→b: dense sample, then golden-section refine."""
    line = WGS84.InverseLine(a[1], a[0], b[1], b[0])
    total = line.s13

    def dist(s):
        p = line.Position(s)
        return WGS84.Inverse(home[0], home[1], p["lat2"], p["lon2"])["s12"]

    n = 200
    samples = [dist(total * i / n) for i in range(n + 1)]
    i = min(range(n + 1), key=samples.__getitem__)
    lo, hi = total * max(i - 1, 0) / n, total * min(i + 1, n) / n
    g = (math.sqrt(5) - 1) / 2
    c, d = hi - g * (hi - lo), lo + g * (hi - lo)
    fc, fd = dist(c), dist(d)
    for _ in range(60):
        if fc < fd:
            hi, d, fd = d, c, fc
            c = hi - g * (hi - lo)
            fc = dist(c)
        else:
            lo, c, fc = c, d, fd
            d = lo + g * (hi - lo)
            fd = dist(d)
    best_s = min((lo + hi) / 2, 0.0, total, key=lambda s: dist(s))
    p = line.Position(best_s)
    inv = WGS84.Inverse(home[0], home[1], p["lat2"], p["lon2"])
    interior = 1.0 < best_s < total - 1.0  # metres from either end
    return inv["s12"] / M_PER_MI, inv["azi1"] % 360.0, interior


def _wgs_cases():
    """50 deterministic cases at 1-40 mi; even i = edge-interior nearest, odd i = vertex nearest."""
    cases = []
    for i in range(50):
        home = WGS_HOMES[i % len(WGS_HOMES)]
        d_m = (1.0 + 39.0 * i / 49) * M_PER_MI
        az = (i * 137.508) % 360.0
        half_m = (3.0 + 4.0 * (i % 7)) * M_PER_MI
        foot = WGS84.Direct(home[0], home[1], az, d_m)
        out = foot["azi2"]  # outward azimuth at the foot point

        def at(azimuth, s, base=foot):
            p = WGS84.Direct(base["lat2"], base["lon2"], azimuth, s)
            return (p["lon2"], p["lat2"])

        apex = (foot["lon2"], foot["lat2"])
        if i % 2 == 0:
            # Long edge perpendicular to home→foot: nearest point is in the edge interior.
            ring = [at(out + 90, half_m), at(out - 90, half_m), at(out, 2 * half_m)]
            kind = "edge"
        else:
            # Wedge opening away from home: nearest point is the apex vertex.
            ring = [apex, at(out + 50, half_m), at(out - 50, half_m)]
            kind = "vertex"
        ring.append(ring[0])
        cases.append((kind, home, ring))
    return cases


def test_distance_matches_wgs84():
    max_rel = max_abs_30 = max_bearing = 0.0
    kinds = {"edge": 0, "vertex": 0}
    for kind, home, ring in _wgs_cases():
        refs = [
            _ref_nearest_on_edge(home, ring[k], ring[k + 1])
            for k in range(len(ring) - 1)
        ]
        ref_d, ref_b, interior = min(refs)
        assert interior == (kind == "edge"), (kind, home)
        rel = relate(
            home[0],
            home[1],
            {"type": "Polygon", "coordinates": [[list(p) for p in ring]]},
        )
        assert rel is not None and not rel.inside, (kind, home)
        assert 0.99 <= ref_d <= 40.01
        err = abs(rel.distance_mi - ref_d)
        max_rel = max(max_rel, err / ref_d)
        if ref_d <= 30.0:
            max_abs_30 = max(max_abs_30, err)
        max_bearing = max(max_bearing, _bearing_diff(rel.bearing_deg, ref_b))
        kinds[kind] += 1
    print(
        f"\nWGS84 check over {sum(kinds.values())} cases {kinds}: "
        f"max relative error {max_rel * 100:.4f}%, "
        f"max absolute error (<=30 mi) {max_abs_30:.5f} mi, "
        f"max bearing error {max_bearing:.4f} deg"
    )
    assert kinds == {"edge": 25, "vertex": 25}
    assert max_rel <= 0.006
    assert max_abs_30 <= 0.15
    assert max_bearing <= 0.5


# --- real fixture with synthetic points ------------------------------------------------


def _fixture_geoms() -> dict[str, dict]:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return {f["properties"]["event"]: f["geometry"] for f in data["features"]}


def test_real_fixture_synthetic_points():
    geoms = _fixture_geoms()
    tor = geoms["Tornado Warning"]
    svr = geoms["Severe Thunderstorm Warning"]

    assert relate(40.30, -80.50, tor).inside

    rel_tor = relate(40.70, -80.10, tor)
    rel_svr = relate(40.70, -80.10, svr)
    assert not rel_tor.inside and not rel_svr.inside
    assert rel_svr.distance_mi < rel_tor.distance_mi
    assert compass_16(rel_svr.bearing_deg) in {"S", "SSE", "SE"}
    assert 15.0 < rel_svr.distance_mi < 30.0

    union = relate_union(40.70, -80.10, [tor, svr])
    assert union == rel_svr
