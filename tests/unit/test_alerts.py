"""Tests for NWS CAP alert parsing."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from custom_components.nws_geo_alerts.alerts import (
    parse_feature,
    parse_motion,
    parse_time,
    parse_vtec,
)

FIXTURE = Path(__file__).parent.parent / "fixtures" / "real_2026-12-07_pittsburgh.json"


def _feature(**props):
    base = {"id": "urn:oid:1", "event": "Tornado Warning"}
    base.update(props)
    return {"properties": base, "geometry": None}


def test_parse_real_fixture():
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    alerts = [parse_feature(f) for f in data["features"]]
    assert all(a is not None for a in alerts)
    tor, svr = alerts
    assert tor.max_hail_in == 0.0  # "0.00" is a value, not missing
    assert tor.tornado_detection == "RADAR INDICATED"
    assert svr.max_wind_gust_mph == 60
    assert svr.max_hail_in == 0.0
    assert "PAC125" in tor.ugc and "PAC125" in svr.ugc
    assert tor.office == svr.office == "KPBZ"  # VTEC office beats senderName
    assert tor.level == "warning"
    assert tor.geometry is not None


def test_parse_feature_requires_id_and_event():
    assert parse_feature({"properties": {"event": "X"}}) is None
    assert parse_feature({"properties": {"id": "a"}}) is None
    assert parse_feature({}) is None


def test_parse_vtec():
    v = parse_vtec("/O.CON.KOUN.TO.W.0042.000000T0000Z-261205T2300Z/")
    assert v is not None
    assert (v.action, v.office, v.phenomena, v.significance, v.etn) == (
        "CON", "KOUN", "TO", "W", 42,
    )
    assert v.begin is None
    assert v.end == datetime(2026, 12, 5, 23, 0, tzinfo=UTC)
    assert v.key == ("KOUN", "TO", "W", 42)
    assert parse_vtec("garbage") is None


def test_parse_motion():
    m = parse_motion("2026-12-05T21:45:00-00:00...storm...240DEG...25KT...40.30,-80.50")
    assert m is not None
    assert (m.direction_from_deg, m.speed_kt, m.speed_mph, m.toward_compass) == (
        240, 25, 29, "ENE",
    )
    assert parse_motion("t...storm...25KT...40.30,-80.50") is None
    assert parse_motion("t...storm...240DEG...40.30,-80.50") is None
    assert parse_motion("garbage") is None
    multi = parse_motion("t...storm...240DEG...25KT...40.3,-80.5 40.4,-80.6")
    assert multi is not None and multi.speed_kt == 25


def test_wind_gust_variants():
    def gust(text):
        return parse_feature(_feature(parameters={"maxWindGust": [text]})).max_wind_gust_mph

    assert gust("60 MPH") == 60
    assert gust("70MPH") == 70
    assert gust("UP TO 60 MPH") == 60
    assert gust("N/A") is None


def test_end_time_precedence():
    ends = "2026-12-05T17:00:00-06:00"
    exp = "2026-12-05T18:00:00-06:00"
    vtec = {"VTEC": ["/O.CON.KOUN.TO.W.0042.000000T0000Z-261205T2300Z/"]}
    a = parse_feature(_feature(ends=ends, expires=exp, parameters=vtec))
    assert a.end_time == datetime(2026, 12, 5, 23, 0, tzinfo=UTC)  # 17:00-06:00
    b = parse_feature(_feature(ends=None, expires=exp, parameters=vtec))
    assert b.end_time == datetime(2026, 12, 5, 23, 0, tzinfo=UTC)
    c = parse_feature(_feature(ends=None, expires=exp))
    assert c.end_time == datetime(2026, 12, 6, 0, 0, tzinfo=UTC)
    d = parse_feature(_feature(ends="2026-12-05T17:00:00", expires=exp))
    assert d.ends is None
    assert d.end_time == datetime(2026, 12, 6, 0, 0, tzinfo=UTC)
    zero = {"VTEC": ["/O.NEW.KOUN.TO.A.0042.000000T0000Z-000000T0000Z/"]}
    e = parse_feature(_feature(ends=None, expires=exp, parameters=zero))
    assert e.end_time == datetime(2026, 12, 6, 0, 0, tzinfo=UTC)


UPG_FA_A = "/O.UPG.KOUN.FA.A.0005.000000T0000Z-261206T0600Z/"
NEW_FA_W = "/O.NEW.KOUN.FA.W.0012.261205T2200Z-261206T0300Z/"


def test_upgrade_product_uses_the_vtec_that_has_not_ended():
    """A watch upgraded to a warning: the UPG VTEC (ended) is listed first."""
    exp = "2026-12-06T01:00:00-06:00"
    a = parse_feature(
        _feature(event="Flood Warning", ends=None, expires=exp,
                 parameters={"VTEC": [UPG_FA_A, NEW_FA_W]})
    )  # fmt: skip
    assert a.level == "warning"
    assert a.end_time == datetime(2026, 12, 6, 3, 0, tzinfo=UTC)  # the NEW end
    # The NEW VTEC has no end (000000T0000Z): expires, never the ended watch's end.
    open_ended = "/O.NEW.KOUN.FA.W.0012.261205T2200Z-000000T0000Z/"
    b = parse_feature(
        _feature(event="Flood Warning", ends=None, expires=exp,
                 parameters={"VTEC": [UPG_FA_A, open_ended]})
    )  # fmt: skip
    assert b.level == "warning"
    assert b.end_time == datetime(2026, 12, 6, 7, 0, tzinfo=UTC)
    # ends still wins.
    c = parse_feature(
        _feature(event="Flood Warning", ends="2026-12-05T20:00:00-06:00", expires=exp,
                 parameters={"VTEC": [UPG_FA_A, NEW_FA_W]})
    )  # fmt: skip
    assert c.end_time == datetime(2026, 12, 6, 2, 0, tzinfo=UTC)
    # Only ended VTECs: the level comes from the event name.
    d = parse_feature(_feature(event="Flood Warning", parameters={"VTEC": [UPG_FA_A]}))
    assert d.level == "warning"
    e = parse_feature(_feature(event="Flood Watch", parameters={"VTEC": [UPG_FA_A]}))
    assert e.level == "watch"


def test_parse_time():
    assert parse_time("2026-12-05T17:00:00-06:00") == datetime(2026, 12, 5, 23, tzinfo=UTC)
    assert parse_time("2026-12-05T17:00:00") is None
    assert parse_time(None) is None
    assert parse_time("garbage") is None


def test_references_and_level():
    refs = [
        {"@id": "https://api.weather.gov/alerts/urn:oid:a", "identifier": "urn:oid:a"},
        {"identifier": "urn:oid:b"},
        {"@id": "x"},
    ]
    a = parse_feature(_feature(event="Tornado Watch", references=refs))
    assert a.references == ("urn:oid:a", "urn:oid:b")
    assert a.level == "watch"
    assert parse_feature(_feature(event="Flood Advisory")).level == "advisory"
    assert parse_feature(_feature(event="Special Weather Statement")).level == "statement"
    assert parse_feature(_feature(event="Test Message")).level == "other"


def test_office_and_emergency_and_params():
    p = {
        "VTEC": ["/O.NEW.KOUN.TO.W.0042.261205T2100Z-261205T2300Z/"],
        "tornadoDamageThreat": ["CATASTROPHIC"],
        "NWSheadline": ["HEAD"],
    }
    a = parse_feature(_feature(parameters=p, senderName="NWS Example XX"))
    assert a.office == "KOUN"
    assert a.is_emergency
    assert a.nws_headline == "HEAD"
    assert a.vtec[0].begin == datetime(2026, 12, 5, 21, 0, tzinfo=UTC)
    b = parse_feature(_feature(senderName="NWS Example XX"))
    assert b.office == "NWS Example XX"
    assert not b.is_emergency
    assert b.motion is None and b.max_hail_in is None
    assert parse_feature(_feature(parameters={"maxHailSize": ["big"]})).max_hail_in is None


def test_parse_time_boundary_dates_do_not_raise():
    assert parse_time("0001-01-01T00:00:00+05:00") is None
    assert parse_time("9999-12-31T23:59:59-05:00") is None
    assert parse_feature(_feature(sent="9999-12-31T23:59:59-05:00")).sent is None


@pytest.mark.parametrize(
    "props",
    [
        {"parameters": {"maxWindGust": [], "maxHailSize": [], "VTEC": []}},
        {"parameters": {"maxWindGust": 60, "maxHailSize": "1.5", "VTEC": "x"}},
        {"parameters": {"maxWindGust": [60], "maxHailSize": [None], "VTEC": [5, None]}},
        {"parameters": {"eventMotionDescription": [123], "NWSheadline": [{}]}},
        {"parameters": ["not", "a", "dict"]},
        {"parameters": None},
        {"references": ["urn:oid:a", "urn:oid:b"]},
        {"references": "urn:oid:a"},
        {"references": None},
        {"geocode": None},
        {"geocode": {}},
        {"geocode": {"UGC": "XXC027"}},
        {"geocode": {"UGC": [1, None, "XXC027"]}},
        {"geocode": "XXC027"},
        {"sent": 12345, "ends": ["x"], "headline": 5},
    ],
)
def test_parse_feature_never_raises_on_malformed_shapes(props):
    alert = parse_feature(_feature(**props))
    assert alert is not None
    _ = (alert.end_time, alert.is_emergency, alert.level)


@pytest.mark.parametrize(
    "feature",
    [None, [], "x", 5, {}, {"properties": None}, {"properties": []}, {"properties": "x"}],
)
def test_parse_feature_non_dict_inputs_return_none(feature):
    assert parse_feature(feature) is None


def test_malformed_partial_data():
    a = parse_feature(_feature(references=["a"], geocode={"UGC": [1, "XXC027"]}))
    assert a.references == ()
    assert a.ugc == ("XXC027",)
