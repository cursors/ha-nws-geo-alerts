"""Official NWS zone geometry cache.

Zone-based alerts (watches etc.) carry no geometry, only UGC codes. This cache
resolves those codes to the official county and forecast-zone polygons from
api.weather.gov and stores them locally. Requests never include the home location.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
import logging
from typing import Any

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import API_BASE, DOMAIN
from .geo import normalize_geometry

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
ZONE_TYPES = ("county", "forecast")
REFRESH_AFTER = timedelta(days=30)
RETRY_AFTER = timedelta(hours=6)
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)
_PAUSE_SECONDS = 0.5  # courtesy delay between requests; tests set this to 0
COORD_DECIMALS = 5


def _round_coords(value: Any) -> Any:
    if isinstance(value, (list, tuple)):
        return [_round_coords(v) for v in value]
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return round(float(value), COORD_DECIMALS)
    return value


def _store(hass: HomeAssistant, area: str) -> Store:
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.zones_{area}")


async def async_remove_store(hass: HomeAssistant, area: str) -> None:
    """Delete the persisted zone cache of ``area`` (when its config entry is removed)."""
    await _store(hass, area).async_remove()


def _vertex_count(geometry: Any) -> int:
    polygons = normalize_geometry(geometry)
    if polygons is None:
        return 0
    return sum(len(ring) for polygon in polygons for ring in polygon)


class ZoneCache:
    """Local cache of official county and forecast zone geometry."""

    def __init__(self, hass: HomeAssistant, area: str, user_agent: str) -> None:
        self._hass = hass
        self._area = area
        self._headers = {"User-Agent": user_agent, "Accept": "application/geo+json"}
        self._store: Store = _store(hass, area)
        self._zones: dict[str, dict[str, Any]] = {}
        self._fetched_at: datetime | None = None
        self._retry_at: datetime | None = None
        self._lock = asyncio.Lock()
        self._missing_seen: set[str] = set()
        self._vertex_count = 0

    @property
    def fetched_at(self) -> datetime | None:
        return self._fetched_at

    @property
    def zone_count(self) -> int:
        return len(self._zones)

    @property
    def zone_vertex_count(self) -> int:
        """Total vertices across the cached geometries; changes only on load or refresh."""
        return self._vertex_count

    @property
    def missing_seen(self) -> frozenset[str]:
        return frozenset(self._missing_seen)

    def name(self, ugc: str) -> str | None:
        zone = self._zones.get(ugc)
        return zone.get("name") if zone else None

    def lookup(self, ugcs: Iterable[str]) -> tuple[list[Mapping], list[str]]:
        """Return (geometries found, UGCs without cached geometry)."""
        found: list[Mapping] = []
        missing: list[str] = []
        for ugc in ugcs:
            zone = self._zones.get(ugc)
            if zone and zone.get("geometry"):
                found.append(zone["geometry"])
            else:
                missing.append(ugc)
                self._missing_seen.add(ugc)
        return found, missing

    async def async_load(self) -> None:
        """Load the persisted cache. Never raises: any failure means an empty cache."""
        try:
            await self._async_load()
        except asyncio.CancelledError:
            raise
        except Exception as err:  # noqa: BLE001 - a bad store must not block setup
            _LOGGER.warning("Zone cache could not be loaded, starting empty: %s", err)
            self._zones = {}
            self._fetched_at = None
            self._vertex_count = 0

    async def _async_load(self) -> None:
        data = await self._store.async_load()
        if not isinstance(data, dict) or data.get("version") != STORAGE_VERSION:
            return
        if data.get("area") != self._area or not isinstance(data.get("zones"), dict):
            return
        zones: dict[str, dict[str, Any]] = {}
        vertices = 0
        for ugc, zone in data["zones"].items():
            if not isinstance(zone, dict):
                continue
            count = _vertex_count(zone.get("geometry"))
            if not count:
                _LOGGER.warning("Dropping cached zone %s: invalid geometry", ugc)
                continue
            zones[ugc] = zone
            vertices += count
        fetched_at = data.get("fetched_at")
        parsed = dt_util.parse_datetime(fetched_at) if isinstance(fetched_at, str) else None
        if parsed is not None and parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt_util.UTC)
        self._zones = zones
        self._fetched_at = parsed
        self._vertex_count = vertices

    def _due(self, now: datetime) -> bool:
        if self._retry_at is not None and now < self._retry_at:
            return False
        return self._fetched_at is None or now - self._fetched_at >= REFRESH_AFTER

    async def async_refresh_if_needed(self, now: datetime) -> None:
        """Refresh when due. Never raises; a concurrent call returns at once."""
        if self._lock.locked() or not self._due(now):
            return
        async with self._lock:
            try:
                await self._refresh(now)
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - must never raise
                _LOGGER.warning("Zone cache refresh failed: %s", err)
                self._retry_at = now + RETRY_AFTER

    async def _get_json(self, path: str, params: Mapping[str, str] | None = None) -> Any:
        session = async_get_clientsession(self._hass)
        async with session.get(
            f"{API_BASE}{path}",
            params=params,
            headers=self._headers,
            timeout=REQUEST_TIMEOUT,
        ) as resp:
            if resp.status != 200:
                raise ValueError(f"HTTP {resp.status}")
            return await resp.json(content_type=None)

    async def _list_zones(self, zone_type: str) -> dict[str, dict[str, str]]:
        body = await self._get_json("/zones", {"area": self._area, "type": zone_type})
        listed: dict[str, dict[str, str]] = {}
        for feature in body["features"]:
            props = feature["properties"]
            listed[props["id"]] = {
                "name": props.get("name") or props["id"],
                "type": zone_type,
            }
        if not listed:
            raise ValueError(f"empty {zone_type} listing")
        return listed

    async def _fetch_zone(self, ugc: str, info: dict[str, str]) -> dict[str, Any]:
        body = await self._get_json(f"/zones/{info['type']}/{ugc}")
        if not isinstance(body, dict):
            raise ValueError("zone body is not an object")
        geometry = body.get("geometry")
        if not isinstance(geometry, dict) or not normalize_geometry(geometry):
            raise ValueError("invalid geometry")
        return {
            "name": info["name"],
            "type": info["type"],
            "geometry": {
                "type": geometry["type"],
                "coordinates": _round_coords(geometry["coordinates"]),
            },
        }

    async def _refresh(self, now: datetime) -> None:
        listed: dict[str, dict[str, str]] = {}
        try:
            for i, zone_type in enumerate(ZONE_TYPES):
                if i:
                    await asyncio.sleep(_PAUSE_SECONDS)
                listed.update(await self._list_zones(zone_type))
        except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError) as err:
            _LOGGER.warning("Zone list request failed, keeping old cache: %s", err)
            self._retry_at = now + RETRY_AFTER
            return

        new: dict[str, dict[str, Any]] = dict(self._zones)  # never drop unlisted zones
        failed = 0
        for ugc, info in listed.items():
            await asyncio.sleep(_PAUSE_SECONDS)
            try:
                new[ugc] = await self._fetch_zone(ugc, info)
            except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError) as err:
                failed += 1
                _LOGGER.warning("Zone %s fetch failed: %s", ugc, err)

        self._zones = new
        self._vertex_count = sum(_vertex_count(z.get("geometry")) for z in new.values())
        if all(ugc in new for ugc in listed):
            self._fetched_at = now
            self._retry_at = None
        else:
            self._retry_at = now + RETRY_AFTER
        if failed:
            _LOGGER.warning("%d zone(s) failed to refresh", failed)
        await self._store.async_save(
            {
                "version": STORAGE_VERSION,
                "area": self._area,
                "fetched_at": self._fetched_at.isoformat() if self._fetched_at else None,
                "zones": self._zones,
            }
        )
