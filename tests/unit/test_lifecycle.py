"""Tests for lifecycle reduction."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from custom_components.nws_geo_alerts.alerts import Alert, parse_feature
from custom_components.nws_geo_alerts.lifecycle import active_alerts

CST = timezone(timedelta(hours=-6))


def vtec_str(action="NEW", etn=1, end="261205T2300Z"):
    return f"/O.{action}.KTSA.TO.W.{etn:04d}.261205T2200Z-{end}/"


def mk(
    ident,
    *,
    message_type="Alert",
    status="Actual",
    sent="2026-12-05T16:00:00-06:00",
    ends=None,
    expires=None,
    refs=(),
    vtecs=(),
) -> Alert:
    props = {
        "id": ident,
        "event": "Tornado Warning",
        "messageType": message_type,
        "status": status,
        "sent": sent,
        "ends": ends,
        "expires": expires,
        "references": [{"identifier": r} for r in refs],
        "parameters": {"VTEC": list(vtecs)},
    }
    alert = parse_feature({"properties": props, "geometry": None})
    assert alert is not None
    return alert


NOW = datetime(2026, 12, 5, 16, 30, tzinfo=CST)
FUTURE = "2026-12-05T18:00:00-06:00"


def ids(alerts):
    return [a.id for a in alerts]


def test_non_actual_ignored():
    assert active_alerts([mk("a", status="Test", ends=FUTURE)], NOW) == []


def test_non_actual_reference_does_not_supersede():
    real = mk("real", ends=FUTURE)
    test = mk("t", status="Test", message_type="Update", refs=["real"], ends=FUTURE)
    assert ids(active_alerts([real, test], NOW)) == ["real"]


def test_update_supersedes_by_reference():
    orig = mk("o", ends=FUTURE)
    upd = mk("u", message_type="Update", refs=["o"], ends=FUTURE, sent="2026-12-05T16:10:00-06:00")
    assert ids(active_alerts([orig, upd], NOW)) == ["u"]


def test_update_without_references_superseded_by_vtec_sent():
    orig = mk("o", ends=FUTURE, vtecs=[vtec_str("NEW")])
    upd = mk(
        "u",
        message_type="Update",
        ends=FUTURE,
        sent="2026-12-05T16:10:00-06:00",
        vtecs=[vtec_str("CON")],
    )
    assert ids(active_alerts([upd, orig], NOW)) == ["u"]


def test_sent_none_is_older_and_ties_keep_both():
    old = mk("o", sent=None, ends=FUTURE, vtecs=[vtec_str("NEW")])
    new = mk("n", ends=FUTURE, vtecs=[vtec_str("CON")])
    assert ids(active_alerts([old, new], NOW)) == ["n"]
    a = mk("a", ends=FUTURE, vtecs=[vtec_str("NEW")])
    b = mk("b", ends=FUTURE, vtecs=[vtec_str("CON")])
    assert ids(active_alerts([a, b], NOW)) == ["a", "b"]


def test_cancel_message_removes_referenced():
    orig = mk("o", ends=FUTURE)
    can = mk("c", message_type="Cancel", refs=["o"], ends=FUTURE)
    assert active_alerts([orig, can], NOW) == []


def test_vtec_can_action_dropped():
    assert active_alerts([mk("a", ends=FUTURE, vtecs=[vtec_str("CAN")])], NOW) == []


def test_extension_keeps_newer_end():
    """No references: holding the VTEC key alone decides. At NOW the original's own end
    (16:45) has not passed, so only the newer EXT holding the key can drop it."""
    orig = mk("o", ends="2026-12-05T16:45:00-06:00", vtecs=[vtec_str("NEW")])
    ext = mk(
        "e",
        message_type="Update",
        ends="2026-12-05T19:00:00-06:00",
        sent="2026-12-05T16:20:00-06:00",
        vtecs=[vtec_str("EXT")],
    )
    assert orig.references == () and ext.references == ()
    assert ids(active_alerts([orig, ext], NOW)) == ["e"]
    assert ids(active_alerts([orig, ext], NOW + timedelta(hours=1))) == ["e"]


def test_expired_dropped():
    a = mk("a", ends="2026-12-05T17:00:00-06:00")
    now = datetime(2026, 12, 5, 17, 0, 1, tzinfo=CST)
    assert active_alerts([a], now) == []


def test_multiple_same_type_kept():
    a = mk("a", ends=FUTURE, vtecs=[vtec_str("NEW", 1)])
    b = mk("b", ends=FUTURE, vtecs=[vtec_str("NEW", 2)])
    assert ids(active_alerts([a, b], NOW)) == ["a", "b"]


def test_lingering_expired_high_wind():
    a = mk("hw", ends="2026-12-05T10:00:00-06:00", vtecs=[vtec_str("CON")])
    assert active_alerts([a], NOW) == []


def test_end_exactly_now_is_dropped_and_one_second_before_is_kept():
    end = datetime(2026, 12, 5, 17, 0, tzinfo=CST)
    a = mk("a", ends="2026-12-05T17:00:00-06:00")
    assert active_alerts([a], end) == []
    assert ids(active_alerts([a], end - timedelta(seconds=1))) == ["a"]


def test_two_segment_product_can_and_con_same_sent():
    """One product, two segments: CAN for some zones, CON for others, same ETN and sent."""
    can = mk("seg-can", ends=FUTURE, vtecs=[vtec_str("CAN", 7)])
    con = mk("seg-con", ends=FUTURE, vtecs=[vtec_str("CON", 7)])
    assert ids(active_alerts([can, con], NOW)) == ["seg-con"]
    assert ids(active_alerts([con, can], NOW)) == ["seg-con"]


def test_alert_newest_for_only_one_of_its_keys_is_kept():
    both = mk("both", ends=FUTURE, vtecs=[vtec_str("NEW", 1), vtec_str("NEW", 2)])
    newer = mk(
        "newer", ends=FUTURE, sent="2026-12-05T16:10:00-06:00", vtecs=[vtec_str("CON", 1)]
    )
    # "both" is superseded for ETN 1 but still the newest holder of ETN 2.
    assert ids(active_alerts([both, newer], NOW)) == ["both", "newer"]


def test_cancel_not_naming_an_alert_leaves_it_active():
    x = mk("x", ends=FUTURE)
    other = mk("other", ends=FUTURE)
    can = mk("c", message_type="Cancel", refs=["other"], ends=FUTURE)
    assert ids(active_alerts([x, other, can], NOW)) == ["x"]


def test_no_vtec_alert_survives_alongside_vtec_alerts():
    plain = mk("plain", ends=FUTURE)
    old = mk("old", ends=FUTURE, vtecs=[vtec_str("NEW", 3)])
    new = mk("new", ends=FUTURE, sent="2026-12-05T16:10:00-06:00", vtecs=[vtec_str("CON", 3)])
    assert ids(active_alerts([plain, old, new], NOW)) == ["plain", "new"]


def test_upgrade_product_is_kept():
    """A watch upgraded to a warning carries UPG and NEW; not every action ended."""
    upg = "/O.UPG.KOUN.FA.A.0005.000000T0000Z-261206T0600Z/"
    new = "/O.NEW.KOUN.FA.W.0012.261205T2200Z-261206T0300Z/"
    a = mk("upg-new", ends=None, expires="2026-12-05T16:40:00-06:00", vtecs=[upg, new])
    assert a.level == "warning"
    # Its message expires at 16:40, but the end time is the NEW VTEC end (21:00 CST).
    assert ids(active_alerts([a], NOW + timedelta(hours=1))) == ["upg-new"]
