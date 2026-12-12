"""Geometry core: relate a home point to GeoJSON warning polygons. Must not import Home Assistant.

Every vertex is projected onto a local azimuthal-equidistant plane centred on home
(sphere of radius EARTH_RADIUS_MI). Distances and bearings from home are exact on the
sphere in that projection, so point-in-polygon and nearest-edge work in plain 2-D
geometry with home at the origin (0, 0).
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from itertools import pairwise
from typing import Any

from .const import BOUNDARY_TOLERANCE_MI, EARTH_RADIUS_MI

Position = tuple[float, float]  # (lon, lat)
Ring = list[Position]
Polygon = list[Ring]

_COMPASS_16 = (
    "N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
    "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW",
)  # fmt: skip


@dataclass(frozen=True)
class GeoRelation:
    """Relation of home to a geometry. When inside, distance is 0.0 and bearing is None."""

    inside: bool
    distance_mi: float
    bearing_deg: float | None


_INSIDE = GeoRelation(inside=True, distance_mi=0.0, bearing_deg=None)


def project(
    home_lat: float, home_lon: float, lat: float, lon: float
) -> tuple[float, float]:
    """Project (lat, lon) to azimuthal-equidistant (x_east_mi, y_north_mi) centred on home."""
    phi1 = math.radians(home_lat)
    phi2 = math.radians(lat)
    dlam = math.radians(lon - home_lon)
    # Central angle by haversine (well conditioned at short range).
    h = (
        math.sin((phi2 - phi1) / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2) ** 2
    )
    c = 2 * math.asin(math.sqrt(min(1.0, max(0.0, h))))
    # Initial bearing home -> point.
    az = math.atan2(
        math.sin(dlam) * math.cos(phi2),
        math.cos(phi1) * math.sin(phi2)
        - math.sin(phi1) * math.cos(phi2) * math.cos(dlam),
    )
    r = EARTH_RADIUS_MI * c
    return (r * math.sin(az), r * math.cos(az))


def _number(value: Any) -> float | None:
    """Return value as a finite float, or None if it is not a real number (bools rejected)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        f = float(value)
    except OverflowError:  # an int too large for a float, e.g. 10**400
        return None
    return f if math.isfinite(f) else None


def _normalize_ring(raw: Any) -> Ring | None:
    if not isinstance(raw, (list, tuple)):
        return None
    ring: Ring = []
    for pos in raw:
        if not isinstance(pos, (list, tuple)) or len(pos) < 2:
            return None
        lon, lat = _number(pos[0]), _number(pos[1])
        if (
            lon is None
            or lat is None
            or not -180.0 <= lon <= 180.0
            or not -90.0 <= lat <= 90.0
        ):
            return None
        ring.append((lon, lat))
    if ring and ring[0] != ring[-1]:
        ring.append(ring[0])
    if len(ring) < 4 or len(set(ring)) < 3:
        return None
    return ring


def _normalize_polygon(raw: Any) -> Polygon | None:
    if not isinstance(raw, (list, tuple)) or not raw:
        return None
    polygon: Polygon = []
    for raw_ring in raw:
        ring = _normalize_ring(raw_ring)
        if ring is None:
            return None
        polygon.append(ring)
    return polygon


def normalize_geometry(geometry: Mapping | None) -> list[Polygon] | None:
    """Return polygons -> rings -> (lon, lat), with rings closed; None if missing or malformed.

    Only Polygon and MultiPolygon are accepted. Any invalid ring invalidates the whole
    geometry, so a corrupt part can never be silently dropped.
    """
    if not isinstance(geometry, Mapping):
        return None
    gtype = geometry.get("type")
    coords = geometry.get("coordinates")
    if gtype == "Polygon":
        raw_polygons = [coords]
    elif gtype == "MultiPolygon":
        if not isinstance(coords, (list, tuple)) or not coords:
            return None
        raw_polygons = list(coords)
    else:
        return None
    polygons: list[Polygon] = []
    for raw in raw_polygons:
        polygon = _normalize_polygon(raw)
        if polygon is None:
            return None
        polygons.append(polygon)
    return polygons


def _contains_origin(ring_xy: list[tuple[float, float]]) -> bool:
    """Even-odd ray cast from (0, 0) toward +x."""
    inside = False
    for (x1, y1), (x2, y2) in pairwise(ring_xy):
        if (y1 > 0.0) != (y2 > 0.0):
            x_cross = x1 + (0.0 - y1) * (x2 - x1) / (y2 - y1)
            if x_cross > 0.0:
                inside = not inside
    return inside


def _nearest_on_segment(
    x1: float, y1: float, x2: float, y2: float
) -> tuple[float, float, float]:
    """Return (distance, x, y) of the point on segment p1-p2 nearest to (0, 0)."""
    dx, dy = x2 - x1, y2 - y1
    length_sq = dx * dx + dy * dy
    t = (
        0.0
        if length_sq == 0.0
        else max(0.0, min(1.0, -(x1 * dx + y1 * dy) / length_sq))
    )
    x, y = x1 + t * dx, y1 + t * dy
    return (math.hypot(x, y), x, y)


def _relate_polygons(
    home_lat: float, home_lon: float, polygons: list[Polygon]
) -> GeoRelation:
    best = (math.inf, 0.0, 0.0)
    inside = False
    for polygon in polygons:
        rings_xy = [
            [project(home_lat, home_lon, lat, lon) for lon, lat in ring]
            for ring in polygon
        ]
        if _contains_origin(rings_xy[0]) and not any(
            _contains_origin(h) for h in rings_xy[1:]
        ):
            inside = True
        for ring_xy in rings_xy:
            for (x1, y1), (x2, y2) in pairwise(ring_xy):
                cand = _nearest_on_segment(x1, y1, x2, y2)
                if cand[0] < best[0]:
                    best = cand
    distance, x, y = best
    if inside or distance <= BOUNDARY_TOLERANCE_MI:
        return _INSIDE
    bearing = math.degrees(math.atan2(x, y)) % 360.0
    if bearing >= 360.0:  # -tiny % 360 rounds to 360.0
        bearing = 0.0
    return GeoRelation(inside=False, distance_mi=distance, bearing_deg=bearing)


def relate(
    home_lat: float, home_lon: float, geometry: Mapping | None
) -> GeoRelation | None:
    """Relate home to one GeoJSON geometry; None if the geometry is missing or malformed."""
    polygons = normalize_geometry(geometry)
    if polygons is None:
        return None
    return _relate_polygons(home_lat, home_lon, polygons)


def relate_union(
    home_lat: float, home_lon: float, geometries: Iterable[Mapping]
) -> GeoRelation | None:
    """Relate home to the union of geometries: inside any part is inside, else the nearest wins.

    Invalid parts are skipped; None if there are no valid parts.
    """
    best: GeoRelation | None = None
    for geometry in geometries:
        rel = relate(home_lat, home_lon, geometry)
        if rel is None:
            continue
        if rel.inside:
            return rel
        if best is None or rel.distance_mi < best.distance_mi:
            best = rel
    return best


def compass_16(bearing_deg: float) -> str:
    """Return the 16-point compass label (N, NNE, ... NNW) for a bearing in degrees."""
    index = int(((bearing_deg % 360.0) + 11.25) // 22.5) % 16
    return _COMPASS_16[index]
