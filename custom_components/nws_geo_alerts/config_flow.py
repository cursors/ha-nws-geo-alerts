"""Config and options flows."""

from __future__ import annotations

import re
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
)

from .const import (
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
    EVENT_CATALOG,
    MIN_SCAN_SECONDS,
)

_AREA_RE = re.compile(r"^[A-Z]{2}$")
_UGC_RE = re.compile(r"^[A-Z]{2}[CZ]\d{3}$")
MIN_STALE_MINUTES = 2
MAX_SCAN_SECONDS = 3600
MAX_CONTACT_LENGTH = 200


def parse_ugcs(text: str) -> list[str] | None:
    """Split, strip and uppercase a comma-separated UGC list; None if any is invalid."""
    ugcs = [part.strip().upper() for part in text.split(",") if part.strip()]
    if not ugcs or not all(_UGC_RE.match(u) for u in ugcs):
        return None
    return ugcs


def valid_contact(text: str) -> str | None:
    """Return the stripped contact, or None if it cannot go in a User-Agent header.

    It must be one non-empty line of at most 200 printable latin-1 characters: no control
    characters (C0, DEL or C1), since HTTP header values are latin-1 and a line break
    would split the header.
    """
    contact = str(text).strip()
    if not contact or len(contact) > MAX_CONTACT_LENGTH:
        return None
    if any(ord(c) < 0x20 or 0x7F <= ord(c) <= 0x9F for c in contact):
        return None
    try:
        contact.encode("latin-1")
    except UnicodeEncodeError:
        return None
    return contact


def _ugc_contact_errors(
    user_input: dict[str, Any],
) -> tuple[list[str] | None, str | None, dict[str, str]]:
    """Validate the UGC and contact fields shared by the user and reconfigure steps."""
    errors: dict[str, str] = {}
    ugcs = parse_ugcs(str(user_input[CONF_HOME_UGCS]))
    contact = valid_contact(str(user_input[CONF_CONTACT]))
    if ugcs is None:
        errors[CONF_HOME_UGCS] = "invalid_ugc"
    if contact is None:
        errors[CONF_CONTACT] = "invalid_contact"
    return ugcs, contact, errors


def _miles() -> NumberSelector:
    return NumberSelector(
        NumberSelectorConfig(
            min=0,
            max=500,
            step=0.5,
            unit_of_measurement="mi",
            mode=NumberSelectorMode.BOX,
        )
    )


class NwsGeoAlertsConfigFlow(ConfigFlow, domain=DOMAIN):
    """Config flow: one entry per NWS area."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> NwsGeoAlertsOptionsFlow:
        return NwsGeoAlertsOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            area = str(user_input[CONF_AREA]).strip().upper()
            ugcs, contact, errors = _ugc_contact_errors(user_input)
            if not _AREA_RE.match(area):
                errors[CONF_AREA] = "invalid_area"
            if not errors:
                await self.async_set_unique_id(area)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"NWS Geo Alerts ({area})",
                    data={CONF_AREA: area, CONF_HOME_UGCS: ugcs, CONF_CONTACT: contact},
                )

        defaults = user_input or {}
        schema = vol.Schema(
            {
                # No location defaults: every install enters its own area and codes.
                vol.Required(CONF_AREA, default=defaults.get(CONF_AREA, "")): str,
                vol.Required(CONF_HOME_UGCS, default=defaults.get(CONF_HOME_UGCS, "")): str,
                vol.Required(CONF_CONTACT, default=defaults.get(CONF_CONTACT, "")): str,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the home UGC codes and the contact. The area is fixed."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            ugcs, contact, errors = _ugc_contact_errors(user_input)
            if not errors:
                # The entry's update listener reloads it once. Not
                # async_update_reload_and_abort: that would reload a second time.
                self.hass.config_entries.async_update_entry(
                    entry,
                    data={**entry.data, CONF_HOME_UGCS: ugcs, CONF_CONTACT: contact},
                )
                return self.async_abort(reason="reconfigure_successful")

        defaults = user_input or {
            CONF_HOME_UGCS: ",".join(entry.data.get(CONF_HOME_UGCS, ())),
            CONF_CONTACT: entry.data.get(CONF_CONTACT, ""),
        }
        schema = vol.Schema(
            {
                vol.Required(CONF_HOME_UGCS, default=defaults[CONF_HOME_UGCS]): str,
                vol.Required(CONF_CONTACT, default=defaults[CONF_CONTACT]): str,
            }
        )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=schema,
            errors=errors,
            description_placeholders={"area": str(entry.data.get(CONF_AREA, ""))},
        )


class NwsGeoAlertsOptionsFlow(OptionsFlow):
    """Options flow: thresholds, polling, staleness and tracked warning types."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            immediate = user_input[CONF_IMMEDIATE_MI]
            nearby = user_input[CONF_NEARBY_MI]
            regional = user_input[CONF_REGIONAL_MI]
            if not 0 < immediate < nearby < regional:
                errors["base"] = "thresholds_order"
            if not user_input[CONF_EVENT_TYPES]:
                errors[CONF_EVENT_TYPES] = "no_event_types"
            # At least two polls fit in the stale window, so one slow poll is not "stale".
            if user_input[CONF_STALE_MINUTES] * 60 < 2 * user_input[CONF_SCAN_INTERVAL]:
                errors[CONF_STALE_MINUTES] = "stale_too_short"
            if not errors:
                return self.async_create_entry(data=user_input)

        current = user_input or self.config_entry.options

        def default(key: str, fallback: Any) -> Any:
            return current.get(key, fallback)

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_SCAN_INTERVAL,
                    default=default(CONF_SCAN_INTERVAL, DEFAULT_SCAN_SECONDS),
                ): vol.All(vol.Coerce(int), vol.Range(min=MIN_SCAN_SECONDS, max=MAX_SCAN_SECONDS)),
                vol.Required(
                    CONF_IMMEDIATE_MI,
                    default=default(CONF_IMMEDIATE_MI, DEFAULT_IMMEDIATE_MI),
                ): _miles(),
                vol.Required(
                    CONF_NEARBY_MI, default=default(CONF_NEARBY_MI, DEFAULT_NEARBY_MI)
                ): _miles(),
                vol.Required(
                    CONF_REGIONAL_MI,
                    default=default(CONF_REGIONAL_MI, DEFAULT_REGIONAL_MI),
                ): _miles(),
                vol.Required(
                    CONF_STALE_MINUTES,
                    default=default(CONF_STALE_MINUTES, DEFAULT_STALE_MINUTES),
                ): vol.All(vol.Coerce(int), vol.Range(min=MIN_STALE_MINUTES)),
                vol.Required(
                    CONF_EVENT_TYPES,
                    default=list(default(CONF_EVENT_TYPES, DEFAULT_EVENT_TYPES)),
                ): SelectSelector(
                    SelectSelectorConfig(options=list(EVENT_CATALOG), multiple=True)
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
