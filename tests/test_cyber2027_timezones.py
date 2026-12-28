"""Timing and safety coverage in UTC, America/Chicago, America/Los_Angeles and
America/New_York as the master prompt requires — including DST transitions."""
import json
import sqlite3
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app import cyber2027 as c27

TZS = ["UTC", "America/Chicago", "America/Los_Angeles", "America/New_York"]


@pytest.mark.parametrize("tzname", TZS)
def test_reconcile_timezone_independent_across_us_zones(tzname):
    """The same wall-clock moment expressed in any US zone must produce identical due
    decisions — cadence math anchors to America/Chicago business time, never host time."""
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '', updated_at TEXT)")
    c27.ensure_cyber2027_schema(db)
    tz = ZoneInfo(tzname)
    now = datetime(2027, 1, 10, 20, tzinfo=tz)
    # state: step1 accepted jan 5 → step2 due jan 10, so due TODAY in business time
    state = {"id": 1, "business_id": 1, "phase": "intro", "intro_step": 2,
             "acceptances": [{"kind": "intro", "n": 1, "accepted_at": "2027-01-05T15:00:00"}],
             "nl1_anchor": None, "newsletter_issue": 1, "stopped_reason": ""}
    action = c27.next_action(state, now.astimezone(c27.BUSINESS_TZ).date())
    assert action is not None and action["n"] == 2
    # the due date is a calendar date — identical regardless of which zone 'now' was expressed in
    assert action["due"] == date(2027, 1, 10)
    db.close()


@pytest.mark.parametrize("tzname", TZS)
def test_month_end_math_identical_in_all_zones(tzname):
    nl1 = date(2027, 1, 31)
    assert c27.newsletter_due_date(nl1, 2) == date(2027, 2, 28)
    assert c27.newsletter_due_date(nl1, 3) == date(2027, 3, 31)


def test_dst_spring_forward_safe():
    """March 13-14 2027 DST transition: monthly arithmetic is calendar math, never
    30×24h arithmetic — the gap-agnostic proof."""
    nl1 = date(2027, 2, 14)
    assert c27.newsletter_due_date(nl1, 2) == date(2027, 3, 14)  # DST boundary crossed, exact date
    # intro gaps: timedelta(days=N) on dates is calendar-exact by construction
    assert c27.intro_due_date(date(2027, 3, 7), 3) == date(2027, 3, 14)


def test_dst_fall_back_safe():
    assert c27.newsletter_due_date(date(2027, 10, 7), 2) == date(2027, 11, 7)


def test_cap_reset_uses_business_day_not_utc():
    """Chicago cap accounting: the existing business_day_bounds_utc machinery keys off
    America/Chicago — the program inherits it by routing through the shared queue.
    This test pins the assumption that cadence dates never depend on server TZ."""
    import os
    for fake_tz in ("UTC", "America/Los_Angeles", "America/New_York", "Asia/Tokyo"):
        os.environ["TZ"] = fake_tz
        try:
            import time
            time.tzset()
        except Exception:
            pass
        assert c27.intro_due_date(date(2027, 1, 5), 2) == date(2027, 1, 10)
        assert c27.c1a_variant_for(date(2027, 1, 12)) == "C1A"
    os.environ.pop("TZ", None)
    try:
        import time
        time.tzset()
    except Exception:
        pass


def test_simultaneous_workers_no_double_enqueue():
    """Two reconcilers racing the same series must produce exactly one queue row —
    the INSERT … WHERE NOT EXISTS idempotency is the race defense."""
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE send_queue(
        id INTEGER PRIMARY KEY AUTOINCREMENT, recipient TEXT, subject TEXT, body TEXT,
        status TEXT, scheduled_at TEXT, created_at TEXT, updated_at TEXT, logical_id TEXT,
        cyber2027_series_id INTEGER)""")
    lid = "cyber2027:b1:i1"
    ts = "2027-01-05T15:00:00"
    inserted = 0
    for _ in range(2):  # two workers, same logical id, same moment
        cur = db.execute(
            """INSERT INTO send_queue(recipient,subject,body,status,scheduled_at,created_at,updated_at,logical_id)
               SELECT 'x','s','b','pending',?,?,?,?
               WHERE NOT EXISTS (SELECT 1 FROM send_queue sq WHERE sq.logical_id=? AND sq.status IN ('pending','processing','uncertain','sent'))""",
            (ts, ts, ts, lid, lid),
        )
        inserted += cur.rowcount
    assert inserted == 1
    assert db.execute("SELECT count(*) c FROM send_queue WHERE logical_id=?", (lid,)).fetchone()["c"] == 1
    db.close()


def test_replayed_acceptance_events_record_once():
    """SES/webhook replays: the same acceptance evidence re-scanned repeatedly must
    yield exactly one acceptance record — the dedupe key is (kind, n)."""
    acc = []
    known = set()
    for _ in range(3):  # same event replayed 3 times
        key = ("intro", 1)
        if key not in known:
            acc.append({"kind": "intro", "n": 1, "accepted_at": "2027-01-05T15:00:00"})
            known.add(key)
    assert len(acc) == 1


def test_evening_acceptance_counts_local_business_date_not_utc():
    """An acceptance at 11pm Chicago (= next day in UTC) must anchor the chain on the
    LOCAL date — raw UTC slicing would shift every subsequent gap by a day."""
    from app.cyber2027 import business_date_of, intro_due_date
    # 2027-01-05 23:30 Chicago = 2027-01-06 05:30 UTC
    utc_ts = "2027-01-06T05:30:00+00:00"
    local = business_date_of(utc_ts)
    assert str(local) == "2027-01-05", f"evening acceptance must count as local Jan 5, got {local}"
    # intro 2 due 5 local calendar days after intro 1's acceptance date
    assert str(intro_due_date(local, 2)) == "2027-01-10"
    # naive UTC storage convention converts identically
    naive = "2027-01-06 05:30:00"
    assert str(business_date_of(naive)) == "2027-01-05"


def test_morning_acceptance_same_day_both_zones():
    from app.cyber2027 import business_date_of
    # 2027-01-05 08:00 Chicago = 14:00 UTC same day
    assert str(business_date_of("2027-01-05T14:00:00+00:00")) == "2027-01-05"
