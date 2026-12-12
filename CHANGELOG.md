# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `docs/dashboard-banner.md`: a banner template and an active-alerts list template for markdown
  cards, with a stale-feed fallback to county-based helpers. A test renders both with Home
  Assistant's template engine and checks the banner's filter against the integration's tiers.

## [0.1.2] - 2026-12-11

### Fixed

- **Zone-based alerts that also list zones in another state were stuck at `regional`,
  precision `unknown`.** The zone cache held only the zones in the configured state's listing,
  so an alert from an office near a state line (for example a Tulsa Wind Advisory listing
  Arkansas zones) could never resolve every zone. Any UGC an active alert lists that is not
  cached is now fetched on demand right after the assessment that found it (at most 20 per
  cycle, malformed codes never requested, failures retried after 6 hours only while an alert
  still lists them), stored, and refreshed with the rest every 30 days.
- Diagnostics `missing_ugcs_seen` now lists only codes that are still unresolved. It used to keep
  every code ever looked up without geometry, including those looked up while the first fill was
  still running.

## [0.1.1] - 2026-12-11

First public release.

### Added

- A prominent safety disclaimer: this is not a life-safety device and must never be the only
  warning method. It appears at the top of the README and in the setup dialog.
- Installation through HACS (custom repository), now that the repository is public, and a HACS
  validation job in CI.

### Changed

- **No location defaults.** Area and home UGC codes start blank and are required, so a new
  install never inherits an example location. The README explains how to look the codes up
  from statewide NWS lists.
- The real-alert test fixture is now a Tornado Warning and Severe Thunderstorm Warning pair from
  NWS Pittsburgh (2026-12-07), and test zone codes use the placeholder area `XX`.

### Removed

- `tools/deploy.sh` and the deploy-key instructions. They existed only because the repository
  was private; HACS installs, updates and reinstalls earlier versions instead.

## [0.1.0] - 2026-12-05

### Added

- Local classification of official NWS alerts by their relation to the Home Assistant home
  point: `at_home`, `immediate`, `nearby`, `regional` or `distant`, with a `precision` of
  `polygon`, `zone` or `unknown`. No home coordinates are ever sent anywhere.
- Geometry core: azimuthal-equidistant projection centred on home (sphere, R = 3958.7613 mi),
  even-odd ray casting with interior rings (holes), nearest-edge distance, initial bearing and
  a 16-point compass label. A 10 m boundary tolerance counts as inside. Measured against
  WGS84 geodesics (50 cases): max relative distance error 0.36%, max absolute error 0.10 mi
  within 30 mi, max bearing error 0.15 degrees.
- Official county and forecast-zone geometry cache for alerts that carry no polygon
  (mainly watches), stored locally, refreshed every 30 days.
- Alert lifecycle handling: `status` Actual only, supersession by `references`, Cancel
  messages, VTEC (same event number, newest `sent` wins), VTEC CAN/EXP/UPG, and expiry by
  `ends`, then the first non-zero end of a VTEC that has not ended (not CAN/EXP/UPG), then
  `expires`. The level also comes from the first VTEC that has not ended, so an upgrade product
  (UPG watch plus NEW warning) is a warning with the warning's end time.
- Ranking in tiers (warnings at home first, then immediate/nearby warnings together), with
  tornado ahead of thunderstorm ahead of flash flood within a tier, emergencies first, then
  distance and end time. Watches and other non-warnings at home are tier 3 and can be the
  highest-priority alert; advisories and statements are tier 5 even at home, so a Wind Advisory
  at home is counted and listed but never becomes the highest-priority alert.
- Distance semantics: 0 only when geometry (the alert's polygon or its zone geometry) confirms
  home is inside. An alert at home only by the home-UGC rule has a null distance, bearing and
  compass everywhere (sensors and every `distance_mi` attribute), and the nearest-distance
  sensor uses the nearest alert that has a distance.
- Per tracked event type: `binary_sensor.<type>_at_home`, `binary_sensor.<type>_nearby`,
  `sensor.nearest_<type>_distance` and `sensor.nearest_<type>_bearing`. Default types are
  Tornado Warning, Severe Thunderstorm Warning and Flash Flood Warning.
- Aggregate sensors: property, nearby and regional alert counts, and the highest-priority
  property alert with an unrecorded `alerts` attribute.
- Feed health: `binary_sensor.geo_weather_alert_feed_stale` and
  `sensor.geo_weather_alert_last_success`. A dead feed reads `unavailable`, never "all
  clear"; stale affirmative values are kept with `stale: true` and `data_as_of`.
- One statewide request per cycle (default 60 s, minimum 60 s), conditional-request headers,
  exponential backoff (with a 5 s tolerance for timer jitter) honouring a capped
  `Retry-After`. A bad 200 body (not JSON, no `features` list, or a non-empty `features` list
  with nothing parseable) counts as a fetch failure, never as zero alerts.
- Per-alert isolation: an error while assessing one alert makes only that alert unknown
  geometry (at home if a home UGC matches, else regional), logged once per alert.
- Config flow (area, home UGC codes, contact), a reconfigure step to change the home UGC codes
  and the contact (the area is fixed), and an options flow (polling interval 60 to 3600 s, three
  distance thresholds, stale minutes of at least two polling intervals, tracked alert types).
  The contact must be one line of printable latin-1 characters, at most 200.
- Diagnostics that redact the contact and every per-alert distance, bearing and compass, and
  report the zone cache's size (`zone_count`, `zone_vertex_count`; the latter also on the
  feed-stale sensor). Each recompute logs its duration at debug level.
- Removing the config entry deletes its stored zone cache.
- Recorder footprint control: the `alerts` list, text and storm motion are excluded from
  the recorder; geometry is never stored in attributes.
- `docs/MIGRATION.md`, a generic plan for moving from a county-based alert helper.
- `tools/deploy.sh`: installs a tagged release from a clone kept outside the config directory
  (git, or a pinned `alpine/git` Docker image when git is missing), staged outside
  `custom_components/` and renamed into place. The previous copy is kept as
  `<ha_config_dir>/.nws_geo_alerts.prev` (outside `custom_components/`, which Home Assistant
  scans), `--rollback` swaps it back, redeploying the live tag does nothing, and an interrupted
  run is repaired by the next one. It never restarts Home Assistant.
- CI: an import-smoke job imports every module under Home Assistant 2026.12.0.

### Known limitations

- No storm path or arrival-time prediction.
- Watches use whole-zone geometry.
- Zone-based alerts listing UGC codes outside the configured area, and every polygon-less alert
  before the zone cache's first fill, read `regional`/`unknown` unless a home UGC matches.
- A restart or reload during a feed outage shows `unknown`, then `unavailable`, even for
  warnings that were on.
- Fire-weather zones are resolved with the forecast-zone geometry of the same code.
- A single config entry is supported; a second would get `_2` entity IDs.
- `sensor.geo_weather_alert_last_success` changes every poll; exclude it from the recorder if
  its history is not needed.
- The test harness for Home Assistant 2026.12 is not yet available; the automated tests run
  against 2026.10.4.
