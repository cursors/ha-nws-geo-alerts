import json
from pathlib import Path

from custom_components.nws_geo_alerts.const import VERSION, build_user_agent, event_slug


def test_event_slug():
    assert event_slug("Severe Thunderstorm Warning") == "severe_thunderstorm_warning"


def test_build_user_agent():
    assert build_user_agent("me@example.com") == f"ha-nws-geo-alerts/{VERSION} (me@example.com)"


def test_entity_keys():
    from custom_components.nws_geo_alerts.const import entity_keys

    keys = entity_keys(["Tornado Warning", "Flash Flood Watch"])
    assert keys[:4] == [
        "tornado_warning_at_home",
        "tornado_warning_nearby",
        "nearest_tornado_warning_distance",
        "nearest_tornado_warning_bearing",
    ]
    assert keys[4] == "flash_flood_watch_at_home"
    assert keys[8:] == [
        "property_weather_alert_count",
        "nearby_weather_alert_count",
        "regional_weather_alert_count",
        "highest_priority_property_alert",
        "geo_weather_alert_feed_stale",
        "geo_weather_alert_last_success",
    ]
    assert len(set(keys)) == len(keys)


def test_manifest_version_matches_const():
    manifest = Path(__file__).parents[2] / "custom_components" / "nws_geo_alerts" / "manifest.json"
    assert json.loads(manifest.read_text(encoding="utf-8"))["version"] == VERSION
