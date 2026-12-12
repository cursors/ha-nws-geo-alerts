"""Classify alerts by their geographic relation to home, and rank them. Must not import Home Assistant.

Cardinal rule: missing or unknown geometry is never evidence that home is outside the
area. A valid polygon that excludes home, however, overrides home-UGC membership.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from . import geo
from .alerts import Alert
from .const import DEFAULT_EVENT_PRIORITY, EVENT_PRIORITY

ZoneLookup = Callable[[Iterable[str]], tuple[list[Mapping], list[str]]]
ZoneName = Callable[[str], str | None]

AT_HOME = "at_home"
IMMEDIATE = "immediate"
NEARBY = "nearby"
REGIONAL = "regional"
DISTANT = "distant"

POLYGON = "polygon"
ZONE = "zone"
UNKNOWN = "unknown"

_DAMAGE_RANK = {"CATASTROPHIC": 0, "CONSIDERABLE": 1}


@dataclass(frozen=True)
class Thresholds:
    """Distance thresholds in miles; each comparison is inclusive (<=)."""

    immediate_mi: float
    nearby_mi: float
    regional_mi: float


@dataclass(frozen=True)
class Assessment:
    """An alert's classification relative to home."""

    alert: Alert
    classification: str
    precision: str
    distance_mi: float | None
    bearing_deg: float | None
    compass: str | None
    home_ugc_match: bool
    home_area_names: tuple[str, ...]
    tier: int


def _area_name(ugc: str, zone_name: ZoneName) -> str:
    name = zone_name(ugc)
    if not name:
        return ugc
    if len(ugc) > 2 and ugc[2] == "C":
        return f"{name} County"
    return name


def _zone_relation(
    home_lat: float, home_lon: float, ugcs: Iterable[str], zone_lookup: ZoneLookup
) -> tuple[geo.GeoRelation | None, bool]:
    """Relate home to the alert's zone geometry: (relation or None, all resolved).

    Each part is related separately so an invalid part counts as unresolved instead of
    being silently skipped. Returns an inside relation if home is in any resolved part,
    the nearest outside relation only when every UGC resolved, and otherwise None.
    """
    geometries, missing = zone_lookup(ugcs)
    all_resolved = not missing
    nearest: geo.GeoRelation | None = None
    for geometry in geometries:
        rel = geo.relate(home_lat, home_lon, geometry)
        if rel is None:
            all_resolved = False
            continue
        if rel.inside:
            return rel, all_resolved
        if nearest is None or rel.distance_mi < nearest.distance_mi:
            nearest = rel
    if all_resolved and nearest is not None:
        return nearest, True
    return None, False


def _by_distance(distance: float, home_ugc_match: bool, t: Thresholds) -> str:
    if distance <= t.immediate_mi:
        return IMMEDIATE
    if distance <= t.nearby_mi:
        return NEARBY
    if distance <= t.regional_mi:
        return REGIONAL
    return REGIONAL if home_ugc_match else DISTANT


# Non-warning levels that rank with the not-at-home non-warnings even when at home, so a
# Wind Advisory or Special Weather Statement never becomes the highest-priority alert.
_LOW_LEVELS = frozenset({"advisory", "statement"})


def _tier(level: str, classification: str) -> int:
    if classification == DISTANT:
        return 6
    if level == "warning":
        if classification == AT_HOME:
            return 0
        if classification in (IMMEDIATE, NEARBY):
            return 1
        return 4
    if classification == AT_HOME and level not in _LOW_LEVELS:
        return 3  # watches and other non-warnings (e.g. Civil Emergency Message) at home
    return 5


def _home_codes(alert: Alert, home_ugcs: frozenset[str]) -> list[str]:
    return [u for u in dict.fromkeys(alert.ugc) if u in home_ugcs]


def assess(
    alert: Alert,
    home_lat: float,
    home_lon: float,
    home_ugcs: frozenset[str],
    thresholds: Thresholds,
    zone_lookup: ZoneLookup,
    zone_name: ZoneName,
) -> Assessment:
    """Classify one alert against home.

    Distance 0.0 means geometry (the alert's polygon or its resolved zone geometry)
    confirms home is inside. An alert that is at home only by the home-UGC rule has no
    distance (None), whatever its precision.
    """
    home_codes = _home_codes(alert, home_ugcs)
    home_ugc_match = bool(home_codes)
    names = tuple(_area_name(u, zone_name) for u in home_codes)

    distance: float | None
    bearing: float | None
    rel = geo.relate(home_lat, home_lon, alert.geometry)
    if rel is not None:
        precision = POLYGON
        if rel.inside:
            classification, distance, bearing = AT_HOME, 0.0, None
        else:
            distance, bearing = rel.distance_mi, rel.bearing_deg
            classification = _by_distance(distance, home_ugc_match, thresholds)
    else:
        zrel, all_resolved = _zone_relation(home_lat, home_lon, alert.ugc, zone_lookup)
        if zrel is not None and zrel.inside:
            precision = ZONE
            classification, distance, bearing = AT_HOME, 0.0, None
        elif home_ugc_match:
            # No polygon: official home-area membership is authoritative for the
            # classification, but geometry did not confirm inside, so no distance.
            precision = ZONE if all_resolved else UNKNOWN
            classification, distance, bearing = AT_HOME, None, None
        elif zrel is not None:
            precision = ZONE
            distance, bearing = zrel.distance_mi, zrel.bearing_deg
            classification = _by_distance(distance, home_ugc_match, thresholds)
        else:
            precision = UNKNOWN
            classification, distance, bearing = REGIONAL, None, None

    return Assessment(
        alert=alert,
        classification=classification,
        precision=precision,
        distance_mi=distance,
        bearing_deg=bearing,
        compass=geo.compass_16(bearing) if bearing is not None else None,
        home_ugc_match=home_ugc_match,
        home_area_names=names,
        tier=_tier(alert.level, classification),
    )


def unassessable(alert: Alert, home_ugcs: frozenset[str], zone_name: ZoneName) -> Assessment:
    """The assessment for an alert whose geometry could not be assessed (an error).

    Unknown geometry is never evidence that home is outside: at home when a home UGC
    matches, else regional, always precision unknown with no distance or bearing.
    """
    home_codes = _home_codes(alert, home_ugcs)
    try:
        names = tuple(_area_name(u, zone_name) for u in home_codes)
    except Exception:  # noqa: BLE001 - the names are cosmetic; the codes will do
        names = tuple(home_codes)
    classification = AT_HOME if home_codes else REGIONAL
    return Assessment(
        alert=alert,
        classification=classification,
        precision=UNKNOWN,
        distance_mi=None,
        bearing_deg=None,
        compass=None,
        home_ugc_match=bool(home_codes),
        home_area_names=names,
        tier=_tier(alert.level, classification),
    )


def _sort_key(a: Assessment) -> tuple:
    alert = a.alert
    end = alert.end_time
    return (
        a.tier,
        EVENT_PRIORITY.get(alert.event, DEFAULT_EVENT_PRIORITY),
        not alert.is_emergency,
        _DAMAGE_RANK.get((alert.tornado_damage_threat or "").upper(), 2),
        a.distance_mi is None,
        a.distance_mi if a.distance_mi is not None else 0.0,
        end is None,
        end.timestamp() if end is not None else 0.0,
        alert.id,
    )


def rank(assessments: Iterable[Assessment]) -> list[Assessment]:
    """Return assessments in banner priority order (most urgent first)."""
    return sorted(assessments, key=_sort_key)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def to_attr(a: Assessment, include_text: bool) -> dict[str, Any]:
    """Return a compact, JSON-safe dict for entity attributes. Never includes geometry."""
    alert = a.alert
    motion = alert.motion
    attr: dict[str, Any] = {
        "id": alert.id,
        "event": alert.event,
        "level": alert.level,
        "classification": a.classification,
        "precision": a.precision,
        "distance_mi": round(a.distance_mi, 1) if a.distance_mi is not None else None,
        "bearing_deg": (
            int(round(a.bearing_deg)) % 360 if a.bearing_deg is not None else None
        ),
        "compass": a.compass,
        "home_ugc_match": a.home_ugc_match,
        "area": ", ".join(a.home_area_names) if a.home_area_names else None,
        "headline": alert.headline,
        "severity": alert.severity,
        "urgency": alert.urgency,
        "certainty": alert.certainty,
        "office": alert.office,
        "sent": _iso(alert.sent),
        "effective": _iso(alert.effective),
        "onset": _iso(alert.onset),
        "ends": _iso(alert.end_time),
        "motion_from_deg": motion.direction_from_deg if motion else None,
        "motion_toward": motion.toward_compass if motion else None,
        "motion_speed_mph": motion.speed_mph if motion else None,
        "max_wind_gust_mph": alert.max_wind_gust_mph,
        "max_hail_in": alert.max_hail_in,
        "tornado_detection": alert.tornado_detection,
        "tornado_damage_threat": alert.tornado_damage_threat,
        "thunderstorm_damage_threat": alert.thunderstorm_damage_threat,
        "flash_flood_damage_threat": alert.flash_flood_damage_threat,
        "is_emergency": alert.is_emergency,
    }
    if include_text:
        attr["description"] = alert.description
        attr["instruction"] = alert.instruction
    return attr
