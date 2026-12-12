"""Statewide alert polling with backoff and staleness.

One request per cycle: ``GET /alerts/active?area=<area>``. The request never carries the
home location; home is read from ``hass.config`` at every recompute.

Cardinal rule: a failed request is never an all-clear. The last good alert list is kept
(expiry-filtered at every cycle) and staleness is reported so entities can go
unavailable instead of reading "off".
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
import logging
import time
from typing import Any

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .alerts import Alert, parse_feature
from .assess import Assessment, Thresholds, assess, rank, unassessable
from .const import (
    API_BASE,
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
    DEFAULT_IMMEDIATE_MI,
    DEFAULT_NEARBY_MI,
    DEFAULT_REGIONAL_MI,
    DEFAULT_SCAN_SECONDS,
    DEFAULT_STALE_MINUTES,
    DOMAIN,
    MIN_SCAN_SECONDS,
    build_user_agent,
)
from .lifecycle import active_alerts
from .zones import ZoneCache

_LOGGER = logging.getLogger(__name__)

type NwsGeoConfigEntry = ConfigEntry[GeoAlertsCoordinator]

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=20)
BACKOFF_BASE_SECONDS = 60
BACKOFF_CAP_SECONDS = 900
# A Retry-After beyond this is clamped: a misbehaving proxy must not silence alerts for days.
RETRY_AFTER_MAX_SECONDS = 3600
# A poll this close to the end of the backoff fetches anyway, so timer jitter does not
# push the next fetch a whole interval later.
BACKOFF_TOLERANCE = timedelta(seconds=5)


@dataclass
class GeoAlertsData:
    """One cycle's result. ``assessments`` are ranked and lifecycle-filtered at ``now``."""

    assessments: list[Assessment]
    last_success: datetime | None
    data_as_of: datetime | None
    last_error: str | None
    consecutive_failures: int
    next_fetch_after: datetime | None

    def is_stale(
        self, now: datetime, stale_after: timedelta, started_at: datetime
    ) -> bool | None:
        """Return None during the startup grace with no success yet, else staleness."""
        if self.last_success is None:
            if now - started_at <= stale_after:
                return None
            return True
        return now - self.last_success > stale_after


class FetchError(Exception):
    """A failed feed request. ``retry_after`` is in seconds, when the server sent one."""

    def __init__(self, reason: str, retry_after: float | None = None) -> None:
        super().__init__(reason)
        self.retry_after = retry_after


def parse_retry_after(value: str | None, now: datetime) -> float | None:
    """Parse Retry-After (delta-seconds or HTTP-date); None if absent, bad or negative."""
    if not value:
        return None
    value = value.strip()
    try:
        seconds = float(int(value))
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError, IndexError):
            return None
        if when is None or when.tzinfo is None:
            return None
        seconds = (when - now).total_seconds()
    if seconds < 0:
        return None
    return min(seconds, RETRY_AFTER_MAX_SECONDS)


def backoff_seconds(failures: int, retry_after: float | None) -> float:
    """Return the wait after the ``failures``-th consecutive failure."""
    exponent = min(max(failures - 1, 0), 10)
    wait = float(min(BACKOFF_BASE_SECONDS * 2**exponent, BACKOFF_CAP_SECONDS))
    if retry_after is not None:
        wait = max(wait, retry_after)
    return wait


def _float_option(options: Mapping[str, Any], key: str, default: float) -> float:
    try:
        return float(options.get(key, default))
    except (TypeError, ValueError):
        return default


class GeoAlertsCoordinator(DataUpdateCoordinator[GeoAlertsData]):
    """Polls the statewide feed and assesses each active alert against home."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, zone_cache: ZoneCache) -> None:
        options = entry.options
        try:
            scan = int(options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_SECONDS))
        except (TypeError, ValueError):
            scan = DEFAULT_SCAN_SECONDS
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=max(scan, MIN_SCAN_SECONDS)),
        )
        self._entry = entry
        self._zone_cache = zone_cache
        self._area: str = entry.data[CONF_AREA]
        self._home_ugcs = frozenset(entry.data[CONF_HOME_UGCS])
        self._headers = {
            "User-Agent": build_user_agent(entry.data[CONF_CONTACT]),
            "Accept": "application/geo+json",
        }
        self.started_at: datetime = dt_util.utcnow()

        # Fetch state. The last good alert list survives every failure.
        self._alerts: list[Alert] | None = None
        self._etag: str | None = None
        self._last_modified: str | None = None
        self._last_success: datetime | None = None
        self._last_error: str | None = None
        self._failures = 0
        self._next_fetch_after: datetime | None = None
        self._compute_failed = False
        self._parse_drop_warned = False
        self._assess_failed_ids: set[str] = set()
        self._zone_task: asyncio.Task[None] | None = None

    @property
    def zone_cache(self) -> ZoneCache:
        return self._zone_cache

    @property
    def stale_after(self) -> timedelta:
        minutes = _float_option(self._entry.options, CONF_STALE_MINUTES, DEFAULT_STALE_MINUTES)
        return timedelta(minutes=minutes)

    @property
    def event_types(self) -> tuple[str, ...]:
        value = self._entry.options.get(CONF_EVENT_TYPES)
        if not isinstance(value, (list, tuple)) or not value:
            return DEFAULT_EVENT_TYPES
        return tuple(str(v) for v in value)

    def _thresholds(self) -> Thresholds:
        opts = self._entry.options
        return Thresholds(
            immediate_mi=_float_option(opts, CONF_IMMEDIATE_MI, DEFAULT_IMMEDIATE_MI),
            nearby_mi=_float_option(opts, CONF_NEARBY_MI, DEFAULT_NEARBY_MI),
            regional_mi=_float_option(opts, CONF_REGIONAL_MI, DEFAULT_REGIONAL_MI),
        )

    async def _async_update_data(self) -> GeoAlertsData:
        """Fetch (unless backing off) and recompute. Never raises."""
        now = dt_util.utcnow()
        try:
            if (
                self._next_fetch_after is None
                or now >= self._next_fetch_after - BACKOFF_TOLERANCE
            ):
                await self._poll(now)
        except Exception as err:  # noqa: BLE001 - never raise from an update
            _LOGGER.exception("Unexpected error while polling NWS alerts")
            self._last_error = f"unexpected error: {err!r}"
        data = self._compute(now)
        # After the assessment, so UGCs it found uncached are fetched before the next tick.
        self._start_zone_refresh(now)
        return data

    async def _poll(self, now: datetime) -> None:
        try:
            alerts = await self._fetch()
        except FetchError as err:
            self._record_failure(now, str(err), err.retry_after)
        except Exception as err:  # noqa: BLE001 - any fetch problem is a failure
            self._record_failure(now, f"unexpected error: {err!r}", None)
        else:
            self._record_success(now, alerts)

    def _start_zone_refresh(self, now: datetime) -> None:
        if self._zone_task is not None and not self._zone_task.done():
            return
        try:
            self._zone_task = self._entry.async_create_background_task(
                self.hass,
                self._zone_cache.async_refresh_if_needed(now),
                name=f"{DOMAIN} zone refresh",
            )
        except Exception:  # noqa: BLE001 - zone refresh must never break polling
            _LOGGER.exception("Could not start the zone cache refresh")

    async def _fetch(self) -> list[Alert]:
        """Return the parsed alert list; the previous list on 304. Raises FetchError."""
        headers = dict(self._headers)
        if self._etag:
            headers["If-None-Match"] = self._etag
        if self._last_modified:
            headers["If-Modified-Since"] = self._last_modified
        session = async_get_clientsession(self.hass)
        try:
            async with session.get(
                f"{API_BASE}/alerts/active",
                params={"area": self._area},
                headers=headers,
                timeout=REQUEST_TIMEOUT,
            ) as resp:
                if resp.status == 304:
                    if self._alerts is None:
                        raise FetchError("HTTP 304 without a cached body")
                    return self._alerts
                if resp.status != 200:
                    retry_after = parse_retry_after(
                        resp.headers.get("Retry-After"), dt_util.utcnow()
                    )
                    raise FetchError(f"HTTP {resp.status}", retry_after)
                try:
                    body = await resp.json(content_type=None)
                except ValueError as err:
                    raise FetchError(f"invalid JSON: {err}") from err
                etag = resp.headers.get("ETag")
                last_modified = resp.headers.get("Last-Modified")
        except TimeoutError as err:
            raise FetchError("timeout") from err
        except aiohttp.ClientError as err:
            raise FetchError(f"network error: {err!r}") from err

        if not isinstance(body, dict) or not isinstance(body.get("features"), list):
            raise FetchError("malformed body: no list-valued 'features'")
        features = body["features"]
        alerts = [a for a in (parse_feature(f) for f in features) if a is not None]
        if features and not alerts:
            # Garbled content is not an all-clear.
            raise FetchError("no parseable features")
        dropped = len(features) - len(alerts)
        if dropped and not self._parse_drop_warned:
            _LOGGER.warning(
                "%d of %d NWS alert features could not be parsed and were skipped",
                dropped,
                len(features),
            )
        self._parse_drop_warned = bool(dropped)
        self._etag = etag or None
        self._last_modified = last_modified or None
        return alerts

    def _record_success(self, now: datetime, alerts: list[Alert]) -> None:
        if self._failures:
            _LOGGER.info(
                "NWS alert feed recovered after %d failed request(s)", self._failures
            )
        self._alerts = alerts
        self._last_success = now
        self._last_error = None
        self._failures = 0
        self._next_fetch_after = None

    def _record_failure(self, now: datetime, reason: str, retry_after: float | None) -> None:
        self._failures += 1
        if self._failures == 1:
            _LOGGER.warning(
                "NWS alert feed request failed (%s); keeping the last-known alerts", reason
            )
        self._last_error = reason
        self._next_fetch_after = now + timedelta(
            seconds=backoff_seconds(self._failures, retry_after)
        )

    def _compute(self, now: datetime) -> GeoAlertsData:
        """Assess the last good alerts at ``now``. Falls back to the previous data."""
        started = time.perf_counter()
        try:
            assessments = self._assess(now)
        except Exception as err:  # noqa: BLE001 - never an empty all-clear
            if not self._compute_failed:
                _LOGGER.exception("Assessing NWS alerts failed; keeping the previous data")
            self._compute_failed = True
            return self._fallback(now, f"assessment failed: {err!r}")
        if self._compute_failed:
            _LOGGER.info("Assessing NWS alerts works again")
            self._compute_failed = False
        _LOGGER.debug(
            "Assessed %d alert(s) in %.1f ms",
            len(assessments),
            (time.perf_counter() - started) * 1000,
        )
        return GeoAlertsData(
            assessments=assessments,
            last_success=self._last_success,
            data_as_of=self._last_success,
            last_error=self._last_error,
            consecutive_failures=self._failures,
            next_fetch_after=self._next_fetch_after,
        )

    def _assess(self, now: datetime) -> list[Assessment]:
        if self._alerts is None:
            return []
        lat = self.hass.config.latitude
        lon = self.hass.config.longitude
        thresholds = self._thresholds()
        zone_lookup = self._zone_cache.lookup
        zone_name = self._zone_cache.name
        assessments: list[Assessment] = []
        for alert in active_alerts(self._alerts, now):
            try:
                result = assess(
                    alert, lat, lon, self._home_ugcs, thresholds, zone_lookup, zone_name
                )
            except Exception:  # noqa: BLE001 - one bad alert must not hide the others
                if alert.id not in self._assess_failed_ids:
                    _LOGGER.exception(
                        "Assessing NWS alert %s failed; its location is treated as unknown",
                        alert.id,
                    )
                    self._assess_failed_ids.add(alert.id)
                result = unassessable(alert, self._home_ugcs, zone_name)
            else:
                self._assess_failed_ids.discard(alert.id)
            assessments.append(result)
        # Forget failures of alerts that are gone, so a reissue logs again.
        self._assess_failed_ids.intersection_update(a.alert.id for a in assessments)
        return rank(assessments)

    def _fallback(self, now: datetime, error: str) -> GeoAlertsData:
        """Previous data, expiry-filtered, with the error recorded.

        Its last_success is the previous one, so a persistent assessment failure turns
        stale rather than reporting old results as current.
        """
        previous = self.data
        if previous is None:
            return GeoAlertsData(
                assessments=[],
                last_success=None,
                data_as_of=None,
                last_error=error,
                consecutive_failures=self._failures,
                next_fetch_after=self._next_fetch_after,
            )
        kept = [
            a
            for a in previous.assessments
            if a.alert.end_time is None or a.alert.end_time > now
        ]
        return replace(
            previous,
            assessments=kept,
            last_error=error,
            consecutive_failures=self._failures,
            next_fetch_after=self._next_fetch_after,
        )
