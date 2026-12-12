"""Reduce the NWS feed to active alerts. Must not import Home Assistant."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime

from .alerts import ENDED_ACTIONS, Alert

_OLDEST = datetime.min.replace(tzinfo=UTC)


def _sent(alert: Alert) -> datetime:
    return alert.sent if alert.sent is not None else _OLDEST


def active_alerts(alerts: Iterable[Alert], now: datetime) -> list[Alert]:
    """Return the active alerts in input order. ``now`` must be timezone-aware."""
    # (1) Actual only.
    actual = [a for a in alerts if a.status == "Actual"]

    # (2) References from Actual alerts, Cancels included.
    superseded = {ref for a in actual for ref in a.references}

    # (3) Drop Cancels and superseded alerts.
    remaining = [a for a in actual if a.message_type != "Cancel" and a.id not in superseded]

    # (4) Per VTEC key, only the newest sent holds it (ties keep all).
    latest: dict[tuple[str, str, str, int], datetime] = {}
    for alert in remaining:
        for key in {v.key for v in alert.vtec}:
            sent = _sent(alert)
            if key not in latest or sent > latest[key]:
                latest[key] = sent
    held: list[Alert] = []
    for alert in remaining:
        keys = {v.key for v in alert.vtec}
        if keys and not any(_sent(alert) == latest[k] for k in keys):
            continue
        held.append(alert)

    result: list[Alert] = []
    for alert in held:
        # (5) Ended by VTEC action.
        if alert.vtec and all(v.action in ENDED_ACTIONS for v in alert.vtec):
            continue
        # (6) Expired.
        end = alert.end_time
        if end is not None and end <= now:
            continue
        result.append(alert)
    return result
