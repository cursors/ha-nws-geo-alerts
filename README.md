# NWS Geo Alerts

A Home Assistant custom integration (`nws_geo_alerts`) that takes the official National
Weather Service alert feed and works out, locally, how each active alert relates to your home:
whether home is inside the warned polygon, how far away the nearest edge is, and in which
direction.

> [!CAUTION]
> **Not a life-safety device. Use at your own risk.**
>
> Severe weather can kill. This is an unofficial, hobbyist integration. It is not made, reviewed or
> endorsed by the National Weather Service, NOAA or Home Assistant. It can be **late, wrong or
> silent**: the NWS API can lag or fail, your network, power or Home Assistant can go down, a bug or
> a misconfiguration (wrong home location, wrong zone codes) can misclassify an alert, and an alert
> "away from home" can still hit you.
>
> **Never rely on it as your only warning.** Keep a NOAA Weather Radio, Wireless Emergency Alerts on
> your phone, outdoor sirens and local media, and act on official warnings and your own judgement.
> The distance categories (immediate, nearby, regional) are situational awareness, **not safety
> boundaries**. The software is provided as is, without warranty of any kind (see [LICENSE](LICENSE));
> by installing it you accept full responsibility for how you use it.

## What it does

The NWS feed tells you that a Tornado Warning exists somewhere in a state. This integration
compares each active alert with Home Assistant's home location and produces:

- per-event binary sensors for "covers home" and "at home or within the nearby distance";
- the distance and compass bearing from home to the nearest warning polygon edge;
- counts of alerts at home, nearby and regional, and a single highest-priority alert for banners;
- feed-health entities, so a dead feed is never mistaken for "no warnings".

All geometry work happens inside Home Assistant. The feed request is statewide and never contains
your coordinates.

## Installation

Home Assistant 2026.12.0 or newer is required. The integration has no runtime dependencies
(`requirements: []`).

### Through HACS (Marketplace)

1. In HACS, open the three-dot menu, choose **Custom repositories**, and add
   `https://github.com/cursors/ha-nws-geo-alerts` with type **Integration**.
2. Search for **NWS Geo Alerts**, download it, and restart Home Assistant.
3. Add it under Settings, Devices & services, Add integration, "NWS Geo Alerts".

HACS offers new releases as updates and can reinstall an earlier version.

### Manually

Copy `custom_components/nws_geo_alerts` from a [release](https://github.com/cursors/ha-nws-geo-alerts/releases)
into your Home Assistant `custom_components/` directory and restart Home Assistant.

## Configuration

Add the integration from Settings, Devices & services, Add integration, "NWS Geo Alerts". One
entry is created per NWS area. A single entry is supported: entity IDs are fixed names, so a second
entry's entities would get `_2` suffixes (`binary_sensor.tornado_warning_at_home_2`, and so on).

| Field | Meaning |
| --- | --- |
| Area | Your two-letter state code, polled as `/alerts/active?area=XX`. |
| Home UGC codes | Comma-separated county (`C`) and forecast-zone (`Z`) codes covering your home, such as `XXC123,XXZ045`. These are the official NWS home-area membership. |
| Contact | Email or URL placed in the `User-Agent`, as NWS asks API clients to do. One line of printable characters (latin-1), at most 200. |

There are no defaults: all three are required. To find your codes, open
`https://api.weather.gov/zones?area=XX&type=county` and `...&type=forecast` (with your state code)
in a browser and find your county and forecast zone by name; each entry's `id` is its code. These
are statewide lists, so looking them up does not reveal your location either.

Check the result after setup: if the home codes are wrong, alerts without a polygon (mainly
watches) will be misclassified. Home Assistant's own home location (Settings, System, General)
must also be right, because all distances are measured from it.

To change the home UGC codes or the contact later, use Settings, Devices & services, NWS Geo
Alerts, the three-dot menu, Reconfigure. The integration reloads once with the new values. The area
cannot be changed: to use a different area, remove the entry and add it again.

### Options

Settings, Devices & services, NWS Geo Alerts, Configure:

| Option | Default | Notes |
| --- | --- | --- |
| Polling interval | 60 s | Minimum 60 s, maximum 3600 s. |
| Immediate distance | 5 mi | Must satisfy 0 < immediate < nearby < regional. |
| Nearby distance | 10 mi | |
| Regional distance | 20 mi | |
| Stale after | 5 min | Minimum 2 min, and at least two polling intervals. No successful fetch for this long marks the feed stale. |
| Tracked alert types | Tornado Warning, Severe Thunderstorm Warning, Flash Flood Warning | At least one. The catalog also offers Flood Warning, Extreme Wind Warning, Snow Squall Warning, Dust Storm Warning, Tornado Watch, Severe Thunderstorm Watch, Flash Flood Watch and Flood Watch. |

Thresholds are entered in miles and compared inclusively (`<=`). Changing an option reloads the
integration. Entities for event types you stop tracking are removed. On a metric Home Assistant
install, distance sensors display in kilometres (the unit conversion is Home Assistant's; the
thresholds you enter remain in miles).

## Entities

For each tracked event type, `<slug>` is the event name in lowercase with spaces as underscores
(`tornado_warning`, `severe_thunderstorm_warning`, `flash_flood_warning`). Entity IDs are plain,
and friendly names are prefixed with the device name "NWS".

| Entity | Friendly name (example) | Meaning |
| --- | --- | --- |
| `binary_sensor.<slug>_at_home` | NWS Tornado Warning at home | On while an alert of this type covers home. |
| `binary_sensor.<slug>_nearby` | NWS Tornado Warning nearby | On while an alert of this type is at home, immediate or nearby. This includes at-home. |
| `sensor.nearest_<slug>_distance` | NWS Nearest Tornado Warning distance | Miles to the nearest non-distant alert of this type. 0 only when geometry (the alert's polygon or its zone geometry) confirms home is inside; unknown for at-home alerts matched only by UGC. |
| `sensor.nearest_<slug>_bearing` | NWS Nearest Tornado Warning bearing | Degrees from home to the nearest alert (0 to 359). |
| `sensor.property_weather_alert_count` | NWS Property weather alert count | Active alerts of any event type (tracked or not), classified at home. |
| `sensor.nearby_weather_alert_count` | NWS Nearby weather alert count | Active alerts classified immediate or nearby. Excludes at-home. |
| `sensor.regional_weather_alert_count` | NWS Regional weather alert count | Active alerts classified regional. |
| `sensor.highest_priority_property_alert` | NWS Highest priority property alert | Event name of the top-ranked alert among tiers 0 to 3 (see Ranking), else `none`. |
| `binary_sensor.geo_weather_alert_feed_stale` | NWS Geo weather alert feed stale | Problem sensor: on when the feed is stale. |
| `sensor.geo_weather_alert_last_success` | NWS Geo weather alert last success | Timestamp of the last good fetch. |

Binary sensors carry no `safety` device class on purpose: its "Safe" label would imply safety.

The tracked event types only decide which per-event entities exist. The counts, the
highest-priority sensor and its `alerts` attribute are computed from every active alert in the
feed, of any event type. For example, a Wind Advisory at home counts as a property alert and is
listed in the `alerts` attribute, but it never becomes the highest-priority alert: advisories and
statements rank in tier 5 even at home. Watches and other non-warnings at home (such as a Tornado
Watch, a Civil Emergency Message or an Evacuation Immediate) rank in tier 3 and can become the
highest-priority alert when no warning is at home or nearby (see Ranking).

### Attributes

- `at_home` binary sensor: `alert_id`, `ends`, `precision`, `count`.
- `nearby` binary sensor: `alert_id`, `distance_mi`, `compass`, `count`.
- Distance and bearing sensors: `alert_id`, `ends`, `classification`, `precision`, `compass`
  (the bearing sensor also has `distance_mi`).
- `highest_priority_property_alert`: `classification`, `precision`, `distance_mi`, `compass`, `ends`,
  `alert_id`, `level`, and `alerts`, a list of every alert except distant ones, with headline,
  description, instruction, severity, times, storm motion, hail and wind details, and
  `is_emergency`. `alerts` is never recorded.
- Feed-stale sensor: `consecutive_failures`, `last_error`, `zone_cache_fetched_at`, `zone_count`,
  `zone_vertex_count` (total vertices in the cached zone geometry; it changes only when the zone
  cache loads or refreshes).
- Every entity: `stale` (boolean), and `data_as_of` only while stale.

### State table

"Fresh" means the last successful fetch is within the stale threshold.

| Situation | Binary sensors, counts, priority sensor | Distance and bearing sensors |
| --- | --- | --- |
| Startup grace (no successful fetch yet, within the stale threshold of starting) | `unknown` | `unknown` |
| Fresh, nothing matching | `off` / `0` / `none` | `unknown` |
| Fresh, something matching | `on` / count / event name | the value |
| Stale, last-known value affirmative (on, count above 0, an event name, a distance) | the last-known value, `stale: true`, `data_as_of` set | the last-known value, `stale: true`, `data_as_of` set |
| Stale, last-known value not affirmative | `unavailable` | `unavailable` |
| No success at all, past the startup grace | `unavailable` | `unavailable` |

Distance 0 (home inside) is affirmative. Bearing is unknown when home is inside, since there is
no direction; that unknown is not affirmative, so while the feed is stale and home is inside the
bearing sensor reads `unavailable` (the distance sensor keeps its 0). `binary_sensor.geo_weather_alert_feed_stale` and
`sensor.geo_weather_alert_last_success` are always available: the first is `unknown` during the
grace, then `on`/`off`; the second is `unknown` until a first success.

The point of this table: "no warning" (`off`, `unknown`) is never confused with "the feed is down"
(`unavailable`), and a warning that was active when the feed died is not hidden. `data_as_of` is
constant while stale, so the recorder is not flooded by a changing timestamp.

## Classification

Each active alert is classified `at_home`, `immediate`, `nearby`, `regional` or `distant`, with a
`precision` that says how that was decided.

| Precision | Meaning |
| --- | --- |
| `polygon` | The alert's own polygon was used. |
| `zone` | The alert has no usable polygon, and the official county/forecast-zone geometry for its UGC codes was used. |
| `unknown` | No usable geometry. |

Fallback chain:

1. **The alert's own polygon, if it has a valid one.** Home inside is `at_home` (distance 0).
   Otherwise the distance to the nearest edge decides: `<= 5 mi` immediate, `<= 10` nearby,
   `<= 20` regional (defaults). Beyond that it is `distant`, except as noted in point 4.
2. **No polygon, and the cached zone geometry for its UGC codes puts home inside:**
   `at_home`, precision `zone`.
3. **No polygon, and one of the alert's UGC codes is one of your home UGC codes:** `at_home`
   (the official home-area membership is authoritative when geometry is missing), with **no
   distance**, because geometry did not confirm home is inside. Precision is `zone` if every UGC
   resolved to cached geometry (home is then outside that geometry), otherwise `unknown`.
4. A polygon that does not contain home overrides county membership. This is the core point of
   the integration: a county-wide match tells you the alert touches your county, but the polygon
   tells you whether it touches you. If the polygon excludes home, the alert is classified by
   distance. If it is beyond the regional distance but a home UGC code matches, it is `regional`
   rather than `distant`.
5. **No polygon, no home UGC match, zone geometry fully resolved, home outside:** classified by
   distance to the nearest zone edge, precision `zone`.
6. **Anything else (geometry unknown or only partly resolved, no home UGC match):** `regional`,
   precision `unknown`, with no distance.

Unknown geometry is never treated as "outside". Partly resolved zone geometry never produces
"outside" either: it needs every UGC resolved to claim a distance. If assessing one alert fails
with an error (for example on geometry the parser did not expect), that alert alone is treated
as unknown geometry: `at_home` if a home UGC matches, otherwise `regional`, precision `unknown`, no
distance. The other alerts are assessed normally, and the error is logged once per alert.

Every distance is backed by geometry. An alert that counts as `at_home` solely by the home UGC rule
(precision `zone` or `unknown`) turns the `at_home` binary sensor on, but it has no distance
anywhere: the distance sensor stays `unknown` (its attributes name the alert, with
`classification: at_home`), and `distance_mi` is null in the `alerts` list, on the highest-priority
sensor and on the `nearby` binary sensor. 0 always means "geometry confirms home is inside". If
another alert of the same type has a distance (say a polygon 8 mi away), the distance sensor shows
that one while the `at_home` sensor stays on.

### Lifecycle

Only alerts with `status` Actual are considered. An alert is dropped when:

- it is named in the `references` of another Actual alert (it was updated or cancelled), or it is a
  Cancel message itself;
- another alert with the same VTEC identity (office, phenomenon, significance, event number) has a
  newer `sent` time (ties keep both);
- all its VTEC actions are CAN, EXP or UPG;
- its end time has passed. The end time is `ends`, else the first non-zero end of a VTEC whose
  action has not ended the event (not CAN, EXP or UPG), else `expires`. An upgrade product (a
  watch upgraded to a warning carries both the UPG and the NEW VTEC) therefore takes the new
  event's end time and level, never the ended one's. A watch whose message `expires` has passed but whose `ends` is later stays active.
  A timestamp without an offset, or unparseable, is treated as missing.

Expiry is re-evaluated every cycle, including cycles where the feed fetch failed or is backing off.

### Ranking

Alerts are ranked by tier, then event priority (Tornado Warning, Severe Thunderstorm Warning, Flash
Flood Warning, other), then emergency alerts (CATASTROPHIC damage threat) first, then tornado
damage threat, then known distance before unknown and nearer before farther, then earlier end time,
then alert id.

| Tier | Contents |
| --- | --- |
| 0 | Warnings at home |
| 1 | Warnings immediate or nearby (one shared tier) |
| 3 | Watches and other non-warnings at home (for example a Civil Emergency Message), except advisories and statements |
| 4 | Warnings regional |
| 5 | Advisories and statements at home; other non-warnings that are not at home, not distant |
| 6 | Distant |

Because immediate and nearby warnings share tier 1, a tornado warning 9 mi away outranks a severe
thunderstorm warning 3 mi away. At-home warnings always rank first. The highest-priority sensor
reports the top alert of tiers 0 to 3 only, so an advisory or statement never becomes its state;
its `alerts` attribute lists tiers 0 to 5.

## Methodology

- Every polygon vertex is projected onto an azimuthal-equidistant plane centred on home, on a
  sphere of radius 3958.7613 mi. In this projection, distance and initial bearing from home to any
  vertex are exact on the sphere, and home is the origin.
- Inside or outside is decided by even-odd ray casting from the origin. Interior rings (holes) are
  honoured: home in a hole counts as outside, and the distance is measured to the hole's edge.
  `MultiPolygon` is supported. Any invalid ring invalidates the whole geometry, so a corrupt part is
  never silently dropped (the alert falls back down the chain above).
- Within 10 m (0.0062 mi) of an edge counts as inside.
- Distance is to the nearest point on any polygon edge, not to the centroid. Bearing is the
  direction from home to that nearest point, reported in degrees and as a 16-point compass label.
- Home coordinates are read from Home Assistant's configuration at every recompute, so moving
  home takes effect on the next cycle.

### Error bound

Compared against WGS84 geodesics in 50 test cases, the spherical computation had a maximum relative
distance error of **0.36%**, a maximum absolute error of **0.10 mi** within 30 mi, and a maximum
bearing error of **0.15 degrees**.

That is not the dominant error. NWS publishes polygon vertices rounded to 0.01 degrees (about
0.7 mi), so the polygon itself is only that precise, and that dominates the computational error.
Treat distances as good to roughly a mile, not to the tenth shown.

## Polling and caching

- **One request per cycle:** `GET /alerts/active?area=<area>` (statewide), with
  `Accept: application/geo+json`. Default interval 60 s, minimum 60 s.
- **Conditional requests:** `If-None-Match` and `If-Modified-Since` are sent when the previous
  response carried an ETag or Last-Modified, and a 304 is accepted as success with the previous
  body. In practice the NWS CDN was observed to answer 200 anyway, so expect no bandwidth saving.
- **Failures:** a 429, 5xx or other non-200 status, a timeout, a network error, a 200 whose
  body is not JSON or lacks a `features` list, and a 200 whose `features` list is non-empty but
  has no parseable alert all count as failures, never as zero alerts. (If only some features fail
  to parse, the rest are used and a warning with the count is logged once per run of such
  responses.) The
  last good list is kept (and expiry-filtered every cycle), and the next fetch waits
  `max(Retry-After, min(60 * 2^(n-1), 900))` seconds, with n the consecutive failure count and
  `Retry-After` capped at 1 hour. A poll within 5 s of the end of the wait fetches, so timer jitter
  does not cost a whole interval. A success resets the count. The feed goes stale after the stale
  threshold (default 5 minutes) without a success.
- **Zone cache:** zone geometry comes only from `/zones?area=XX&type=county` and `type=forecast`
  (names and IDs), then one request per zone to `/zones/county/{UGC}` or `/zones/forecast/{UGC}`.
  For a state this is about 160 one-off requests, at no more than 2 per second, run in the
  background so polling is unaffected. The result is stored locally (Home Assistant storage key
  `nws_geo_alerts.zones_<area>`) and refreshed every 30 days. If the refresh fails, it retries
  after 6 hours and the old cache is kept. A listing that comes back empty or bad never shrinks
  the cache: zones are only added or replaced, never dropped.
- **Zones outside the listing:** an office near a state line issues alerts that also list zones
  in the next state (for example a Tulsa advisory listing Arkansas zones), and those are not in
  your state's listing. Any UGC an active alert lists that is not cached is fetched on its own
  right after the assessment that found it (at most 20 per cycle, same pace), stored with the
  rest, and included in the 30-day refresh. The request carries only the code from the public
  alert, and only codes of the form `XXC000` or `XXZ000` are requested. A code that fails is not
  retried for 6 hours, and not at all once no alert lists it.

## Privacy

- **No coordinates are ever sent.** The feed request is statewide; there are no `/points` calls;
  zone requests carry only area and UGC codes.
- The `User-Agent` is `ha-nws-geo-alerts/<version> (<contact>)`, containing only the contact you
  configured.
- Diagnostics redact the contact and, for every alert, `distance_mi`, `bearing_deg` and `compass`
  (with public polygons these would locate your home). UGC codes remain, as does the list of
  alerts without text.
- Geometry is never placed in entity attributes.

## Recorder footprint

The `alerts` list, headline, description, instruction and storm-motion attributes are marked
unrecorded, so they are not written to the database. Geometry is never in attributes at all.
`data_as_of` appears only while stale and is constant then, and `stale` changes only on
transitions. `zone_vertex_count` changes only when the zone cache loads or refreshes.

One entity does change every poll: `sensor.geo_weather_alert_last_success` (its state is the time
of the last successful fetch), about 1440 rows a day at the default 60 s interval. If you do not
need its history, exclude it from the recorder:

```yaml
recorder:
  exclude:
    entities:
      - sensor.geo_weather_alert_last_success
```

## Known limitations

- **No path or arrival prediction.** The integration reports where alerts are now, not where
  storms are going. Storm motion from the alert text is exposed as attributes only.
- **Watches use whole-zone geometry.** A watch covers whole counties or zones, so "at home"
  means home's zone is in the watch and distances are to zone edges.
- **An alert with unknown geometry and no home UGC match is `regional`** with no distance: a
  zone-based alert counts as `zone` precision only when every zone it lists has geometry, because
  a missing zone could be the nearest one. This applies to every alert without a polygon before
  the zone cache's first fill completes (a minute or two after first setup), and to an alert
  listing a zone whose on-demand fetch is failing.
- **A restart or reload during a feed outage** shows `unknown` (startup grace) and then
  `unavailable`, even for warnings that were on before: the last-known alerts are not persisted
  across restarts.
- **Fire-weather zones** (used by Red Flag Warnings and Fire Weather Watches) are resolved with the
  forecast-zone geometry of the same code, which may not match the fire-weather zone's shape.
- **Spherical computation.** See the error bound above.
- **Polygon edges are straight lines in the home-centred projection**, rather than geodesics. This
  is accurate for warning-sized polygons, not for very large ones.
- **The feed lags NWS issuance.** Alerts can appear in the feed after the NWS issues them. This is
  not a substitute for direct alert delivery.
- **Test harness:** the Home Assistant 2026.12 test harness is not available yet. Automated tests
  run against Home Assistant 2026.10.4. A CI job imports every module under Home Assistant
  2026.12.0, which catches removed or renamed imports but not behaviour changes; the live 2026.12
  install is the real check.

## Dashboards

See [docs/dashboard-banner.md](docs/dashboard-banner.md) for a banner and an active-alerts
list template (markdown cards) that fall back to county-based helpers while the feed is stale.

## Migrating

See [docs/MIGRATION.md](docs/MIGRATION.md) for moving from a county-based alert helper.

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md). Changes are listed in [CHANGELOG.md](CHANGELOG.md).

## License

See [LICENSE](LICENSE). Alert data comes from the National Weather Service (api.weather.gov).
