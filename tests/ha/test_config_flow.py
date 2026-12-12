"""Config and options flow tests."""

import pytest
import voluptuous as vol

from homeassistant.config_entries import SOURCE_RECONFIGURE, SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nws_geo_alerts.const import (
    CONF_AREA,
    CONF_CONTACT,
    CONF_EVENT_TYPES,
    CONF_HOME_UGCS,
    CONF_IMMEDIATE_MI,
    CONF_NEARBY_MI,
    CONF_REGIONAL_MI,
    CONF_SCAN_INTERVAL,
    CONF_STALE_MINUTES,
    DOMAIN,
)

USER = {CONF_AREA: " xx ", CONF_HOME_UGCS: "xxc027, XXZ029", CONF_CONTACT: " me@example.com "}


@pytest.fixture(autouse=True)
def no_setup(monkeypatch):
    async def _ok(hass, entry):
        return True

    monkeypatch.setattr("custom_components.nws_geo_alerts.async_setup_entry", _ok)


async def _start(hass):
    return await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})


async def test_user_flow_creates_entry(hass):
    result = await _start(hass)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "NWS Geo Alerts (XX)"
    assert result["data"] == {
        CONF_AREA: "XX",
        CONF_HOME_UGCS: ["XXC027", "XXZ029"],
        CONF_CONTACT: "me@example.com",
    }
    assert result["result"].unique_id == "XX"


async def test_user_form_has_no_location_defaults(hass):
    """Area and home codes start blank: no install inherits someone else's location."""
    result = await _start(hass)
    schema = result["data_schema"].schema
    defaults = {str(key): key.default() for key in schema if key.default is not vol.UNDEFINED}
    assert defaults == {CONF_AREA: "", CONF_HOME_UGCS: "", CONF_CONTACT: ""}


async def test_user_flow_rejects_blank_location(hass):
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_AREA: "", CONF_HOME_UGCS: "", CONF_CONTACT: "me@example.com"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_AREA: "invalid_area", CONF_HOME_UGCS: "invalid_ugc"}


@pytest.mark.parametrize(
    ("override", "field", "error"),
    [
        ({CONF_HOME_UGCS: "XXC27"}, CONF_HOME_UGCS, "invalid_ugc"),
        ({CONF_HOME_UGCS: "XXX027"}, CONF_HOME_UGCS, "invalid_ugc"),
        ({CONF_HOME_UGCS: " , "}, CONF_HOME_UGCS, "invalid_ugc"),
        ({CONF_AREA: "XXL"}, CONF_AREA, "invalid_area"),
        ({CONF_AREA: "1K"}, CONF_AREA, "invalid_area"),
        ({CONF_CONTACT: "   "}, CONF_CONTACT, "invalid_contact"),
        ({CONF_CONTACT: "a\nb"}, CONF_CONTACT, "invalid_contact"),
    ],
)
async def test_invalid_ugc_rejected(hass, override, field, error):
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER, **override}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {field: error}


BAD_CONTACTS = [
    "me\n@example.com",
    "me\x00@example.com",
    "me\t@example.com",
    "me\x7f@example.com",
    "m\u00e9\u20ac@example.com",  # e-acute is latin-1, the euro sign is not
    "x" * 201,
]


@pytest.mark.parametrize("contact", BAD_CONTACTS)
async def test_user_step_rejects_unsendable_contact(hass, contact):
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER, CONF_CONTACT: contact}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_CONTACT: "invalid_contact"}


async def test_user_step_accepts_latin1_contact(hass):
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER, CONF_CONTACT: " Jos\u00e9 <j@example.com> "}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_CONTACT] == "Jos\u00e9 <j@example.com>"


async def test_duplicate_area_aborts(hass):
    MockConfigEntry(domain=DOMAIN, unique_id="XX", data=USER).add_to_hass(hass)
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


def _entry(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="XX",
        data={CONF_AREA: "XX", CONF_HOME_UGCS: ["XXC027"], CONF_CONTACT: "me@example.com"},
    )
    entry.add_to_hass(hass)
    return entry


OPTS = {
    CONF_SCAN_INTERVAL: 120,
    CONF_IMMEDIATE_MI: 3.0,
    CONF_NEARBY_MI: 8.0,
    CONF_REGIONAL_MI: 25.0,
    CONF_STALE_MINUTES: 10,
    CONF_EVENT_TYPES: ["Tornado Warning"],
}


async def test_options_saved(hass):
    entry = _entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(result["flow_id"], OPTS)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == OPTS


@pytest.mark.parametrize(
    "thresholds",
    [(10.0, 5.0, 20.0), (5.0, 5.0, 20.0), (5.0, 10.0, 10.0), (0.0, 10.0, 20.0)],
)
async def test_options_thresholds_order_validated(hass, thresholds):
    entry = _entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    imm, near, reg = thresholds
    bad = {**OPTS, CONF_IMMEDIATE_MI: imm, CONF_NEARBY_MI: near, CONF_REGIONAL_MI: reg}
    result = await hass.config_entries.options.async_configure(result["flow_id"], bad)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "thresholds_order"}


async def test_options_no_event_types_rejected(hass):
    entry = _entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**OPTS, CONF_EVENT_TYPES: []}
    )
    assert result["errors"] == {CONF_EVENT_TYPES: "no_event_types"}


@pytest.mark.parametrize(
    ("key", "value"), [(CONF_SCAN_INTERVAL, 59), (CONF_STALE_MINUTES, 1)]
)
async def test_options_scan_interval_min_60(hass, key, value):
    entry = _entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    with pytest.raises((InvalidData, vol.Invalid)):
        await hass.config_entries.options.async_configure(
            result["flow_id"], {**OPTS, key: value}
        )


@pytest.mark.parametrize(("scan", "stale"), [(600, 10), (180, 5)])
async def test_options_stale_must_cover_two_polls(hass, scan, stale):
    entry = _entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**OPTS, CONF_SCAN_INTERVAL: scan, CONF_STALE_MINUTES: stale}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_STALE_MINUTES: "stale_too_short"}


async def test_options_stale_exactly_two_polls_accepted(hass):
    entry = _entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    opts = {**OPTS, CONF_SCAN_INTERVAL: 150, CONF_STALE_MINUTES: 5}
    result = await hass.config_entries.options.async_configure(result["flow_id"], opts)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == opts


async def test_options_scan_interval_max_3600(hass):
    entry = _entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    with pytest.raises((InvalidData, vol.Invalid)):
        await hass.config_entries.options.async_configure(
            result["flow_id"], {**OPTS, CONF_SCAN_INTERVAL: 3601, CONF_STALE_MINUTES: 120}
        )


# --- reconfigure ------------------------------------------------------------------


async def _reconfigure(hass, entry):
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    )


async def test_reconfigure_form_shows_current_values(hass):
    entry = _entry(hass)
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_HOME_UGCS: ["XXC027", "XXZ029"]}
    )
    result = await _reconfigure(hass, entry)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    defaults = {str(key): key.default() for key in result["data_schema"].schema}
    assert defaults == {CONF_HOME_UGCS: "XXC027,XXZ029", CONF_CONTACT: "me@example.com"}
    assert CONF_AREA not in defaults  # the area is fixed


async def test_reconfigure_updates_data_keeps_area(hass):
    entry = _entry(hass)
    result = await _reconfigure(hass, entry)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOME_UGCS: "xxc002, XXZ002", CONF_CONTACT: " new@example.com "}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {
        CONF_AREA: "XX",
        CONF_HOME_UGCS: ["XXC002", "XXZ002"],
        CONF_CONTACT: "new@example.com",
    }
    assert entry.unique_id == "XX"


async def test_reconfigure_rejects_invalid_ugc(hass):
    entry = _entry(hass)
    before = dict(entry.data)
    result = await _reconfigure(hass, entry)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOME_UGCS: "XXX027", CONF_CONTACT: "me@example.com"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOME_UGCS: "invalid_ugc"}
    assert dict(entry.data) == before


@pytest.mark.parametrize("contact", BAD_CONTACTS)
async def test_reconfigure_rejects_unsendable_contact(hass, contact):
    entry = _entry(hass)
    before = dict(entry.data)
    result = await _reconfigure(hass, entry)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOME_UGCS: "XXC027", CONF_CONTACT: contact}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_CONTACT: "invalid_contact"}
    assert dict(entry.data) == before
