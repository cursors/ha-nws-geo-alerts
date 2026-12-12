"""Diagnostics redaction tests. Home points are synthetic."""

from datetime import datetime, timedelta
import json

from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nws_geo_alerts.assess import to_attr
from custom_components.nws_geo_alerts.const import (
    CONF_AREA,
    CONF_CONTACT,
    CONF_HOME_UGCS,
    DOMAIN,
)
from custom_components.nws_geo_alerts.diagnostics import async_get_config_entry_diagnostics
from custom_components.nws_geo_alerts.zones import ZoneCache

FEED = "https://api.weather.gov/alerts/active?area=XX"
# Whole seconds: no microseconds in any timestamp, so a leaked distance or bearing string
# cannot be confused with digits of a timestamp.
T0 = datetime(2026, 12, 5, 20, 0, tzinfo=dt_util.UTC)


def _box(lat, lon, half=0.05):
    return {
        "type": "Polygon",
        "coordinates": [
            [[lon - half, lat - half], [lon + half, lat - half], [lon + half, lat + half],
             [lon - half, lat + half], [lon - half, lat - half]]
        ],
    }


async def test_diagnostics_redacts_location(hass, aioclient_mock, freezer, monkeypatch):
    freezer.move_to(T0)

    async def _no_zone_refresh(self, now):
        return None

    monkeypatch.setattr(ZoneCache, "async_refresh_if_needed", _no_zone_refresh)
    hass.config.latitude = 12.3456
    hass.config.longitude = 65.4321
    end = T0 + timedelta(days=1)
    feature = {
        "type": "Feature",
        # Outside home, so the real assessment has a non-zero distance and a bearing.
        "geometry": _box(11.3, 66.5),
        "properties": {
            "id": "a1",
            "event": "Tornado Warning",
            "status": "Actual",
            "messageType": "Alert",
            "sent": T0.isoformat(),
            "ends": end.isoformat(),
            "expires": end.isoformat(),
            "geocode": {"UGC": []},
            "parameters": {},
        },
    }
    aioclient_mock.get(FEED, json={"features": [feature]})
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="XX",
        data={CONF_AREA: "XX", CONF_HOME_UGCS: ["XXC001"], CONF_CONTACT: "secret@example.com"},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    diag = await async_get_config_entry_diagnostics(hass, entry)
    text = json.dumps(diag)

    # The real assessment's location values must not leak in any form.
    real = entry.runtime_data.data.assessments[0]
    assert real.distance_mi is not None and real.distance_mi > 1
    assert real.bearing_deg is not None and real.compass is not None
    assert str(round(real.distance_mi, 1)) not in text
    assert str(int(round(real.bearing_deg)) % 360) not in text
    assert real.compass not in text
    assert "12.3456" not in text
    assert "65.4321" not in text
    assert "secret@example.com" not in text
    assert diag["config"][CONF_CONTACT] == "**REDACTED**"
    assert len(diag["assessments"]) == 1
    a = diag["assessments"][0]
    assert set(a) == set(to_attr(real, include_text=False))
    for field in ("distance_mi", "bearing_deg", "compass"):
        assert a[field] == "**REDACTED**"
    assert a["id"] == "a1"
    assert set(diag["coordinator"]) == {
        "last_success", "consecutive_failures", "last_error", "next_fetch_after"
    }
    assert set(diag["zone_cache"]) == {
        "zone_count", "zone_vertex_count", "fetched_at", "missing_ugcs_seen"
    }
