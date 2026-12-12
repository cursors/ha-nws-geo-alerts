# Dashboard templates

Two Jinja templates for Home Assistant markdown cards, built on this integration's entities:

1. **Banner**: a compact alert banner for the top of any dashboard. It shows only what
   concerns home (tiers 0 to 3, see Ranking in the README) and renders nothing otherwise.
2. **Active alerts list**: a fuller list for a weather dashboard, every alert that is not
   distant, each with a details block.

Both keep working when this integration's feed is down: they say so, and they fall back to your
existing county-based alert helpers (for example from another NWS integration), so a dead feed
never hides a county warning.

> [!CAUTION]
> These templates are display aids, not a warning system. Read the disclaimer at the top of the
> [README](../README.md).

## Settings

Each template starts with the same settings block. Set it once for your install:

| Setting | Meaning |
| --- | --- |
| `county_label` | Shown when an alert's area name is unknown, and on county-helper fallback lines, for example `Example County`. |
| `county_helpers` | Your existing county-based binary sensors and the event each stands for. They are shown only while this integration's feed is stale or unavailable. Use `[]` if you have none. |
| `unavailable_text` | The message shown while the feed is stale. |

The templates use only `sensor.highest_priority_property_alert` (its `alerts` attribute),
`binary_sensor.geo_weather_alert_feed_stale` and your county helpers.

## How it decides

- **Feed health first.** If `binary_sensor.geo_weather_alert_feed_stale` is `on`, or the
  priority sensor is `unavailable` or `unknown`, an amber "unavailable" line is shown, followed by
  a red line for each county helper that is `on` (unless the same event is already shown from
  this integration's last-known alerts).
- **Banner rows** are the alerts in tiers 0 to 3, in the integration's priority order: warnings
  at home, immediate or nearby, and watches or other non-advisory alerts at home. The `alerts`
  items do not carry their tier, so the banner recomputes it from `level` and `classification`.
  A test in this repository renders the templates and checks that rule against the
  integration's own ranking.
- **Wording.** Warnings are red (`error`), everything else amber (`warning`). There is no "safe",
  "clear" or "all clear" wording: no row never means you are safe.

| Alert | Banner row |
| --- | --- |
| Warning, home inside its polygon | **Tornado Warning — AT HOME**<br>Property within warning polygon · Until 5:00 PM |
| Warning, home inside its zone geometry (no polygon) | **Tornado Warning — AT HOME**<br>Property within warning area · Until 5:00 PM |
| Warning at home only by home zone code (no geometry) | **Tornado Warning — Example County**<br>Geographic applicability unknown · Until 5:00 PM |
| Warning, immediate or nearby | **Severe Thunderstorm Warning — 3.4 mi W**<br>Property outside warning polygon · 70 mph wind gusts · 1.5-inch hail · Until 5:00 PM |
| Watch at home | **Tornado Watch**<br>Example County · Until 10:00 PM |

## Banner template

Use it in a markdown card with `show_empty: false`, so the card disappears when nothing renders.

```jinja
{#- NWS Geo Alerts banner: https://github.com/cursors/ha-nws-geo-alerts/blob/main/docs/dashboard-banner.md -#}
{#- Settings -#}
{%- set county_label = 'Example County' -%}
{%- set county_helpers = [
  ('binary_sensor.tornado_warning', 'Tornado Warning'),
  ('binary_sensor.severe_thunderstorm_warning', 'Severe Thunderstorm Warning'),
  ('binary_sensor.flash_flood_warning', 'Flash Flood Warning'),
] -%}
{%- set unavailable_text = 'Weather alerts unavailable' -%}
{#- End of settings -#}
{%- set top = 'sensor.highest_priority_property_alert' -%}
{%- set stale = is_state('binary_sensor.geo_weather_alert_feed_stale', 'on')
    or states(top) in ['unavailable', 'unknown'] -%}
{%- set ns = namespace(rows=[]) -%}
{%- for a in state_attr(top, 'alerts') or [] -%}
  {%- if (a.level == 'warning' and a.classification in ['at_home', 'immediate', 'nearby'])
      or (a.classification == 'at_home' and a.level not in ['warning', 'advisory', 'statement']) -%}
    {%- set ns.rows = ns.rows + [a] -%}
  {%- endif -%}
{%- endfor -%}
{%- set shown_events = ns.rows | map(attribute='event') | list -%}
{%- if stale %}
<ha-alert alert-type="warning">**{{ unavailable_text }}**<br>The geographic alert feed is stale. Check official sources.</ha-alert>
{%- for entity, event in county_helpers if is_state(entity, 'on') and event not in shown_events %}
<ha-alert alert-type="error">**{{ event }} — {{ county_label }}**<br>Geographic applicability unknown</ha-alert>
{%- endfor %}
{%- endif %}
{%- for a in ns.rows %}
  {%- set area = a.area or county_label -%}
  {%- set where = 'polygon' if a.precision == 'polygon' else 'area' -%}
  {%- set extra = [] -%}
  {%- if a.max_wind_gust_mph %}{% set extra = extra + [a.max_wind_gust_mph ~ ' mph wind gusts'] %}{% endif -%}
  {%- if a.max_hail_in %}{% set extra = extra + ['%g' | format(a.max_hail_in) ~ '-inch hail'] %}{% endif -%}
  {%- if a.ends %}{% set extra = extra + ['Until ' ~ (as_timestamp(a.ends) | timestamp_custom('%-I:%M %p'))] %}{% endif -%}
  {%- if a.classification == 'at_home' and a.level != 'warning' -%}
    {%- set title = a.event -%}{%- set sub = [area] -%}
  {%- elif a.classification == 'at_home' and a.distance_mi == 0 -%}
    {%- set title = a.event ~ ' — AT HOME' -%}{%- set sub = ['Property within warning ' ~ where] -%}
  {%- elif a.classification == 'at_home' -%}
    {%- set title = a.event ~ ' — ' ~ area -%}{%- set sub = ['Geographic applicability unknown'] -%}
  {%- else -%}
    {%- set title = a.event ~ ' — ' ~ a.distance_mi ~ ' mi ' ~ a.compass -%}{%- set sub = ['Property outside warning ' ~ where] -%}
  {%- endif %}
<ha-alert alert-type="{{ 'error' if a.level == 'warning' else 'warning' }}">**{{ title }}**<br>{{ (sub + extra) | join(' · ') }}</ha-alert>
{%- endfor %}
```

## Active alerts list template

Every alert that is not distant (tiers 0 to 5), one per block, most urgent first, with the
details folded away. Show the card only while there is something to list, for example with a
visibility condition on `sensor.highest_priority_property_alert` having a non-empty `alerts`
attribute, or the feed being stale, or one of your county helpers being on.

```jinja
{#- NWS Geo Alerts active alerts list: https://github.com/cursors/ha-nws-geo-alerts/blob/main/docs/dashboard-banner.md -#}
{#- Settings -#}
{%- set county_label = 'Example County' -%}
{%- set county_helpers = [
  ('binary_sensor.tornado_warning', 'Tornado Warning'),
  ('binary_sensor.severe_thunderstorm_warning', 'Severe Thunderstorm Warning'),
  ('binary_sensor.flash_flood_warning', 'Flash Flood Warning'),
] -%}
{%- set unavailable_text = 'Weather alerts unavailable' -%}
{#- End of settings -#}
{%- set top = 'sensor.highest_priority_property_alert' -%}
{%- set stale = is_state('binary_sensor.geo_weather_alert_feed_stale', 'on')
    or states(top) in ['unavailable', 'unknown'] -%}
{%- set alerts = state_attr(top, 'alerts') or [] -%}
{%- set shown_events = alerts | map(attribute='event') | list -%}
{%- set labels = {'at_home': 'At home', 'immediate': 'Immediate', 'nearby': 'Nearby', 'regional': 'Regional'} -%}
{%- if stale %}
<ha-alert alert-type="warning">**{{ unavailable_text }}**<br>The geographic alert feed is stale. Check official sources.</ha-alert>
{%- for entity, event in county_helpers if is_state(entity, 'on') and event not in shown_events %}
<ha-alert alert-type="error">**{{ event }} — {{ county_label }}**<br>Geographic applicability unknown</ha-alert>
{%- endfor %}
{%- endif %}
{%- for a in alerts %}
  {%- set when = [] -%}
  {%- if a.ends %}{% set when = ['until ' ~ (as_timestamp(a.ends) | timestamp_custom('%-I:%M %p'))] %}{% endif -%}
  {%- if a.distance_mi == 0 -%}
    {%- set where = 'home is inside' -%}
  {%- elif a.distance_mi is not none -%}
    {%- set where = a.distance_mi ~ ' mi ' ~ a.compass -%}
  {%- elif a.classification == 'at_home' -%}
    {%- set where = (a.area or county_label) ~ ', geographic applicability unknown' -%}
  {%- else -%}
    {%- set where = 'location unknown' -%}
  {%- endif %}
<ha-alert alert-type="{{ 'error' if a.level == 'warning' else 'warning' }}">**{{ a.event }}** · {{ labels.get(a.classification, a.classification) }} · {{ ([where] + when) | join(' · ') }}
<details><summary>Details</summary>

{% if a.headline %}{{ a.headline }}<br>{% endif -%}
Classification: {{ labels.get(a.classification, a.classification) }} · precision {{ a.precision }}<br>
{%- if a.distance_mi is not none %}Distance: {{ a.distance_mi }} mi {{ a.compass or '' }}{% if a.bearing_deg is not none %} ({{ a.bearing_deg }}°){% endif %}<br>{% endif -%}
{%- if a.motion_from_deg is not none %}Storm motion: from {{ a.motion_from_deg }}° at {{ a.motion_speed_mph }} mph{% if a.motion_toward %} (toward {{ a.motion_toward }}){% endif %}<br>{% endif -%}
{%- if a.max_hail_in %}Hail: {{ '%g' | format(a.max_hail_in) }} in<br>{% endif -%}
{%- if a.max_wind_gust_mph %}Wind gusts: {{ a.max_wind_gust_mph }} mph<br>{% endif -%}
{%- if a.tornado_detection %}Tornado: {{ a.tornado_detection | lower }}<br>{% endif -%}
{%- for key in ['tornado_damage_threat', 'thunderstorm_damage_threat', 'flash_flood_damage_threat'] if a[key] %}Damage threat: {{ a[key] | lower }}<br>{% endfor -%}
{%- if a.office %}Office: {{ a.office }}<br>{% endif -%}
{%- if a.effective %}Effective: {{ as_timestamp(a.effective) | timestamp_custom('%-I:%M %p') }}<br>{% endif -%}
{%- if a.ends %}Ends: {{ as_timestamp(a.ends) | timestamp_custom('%-I:%M %p') }}<br>{% endif -%}
{%- if a.instruction %}

{{ a.instruction }}
{%- endif %}

</details></ha-alert>
{%- endfor %}
```

## Applying them

Paste a template into a markdown card's content (in the card editor or the dashboard's raw
configuration), then edit the settings block. If you are replacing an existing banner, keep its
card type, `show_empty: false`, and position; change only the content. For a feed-health tile,
use `binary_sensor.geo_weather_alert_feed_stale` (a problem sensor) and
`sensor.geo_weather_alert_last_success` (a timestamp) in whatever tile style your dashboard uses.
