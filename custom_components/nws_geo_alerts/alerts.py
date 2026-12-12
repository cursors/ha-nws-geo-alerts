"""Parse NWS CAP alert features. Must not import Home Assistant."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from .geo import compass_16

_VTEC_RE = re.compile(
    r"/[A-Z]\.([A-Z]{3})\.([A-Z]{4})\.([A-Z]{2})\.([A-Z])\.(\d{4})\."
    r"(\d{6}T\d{4}Z)-(\d{6}T\d{4}Z)/"
)
_DEG_RE = re.compile(r"(\d{1,3})\s*DEG", re.IGNORECASE)
_KT_RE = re.compile(r"(\d{1,3})\s*KT", re.IGNORECASE)
_MPH_RE = re.compile(r"(\d+)\s*MPH", re.IGNORECASE)
_LEVEL_BY_SIGNIFICANCE = {"W": "warning", "A": "watch", "Y": "advisory", "S": "statement"}
_LEVEL_BY_SUFFIX = {
    "warning": "warning",
    "watch": "watch",
    "advisory": "advisory",
    "statement": "statement",
}
_KT_TO_MPH = 1.15078
# VTEC actions that end an event: cancelled, expired, upgraded (to another phenomenon).
ENDED_ACTIONS = frozenset({"CAN", "EXP", "UPG"})


def parse_time(text: str | None) -> datetime | None:
    """Parse ISO-8601 with an offset into aware UTC; otherwise None."""
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        parsed = datetime.fromisoformat(text.strip())
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        return parsed.astimezone(UTC)
    except (ValueError, OverflowError):
        return None


def _parse_vtec_time(text: str) -> datetime | None:
    if text == "000000T0000Z":
        return None
    try:
        return datetime.strptime(text, "%y%m%dT%H%MZ").replace(tzinfo=UTC)
    except ValueError:
        return None


@dataclass(frozen=True)
class Vtec:
    """A parsed P-VTEC string."""

    action: str
    office: str
    phenomena: str
    significance: str
    etn: int
    begin: datetime | None
    end: datetime | None

    @property
    def key(self) -> tuple[str, str, str, int]:
        """Return the (office, phenomena, significance, etn) identity."""
        return (self.office, self.phenomena, self.significance, self.etn)


@dataclass(frozen=True)
class StormMotion:
    """Storm motion from the eventMotionDescription parameter."""

    direction_from_deg: int
    speed_kt: int
    speed_mph: int
    toward_compass: str


def parse_vtec(text: str) -> Vtec | None:
    """Parse a P-VTEC string, or return None."""
    if not isinstance(text, str):
        return None
    match = _VTEC_RE.search(text)
    if not match:
        return None
    action, office, phen, sig, etn, begin, end = match.groups()
    return Vtec(
        action=action,
        office=office,
        phenomena=phen,
        significance=sig,
        etn=int(etn),
        begin=_parse_vtec_time(begin),
        end=_parse_vtec_time(end),
    )


def parse_motion(text: str) -> StormMotion | None:
    """Parse an eventMotionDescription string, or return None."""
    if not isinstance(text, str):
        return None
    deg = _DEG_RE.search(text)
    kt = _KT_RE.search(text)
    if not deg or not kt:
        return None
    direction = int(deg.group(1))
    if direction > 360:
        return None
    speed_kt = int(kt.group(1))
    return StormMotion(
        direction_from_deg=direction,
        speed_kt=speed_kt,
        speed_mph=round(speed_kt * _KT_TO_MPH),
        toward_compass=compass_16((direction + 180) % 360),
    )


@dataclass(frozen=True)
class Alert:
    """A typed NWS alert."""

    id: str
    event: str
    message_type: str | None
    status: str | None
    severity: str | None
    urgency: str | None
    certainty: str | None
    headline: str | None
    nws_headline: str | None
    description: str | None
    instruction: str | None
    office: str | None
    sender_name: str | None
    sent: datetime | None
    effective: datetime | None
    onset: datetime | None
    expires: datetime | None
    ends: datetime | None
    ugc: tuple[str, ...]
    references: tuple[str, ...]
    vtec: tuple[Vtec, ...]
    geometry: Mapping[str, Any] | None
    motion: StormMotion | None
    max_wind_gust_mph: int | None
    max_hail_in: float | None
    tornado_detection: str | None
    tornado_damage_threat: str | None
    thunderstorm_damage_threat: str | None
    flash_flood_damage_threat: str | None
    flash_flood_detection: str | None
    wind_threat: str | None
    hail_threat: str | None
    level: str

    @property
    def end_time(self) -> datetime | None:
        """Return ends, else the first non-zero end of a VTEC that has not ended, else
        expires.

        An upgrade product carries the ended event's VTEC (UPG) beside the new one; the
        ended event's end time must not cut the new event short.
        """
        if self.ends is not None:
            return self.ends
        for vtec in self.vtec:
            if vtec.action not in ENDED_ACTIONS and vtec.end is not None:
                return vtec.end
        return self.expires

    @property
    def is_emergency(self) -> bool:
        """Return True for a CATASTROPHIC tornado or flash-flood damage threat."""
        return "CATASTROPHIC" in (
            (self.tornado_damage_threat or "").upper(),
            (self.flash_flood_damage_threat or "").upper(),
        )


def _str(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _param(params: Mapping[str, Any], name: str) -> str | None:
    value = params.get(name)
    if isinstance(value, list):
        return _str(value[0]) if value else None
    return _str(value)


def _level(vtec: tuple[Vtec, ...], event: str) -> str:
    """The level from the first VTEC that has not ended, else from the event name."""
    for v in vtec:
        if v.action in ENDED_ACTIONS:
            continue
        if v.significance in _LEVEL_BY_SIGNIFICANCE:
            return _LEVEL_BY_SIGNIFICANCE[v.significance]
    words = event.strip().split()
    return _LEVEL_BY_SUFFIX.get(words[-1].lower(), "other") if words else "other"


def parse_feature(feature: Mapping[str, Any]) -> Alert | None:
    """Parse a GeoJSON feature into an Alert, or None if id/event are missing."""
    if not isinstance(feature, Mapping):
        return None
    props = feature.get("properties")
    if not isinstance(props, Mapping):
        return None
    alert_id = _str(props.get("id"))
    event = _str(props.get("event"))
    if alert_id is None or event is None:
        return None
    params = props.get("parameters")
    if not isinstance(params, Mapping):
        params = {}

    vtec_list: list[Vtec] = []
    raw_vtec = params.get("VTEC")
    for text in raw_vtec if isinstance(raw_vtec, list) else []:
        parsed = parse_vtec(text)
        if parsed is not None:
            vtec_list.append(parsed)
    vtec = tuple(vtec_list)

    geocode = props.get("geocode")
    raw_ugc = geocode.get("UGC") if isinstance(geocode, Mapping) else None
    ugc = tuple(u for u in raw_ugc if isinstance(u, str)) if isinstance(raw_ugc, list) else ()

    raw_refs = props.get("references")
    refs: list[str] = []
    for ref in raw_refs if isinstance(raw_refs, list) else []:
        ident = _str(ref.get("identifier")) if isinstance(ref, Mapping) else None
        if ident:
            refs.append(ident)

    motion_text = _param(params, "eventMotionDescription")
    gust_text = _param(params, "maxWindGust")
    gust = _MPH_RE.search(gust_text) if gust_text else None
    hail_text = _param(params, "maxHailSize")
    hail: float | None = None
    if hail_text:
        try:
            hail = float(hail_text)
        except ValueError:
            hail = None

    sender_name = _str(props.get("senderName"))
    geometry = feature.get("geometry")

    return Alert(
        id=alert_id,
        event=event,
        message_type=_str(props.get("messageType")),
        status=_str(props.get("status")),
        severity=_str(props.get("severity")),
        urgency=_str(props.get("urgency")),
        certainty=_str(props.get("certainty")),
        headline=_str(props.get("headline")),
        nws_headline=_param(params, "NWSheadline"),
        description=_str(props.get("description")),
        instruction=_str(props.get("instruction")),
        office=vtec[0].office if vtec else sender_name,
        sender_name=sender_name,
        sent=parse_time(props.get("sent")),
        effective=parse_time(props.get("effective")),
        onset=parse_time(props.get("onset")),
        expires=parse_time(props.get("expires")),
        ends=parse_time(props.get("ends")),
        ugc=ugc,
        references=tuple(refs),
        vtec=vtec,
        geometry=geometry if isinstance(geometry, Mapping) else None,
        motion=parse_motion(motion_text) if motion_text else None,
        max_wind_gust_mph=int(gust.group(1)) if gust else None,
        max_hail_in=hail,
        tornado_detection=_param(params, "tornadoDetection"),
        tornado_damage_threat=_param(params, "tornadoDamageThreat"),
        thunderstorm_damage_threat=_param(params, "thunderstormDamageThreat"),
        flash_flood_damage_threat=_param(params, "flashFloodDamageThreat"),
        flash_flood_detection=_param(params, "flashFloodDetection"),
        wind_threat=_param(params, "windThreat"),
        hail_threat=_param(params, "hailThreat"),
        level=_level(vtec, event),
    )
