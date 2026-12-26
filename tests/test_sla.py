from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from app.sla import sla_state


def test_pending_before_due():
    inbound = "2026-01-01T12:00:00Z"
    now = "2026-01-01T13:00:00Z"
    r = sla_state(inbound, None, now, target_minutes=240)
    assert r["state"] == "pending"
    assert r["due_at"] == "2026-01-01T16:00:00+00:00"
    assert r["minutes_elapsed"] == 60
    assert r["minutes_remaining"] == 180


def test_met_before_due():
    inbound = "2026-01-01T12:00:00Z"
    reply = "2026-01-01T13:30:00Z"
    now = "2026-01-01T14:00:00Z"
    r = sla_state(inbound, reply, now, target_minutes=240)
    assert r["state"] == "met"
    assert r["minutes_elapsed"] == 90
    assert r["minutes_remaining"] == 150


def test_met_exactly_at_boundary():
    inbound = "2026-01-01T12:00:00Z"
    due = "2026-01-01T16:00:00Z"
    r = sla_state(inbound, due, "2026-01-01T17:00:00Z", target_minutes=240)
    assert r["state"] == "met"
    assert r["minutes_elapsed"] == 240
    assert r["minutes_remaining"] == 0


def test_breached_by_one_minute_no_reply():
    inbound = "2026-01-01T12:00:00Z"
    now = "2026-01-01T16:01:00Z"
    r = sla_state(inbound, None, now, target_minutes=240)
    assert r["state"] == "breached"
    assert r["minutes_elapsed"] == 241
    assert r["minutes_remaining"] == 0


def test_breached_by_one_minute_with_late_reply():
    inbound = "2026-01-01T12:00:00Z"
    reply = "2026-01-01T16:01:00Z"
    r = sla_state(inbound, reply, "2026-01-01T17:00:00Z", target_minutes=240)
    assert r["state"] == "breached"
    assert r["minutes_elapsed"] == 241
    assert r["minutes_remaining"] == 0


def test_missing_inbound():
    r = sla_state(None, None, "2026-01-01T12:00:00Z", target_minutes=240)
    assert r["state"] == "pending"
    assert r["due_at"] is None
    assert r["minutes_elapsed"] == 0
    assert r["minutes_remaining"] == 0


def test_reply_before_inbound_corruption_treated_as_met():
    inbound = "2026-01-01T12:00:00Z"
    reply = "2026-01-01T11:00:00Z"
    r = sla_state(inbound, reply, "2026-01-01T13:00:00Z", target_minutes=240)
    assert r["state"] == "met"
    assert r["due_at"] == "2026-01-01T16:00:00+00:00"
    assert r["minutes_elapsed"] == 0


def test_naive_vs_aware_mixing():
    # naive treated as UTC
    inbound = datetime(2026, 1, 1, 12, 0, 0)  # naive
    now = datetime(2026, 1, 1, 13, 0, 0, tzinfo=timezone.utc)
    r = sla_state(inbound, None, now, target_minutes=120)
    assert r["state"] == "pending"
    assert r["minutes_elapsed"] == 60
    assert r["minutes_remaining"] == 60
    assert r["due_at"] == "2026-01-01T14:00:00+00:00"


def test_cross_timezone_correctness():
    # 12:00 in Chicago (UTC-6 in winter) is 18:00 UTC
    inbound = "2026-01-01T12:00:00-06:00"
    now = datetime(2026, 1, 1, 19, 0, 0, tzinfo=timezone.utc)
    r = sla_state(inbound, None, now, target_minutes=60)
    assert r["state"] == "pending"
    assert r["minutes_elapsed"] == 60
    # due is 18:00 UTC + 60m = 19:00 UTC, now is exactly due -> pending (not > due)
    assert r["minutes_remaining"] == 0
    assert r["due_at"] == "2026-01-01T19:00:00+00:00"


def test_cross_timezone_breached():
    inbound = datetime(2026, 1, 1, 12, 0, 0, tzinfo=ZoneInfo("America/Chicago"))
    now = "2026-01-01T19:01:00Z"  # 1 minute past due in UTC terms
    r = sla_state(inbound, None, now, target_minutes=60)
    assert r["state"] == "breached"
    assert r["minutes_elapsed"] == 61


def test_zero_target_minutes():
    inbound = "2026-01-01T12:00:00Z"
    now = "2026-01-01T12:00:00Z"
    r = sla_state(inbound, None, now, target_minutes=0)
    # now is not > due (equal) so pending
    assert r["state"] == "pending"
    assert r["due_at"] == "2026-01-01T12:00:00+00:00"
    assert r["minutes_remaining"] == 0


def test_negative_target_minutes_treated_as_immediate_breach():
    inbound = "2026-01-01T12:00:00Z"
    now = "2026-01-01T12:00:00Z"
    r = sla_state(inbound, None, now, target_minutes=-5)
    # due is before inbound; now (==inbound) is after due -> breached
    assert r["state"] == "breached"
    assert r["minutes_remaining"] == 0
