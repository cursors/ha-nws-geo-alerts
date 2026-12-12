# Migrating from a county-based alert helper

This is a generic plan for moving from a setup that reads NWS alerts per county (for example the
`nws_alerts` integration plus template helpers) to NWS Geo Alerts. The aim is to change nothing
that works until the new entities have proven themselves.

NWS Geo Alerts is supplementary situational awareness. Keep your official alert channels.

## Entity mapping

Names on the old side depend on your own helpers; these are typical.

| Old (county-based) | New | Notes |
| --- | --- | --- |
| `binary_sensor.tornado_warning` | `binary_sensor.tornado_warning_at_home` | Home inside the polygon, or covered by the county when no polygon exists. |
| (no equivalent) | `binary_sensor.tornado_warning_nearby` | At home, immediate or nearby (default 10 mi). Use for "heads up" notices. |
| `binary_sensor.severe_thunderstorm_warning` | `binary_sensor.severe_thunderstorm_warning_at_home` / `_nearby` | |
| `binary_sensor.flash_flood_warning` | `binary_sensor.flash_flood_warning_at_home` / `_nearby` | |
| (no equivalent) | `sensor.nearest_tornado_warning_distance`, `sensor.nearest_tornado_warning_bearing` | Distance in miles (km on a metric install). |
| county alert count | `sensor.property_weather_alert_count` | At home only. |
| (no equivalent) | `sensor.nearby_weather_alert_count`, `sensor.regional_weather_alert_count` | |
| banner or "active alerts" template | `sensor.highest_priority_property_alert` and its `alerts` attribute | |
| (no equivalent) | `binary_sensor.geo_weather_alert_feed_stale`, `sensor.geo_weather_alert_last_success` | Alert on a stale feed. |

Behaviour differences to expect:

- A county-based helper turns on for any warning touching the county. The new `_at_home` sensor
  turns on only when the polygon covers home, so it will sometimes stay off while the old one is
  on. That is the point, but compare before trusting it.
- `_nearby` includes at-home.
- A dead feed reads `unavailable`, not `off`. Triggers that use `to: "on"` are unaffected;
  conditions that treat "not on" as "safe" should be reviewed.

## Order of work

1. **Install** NWS Geo Alerts alongside the old integration (see the README). Do not touch the old
   entities, helpers or automations. Configure your area, your home UGC codes and a contact.
2. **Wait for the zone cache** (about 160 background requests) and check
   `binary_sensor.geo_weather_alert_feed_stale` is off and `zone_count` in its attributes is
   nonzero.
3. **Burn in for one week, side by side.** Do not repoint anything yet. Watch for these:
   - Each time the old helper turns on, compare with the new `_at_home` and `_nearby` sensors.
     Expect `_nearby` to turn on at times when the old one does not.
   - Compare the logbook or history for the old and new sensors, and the Home Assistant log for
     warnings from `custom_components.nws_geo_alerts`.
   - Any case where the old helper was on and the new `_at_home` was off should be explained by
     the alert's polygon and distance. If it cannot be, do not proceed.
   - Check `precision` on the alerts that matter. `unknown` means no geometry was available.
4. **Repoint notification triggers** one at a time. Change the trigger entity from
   `binary_sensor.tornado_warning` to `binary_sensor.tornado_warning_at_home`, and, if wanted, add
   a separate lower-urgency automation on `binary_sensor.tornado_warning_nearby`. Test with the
   normal preview or test methods; do not inject fake alerts into production.
5. **Keep the county-based fallback until you are confident.** Leave the old automation in place
   but disabled, or keep a second automation on the old entity with a distinct, quieter
   notification. A short overlap of duplicate notifications is preferable to a missed one.
6. **Retire the old integration last**, after at least one real event (or several weeks) has gone
   through the new entities correctly, and after you have removed every reference to the old
   entities.

## Rollback

At any step:

1. Point the trigger back at the old entity (or re-enable the disabled automation). The old
   integration was never modified, so this takes effect immediately.
2. If the new integration itself is the problem, reinstall the previous release (in HACS:
   Redownload, then pick the version) and restart Home Assistant, or remove the
   integration under Settings, Devices & services. Removing it deletes its entities, and the zone
   cache can be discarded (Home Assistant storage key `nws_geo_alerts.zones_<area>`).
3. If you have already retired the old integration, reinstall it and restore its helpers from your
   configuration backup before removing the new one.
